"""Multi-failure v1.0.0 GA Production Chaos Gate covering Island Mode, HA & .afspkg OTA."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.operator import SystemOperator
from core_server.models.transaction import GateTransaction
from core_server.security.release_signer import (
    build_payload_tar_gz,
    build_signed_afspkg_bytes,
    default_dev_ed25519_keypair,
    generate_ed25519_keypair,
)
from edge_agent.config import EdgeSettings
from edge_agent.main import create_edge_app
from edge_agent.sync_worker import EdgeSyncWorker
from shared_contracts.enums import (
    DeviceOperationalMode,
    EdgeOperatingMode,
    EnrollmentModule,
    LaneType,
    ResidencyType,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VerificationMethod,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
    APPROVER_ACTION_SYSTEM_UPGRADE,
    AfsReleaseManifest,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_SHARED_HMAC = "-".join(["v1", "chaos", "gate", "shared", "hmac", "secret", "32b!"])


class _DisconnectedTransport(httpx.AsyncBaseTransport):
    """Simulate complete core LAN/power cut toward ML110."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("ML110 Core Server LAN unreachable", request=request)


@pytest.fixture
async def v1_chaos_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[FastAPI, InfraManager, httpx.AsyncClient, Settings, str, str]]:
    """Spin up clean ML110 Core Server with deterministic Ed25519 trust anchor."""
    priv_b64, pub_b64 = default_dev_ed25519_keypair()
    db_path = tmp_path / "ml110_v1_chaos.db"
    settings = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        AUTH_TOKEN_SECRET=_SHARED_HMAC,
        BACKUP_VAULT_DIR=str(tmp_path / "ml110_vault"),
        RELEASE_STAGING_DIR=str(tmp_path / "ml110_release_staging"),
        RELEASE_ED25519_PUBKEY_B64=pub_b64,
    )
    infra = InfraManager(settings)
    async with infra.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with infra.session_factory() as session:
        session.add_all(
            [
                SystemOperator(
                    service_no="CMD-ADMIN",
                    rank="Gp Capt",
                    full_name="STATION COMMANDER",
                    role=SystemRole.MASTER_ADMIN,
                    password_hash=fast_password_hasher("CmdAdmin!123"),
                    can_approve_passes=True,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="SENTRY-G2",
                    rank="Cpl",
                    full_name="MAIN GATE SENTRY",
                    role=SystemRole.GATE_SENTRY,
                    password_hash=fast_password_hasher("Sentry!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
            ]
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://ml110-ga.local") as cli:
            yield (app, infra, cli, settings, priv_b64, pub_b64)
    finally:
        await infra.close()


async def _login(client: httpx.AsyncClient, service_no: str, password: str) -> str:
    r = await client.post(
        "/api/v1/auth/login", json={"service_no": service_no, "password": password}
    )
    assert r.status_code == 200, r.text
    return str(r.json()["access_token"])


async def _mint_ticket(client: httpx.AsyncClient, headers: dict[str, str], action: str) -> str:
    r = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": "ESSL-SULUR-001",
            "verify_method": VerificationMethod.FACE.value,
            "action": action,
        },
    )
    assert r.status_code == 200, r.text
    return str(r.json()["ticket"])


def _build_signed_afspkg(*, version: str, priv_b64: str) -> bytes:
    payload = build_payload_tar_gz(
        {
            "VERSION": f"{version}\n".encode(),
            "edge_agent/release.txt": f"afs-sulur-ga-{version}".encode(),
        }
    )
    manifest = AfsReleaseManifest(
        version=version,
        build_timestamp_utc=datetime.now(UTC),
        min_compatible_version="1.0.0",
        alembic_head_revision="0012_software_releases_and_rollouts",
        payload_tar_sha256=hashlib.sha256(payload).hexdigest(),
        payload_byte_size=len(payload),
        target_nodes=["CORE_SERVER", "EDGE_WORKSTATION"],
        release_notes=f"Chaos gate GA release {version}",
    )
    pkg, _ = build_signed_afspkg_bytes(
        manifest=manifest,
        payload_tar_bytes=payload,
        private_key_b64=priv_b64,
    )
    return pkg


async def test_v1_production_multi_failure_chaos_gate(
    v1_chaos_env: tuple[FastAPI, InfraManager, httpx.AsyncClient, Settings, str, str],
    tmp_path: Path,
) -> None:
    """Prove zero lost punches, encrypted backup mirror, tamper rejection & LAN OTA upgrade."""
    _app, infra, core_client, core_settings, priv_b64, pub_b64 = v1_chaos_env
    admin_tok = await _login(core_client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_tok = await _login(core_client, "SENTRY-G2", "Sentry!123")
    admin_hdrs = {"Authorization": f"Bearer {admin_tok}"}
    sentry_hdrs = {"Authorization": f"Bearer {sentry_tok}"}

    # Phase 1: Seed Pass Desk + G2_MAIN FRT + Serving Officer + Vehicle + Workstation WKS-G2-MAIN
    for serial, gate_id, name, mode, ip in (
        (
            "ESSL-SULUR-001",
            "PASS_SECTION",
            "Pass Desk",
            DeviceOperationalMode.ENROLLMENT_DESK,
            "10.43.0.1",
        ),
        (
            "ESSL-SULUR-003",
            "G2_MAIN",
            "Main Gate FRT",
            DeviceOperationalMode.BIDIRECTIONAL_GATE,
            "10.43.2.1",
        ),
    ):
        r_d = await core_client.post(
            "/api/v1/devices",
            headers=admin_hdrs,
            json={
                "serial_number": serial,
                "display_name": name,
                "gate_id": gate_id,
                "lane_type": LaneType.PEDESTRIAN.value,
                "operational_mode": mode.value,
                "duplicate_cooldown_sec": 60,
                "last_known_ip": ip,
            },
        )
        assert r_d.status_code == 201, r_d.text

    today = datetime.now(_IST_TZ).date()
    t_id = await _mint_ticket(core_client, admin_hdrs, APPROVER_ACTION_PASS)
    r_id = await core_client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_id},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "31001-A",
            "rank_or_title": "Sqn Ldr",
            "full_name": "KAVYA NAIR",
            "unit_or_org": "43 WING",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": (today - timedelta(days=1)).isoformat(),
            "valid_until": (today + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_id.status_code == 201, r_id.text
    officer = r_id.json()

    t_v = await _mint_ticket(core_client, admin_hdrs, APPROVER_ACTION_PASS)
    r_v = await core_client.post(
        "/api/v1/vehicles",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_v},
        json={
            "owner_identity_id": officer["id"],
            "plate_number": "TN37AB1234",
            "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
            "make_model": "Tata Safari",
            "color": "Grey",
            "rc_expiry": (today + timedelta(days=300)).isoformat(),
            "dl_expiry": (today + timedelta(days=300)).isoformat(),
            "insurance_expiry": (today + timedelta(days=300)).isoformat(),
            "puc_expiry": (today + timedelta(days=300)).isoformat(),
            "permit_valid_from": (today - timedelta(days=1)).isoformat(),
            "permit_valid_until": (today + timedelta(days=300)).isoformat(),
        },
    )
    assert r_v.status_code == 201, r_v.text

    t_w = await _mint_ticket(core_client, admin_hdrs, APPROVER_ACTION_POLICY_GOVERNANCE)
    r_w = await core_client.post(
        "/api/v1/edge-sync/nodes/register",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_w},
        json={
            "workstation_code": "WKS-G2-MAIN",
            "display_name": "Main Gate Workstation",
            "assigned_gate_id": "G2_MAIN",
            "is_hot_standby": True,
        },
    )
    assert r_w.status_code == 200, r_w.text
    edge_token = str(r_w.json()["edge_node_token"])

    hdd_mirror_dir = tmp_path / "edge_hdd_mirror"
    edge_staging_dir = tmp_path / "edge_release_staging"
    edge_settings = EdgeSettings(
        APP_ENV="test",
        WORKSTATION_CODE="WKS-G2-MAIN",
        ASSIGNED_GATE_ID="G2_MAIN",
        IS_HOT_STANDBY=True,
        LOCAL_DB_PATH=str(tmp_path / "edge_ssd" / "edge_cache.sqlite3"),
        STORAGE_SSD_PATH=str(tmp_path),
        HDD_BACKUP_MIRROR_DIR=str(hdd_mirror_dir),
        EDGE_RELEASE_STAGING_DIR=str(edge_staging_dir),
        RELEASE_ED25519_PUBKEY_B64=pub_b64,
        CORE_SERVER_URL="http://ml110-ga.local",
        EDGE_NODE_TOKEN=edge_token,
        AUTH_TOKEN_SECRET=_SHARED_HMAC,
        MASTER_ENCRYPTION_KEY_B64=core_settings.MASTER_ENCRYPTION_KEY_B64,
        ACTIVE_KEY_ID=core_settings.ACTIVE_KEY_ID,
        ENABLE_LOCAL_QR_READER=True,
        ENABLE_LOCAL_ANPR=True,
    )
    edge_app = create_edge_app(settings=edge_settings, sync_client=core_client)
    sync_worker: EdgeSyncWorker = edge_app.state.sync_worker

    initial_cycle = await sync_worker.run_sync_cycle()
    assert initial_cycle.operating_mode == EdgeOperatingMode.ONLINE_SYNCED
    assert initial_cycle.identities_synced >= 1

    # Phase 2: Sever Core LAN -> enter Island Mode, buffer offline punch + ANPR + QR DPDP decode
    dead_client = httpx.AsyncClient(
        transport=_DisconnectedTransport(),
        base_url="http://ml110-ga.local",
    )
    try:
        sync_worker.set_http_client(dead_client)
        down_cycle = await sync_worker.run_sync_cycle()
        assert down_cycle.operating_mode == EdgeOperatingMode.ISLAND_AUTONOMOUS

        edge_transport = httpx.ASGITransport(app=edge_app)
        async with httpx.AsyncClient(
            transport=edge_transport, base_url="http://edge.local"
        ) as ecli:
            # Workstation QR RAM decode scrubs 12-digit Aadhaar completely
            r_qr = await ecli.post(
                "/api/v1/edge/hardware/qr/decode",
                headers=sentry_hdrs,
                json={
                    "raw_qr_payload": (
                        '<PrintLetterBarcodeData uid="999988887777" '
                        'name="Rohan Das" gender="M" yob="1992"/>'
                    )
                },
            )
            assert r_qr.status_code == 200
            assert "999988887777" not in r_qr.text
            assert r_qr.json()["id_redaction_marker"] == "[Aadhaar Redacted]"

            # Local ANPR admission buffered to outbox during LAN cut
            r_anpr = await ecli.post(
                "/api/v1/edge/hardware/anpr/ingest",
                headers=sentry_hdrs,
                json={
                    "camera_id": "G2_MAIN_ANPR_CAM1",
                    "gate_id": "G2_MAIN",
                    "raw_plate_text": "TN37AB1234",
                    "scanned_at": datetime.now(UTC).isoformat(),
                },
            )
            assert r_anpr.status_code == 200
            assert r_anpr.json()["outbox_queued"] is True

            # Offline ADMS FRT punch buffered locally
            ts_str = datetime.now(_IST_TZ).strftime("%Y-%m-%d %H:%M:%S")
            r_adms = await ecli.post(
                "/iclock/cdata?SN=ESSL-SULUR-003&table=ATTLOG&Stamp=99",
                content=f"{officer['device_pin']}\t{ts_str}\t0\t15\t0\t0",
                headers={"Content-Type": "text/plain"},
            )
            assert r_adms.status_code == 200
    finally:
        await dead_client.aclose()

    # Phase 3: Restore ML110, run boot-reconcile & flush workstation outbox
    r_boot = await core_client.post("/api/v1/ha/boot-reconcile", headers=admin_hdrs)
    assert r_boot.status_code == 200

    sync_worker.set_http_client(core_client)
    recovery_cycle = await sync_worker.run_sync_cycle()
    assert recovery_cycle.operating_mode == EdgeOperatingMode.ONLINE_SYNCED
    assert recovery_cycle.flushed_outbox_events >= 2
    assert recovery_cycle.outbox_pending_count == 0

    async with infra.session_factory() as session:
        txs = (await session.execute(select(GateTransaction))).scalars().all()
        assert len(txs) >= 1

    # Phase 4: Create .afsbkp snapshot, run live restore drill & verify workstation HDD mirror
    r_bkp = await core_client.post("/api/v1/ha/backups/create", headers=admin_hdrs, json={})
    assert r_bkp.status_code in {200, 201}
    bkp_id = r_bkp.json()["id"]

    r_drill = await core_client.post(
        f"/api/v1/ha/backups/{bkp_id}/verify-restore-drill",
        headers=admin_hdrs,
    )
    assert r_drill.status_code == 200
    assert r_drill.json()["valid"] is True

    mirror_cycle = await sync_worker.run_sync_cycle()
    assert mirror_cycle.mirrored_backup_id is not None
    assert len(list(hdd_mirror_dir.glob("*.afsbkp"))) == 1

    # Phase 5: Reject tampered / wrong-key .afspkg upload
    wrong_priv, _ = generate_ed25519_keypair()
    rogue_pkg = _build_signed_afspkg(version="1.0.1", priv_b64=wrong_priv)
    r_rogue = await core_client.post(
        "/api/v1/system-updates/inspect",
        headers=admin_hdrs,
        json={
            "filename": "rogue-1.0.1.afspkg",
            "package_b64": base64.b64encode(rogue_pkg).decode("ascii"),
        },
    )
    assert r_rogue.status_code == 422

    # Phase 6: Apply signed v1.0.1.afspkg on ML110 & verify WKS-G2-MAIN auto-upgrades over LAN
    good_pkg = _build_signed_afspkg(version="1.0.1", priv_b64=priv_b64)
    t_upg = await _mint_ticket(core_client, admin_hdrs, APPROVER_ACTION_SYSTEM_UPGRADE)
    r_apply = await core_client.post(
        "/api/v1/system-updates/apply",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_upg},
        json={
            "filename": "afs-sulur-1.0.1.afspkg",
            "package_b64": base64.b64encode(good_pkg).decode("ascii"),
        },
    )
    assert r_apply.status_code == 200, r_apply.text
    assert r_apply.json()["applied"] is True
    assert r_apply.json()["active_version"] == "1.0.1"

    ota_cycle = await sync_worker.run_sync_cycle()
    assert ota_cycle.upgraded_to_version == "1.0.1"
    assert sync_worker.active_software_version == "1.0.1"
    assert (edge_staging_dir / "current_release.json").is_file()
    assert (edge_staging_dir / "1.0.1" / "extracted" / "VERSION").read_text(
        encoding="utf-8"
    ) == "1.0.1\n"

    r_nodes = await core_client.get("/api/v1/edge-sync/nodes", headers=admin_hdrs)
    assert r_nodes.status_code == 200
    assert r_nodes.json()[0]["software_version"] == "1.0.1"

    # Phase 7: Verify audit ledger integrity & CycloneDX SBOM compliance export
    r_audit = await core_client.get("/api/v1/audit/verify-chain", headers=admin_hdrs)
    assert r_audit.status_code == 200
    assert r_audit.json()["valid"] is True

    r_sbom = await core_client.get(
        "/api/v1/system-updates/compliance/sbom.json", headers=admin_hdrs
    )
    assert r_sbom.status_code == 200
    assert r_sbom.json()["active_software_version"] == "1.0.1"
    assert r_sbom.json()["security_posture"]["external_cdn_count"] == 0

"""Unit & API tests for Cold-Boot Reconciler, .afsbkp Backup Vault, Restore Drill & Alembic 0010."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, inspect, select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.audit_ledger import ForensicAuditLedger
from core_server.models.backup_snapshot import BackupSnapshotRecord
from core_server.models.identity import IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.security.crypto_vault import CryptoVault
from core_server.services.adms_sync_orchestrator import AdmsSyncOrchestrator
from core_server.services.audit_service import AuditService
from core_server.services.boot_reconciler import BootReconciler
from core_server.services.ha_backup_service import BackupNotFoundError, HaBackupService
from edge_agent.config import EdgeSettings
from edge_agent.edge_store import EdgeStore
from edge_agent.main import create_edge_app
from edge_agent.sync_worker import EdgeSyncWorker, _prune_old_local_mirrors
from shared_contracts.enums import (
    AdmsCommandVerb,
    BackupSnapshotStatus,
    BiometricCredentialKind,
    DeviceCommandStatus,
    DeviceOperationalMode,
    EdgeOperatingMode,
    EnrollmentModule,
    HaNodeRole,
    IdentityStatus,
    LaneType,
    PoliceVerificationStatus,
    ResidencyType,
    SponsorType,
    StationCategory,
    StatusTransitionReason,
    SystemRole,
    VehicleCategory,
    VerificationMethod,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
    BackupLatestMetaResponse,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_SHARED_HMAC = "-".join(["t13", "coldboot", "ha", "shared", "hmac", "secret", "32bytes!"])


def _has_alembic() -> bool:
    return importlib.util.find_spec("alembic") is not None


@pytest.fixture
async def ha_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[FastAPI, InfraManager, httpx.AsyncClient, Settings]]:
    """Spin up ML110 Core Server with isolated tmp_path backup vault and operators."""
    db_path = tmp_path / "ml110_t13.db"
    vault_dir = tmp_path / "backup_vault"
    settings = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        AUTH_TOKEN_SECRET=_SHARED_HMAC,
        BACKUP_VAULT_DIR=str(vault_dir),
        BACKUP_RETENTION_DAYS=200,
        AUTO_BOOT_RECONCILE=False,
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
                    device_pin=100001,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="SENTRY-01",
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
        async with httpx.AsyncClient(transport=transport, base_url="http://ml110-t13.local") as c:
            yield (app, infra, c, settings)
    finally:
        await infra.close()


async def _login(client: httpx.AsyncClient, service_no: str, password: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _mint_ticket(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    *,
    action: str = APPROVER_ACTION_PASS,
) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": "ESSL-SULUR-001",
            "verify_method": VerificationMethod.FACE.value,
            "action": action,
        },
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["ticket"])


async def _seed_station_baseline(
    client: httpx.AsyncClient,
    admin_hdrs: dict[str, str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Seed Pass Desk + Main Gate FRT, officer, biometric credential, vehicle & RFID pool."""
    for serial, gate_id, name, mode, ip in (
        (
            "ESSL-SULUR-001",
            "PASS_SECTION",
            "Pass Desk FRT",
            DeviceOperationalMode.ENROLLMENT_DESK,
            "10.48.0.1",
        ),
        (
            "ESSL-SULUR-003",
            "G2_MAIN",
            "Main Gate FRT",
            DeviceOperationalMode.BIDIRECTIONAL_GATE,
            "10.48.2.103",
        ),
    ):
        r_dev = await client.post(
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
        assert r_dev.status_code == 201, r_dev.text

    today_ist = datetime.now(_IST_TZ).date()
    valid_from = (today_ist - timedelta(days=2)).isoformat()
    valid_until = (today_ist + timedelta(days=180)).isoformat()

    t_off = await _mint_ticket(client, admin_hdrs)
    r_off = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_off},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "28491-F",
            "rank_or_title": "Wg Cdr",
            "full_name": "RAJESH SHARMA",
            "unit_or_org": "43 WING",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_off.status_code == 201, r_off.text
    officer = r_off.json()

    t_bio = await _mint_ticket(client, admin_hdrs)
    r_bio = await client.post(
        f"/api/v1/biometrics/identities/{officer['id']}/credentials",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_bio},
        json={
            "credential_kind": BiometricCredentialKind.VISIBLE_FACE_BIODATA.value,
            "slot_no": 0,
            "template_b64": base64.b64encode(b"secret-face-template-bytes").decode("ascii"),
            "captured_by_device_serial": "ESSL-SULUR-001",
        },
    )
    assert r_bio.status_code == 200, r_bio.text

    t_veh = await _mint_ticket(client, admin_hdrs)
    r_veh = await client.post(
        "/api/v1/vehicles",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_veh},
        json={
            "owner_identity_id": officer["id"],
            "plate_number": "TN38BZ4512",
            "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
            "make_model": "Honda City",
            "color": "Silver",
            "rc_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "dl_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "insurance_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "puc_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "permit_valid_from": valid_from,
            "permit_valid_until": valid_until,
        },
    )
    assert r_veh.status_code == 201, r_veh.text

    r_seed = await client.post("/api/v1/visitors/rfid-cards/seed", headers=admin_hdrs)
    assert r_seed.status_code == 200
    return (officer, r_veh.json())


async def test_cold_boot_reconciler_expiry_adms_sent_recovery_and_audit_seal(
    ha_env: tuple[FastAPI, InfraManager, httpx.AsyncClient, Settings],
    tmp_path: Path,
) -> None:
    """Verify cold-boot sweeps expired passes, recovers SENT commands & writes audit seal."""
    app, infra, client, settings = ha_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")
    officer, _ = await _seed_station_baseline(client, admin_hdrs)

    today_ist = datetime.now(_IST_TZ).date()
    yesterday_ist = today_ist - timedelta(days=1)

    # Enroll an active contractor pass & provisional PV servant, then backdate expiry to yesterday
    t_exp = await _mint_ticket(client, admin_hdrs)
    r_exp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_exp},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-SUP",
            "service_or_emp_no": "990",
            "full_name": "OVERNIGHT EXPIRED WORKER",
            "unit_or_org": "MES SULUR",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": (yesterday_ist - timedelta(days=30)).isoformat(),
            "valid_until": (today_ist + timedelta(days=5)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_exp.status_code == 201, r_exp.text
    exp_worker = r_exp.json()

    t_pv = await _mint_ticket(client, admin_hdrs)
    r_pv = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_pv},
        json={
            "enrollment_module": EnrollmentModule.DOMESTIC_AND_GUEST.value,
            "category": StationCategory.DOMESTIC_SERVANT.value,
            "sponsors": [
                {
                    "sponsor_identity_id": officer["id"],
                    "sponsor_type": SponsorType.AF_PERSONNEL.value,
                    "relationship_label": "DOMESTIC_HELPER",
                    "is_primary_sponsor": True,
                }
            ],
            "full_name": "PROVISIONAL PV SERVANT",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "pv_status": PoliceVerificationStatus.PROVISIONAL_ONLINE.value,
            "pv_reference_no": "PV-SULUR-991",
            "pv_valid_until": (today_ist + timedelta(days=10)).isoformat(),
            "valid_from": (yesterday_ist - timedelta(days=30)).isoformat(),
            "valid_until": (today_ist + timedelta(days=90)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_pv.status_code == 201, r_pv.text
    pv_servant = r_pv.json()

    orchestrator: AdmsSyncOrchestrator = app.state.adms_sync_orchestrator
    vault: CryptoVault = app.state.vault

    async with infra.session_factory() as session:
        exp_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == uuid_from_str(exp_worker["id"]))
            )
        ).scalar_one()
        exp_row.valid_until = yesterday_ist

        pv_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == uuid_from_str(pv_servant["id"]))
            )
        ).scalar_one()
        pv_row.pv_valid_until = yesterday_ist

        # Seed two ADMS commands stuck in SENT (power failed mid-HTTP response)
        cmd_1 = await orchestrator.enqueue_command(
            session,
            device_serial="ESSL-SULUR-003",
            identity_id=exp_row.id,
            command_verb=AdmsCommandVerb.DEVICE_INFO,
            raw_body="INFO",
        )
        cmd_2 = await orchestrator.enqueue_command(
            session,
            device_serial="ESSL-SULUR-003",
            identity_id=exp_row.id,
            command_verb=AdmsCommandVerb.DEVICE_INFO,
            raw_body="INFO",
        )
        cmd_1.status = DeviceCommandStatus.SENT
        cmd_1.sent_at = datetime.now(UTC) - timedelta(seconds=3)
        cmd_1.attempt_count = 1

        cmd_2.status = DeviceCommandStatus.SENT
        cmd_2.sent_at = datetime.now(UTC) - timedelta(seconds=1)
        cmd_2.attempt_count = cmd_2.max_attempts
        await session.commit()

    # Non-MASTER_ADMIN cannot trigger boot-reconcile
    r_deny = await client.post("/api/v1/ha/boot-reconcile", headers=sentry_hdrs)
    assert r_deny.status_code == 403

    r_boot = await client.post("/api/v1/ha/boot-reconcile", headers=admin_hdrs)
    assert r_boot.status_code == 200, r_boot.text
    summary = r_boot.json()

    assert summary["dialect_name"] == "sqlite"
    assert summary["partitions_ddl_executed"] is False
    assert len(summary["verified_partitions"]) == 2
    assert summary["verified_partitions"][0].startswith("gate_transactions_y")
    assert exp_worker["display_pass_code"] in summary["soft_deleted_pass_codes"]
    assert pv_servant["display_pass_code"] in summary["pv_expired_pass_codes"]
    assert summary["adms_delete_commands_queued"] >= 2
    assert summary["recovered_sent_commands"] == 2
    assert summary["audit_chain_valid"] is True

    # Verify DB state after cold-boot catch-up
    async with infra.session_factory() as session:
        exp_after = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == uuid_from_str(exp_worker["id"]))
            )
        ).scalar_one()
        assert exp_after.status is IdentityStatus.SOFT_DELETED
        assert exp_after.status_reason == StatusTransitionReason.VALIDITY_EXPIRED_SOFT_DELETE.value

        pv_after = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == uuid_from_str(pv_servant["id"]))
            )
        ).scalar_one()
        assert pv_after.status is IdentityStatus.SUSPENDED
        assert pv_after.status_reason == StatusTransitionReason.PV_GRACE_EXPIRED.value

        del_cmds = (
            (
                await session.execute(
                    select(DeviceCommandQueue).where(
                        DeviceCommandQueue.identity_id == exp_after.id,
                        DeviceCommandQueue.command_verb == AdmsCommandVerb.USERINFO_DELETE,
                        DeviceCommandQueue.status == DeviceCommandStatus.PENDING,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(del_cmds) >= 1

        c1_after = (
            await session.execute(
                select(DeviceCommandQueue).where(DeviceCommandQueue.cmd_id == cmd_1.cmd_id)
            )
        ).scalar_one()
        c2_after = (
            await session.execute(
                select(DeviceCommandQueue).where(DeviceCommandQueue.cmd_id == cmd_2.cmd_id)
            )
        ).scalar_one()
        assert c1_after.status is DeviceCommandStatus.PENDING
        assert c1_after.sent_at is None
        assert c2_after.status is DeviceCommandStatus.PENDING
        assert c2_after.attempt_count == c2_after.max_attempts - 1

        seal_row = (
            await session.execute(
                select(ForensicAuditLedger)
                .where(ForensicAuditLedger.action_type == "SYSTEM_COLD_BOOT_READY")
                .order_by(ForensicAuditLedger.seq_no.desc())
                .limit(1)
            )
        ).scalar_one()
        assert seal_row.actor_service_no == "SYSTEM_COLD_BOOT"
        assert str(seal_row.audit_id) == summary["audit_seal_id"]
        assert seal_row.entry_hash == summary["audit_seal_hash"]
        assert await AuditService(vault).verify_chain(session)

    # Also verify AUTO_BOOT_RECONCILE=True triggers BootReconciler during FastAPI lifespan startup
    auto_settings = Settings(
        APP_ENV="test",
        DATABASE_URL=settings.DATABASE_URL,
        AUTH_TOKEN_SECRET=_SHARED_HMAC,
        BACKUP_VAULT_DIR=str(tmp_path / "auto_vault"),
        AUTO_BOOT_RECONCILE=True,
    )
    auto_app = create_app(settings=auto_settings)
    async with auto_app.router.lifespan_context(auto_app):
        async with auto_app.state.infra.session_factory() as auto_session:
            seals = (
                (
                    await auto_session.execute(
                        select(ForensicAuditLedger).where(
                            ForensicAuditLedger.action_type == "SYSTEM_COLD_BOOT_READY"
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(seals) == 2

    # Exercise December -> January partition rollover boundary cleanly in BootReconciler
    reconciler: BootReconciler = app.state.boot_reconciler
    async with infra.session_factory() as session:
        dec_summary = await reconciler.run_cold_boot_reconciliation(
            session,
            now_utc=datetime(2026, 12, 31, 10, 0, tzinfo=UTC),
        )
        assert dec_summary.verified_partitions == [
            "gate_transactions_y2026m12",
            "gate_transactions_y2027m01",
        ]


async def test_encrypted_afsbkp_restore_drill_tamper_and_retention_guardrail(
    ha_env: tuple[FastAPI, InfraManager, httpx.AsyncClient, Settings],
) -> None:
    """Verify AES-256-GCM .afsbkp creation, in-memory restore drill, tamper & 200d prune."""
    app, infra, client, settings = ha_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    await _seed_station_baseline(client, admin_hdrs)

    # Trigger an ANPR scan so vehicle_gate_logs & gate_transactions have rows in snapshot
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")
    r_anpr = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={"raw_plate_text": "TN38BZ4512", "gate_id": "G2_MAIN"},
    )
    assert r_anpr.status_code == 200

    t_bkp = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_create = await client.post(
        "/api/v1/ha/backups/create",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_bkp},
        json={"trigger_reason": "T13_INTEGRITY_BASELINE"},
    )
    assert r_create.status_code == 201, r_create.text
    snap = r_create.json()
    assert snap["status"] == BackupSnapshotStatus.AVAILABLE.value
    assert snap["archive_filename"].endswith(".afsbkp")
    assert snap["row_counts_json"]["identities"] >= 1
    assert snap["row_counts_json"]["biometric_credentials"] == 1
    assert snap["row_counts_json"]["vehicles"] == 1
    assert snap["row_counts_json"]["vehicle_gate_logs"] == 1
    assert snap["row_counts_json"]["forensic_audit_ledger"] >= 4

    archive_path = Path(settings.BACKUP_VAULT_DIR) / snap["archive_filename"]
    assert archive_path.is_file()
    raw_disk_bytes = archive_path.read_bytes()
    assert raw_disk_bytes.startswith(b"v1:k1:")
    for forbidden in (
        b"RAJESH SHARMA",
        b"TN38BZ4512",
        b"secret-face-template-bytes",
        b'"tables"',
        b"system_operators",
    ):
        assert forbidden not in raw_disk_bytes

    # Live in-memory restore drill succeeds & marks snapshot VERIFIED_RESTORABLE
    r_drill = await client.post(
        f"/api/v1/ha/backups/{snap['id']}/verify-restore-drill",
        headers=admin_hdrs,
    )
    assert r_drill.status_code == 200, r_drill.text
    drill = r_drill.json()
    assert drill["valid"] is True
    assert drill["status"] == BackupSnapshotStatus.VERIFIED_RESTORABLE.value
    assert drill["verified_tables"] == snap["row_counts_json"]
    assert drill["verified_audit_entries"] == snap["row_counts_json"]["forensic_audit_ledger"]
    assert drill["audit_tip_hash"] == snap["audit_tip_hash"]

    # Missing backup_id returns 404
    r_missing = await client.post(
        f"/api/v1/ha/backups/{uuid4()}/verify-restore-drill",
        headers=admin_hdrs,
    )
    assert r_missing.status_code == 404

    # Tamper 1 byte on disk -> SHA-256 check fails immediately & marks CORRUPTED
    tampered = bytearray(raw_disk_bytes)
    tampered[-5] ^= 0x01
    archive_path.write_bytes(bytes(tampered))

    r_tamper = await client.post(
        f"/api/v1/ha/backups/{snap['id']}/verify-restore-drill",
        headers=admin_hdrs,
    )
    assert r_tamper.status_code == 200, r_tamper.text
    tamper_body = r_tamper.json()
    assert tamper_body["valid"] is False
    assert tamper_body["status"] == BackupSnapshotStatus.CORRUPTED.value
    assert "SHA-256" in (tamper_body["failure_reason"] or "")

    # Second backup: flip 1 GCM byte AND update DB sha256 to prove AES-GCM tag also rejects tamper
    r_create_2 = await client.post("/api/v1/ha/backups/create", headers=admin_hdrs)
    assert r_create_2.status_code == 201
    snap_2 = r_create_2.json()
    archive_2 = Path(settings.BACKUP_VAULT_DIR) / snap_2["archive_filename"]
    bytes_2 = bytearray(archive_2.read_bytes())
    bytes_2[-4] = ord("A") if bytes_2[-4] != ord("A") else ord("B")
    archive_2.write_bytes(bytes(bytes_2))

    import hashlib

    forged_sha = hashlib.sha256(bytes(bytes_2)).hexdigest()
    async with infra.session_factory() as session:
        rec_2 = (
            await session.execute(
                select(BackupSnapshotRecord).where(
                    BackupSnapshotRecord.id == uuid_from_str(snap_2["id"])
                )
            )
        ).scalar_one()
        rec_2.ciphertext_sha256 = forged_sha
        await session.commit()

    r_gcm_tamper = await client.post(
        f"/api/v1/ha/backups/{snap_2['id']}/verify-restore-drill",
        headers=admin_hdrs,
    )
    assert r_gcm_tamper.status_code == 200
    assert r_gcm_tamper.json()["valid"] is False
    assert r_gcm_tamper.json()["status"] == BackupSnapshotStatus.CORRUPTED.value

    # Missing archive on disk also marks CORRUPTED
    r_create_3 = await client.post("/api/v1/ha/backups/create", headers=admin_hdrs)
    assert r_create_3.status_code == 201
    snap_3 = r_create_3.json()
    (Path(settings.BACKUP_VAULT_DIR) / snap_3["archive_filename"]).unlink()
    r_absent = await client.post(
        f"/api/v1/ha/backups/{snap_3['id']}/verify-restore-drill",
        headers=admin_hdrs,
    )
    assert r_absent.status_code == 200
    assert r_absent.json()["valid"] is False
    assert r_absent.json()["status"] == BackupSnapshotStatus.CORRUPTED.value

    # Retention guardrail test: create 4 clean snapshots spaced in time; refuse prune < 200 days
    ha_service: HaBackupService = app.state.ha_backup_service
    base_ts = datetime.now(UTC) - timedelta(days=10)
    created_snaps: list[str] = []
    async with infra.session_factory() as session:
        for idx in range(4):
            s_resp = await ha_service.create_encrypted_backup(
                session,
                trigger_reason=f"RETENTION_SERIES_{idx}",
                actor_service_no="CMD-ADMIN",
                now_utc=base_ts + timedelta(hours=idx),
            )
            created_snaps.append(s_resp.snapshot_code)

    # At +199 days (still < 200 days): ZERO backups may be pruned!
    r_prune_early = await client.post(
        "/api/v1/ha/backups/prune",
        headers=admin_hdrs,
        json={"as_of_utc": (base_ts + timedelta(days=199)).isoformat()},
    )
    assert r_prune_early.status_code == 200
    assert r_prune_early.json()["pruned_snapshot_codes"] == []
    assert r_prune_early.json()["retained_count"] == 4

    # At +201 days (> 200 days): oldest 2 pruned, newest 2 ALWAYS preserved!
    r_prune_due = await client.post(
        "/api/v1/ha/backups/prune",
        headers=admin_hdrs,
        json={"as_of_utc": (base_ts + timedelta(days=201)).isoformat()},
    )
    assert r_prune_due.status_code == 200
    pruned_data = r_prune_due.json()
    assert pruned_data["pruned_snapshot_codes"] == [created_snaps[1], created_snaps[0]]
    assert pruned_data["retained_count"] == 2

    all_list = (await client.get("/api/v1/ha/backups", headers=admin_hdrs)).json()
    assert any(item["status"] == BackupSnapshotStatus.PRUNED_EXPIRED.value for item in all_list)

    with pytest.raises(BackupNotFoundError):
        async with infra.session_factory() as session:
            await ha_service.read_backup_archive_bytes(session, uuid4())


async def test_five_workstation_hdd_mirror_pull_cluster_status_and_bg_loop(
    ha_env: tuple[FastAPI, InfraManager, httpx.AsyncClient, Settings],
    tmp_path: Path,
) -> None:
    """Verify 5-PC encrypted HDD mirror pull, SHA-256 check, cluster status & bg loop."""
    _app, _infra, client, settings = ha_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    await _seed_station_baseline(client, admin_hdrs)

    # Create and drill-verify a baseline snapshot
    r_snap = await client.post("/api/v1/ha/backups/create", headers=admin_hdrs)
    assert r_snap.status_code == 201
    snap = r_snap.json()
    r_drill = await client.post(
        f"/api/v1/ha/backups/{snap['id']}/verify-restore-drill",
        headers=admin_hdrs,
    )
    assert r_drill.status_code == 200 and r_drill.json()["valid"] is True

    # Register all 5 AFS Sulur workstations (2 NVMe Hot-Standbys + 3 Gate/Admin PCs)
    workstations = (
        ("WKS-G2-MAIN", "Main Gate Workstation", "G2_MAIN", True, "10.43.0.21"),
        ("WKS-G5-TECH", "Tech Gate Workstation", "G5_TECH", True, "10.43.0.22"),
        ("WKS-G1-PASS", "Pass Section Workstation", "PASS_SECTION", False, "10.43.0.23"),
        ("WKS-G4-SCHOOL", "KV School Gate Workstation", "G4_KV_SCHOOL", False, "10.43.0.24"),
        ("WKS-G6-WELFARE", "Welfare Gate Workstation", "G6_WELFARE", False, "10.43.0.25"),
    )
    tokens_by_code: dict[str, str] = {}
    for code, disp, gate_id, is_standby, lan_ip in workstations:
        t_node = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
        r_reg = await client.post(
            "/api/v1/edge-sync/nodes/register",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_node},
            json={
                "workstation_code": code,
                "display_name": disp,
                "assigned_gate_id": gate_id,
                "lan_ip_address": lan_ip,
                "is_hot_standby": is_standby,
                "software_version": "0.9.5",
            },
        )
        assert r_reg.status_code == 200, r_reg.text
        tokens_by_code[code] = str(r_reg.json()["edge_node_token"])

    # Non-EDGE_NODE operator tokens cannot download mirror or latest-meta
    assert (
        await client.get("/api/v1/ha/backups/latest-meta", headers=admin_hdrs)
    ).status_code == 401

    # Boot each of the 5 workstations with its own 1TB HDD mirror directory & run sync cycle
    for code, _disp, gate_id, is_standby, _ip in workstations:
        ssd_dir = tmp_path / code / "nvme_ssd"
        hdd_dir = tmp_path / code / "sata_hdd"
        mirror_dir = hdd_dir / "afs-backup-mirror"
        ssd_dir.mkdir(parents=True, exist_ok=True)
        hdd_dir.mkdir(parents=True, exist_ok=True)

        edge_cfg = EdgeSettings(
            APP_ENV="test",
            APP_VERSION="0.9.5",
            WORKSTATION_CODE=code,
            ASSIGNED_GATE_ID=gate_id,
            IS_HOT_STANDBY=is_standby,
            LOCAL_DB_PATH=str(ssd_dir / "edge_cache.sqlite3"),
            STORAGE_SSD_PATH=str(ssd_dir),
            STORAGE_HDD_PATH=str(hdd_dir),
            HDD_BACKUP_MIRROR_DIR=str(mirror_dir),
            EDGE_NODE_TOKEN=tokens_by_code[code],
            AUTH_TOKEN_SECRET=_SHARED_HMAC,
            MASTER_ENCRYPTION_KEY_B64=settings.MASTER_ENCRYPTION_KEY_B64,
            ACTIVE_KEY_ID=settings.ACTIVE_KEY_ID,
        )
        edge_app = create_edge_app(settings=edge_cfg, sync_client=client)
        edge_store: EdgeStore = edge_app.state.edge_store
        sync_worker: EdgeSyncWorker = edge_app.state.sync_worker
        await edge_store.initialize()

        report = await sync_worker.run_sync_cycle()
        assert report.operating_mode is EdgeOperatingMode.ONLINE_SYNCED
        assert str(report.mirrored_backup_id) == snap["id"]

        mirrored_file = mirror_dir / snap["archive_filename"]
        assert mirrored_file.is_file()
        assert not (mirror_dir / f"{snap['archive_filename']}.tmp").exists()
        assert (
            mirrored_file.read_bytes()
            == (Path(settings.BACKUP_VAULT_DIR) / snap["archive_filename"]).read_bytes()
        )

        # Re-running sync skips re-download when already mirrored locally
        report_2 = await sync_worker.run_sync_cycle()
        assert str(report_2.mirrored_backup_id) == snap["id"]

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=edge_app),
            base_url="http://edge-local.test",
        ) as edge_client:
            st = (await edge_client.get("/api/v1/edge/status")).json()
            assert st["last_mirrored_backup_id"] == snap["id"]
            assert st["last_mirrored_at"] is not None

    # Hot-standby node reports PostgreSQL streaming replication_lag_ms in heartbeat
    r_hb = await client.post(
        "/api/v1/edge-sync/heartbeat",
        headers={"Authorization": f"Bearer {tokens_by_code['WKS-G2-MAIN']}"},
        json={
            "operating_mode": EdgeOperatingMode.ONLINE_SYNCED.value,
            "outbox_pending_count": 0,
            "replication_lag_ms": 42,
            "last_mirrored_backup_id": snap["id"],
            "software_version": "0.9.5",
        },
    )
    assert r_hb.status_code == 200
    assert r_hb.json()["replication_lag_ms"] == 42

    # Cluster HA Status aggregates Primary + 2 Hot-Standbys + all 5 mirrored workstations
    r_cluster = await client.get("/api/v1/ha/cluster-status", headers=admin_hdrs)
    assert r_cluster.status_code == 200, r_cluster.text
    cluster = r_cluster.json()
    assert cluster["primary_role"] == HaNodeRole.PRIMARY_SERVER.value
    assert cluster["primary_postgres_connected"] is True
    assert cluster["backup_retention_days"] == 200
    assert cluster["six_month_retention_compliant"] is True
    assert cluster["total_workstations_count"] == 5
    assert cluster["mirrored_workstations_count"] == 5
    assert len(cluster["hot_standby_nodes"]) == 2
    g2_status = next(
        w for w in cluster["hot_standby_nodes"] if w["workstation_code"] == "WKS-G2-MAIN"
    )
    assert g2_status["ha_role"] == HaNodeRole.NVME_HOT_STANDBY.value
    assert g2_status["replication_lag_ms"] == 42
    assert g2_status["last_mirrored_backup_id"] == snap["id"]
    assert g2_status["ssd_free_gb"] is not None
    assert g2_status["hdd_free_gb"] is not None

    # Checksum mismatch during edge mirror download leaves .tmp cleaned up and skips promotion
    corrupt_dir = tmp_path / "corrupt_mirror_hdd"

    class _TamperedMirrorTransport(httpx.AsyncBaseTransport):
        def __init__(self, inner: httpx.AsyncClient) -> None:
            self._inner = inner

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/download-mirror"):
                return httpx.Response(200, content=b"v1:k1:bad:tampered-stream-bytes")
            resp = await self._inner.request(
                request.method,
                str(request.url),
                headers=dict(request.headers),
                content=request.content,
            )
            return httpx.Response(resp.status_code, headers=resp.headers, content=resp.content)

    bad_cfg = EdgeSettings(
        APP_ENV="test",
        WORKSTATION_CODE="WKS-G1-PASS",
        ASSIGNED_GATE_ID="PASS_SECTION",
        LOCAL_DB_PATH=str(tmp_path / "bad_mirror" / "edge.sqlite3"),
        HDD_BACKUP_MIRROR_DIR=str(corrupt_dir),
        EDGE_NODE_TOKEN=tokens_by_code["WKS-G1-PASS"],
        AUTH_TOKEN_SECRET=_SHARED_HMAC,
        MASTER_ENCRYPTION_KEY_B64=settings.MASTER_ENCRYPTION_KEY_B64,
    )
    async with httpx.AsyncClient(
        transport=_TamperedMirrorTransport(client),
        base_url="http://ml110-t13.local",
    ) as tampered_client:
        bad_edge_app = create_edge_app(settings=bad_cfg, sync_client=tampered_client)
        bad_worker: EdgeSyncWorker = bad_edge_app.state.sync_worker
        await bad_edge_app.state.edge_store.initialize()
        bad_report = await bad_worker.run_sync_cycle()
        assert bad_report.mirrored_backup_id is None
        assert not (corrupt_dir / snap["archive_filename"]).exists()
        assert not (corrupt_dir / f"{snap['archive_filename']}.tmp").exists()

    # Local mirror retention pruner keeps >= 2 newest even if > 200 days old
    prune_test_dir = tmp_path / "local_prune_dir"
    prune_test_dir.mkdir(parents=True, exist_ok=True)
    now_utc = datetime.now(UTC)
    for idx in range(4):
        p = prune_test_dir / f"BKP-2026010{idx}-021500.afsbkp"
        p.write_bytes(b"v1:k1:x:y")
        age_days = 220 - idx * 5  # 220, 215, 210, 205 days old
        ts = (now_utc - timedelta(days=age_days)).timestamp()
        import os

        os.utime(p, (ts, ts))
    _prune_old_local_mirrors(prune_test_dir, retention_days=200, now_utc=now_utc)
    remaining_names = sorted(p.name for p in prune_test_dir.glob("*.afsbkp"))
    assert remaining_names == ["BKP-20260102-021500.afsbkp", "BKP-20260103-021500.afsbkp"]

    # Verify ENABLE_BACKGROUND_SYNC_LOOP=True cold-boot startup & clean SIGTERM shutdown
    bg_dir = tmp_path / "bg_loop_edge"
    bg_cfg = EdgeSettings(
        APP_ENV="test",
        WORKSTATION_CODE="WKS-G6-WELFARE",
        ASSIGNED_GATE_ID="G6_WELFARE",
        LOCAL_DB_PATH=str(bg_dir / "edge.sqlite3"),
        HDD_BACKUP_MIRROR_DIR=str(bg_dir / "hdd_mirror"),
        EDGE_NODE_TOKEN=tokens_by_code["WKS-G6-WELFARE"],
        AUTH_TOKEN_SECRET=_SHARED_HMAC,
        MASTER_ENCRYPTION_KEY_B64=settings.MASTER_ENCRYPTION_KEY_B64,
        ENABLE_BACKGROUND_SYNC_LOOP=True,
        SYNC_INTERVAL_SEC=0.05,
    )
    bg_app = create_edge_app(settings=bg_cfg, sync_client=client)
    async with bg_app.router.lifespan_context(bg_app):
        for _ in range(40):
            st = await bg_app.state.edge_store.get_sync_state()
            if st.operating_mode is EdgeOperatingMode.ONLINE_SYNCED:
                break
            await asyncio.sleep(0.05)
        final_st = await bg_app.state.edge_store.get_sync_state()
        assert final_st.operating_mode is EdgeOperatingMode.ONLINE_SYNCED
        assert str(final_st.last_mirrored_backup_id) == snap["id"]
        assert bg_app.state.sync_worker._bg_task is not None
    assert bg_app.state.sync_worker._bg_task is None

    # Validate BackupLatestMetaResponse schema direct usage
    assert BackupLatestMetaResponse(available=False).snapshot is None


@pytest.mark.skipif(not _has_alembic(), reason="alembic package not installed")
def test_alembic_0010_upgrade_downgrade_and_schema_parity(tmp_path: Path) -> None:
    """Verify reversible Alembic 0001..0010 upgrade, 0010 downgrade, and full ORM parity."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    versions_dir = Path(__file__).resolve().parents[2] / "alembic" / "versions"
    filenames = (
        "0001_vault_devices_logs_audit.py",
        "0002_identities_hierarchy_and_permissions.py",
        "0003_lifecycle_reasons_and_qr_version.py",
        "0004_biometrics_visitors_rfid_ba.py",
        "0005_vehicles_documents_and_anpr_logs.py",
        "0006_adms_command_queue.py",
        "0007_security_watchdog_alerts.py",
        "0008_dynamic_policies_capabilities_and_rules.py",
        "0009_workstation_nodes_and_edge_sync.py",
        "0010_ha_backups_and_standby_telemetry.py",
        "0011_remap_g1_pass_section_verifier_and_docs.py",
    )
    modules: list[Any] = []
    for idx, fname in enumerate(filenames, start=1):
        spec = importlib.util.spec_from_file_location(f"m00{idx:02d}_t13", versions_dir / fname)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0010.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in modules:
                    mod.upgrade()

        inspector = inspect(engine)
        tables_at_head = set(inspector.get_table_names())
        assert "backup_snapshots" in tables_at_head
        assert "operator_biometric_credentials" in tables_at_head
        assert "identity_documents" in tables_at_head
        assert (
            set(Base.metadata.tables.keys())
            - {
                "software_releases",
                "pending_adms_devices",
                "dynamic_form_templates",
                "dynamic_form_template_versions",
                "form_field_attachments",
                "pass_card_templates",
                "station_unit_catalog",
                "station_sponsor_type_catalog",
            }
        ).issubset(tables_at_head)
        wks_cols = {col["name"] for col in inspector.get_columns("workstation_nodes")}
        assert {"replication_lag_ms", "last_mirrored_backup_id", "last_mirrored_at"}.issubset(
            wks_cols
        )

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].downgrade()
                modules[-2].downgrade()

        inspector_down = inspect(engine)
        assert "backup_snapshots" not in set(inspector_down.get_table_names())
        assert "identity_documents" not in set(inspector_down.get_table_names())
        wks_cols_down = {col["name"] for col in inspector_down.get_columns("workstation_nodes")}
        assert not (
            {"replication_lag_ms", "last_mirrored_backup_id", "last_mirrored_at"} & wks_cols_down
        )

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-2].upgrade()
                modules[-1].upgrade()
        assert "backup_snapshots" in set(inspect(engine).get_table_names())
        assert "identity_documents" in set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def uuid_from_str(raw: str) -> Any:
    """Convert UUID string cleanly inside tests."""
    from uuid import UUID

    return UUID(raw)

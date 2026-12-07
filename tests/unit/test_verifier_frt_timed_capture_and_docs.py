"""Unit tests for G1->PASS_SECTION remap, Verifying Officers, FRT cancel & docs."""

from __future__ import annotations

import base64
import importlib.util
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import create_engine, inspect, select, text

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.biometric import BiometricCredential
from core_server.models.device import DeviceRecord
from core_server.models.identity import IdentityProfile
from core_server.models.identity_document import IdentityDocument
from core_server.models.operator import SystemOperator
from core_server.models.operator_biometric import OperatorBiometricCredential
from core_server.models.transaction import GateTransaction
from core_server.security.crypto_vault import CryptoVault
from shared_contracts.enums import (
    BiometricCredentialKind,
    DeviceOperationalMode,
    EnrollmentModule,
    LaneType,
    PresenceState,
    PunchDecision,
    ResidencyType,
    StationCategory,
    SystemRole,
    VerificationMethod,
)
from shared_contracts.schemas import APPROVER_ACTION_PASS
from simulators.essl_38_fleet_sim import SimulatedEarthFaceTerminal
from simulators.station_topology import build_afs_sulur_38_topology

_IST_TZ = ZoneInfo("Asia/Kolkata")


def _has_alembic() -> bool:
    return importlib.util.find_spec("alembic") is not None


@pytest.fixture
async def station_desk_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager, CryptoVault]]:
    """Spin up Core Server with Pass Section Desk (PASS_SECTION) + G2_MAIN + G5_TECH."""
    db_path = tmp_path / "station_desk_upgrade.db"
    settings = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}",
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
                    service_no="VER-01",
                    rank="Sqn Ldr",
                    full_name="A. KRISHNAN",
                    role=SystemRole.PASS_AUTHORIZER,
                    password_hash=fast_password_hasher("Verifier!123"),
                    can_approve_passes=True,
                    device_pin=90001,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="CLERK-01",
                    rank="Cpl",
                    full_name="PASS CLERK",
                    role=SystemRole.DATA_FEEDER,
                    password_hash=fast_password_hasher("Clerk!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-001",
                    mac_address=build_afs_sulur_38_topology()[0].mac_address,
                    display_name="Pass Section Desk 01",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PASS_COUNTER,
                    operational_mode=DeviceOperationalMode.ENROLLMENT_DESK,
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-003",
                    mac_address="74:A2:35:B0:01:03",
                    display_name="Main Gate FRT 1",
                    gate_id="G2_MAIN",
                    lane_type=LaneType.PEDESTRIAN,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-015",
                    mac_address="74:A2:35:B0:01:15",
                    display_name="Tech Gate FRT 1",
                    gate_id="G5_TECH",
                    lane_type=LaneType.PEDESTRIAN,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    is_enabled=True,
                ),
            ]
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    vault: CryptoVault = app.state.vault
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield (client, infra, vault)
    finally:
        await infra.close()


async def _login(client: httpx.AsyncClient, service_no: str, password: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": password},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _mint_ticket(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    *,
    approver_service_no: str | None = None,
) -> str:
    body: dict[str, object] = {
        "device_serial": "ESSL-SULUR-001",
        "verify_method": VerificationMethod.FACE.value,
        "action": APPROVER_ACTION_PASS,
    }
    if approver_service_no is not None:
        body["approver_service_no"] = approver_service_no
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json=body,
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["ticket"])


@pytest.mark.skipif(not _has_alembic(), reason="alembic package not installed")
def test_alembic_0011_remaps_g1_pass_rows_and_adds_operator_and_doc_tables(
    tmp_path: Path,
) -> None:
    """Verify Alembic 0011 remaps legacy G1_PASS rows cleanly and creates new tables."""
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
    modules = []
    for idx, fname in enumerate(filenames, start=1):
        spec = importlib.util.spec_from_file_location(f"m00{idx:02d}_t11c", versions_dir / fname)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0011.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in modules[:-1]:
                    mod.upgrade()

                # Seed legacy G1_PASS rows across affected tables before applying 0011
                now_iso = datetime.now(UTC).isoformat()
                conn.execute(
                    text(
                        "INSERT INTO devices "
                        "(id, serial_number, display_name, gate_id, lane_type, "
                        "operational_mode, dock_state, duplicate_cooldown_sec, attlog_stamp, "
                        "operlog_stamp, is_enabled, created_at, updated_at) "
                        "VALUES ('d1', 'ESSL-SULUR-001', 'Desk 1', 'G1_PASS', 'PASS_COUNTER', "
                        "'ENROLLMENT_DESK', 'OUTDOOR_MOUNTED', 60, '0', '0', 1, :t, :t)"
                    ),
                    {"t": now_iso},
                )
                conn.execute(
                    text(
                        "INSERT INTO gate_capability_profiles "
                        "(gate_id, posture_level, biometric_face_enabled, "
                        "biometric_finger_enabled, rfid_card_enabled, anpr_enforcement_enabled, "
                        "block_yellow_vehicles, tv_wall_broadcast_enabled, "
                        "time_window_check_enabled, random_ba_check_pct, "
                        "updated_by_service_no, updated_at) "
                        "VALUES ('G1_PASS', 'LEVEL_1_NORMAL', 1, 1, 1, 0, 0, 0, 1, 5, "
                        "'CMD', :t)"
                    ),
                    {"t": now_iso},
                )
                conn.execute(
                    text(
                        "INSERT INTO workstation_nodes "
                        "(id, workstation_code, display_name, assigned_gate_id, is_hot_standby, "
                        "operating_mode, software_version, outbox_pending_count, is_enabled, "
                        "registered_by_service_no, created_at, updated_at) "
                        "VALUES ('wn1', 'WKS-PASS-1', 'Pass Desk Wks', 'G1_PASS', 1, "
                        "'LAN_ONLINE', '0.8.5', 0, 1, 'CMD', :t, :t)"
                    ),
                    {"t": now_iso},
                )

                modules[-1].upgrade()

            insp = inspect(conn)
            table_names = set(insp.get_table_names())
            assert {"operator_biometric_credentials", "identity_documents"} <= table_names

            dev_gate = conn.execute(
                text("SELECT gate_id FROM devices WHERE id = 'd1'")
            ).scalar_one()
            assert dev_gate == "PASS_SECTION"

            prof_gate = conn.execute(
                text("SELECT gate_id FROM gate_capability_profiles WHERE gate_id = 'G1_TRICHY'")
            ).scalar_one()
            assert prof_gate == "G1_TRICHY"

            wks_gate = conn.execute(
                text("SELECT assigned_gate_id FROM workstation_nodes WHERE id = 'wn1'")
            ).scalar_one()
            assert wks_gate == "PASS_SECTION"

            # Verify clean downgrade preserves reversibility
            with Operations.context(ctx):
                modules[-1].downgrade()
            insp_after = inspect(conn)
            assert "operator_biometric_credentials" not in insp_after.get_table_names()
            assert "identity_documents" not in insp_after.get_table_names()
    finally:
        engine.dispose()


async def test_pass_section_not_a_gate_and_auto_in_online_and_offline(
    station_desk_env: tuple[httpx.AsyncClient, InfraManager, CryptoVault],
) -> None:
    """Reject PASS_SECTION in gate checklists; enroll & Pass Section punches keep holders IN."""
    client, infra, _vault = station_desk_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    today_ist = datetime.now(_IST_TZ).date()
    valid_from = today_ist.isoformat()
    valid_until = (today_ist + timedelta(days=90)).isoformat()

    # 1. Topology uses PASS_SECTION (not G1_PASS) and G1_TRICHY
    topo = build_afs_sulur_38_topology()
    pass_specs = [d for d in topo if d.gate_id == "PASS_SECTION"]
    assert len(pass_specs) == 2
    assert all(d.gate_id != "G1_PASS" for d in topo)

    # 2. GatePermissionInput must reject PASS_SECTION and legacy G1_PASS
    for bad_gate in ("PASS_SECTION", "G1_PASS"):
        ticket = await _mint_ticket(client, admin_hdrs)
        bad_resp = await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": ticket},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "service_or_emp_no": "MES-REJECT-1",
                "rank_or_title": "Mason",
                "full_name": "REJECT PASS GATE TEST",
                "unit_or_org": "MES SULUR",
                "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
                "valid_from": valid_from,
                "valid_until": valid_until,
                "gate_permissions": [{"gate_id": bad_gate}],
            },
        )
        assert bad_resp.status_code == 422

    # 3. Enrolling an outsider contractor while PASS_SECTION desk is present counts them INSIDE
    t_ok = await _mint_ticket(client, admin_hdrs, approver_service_no="VER-01")
    ok_resp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_ok},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "service_or_emp_no": "MES-9001",
            "rank_or_title": "Electrician",
            "full_name": "PASS SECTION HOLDER",
            "unit_or_org": "MES SULUR",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}, {"gate_id": "G5_TECH"}],
        },
    )
    assert ok_resp.status_code == 201, ok_resp.text
    holder = ok_resp.json()
    assert holder["presence_state"] == PresenceState.INSIDE.value
    assert holder["last_gate_id"] == "PASS_SECTION"
    assert holder["approval_lineage"]["created_approval"]["approver_service_no"] == "VER-01"
    holder_pin = holder["device_pin"]

    # 4. Subsequent punch on Pass Section FRT (ESSL-SULUR-001) keeps holder INSIDE (no flip OUT)
    punch_ts = (datetime.now(_IST_TZ) + timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S")
    adms_in = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-001", "table": "ATTLOG", "Stamp": "10"},
        content=f"{holder_pin}\t{punch_ts}\t0\t15\t0\t0\n",
    )
    assert adms_in.status_code == 200

    # Also test punching after resetting presence_state to OUTSIDE -> transitions INSIDE cleanly
    holder_uuid = UUID(holder["id"])
    async with infra.session_factory() as session:
        row = (
            await session.execute(select(IdentityProfile).where(IdentityProfile.id == holder_uuid))
        ).scalar_one()
        assert row.presence_state is PresenceState.INSIDE
        row.presence_state = PresenceState.OUTSIDE
        await session.commit()

    punch_ts2 = (datetime.now(_IST_TZ) + timedelta(minutes=4)).strftime("%Y-%m-%d %H:%M:%S")
    adms_in2 = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-001", "table": "ATTLOG", "Stamp": "11"},
        content=f"{holder_pin}\t{punch_ts2}\t0\t15\t0\t0\n",
    )
    assert adms_in2.status_code == 200
    async with infra.session_factory() as session:
        row2 = (
            await session.execute(select(IdentityProfile).where(IdentityProfile.id == holder_uuid))
        ).scalar_one()
        assert row2.presence_state is PresenceState.INSIDE
        txs = (
            (
                await session.execute(
                    select(GateTransaction)
                    .where(GateTransaction.identity_id == holder_uuid)
                    .order_by(GateTransaction.event_time.asc())
                )
            )
            .scalars()
            .all()
        )
        assert [tx.decision for tx in txs] == [
            PunchDecision.ACCEPTED_IN,
            PunchDecision.DUPLICATE_IGNORED,
            PunchDecision.ACCEPTED_IN,
        ]

    # 5. Live Presence Summary includes structured zone_occupancy and gate_occupancy
    summary_resp = await client.get("/api/v1/command/presence-summary", headers=admin_hdrs)
    assert summary_resp.status_code == 200
    summary = summary_resp.json()
    assert set(summary["zone_occupancy"]) == {
        "ZONE_A_DOMESTIC",
        "SCHOOL_AMBER",
        "ZONE_BC_TECHNICAL",
        "QRT_PATROL",
    }
    assert summary["gate_occupancy"]["PASS_SECTION"]["inside_now"] >= 1
    assert summary["gate_occupancy"]["G2_MAIN"]["active_frts"] == 1


async def test_timed_frt_capture_instant_cancel_clear_and_verifying_officers(
    station_desk_env: tuple[httpx.AsyncClient, InfraManager, CryptoVault],
) -> None:
    """Exercise timed FRT enroll/poll/cancel, clear & re-register, and Verifying Officers API."""
    client, infra, vault = station_desk_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    clerk_hdrs = await _login(client, "CLERK-01", "Clerk!123")
    today_ist = datetime.now(_IST_TZ).date()

    # Enroll identity for FRT timed capture tests
    t_en = await _mint_ticket(client, admin_hdrs)
    res = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_en},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "service_or_emp_no": "MES-FRT-1",
            "rank_or_title": "Fitter",
            "full_name": "FRT SUBJECT ONE",
            "unit_or_org": "MES SULUR",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": today_ist.isoformat(),
            "valid_until": (today_ist + timedelta(days=60)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert res.status_code == 201
    identity_id = res.json()["id"]
    identity_pin = res.json()["device_pin"]

    # 1. Start 60s capture on Pass Desk and verify initial enroll-status
    since_ts = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    trig = await client.post(
        "/api/v1/adms/devices/ESSL-SULUR-001/trigger-enroll",
        headers=clerk_hdrs,
        json={"identity_id": identity_id, "bio_type": 9, "slot_no": 0, "overwrite": True},
    )
    assert trig.status_code == 200

    status_before = await client.get(
        "/api/v1/adms/devices/ESSL-SULUR-001/enroll-status",
        headers=clerk_hdrs,
        params={"identity_id": identity_id, "since": since_ts},
    )
    assert status_before.status_code == 200
    assert status_before.json()["face_enrolled"] is False
    assert status_before.json()["captured_since_start"] is False

    # 2. Simulate terminal pushing BIODATA Type=9 -> re-poll detects capture -> instant cancel
    face_b64 = base64.b64encode(b"FACE_BIODATA_TEST_" * 12).decode("ascii")
    biodata_push = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-001", "table": "BIODATA", "Stamp": "201"},
        content=(
            f"BIODATA Pin={identity_pin}\tNo=0\tIndex=0\tValid=1\tDuress=0\t"
            f"Type=9\tMajorVer=5\tMinorVer=8\tFormat=0\tTmp={face_b64}\n"
        ),
    )
    assert biodata_push.status_code == 200

    status_after = await client.get(
        "/api/v1/adms/devices/ESSL-SULUR-001/enroll-status",
        headers=clerk_hdrs,
        params={"identity_id": identity_id, "since": since_ts},
    )
    assert status_after.status_code == 200
    assert status_after.json()["face_enrolled"] is True
    assert status_after.json()["captured_since_start"] is True
    assert (
        BiometricCredentialKind.VISIBLE_FACE_BIODATA.value in status_after.json()["captured_kinds"]
    )

    cancel_resp = await client.post(
        "/api/v1/adms/devices/ESSL-SULUR-001/cancel-enroll",
        headers=clerk_hdrs,
        json={"identity_id": identity_id, "reason": "COMPLETED_INSTANT_CLOSE"},
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["cancel_cmd_id"] is not None

    # Simulator executes queued CANCEL_ENROLL cleanly with ACK=0
    sim = SimulatedEarthFaceTerminal(build_afs_sulur_38_topology()[0], client)
    ack_res = await sim._execute_command_line(f"C:999:CANCEL_ENROLL\tPIN={identity_pin}")
    assert ack_res["return_code"] == 0

    # 3. Clear face credentials so pass holder can clean & re-register
    clear_resp = await client.delete(
        f"/api/v1/biometrics/identities/{identity_id}/credentials",
        headers=clerk_hdrs,
        params={"factor": "face"},
    )
    assert clear_resp.status_code == 200
    assert clear_resp.json()["cleared_count"] == 1
    assert clear_resp.json()["queued_delete_commands"] >= 1

    async with infra.session_factory() as session:
        remaining = (
            (
                await session.execute(
                    select(BiometricCredential).where(
                        BiometricCredential.identity_id == UUID(identity_id)
                    )
                )
            )
            .scalars()
            .all()
        )
        assert remaining == []

    # 4. Verifying Officers CRUD + Face & Finger FRT enrollment + clear
    create_op = await client.post(
        "/api/v1/operators",
        headers=admin_hdrs,
        json={
            "service_no": "VER-99",
            "rank": "Wg Cdr",
            "full_name": "ANITA RAO",
            "role": SystemRole.PASS_AUTHORIZER.value,
            "password": "AnitaPass!23",
            "can_approve_passes": True,
            "enroll_on_frt": True,
        },
    )
    assert create_op.status_code == 201, create_op.text
    verifier = create_op.json()
    verifier_id = verifier["id"]
    verifier_pin = verifier["device_pin"]
    assert verifier_pin is not None and verifier_pin >= 90002

    # Duplicate officer service_no -> 409 Conflict
    dup_op = await client.post(
        "/api/v1/operators",
        headers=admin_hdrs,
        json={
            "service_no": "VER-99",
            "rank": "Wg Cdr",
            "full_name": "ANITA RAO",
            "role": SystemRole.PASS_AUTHORIZER.value,
            "password": "AnitaPass!23",
            "can_approve_passes": True,
            "enroll_on_frt": True,
        },
    )
    assert dup_op.status_code == 409

    list_ops = await client.get(
        "/api/v1/operators",
        headers=clerk_hdrs,
        params={"approvers_only": True},
    )
    assert list_ops.status_code == 200
    assert any(op["service_no"] == "VER-99" for op in list_ops.json())

    # Trigger operator Face + Finger capture, push ADMS BIODATA + FP, then list/clear
    op_trig = await client.post(
        f"/api/v1/operators/{verifier_id}/trigger-enroll",
        headers=clerk_hdrs,
        json={"device_serial": "ESSL-SULUR-001", "bio_type": 9, "slot_no": 0, "overwrite": True},
    )
    assert op_trig.status_code == 200

    fp_b64 = base64.b64encode(b"VERIFIER_FP_" * 12).decode("ascii")
    op_face_push = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-001", "table": "BIODATA", "Stamp": "205"},
        content=(
            f"BIODATA Pin={verifier_pin}\tNo=0\tIndex=0\tValid=1\tDuress=0\t"
            f"Type=9\tMajorVer=5\tMinorVer=8\tFormat=0\tTmp={face_b64}\n"
        ),
    )
    assert op_face_push.status_code == 200
    op_fp_push = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-001", "table": "OPERLOG", "Stamp": "206"},
        content=f"FP PIN={verifier_pin}\tFID=0\tSize=144\tValid=1\tTMP={fp_b64}\n",
    )
    assert op_fp_push.status_code == 200

    op_status = await client.get(
        "/api/v1/adms/devices/ESSL-SULUR-001/enroll-status",
        headers=clerk_hdrs,
        params={"operator_id": verifier_id},
    )
    assert op_status.status_code == 200
    assert op_status.json()["face_enrolled"] is True
    assert op_status.json()["fingerprint_enrolled"] is True

    op_creds = await client.get(f"/api/v1/operators/{verifier_id}/biometrics", headers=clerk_hdrs)
    assert op_creds.status_code == 200
    assert len(op_creds.json()) == 2

    op_cancel = await client.post(
        f"/api/v1/operators/{verifier_id}/cancel-enroll",
        headers=clerk_hdrs,
        params={"device_serial": "ESSL-SULUR-001", "reason": "COMPLETED_INSTANT_CLOSE"},
    )
    assert op_cancel.status_code == 200

    op_clear_face = await client.delete(
        f"/api/v1/operators/{verifier_id}/biometrics",
        headers=clerk_hdrs,
        params={"factor": "face"},
    )
    assert op_clear_face.status_code == 200
    assert op_clear_face.json()["cleared_count"] == 1

    async with infra.session_factory() as session:
        op_rows = (
            (
                await session.execute(
                    select(OperatorBiometricCredential).where(
                        OperatorBiometricCredential.operator_id == UUID(verifier_id)
                    )
                )
            )
            .scalars()
            .all()
        )
        assert [r.credential_kind for r in op_rows] == [BiometricCredentialKind.FINGERPRINT_TMP]

    # 5. Supporting Documents upload (encrypted at rest), inline preview bytes & delete
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"SCAN_ORDER_PAGE_1" * 8
    up_doc = await client.post(
        f"/api/v1/identities/{identity_id}/documents",
        headers=clerk_hdrs,
        json={
            "doc_title": "Sponsor Posting Order",
            "doc_kind": "JOINING_ORDER",
            "original_filename": 'Posting"Order.png',
            "mime_type": "image/png",
            "content_b64": base64.b64encode(png_bytes).decode("ascii"),
        },
    )
    assert up_doc.status_code == 201, up_doc.text
    doc_id = up_doc.json()["id"]

    async with infra.session_factory() as session:
        stored_doc = (
            await session.execute(
                select(IdentityDocument).where(IdentityDocument.id == UUID(doc_id))
            )
        ).scalar_one()
        assert stored_doc.content_encrypted.startswith("v1:k1:")
        assert vault.decrypt_str(
            stored_doc.content_encrypted,
            aad_context=f"identity_doc:{identity_id}:{doc_id}",
        ) == base64.b64encode(png_bytes).decode("ascii")

    docs_list = await client.get(f"/api/v1/identities/{identity_id}/documents", headers=clerk_hdrs)
    assert docs_list.status_code == 200
    assert len(docs_list.json()) == 1

    doc_content = await client.get(
        f"/api/v1/identities/{identity_id}/documents/{doc_id}/content",
        headers=clerk_hdrs,
    )
    assert doc_content.status_code == 200
    assert doc_content.content == png_bytes
    assert doc_content.headers["cache-control"] == "no-store"

    # Empty upload rejected (422) and missing document download/delete returns 404
    empty_up = await client.post(
        f"/api/v1/identities/{identity_id}/documents",
        headers=clerk_hdrs,
        json={
            "doc_title": "Empty",
            "doc_kind": "SUPPORTING_DOC",
            "original_filename": "empty.png",
            "mime_type": "image/png",
            "content_b64": "",
        },
    )
    assert empty_up.status_code == 422
    assert (
        await client.get(
            f"/api/v1/identities/{identity_id}/documents/{uuid4()}/content",
            headers=clerk_hdrs,
        )
    ).status_code == 404

    del_doc = await client.delete(
        f"/api/v1/identities/{identity_id}/documents/{doc_id}",
        headers=admin_hdrs,
    )
    assert del_doc.status_code == 204

    # 6. Error branch coverage for operators & documents APIs
    assert (
        await client.get(f"/api/v1/operators/{uuid4()}/biometrics", headers=clerk_hdrs)
    ).status_code == 404
    assert (
        await client.delete(f"/api/v1/operators/{uuid4()}/biometrics", headers=clerk_hdrs)
    ).status_code == 404
    assert (
        await client.delete(
            f"/api/v1/identities/{identity_id}/documents/{uuid4()}",
            headers=admin_hdrs,
        )
    ).status_code == 404
    assert (
        await client.get(
            f"/api/v1/identities/{uuid4()}/documents",
            headers=clerk_hdrs,
        )
    ).status_code == 404

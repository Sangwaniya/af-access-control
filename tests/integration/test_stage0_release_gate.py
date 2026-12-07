"""Stage 0 (v0.1.0) end-to-end release gate integration test."""

from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.operator import SystemOperator
from core_server.security.auth_rbac import hash_password
from core_server.services.transaction_logger import TransactionLogger
from shared_contracts.enums import (
    PresenceState,
    PunchDecision,
    SystemRole,
    VerificationMethod,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_ACCESS_WINDOW,
    APPROVER_ACTION_PASS,
    ApproverStampRecord,
    evaluate_bidirectional_direction,
)
from simulators.essl_38_fleet_sim import ESSLFleetSimulator
from simulators.hardware_echo_probe import create_echo_probe_app
from simulators.station_topology import build_afs_sulur_38_topology


@pytest.fixture
async def stage0_apps(
    tmp_path: Path,
) -> AsyncIterator[tuple[httpx.AsyncClient, httpx.AsyncClient, InfraManager, TransactionLogger]]:
    """Boot core_server (aiosqlite) + hardware_echo_probe ASGI apps in-process."""
    db_path = tmp_path / "stage0_gate.db"
    probe_log = tmp_path / "stage0_probe.jsonl"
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
                    full_name="V. Subramanian",
                    role=SystemRole.MASTER_ADMIN,
                    password_hash=hash_password("AdminGate!123"),
                    can_approve_passes=True,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="AUTH-PASS-01",
                    rank="Sqn Ldr",
                    full_name="A. Krishnan",
                    role=SystemRole.PASS_AUTHORIZER,
                    password_hash=hash_password("Authorizer!123"),
                    can_approve_passes=True,
                    is_active=True,
                ),
            ]
        )
        await session.commit()

    core_app = create_app(settings=settings, infra=infra)
    probe_app = create_echo_probe_app(output_path=probe_log)

    core_transport = httpx.ASGITransport(app=core_app)
    probe_transport = httpx.ASGITransport(app=probe_app)
    try:
        async with (
            httpx.AsyncClient(
                transport=core_transport,
                base_url="http://core.local",
            ) as core_client,
            httpx.AsyncClient(
                transport=probe_transport,
                base_url="http://probe.local",
            ) as probe_client,
        ):
            yield (core_client, probe_client, infra, core_app.state.tx_logger)
    finally:
        await infra.close()


async def test_stage0_release_gate_end_to_end(
    stage0_apps: tuple[httpx.AsyncClient, httpx.AsyncClient, InfraManager, TransactionLogger],
    ist_zone: ZoneInfo,
) -> None:
    """Verify full Stage 0 gate: 38 FRTs, biometric ticket, ADMS window sync, scans & ledger."""
    core_client, probe_client, infra, tx_logger = stage0_apps

    admin_login = await core_client.post(
        "/api/v1/auth/login",
        json={"service_no": "CMD-ADMIN", "password": "AdminGate!123"},
    )
    assert admin_login.status_code == 200
    admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}

    auth_login = await core_client.post(
        "/api/v1/auth/login",
        json={"service_no": "AUTH-PASS-01", "password": "Authorizer!123"},
    )
    assert auth_login.status_code == 200
    auth_headers = {"Authorization": f"Bearer {auth_login.json()['access_token']}"}

    # 1. Register all 38 AFS Sulur station FRTs via POST /api/v1/devices
    topology = build_afs_sulur_38_topology()
    assert len(topology) == 38
    for idx, spec in enumerate(topology, start=1):
        reg_resp = await core_client.post(
            "/api/v1/devices",
            headers=admin_headers,
            json={
                "serial_number": spec.serial_number,
                "mac_address": spec.mac_address,
                "display_name": spec.display_name,
                "gate_id": spec.gate_id,
                "lane_type": spec.lane_type.value,
                "operational_mode": spec.operational_mode.value,
                "duplicate_cooldown_sec": spec.duplicate_cooldown_sec,
                "last_known_ip": f"10.43.10.{idx}",
            },
        )
        assert reg_resp.status_code == 201

    devices_list = await core_client.get("/api/v1/devices", headers=auth_headers)
    assert devices_list.status_code == 200
    assert len(devices_list.json()) == 38

    enroll_gate_sn = "ESSL-SULUR-001"
    main_gate_sn = "ESSL-SULUR-003"

    # 2. Mint live FACE approver ticket on PASS_SECTION and create GateAccessWindow (08:00-17:50)
    win_ticket_resp = await core_client.post(
        "/api/v1/auth/approver-tickets",
        headers=auth_headers,
        json={
            "device_serial": enroll_gate_sn,
            "verify_method": VerificationMethod.FACE.value,
            "action": APPROVER_ACTION_ACCESS_WINDOW,
        },
    )
    assert win_ticket_resp.status_code == 200
    win_ticket = win_ticket_resp.json()["ticket"]

    window_resp = await core_client.post(
        "/api/v1/access-windows",
        headers={**admin_headers, "X-Approver-Biometric-Ticket": win_ticket},
        json={
            "window_code": "DAY_CONTRACTOR_0800_1750",
            "adms_timezone_id": 1,
            "display_name": "0800-1750 Main Gate Access Window",
            "start_time_ist": "08:00:00",
            "end_time_ist": "17:50:00",
            "allowed_weekdays": [0, 1, 2, 3, 4, 5],
            "allowed_gate_ids": ["G2_MAIN"],
        },
    )
    assert window_resp.status_code == 201
    adms_tz_cmd = window_resp.json()["adms_command_preview"]
    assert adms_tz_cmd.startswith("C:1:DATA UPDATE timezone\tTimezoneId=1\t")
    assert "MonTime1=52430550" in adms_tz_cmd

    # 3. Connect 38-terminal fleet simulator and sync exact ADMS window + user onto G2_MAIN FRT
    fleet = ESSLFleetSimulator(probe_client, specs=topology)
    handshakes = await fleet.handshake_all()
    assert len(handshakes) == 38

    tz_payload = adms_tz_cmd.split(":", 2)[2]
    await probe_client.post(f"/probe/commands/{main_gate_sn}", json={"preset": "sync_test_user"})
    await probe_client.post(f"/probe/commands/{main_gate_sn}", json={"raw_payload": tz_payload})
    await probe_client.post(f"/probe/commands/{main_gate_sn}", json={"preset": "authorize_pin_tz1"})

    main_terminal = fleet.get_terminal(main_gate_sn)
    cmd_results = await main_terminal.poll_commands_once()
    assert len(cmd_results) == 4
    assert all(res["return_code"] == 0 for res in cmd_results)

    in_window_ts = datetime(2026, 12, 7, 9, 15, 0, tzinfo=ist_zone)
    off_window_ts = datetime(2026, 12, 7, 21, 30, 0, tzinfo=ist_zone)
    assert await main_terminal.simulate_scan(100001, 15, in_window_ts) == "GREEN_ACCEPTED"
    assert await main_terminal.simulate_scan(100001, 15, off_window_ts) == "RED_UNAUTHORIZED"

    # 4. Mint live FACE Pass Gate ticket and record transactions via TransactionLogger
    enroll_ticket_resp = await core_client.post(
        "/api/v1/auth/approver-tickets",
        headers=auth_headers,
        json={
            "device_serial": enroll_gate_sn,
            "verify_method": VerificationMethod.FACE.value,
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert enroll_ticket_resp.status_code == 200
    approver_stamp = ApproverStampRecord.model_validate(enroll_ticket_resp.json()["approver_stamp"])

    contractor_id = uuid4()
    enroll_ts = datetime(2026, 12, 7, 8, 5, 0, tzinfo=ist_zone)
    dup_ts = in_window_ts + timedelta(seconds=25)
    out_ts = in_window_ts + timedelta(seconds=90)

    dup_decision, dup_state = evaluate_bidirectional_direction(
        current_state=PresenceState.INSIDE,
        last_accepted_at=in_window_ts,
        event_time=dup_ts,
        cooldown_sec=main_terminal.spec.duplicate_cooldown_sec,
    )
    assert dup_decision is PunchDecision.DUPLICATE_IGNORED
    assert dup_state is PresenceState.INSIDE

    out_decision, out_state = evaluate_bidirectional_direction(
        current_state=PresenceState.INSIDE,
        last_accepted_at=in_window_ts,
        event_time=out_ts,
        cooldown_sec=main_terminal.spec.duplicate_cooldown_sec,
    )
    assert out_decision is PunchDecision.ACCEPTED_OUT
    assert out_state is PresenceState.OUTSIDE

    async with infra.session_factory() as session:
        await tx_logger.log_transaction(
            session,
            event_time=enroll_ts,
            device_serial=enroll_gate_sn,
            device_display_name="Pass Gate Counter 1",
            gate_id="PASS_SECTION",
            device_pin=100001,
            verify_method=VerificationMethod.FACE,
            decision=PunchDecision.ACCEPTED_IN,
            resulting_presence=PresenceState.INSIDE,
            identity_id=contractor_id,
            service_no_snapshot="CON-100001.C",
            full_name_snapshot="WG CDR TEST",
            category_snapshot="CONTRACTOR",
            approver_lineage=approver_stamp,
        )
        await tx_logger.log_transaction(
            session,
            event_time=dup_ts,
            device_serial=main_gate_sn,
            device_display_name=main_terminal.spec.display_name,
            gate_id="G2_MAIN",
            device_pin=100001,
            verify_method=VerificationMethod.FACE,
            decision=dup_decision,
            resulting_presence=dup_state,
            identity_id=contractor_id,
        )
        await tx_logger.log_transaction(
            session,
            event_time=out_ts,
            device_serial=main_gate_sn,
            device_display_name=main_terminal.spec.display_name,
            gate_id="G2_MAIN",
            device_pin=100001,
            verify_method=VerificationMethod.FACE,
            decision=out_decision,
            resulting_presence=out_state,
            identity_id=contractor_id,
        )
        await tx_logger.log_transaction(
            session,
            event_time=off_window_ts,
            device_serial=main_gate_sn,
            device_display_name=main_terminal.spec.display_name,
            gate_id="G2_MAIN",
            device_pin=100001,
            verify_method=VerificationMethod.FACE,
            decision=PunchDecision.DENIED_TIME_WINDOW,
            resulting_presence=PresenceState.OUTSIDE,
            identity_id=contractor_id,
        )
        await session.commit()

    tx_list_resp = await core_client.get(
        "/api/v1/audit/transactions",
        headers=admin_headers,
        params={"identity_id": str(contractor_id)},
    )
    assert tx_list_resp.status_code == 200
    assert len(tx_list_resp.json()) == 4

    # 5. Assert hash-chain integrity across logins + 38 devices + tickets + access window
    verify_resp = await core_client.get("/api/v1/audit/verify-chain", headers=admin_headers)
    assert verify_resp.status_code == 200
    verify_body = verify_resp.json()
    assert verify_body["valid"] is True
    assert verify_body["corrupted_seq_no"] is None
    assert verify_body["latest_entry_hash"] is not None
    # 2 logins + 38 device registrations + 2 ticket mints + 1 access window = 43 audit records
    assert verify_body["checked_count"] == 43

    probe_summary = (await probe_client.get("/probe/summary")).json()
    assert len(probe_summary["serial_numbers"]) == 38
    assert probe_summary["table_counts"]["ATTLOG"] == 1
    assert probe_summary["verify_modes"] == [15]
    assert all(ack["Return"] == 0 for ack in probe_summary["command_acks"])

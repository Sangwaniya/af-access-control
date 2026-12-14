"""End-to-end ADMS wire integration tests with 38-FRT simulator (ZAM70-NF70VA-3.4.13)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.biometric import BiometricCredential
from core_server.models.identity import DevicePinAllocator
from core_server.models.operator import SystemOperator
from shared_contracts.enums import (
    BiometricCredentialKind,
    BreathalyzerResult,
    DeviceCommandStatus,
    DeviceDockState,
    EnrollmentModule,
    IdentityStatus,
    LateExitActionMode,
    PresenceState,
    PunchDecision,
    ResidencyType,
    StationCategory,
    SystemRole,
    VerificationMethod,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_ACCESS_WINDOW,
    APPROVER_ACTION_POLICY_GOVERNANCE,
)
from simulators.essl_38_fleet_sim import SimulatedEarthFaceTerminal
from simulators.station_topology import build_afs_sulur_38_topology

_IST_TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture
async def live_adms_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager]]:
    """Boot Core Server with seeded Command Admin, Clerk, Sentry, and Approver PIN 100001."""
    db_path = tmp_path / "adms_live_38_flow.db"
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
                    service_no="28491-F",
                    rank="Wg Cdr",
                    full_name="WG CDR SHARMA",
                    role=SystemRole.PASS_AUTHORIZER,
                    password_hash=fast_password_hasher("Sharma!123"),
                    can_approve_passes=True,
                    device_pin=100001,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="FEEDER-01",
                    rank="Sgt",
                    full_name="SGT PASS CLERK",
                    role=SystemRole.DATA_FEEDER,
                    password_hash=fast_password_hasher("Feeder!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="SENTRY-01",
                    rank="Cpl",
                    full_name="CPL GATE SENTRY",
                    role=SystemRole.GATE_SENTRY,
                    password_hash=fast_password_hasher("Sentry!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
            ]
        )
        # Reserve 100001 for WG CDR SHARMA so first enrolled pass holder gets 100002
        session.add(DevicePinAllocator(singleton_id=1, last_allocated_pin=100001))
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://core.local") as client:
            yield (client, infra)
    finally:
        await infra.close()


async def _login(client: httpx.AsyncClient, service_no: str, password: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": password},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_adms_live_38_fleet_wire_flow(
    live_adms_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify full ADMS wire flow: live approver scan, ENROLL_BIO, 60s gate, Gumti, QRT sync."""
    client, infra = live_adms_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    sharma_hdrs = await _login(client, "28491-F", "Sharma!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")

    # 1. Register key station terminals across the 38-FRT topology
    topology = build_afs_sulur_38_topology()
    specs_by_sn = {spec.serial_number: spec for spec in topology}
    selected_serials = (
        "ESSL-SULUR-001",  # Pass Gate Counter 1 (PASS_GATE_ENROLL_IN)
        "ESSL-SULUR-003",  # Main Gate - Car Lane 1 (BIDIRECTIONAL_GATE)
        "ESSL-SULUR-015",  # Technical Area Gate - Car Lane 1 (BIDIRECTIONAL_GATE)
        "ESSL-SULUR-026",  # Tarang Shakti Emergency Gate (DORMANT_STANDBY)
        "ESSL-SULUR-027",  # DSC QRT Handheld 01 (HANDHELD_ROAMING)
    )
    for idx, sn in enumerate(selected_serials, start=1):
        spec = specs_by_sn[sn]
        r_dev = await client.post(
            "/api/v1/devices",
            headers=admin_hdrs,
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
        assert r_dev.status_code == 201, r_dev.text

    # Connect SimulatedEarthFaceTerminal instances in exact ZAM70-NF70VA-3.4.13 dialect
    pass_gate_term = SimulatedEarthFaceTerminal(
        spec=specs_by_sn["ESSL-SULUR-001"],
        client=client,
        ip_address="10.43.10.1",
        use_aspx=True,
        device_type="att",
        pushver="2.4.1",
    )
    main_gate_term = SimulatedEarthFaceTerminal(
        spec=specs_by_sn["ESSL-SULUR-003"],
        client=client,
        ip_address="10.43.10.2",
        use_aspx=True,
        device_type="att",
        pushver="2.4.1",
    )
    tech_gate_term = SimulatedEarthFaceTerminal(
        spec=specs_by_sn["ESSL-SULUR-015"],
        client=client,
        ip_address="10.43.10.3",
        use_aspx=True,
        device_type="att",
        pushver="2.4.1",
    )
    tarang_term = SimulatedEarthFaceTerminal(
        spec=specs_by_sn["ESSL-SULUR-026"],
        client=client,
        ip_address="10.43.10.4",
        use_aspx=True,
        device_type="att",
        pushver="2.4.1",
    )
    qrt_handheld = SimulatedEarthFaceTerminal(
        spec=specs_by_sn["ESSL-SULUR-027"],
        client=client,
        ip_address="10.43.10.5",
        network_online=False,
        use_aspx=True,
        device_type="att",
        pushver="2.4.1",
    )

    for term in (pass_gate_term, main_gate_term, tech_gate_term, tarang_term):
        opts = await term.handshake()
        assert opts["TimeZone"] == "330"
        assert opts["DuplicatePunchInterval"] == "1"
        assert (await term.ping()).status_code == 200
    # Clear initial sync_pending_gate_purge barrier on PASS_SECTION desk after operator USERINFO queue
    await pass_gate_term.poll_commands_once()

    # Create Contractor Day window (08:00-17:50 Mon-Sat on G2_MAIN + G5_TECH)
    win_ticket_resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=admin_hdrs,
        json={
            "device_serial": "ESSL-SULUR-001",
            "verify_method": VerificationMethod.FACE.value,
            "action": APPROVER_ACTION_ACCESS_WINDOW,
        },
    )
    assert win_ticket_resp.status_code == 200
    win_resp = await client.post(
        "/api/v1/access-windows",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": win_ticket_resp.json()["ticket"]},
        json={
            "window_code": "CONTRACTOR_0800_1750",
            "adms_timezone_id": 1,
            "display_name": "0800-1750 Contractor Shift",
            "start_time_ist": "08:00:00",
            "end_time_ist": "17:50:00",
            "allowed_weekdays": [0, 1, 2, 3, 4, 5],
            "allowed_gate_ids": ["G2_MAIN", "G5_TECH"],
        },
    )
    assert win_resp.status_code == 201

    # 2. Live Physical Approver Flow (RFID_CARD VerifyMode=4 MUST NOT mint ticket; FACE=15 MUST)
    pass_gate_term.users[100001] = {"name": "WG CDR SHARMA"}
    t_now_ist = datetime.now(_IST_TZ).replace(microsecond=0)

    rfid_res = await pass_gate_term.simulate_scan(100001, 4, t_now_ist - timedelta(seconds=70))
    assert rfid_res == "GREEN_ACCEPTED"
    desk_after_rfid = await client.get(
        "/api/v1/adms/desks/ESSL-SULUR-001/latest-approver-ticket",
        headers=feeder_hdrs,
    )
    assert desk_after_rfid.status_code == 200
    assert desk_after_rfid.json()["available"] is False

    face_res = await pass_gate_term.simulate_scan(100001, 15, t_now_ist)
    assert face_res == "GREEN_ACCEPTED"
    desk_after_face = await client.get(
        "/api/v1/adms/desks/ESSL-SULUR-001/latest-approver-ticket",
        headers=feeder_hdrs,
    )
    assert desk_after_face.status_code == 200
    desk_body = desk_after_face.json()
    assert desk_body["available"] is True
    assert desk_body["approver_stamp"]["approver_service_no"] == "28491-F"
    assert desk_body["approver_stamp"]["verify_method"] == VerificationMethod.FACE.value
    live_ticket = str(desk_body["ticket"])

    today_ist = t_now_ist.date()
    enroll_resp = await client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": live_ticket},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-SUP",
            "service_or_emp_no": "104",
            "full_name": "SUPERVISOR RAMESH",
            "unit_or_org": "MES SULUR",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": (today_ist - timedelta(days=2)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [
                {"gate_id": "G2_MAIN", "window_code": "CONTRACTOR_0800_1750"},
                {"gate_id": "G5_TECH", "window_code": "CONTRACTOR_0800_1750"},
            ],
        },
    )
    assert enroll_resp.status_code == 201, enroll_resp.text
    contractor = enroll_resp.json()
    contractor_id = UUID(contractor["id"])
    contractor_pin = int(contractor["device_pin"])
    assert contractor["display_pass_code"] == "MES-SUP-104"  # noqa: S105
    assert contractor_pin == 100002
    assert contractor["presence_state"] == PresenceState.INSIDE.value
    assert contractor["last_gate_id"] == "PASS_SECTION"

    # 3. Remote Camera Trigger (ENROLL_BIO) & Automatic Fan-Out
    trig_resp = await client.post(
        "/api/v1/adms/devices/ESSL-SULUR-001/trigger-enroll",
        headers=feeder_hdrs,
        json={"identity_id": str(contractor_id), "bio_type": 9, "slot_no": 0, "overwrite": True},
    )
    assert trig_resp.status_code == 200, trig_resp.text
    assert trig_resp.json()["queued_commands"] == 2

    # Pass Gate polls /getrequest.aspx, executes CLEAR_LOG + USERINFO + ENROLL_BIO, pushes BIODATA + BIOPHOTO
    pass_gate_cmds = await pass_gate_term.poll_commands_once()
    assert len(pass_gate_cmds) == 3
    assert {"CLEAR_LOG", "DATA", "ENROLL_BIO"}.issubset({item["cmd"] for item in pass_gate_cmds})
    assert all(item["return_code"] == 0 for item in pass_gate_cmds)
    assert (contractor_pin, 9) in pass_gate_term.bio_templates

    async with infra.session_factory() as session:
        stored_creds = (
            (
                await session.execute(
                    select(BiometricCredential).where(
                        BiometricCredential.identity_id == contractor_id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {c.credential_kind for c in stored_creds} == {
            BiometricCredentialKind.VISIBLE_FACE_BIODATA,
            BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO,
        }
        assert all(c.template_encrypted.startswith("v1:k1:") for c in stored_creds)

    # Main Gate and Tech Gate poll /iclock/getrequest.aspx -> ACKED_OK
    main_cmds = await main_gate_term.poll_commands_once()
    tech_cmds = await tech_gate_term.poll_commands_once()
    assert len(main_cmds) >= 3
    assert len(tech_cmds) >= 3
    assert all(item["return_code"] == 0 for item in main_cmds)
    assert all(item["return_code"] == 0 for item in tech_cmds)
    assert contractor_pin in main_gate_term.users
    assert contractor_pin in tech_gate_term.users
    assert (contractor_pin, 9) in main_gate_term.bio_templates
    assert (contractor_pin, 9) in tech_gate_term.bio_templates

    # Offline QRT Handheld 01 still has PENDING commands in queue
    queues_resp = await client.get("/api/v1/adms/queues", headers=admin_hdrs)
    assert queues_resp.status_code == 200
    queues_by_sn = {row["serial_number"]: row for row in queues_resp.json()}
    assert queues_by_sn["ESSL-SULUR-003"]["acked_ok_count"] >= 3
    assert queues_by_sn["ESSL-SULUR-015"]["acked_ok_count"] >= 3
    assert queues_by_sn["ESSL-SULUR-027"]["pending_count"] >= 3

    # 4. 60-Second Bidirectional Gate + Time-Window + Dormant Gate + Gumti Dock + MAC Spoof
    last_punch_utc = datetime.fromisoformat(contractor["last_accepted_punch_at"])
    assert last_punch_utc.tzinfo is not None

    days_until_mon = (0 - today_ist.weekday()) % 7 or 7
    next_monday = today_ist + timedelta(days=days_until_mon)

    # Monday 08:25 IST on Main Gate -> ACCEPTED_OUT (from Pass Gate INSIDE), flips to OUTSIDE
    mon_0825 = datetime(
        next_monday.year, next_monday.month, next_monday.day, 8, 25, 0, tzinfo=_IST_TZ
    )
    await main_gate_term.simulate_scan(contractor_pin, 15, mon_0825)
    after_first_out = (
        await client.get(f"/api/v1/identities/{contractor_id}", headers=admin_hdrs)
    ).json()
    assert after_first_out["presence_state"] == PresenceState.OUTSIDE.value

    # +20s on Main Gate -> DUPLICATE_IGNORED, stays OUTSIDE
    await main_gate_term.simulate_scan(
        contractor_pin,
        15,
        mon_0825 + timedelta(seconds=20),
        force_push_duplicate=True,
    )
    after_dup = (await client.get(f"/api/v1/identities/{contractor_id}", headers=admin_hdrs)).json()
    assert after_dup["presence_state"] == PresenceState.OUTSIDE.value

    # +65s on Main Gate -> ACCEPTED_IN, flips to INSIDE (server cooldown measured from 08:25:00)
    await main_gate_term.simulate_scan(
        contractor_pin,
        15,
        mon_0825 + timedelta(seconds=65),
        force_push_duplicate=True,
    )
    after_in_cooldown = (
        await client.get(f"/api/v1/identities/{contractor_id}", headers=admin_hdrs)
    ).json()
    assert after_in_cooldown["presence_state"] == PresenceState.INSIDE.value

    # Monday 08:40 IST on Main Gate -> ACCEPTED_OUT, flips to OUTSIDE before Tech Gate entry
    mon_0840 = datetime(
        next_monday.year, next_monday.month, next_monday.day, 8, 40, 0, tzinfo=_IST_TZ
    )
    await main_gate_term.simulate_scan(contractor_pin, 15, mon_0840)
    after_out = (await client.get(f"/api/v1/identities/{contractor_id}", headers=admin_hdrs)).json()
    assert after_out["presence_state"] == PresenceState.OUTSIDE.value

    # Next Monday 09:30 IST on Tech Gate -> ACCEPTED_IN, flips to INSIDE
    mon_0930 = datetime(
        next_monday.year, next_monday.month, next_monday.day, 9, 30, 0, tzinfo=_IST_TZ
    )
    await tech_gate_term.simulate_scan(contractor_pin, 15, mon_0930)
    after_reentry = (
        await client.get(f"/api/v1/identities/{contractor_id}", headers=admin_hdrs)
    ).json()
    assert after_reentry["presence_state"] == PresenceState.INSIDE.value

    # Enable HARD_DENY_EXIT before verifying off-shift exit denial physics
    pol_ticket_resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=admin_hdrs,
        json={
            "device_serial": "ESSL-SULUR-001",
            "verify_method": VerificationMethod.FACE.value,
            "action": APPROVER_ACTION_POLICY_GOVERNANCE,
        },
    )
    assert pol_ticket_resp.status_code == 200
    pol_resp = await client.put(
        "/api/v1/policies/active",
        headers={
            **admin_hdrs,
            "X-Approver-Biometric-Ticket": pol_ticket_resp.json()["ticket"],
        },
        json={
            "change_summary": "Enforce HARD_DENY_EXIT for off-shift denial check",
            "late_exit_action_mode": LateExitActionMode.HARD_DENY_EXIT.value,
        },
    )
    assert pol_resp.status_code == 200, pol_resp.text

    # Off-shift scan at Monday 21:45 IST -> DENIED_TIME_WINDOW, stays INSIDE
    mon_2145 = datetime(
        next_monday.year, next_monday.month, next_monday.day, 21, 45, 0, tzinfo=_IST_TZ
    )
    await tech_gate_term.simulate_scan(contractor_pin, 15, mon_2145)
    after_offshift = (
        await client.get(f"/api/v1/identities/{contractor_id}", headers=admin_hdrs)
    ).json()
    assert after_offshift["presence_state"] == PresenceState.INSIDE.value

    # Dormant Tarang Shakti scan -> DENIED_GATE_UNAUTHORIZED, stays INSIDE
    tarang_term.users[contractor_pin] = {"name": "SUPERVISOR RAMESH"}
    await tarang_term.simulate_scan(contractor_pin, 15, mon_0930 + timedelta(minutes=5))
    after_tarang = (
        await client.get(f"/api/v1/identities/{contractor_id}", headers=admin_hdrs)
    ).json()
    assert after_tarang["presence_state"] == PresenceState.INSIDE.value

    # Gumti indoor rain-docking on Main Gate -> seamless sync, zero tamper alerts
    main_gate_term.dock_in_gumti("10.10.99.50")
    gumti_opts = await main_gate_term.handshake()
    assert gumti_opts["TimeZone"] == "330"
    assert (await main_gate_term.ping()).status_code == 200
    devices_after_gumti = {
        row["serial_number"]: row
        for row in (await client.get("/api/v1/devices", headers=admin_hdrs)).json()
    }
    assert devices_after_gumti["ESSL-SULUR-003"]["last_known_ip"] == "10.10.99.50"
    assert (
        devices_after_gumti["ESSL-SULUR-003"]["dock_state"]
        == DeviceDockState.GUMTI_DOCKED_SYNC.value
    )

    # Foreign SN spoofing Main Gate's MAC -> 403 rejected
    spoof_resp = await client.get(
        "/iclock/cdata.aspx",
        params={"SN": "ROGUE-SN-999", "options": "all"},
        headers={
            "X-Forwarded-For": "10.10.99.77",
            "X-Terminal-MAC": specs_by_sn["ESSL-SULUR-003"].mac_address or "",
        },
    )
    assert spoof_resp.status_code == 403
    assert "SPOOF" in spoof_resp.text

    # 5. Offline Handheld Catch-Up & Out-of-Order Guard
    # Buffer an older historical scan (09:05 IST < 09:30 IST) while QRT Handheld 01 is offline
    mon_0905 = datetime(
        next_monday.year, next_monday.month, next_monday.day, 9, 5, 0, tzinfo=_IST_TZ
    )
    qrt_handheld.users[contractor_pin] = {"name": "SUPERVISOR RAMESH"}
    assert await qrt_handheld.simulate_scan(contractor_pin, 15, mon_0905) == "GREEN_ACCEPTED"
    assert len(qrt_handheld.offline_punch_buffer) == 1
    buffered_line = qrt_handheld.offline_punch_buffer[0]

    # Fail BA Check on MES-SUP-104 while QRT Handheld 01 is STILL offline -> auto-queues DELETE
    ba_resp = await client.post(
        "/api/v1/visitors/ba-checks",
        headers=sentry_hdrs,
        json={
            "gate_id": "G5_TECH",
            "analyzer_serial_no": "DRAGER-7510-01",
            "subject_identity_id": str(contractor_id),
            "bac_mg_per_100ml": 42.0,
            "result": BreathalyzerResult.FAIL_POSITIVE_BAC.value,
            "notes": "Positive BA check during shift",
        },
    )
    assert ba_resp.status_code == 201
    assert ba_resp.json()["subject_new_status"] == IdentityStatus.SUSPENDED.value

    # Reconnect offline QRT Handheld 01: flushes historical punch AND pulls+ACKs DELETE USERINFO
    sync_report = await qrt_handheld.reconnect_and_sync()
    assert sync_report["flushed_punches"] == 1
    assert contractor_pin not in qrt_handheld.users
    assert any(
        cmd["return_code"] == 0 and cmd["cmd"] == "DATA" for cmd in sync_report["executed_commands"]
    )

    # Replay the exact same historical ATTLOG line to prove idempotency
    replay_push = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-027", "table": "ATTLOG", "Stamp": "999"},
        content=buffered_line,
        headers=qrt_handheld._request_headers(),
    )
    assert replay_push.status_code == 200

    # Newer state from 09:30 IST MUST NOT be overwritten by older 09:05 IST scan
    final_identity = (
        await client.get(f"/api/v1/identities/{contractor_id}", headers=admin_hdrs)
    ).json()
    assert final_identity["presence_state"] == PresenceState.INSIDE.value
    assert final_identity["last_gate_id"] == "G5_TECH"
    assert datetime.fromisoformat(final_identity["last_accepted_punch_at"]) == mon_0930.astimezone(
        ZoneInfo("UTC")
    )

    tx_rows = (
        await client.get(
            "/api/v1/audit/transactions",
            headers=admin_hdrs,
            params={"identity_id": str(contractor_id)},
        )
    ).json()
    decisions = [row["decision"] for row in tx_rows]
    assert PunchDecision.DUPLICATE_IGNORED.value not in decisions
    assert PunchDecision.ACCEPTED_OUT.value in decisions
    assert PunchDecision.ACCEPTED_IN.value in decisions
    assert PunchDecision.DENIED_TIME_WINDOW.value in decisions
    assert PunchDecision.DENIED_GATE_UNAUTHORIZED.value in decisions
    # Idempotency check: only 1 transaction for ESSL-SULUR-027 at 09:05 IST
    handheld_txs = [row for row in tx_rows if row["device_serial"] == "ESSL-SULUR-027"]
    assert len(handheld_txs) == 1

    # Verify QRT Handheld 01 ACKED_OK on USERINFO_DELETE
    async with infra.session_factory() as session:
        del_rows = (
            (
                await session.execute(
                    select(DeviceCommandQueue).where(
                        DeviceCommandQueue.device_serial == "ESSL-SULUR-027",
                        DeviceCommandQueue.identity_id == contractor_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert any(
            row.status is DeviceCommandStatus.ACKED_OK
            and row.command_verb.value == "USERINFO_DELETE"
            for row in del_rows
        )

    # 6. Verify SHA-256 forensic audit-chain integrity across entire live ADMS flow
    verify_resp = await client.get("/api/v1/audit/verify-chain", headers=admin_hdrs)
    assert verify_resp.status_code == 200
    verify_body: dict[str, Any] = verify_resp.json()
    assert verify_body["valid"] is True
    assert verify_body["corrupted_seq_no"] is None
    assert verify_body["latest_entry_hash"] is not None

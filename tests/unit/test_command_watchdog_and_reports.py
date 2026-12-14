"""Unit tests for LivePresence, Overstay Watchdog, Manual Checkout, Reports, and Alembic 0007."""

from __future__ import annotations

import asyncio
import csv
import importlib.util
import io
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import create_engine, inspect, select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.audit_ledger import ForensicAuditLedger
from core_server.models.device import DeviceRecord
from core_server.models.identity import DevicePinAllocator, IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.vehicle import VehicleGateLog, VehicleRecord
from core_server.models.visitor_rfid import RfidCardInventory
from core_server.models.watchdog_alert import SecurityWatchdogAlert
from core_server.services.live_event_bus import LiveEventBus
from shared_contracts.enums import (
    AlertSeverity,
    AlertStatus,
    ComplianceAlertTier,
    DeviceOperationalMode,
    EnrollmentModule,
    LaneType,
    LateExitActionMode,
    ManualCheckoutSubjectKind,
    PresenceState,
    PunchDecision,
    ResidencyType,
    RfidCardStatus,
    SecurityZone,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VerificationMethod,
    VisitorPassStatus,
    WallEventKind,
    WatchdogAlertKind,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_ACCESS_WINDOW,
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
    GateWallLiveEvent,
    GateWallPersonnelBanner,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture
async def command_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager]]:
    """Boot Core Server with seeded operators, Pass Gate, Main Gate, Tech Gate, and 200 RFIDs."""
    db_path = tmp_path / "command_watchdog_unit.db"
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
                    device_pin=100001,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="28491-F",
                    rank="Wg Cdr",
                    full_name="WG CDR SHARMA",
                    role=SystemRole.PASS_AUTHORIZER,
                    password_hash=fast_password_hasher("Sharma!123"),
                    can_approve_passes=True,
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
                SystemOperator(
                    service_no="VIEWER-01",
                    rank="Sqn Ldr",
                    full_name="OPS VIEWER",
                    role=SystemRole.COMMAND_VIEWER,
                    password_hash=fast_password_hasher("Viewer!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
            ]
        )
        session.add(DevicePinAllocator(singleton_id=1, last_allocated_pin=100001))
        session.add_all(
            [
                DeviceRecord(
                    serial_number="ESSL-SULUR-001",
                    mac_address="02:43:53:00:00:01",
                    display_name="Pass Gate Counter 1",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PASS_COUNTER,
                    operational_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                    last_known_ip="10.43.10.1",
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-003",
                    mac_address="02:43:53:00:00:03",
                    display_name="Main Gate - Car Lane 1",
                    gate_id="G2_MAIN",
                    lane_type=LaneType.FOUR_WHEELER,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    last_known_ip="10.43.10.3",
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-015",
                    mac_address="02:43:53:00:00:0F",
                    display_name="Tech Gate - Car Lane 1",
                    gate_id="G5_TECH",
                    lane_type=LaneType.FOUR_WHEELER,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    last_known_ip="10.43.10.15",
                    is_enabled=True,
                ),
            ]
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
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
    assert resp.status_code == 200
    return str(resp.json()["ticket"])


def _next_monday_ist() -> datetime:
    today_ist = datetime.now(_IST_TZ).date()
    days_ahead = (0 - today_ist.weekday()) % 7 or 7
    monday = today_ist + timedelta(days=days_ahead)
    return datetime(monday.year, monday.month, monday.day, 9, 0, 0, tzinfo=_IST_TZ)


async def test_quarter_resident_exemption_and_overstay_idempotency(
    command_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Officer (INSIDE_QUARTER) is exempt overnight; MES worker triggers idempotent alert."""
    client, infra = command_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")
    viewer_hdrs = await _login(client, "VIEWER-01", "Viewer!123")
    today_ist = datetime.now(_IST_TZ).date()
    valid_from = (today_ist - timedelta(days=2)).isoformat()
    valid_until = (today_ist + timedelta(days=365)).isoformat()

    # Create shift window 08:00-17:50 Mon-Sat
    t_win = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_ACCESS_WINDOW)
    win_resp = await client.post(
        "/api/v1/access-windows",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_win},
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

    # Enroll Officer 28491-F (INSIDE_QUARTER)
    t_off = await _mint_ticket(client, admin_hdrs)
    off_resp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_off},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "28491-F",
            "rank_or_title": "Wg Cdr",
            "full_name": "WG CDR SHARMA",
            "unit_or_org": "43 WING",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "P-10/A",
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert off_resp.status_code == 201
    officer = off_resp.json()

    # Enroll MES-SUP-104 and worker MES-SUP-104.W1 (OUTSIDE_CIVIL, 08:00-17:50)
    t_sup = await _mint_ticket(client, admin_hdrs)
    sup_resp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_sup},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-SUP",
            "service_or_emp_no": "104",
            "full_name": "SUPERVISOR RAMESH",
            "unit_or_org": "MES SULUR",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN", "window_code": "CONTRACTOR_0800_1750"}],
        },
    )
    assert sup_resp.status_code == 201
    supervisor = sup_resp.json()

    t_w1 = await _mint_ticket(client, admin_hdrs)
    w1_resp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_w1},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "parent_contractor_id": supervisor["id"],
            "full_name": "RAVI KUMAR",
            "unit_or_org": "MES SULUR",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN", "window_code": "CONTRACTOR_0800_1750"}],
        },
    )
    assert w1_resp.status_code == 201
    worker = w1_resp.json()
    assert worker["display_pass_code"] == "MES-SUP-104.W1"  # noqa: S105

    # Enroll a second outsider WITHOUT a time window to exercise max_outsider_hours rule
    t_unwin = await _mint_ticket(client, admin_hdrs)
    unwin_resp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_unwin},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.PARTNER_AGENCY.value,
            "org_prefix": "BEL",
            "service_or_emp_no": "22",
            "full_name": "BEL TECH ARJUN",
            "unit_or_org": "BEL RADAR",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert unwin_resp.status_code == 201
    unwin_worker = unwin_resp.json()

    # Enroll outsider vehicle (must trigger VEHICLE_OVERSTAY) and officer vehicle (exempt!)
    t_v1 = await _mint_ticket(client, admin_hdrs)
    veh_outsider = (
        await client.post(
            "/api/v1/vehicles",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_v1},
            json={
                "owner_identity_id": supervisor["id"],
                "plate_number": "TN-38-CQ-1111",
                "vehicle_category": VehicleCategory.TWO_WHEELER.value,
                "make_model": "Hero Splendor",
                "color": "Black",
                "rc_expiry": (today_ist + timedelta(days=180)).isoformat(),
                "dl_expiry": (today_ist + timedelta(days=180)).isoformat(),
                "insurance_expiry": (today_ist + timedelta(days=180)).isoformat(),
                "puc_expiry": (today_ist + timedelta(days=180)).isoformat(),
                "permit_valid_from": valid_from,
                "permit_valid_until": valid_until,
            },
        )
    ).json()

    t_v2 = await _mint_ticket(client, admin_hdrs)
    veh_officer = (
        await client.post(
            "/api/v1/vehicles",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_v2},
            json={
                "owner_identity_id": officer["id"],
                "plate_number": "TN-38-BZ-2849",
                "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
                "make_model": "Maruti Brezza",
                "color": "Grey",
                "rc_expiry": (today_ist + timedelta(days=180)).isoformat(),
                "dl_expiry": (today_ist + timedelta(days=180)).isoformat(),
                "insurance_expiry": (today_ist + timedelta(days=180)).isoformat(),
                "puc_expiry": (today_ist + timedelta(days=180)).isoformat(),
                "permit_valid_from": valid_from,
                "permit_valid_until": valid_until,
            },
        )
    ).json()

    # Set exact 09:00 IST Monday entry timestamps; put supervisor OUTSIDE so only W1 + officer + BEL
    # are INSIDE for this contrast check.
    mon_0900_ist = _next_monday_ist()
    mon_0900_utc = mon_0900_ist.astimezone(UTC)
    async with infra.session_factory() as session:
        for uid, gate in (
            (UUID(officer["id"]), "G2_MAIN"),
            (UUID(worker["id"]), "G2_MAIN"),
            (UUID(unwin_worker["id"]), "G2_MAIN"),
        ):
            row = (
                await session.execute(select(IdentityProfile).where(IdentityProfile.id == uid))
            ).scalar_one()
            row.presence_state = PresenceState.INSIDE
            row.last_accepted_punch_at = mon_0900_utc
            row.last_gate_id = gate

        sup_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(supervisor["id"]))
            )
        ).scalar_one()
        sup_row.presence_state = PresenceState.OUTSIDE

        for vid in (UUID(veh_outsider["id"]), UUID(veh_officer["id"])):
            vrow = (
                await session.execute(select(VehicleRecord).where(VehicleRecord.id == vid))
            ).scalar_one()
            vrow.presence_state = PresenceState.INSIDE
            vrow.last_accepted_scan_at = mon_0900_utc
            vrow.last_gate_id = "G2_MAIN"
        await session.commit()

    # Sweep at 19:00 IST (same Monday) -> MES-SUP-104.W1 triggers PERSONNEL_SHIFT_OVERSTAY;
    # Officer 28491-F triggers ZERO alerts; unwin_worker (<14h) & vehicles (<16h) trigger 0.
    mon_1900_ist = mon_0900_ist.replace(hour=19, minute=0)
    sweep_1 = await client.post(
        "/api/v1/command/watchdog/sweep",
        headers=sentry_hdrs,
        json={"as_of_time": mon_1900_ist.isoformat()},
    )
    assert sweep_1.status_code == 200, sweep_1.text
    alerts_1 = sweep_1.json()
    assert len(alerts_1) == 1
    assert alerts_1[0]["alert_kind"] == WatchdogAlertKind.PERSONNEL_SHIFT_OVERSTAY.value
    assert alerts_1[0]["severity"] == AlertSeverity.WARNING.value
    assert alerts_1[0]["subject_code"] == "MES-SUP-104.W1"

    # Re-run sweep 5 minutes later (19:05 IST) -> dedup_key prevents duplicate open alerts!
    mon_1905_ist = mon_0900_ist.replace(hour=19, minute=5)
    sweep_2 = await client.post(
        "/api/v1/command/watchdog/sweep",
        headers=sentry_hdrs,
        json={"as_of_time": mon_1905_ist.isoformat()},
    )
    assert sweep_2.status_code == 200
    assert sweep_2.json() == []

    all_open = (
        await client.get(
            "/api/v1/command/watchdog/alerts",
            headers=viewer_hdrs,
            params={"status": AlertStatus.OPEN.value, "gate_id": "G2_MAIN"},
        )
    ).json()
    assert len(all_open) == 1
    assert all_open[0]["subject_code"] == "MES-SUP-104.W1"

    # Acknowledge the alert -> status becomes ACKNOWLEDGED and acknowledged_by is SENTRY-01
    ack_resp = await client.post(
        f"/api/v1/command/watchdog/alerts/{all_open[0]['id']}/acknowledge",
        headers=sentry_hdrs,
        json={"note": "Contacted MES supervisor"},
    )
    assert ack_resp.status_code == 200
    assert ack_resp.json()["status"] == AlertStatus.ACKNOWLEDGED.value
    assert ack_resp.json()["acknowledged_by"] == "SENTRY-01"

    # Sweep +20h later (Tuesday 05:00 IST) -> triggers BEL-22 max hours & TN38CQ1111 vehicle
    # overstay, while Officer 28491-F and TN38BZ2849 remain 100% exempt!
    tue_0500_ist = mon_0900_ist + timedelta(hours=20)
    sweep_3 = await client.post(
        "/api/v1/command/watchdog/sweep",
        headers=admin_hdrs,
        json={"as_of_time": tue_0500_ist.isoformat()},
    )
    assert sweep_3.status_code == 200
    kinds_and_codes = {(item["alert_kind"], item["subject_code"]) for item in sweep_3.json()}
    assert (WatchdogAlertKind.PERSONNEL_MAX_HOURS_OVERSTAY.value, "BEL-22") in kinds_and_codes
    assert (WatchdogAlertKind.VEHICLE_OVERSTAY.value, "TN38CQ1111") in kinds_and_codes
    assert all(item["subject_code"] not in {"28491-F", "TN38BZ2849"} for item in sweep_3.json())


async def test_visitor_overstay_and_audited_manual_workstation_checkout(
    command_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Visitor overstay opens CRITICAL alert; manual checkout releases RFID #175 and resolves."""
    client, infra = command_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")
    today_ist = datetime.now(_IST_TZ).date()

    # Seed 200 RFID cards
    seed_resp = await client.post("/api/v1/visitors/rfid-cards/seed", headers=admin_hdrs)
    assert seed_resp.status_code == 200

    # Enroll host/escort Officer 28491-F and MES worker MES-SUP-104.W1
    t_off = await _mint_ticket(client, admin_hdrs)
    officer = (
        await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_off},
            json={
                "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
                "category": StationCategory.IAF_SERVING.value,
                "service_or_emp_no": "28491-F",
                "rank_or_title": "Wg Cdr",
                "full_name": "WG CDR SHARMA",
                "unit_or_org": "43 WING",
                "residency_type": ResidencyType.INSIDE_QUARTER.value,
                "valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "valid_until": (today_ist + timedelta(days=365)).isoformat(),
                "gate_permissions": [{"gate_id": "G2_MAIN"}],
            },
        )
    ).json()

    t_w1 = await _mint_ticket(client, admin_hdrs)
    worker = (
        await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_w1},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "org_prefix": "MES-SUP",
                "service_or_emp_no": "104",
                "full_name": "SUPERVISOR RAMESH",
                "unit_or_org": "MES SULUR",
                "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
                "valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "valid_until": (today_ist + timedelta(days=365)).isoformat(),
                "gate_permissions": [{"gate_id": "G2_MAIN"}],
            },
        )
    ).json()

    t_veh = await _mint_ticket(client, admin_hdrs)
    vehicle = (
        await client.post(
            "/api/v1/vehicles",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_veh},
            json={
                "owner_identity_id": worker["id"],
                "plate_number": "TN-38-XY-9090",
                "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
                "make_model": "Tata Sumo",
                "color": "White",
                "rc_expiry": (today_ist + timedelta(days=120)).isoformat(),
                "dl_expiry": (today_ist + timedelta(days=120)).isoformat(),
                "insurance_expiry": (today_ist + timedelta(days=120)).isoformat(),
                "puc_expiry": (today_ist + timedelta(days=120)).isoformat(),
                "permit_valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "permit_valid_until": (today_ist + timedelta(days=120)).isoformat(),
            },
        )
    ).json()

    # Put vehicle INSIDE via ANPR scan
    scan_time = datetime.now(_IST_TZ).replace(microsecond=0)
    anpr_in = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={
            "raw_plate_text": "TN 38 XY 9090",
            "gate_id": "G2_MAIN",
            "scanned_at": scan_time.isoformat(),
        },
    )
    assert anpr_in.status_code == 200
    assert anpr_in.json()["resulting_presence"] == PresenceState.INSIDE.value

    # Create TECHNICAL_RED visitor pass with RFID #175 valid for 2 hours
    vis_start = datetime.now(_IST_TZ).replace(microsecond=0)
    vis_end = vis_start + timedelta(hours=2)
    t_vis = await _mint_ticket(client, admin_hdrs)
    vis_resp = await client.post(
        "/api/v1/visitors/passes",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_vis},
        json={
            "visitor_full_name": "K. SUBRAMANIAN",
            "assigned_zone": SecurityZone.TECHNICAL_RED.value,
            "granular_subzones": ["COE"],
            "host_identity_id": officer["id"],
            "host_quarter_or_unit": "43 WING TECH",
            "escort_identity_id": officer["id"],
            "rfid_card_number": 175,
            "purpose_of_visit": "Radar maintenance",
            "checked_in_gate_id": "G5_TECH",
            "valid_from": vis_start.isoformat(),
            "valid_until": vis_end.isoformat(),
        },
    )
    assert vis_resp.status_code == 201, vis_resp.text
    visitor_pass = vis_resp.json()

    # Sweep past valid_until AND past 14h max outsider hours -> triggers both alerts
    sweep_time = vis_start + timedelta(hours=18)
    sweep_resp = await client.post(
        "/api/v1/command/watchdog/sweep",
        headers=sentry_hdrs,
        json={"as_of_time": sweep_time.isoformat()},
    )
    assert sweep_resp.status_code == 200
    assert len(sweep_resp.json()) == 3  # worker, visitor, vehicle

    # Confirm VisitorPass flipped to OVERSTAY_ALERT and CRITICAL alert opened
    vp_detail = (
        await client.get(f"/api/v1/visitors/passes/{visitor_pass['id']}", headers=sentry_hdrs)
    ).json()
    assert vp_detail["status"] == VisitorPassStatus.OVERSTAY_ALERT.value

    summary_before = (
        await client.get("/api/v1/command/presence-summary", headers=sentry_hdrs)
    ).json()
    assert summary_before["active_visitors_inside"] == 1
    assert summary_before["visitors_by_zone"][SecurityZone.TECHNICAL_RED.value] == 1
    assert summary_before["critical_watchdog_alerts"] == 1
    assert summary_before["open_watchdog_alerts"] == 3

    # Manual checkout of worker (with optional biometric ticket)
    t_chk = await _mint_ticket(client, admin_hdrs)
    chk_worker = await client.post(
        "/api/v1/command/manual-checkout",
        headers={**sentry_hdrs, "X-Approver-Biometric-Ticket": t_chk},
        json={
            "subject_kind": ManualCheckoutSubjectKind.IDENTITY.value,
            "subject_id": worker["id"],
            "gate_id": "G2_MAIN",
            "reason_note": "Forgot to punch out at Main Gate shift change",
        },
    )
    assert chk_worker.status_code == 200, chk_worker.text
    assert chk_worker.json()["resulting_state"] == PresenceState.OUTSIDE.value
    assert len(chk_worker.json()["resolved_alert_ids"]) == 1

    # Manual checkout of VisitorPass -> releases RFID #175 back to AVAILABLE & resolves CRITICAL
    chk_visitor = await client.post(
        "/api/v1/command/manual-checkout",
        headers=sentry_hdrs,
        json={
            "subject_kind": ManualCheckoutSubjectKind.VISITOR_PASS.value,
            "subject_id": visitor_pass["id"],
            "gate_id": "G5_TECH",
            "reason_note": "Escort returned RFID #175 at Tech Gate desk",
        },
    )
    assert chk_visitor.status_code == 200, chk_visitor.text
    assert chk_visitor.json()["resulting_state"] == VisitorPassStatus.CHECKED_OUT_CLOSED.value
    assert chk_visitor.json()["rfid_card_released"] == 175
    assert len(chk_visitor.json()["resolved_alert_ids"]) == 1

    # Manual checkout of Vehicle -> flips OUTSIDE, logs VehicleGateLog, resolves alert
    chk_vehicle = await client.post(
        "/api/v1/command/manual-checkout",
        headers=sentry_hdrs,
        json={
            "subject_kind": ManualCheckoutSubjectKind.VEHICLE.value,
            "subject_id": vehicle["id"],
            "gate_id": "G2_MAIN",
            "reason_note": "ANPR camera occluded by heavy rain on exit",
        },
    )
    assert chk_vehicle.status_code == 200, chk_vehicle.text
    assert chk_vehicle.json()["resulting_state"] == PresenceState.OUTSIDE.value
    assert len(chk_vehicle.json()["resolved_alert_ids"]) == 1

    # Verify DB state: RFID #175 AVAILABLE, all alerts RESOLVED, forensic ledger recorded checkouts
    async with infra.session_factory() as session:
        card_175 = (
            await session.execute(
                select(RfidCardInventory).where(RfidCardInventory.card_number == 175)
            )
        ).scalar_one()
        assert card_175.status is RfidCardStatus.AVAILABLE
        assert card_175.current_visitor_pass_id is None

        alerts = (await session.execute(select(SecurityWatchdogAlert))).scalars().all()
        assert len(alerts) == 3
        assert all(a.status is AlertStatus.RESOLVED for a in alerts)

        veh_logs = (
            (
                await session.execute(
                    select(VehicleGateLog).where(VehicleGateLog.vehicle_id == UUID(vehicle["id"]))
                )
            )
            .scalars()
            .all()
        )
        assert any(
            log.source_mode == "SENTRY_MANUAL"
            and log.movement_decision is PunchDecision.ACCEPTED_OUT
            for log in veh_logs
        )

        audit_actions = set(
            (await session.execute(select(ForensicAuditLedger.action_type))).scalars().all()
        )
        assert "MANUAL_WORKSTATION_CHECKOUT" in audit_actions

    # Error guard checks: double manual checkout -> 409; missing subject -> 404; DPDP -> 422
    assert (
        await client.post(
            "/api/v1/command/manual-checkout",
            headers=sentry_hdrs,
            json={
                "subject_kind": ManualCheckoutSubjectKind.IDENTITY.value,
                "subject_id": worker["id"],
                "gate_id": "G2_MAIN",
                "reason_note": "Already outside duplicate check",
            },
        )
    ).status_code == 409
    assert (
        await client.post(
            "/api/v1/command/manual-checkout",
            headers=sentry_hdrs,
            json={
                "subject_kind": ManualCheckoutSubjectKind.VEHICLE.value,
                "subject_id": str(uuid4()),
                "gate_id": "G2_MAIN",
                "reason_note": "Unknown vehicle UUID check",
            },
        )
    ).status_code == 404
    assert (
        await client.post(
            "/api/v1/command/manual-checkout",
            headers=sentry_hdrs,
            json={
                "subject_kind": ManualCheckoutSubjectKind.IDENTITY.value,
                "subject_id": officer["id"],
                "gate_id": "G2_MAIN",
                "reason_note": "Verified aadhaar 234567890123",
            },
        )
    ).status_code == 422


async def test_daily_unit_reports_search_entered_not_exited_and_evacuation_csv(
    command_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify daily/unit reports, multi-param search, approved_by_summary, and evacuation CSV."""
    client, _infra = command_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")
    viewer_hdrs = await _login(client, "VIEWER-01", "Viewer!123")
    today_ist = datetime.now(_IST_TZ).date()

    # Enroll Officer 28491-F (43 WING, INSIDE_QUARTER) + Worker (MES SULUR, OUTSIDE_CIVIL)
    t1 = await _mint_ticket(client, admin_hdrs)
    officer = (
        await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t1},
            json={
                "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
                "category": StationCategory.IAF_SERVING.value,
                "service_or_emp_no": "28491-F",
                "rank_or_title": "Wg Cdr",
                "full_name": "WG CDR SHARMA",
                "unit_or_org": "43 WING",
                "residency_type": ResidencyType.INSIDE_QUARTER.value,
                "valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "valid_until": (today_ist + timedelta(days=365)).isoformat(),
                "gate_permissions": [{"gate_id": "G2_MAIN"}],
            },
        )
    ).json()

    t2 = await _mint_ticket(client, admin_hdrs)
    worker = (
        await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t2},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "org_prefix": "MES-SUP",
                "service_or_emp_no": "104",
                "full_name": "SUPERVISOR RAMESH",
                "unit_or_org": "MES SULUR",
                "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
                "valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "valid_until": (today_ist + timedelta(days=365)).isoformat(),
                "gate_permissions": [{"gate_id": "G2_MAIN"}],
            },
        )
    ).json()

    # Enroll Vehicle + Visitor Pass
    t3 = await _mint_ticket(client, admin_hdrs)
    (
        await client.post(
            "/api/v1/vehicles",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t3},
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
                "permit_valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "permit_valid_until": (today_ist + timedelta(days=200)).isoformat(),
            },
        )
    ).raise_for_status()
    await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={"raw_plate_text": "TN38BZ4512", "gate_id": "G2_MAIN"},
    )

    t4 = await _mint_ticket(client, admin_hdrs)
    vis = (
        await client.post(
            "/api/v1/visitors/passes",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t4},
            json={
                "visitor_full_name": "M. SUNDAR",
                "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
                "host_identity_id": officer["id"],
                "host_quarter_or_unit": "43 WING SMQ",
                "purpose_of_visit": "Appliance repair",
                "checked_in_gate_id": "G2_MAIN",
            },
        )
    ).json()

    # Push a duplicate punch & an unauthorized gate attempt for worker on ADMS wire
    w_pin = int(worker["device_pin"])
    now_ist = datetime.now(_IST_TZ).replace(microsecond=0)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
        content=(f"{w_pin}\t{(now_ist + timedelta(seconds=10)):%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0\n"),
    )
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-015", "table": "ATTLOG"},
        content=(f"{w_pin}\t{(now_ist + timedelta(seconds=80)):%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0\n"),
    )

    # 1. entered-not-exited contrast (exclude_quarter_residents=true vs false)
    ext_only = (
        await client.get(
            "/api/v1/command/entered-not-exited",
            headers=viewer_hdrs,
            params={"exclude_quarter_residents": "true"},
        )
    ).json()
    ext_codes = {row["identifier_code"] for row in ext_only}
    assert "MES-SUP-104" in ext_codes
    assert "28491-F" not in ext_codes
    assert vis["pass_number"] in ext_codes
    assert "TN38BZ4512" in ext_codes
    assert all("CMD-ADMIN" in row["approved_by_summary"] for row in ext_only)

    full_roll = (
        await client.get(
            "/api/v1/command/entered-not-exited",
            headers=viewer_hdrs,
            params={"exclude_quarter_residents": "false"},
        )
    ).json()
    assert "28491-F" in {row["identifier_code"] for row in full_roll}

    # 2. daily-summary report
    daily = (
        await client.get(
            "/api/v1/command/reports/daily-summary",
            headers=viewer_hdrs,
            params={"report_date": today_ist.isoformat()},
        )
    ).json()
    assert daily["report_date_ist"] == today_ist.isoformat()
    # Officer + worker log ACCEPTED_IN; paper visitor pass logs APPROVER_BIOMETRIC_STAMP
    assert daily["total_accepted_in"] >= 2
    assert daily["total_duplicate_ignored"] == 0
    assert daily["total_denied"] >= 1
    assert daily["unique_personnel_seen"] >= 2
    buckets = {b["unit_or_org"]: b for b in daily["unit_breakdown"]}
    assert buckets["43 WING"]["currently_inside_count"] == 1
    assert buckets["MES SULUR"]["denied_count"] >= 1

    # 3. multi-parameter search returning approver_lineage_snapshot
    search_res = (
        await client.get(
            "/api/v1/command/reports/search",
            headers=viewer_hdrs,
            params={
                "name": "RAMESH",
                "unit_or_org": "MES SULUR",
                "gate_id": "G5_TECH",
                "decision": PunchDecision.DENIED_GATE_UNAUTHORIZED.value,
            },
        )
    ).json()
    assert len(search_res) == 1
    assert search_res[0]["unit_or_org"] == "MES SULUR"
    assert (
        search_res[0]["approver_lineage_snapshot"]["created_approval"]["approver_service_no"]
        == "CMD-ADMIN"
    )

    # 4. evacuation-roll.csv RBAC + RFC-4180 parse
    assert (
        await client.get("/api/v1/command/reports/evacuation-roll.csv", headers=sentry_hdrs)
    ).status_code == 403
    csv_resp = await client.get("/api/v1/command/reports/evacuation-roll.csv", headers=viewer_hdrs)
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    rows = list(csv.DictReader(io.StringIO(csv_resp.text)))
    csv_codes = {r["identifier_code"] for r in rows}
    assert {"28491-F", "MES-SUP-104", vis["pass_number"], "TN38BZ4512"} <= csv_codes

    # Verify audit chain remains intact
    verify = (await client.get("/api/v1/audit/verify-chain", headers=admin_hdrs)).json()
    assert verify["valid"] is True


async def test_live_event_bus_backpressure_and_sticky_snapshot() -> None:
    """Verify LiveEventBus drops oldest items for slow consumers and holds sticky gate state."""
    bus = LiveEventBus(max_recent_events=3, max_command_recent_events=5, subscriber_queue_size=2)
    empty_snap = bus.get_gate_wall_snapshot("g2_main")
    assert empty_snap.gate_id == "G2_MAIN"
    assert empty_snap.recent_events == []

    async with bus.subscribe_gate("g2_main") as gate_q, bus.subscribe_command_live() as cmd_q:
        for idx in range(1, 5):
            now = datetime.now(UTC)
            bus.publish_gate_event(
                GateWallLiveEvent(
                    event_id=uuid4(),
                    event_kind=WallEventKind.PERSONNEL_PUNCH,
                    gate_id="g2_main",
                    emitted_at=now,
                    personnel_banner=GateWallPersonnelBanner(
                        gate_id="G2_MAIN",
                        device_display_name="Main Gate Lane 1",
                        display_pass_code=f"2849{idx}-F",
                        full_name=f"OFFICER {idx}",
                        category=StationCategory.IAF_SERVING,
                        decision=PunchDecision.ACCEPTED_IN,
                        resulting_presence=PresenceState.INSIDE,
                        alert_tier=ComplianceAlertTier.GREEN,
                        headline_text=f"EVENT {idx}",
                        event_time=now,
                    ),
                )
            )
        # Queue size=2 kept the newest 2 events without stalling publisher
        q_items = [gate_q.get_nowait(), gate_q.get_nowait()]
        assert [
            item.personnel_banner.display_pass_code for item in q_items if item.personnel_banner
        ] == [
            "28493-F",
            "28494-F",
        ]
        assert gate_q.empty()
        assert not cmd_q.empty()

    snap = bus.get_gate_wall_snapshot("G2_MAIN")
    assert len(snap.recent_events) == 3
    assert snap.latest_personnel_banner is not None
    assert snap.latest_personnel_banner.display_pass_code == "28494-F"  # noqa: S105
    assert len(bus.get_command_recent_events()) == 4
    await asyncio.sleep(0)


async def test_watchdog_resolve_late_exit_and_auto_resolve_on_exit(
    command_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify explicit resolve, late-exit alerts, and auto-resolution on gate/ANPR exit."""
    client, _infra = command_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")
    today_ist = datetime.now(_IST_TZ).date()

    t_win = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_ACCESS_WINDOW)
    await client.post(
        "/api/v1/access-windows",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_win},
        json={
            "window_code": "DAY_0800_1700",
            "adms_timezone_id": 3,
            "display_name": "0800-1700 Day Window",
            "start_time_ist": "08:00:00",
            "end_time_ist": "17:00:00",
            "allowed_weekdays": [0, 1, 2, 3, 4, 5, 6],
            "allowed_gate_ids": ["G2_MAIN"],
        },
    )
    t_wrk = await _mint_ticket(client, admin_hdrs)
    worker = (
        await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_wrk},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "org_prefix": "MES-LATE",
                "service_or_emp_no": "77",
                "full_name": "LATE EXIT WORKER",
                "unit_or_org": "MES SULUR",
                "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
                "valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "valid_until": (today_ist + timedelta(days=365)).isoformat(),
                "gate_permissions": [{"gate_id": "G2_MAIN", "window_code": "DAY_0800_1700"}],
            },
        )
    ).json()
    t_veh = await _mint_ticket(client, admin_hdrs)
    veh = (
        await client.post(
            "/api/v1/vehicles",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_veh},
            json={
                "owner_identity_id": worker["id"],
                "plate_number": "TN38ZZ7777",
                "vehicle_category": VehicleCategory.TWO_WHEELER.value,
                "make_model": "Bajaj Pulsar",
                "color": "Red",
                "rc_expiry": (today_ist + timedelta(days=90)).isoformat(),
                "dl_expiry": (today_ist + timedelta(days=90)).isoformat(),
                "insurance_expiry": (today_ist + timedelta(days=90)).isoformat(),
                "puc_expiry": (today_ist + timedelta(days=90)).isoformat(),
                "permit_valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "permit_valid_until": (today_ist + timedelta(days=90)).isoformat(),
            },
        )
    ).json()

    t_pol = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    pol_resp = await client.put(
        "/api/v1/policies/active",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_pol},
        json={
            "change_summary": "Enforce HARD_DENY_EXIT for late exit test",
            "late_exit_action_mode": LateExitActionMode.HARD_DENY_EXIT.value,
        },
    )
    assert pol_resp.status_code == 200, pol_resp.text

    # Worker tries to punch at 21:00 IST -> DENIED_TIME_WINDOW + LATE_EXIT_ATTEMPT alert
    future_day = today_ist + timedelta(days=1)
    late_dt = datetime(future_day.year, future_day.month, future_day.day, 21, 0, 0, tzinfo=_IST_TZ)
    w_pin = int(worker["device_pin"])
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
        content=f"{w_pin}\t{late_dt:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )

    late_alerts = (
        await client.get(
            "/api/v1/command/watchdog/alerts",
            headers=sentry_hdrs,
            params={"alert_kind": WatchdogAlertKind.LATE_EXIT_ATTEMPT.value},
        )
    ).json()
    assert len(late_alerts) == 1

    # Valid exit punch during next permitted day window -> auto-resolves LATE_EXIT_ATTEMPT!
    next_day = today_ist + timedelta(days=2)
    exit_dt = datetime(next_day.year, next_day.month, next_day.day, 10, 0, 0, tzinfo=_IST_TZ)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
        content=f"{w_pin}\t{exit_dt:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )
    resolved_alerts = (
        await client.get(
            "/api/v1/command/watchdog/alerts",
            headers=sentry_hdrs,
            params={"status": AlertStatus.RESOLVED.value},
        )
    ).json()
    assert len(resolved_alerts) == 1

    # Vehicle ANPR IN -> vehicle overstay sweep -> ANPR OUT auto-resolves VEHICLE_OVERSTAY!
    anpr_in_dt = datetime(
        future_day.year, future_day.month, future_day.day, 9, 0, 0, tzinfo=_IST_TZ
    )
    await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={
            "raw_plate_text": "TN38ZZ7777",
            "gate_id": "G2_MAIN",
            "scanned_at": anpr_in_dt.isoformat(),
        },
    )
    veh_alerts = (
        await client.post(
            "/api/v1/command/watchdog/sweep",
            headers=sentry_hdrs,
            json={"as_of_time": (anpr_in_dt + timedelta(hours=20)).isoformat()},
        )
    ).json()
    assert len(veh_alerts) == 1
    assert veh_alerts[0]["alert_kind"] == WatchdogAlertKind.VEHICLE_OVERSTAY.value

    # Test explicit resolve endpoint on a duplicate-sweep or vehicle alert vs ANPR exit
    anpr_out_dt = anpr_in_dt + timedelta(hours=21)
    anpr_out = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={
            "raw_plate_text": "TN38ZZ7777",
            "gate_id": "G2_MAIN",
            "scanned_at": anpr_out_dt.isoformat(),
        },
    )
    assert anpr_out.status_code == 200
    assert anpr_out.json()["resulting_presence"] == PresenceState.OUTSIDE.value

    open_after_anpr = (
        await client.get(
            "/api/v1/command/watchdog/alerts",
            headers=sentry_hdrs,
            params={"status": AlertStatus.OPEN.value},
        )
    ).json()
    assert open_after_anpr == []

    # 409 on acknowledging already RESOLVED alert; 404 on unknown alert
    assert (
        await client.post(
            f"/api/v1/command/watchdog/alerts/{veh_alerts[0]['id']}/resolve",
            headers=sentry_hdrs,
        )
    ).status_code == 409
    assert (
        await client.post(
            f"/api/v1/command/watchdog/alerts/{uuid4()}/acknowledge",
            headers=sentry_hdrs,
        )
    ).status_code == 404

    # 404/409 manual checkout guards on VisitorPass & Identity
    assert (
        await client.post(
            "/api/v1/command/manual-checkout",
            headers=sentry_hdrs,
            json={
                "subject_kind": ManualCheckoutSubjectKind.VISITOR_PASS.value,
                "subject_id": str(uuid4()),
                "gate_id": "G2_MAIN",
                "reason_note": "Unknown visitor pass guard check",
            },
        )
    ).status_code == 404
    assert (
        await client.post(
            "/api/v1/command/manual-checkout",
            headers=sentry_hdrs,
            json={
                "subject_kind": ManualCheckoutSubjectKind.IDENTITY.value,
                "subject_id": str(uuid4()),
                "gate_id": "G2_MAIN",
                "reason_note": "Unknown identity guard check",
            },
        )
    ).status_code == 404
    assert veh["id"] is not None


def test_alembic_0007_upgrade_and_downgrade_on_sqlite(tmp_path: Path) -> None:
    """Verify Alembic 0001..0007 upgrade and 0007..0001 downgrade cleanly on SQLite."""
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
    )
    modules: list[Any] = []
    for idx, fname in enumerate(filenames, start=1):
        spec = importlib.util.spec_from_file_location(f"m000{idx}_t09", versions_dir / fname)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0007.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in modules:
                    mod.upgrade()

            assert "security_watchdog_alerts" in set(inspect(conn).get_table_names())

            with Operations.context(ctx):
                modules[-1].downgrade()

            assert "security_watchdog_alerts" not in set(inspect(conn).get_table_names())

            with Operations.context(ctx):
                for mod in reversed(modules[:-1]):
                    mod.downgrade()
    finally:
        engine.dispose()

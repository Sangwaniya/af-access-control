"""End-to-end unit & migration tests for station walkthrough updates and Pass Card Studio."""

from __future__ import annotations

import base64
import importlib.util
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import create_engine, inspect, select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.device import DeviceRecord
from core_server.models.identity import DevicePinAllocator, IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.visitor_rfid import RfidCardInventory, VisitorPass
from shared_contracts.enums import (
    AdmsCommandVerb,
    DeviceCommandStatus,
    DeviceOperationalMode,
    EnrollmentModule,
    IdentityStatus,
    LaneType,
    PoliceVerificationStatus,
    PresenceState,
    ResidencyType,
    RfidCardStatus,
    SecurityZone,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VerificationMethod,
    VisitorPassStatus,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    EdgeHardwareCapabilitiesResponse,
    mask_id_card_number,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture
async def walkthrough_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager]]:
    """Boot Core Server with seeded roles, gate + desk FRTs, and RFID pool."""
    db_path = tmp_path / "walkthrough_features.db"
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
                    device_pin=100002,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="FEEDER-01",
                    rank="Sgt",
                    full_name="PASS CLERK",
                    role=SystemRole.DATA_FEEDER,
                    password_hash=fast_password_hasher("Feeder!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="SENTRY-01",
                    rank="Cpl",
                    full_name="GATE SENTRY",
                    role=SystemRole.GATE_SENTRY,
                    password_hash=fast_password_hasher("Sentry!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
            ]
        )
        session.add(DevicePinAllocator(singleton_id=1, last_allocated_pin=100010))
        session.add_all(
            [
                DeviceRecord(
                    serial_number="ESSL-SULUR-001",
                    mac_address="02:43:53:00:01:01",
                    display_name="Pass Gate Counter 1",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PASS_COUNTER,
                    operational_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                    last_known_ip="10.43.10.1",
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-003",
                    mac_address="02:43:53:00:01:03",
                    display_name="Main Gate - Car Lane 1",
                    gate_id="G2_MAIN",
                    lane_type=LaneType.FOUR_WHEELER,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    last_known_ip="10.43.10.3",
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-026",
                    mac_address="02:43:53:00:01:26",
                    display_name="Tarang Shakti Gate (Tech Direct)",
                    gate_id="G7_TARANG",
                    lane_type=LaneType.FOUR_WHEELER,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    last_known_ip="10.43.10.26",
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


async def test_walkthrough_living_in_kpi_drilldown_exports_and_rfid_daily_reset(
    walkthrough_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify Living-In tracker/leave/cutoff, KPI drilldowns, exports, ID masking & RFID reset."""
    client, infra = walkthrough_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")
    today_ist = datetime.now(_IST_TZ).date()

    # 1. National ID masking contract: 12-digit Aadhaar masked, non-Aadhaar full
    assert mask_id_card_number("2345 6789 1357", gov_id_type="AADHAAR") == "XXXX-XXXX-1357"
    assert (
        mask_id_card_number("DL-TN38-2026-99", gov_id_type="DRIVING_LICENSE") == "DL-TN38-2026-99"
    )

    # Seed 200 RFID cards
    r_seed = await client.post("/api/v1/visitors/rfid-cards/seed", headers=admin_hdrs)
    assert r_seed.status_code == 200

    # Enroll Living-In (Cpl & Below), Institutional Enclave, and Contractor w/ combined vehicle
    t_liv = await _mint_ticket(client, admin_hdrs)
    liv_resp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_liv},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "CPL-90123",
            "rank_or_title": "Cpl",
            "full_name": "CPL ARJUN DASS",
            "unit_or_org": "43 WING OPS",
            "trade_or_branch": "Rad Fit",
            "phone": "9842200111",
            "residency_type": ResidencyType.LIVING_IN_CPL_BELOW.value,
            "quarter_or_address": "Airmen Billet Block B-12",
            "gov_id_verified_offline": True,
            "gov_id_type": "SERVICE_ID",
            "id_card_number_masked": "AF-ID-90123",
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert liv_resp.status_code == 201, liv_resp.text
    living_in_person = liv_resp.json()
    assert living_in_person["residency_type"] == ResidencyType.LIVING_IN_CPL_BELOW.value
    assert living_in_person["id_card_number_masked"] == "AF-ID-90123"

    t_inst = await _mint_ticket(client, admin_hdrs)
    inst_resp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_inst},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "SGT-88210",
            "rank_or_title": "Sgt",
            "full_name": "SGT M KRISHNAN",
            "unit_or_org": "604 SIG UNIT",
            "residency_type": ResidencyType.INSTITUTIONAL_ENCLAVE.value,
            "quarter_or_address": "SNCO Mess Wing 2",
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert inst_resp.status_code == 201, inst_resp.text

    t_con = await _mint_ticket(client, admin_hdrs)
    con_resp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_con},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-SUP",
            "service_or_emp_no": "401",
            "full_name": "RAMESH CONTRACTOR",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "work_type": "Civil Works",
            "work_place": "Main Runway Dispersal",
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "pv_reference_no": "PV-2026-401",
            "pv_reference_date": (today_ist - timedelta(days=10)).isoformat(),
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=180)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
            "attached_vehicles": [
                {
                    "plate_number": "TN38XY4321",
                    "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
                    "make_model": "Mahindra Bolero",
                    "color": "White",
                    "rc_expiry": (today_ist + timedelta(days=200)).isoformat(),
                    "dl_number": "DL-TN38-401",
                    "dl_expiry": (today_ist + timedelta(days=200)).isoformat(),
                    "insurance_expiry": (today_ist + timedelta(days=200)).isoformat(),
                    "puc_expiry": (today_ist + timedelta(days=200)).isoformat(),
                    "permit_valid_from": today_ist.isoformat(),
                    "permit_valid_until": (today_ist + timedelta(days=180)).isoformat(),
                }
            ],
        },
    )
    assert con_resp.status_code == 201, con_resp.text
    contractor = con_resp.json()

    # ANPR entry for TN38XY4321 so VEHICLES_INSIDE drilldown > 0
    anpr_resp = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={
            "raw_plate_text": "TN38XY4321",
            "gate_id": "G2_MAIN",
            "camera_id": "CAM_MAIN_FRONT",
            "scanned_at": datetime.now(_IST_TZ).replace(microsecond=0).isoformat(),
        },
    )
    assert anpr_resp.status_code == 200, anpr_resp.text

    # Issue SERVICE_VISITOR pass by DATA_FEEDER with RFID #012 + Aadhaar masking + 24H window
    t_vis = await _mint_ticket(client, admin_hdrs)
    vis_resp = await client.post(
        "/api/v1/visitors/passes",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_vis},
        json={
            "visitor_full_name": "KARTIK SERVICE ENG",
            "visitor_phone": "9811223344",
            "visitor_gender": "MALE",
            "permanent_address": "RS Puram, Coimbatore",
            "id_card_number_masked": "234567891357",
            "visit_kind": "OFFICIAL",
            "place_of_visit": "ATC Radar Bay",
            "rc_dl_verified": "DL-TN38-2026-11",
            "nationality": "INDIAN",
            "remarks": "Service calibration",
            "id_verification_source": "MANUAL_GOVT_ID",
            "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
            "host_identity_id": contractor["id"],
            "host_quarter_or_unit": "43 WING OPS",
            "rfid_card_number": 12,
            "purpose_of_visit": "UPS maintenance",
            "checked_in_gate_id": "G2_MAIN",
            "valid_from_time": "08:30",
            "valid_until_time": "19:00",
        },
    )
    assert vis_resp.status_code == 201, vis_resp.text
    vis_pass = vis_resp.json()
    assert vis_pass["id_card_number_masked"] == "XXXX-XXXX-1357"
    assert vis_pass["visit_kind"] == "OFFICIAL"
    assert vis_pass["valid_from_time"] == "08:30"

    # Punch Living-In Cpl OUT at Main Gate -> summary reflects living_in_outside=1
    out_punch_ist = datetime.now(_IST_TZ).replace(microsecond=0) + timedelta(minutes=2)
    att_out_line = (
        f"{living_in_person['device_pin']}\t{out_punch_ist:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0\n"
    )
    att_out = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG", "Stamp": "101"},
        content=att_out_line,
    )
    assert att_out.status_code == 200

    pres_resp = await client.get("/api/v1/command/presence-summary", headers=admin_hdrs)
    assert pres_resp.status_code == 200
    pres = pres_resp.json()
    assert pres["living_in_total"] == 1
    assert pres["living_in_outside"] == 1
    assert pres["living_in_inside"] == 0

    # Living-In Tracker + Cutoff + Leave + Manual Presence
    tr_resp = await client.get("/api/v1/command/living-in", headers=admin_hdrs)
    assert tr_resp.status_code == 200
    assert tr_resp.json()["outside_count"] == 1

    bad_cut = await client.put(
        "/api/v1/command/living-in/cutoff",
        headers=admin_hdrs,
        json={"cutoff_time_ist": "09:30 PM"},
    )
    assert bad_cut.status_code == 422

    cut_ok = await client.put(
        "/api/v1/command/living-in/cutoff",
        headers=admin_hdrs,
        json={"cutoff_time_ist": "21:30"},
    )
    assert cut_ok.status_code == 200
    assert cut_ok.json()["cutoff_time_ist"] == "21:30"

    now_utc = datetime.now(UTC)
    leave_resp = await client.post(
        f"/api/v1/command/living-in/{living_in_person['id']}/leave",
        headers=sentry_hdrs,
        json={
            "leave_from": (now_utc - timedelta(hours=1)).isoformat(),
            "leave_until": (now_utc + timedelta(days=3)).isoformat(),
            "reason": "Casual Leave to Chennai",
        },
    )
    assert leave_resp.status_code == 200, leave_resp.text
    assert leave_resp.json()["is_on_leave_ignored"] is True
    assert leave_resp.json()["is_overdue_outside"] is False

    # Leave-ignored personnel must be excluded from Book Out ONLY, keeping living_in_outside=1
    pres_leave = (await client.get("/api/v1/command/presence-summary", headers=admin_hdrs)).json()
    assert pres_leave["living_in_outside"] == 1
    assert pres_leave["living_in_book_out"] == 0
    assert pres_leave["living_in_on_leave_outside"] == 1
    tr_leave = (await client.get("/api/v1/command/living-in", headers=admin_hdrs)).json()
    assert tr_leave["outside_count"] == 1
    assert tr_leave["book_out_count"] == 0

    clr_leave = await client.delete(
        f"/api/v1/command/living-in/{living_in_person['id']}/leave",
        headers=sentry_hdrs,
    )
    assert clr_leave.status_code == 200
    assert clr_leave.json()["is_on_leave_ignored"] is False

    # Clickable KPI Drilldowns across every box
    for box_key in (
        "TOTAL_IDENTITIES_INSIDE",
        "OUTSIDE_WORKERS_INSIDE",
        "ACTIVE_VISITORS_INSIDE",
        "VEHICLES_INSIDE",
        "LIVING_IN_ALL",
        "LIVING_IN_OUTSIDE",
        "LIVING_IN_BOOK_OUT",
        "TECH_AREA_STILL_NOT_OUT",
        "OPEN_ALERTS",
    ):
        dd_resp = await client.get(
            "/api/v1/command/kpi-drilldown",
            headers=admin_hdrs,
            params={"box_key": box_key},
        )
        assert dd_resp.status_code == 200, f"{box_key}: {dd_resp.text}"

    # Verify Living-In INSIDE marked on leave remains counted in Total Inside Base
    man_in = await client.post(
        f"/api/v1/command/living-in/{living_in_person['id']}/manual-presence",
        headers=sentry_hdrs,
        json={"target_presence": PresenceState.INSIDE.value, "gate_id": "PASS_SECTION"},
    )
    assert man_in.status_code == 200
    await client.post(
        f"/api/v1/command/living-in/{living_in_person['id']}/leave",
        headers=sentry_hdrs,
        json={
            "leave_from": (now_utc - timedelta(hours=1)).isoformat(),
            "leave_until": (now_utc + timedelta(days=2)).isoformat(),
            "reason": "Weekend permission while on station",
        },
    )
    pres_inside_leave = (
        await client.get("/api/v1/command/presence-summary", headers=admin_hdrs)
    ).json()
    assert pres_inside_leave["living_in_inside"] == 1
    assert pres_inside_leave["total_identities_inside"] >= 1
    assert pres_inside_leave["living_in_book_out"] == 0
    await client.delete(
        f"/api/v1/command/living-in/{living_in_person['id']}/leave",
        headers=sentry_hdrs,
    )

    # Verify G7_TARANG acts as a normal Highway <-> Technical Area bidirectional gate
    today_d = datetime.now(_IST_TZ).date()
    g7_ticket = await _mint_ticket(client, admin_hdrs)
    r_g7_user = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": g7_ticket},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-TECH",
            "service_or_emp_no": "707",
            "full_name": "Tech Direct Engineer",
            "phone": "9811100222",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "unit_or_org": "Tech Contractor",
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "pv_reference_no": "PV-2026-707",
            "pv_reference_date": (today_d - timedelta(days=5)).isoformat(),
            "valid_from": (today_d - timedelta(days=1)).isoformat(),
            "valid_until": (today_d + timedelta(days=5)).isoformat(),
            "valid_from_time": "00:00",
            "valid_until_time": "23:59",
            "gate_permissions": [{"gate_id": "G7_TARANG", "is_allowed": True}],
        },
    )
    assert r_g7_user.status_code == 201, r_g7_user.text
    g7_user = r_g7_user.json()
    # Reset pass-desk auto-IN so we simulate arrival from external Highway into G7_TARANG
    async with infra.session_factory() as session:
        g7_init = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(g7_user["id"]))
            )
        ).scalar_one()
        g7_init.presence_state = PresenceState.OUTSIDE
        g7_init.last_accepted_punch_at = None
        g7_init.last_gate_id = None
        await session.commit()
    pres_before_g7 = (
        await client.get("/api/v1/command/presence-summary", headers=admin_hdrs)
    ).json()
    t_g7_punch = datetime.now(_IST_TZ).replace(microsecond=0) + timedelta(minutes=1)
    r_g7_in = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-026", "table": "ATTLOG", "Stamp": "201"},
        content=f"{g7_user['device_pin']}\t{t_g7_punch:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0\n",
    )
    assert r_g7_in.status_code == 200
    pres_g7_in = (await client.get("/api/v1/command/presence-summary", headers=admin_hdrs)).json()
    zone_bc = pres_g7_in["zone_occupancy"]["ZONE_BC_TECHNICAL"]
    assert zone_bc["label"] == "Zone B / C · Technical Area"
    assert zone_bc["total_inside"] == 1
    assert pres_g7_in["total_identities_inside"] == pres_before_g7["total_identities_inside"] + 1
    assert pres_g7_in["tech_area_still_not_out_count"] == 0

    # Punch OUT on G7_TARANG -> exits BOTH Tech Area and Station Base
    t_g7_out = t_g7_punch + timedelta(minutes=2)
    r_g7_out = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-026", "table": "ATTLOG", "Stamp": "202"},
        content=f"{g7_user['device_pin']}\t{t_g7_out:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0\n",
    )
    assert r_g7_out.status_code == 200
    pres_g7_out = (await client.get("/api/v1/command/presence-summary", headers=admin_hdrs)).json()
    assert pres_g7_out["zone_occupancy"]["ZONE_BC_TECHNICAL"]["total_inside"] == 0
    assert pres_g7_out["total_identities_inside"] == pres_before_g7["total_identities_inside"]

    # Simulate expired external contractor INSIDE Tech Area -> flagged TECH_AREA_STILL_NOT_OUT
    async with infra.session_factory() as session:
        tech_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(g7_user["id"]))
            )
        ).scalar_one()
        tech_row.presence_state = PresenceState.INSIDE
        tech_row.last_gate_id = "G7_TARANG"
        tech_row.valid_until = today_d - timedelta(days=1)
        await session.commit()
    tech_dd = (
        await client.get(
            "/api/v1/command/kpi-drilldown",
            headers=admin_hdrs,
            params={"box_key": "TECH_AREA_STILL_NOT_OUT"},
        )
    ).json()
    assert tech_dd["total_count"] == 1
    assert tech_dd["items"][0]["identifier_code"] == g7_user["display_pass_code"]
    # Clean up test contractor before original living-in assertions
    async with infra.session_factory() as session:
        tech_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(g7_user["id"]))
            )
        ).scalar_one()
        tech_row.presence_state = PresenceState.OUTSIDE
        await session.commit()

    # Manual Living-In check-in assertion check
    man_in = await client.post(
        f"/api/v1/command/living-in/{living_in_person['id']}/manual-presence",
        headers=sentry_hdrs,
        json={"target_presence": PresenceState.INSIDE.value, "gate_id": "G2_MAIN"},
    )
    assert man_in.status_code == 200
    assert man_in.json()["resulting_state"] == PresenceState.INSIDE.value

    # Residency filters on identities + universal search
    res_list = await client.get(
        "/api/v1/identities",
        headers=admin_hdrs,
        params={"residency_type": ResidencyType.LIVING_IN_CPL_BELOW.value},
    )
    assert res_list.status_code == 200
    assert [r["id"] for r in res_list.json()] == [living_in_person["id"]]

    univ = await client.get(
        "/api/v1/search",
        headers=admin_hdrs,
        params={
            "residency_type": ResidencyType.INSTITUTIONAL_ENCLAVE.value,
            "presence_state": PresenceState.INSIDE.value,
        },
    )
    assert univ.status_code == 200
    assert any(h["primary_code"] == "SGT-88210" for h in univ.json()["hits"])

    # Offline PDF / DOCX / XLSX exports across Command and Universal Search
    for export_fmt, magic in (
        ("pdf", b"%PDF-1.4"),
        ("docx", b"PK\x03\x04"),
        ("xlsx", b"PK\x03\x04"),
    ):
        cmd_exp = await client.get(
            "/api/v1/command/reports/export",
            headers=admin_hdrs,
            params={"kind": "living_in", "export_format": export_fmt},
        )
        assert cmd_exp.status_code == 200
        assert cmd_exp.content.startswith(magic)

        src_exp = await client.get(
            "/api/v1/search/export",
            headers=admin_hdrs,
            params={"export_format": export_fmt},
        )
        assert src_exp.status_code == 200
        assert src_exp.content.startswith(magic)

    # Daily Visitor RFID Reset releases expired pass card #012 back to AVAILABLE
    async with infra.session_factory() as session:
        vp_row = (
            await session.execute(select(VisitorPass).where(VisitorPass.id == UUID(vis_pass["id"])))
        ).scalar_one()
        vp_row.valid_from = datetime.now(UTC) - timedelta(days=1)
        vp_row.valid_until = datetime.now(UTC) - timedelta(minutes=5)
        await session.commit()

    reset_resp = await client.post("/api/v1/visitors/rfid-cards/daily-reset", headers=feeder_hdrs)
    assert reset_resp.status_code == 200, reset_resp.text
    assert 12 in reset_resp.json()["released_card_numbers"]

    async with infra.session_factory() as session:
        card12 = (
            await session.execute(
                select(RfidCardInventory).where(RfidCardInventory.card_number == 12)
            )
        ).scalar_one()
        vp_after = (
            await session.execute(select(VisitorPass).where(VisitorPass.id == UUID(vis_pass["id"])))
        ).scalar_one()
        assert card12.status is RfidCardStatus.AVAILABLE
        assert card12.current_visitor_pass_id is None
        assert vp_after.status is VisitorPassStatus.EXPIRED


async def test_walkthrough_data_feeder_rbac_units_pass_studio_standby_admin_and_adms(
    walkthrough_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify DATA_FEEDER defaults, Station Units, Pass Studio RBAC, Standby Admin & CLEAR."""
    client, infra = walkthrough_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    today_ist = datetime.now(_IST_TZ).date()

    # 1. DATA_FEEDER RBAC: blocked on Master/Contractor/30d Veteran, allowed on 1-day ESM
    t_df1 = await _mint_ticket(client, admin_hdrs)
    r_30d_esm = await client.post(
        "/api/v1/identities",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_df1},
        json={
            "enrollment_module": EnrollmentModule.SCHOOL_AND_VETERAN.value,
            "category": StationCategory.EX_SERVICEMAN.value,
            "full_name": "HAV MULTI DAY ESM",
            "echs_or_ppo_no": "ECHS-30D-001",
            "valid_from": today_ist.isoformat(),
            "valid_until": (today_ist + timedelta(days=30)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_30d_esm.status_code == 403

    r_1d_esm = await client.post(
        "/api/v1/identities",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_df1},
        json={
            "enrollment_module": EnrollmentModule.SCHOOL_AND_VETERAN.value,
            "category": StationCategory.EX_SERVICEMAN.value,
            "full_name": "HAV ONE DAY ESM",
            "echs_or_ppo_no": "ECHS-1D-002",
            "purpose_or_place": "ECHS Polyclinic",
            "valid_from": today_ist.isoformat(),
            "valid_until": today_ist.isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_1d_esm.status_code == 201, r_1d_esm.text
    esm = r_1d_esm.json()

    # DATA_FEEDER CAN update demographic fields via PATCH, but CANNOT extend validity
    t_patch = await _mint_ticket(client, admin_hdrs)
    r_patch_demo = await client.patch(
        f"/api/v1/identities/{esm['id']}",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_patch},
        json={
            "father_name": "SHYAM SINGH",
            "gender": "MALE",
            "height_cm": 174,
            "eye_color": "Brown",
            "hair_color": "Grey",
            "visible_identification_mark": "Scar on forehead",
            "gov_id_type": "AADHAAR",
            "id_card_number_masked": "998877665544",
        },
    )
    assert r_patch_demo.status_code == 200, r_patch_demo.text
    assert r_patch_demo.json()["id_card_number_masked"] == "XXXX-XXXX-5544"
    assert r_patch_demo.json()["height_cm"] == 174

    t_ext = await _mint_ticket(client, admin_hdrs)
    r_patch_val = await client.patch(
        f"/api/v1/identities/{esm['id']}",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_ext},
        json={"valid_until": (today_ist + timedelta(days=60)).isoformat()},
    )
    assert r_patch_val.status_code == 403

    # 2. Station Unit catalog list & add
    units_before = await client.get("/api/v1/forms/units", headers=feeder_hdrs)
    assert units_before.status_code == 200
    assert len(units_before.json()) >= 1
    add_unit = await client.post(
        "/api/v1/forms/units",
        headers=feeder_hdrs,
        json={"unit_code": "61_SQN", "display_name": "61 Squadron", "parent_group": "FLYING"},
    )
    assert add_unit.status_code == 201, add_unit.text
    assert add_unit.json()["unit_code"] == "61_SQN"

    # 3. Pass Card Builder Studio: 7 built-in defaults, MASTER_ADMIN only mutations
    tpl_list = await client.get("/api/v1/pass-cards/templates", headers=feeder_hdrs)
    assert tpl_list.status_code == 200
    assert len(tpl_list.json()) >= 7
    custom_payload = {
        "template_key": "SQN_CUSTOM_BLUE",
        "title": "61 Sqn Special Slip",
        "target_category": StationCategory.IAF_SERVING.value,
        "layout_config": tpl_list.json()[0]["layout_config"],
    }
    assert (
        await client.post("/api/v1/pass-cards/templates", headers=feeder_hdrs, json=custom_payload)
    ).status_code == 403

    r_create_card = await client.post(
        "/api/v1/pass-cards/templates", headers=admin_hdrs, json=custom_payload
    )
    assert r_create_card.status_code == 201, r_create_card.text
    r_upd_card = await client.put(
        "/api/v1/pass-cards/templates/SQN_CUSTOM_BLUE",
        headers=admin_hdrs,
        json={"title": "61 Sqn Updated Pass"},
    )
    assert r_upd_card.status_code == 200
    assert r_upd_card.json()["version_no"] == 2
    assert (
        await client.delete(
            "/api/v1/pass-cards/templates/STATION_PERSONNEL_DEFAULT", headers=admin_hdrs
        )
    ).status_code == 409
    assert (
        await client.delete("/api/v1/pass-cards/templates/SQN_CUSTOM_BLUE", headers=admin_hdrs)
    ).status_code == 200

    # 4. Standby Device Super Admin (Pri=14, max 7 active, gate+desk sync, auto-revoke, CLEAR LOG)
    t_off = await _mint_ticket(client, admin_hdrs)
    off_resp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_off},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "IAF-44010",
            "rank_or_title": "Sqn Ldr",
            "full_name": "SQN LDR RAO",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert off_resp.status_code == 201, off_resp.text
    rao_identity = off_resp.json()

    # Pass Section BIOPHOTO capture marks OUTSIDE user as ACCEPTED_IN & serves decrypted photo
    fake_png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nFAKE_FACE_PHOTO_PAYLOAD").decode("ascii")
    async with infra.session_factory() as session:
        rao_db = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(rao_identity["id"]))
            )
        ).scalar_one()
        rao_db.presence_state = PresenceState.OUTSIDE
        await session.commit()

    bio_push = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-001", "table": "BIOPHOTO", "Stamp": "20"},
        content=(
            f"BIOPHOTO PIN={rao_identity['device_pin']}\t"
            f"No=0\tIndex=0\tValid=1\tDuress=0\tType=9\tSize=30\tContent={fake_png_b64}\n"
        ),
    )
    assert bio_push.status_code == 200
    photo_resp = await client.get(
        f"/api/v1/biometrics/identities/{rao_identity['id']}/photo",
        headers=feeder_hdrs,
    )
    assert photo_resp.status_code == 200
    assert photo_resp.content.startswith(b"\x89PNG")

    rao_after_bio = (
        await client.get(f"/api/v1/identities/{rao_identity['id']}", headers=admin_hdrs)
    ).json()
    assert rao_after_bio["presence_state"] == PresenceState.INSIDE.value

    # Create 7 Standby Device Super Admins -> 8th rejected with 409
    standby_ops: list[dict[str, Any]] = []
    for idx in range(1, 8):
        op_resp = await client.post(
            "/api/v1/operators",
            headers=admin_hdrs,
            json={
                "service_no": f"STBY-{idx:02d}",
                "rank": "Sgt",
                "full_name": f"STANDBY ADMIN {idx}",
                "role": SystemRole.PASS_AUTHORIZER.value,
                "password": "StandbyPass!123",
                "can_approve_passes": False,
                "enroll_on_frt": True,
                "is_device_super_admin": True,
                "linked_identity_id": rao_identity["id"] if idx == 1 else None,
                "device_admin_valid_until": (today_ist + timedelta(days=15)).isoformat(),
            },
        )
        assert op_resp.status_code == 201, op_resp.text
        standby_ops.append(op_resp.json())

    r_8th = await client.post(
        "/api/v1/operators",
        headers=admin_hdrs,
        json={
            "service_no": "STBY-08",
            "rank": "Sgt",
            "full_name": "STANDBY ADMIN EIGHT",
            "role": SystemRole.PASS_AUTHORIZER.value,
            "password": "StandbyPass!123",
            "can_approve_passes": False,
            "enroll_on_frt": True,
            "is_device_super_admin": True,
            "device_admin_valid_until": (today_ist + timedelta(days=15)).isoformat(),
        },
    )
    assert r_8th.status_code == 409

    # Verify Pri=14 USERINFO queued for gates ESSL-SULUR-003 & ESSL-SULUR-026 (normal G7_TARANG)
    async with infra.session_factory() as session:
        gate_cmds = (
            await session.scalars(
                select(DeviceCommandQueue).where(
                    DeviceCommandQueue.device_serial == "ESSL-SULUR-003"
                )
            )
        ).all()
        g7_cmds = (
            await session.scalars(
                select(DeviceCommandQueue).where(
                    DeviceCommandQueue.device_serial == "ESSL-SULUR-026"
                )
            )
        ).all()
        assert len(gate_cmds) >= 7
        assert len(g7_cmds) >= 7

    # Standby Super Admin punch at Main Gate does NOT queue DELETE USERINFO, and enqueues CLEAR LOG
    stby_pin = standby_ops[0]["device_pin"]
    stby_punch = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG", "Stamp": "21"},
        content=f"{stby_pin}\t{datetime.now(_IST_TZ):%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0\n",
    )
    assert stby_punch.status_code == 200
    async with infra.session_factory() as session:
        raw_admins = (
            await session.scalars(
                select(DeviceCommandQueue).where(
                    DeviceCommandQueue.device_serial == "ESSL-SULUR-003",
                    DeviceCommandQueue.command_verb == AdmsCommandVerb.RAW_ADMIN,
                )
            )
        ).all()
        assert len(raw_admins) >= 1

    # Posting out linked identity auto-revokes linked Standby Device Super Admin & queues delete
    t_post = await _mint_ticket(client, admin_hdrs)
    post_out = await client.post(
        f"/api/v1/lifecycle/identities/{rao_identity['id']}/status",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_post},
        json={"new_status": IdentityStatus.POSTED_OUT.value, "reason_note": "Transferred"},
    )
    assert post_out.status_code == 200, post_out.text
    async with infra.session_factory() as session:
        stby1_row = (
            await session.execute(
                select(SystemOperator).where(SystemOperator.id == UUID(standby_ops[0]["id"]))
            )
        ).scalar_one()
        del_cmds = (
            await session.scalars(
                select(DeviceCommandQueue).where(
                    DeviceCommandQueue.device_serial == "ESSL-SULUR-003",
                    DeviceCommandQueue.command_verb == AdmsCommandVerb.USERINFO_DELETE,
                    DeviceCommandQueue.status == DeviceCommandStatus.PENDING,
                )
            )
        ).all()
        assert stby1_row.is_device_super_admin is False
        assert len(del_cmds) >= 1


def test_alembic_0001_to_0018_upgrade_downgrade_and_schema_parity(tmp_path: Path) -> None:
    """Verify Alembic 0001..0018 upgrade, Base.metadata schema parity & clean 0018 downgrade."""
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
        "0012_software_releases_and_rollouts.py",
        "0013_device_mac_onboarding_and_workstation_roles.py",
        "0014_dynamic_form_templates_and_attachments.py",
        "0015_validity_24h_times.py",
        "0016_walkthrough_features_and_pass_studio.py",
        "0017_visitor_biometrics_and_tarang.py",
        "0018_oneway_gates_sponsors_ba_remarks.py",
    )
    modules: list[Any] = []
    for idx, fname in enumerate(filenames, start=1):
        spec = importlib.util.spec_from_file_location(f"m{idx:04d}_wt", versions_dir / fname)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0018.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in modules:
                    mod.upgrade()

        insp = inspect(engine)
        tables = set(insp.get_table_names())
        assert set(Base.metadata.tables.keys()).issubset(tables)
        assert {
            "pass_card_templates",
            "station_unit_catalog",
            "station_sponsor_type_catalog",
        }.issubset(tables)
        assert {"father_name", "pv_reference_date", "leave_reason"}.issubset(
            {c["name"] for c in insp.get_columns("identities")}
        )
        assert {"is_device_super_admin", "linked_identity_id", "device_admin_valid_until"}.issubset(
            {c["name"] for c in insp.get_columns("system_operators")}
        )
        assert {"device_pin", "biometric_verified_in", "biometrics_encrypted"}.issubset(
            {c["name"] for c in insp.get_columns("visitor_passes")}
        )

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].downgrade()
        assert "station_sponsor_type_catalog" not in set(inspect(engine).get_table_names())

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].upgrade()
        assert "station_sponsor_type_catalog" in set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


async def test_walkthrough_oneway_gates_sponsors_search_ba_remarks_and_exports(
    walkthrough_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify DB sponsor catalog, non-visitor hosting, 941320 search, 1-way gates & exports."""
    client, infra = walkthrough_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")
    today_ist = datetime.now(_IST_TZ).date()

    # 1. Edge BA disconnect grace window default = 300s (5 minutes)
    assert EdgeHardwareCapabilitiesResponse.model_fields["ba_disconnect_grace_sec"].default == 300

    # 2. DB-backed sponsor_type catalog (MASTER_ADMIN write, all active non-visitor sponsors)
    st_list = await client.get("/api/v1/forms/sponsor-types", headers=feeder_hdrs)
    assert st_list.status_code == 200
    codes = {row["sponsor_code"] for row in st_list.json()}
    assert {"AF_PERSONNEL", "OTHER"}.issubset(codes)

    assert (
        await client.post(
            "/api/v1/forms/sponsor-types",
            headers=feeder_hdrs,
            json={"sponsor_code": "MES_PROJECT", "display_name": "MES Special Project"},
        )
    ).status_code == 403

    r_add_st = await client.post(
        "/api/v1/forms/sponsor-types",
        headers=admin_hdrs,
        json={"sponsor_code": "MES_PROJECT", "display_name": "MES Special Project"},
    )
    assert r_add_st.status_code == 201, r_add_st.text
    r_upd_st = await client.patch(
        "/api/v1/forms/sponsor-types/MES_PROJECT",
        headers=admin_hdrs,
        json={"display_name": "MES Runway Project"},
    )
    assert r_upd_st.status_code == 200
    assert r_upd_st.json()["display_name"] == "MES Runway Project"

    # 3. Enroll 941320-F and verify partial substring search ("941320")
    t1 = await _mint_ticket(client, admin_hdrs)
    r_srv = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t1},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "941320-F",
            "rank_or_title": "Sgt",
            "full_name": "SGT VIKAS",
            "phone": "9842201122",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "SMQ-14/B",
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}, {"gate_id": "G3_TECH"}],
        },
    )
    assert r_srv.status_code == 201, r_srv.text
    srv = r_srv.json()

    q_partial = await client.get(
        "/api/v1/identities",
        headers=admin_hdrs,
        params={"service_or_emp_no": "941320"},
    )
    assert q_partial.status_code == 200
    assert any(item["id"] == srv["id"] for item in q_partial.json())

    q_unified = await client.get(
        "/api/v1/identities",
        headers=admin_hdrs,
        params={"search_text": "941320"},
    )
    assert q_unified.status_code == 200
    assert any(item["id"] == srv["id"] for item in q_unified.json())

    # 4. Dependent sponsors domestic helper with custom DB sponsor_type AND hosts visitor
    t2 = await _mint_ticket(client, admin_hdrs)
    r_dep = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t2},
        json={
            "enrollment_module": EnrollmentModule.DEPENDENT_FAMILY.value,
            "category": StationCategory.FAMILY_DEPENDENT.value,
            "sponsor_identity_id": srv["id"],
            "relationship_label": "SPOUSE",
            "full_name": "ANITA SHARMA",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_dep.status_code == 201, r_dep.text
    dep = r_dep.json()

    t3 = await _mint_ticket(client, admin_hdrs)
    r_dom = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t3},
        json={
            "enrollment_module": EnrollmentModule.DOMESTIC_AND_GUEST.value,
            "category": StationCategory.DOMESTIC_SERVANT.value,
            "full_name": "RAJU HELPER",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "pv_reference_no": "PV-2026-991",
            "pv_reference_date": (today_ist - timedelta(days=2)).isoformat(),
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=180)).isoformat(),
            "sponsors": [
                {
                    "sponsor_identity_id": dep["id"],
                    "sponsor_type": "MES_PROJECT",
                    "relationship_label": "COOK",
                    "quarter_no": "SMQ-14/B",
                    "is_primary_sponsor": True,
                }
            ],
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_dom.status_code == 201, r_dom.text
    assert r_dom.json()["approval_lineage"]["active_sponsors"][0]["sponsor_type"] == "MES_PROJECT"

    t4 = await _mint_ticket(client, admin_hdrs)
    r_vis = await client.post(
        "/api/v1/visitors/passes",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t4},
        json={
            "visitor_full_name": "PRIYA RELATIVE",
            "visitor_phone": "9810011223",
            "locality_summary": "Sulur Civil Area",
            "id_verification_source": "MANUAL_GOVT_ID",
            "id_card_number_masked": "998877661122",
            "host_identity_id": dep["id"],
            "host_quarter_or_unit": "SMQ-14/B",
            "purpose_of_visit": "Family Visit",
            "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
            "checked_in_gate_id": "G2_MAIN",
            "valid_until": (
                datetime.now(_IST_TZ).replace(microsecond=0) + timedelta(hours=4)
            ).isoformat(),
        },
    )
    assert r_vis.status_code == 201, r_vis.text

    # Delete custom sponsor type without migrations (while historical link keeps string value)
    r_del_st = await client.delete("/api/v1/forms/sponsor-types/MES_PROJECT", headers=admin_hdrs)
    assert r_del_st.status_code == 200

    # 5. One-way DEDICATED_ENTRY and DEDICATED_EXIT gate punches + bulk cooldown
    async with infra.session_factory() as session:
        session.add_all(
            [
                DeviceRecord(
                    serial_number="ESSL-ONEWAY-IN",
                    mac_address="02:43:53:00:09:01",
                    display_name="Tech Gate Entry Lane",
                    gate_id="G3_TECH",
                    lane_type=LaneType.PEDESTRIAN,
                    operational_mode=DeviceOperationalMode.DEDICATED_ENTRY,
                    last_known_ip="10.43.10.91",
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-ONEWAY-OUT",
                    mac_address="02:43:53:00:09:02",
                    display_name="Tech Gate Exit Lane",
                    gate_id="G3_TECH",
                    lane_type=LaneType.PEDESTRIAN,
                    operational_mode=DeviceOperationalMode.DEDICATED_EXIT,
                    last_known_ip="10.43.10.92",
                    is_enabled=True,
                ),
            ]
        )
        srv_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(srv["id"]))
            )
        ).scalar_one()
        srv_row.presence_state = PresenceState.OUTSIDE
        srv_row.last_accepted_punch_at = None
        await session.commit()

    t_in1 = datetime.now(_IST_TZ).replace(microsecond=0) + timedelta(minutes=1)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-ONEWAY-IN", "table": "ATTLOG", "Stamp": "901"},
        content=f"{srv['device_pin']}\t{t_in1:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0\n",
    )
    t_in2 = t_in1 + timedelta(minutes=3)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-ONEWAY-IN", "table": "ATTLOG", "Stamp": "902"},
        content=f"{srv['device_pin']}\t{t_in2:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0\n",
    )
    mid_state = (await client.get(f"/api/v1/identities/{srv['id']}", headers=admin_hdrs)).json()
    assert mid_state["presence_state"] == PresenceState.INSIDE.value

    t_out = t_in2 + timedelta(minutes=2)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-ONEWAY-OUT", "table": "ATTLOG", "Stamp": "903"},
        content=f"{srv['device_pin']}\t{t_out:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0\n",
    )
    exit_state = (await client.get(f"/api/v1/identities/{srv['id']}", headers=admin_hdrs)).json()
    assert exit_state["presence_state"] == PresenceState.OUTSIDE.value

    r_bulk_cd = await client.post(
        "/api/v1/devices/bulk-cooldown",
        headers=admin_hdrs,
        json={"duplicate_cooldown_sec": 120, "only_gate_terminals": True},
    )
    assert r_bulk_cd.status_code == 200, r_bulk_cd.text
    assert r_bulk_cd.json()["updated_device_count"] >= 2

    # 6. Manual checkout attribution + person log export + KPI drilldown export
    r_man = await client.post(
        "/api/v1/command/manual-checkout",
        headers=sentry_hdrs,
        json={
            "subject_kind": "IDENTITY",
            "subject_id": dep["id"],
            "gate_id": "G2_MAIN",
            "reason_note": "Individual departed with family flight",
        },
    )
    assert r_man.status_code == 200, r_man.text
    tx_rows = (
        await client.get(
            "/api/v1/audit/transactions",
            headers=sentry_hdrs,
            params={"identity_id": dep["id"]},
        )
    ).json()
    assert any(
        isinstance(t.get("manual_action_by"), str)
        and t["manual_action_by"].startswith("Manual by ")
        for t in tx_rows
    )

    exp_person_pdf = await client.get(
        "/api/v1/audit/transactions/export",
        headers=sentry_hdrs,
        params={"identity_id": dep["id"], "export_format": "pdf"},
    )
    assert exp_person_pdf.status_code == 200
    assert exp_person_pdf.content.startswith(b"%PDF")

    exp_kpi_xlsx = await client.get(
        "/api/v1/command/kpi-drilldown/export",
        headers=admin_hdrs,
        params={"box_key": "TOTAL_INSIDE", "export_format": "xlsx"},
    )
    assert exp_kpi_xlsx.status_code == 200
    assert exp_kpi_xlsx.content.startswith(b"PK")

    # 7. BA post-test Remarks edit by Sentry + Master Admin
    r_ba = await client.post(
        "/api/v1/visitors/ba-checks",
        headers=sentry_hdrs,
        json={
            "gate_id": "G2_MAIN",
            "device_serial": "ESSL-SULUR-003",
            "analyzer_serial_no": "SC806-001",
            "subject_identity_id": srv["id"],
            "bac_mg_per_100ml": 0.0,
            "result": "PASS_ZERO_BAC",
            "notes": "Initial test",
        },
    )
    assert r_ba.status_code == 201, r_ba.text
    ba_id = r_ba.json()["id"]
    r_ba_edit = await client.patch(
        f"/api/v1/visitors/ba-checks/{ba_id}/remarks",
        headers=sentry_hdrs,
        json={"notes": "Cleared after second reading"},
    )
    assert r_ba_edit.status_code == 200, r_ba_edit.text
    assert r_ba_edit.json()["notes"] == "Cleared after second reading"

    # 8. Form Studio plate_number regex relaxation allows custom station plate without plate_format
    veh_tpl = (
        await client.get("/api/v1/forms/templates/VEHICLE_ENROLLMENT", headers=admin_hdrs)
    ).json()
    relaxed_fields = [
        ({**f, "regex_pattern": None} if f["field_key"] == "plate_number" else f)
        for f in veh_tpl["schema_payload"]["fields"]
    ]
    r_upd_veh = await client.put(
        "/api/v1/forms/templates/VEHICLE_ENROLLMENT",
        headers=admin_hdrs,
        json={
            "schema_payload": {
                "sections": veh_tpl["schema_payload"]["sections"],
                "fields": relaxed_fields,
            },
            "change_summary": "Relax vehicle plate regex for custom base trailers",
        },
    )
    assert r_upd_veh.status_code == 200, r_upd_veh.text
    t5 = await _mint_ticket(client, admin_hdrs)
    r_veh_custom = await client.post(
        "/api/v1/vehicles",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t5},
        json={
            "owner_identity_id": srv["id"],
            "plate_number": "TRAILER99X",
            "vehicle_category": VehicleCategory.HEAVY_COMMERCIAL.value,
            "make_model": "Tarmac Tug",
            "color": "Yellow",
            "rc_number": "BASE-TUG-99",
            "rc_expiry": (today_ist + timedelta(days=300)).isoformat(),
            "dl_number": "BASE-DL-99",
            "dl_expiry": (today_ist + timedelta(days=300)).isoformat(),
            "permit_valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "permit_valid_until": (today_ist + timedelta(days=300)).isoformat(),
        },
    )
    assert r_veh_custom.status_code == 201, r_veh_custom.text
    assert r_veh_custom.json()["plate_number_normalized"] == "TRAILER99X"
    assert r_veh_custom.json()["plate_format"] == "SPECIAL_INSTITUTIONAL"

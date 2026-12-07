"""Unit & API tests for T-07 Vehicle Registry, Plate Normalizer, 3-Tier Matrix & Cascades."""

from __future__ import annotations

import importlib.util
from collections.abc import AsyncIterator, Callable
from datetime import date, datetime, timedelta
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
from core_server.models.device import DeviceRecord
from core_server.models.identity import IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.vehicle import VehicleGateLog, VehicleRecord
from core_server.services.vehicle_service import (
    InvalidPlateFormatError,
    evaluate_vehicle_compliance,
    normalize_indian_and_military_plate,
)
from shared_contracts.enums import (
    ComplianceAlertTier,
    DeviceOperationalMode,
    EnrollmentModule,
    IdentityStatus,
    LaneType,
    PlateFormat,
    PresenceState,
    PunchDecision,
    ResidencyType,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VehicleDocKind,
    VehicleStatus,
    VerificationMethod,
)
from shared_contracts.schemas import APPROVER_ACTION_PASS

_IST_TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture
async def vehicle_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager]]:
    """Boot Core Server with operators and Pass Gate / Main Gate devices."""
    db_path = tmp_path / "vehicle_t07.db"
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
        session.add_all(
            [
                DeviceRecord(
                    serial_number="ESSL-SULUR-001",
                    mac_address="02:43:53:00:00:01",
                    display_name="Pass Gate Counter 1",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PASS_COUNTER,
                    operational_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-003",
                    mac_address="02:43:53:00:00:03",
                    display_name="Main Gate - Car Lane 1",
                    gate_id="G2_MAIN",
                    lane_type=LaneType.FOUR_WHEELER,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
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


async def _mint_ticket(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": "ESSL-SULUR-001",
            "verify_method": VerificationMethod.FACE.value,
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert resp.status_code == 200
    return str(resp.json()["ticket"])


async def _enroll_identity(
    client: httpx.AsyncClient,
    actor_hdrs: dict[str, str],
    approver_hdrs: dict[str, str],
    payload: dict[str, Any],
) -> dict[str, Any]:
    ticket = await _mint_ticket(client, approver_hdrs)
    resp = await client.post(
        "/api/v1/identities",
        headers={**actor_hdrs, "X-Approver-Biometric-Ticket": ticket},
        json=payload,
    )
    assert resp.status_code == 201, resp.text
    result: dict[str, Any] = resp.json()
    return result


async def _enroll_vehicle(
    client: httpx.AsyncClient,
    actor_hdrs: dict[str, str],
    approver_hdrs: dict[str, str],
    payload: dict[str, Any],
) -> dict[str, Any]:
    ticket = await _mint_ticket(client, approver_hdrs)
    resp = await client.post(
        "/api/v1/vehicles",
        headers={**actor_hdrs, "X-Approver-Biometric-Ticket": ticket},
        json=payload,
    )
    assert resp.status_code == 201, resp.text
    result: dict[str, Any] = resp.json()
    return result


def test_plate_normalizer_indian_hsrp_bh_military_and_invalid() -> None:
    """Verify civilian HSRP, Bharat Series, Military Broad Arrow, and gibberish rejection."""
    assert normalize_indian_and_military_plate("tn-38-bz-4512") == (
        "TN38BZ4512",
        PlateFormat.CIVILIAN_HSRP,
    )
    assert normalize_indian_and_military_plate("dl\u200b 01.cab 1234") == (
        "DL01CAB1234",
        PlateFormat.CIVILIAN_HSRP,
    )
    assert normalize_indian_and_military_plate("24 bh 1234 aa") == (
        "24BH1234AA",
        PlateFormat.BHARAT_SERIES,
    )
    assert normalize_indian_and_military_plate("24-BH-1234-AA") == (
        "24BH1234AA",
        PlateFormat.BHARAT_SERIES,
    )
    assert normalize_indian_and_military_plate("↑ 22D 123456A") == (
        "↑22D123456A",
        PlateFormat.MILITARY_BROAD_ARROW,
    )
    assert normalize_indian_and_military_plate("^22-D-123456-A") == (
        "↑22D123456A",
        PlateFormat.MILITARY_BROAD_ARROW,
    )
    assert normalize_indian_and_military_plate("BA-22D-123456A") == (
        "↑22D123456A",
        PlateFormat.MILITARY_BROAD_ARROW,
    )
    assert normalize_indian_and_military_plate("BA 22D 123456A") == (
        "↑22D123456A",
        PlateFormat.MILITARY_BROAD_ARROW,
    )
    assert normalize_indian_and_military_plate(
        "TRACTOR-01",
        allow_special_institutional=True,
    ) == ("TRACTOR01", PlateFormat.SPECIAL_INSTITUTIONAL)

    for bad_plate in ("", "   ", "!!INVALID!!", "GIBBERISH", "TRACTOR-01", "↑BAD", "123"):
        with pytest.raises(InvalidPlateFormatError):
            normalize_indian_and_military_plate(bad_plate)


def test_pure_three_tier_compliance_matrix() -> None:
    """Verify GREEN, YELLOW (current-month & 30d horizon), RED, unregistered & military."""
    as_of = date(2026, 12, 6)
    owner_code = "28491-F"
    owner = IdentityProfile(
        id=uuid4(),
        device_pin=100001,
        display_pass_code=owner_code,
        enrollment_module=EnrollmentModule.MASTER_PERSONNEL,
        category=StationCategory.IAF_SERVING,
        status=IdentityStatus.ACTIVE,
        service_or_emp_no="28491-F",
        rank_or_title="Wg Cdr",
        full_name="WG CDR SHARMA",
        residency_type=ResidencyType.INSIDE_QUARTER,
        valid_from=as_of - timedelta(days=30),
        valid_until=as_of + timedelta(days=365),
        created_approver_stamp={},
        enrolled_at_device_serial="ESSL-SULUR-001",
        enrolled_at_device_name="Pass Gate Counter 1",
    )

    def _make_vehicle(**overrides: Any) -> VehicleRecord:
        base: dict[str, Any] = {
            "id": uuid4(),
            "vehicle_pass_code": "28491-F.C1",
            "plate_number_normalized": "TN38BZ4512",
            "plate_format": PlateFormat.CIVILIAN_HSRP,
            "owner_identity_id": owner.id,
            "vehicle_category": VehicleCategory.FOUR_WHEELER,
            "make_model": "Maruti Brezza",
            "color": "White",
            "rc_number": "RC-TN38-01",
            "rc_expiry": as_of + timedelta(days=120),
            "dl_number": "DL-TN38-01",
            "dl_holder_name": "WG CDR SHARMA",
            "dl_expiry": as_of + timedelta(days=120),
            "insurance_policy_no": "INS-991",
            "insurance_provider": "NIC",
            "insurance_expiry": as_of + timedelta(days=90),
            "puc_number": "PUC-881",
            "puc_expiry": as_of + timedelta(days=60),
            "exempt_documents": [],
            "permit_valid_from": as_of - timedelta(days=5),
            "permit_valid_until": as_of + timedelta(days=180),
            "status": VehicleStatus.ACTIVE,
            "is_blacklisted": False,
            "presence_state": PresenceState.OUTSIDE,
            "created_approver_stamp": {},
        }
        base.update(overrides)
        return VehicleRecord(**base)

    # 1. All 5 checks > 45 days out -> GREEN
    green_report = evaluate_vehicle_compliance(_make_vehicle(), owner, as_of)
    assert green_report.alert_tier is ComplianceAlertTier.GREEN
    assert green_report.sentry_halt_required is False
    assert green_report.primary_reason == "COMPLIANT"
    assert all(item.tier is ComplianceAlertTier.GREEN for item in green_report.certificate_statuses)

    # 2. Insurance expiring in 12 days (current month) -> YELLOW with exact days_remaining == 12
    yellow_veh = _make_vehicle(insurance_expiry=as_of + timedelta(days=12))
    yellow_report = evaluate_vehicle_compliance(yellow_veh, owner, as_of)
    assert yellow_report.alert_tier is ComplianceAlertTier.YELLOW
    assert yellow_report.sentry_halt_required is False
    assert yellow_report.primary_reason == "INSURANCE_EXPIRING_SOON"
    ins_item = next(
        item
        for item in yellow_report.certificate_statuses
        if item.doc_kind is VehicleDocKind.INSURANCE
    )
    assert ins_item.tier is ComplianceAlertTier.YELLOW
    assert ins_item.days_remaining == 12

    # Verify include_current_month_end horizon toggle
    dec_1 = date(2026, 12, 1)
    dec_25_veh = _make_vehicle(insurance_expiry=date(2026, 12, 25))
    assert (
        evaluate_vehicle_compliance(
            dec_25_veh,
            owner,
            dec_1,
            yellow_warning_days=10,
            include_current_month_end=True,
        ).alert_tier
        is ComplianceAlertTier.YELLOW
    )
    assert (
        evaluate_vehicle_compliance(
            dec_25_veh,
            owner,
            dec_1,
            yellow_warning_days=10,
            include_current_month_end=False,
        ).alert_tier
        is ComplianceAlertTier.GREEN
    )

    # 3. PUC expired yesterday -> RED
    red_puc_veh = _make_vehicle(puc_expiry=as_of - timedelta(days=1))
    red_puc = evaluate_vehicle_compliance(red_puc_veh, owner, as_of)
    assert red_puc.alert_tier is ComplianceAlertTier.RED
    assert red_puc.sentry_halt_required is True
    assert red_puc.primary_reason == "PUC_EXPIRED"

    # 4. Missing RC -> RED
    missing_rc = evaluate_vehicle_compliance(_make_vehicle(rc_expiry=None), owner, as_of)
    assert missing_rc.alert_tier is ComplianceAlertTier.RED
    assert missing_rc.primary_reason == "RC_MISSING"

    # 5. Unregistered plate -> RED ("UNREGISTERED_VEHICLE")
    unreg = evaluate_vehicle_compliance(None, None, as_of)
    assert unreg.alert_tier is ComplianceAlertTier.RED
    assert unreg.sentry_halt_required is True
    assert unreg.primary_reason == "UNREGISTERED_VEHICLE"

    # 6. Military Broad Arrow truck (MILITARY_SERVICE_VEHICLE) with PUC/INSURANCE exempt -> GREEN
    mil_truck = _make_vehicle(
        plate_number_normalized="↑22D123456A",
        plate_format=PlateFormat.MILITARY_BROAD_ARROW,
        vehicle_category=VehicleCategory.MILITARY_SERVICE_VEHICLE,
        insurance_policy_no=None,
        insurance_expiry=None,
        puc_number=None,
        puc_expiry=None,
        exempt_documents=["PUC", "INSURANCE"],
    )
    mil_report = evaluate_vehicle_compliance(mil_truck, owner, as_of)
    assert mil_report.alert_tier is ComplianceAlertTier.GREEN
    assert mil_report.sentry_halt_required is False
    exempt_map = {item.doc_kind: item for item in mil_report.certificate_statuses}
    assert exempt_map[VehicleDocKind.PUC].is_exempt is True
    assert exempt_map[VehicleDocKind.PUC].tier is ComplianceAlertTier.GREEN
    assert exempt_map[VehicleDocKind.INSURANCE].is_exempt is True
    assert exempt_map[VehicleDocKind.INSURANCE].tier is ComplianceAlertTier.GREEN


async def test_front_rear_anpr_60s_dedup_tv_banner_and_halt_states(
    vehicle_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify 60s front+rear camera cooldown, 55-inch TV payload, YELLOW allow, RED halt."""
    client, infra = vehicle_env
    sharma_hdrs = await _login(client, "28491-F", "Sharma!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")

    today_ist = datetime.now(_IST_TZ).date()
    owner = await _enroll_identity(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "28491-F",
            "rank_or_title": "Wg Cdr",
            "full_name": "WG CDR SHARMA",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "P-10/A",
            "valid_from": (today_ist - timedelta(days=2)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )

    car = await _enroll_vehicle(
        client,
        feeder_hdrs,
        sharma_hdrs,
        {
            "owner_identity_id": owner["id"],
            "plate_number": "tn-38-bz-4512",
            "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
            "make_model": "Hyundai Creta",
            "color": "Silver",
            "station_permit_no": "AFS-VEH-1001",
            "rc_number": "RC-TN38-4512",
            "rc_expiry": (today_ist + timedelta(days=120)).isoformat(),
            "dl_number": "DL-TN38-9988",
            "dl_holder_name": "WG CDR SHARMA",
            "dl_expiry": (today_ist + timedelta(days=120)).isoformat(),
            "insurance_policy_no": "POL-4512",
            "insurance_provider": "UIIC",
            "insurance_expiry": (today_ist + timedelta(days=12)).isoformat(),
            "puc_number": "PUC-4512",
            "puc_expiry": (today_ist + timedelta(days=90)).isoformat(),
            "permit_valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "permit_valid_until": (today_ist + timedelta(days=180)).isoformat(),
        },
    )
    c1_code = f"{owner['display_pass_code']}.C1"
    c2_code = f"{owner['display_pass_code']}.C2"
    c3_code = f"{owner['display_pass_code']}.C3"
    assert car["vehicle_pass_code"] == c1_code
    assert car["plate_number_normalized"] == "TN38BZ4512"
    assert car["plate_format"] == PlateFormat.CIVILIAN_HSRP.value
    assert car["compliance_report"]["alert_tier"] == ComplianceAlertTier.YELLOW.value
    ins_badge = next(
        b
        for b in car["compliance_report"]["certificate_statuses"]
        if b["doc_kind"] == VehicleDocKind.INSURANCE.value
    )
    assert ins_badge["days_remaining"] == 12

    # Military service truck defaults to PUC & INSURANCE exempt -> GREEN
    mil_truck = await _enroll_vehicle(
        client,
        feeder_hdrs,
        sharma_hdrs,
        {
            "owner_identity_id": owner["id"],
            "plate_number": "BA-22D-123456A",
            "vehicle_category": VehicleCategory.MILITARY_SERVICE_VEHICLE.value,
            "make_model": "Ashok Leyland Stallion",
            "color": "IAF Blue",
            "rc_number": "IAF-MT-22",
            "rc_expiry": (today_ist + timedelta(days=300)).isoformat(),
            "dl_number": "IAF-DL-22",
            "dl_holder_name": "CPL DRIVER",
            "dl_expiry": (today_ist + timedelta(days=300)).isoformat(),
            "permit_valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "permit_valid_until": (today_ist + timedelta(days=300)).isoformat(),
        },
    )
    assert mil_truck["vehicle_pass_code"] == c2_code
    assert mil_truck["plate_number_normalized"] == "↑22D123456A"
    assert mil_truck["plate_format"] == PlateFormat.MILITARY_BROAD_ARROW.value
    assert set(mil_truck["exempt_documents"]) == {"PUC", "INSURANCE"}
    assert mil_truck["compliance_report"]["alert_tier"] == ComplianceAlertTier.GREEN.value

    # Special institutional plant tractor
    tractor = await _enroll_vehicle(
        client,
        feeder_hdrs,
        sharma_hdrs,
        {
            "owner_identity_id": owner["id"],
            "plate_number": "AFPLANT01",
            "plate_format": PlateFormat.SPECIAL_INSTITUTIONAL.value,
            "vehicle_category": VehicleCategory.HEAVY_COMMERCIAL.value,
            "make_model": "Runway Sweeper",
            "color": "Yellow",
            "rc_number": "PLANT-RC-01",
            "rc_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "dl_number": "PLANT-DL-01",
            "dl_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "insurance_policy_no": "PLANT-INS-01",
            "insurance_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "puc_number": "PLANT-PUC-01",
            "puc_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "permit_valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "permit_valid_until": (today_ist + timedelta(days=200)).isoformat(),
        },
    )
    assert tractor["vehicle_pass_code"] == c3_code
    assert tractor["plate_format"] == PlateFormat.SPECIAL_INSTITUTIONAL.value

    # Front Camera t=0s -> ACCEPTED_IN (INSIDE)
    t0 = datetime.now(_IST_TZ).replace(microsecond=0)
    r_front = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={
            "raw_plate_text": "TN 38 BZ 4512",
            "gate_id": "G2_MAIN",
            "lane_type": LaneType.FOUR_WHEELER.value,
            "camera_id": "CAM_MAIN_FRONT",
            "ocr_confidence": 0.98,
            "scanned_at": t0.isoformat(),
            "duplicate_cooldown_sec": 60,
        },
    )
    assert r_front.status_code == 200, r_front.text
    front_body = r_front.json()
    assert front_body["movement_decision"] == PunchDecision.ACCEPTED_IN.value
    assert front_body["resulting_presence"] == PresenceState.INSIDE.value
    assert front_body["alert_tier"] == ComplianceAlertTier.YELLOW.value
    assert front_body["sentry_halt_required"] is False
    banner = front_body["led_banner"]
    assert banner["gate_id"] == "G2_MAIN"
    assert banner["plate_display"] == "TN38BZ4512"
    assert banner["vehicle_pass_code"] == c1_code
    assert "WG CDR SHARMA" in banner["owner_summary"]
    assert len(banner["certificate_badges"]) == 5

    # Rear Camera t=3s -> DUPLICATE_IGNORED (stays INSIDE, 55" TV banner still returned!)
    r_rear = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={
            "raw_plate_text": "TN-38-BZ-4512",
            "gate_id": "G2_MAIN",
            "lane_type": LaneType.FOUR_WHEELER.value,
            "camera_id": "CAM_MAIN_REAR",
            "ocr_confidence": 0.96,
            "scanned_at": (t0 + timedelta(seconds=3)).isoformat(),
            "duplicate_cooldown_sec": 60,
        },
    )
    assert r_rear.status_code == 200, r_rear.text
    rear_body = r_rear.json()
    assert rear_body["movement_decision"] == PunchDecision.DUPLICATE_IGNORED.value
    assert rear_body["resulting_presence"] == PresenceState.INSIDE.value
    assert rear_body["led_banner"]["plate_display"] == "TN38BZ4512"
    assert rear_body["led_banner"]["movement_decision"] == PunchDecision.DUPLICATE_IGNORED.value

    # Exit scan at t=65s -> ACCEPTED_OUT (OUTSIDE)
    r_exit = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={
            "raw_plate_text": "TN38BZ4512",
            "gate_id": "G2_MAIN",
            "lane_type": LaneType.FOUR_WHEELER.value,
            "camera_id": "CAM_MAIN_EXIT",
            "ocr_confidence": 0.99,
            "scanned_at": (t0 + timedelta(seconds=65)).isoformat(),
            "duplicate_cooldown_sec": 60,
        },
    )
    assert r_exit.status_code == 200, r_exit.text
    exit_body = r_exit.json()
    assert exit_body["movement_decision"] == PunchDecision.ACCEPTED_OUT.value
    assert exit_body["resulting_presence"] == PresenceState.OUTSIDE.value

    # Unregistered plate "KA01ZZ9999" -> RED ("UNREGISTERED_VEHICLE")
    r_unreg = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={
            "raw_plate_text": "KA-01-ZZ-9999",
            "gate_id": "G2_MAIN",
            "camera_id": "CAM_MAIN_FRONT",
            "ocr_confidence": 0.91,
        },
    )
    assert r_unreg.status_code == 200
    unreg_body = r_unreg.json()
    assert unreg_body["alert_tier"] == ComplianceAlertTier.RED.value
    assert unreg_body["primary_reason"] == "UNREGISTERED_VEHICLE"
    assert unreg_body["movement_decision"] == PunchDecision.DENIED_GATE_UNAUTHORIZED.value
    assert unreg_body["sentry_halt_required"] is True
    assert unreg_body["led_banner"]["owner_summary"] is None

    # Special institutional vehicle scans cleanly; unrecognized gibberish returns 422
    r_plant = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={"raw_plate_text": "AFPLANT01", "gate_id": "G5_TECH"},
    )
    assert r_plant.status_code == 200
    assert r_plant.json()["alert_tier"] == ComplianceAlertTier.GREEN.value

    r_bad_ocr = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={"raw_plate_text": "GIBBERISH", "gate_id": "G2_MAIN"},
    )
    assert r_bad_ocr.status_code == 422

    # Verify VehicleGateLog records persisted with led_banner_snapshot
    async with infra.session_factory() as session:
        logs = (await session.execute(select(VehicleGateLog))).scalars().all()
        assert len(logs) == 5
        assert all("headline_banner" in log.led_banner_snapshot for log in logs)


async def test_sponsor_cascade_blacklist_protection_and_lineage(
    vehicle_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify .C1/.C2 cascade, blacklist & manual hold protection, doc renewal, and search."""
    client, infra = vehicle_env
    sharma_hdrs = await _login(client, "28491-F", "Sharma!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")

    today_ist = datetime.now(_IST_TZ).date()
    owner = await _enroll_identity(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "28491-F",
            "rank_or_title": "Wg Cdr",
            "full_name": "WG CDR SHARMA",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": (today_ist - timedelta(days=5)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )

    def _car_payload(plate: str) -> dict[str, Any]:
        return {
            "owner_identity_id": owner["id"],
            "plate_number": plate,
            "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
            "make_model": "Tata Nexon",
            "color": "Blue",
            "rc_number": f"RC-{plate}",
            "rc_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "dl_number": f"DL-{plate}",
            "dl_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "insurance_policy_no": f"INS-{plate}",
            "insurance_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "puc_number": f"PUC-{plate}",
            "puc_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "permit_valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "permit_valid_until": (today_ist + timedelta(days=200)).isoformat(),
        }

    c1 = await _enroll_vehicle(client, feeder_hdrs, sharma_hdrs, _car_payload("24-BH-1234-AA"))
    c2 = await _enroll_vehicle(client, feeder_hdrs, sharma_hdrs, _car_payload("TN-38-AA-1111"))
    c3 = await _enroll_vehicle(client, feeder_hdrs, sharma_hdrs, _car_payload("TN-38-AA-2222"))
    assert [c1["vehicle_pass_code"], c2["vehicle_pass_code"], c3["vehicle_pass_code"]] == [
        "28491-F.C1",
        "28491-F.C2",
        "28491-F.C3",
    ]
    assert c1["plate_format"] == PlateFormat.BHARAT_SERIES.value
    assert c1["approval_lineage"]["created_approval"]["approver_full_name"] == "WG CDR SHARMA"
    assert c1["approval_lineage"]["last_renewal_approval"] is None

    # Blacklist .C2 and manually suspend .C3
    t_bl = await _mint_ticket(client, sharma_hdrs)
    r_bl = await client.post(
        f"/api/v1/vehicles/{c2['id']}/blacklist",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_bl},
        json={"is_blacklisted": True, "reason": "Stolen vehicle alert"},
    )
    assert r_bl.status_code == 200
    assert r_bl.json()["status"] == VehicleStatus.BLACKLISTED.value
    assert r_bl.json()["is_blacklisted"] is True
    assert r_bl.json()["compliance_report"]["alert_tier"] == ComplianceAlertTier.RED.value

    t_ms = await _mint_ticket(client, sharma_hdrs)
    r_ms = await client.post(
        f"/api/v1/vehicles/{c3['id']}/blacklist",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_ms},
        json={"target_status": VehicleStatus.SUSPENDED.value, "reason": "Pending inquiry"},
    )
    assert r_ms.status_code == 200
    assert r_ms.json()["status"] == VehicleStatus.SUSPENDED.value
    assert r_ms.json()["status_reason"] == "MANUAL_VEHICLE_SUSPENSION"

    # Suspend WG CDR SHARMA -> .C1 cascades to SUSPENDED (RED at gate)
    t_susp = await _mint_ticket(client, sharma_hdrs)
    r_susp = await client.post(
        f"/api/v1/lifecycle/identities/{owner['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_susp},
        json={"new_status": IdentityStatus.SUSPENDED.value, "reason_note": "Admin suspension"},
    )
    assert r_susp.status_code == 200

    c1_during_susp = await client.get(f"/api/v1/vehicles/{c1['id']}", headers=sharma_hdrs)
    assert c1_during_susp.status_code == 200
    assert c1_during_susp.json()["status"] == VehicleStatus.SUSPENDED.value
    assert c1_during_susp.json()["status_reason"] == "OWNER_SUSPENDED:28491-F"
    assert c1_during_susp.json()["compliance_report"]["alert_tier"] == ComplianceAlertTier.RED.value

    anpr_red = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={"raw_plate_text": "24 BH 1234 AA", "gate_id": "G2_MAIN"},
    )
    assert anpr_red.status_code == 200
    assert anpr_red.json()["alert_tier"] == ComplianceAlertTier.RED.value
    assert anpr_red.json()["movement_decision"] == PunchDecision.DENIED_SUSPENDED.value
    assert anpr_red.json()["sentry_halt_required"] is True
    assert anpr_red.json()["resulting_presence"] == PresenceState.OUTSIDE.value

    # Reinstate WG CDR SHARMA -> .C1 returns ACTIVE, .C2 stays BLACKLISTED, .C3 stays SUSPENDED
    t_rein = await _mint_ticket(client, sharma_hdrs)
    r_rein = await client.post(
        f"/api/v1/lifecycle/identities/{owner['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_rein},
        json={"new_status": IdentityStatus.ACTIVE.value, "reason_note": "Clearance restored"},
    )
    assert r_rein.status_code == 200

    c1_after = (await client.get("/api/v1/vehicles/24-bh-1234-aa", headers=sharma_hdrs)).json()
    assert c1_after["status"] == VehicleStatus.ACTIVE.value
    assert c1_after["status_reason"] == "OWNER_REINSTATED"
    assert c1_after["compliance_report"]["alert_tier"] == ComplianceAlertTier.GREEN.value

    anpr_green = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={"raw_plate_text": "24BH1234AA", "gate_id": "G2_MAIN"},
    )
    assert anpr_green.status_code == 200
    assert anpr_green.json()["alert_tier"] == ComplianceAlertTier.GREEN.value
    assert anpr_green.json()["movement_decision"] == PunchDecision.ACCEPTED_IN.value

    c2_after = (await client.get(f"/api/v1/vehicles/{c2['id']}", headers=sharma_hdrs)).json()
    assert c2_after["status"] == VehicleStatus.BLACKLISTED.value
    assert c2_after["is_blacklisted"] is True
    assert c2_after["compliance_report"]["alert_tier"] == ComplianceAlertTier.RED.value

    c3_after = (await client.get(f"/api/v1/vehicles/{c3['id']}", headers=sharma_hdrs)).json()
    assert c3_after["status"] == VehicleStatus.SUSPENDED.value
    assert c3_after["status_reason"] == "MANUAL_VEHICLE_SUSPENSION"
    assert c3_after["compliance_report"]["alert_tier"] == ComplianceAlertTier.RED.value

    # Renew .C1 documents and verify immutable created_approval + new last_renewal_approval
    async with infra.session_factory() as session:
        c1_row = (
            await session.execute(select(VehicleRecord).where(VehicleRecord.id == UUID(c1["id"])))
        ).scalar_one()
        c1_row.status = VehicleStatus.EXPIRED
        await session.commit()

    t_doc = await _mint_ticket(client, sharma_hdrs)
    r_doc = await client.patch(
        f"/api/v1/vehicles/{c1['id']}/documents",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_doc},
        json={
            "puc_number": "PUC-RENEWED-99",
            "puc_expiry": (today_ist + timedelta(days=365)).isoformat(),
            "permit_valid_until": (today_ist + timedelta(days=365)).isoformat(),
        },
    )
    assert r_doc.status_code == 200, r_doc.text
    doc_body = r_doc.json()
    assert doc_body["status"] == VehicleStatus.ACTIVE.value
    assert doc_body["puc_number"] == "PUC-RENEWED-99"
    assert (
        doc_body["approval_lineage"]["created_approval"]["approved_at"]
        == c1["approval_lineage"]["created_approval"]["approved_at"]
    )
    assert doc_body["approval_lineage"]["last_renewal_approval"] is not None

    # Search filtering by auto-normalized plate, owner, and alert_tier
    s_plate = await client.get(
        "/api/v1/vehicles",
        headers=sharma_hdrs,
        params={"plate_number": "24 bh 1234 aa"},
    )
    assert s_plate.status_code == 200
    assert [v["vehicle_pass_code"] for v in s_plate.json()] == ["28491-F.C1"]

    s_red = await client.get(
        "/api/v1/vehicles",
        headers=sharma_hdrs,
        params={"owner_identity_id": owner["id"], "alert_tier": ComplianceAlertTier.RED.value},
    )
    assert s_red.status_code == 200
    assert {v["vehicle_pass_code"] for v in s_red.json()} == {"28491-F.C2", "28491-F.C3"}

    # Unblacklist .C2, verify RBAC blocks feeder blacklist and unknown vehicle returns 404
    assert (
        await client.post(
            f"/api/v1/vehicles/{c2['id']}/blacklist",
            headers=feeder_hdrs,
            json={"is_blacklisted": False, "reason": "Feeder forbidden"},
        )
    ).status_code == 403

    t_unbl = await _mint_ticket(client, sharma_hdrs)
    r_unbl = await client.post(
        f"/api/v1/vehicles/{c2['id']}/blacklist",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_unbl},
        json={"is_blacklisted": False, "reason": "Police recovery cleared"},
    )
    assert r_unbl.status_code == 200
    assert r_unbl.json()["status"] == VehicleStatus.ACTIVE.value
    assert r_unbl.json()["is_blacklisted"] is False

    assert (await client.get(f"/api/v1/vehicles/{uuid4()}", headers=sharma_hdrs)).status_code == 404

    # Test sweep_expired_vehicles & owner expiry cascade + renew reinstatement
    expired_veh = await _enroll_vehicle(
        client,
        feeder_hdrs,
        sharma_hdrs,
        {
            **_car_payload("KA-01-AB-9090"),
            "permit_valid_from": (today_ist - timedelta(days=5)).isoformat(),
            "permit_valid_until": (today_ist + timedelta(days=10)).isoformat(),
        },
    )
    t_sweep = await _mint_ticket(client, sharma_hdrs)
    r_sweep = await client.post(
        "/api/v1/lifecycle/sweep-expired",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_sweep},
        json={"as_of_date": (today_ist + timedelta(days=20)).isoformat()},
    )
    assert r_sweep.status_code == 200
    exp_after_sweep = (
        await client.get(f"/api/v1/vehicles/{expired_veh['id']}", headers=sharma_hdrs)
    ).json()
    assert exp_after_sweep["status"] == VehicleStatus.EXPIRED.value
    assert exp_after_sweep["status_reason"] == "PERMIT_EXPIRED"

    # Renew vehicle documents back to valid date -> restores EXPIRED -> ACTIVE
    t_ren_exp = await _mint_ticket(client, sharma_hdrs)
    r_ren_exp = await client.patch(
        f"/api/v1/vehicles/{expired_veh['id']}/documents",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_ren_exp},
        json={"permit_valid_until": (today_ist + timedelta(days=180)).isoformat()},
    )
    assert r_ren_exp.status_code == 200
    assert r_ren_exp.json()["status"] == VehicleStatus.ACTIVE.value

    # Duplicate plate conflict -> 409, unknown owner -> 404, bad date range -> 422
    t_dup = await _mint_ticket(client, sharma_hdrs)
    assert (
        await client.post(
            "/api/v1/vehicles",
            headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_dup},
            json=_car_payload("24BH1234AA"),
        )
    ).status_code == 409

    t_miss_owner = await _mint_ticket(client, sharma_hdrs)
    assert (
        await client.post(
            "/api/v1/vehicles",
            headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_miss_owner},
            json={**_car_payload("TN-38-ZZ-7777"), "owner_identity_id": str(uuid4())},
        )
    ).status_code == 404

    t_bad_doc = await _mint_ticket(client, sharma_hdrs)
    assert (
        await client.patch(
            f"/api/v1/vehicles/{c1['id']}/documents",
            headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_bad_doc},
            json={
                "permit_valid_from": (today_ist + timedelta(days=50)).isoformat(),
                "permit_valid_until": (today_ist + timedelta(days=10)).isoformat(),
            },
        )
    ).status_code == 422

    chain = await client.get("/api/v1/audit/verify-chain", headers=sharma_hdrs)
    assert chain.status_code == 200
    assert chain.json()["valid"] is True


def test_alembic_0005_upgrade_and_downgrade_on_sqlite(tmp_path: Path) -> None:
    """Verify Alembic 0001 -> ... -> 0005 upgrade and clean 0005 downgrade on SQLite."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    versions_dir = Path(__file__).resolve().parents[2] / "alembic" / "versions"
    modules: list[Any] = []
    for idx, filename in enumerate(
        (
            "0001_vault_devices_logs_audit.py",
            "0002_identities_hierarchy_and_permissions.py",
            "0003_lifecycle_reasons_and_qr_version.py",
            "0004_biometrics_visitors_rfid_ba.py",
            "0005_vehicles_documents_and_anpr_logs.py",
        ),
        start=1,
    ):
        spec = importlib.util.spec_from_file_location(f"m000{idx}_t07", versions_dir / filename)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    m1, m2, m3, m4, m5 = modules
    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0005.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m1.upgrade()
                m2.upgrade()
                m3.upgrade()
                m4.upgrade()
                m5.upgrade()

            tables_up = set(inspect(conn).get_table_names())
            assert {"vehicles", "vehicle_gate_logs"}.issubset(tables_up)
            vehicle_cols = {c["name"] for c in inspect(conn).get_columns("vehicles")}
            assert {
                "vehicle_pass_code",
                "plate_number_normalized",
                "exempt_documents",
                "created_approver_stamp",
            }.issubset(vehicle_cols)

            with Operations.context(ctx):
                m5.downgrade()

            tables_down = set(inspect(conn).get_table_names())
            assert "vehicles" not in tables_down
            assert "vehicle_gate_logs" not in tables_down

            with Operations.context(ctx):
                m4.downgrade()
                m3.downgrade()
                m2.downgrade()
                m1.downgrade()
    finally:
        engine.dispose()

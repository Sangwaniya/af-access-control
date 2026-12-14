"""Unit tests for T-10 no-code custom rules, custom enrollment fields, and role toggles."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.device import DeviceRecord
from core_server.models.operator import SystemOperator
from core_server.services.live_event_bus import LiveEventBus
from shared_contracts.enums import (
    CustomFieldType,
    EnrollmentModule,
    LaneType,
    PresenceState,
    PunchDecision,
    ResidencyType,
    RoleCapabilityKey,
    RuleEffectKind,
    RuleTargetScope,
    SecurityZone,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VerificationMethod,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_ACCESS_WINDOW,
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
    GateWallLiveEvent,
)
from simulators.station_topology import build_afs_sulur_38_topology

_IST_TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture
async def rules_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager, Any]]:
    """Boot Core Server with multi-role operators and Pass/Main/Tech devices."""
    db_path = tmp_path / "custom_rules_and_roles.db"
    settings = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}",
    )
    infra = InfraManager(settings)
    async with infra.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    topology = {spec.serial_number: spec for spec in build_afs_sulur_38_topology()}
    selected = ("ESSL-SULUR-001", "ESSL-SULUR-003", "ESSL-SULUR-015")

    async with infra.session_factory() as session:
        session.add_all(
            [
                SystemOperator(
                    service_no="CMD-ADMIN",
                    rank="Wg Cdr",
                    full_name="Station Security Officer",
                    role=SystemRole.MASTER_ADMIN,
                    password_hash=fast_password_hasher("CmdAdmin!123"),
                    device_pin=1,
                    can_approve_passes=True,
                ),
                SystemOperator(
                    service_no="AUTH-01",
                    rank="Flt Lt",
                    full_name="Pass Approver",
                    role=SystemRole.PASS_AUTHORIZER,
                    password_hash=fast_password_hasher("Auth!1234"),
                    device_pin=2,
                    can_approve_passes=True,
                ),
                SystemOperator(
                    service_no="FEEDER-01",
                    rank="Cpl",
                    full_name="Clerk Operator",
                    role=SystemRole.DATA_FEEDER,
                    password_hash=fast_password_hasher("Feeder!123"),
                    device_pin=3,
                    can_approve_passes=False,
                ),
                SystemOperator(
                    service_no="SENTRY-01",
                    rank="Sgt",
                    full_name="Gate Sentry",
                    role=SystemRole.GATE_SENTRY,
                    password_hash=fast_password_hasher("Sentry!123"),
                    device_pin=4,
                    can_approve_passes=False,
                ),
                SystemOperator(
                    service_no="VIEWER-01",
                    rank="Gp Capt",
                    full_name="Station Commander",
                    role=SystemRole.COMMAND_VIEWER,
                    password_hash=fast_password_hasher("Viewer!123"),
                    device_pin=5,
                    can_approve_passes=False,
                ),
            ]
        )
        for idx, serial in enumerate(selected, start=1):
            spec = topology[serial]
            session.add(
                DeviceRecord(
                    serial_number=spec.serial_number,
                    mac_address=spec.mac_address,
                    display_name=spec.display_name,
                    gate_id=spec.gate_id,
                    lane_type=spec.lane_type,
                    operational_mode=spec.operational_mode,
                    duplicate_cooldown_sec=spec.duplicate_cooldown_sec,
                    last_known_ip=f"10.46.0.{idx}",
                    is_enabled=True,
                )
            )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://core.local") as client:
            yield (client, infra, app)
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
    hdrs: dict[str, str],
    *,
    action: str = APPROVER_ACTION_PASS,
) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=hdrs,
        json={
            "device_serial": "ESSL-SULUR-001",
            "verify_method": VerificationMethod.FACE.value,
            "action": action,
        },
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["ticket"])


async def test_custom_access_rules_guardrails_precedence_and_effects(
    rules_env: tuple[httpx.AsyncClient, InfraManager, Any],
) -> None:
    """Verify no-code rule guardrails, overtime bypass, DENY precedence, cooldown, & BA prompt."""
    client, _infra, app = rules_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    today_ist = datetime.now(_IST_TZ).date()

    # Guardrail rejections: missing/over-30d expiry on TEMP_BYPASS, missing int on OVERRIDE_COOLDOWN
    for bad_rule in (
        {
            "rule_code": "RULE-NO-UNTIL",
            "display_name": "Unbounded bypass",
            "target_scope": RuleTargetScope.PERSONNEL_PUNCH.value,
            "effect_kind": RuleEffectKind.ALLOW_TEMPORARY_WINDOW_BYPASS.value,
            "rule_message": "Invalid",
        },
        {
            "rule_code": "RULE-TOO-LONG",
            "display_name": "45-day bypass",
            "target_scope": RuleTargetScope.PERSONNEL_PUNCH.value,
            "effect_kind": RuleEffectKind.ALLOW_TEMPORARY_WINDOW_BYPASS.value,
            "valid_from": datetime.now(UTC).isoformat(),
            "valid_until": (datetime.now(UTC) + timedelta(days=45)).isoformat(),
            "rule_message": "Too long",
        },
        {
            "rule_code": "RULE-NO-COOLDOWN-INT",
            "display_name": "Missing int",
            "target_scope": RuleTargetScope.PERSONNEL_PUNCH.value,
            "effect_kind": RuleEffectKind.OVERRIDE_COOLDOWN_SEC.value,
            "rule_message": "Missing seconds",
        },
    ):
        t_bad = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
        r_bad = await client.post(
            "/api/v1/policies/rules",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_bad},
            json=bad_rule,
        )
        assert r_bad.status_code == 422

    # Create DAY_08_17 shift window + contractor worker & vehicle
    t_win = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_ACCESS_WINDOW)
    await client.post(
        "/api/v1/access-windows",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_win},
        json={
            "window_code": "SHIFT_08_17",
            "adms_timezone_id": 5,
            "display_name": "Day Shift",
            "start_time_ist": "08:00:00",
            "end_time_ist": "17:00:00",
            "allowed_weekdays": [0, 1, 2, 3, 4, 5, 6],
            "allowed_gate_ids": ["G5_TECH", "G2_MAIN"],
        },
    )
    t_s = await _mint_ticket(client, admin_hdrs)
    sponsor = (
        await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_s},
            json={
                "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
                "category": StationCategory.IAF_SERVING.value,
                "service_or_emp_no": "IAF-40404",
                "rank_or_title": "Flt Lt",
                "full_name": "Priya Menon",
                "unit_or_org": "43 WING",
                "residency_type": ResidencyType.INSIDE_QUARTER.value,
                "valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "valid_until": (today_ist + timedelta(days=365)).isoformat(),
                "gate_permissions": [{"gate_id": "G2_MAIN"}],
            },
        )
    ).json()

    t_w = await _mint_ticket(client, admin_hdrs)
    worker = (
        await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_w},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "org_prefix": "MES-RWY",
                "service_or_emp_no": "301",
                "full_name": "Runway Paving Worker",
                "unit_or_org": "MES RUNWAY",
                "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
                "custom_metadata": {"zone_badge": "RUNWAY_CREW"},
                "valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "valid_until": (today_ist + timedelta(days=180)).isoformat(),
                "gate_permissions": [
                    {"gate_id": "G5_TECH", "window_code": "SHIFT_08_17"},
                    {"gate_id": "G2_MAIN", "window_code": "SHIFT_08_17"},
                ],
            },
        )
    ).json()
    w_pin = int(worker["device_pin"])

    t_v = await _mint_ticket(client, admin_hdrs)
    await client.post(
        "/api/v1/vehicles",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_v},
        json={
            "owner_identity_id": sponsor["id"],
            "plate_number": "TN38EF5555",
            "vehicle_category": VehicleCategory.HEAVY_COMMERCIAL.value,
            "make_model": "Tata Tipper",
            "color": "Yellow",
            "rc_expiry": (today_ist + timedelta(days=120)).isoformat(),
            "dl_expiry": (today_ist + timedelta(days=120)).isoformat(),
            "insurance_expiry": (today_ist + timedelta(days=120)).isoformat(),
            "puc_expiry": (today_ist + timedelta(days=120)).isoformat(),
            "permit_valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "permit_valid_until": (today_ist + timedelta(days=120)).isoformat(),
        },
    )

    # Use tomorrow (future_day) so ATTLOG timestamps are always after enrollment now_utc.
    # First punch OUT at G2_MAIN in shift window (09:00 IST) so worker starts OUTSIDE cleanly.
    future_day = today_ist + timedelta(days=1)
    in_shift = datetime(future_day.year, future_day.month, future_day.day, 9, 0, 0, tzinfo=_IST_TZ)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
        content=f"{w_pin}\t{in_shift:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )

    # Without overtime bypass rule -> off-shift 21:00 punch denied
    late_dt = datetime(future_day.year, future_day.month, future_day.day, 21, 0, 0, tzinfo=_IST_TZ)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-015", "table": "ATTLOG"},
        content=f"{w_pin}\t{late_dt:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )
    w_state1 = (await client.get(f"/api/v1/identities/{worker['id']}", headers=admin_hdrs)).json()
    assert w_state1["presence_state"] == PresenceState.OUTSIDE.value

    # Create 4 no-code rules: OT bypass + cooldown 15s + BA prompt + RFID DENY
    ot_from = datetime.now(UTC) - timedelta(hours=1)
    ot_until = datetime.now(UTC) + timedelta(days=7)
    rule_specs: list[dict[str, Any]] = [
        {
            "rule_code": "RULE-MES-RUNWAY-OT",
            "display_name": "MES Runway Night Paving OT Bypass",
            "priority": 100,
            "target_scope": RuleTargetScope.PERSONNEL_PUNCH.value,
            "conditions": {
                "categories": [StationCategory.MES_WORKER.value],
                "gate_ids": ["G5_TECH"],
                "start_time_ist": "17:00:00",
                "end_time_ist": "23:59:00",
                "custom_metadata_equals": {"zone_badge": "RUNWAY_CREW"},
            },
            "effect_kind": RuleEffectKind.ALLOW_TEMPORARY_WINDOW_BYPASS.value,
            "valid_from": ot_from.isoformat(),
            "valid_until": ot_until.isoformat(),
            "rule_message": "Approved runway overtime shift",
        },
        {
            "rule_code": "RULE-FAST-COOLDOWN",
            "display_name": "Runway crew 15s turn-around",
            "priority": 110,
            "target_scope": RuleTargetScope.PERSONNEL_PUNCH.value,
            "conditions": {"categories": [StationCategory.MES_WORKER.value]},
            "effect_kind": RuleEffectKind.OVERRIDE_COOLDOWN_SEC.value,
            "effect_value_int": 15,
            "rule_message": "Fast turnaround enabled",
        },
        {
            "rule_code": "RULE-BA-MES-CHECK",
            "display_name": "MES Mandatory Breathalyzer Prompt",
            "priority": 120,
            "target_scope": RuleTargetScope.PERSONNEL_PUNCH.value,
            "conditions": {"categories": [StationCategory.MES_WORKER.value]},
            "effect_kind": RuleEffectKind.REQUIRE_BA_CHECK_PROMPT.value,
            "rule_message": "Sentry Breathalyzer test required",
        },
        {
            "rule_code": "RULE-DENY-RFID-TECH",
            "display_name": "Deny RFID even during OT window at Tech Gate",
            "priority": 50,
            "target_scope": RuleTargetScope.PERSONNEL_PUNCH.value,
            "conditions": {
                "gate_ids": ["G5_TECH"],
                "verify_methods": [VerificationMethod.RFID_CARD.value],
            },
            "effect_kind": RuleEffectKind.DENY_ACCESS.value,
            "rule_message": "RFID forbidden at Tech Gate",
        },
        {
            "rule_code": "RULE-HMV-BAN-MAIN",
            "display_name": "Divert heavy commercial off Main Gate",
            "priority": 40,
            "target_scope": RuleTargetScope.VEHICLE_ANPR.value,
            "conditions": {
                "gate_ids": ["G2_MAIN"],
                "vehicle_categories": [VehicleCategory.HEAVY_COMMERCIAL.value],
            },
            "effect_kind": RuleEffectKind.DENY_ACCESS.value,
            "rule_message": "Heavy commercial banned at Main Gate",
        },
    ]
    created_ids: dict[str, str] = {}
    for spec in rule_specs:
        t_r = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
        r_c = await client.post(
            "/api/v1/policies/rules",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_r},
            json=spec,
        )
        assert r_c.status_code == 201, r_c.text
        created_ids[str(spec["rule_code"])] = r_c.json()["id"]

    # Duplicate rule_code -> 409
    t_dup = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_dup = await client.post(
        "/api/v1/policies/rules",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_dup},
        json=rule_specs[-1],
    )
    assert r_dup.status_code == 409

    # DENY_ACCESS beats ALLOW_TEMPORARY_WINDOW_BYPASS when punching RFID (verify=4) at G5_TECH!
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-015", "table": "ATTLOG"},
        content=f"{w_pin}\t{(late_dt + timedelta(minutes=1)):%Y-%m-%d %H:%M:%S}\t0\t4\t0\t0",
    )
    w_after_rfid = (
        await client.get(f"/api/v1/identities/{worker['id']}", headers=admin_hdrs)
    ).json()
    assert w_after_rfid["presence_state"] == PresenceState.OUTSIDE.value

    # FACE punch (verify=15) ACCEPTED_IN via overtime rule + emits BA check prompt!
    bus: LiveEventBus = app.state.live_event_bus
    async with bus.subscribe_gate("G5_TECH") as q_g5:
        await client.post(
            "/iclock/cdata.aspx",
            params={"SN": "ESSL-SULUR-015", "table": "ATTLOG"},
            content=f"{w_pin}\t{(late_dt + timedelta(minutes=2)):%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
        )
        evt: GateWallLiveEvent = await asyncio.wait_for(q_g5.get(), timeout=2.0)
        assert evt.personnel_banner is not None
        assert evt.personnel_banner.ba_check_prompt_required is True

    w_in = (await client.get(f"/api/v1/identities/{worker['id']}", headers=admin_hdrs)).json()
    assert w_in["presence_state"] == PresenceState.INSIDE.value

    # 20s later (>15s custom cooldown, <60s default) flips back to OUTSIDE!
    cooldown_ts = late_dt + timedelta(minutes=2, seconds=20)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-015", "table": "ATTLOG"},
        content=f"{w_pin}\t{cooldown_ts:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )
    w_out = (await client.get(f"/api/v1/identities/{worker['id']}", headers=admin_hdrs)).json()
    assert w_out["presence_state"] == PresenceState.OUTSIDE.value

    # VEHICLE_ANPR DENY rule blocks heavy commercial truck at G2_MAIN
    anpr_denied = (
        await client.post(
            "/api/v1/vehicles/edge/anpr-event",
            headers=admin_hdrs,
            json={
                "gate_id": "G2_MAIN",
                "lane_type": LaneType.HEAVY_VEHICLE.value,
                "camera_id": "ANPR-G2-HV",
                "raw_plate_text": "TN38EF5555",
            },
        )
    ).json()
    assert anpr_denied["movement_decision"] == PunchDecision.DENIED_GATE_UNAUTHORIZED.value
    assert anpr_denied["sentry_halt_required"] is True

    # PATCH to disable HMV ban -> vehicle immediately allowed again; DELETE rule -> cleanup verified
    t_patch = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_patch = await client.patch(
        f"/api/v1/policies/rules/{created_ids['RULE-HMV-BAN-MAIN']}",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_patch},
        json={"is_enabled": False},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["is_enabled"] is False

    anpr_ok = (
        await client.post(
            "/api/v1/vehicles/edge/anpr-event",
            headers=admin_hdrs,
            json={
                "gate_id": "G2_MAIN",
                "lane_type": LaneType.HEAVY_VEHICLE.value,
                "camera_id": "ANPR-G2-HV",
                "raw_plate_text": "TN38EF5555",
            },
        )
    ).json()
    assert anpr_ok["movement_decision"] == PunchDecision.ACCEPTED_IN.value

    t_del = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_del = await client.delete(
        f"/api/v1/policies/rules/{created_ids['RULE-HMV-BAN-MAIN']}",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_del},
    )
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True

    t_missing = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_404 = await client.delete(
        f"/api/v1/policies/rules/{uuid4()}",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_missing},
    )
    assert r_404.status_code == 404


async def test_custom_enrollment_fields_and_dpdp_safety(
    rules_env: tuple[httpx.AsyncClient, InfraManager, Any],
) -> None:
    """Verify no-code custom enrollment fields validate all 5 types & block DPDP PII keys."""
    client, _infra, _app = rules_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    today_ist = datetime.now(_IST_TZ).date()

    # Forbidden Aadhaar field key rejected at policy definition time
    t_pii = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_pii = await client.put(
        "/api/v1/policies/active",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_pii},
        json={
            "change_summary": "Illegal PII field test",
            "custom_field_definitions": [
                {
                    "field_key": "aadhaar_number",
                    "label": "Aadhaar",
                    "field_type": CustomFieldType.TEXT.value,
                    "applies_to_modules": [EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value],
                    "required": True,
                }
            ],
        },
    )
    assert r_pii.status_code == 422

    # Publish 5 custom fields scoped ONLY to CONTRACTOR_INSTITUTIONAL
    t_cf = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_cf = await client.put(
        "/api/v1/policies/active",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_cf},
        json={
            "change_summary": "Add 5 custom contractor onboarding fields",
            "custom_field_definitions": [
                {
                    "field_key": "safety_briefing_date",
                    "label": "Safety Briefing Date",
                    "field_type": CustomFieldType.DATE_ISO.value,
                    "applies_to_modules": [EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value],
                    "required": True,
                },
                {
                    "field_key": "shift_batch",
                    "label": "Shift Batch",
                    "field_type": CustomFieldType.SELECT_ENUM.value,
                    "applies_to_modules": [EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value],
                    "allowed_options": ["DAY", "NIGHT"],
                    "required": True,
                },
                {
                    "field_key": "escort_clearance_level",
                    "label": "Escort Level",
                    "field_type": CustomFieldType.INTEGER.value,
                    "applies_to_modules": [EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value],
                    "required": False,
                },
                {
                    "field_key": "fire_safety_certified",
                    "label": "Fire Certified",
                    "field_type": CustomFieldType.BOOLEAN.value,
                    "applies_to_modules": [EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value],
                    "required": False,
                },
                {
                    "field_key": "supervisor_notes",
                    "label": "Notes",
                    "field_type": CustomFieldType.TEXT.value,
                    "applies_to_modules": [EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value],
                    "required": False,
                },
            ],
        },
    )
    assert r_cf.status_code == 200, r_cf.text

    # Unscoped MASTER_PERSONNEL enrolls smoothly without contractor fields
    t_m = await _mint_ticket(client, admin_hdrs)
    r_master = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_m},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "IAF-50505",
            "rank_or_title": "AC",
            "full_name": "Kiran Rao",
            "unit_or_org": "5 BRD",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": today_ist.isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
        },
    )
    assert r_master.status_code == 201

    # Missing required or invalid field type -> 422
    for bad_meta in (
        {},
        {"safety_briefing_date": "not-a-date", "shift_batch": "DAY"},
        {"safety_briefing_date": today_ist.isoformat(), "shift_batch": "INVALID"},
        {
            "safety_briefing_date": today_ist.isoformat(),
            "shift_batch": "DAY",
            "escort_clearance_level": True,  # bool is not int!
        },
        {
            "safety_briefing_date": today_ist.isoformat(),
            "shift_batch": "DAY",
            "fire_safety_certified": "yes",
        },
        {
            "safety_briefing_date": today_ist.isoformat(),
            "shift_batch": "DAY",
            "supervisor_notes": "   ",
        },
    ):
        t_b = await _mint_ticket(client, admin_hdrs)
        r_bad = await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_b},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "org_prefix": "MES-CF",
                "service_or_emp_no": "81",
                "full_name": "Invalid Metadata Worker",
                "unit_or_org": "MES TEST",
                "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
                "custom_metadata": bad_meta,
                "valid_from": today_ist.isoformat(),
                "valid_until": (today_ist + timedelta(days=30)).isoformat(),
            },
        )
        assert r_bad.status_code == 422

    # Valid complete custom_metadata succeeds!
    t_ok = await _mint_ticket(client, admin_hdrs)
    r_ok = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_ok},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-CF",
            "service_or_emp_no": "82",
            "full_name": "Valid Metadata Worker",
            "unit_or_org": "MES TEST",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "custom_metadata": {
                "safety_briefing_date": today_ist.isoformat(),
                "shift_batch": "NIGHT",
                "escort_clearance_level": 2,
                "fire_safety_certified": True,
                "supervisor_notes": "Cleared for night shift",
            },
            "valid_from": today_ist.isoformat(),
            "valid_until": (today_ist + timedelta(days=30)).isoformat(),
        },
    )
    assert r_ok.status_code == 201, r_ok.text
    assert r_ok.json()["custom_metadata"]["shift_batch"] == "NIGHT"


async def test_role_capability_toggles_and_ticket_preservation(
    rules_env: tuple[httpx.AsyncClient, InfraManager, Any],
) -> None:
    """Verify role capability grants, MASTER_ADMIN immutability, & unburned tickets on 403."""
    client, _infra, _app = rules_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")
    viewer_hdrs = await _login(client, "VIEWER-01", "Viewer!123")
    today_ist = datetime.now(_IST_TZ).date()

    # MASTER_ADMIN capability matrix is immutable (422)
    t_imm = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_imm = await client.put(
        "/api/v1/policies/roles/MASTER_ADMIN/capabilities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_imm},
        json={
            "capability_key": RoleCapabilityKey.ENROLL_CONTRACTOR_AND_SCHOOL.value,
            "is_allowed": False,
        },
    )
    assert r_imm.status_code == 422

    # Grant ENROLL_MASTER_PERSONNEL while keeping contractor/visitor/vehicle restricted
    t_df = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_df = await client.put(
        "/api/v1/policies/roles/DATA_FEEDER/capabilities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_df},
        json={
            "grants": [
                {
                    "capability_key": RoleCapabilityKey.ENROLL_MASTER_PERSONNEL.value,
                    "is_allowed": True,
                    "requires_approver_ticket": True,
                },
                {
                    "capability_key": RoleCapabilityKey.ENROLL_CONTRACTOR_AND_SCHOOL.value,
                    "is_allowed": False,
                    "requires_approver_ticket": False,
                },
                {
                    "capability_key": RoleCapabilityKey.ISSUE_VISITOR_PASS.value,
                    "is_allowed": False,
                    "requires_approver_ticket": False,
                },
                {
                    "capability_key": RoleCapabilityKey.REGISTER_AND_UPDATE_VEHICLE.value,
                    "is_allowed": False,
                    "requires_approver_ticket": False,
                },
            ]
        },
    )
    assert r_df.status_code == 200, r_df.text

    # Mint single-use ticket: denied DATA_FEEDER gets 403 WITHOUT burning ticket!
    shared_ticket = await _mint_ticket(client, admin_hdrs)
    r_denied_con = await client.post(
        "/api/v1/identities",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": shared_ticket},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-CAP",
            "service_or_emp_no": "901",
            "full_name": "Blocked Clerk Enroll",
            "unit_or_org": "MES TEST",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": today_ist.isoformat(),
            "valid_until": (today_ist + timedelta(days=30)).isoformat(),
        },
    )
    assert r_denied_con.status_code == 403

    # Proof ticket wasn't burned: DATA_FEEDER uses same ticket for MASTER_PERSONNEL!
    r_allowed_master = await client.post(
        "/api/v1/identities",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": shared_ticket},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "IAF-60606",
            "rank_or_title": "Sgt",
            "full_name": "Allowed Master Personnel",
            "unit_or_org": "HQ SULUR",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_allowed_master.status_code == 201, r_allowed_master.text
    master_id = r_allowed_master.json()["id"]
    master_pin = int(r_allowed_master.json()["device_pin"])

    # Also verify DATA_FEEDER blocked on visitor & vehicle endpoints without burning ticket
    vis_veh_ticket = await _mint_ticket(client, admin_hdrs)
    r_vis_403 = await client.post(
        "/api/v1/visitors/passes",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": vis_veh_ticket},
        json={
            "visitor_full_name": "Blocked Visitor",
            "host_identity_id": master_id,
            "host_quarter_or_unit": "QTR-B4",
            "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
            "purpose_of_visit": "Blocked",
            "checked_in_gate_id": "G2_MAIN",
        },
    )
    assert r_vis_403.status_code == 403

    r_veh_403 = await client.post(
        "/api/v1/vehicles",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": vis_veh_ticket},
        json={
            "owner_identity_id": master_id,
            "plate_number": "TN38GH9999",
            "vehicle_category": VehicleCategory.TWO_WHEELER.value,
            "make_model": "Honda Activa",
            "color": "Black",
            "rc_expiry": (today_ist + timedelta(days=90)).isoformat(),
            "dl_expiry": (today_ist + timedelta(days=90)).isoformat(),
            "insurance_expiry": (today_ist + timedelta(days=90)).isoformat(),
            "puc_expiry": (today_ist + timedelta(days=90)).isoformat(),
            "permit_valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "permit_valid_until": (today_ist + timedelta(days=90)).isoformat(),
        },
    )
    assert r_veh_403.status_code == 403

    # Punch OUT then IN on future_day so manual-checkout test has an INSIDE subject cleanly
    tomorrow = today_ist + timedelta(days=1)
    t_out = datetime(tomorrow.year, tomorrow.month, tomorrow.day, 8, 30, 0, tzinfo=_IST_TZ)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
        content=f"{master_pin}\t{t_out:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )
    t_in = datetime(tomorrow.year, tomorrow.month, tomorrow.day, 9, 0, 0, tzinfo=_IST_TZ)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
        content=f"{master_pin}\t{t_in:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )

    # Toggle GATE_SENTRY: require approver ticket on manual checkout & block watchdog sweep
    t_gs = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    await client.put(
        "/api/v1/policies/roles/GATE_SENTRY/capabilities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_gs},
        json={
            "grants": [
                {
                    "capability_key": RoleCapabilityKey.SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET.value,
                    "is_allowed": True,
                    "requires_approver_ticket": True,
                },
                {
                    "capability_key": RoleCapabilityKey.RUN_WATCHDOG_AND_ACK_ALERTS.value,
                    "is_allowed": False,
                    "requires_approver_ticket": False,
                },
            ]
        },
    )

    r_sweep_403 = await client.post("/api/v1/command/watchdog/sweep", headers=sentry_hdrs)
    assert r_sweep_403.status_code == 403

    r_co_no_ticket = await client.post(
        "/api/v1/command/manual-checkout",
        headers=sentry_hdrs,
        json={
            "subject_kind": "IDENTITY",
            "subject_id": master_id,
            "gate_id": "G2_MAIN",
            "reason_note": "Ticket-less checkout blocked",
        },
    )
    assert r_co_no_ticket.status_code == 403

    # With valid approver ticket (using preserved vis_veh_ticket!) checkout succeeds (200)
    r_co_ok = await client.post(
        "/api/v1/command/manual-checkout",
        headers={**sentry_hdrs, "X-Approver-Biometric-Ticket": vis_veh_ticket},
        json={
            "subject_kind": "IDENTITY",
            "subject_id": master_id,
            "gate_id": "G2_MAIN",
            "reason_note": "Approved checkout after role toggle",
        },
    )
    assert r_co_ok.status_code == 200, r_co_ok.text

    # Toggle COMMAND_VIEWER EXPORT_EVACUATION_AND_DAILY_REPORTS=False -> 403
    t_cv = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    await client.put(
        "/api/v1/policies/roles/COMMAND_VIEWER/capabilities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_cv},
        json={
            "capability_key": RoleCapabilityKey.EXPORT_EVACUATION_AND_DAILY_REPORTS.value,
            "is_allowed": False,
        },
    )
    assert (
        await client.get("/api/v1/command/reports/daily-summary", headers=viewer_hdrs)
    ).status_code == 403
    assert (
        await client.get("/api/v1/command/reports/evacuation-roll.csv", headers=viewer_hdrs)
    ).status_code == 403
    assert (
        await client.get("/api/v1/command/reports/evacuation-roll.csv", headers=admin_hdrs)
    ).status_code == 200

"""Unit & API tests for Universal Search, BA Machine Register, 24H Validity & Attached Vehicles."""

from __future__ import annotations

import importlib.util
from collections.abc import AsyncIterator, Callable
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.device import DeviceRecord
from core_server.models.operator import SystemOperator
from shared_contracts.enums import (
    BreathalyzerResult,
    DeviceOperationalMode,
    EnrollmentModule,
    FormFieldInputType,
    FormTargetScope,
    LaneType,
    PunchDecision,
    ResidencyType,
    SecurityZone,
    StationCategory,
    SystemRole,
    UniversalSearchCategory,
    VehicleCategory,
    VerificationMethod,
)
from shared_contracts.schemas import APPROVER_ACTION_PASS, FormFieldOption

_IST_TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture
async def suite_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager, Any]]:
    """Boot Core Server with operators, desks, and test client."""
    db_path = tmp_path / "search_ba_24h.db"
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
                    full_name="STATION SUPER ADMIN",
                    role=SystemRole.MASTER_ADMIN,
                    password_hash=fast_password_hasher("CmdAdmin!123"),
                    can_approve_passes=True,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="CLERK-01",
                    rank="Sgt",
                    full_name="DATA FEEDER CLERK",
                    role=SystemRole.DATA_FEEDER,
                    password_hash=fast_password_hasher("Clerk!1234"),
                    can_approve_passes=False,
                    is_active=True,
                ),
            ]
        )
        session.add_all(
            [
                DeviceRecord(
                    serial_number="ESSL-PASS-01",
                    mac_address="02:43:53:00:10:01",
                    display_name="Pass Counter Terminal",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PASS_COUNTER,
                    operational_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-G2-IN-01",
                    mac_address="02:43:53:00:10:02",
                    display_name="Main Gate In",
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
            yield (client, infra, app)
    finally:
        await infra.close()


async def _login(client: httpx.AsyncClient, service_no: str, secret: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": secret},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _mint_pass_ticket(client: httpx.AsyncClient, hdrs: dict[str, str]) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=hdrs,
        json={
            "device_serial": "ESSL-PASS-01",
            "verify_method": VerificationMethod.FACE.value,
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert resp.status_code == 200
    return str(resp.json()["ticket"])


async def test_attached_vehicle_min_expiry_24h_times_and_dropdown_builtin(
    suite_env: tuple[httpx.AsyncClient, InfraManager, Any],
) -> None:
    """Verify pass+vehicle enrollment, min cert default, 24H limits, and Text->Dropdown."""
    client, _infra, _app = suite_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")

    # 1. Convert built-in `unit_or_org` on PASS_MASTER_PERSONNEL from TEXT to DROPDOWN
    tpl_resp = await client.get(
        f"/api/v1/forms/templates/{FormTargetScope.PASS_MASTER_PERSONNEL.value}",
        headers=admin_hdrs,
    )
    assert tpl_resp.status_code == 200
    tpl = tpl_resp.json()
    updated_fields = []
    for fld in tpl["schema_payload"]["fields"]:
        if fld["field_key"] == "unit_or_org":
            fld = {
                **fld,
                "field_type": FormFieldInputType.DROPDOWN.value,
                "options": [
                    FormFieldOption(value="43_WING", label="43 Wing").model_dump(),
                    FormFieldOption(value="TETTRA", label="TETTRA School").model_dump(),
                ],
                "default_value": "43_WING",
            }
        updated_fields.append(fld)

    put_resp = await client.put(
        f"/api/v1/forms/templates/{tpl['template_key']}",
        headers=admin_hdrs,
        json={
            "title": tpl["title"],
            "form_type_label": tpl["form_type_label"],
            "description": tpl["description"],
            "schema_payload": {
                "sections": tpl["schema_payload"]["sections"],
                "fields": updated_fields,
            },
        },
    )
    assert put_resp.status_code == 200, put_resp.text

    today_ist = datetime.now(_IST_TZ).date()
    rc_date = today_ist + timedelta(days=200)
    dl_date = today_ist + timedelta(days=300)
    ins_date = today_ist + timedelta(days=120)
    puc_date = today_ist + timedelta(days=95)

    # 2. Invalid dropdown option on built-in `unit_or_org` fails 422 cleanly
    t_bad = await _mint_pass_ticket(client, admin_hdrs)
    r_bad_opt = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_bad},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "IAF-24H-BAD",
            "rank_or_title": "Sqn Ldr",
            "full_name": "TEST BAD UNIT",
            "unit_or_org": "UNKNOWN_SQN",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "Qtr 11",
            "valid_from": today_ist.isoformat(),
            "valid_from_time": "08:30",
            "valid_until": (today_ist + timedelta(days=10)).isoformat(),
            "valid_until_time": "17:45",
            "gate_permissions": [{"gate_id": "G2_MAIN", "is_allowed": True}],
        },
    )
    assert r_bad_opt.status_code == 422

    # 3. Atomic pass + attached vehicle with omitted permit_valid_until -> min (puc_date)
    t_ok = await _mint_pass_ticket(client, admin_hdrs)
    r_ok = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_ok},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "IAF-24H-001",
            "rank_or_title": "Wg Cdr",
            "full_name": "VIKRAM RATHORE",
            "unit_or_org": "43_WING",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "Qtr 22-A",
            "valid_from": today_ist.isoformat(),
            "valid_from_time": "08:30",
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "valid_until_time": "17:45",
            "gate_permissions": [{"gate_id": "G2_MAIN", "is_allowed": True}],
            "attached_vehicles": [
                {
                    "plate_number": "TN37AF2400",
                    "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
                    "make_model": "Maruti Brezza",
                    "color": "Silver",
                    "rc_number": "RC-TN37-2400",
                    "rc_expiry": rc_date.isoformat(),
                    "dl_number": "DL-TN37-2400",
                    "dl_expiry": dl_date.isoformat(),
                    "insurance_policy_no": "POL-2400",
                    "insurance_expiry": ins_date.isoformat(),
                    "puc_number": "PUC-2400",
                    "puc_expiry": puc_date.isoformat(),
                    "permit_valid_from": today_ist.isoformat(),
                    "permit_valid_from_time": "09:00",
                    "permit_valid_until_time": "18:30",
                }
            ],
        },
    )
    assert r_ok.status_code == 201, r_ok.text
    person = r_ok.json()
    assert person["valid_from_time"] == "08:30"
    assert person["valid_until_time"] == "17:45"

    veh_list = await client.get(
        "/api/v1/vehicles",
        headers=admin_hdrs,
        params={"plate_number": "TN37AF2400"},
    )
    assert veh_list.status_code == 200
    assert len(veh_list.json()) == 1
    veh = veh_list.json()[0]
    assert veh["permit_valid_until"] == puc_date.isoformat()
    assert veh["permit_valid_from_time"] == "09:00"
    assert veh["permit_valid_until_time"] == "18:30"

    # 4. Verify 24H boundary check at ADMS punch & ANPR scan (early denied vs in-window ok)
    r_anpr_early = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=admin_hdrs,
        json={
            "raw_plate_text": "TN37AF2400",
            "gate_id": "G2_MAIN",
            "scanned_at": datetime.combine(today_ist, time(8, 59), tzinfo=_IST_TZ).isoformat(),
        },
    )
    assert r_anpr_early.status_code == 200, r_anpr_early.text
    assert r_anpr_early.json()["primary_reason"] == "PERMIT_NOT_YET_VALID"

    r_anpr_ok = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=admin_hdrs,
        json={
            "raw_plate_text": "TN37AF2400",
            "gate_id": "G2_MAIN",
            "scanned_at": datetime.combine(today_ist, time(9, 5), tzinfo=_IST_TZ).isoformat(),
        },
    )
    assert r_anpr_ok.status_code == 200, r_anpr_ok.text
    assert r_anpr_ok.json()["alert_tier"] == "GREEN"

    early_ts = datetime.combine(today_ist, time(8, 25), tzinfo=_IST_TZ).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    valid_ts = datetime.combine(today_ist, time(8, 35), tzinfo=_IST_TZ).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    r_cdata_early = await client.post(
        "/iclock/cdata",
        params={"SN": "ESSL-G2-IN-01", "table": "ATTLOG"},
        headers={"X-Device-MAC": "02:43:53:00:10:02"},
        content=f"{person['device_pin']}\t{early_ts}\t0\t15\n",
    )
    assert r_cdata_early.status_code == 200, r_cdata_early.text
    r_cdata_ok = await client.post(
        "/iclock/cdata",
        params={"SN": "ESSL-G2-IN-01", "table": "ATTLOG"},
        headers={"X-Device-MAC": "02:43:53:00:10:02"},
        content=f"{person['device_pin']}\t{valid_ts}\t0\t15\n",
    )
    assert r_cdata_ok.status_code == 200, r_cdata_ok.text

    txs = (await client.get("/api/v1/command/reports/search", headers=admin_hdrs)).json()
    decisions = [t["decision"] for t in txs]
    assert PunchDecision.DENIED_EXPIRED.value in decisions
    assert PunchDecision.ACCEPTED_IN.value in decisions


async def test_ba_machine_register_and_universal_search_across_scopes(
    suite_env: tuple[httpx.AsyncClient, InfraManager, Any],
) -> None:
    """Exercise BA checks register filtering and Universal Search across all domains & RBAC."""
    client, _infra, _app = suite_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    clerk_hdrs = await _login(client, "CLERK-01", "Clerk!1234")

    today_ist = datetime.now(_IST_TZ).date()

    # Enroll person + attached vehicle + visitor + BA checks
    t_enr = await _mint_pass_ticket(client, admin_hdrs)
    r_id = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_enr},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "IAF-SRCH-99",
            "rank_or_title": "Flt Lt",
            "full_name": "ANANYA SHARMA",
            "unit_or_org": "RADAR BAY",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "Qtr 88-C",
            "valid_from": today_ist.isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN", "is_allowed": True}],
            "attached_vehicles": [
                {
                    "plate_number": "TN37XX9988",
                    "vehicle_category": VehicleCategory.TWO_WHEELER.value,
                    "make_model": "Honda Activa",
                    "color": "Blue",
                    "permit_valid_from": today_ist.isoformat(),
                    "permit_valid_until": (today_ist + timedelta(days=180)).isoformat(),
                }
            ],
        },
    )
    assert r_id.status_code == 201
    person = r_id.json()

    t_vis = await _mint_pass_ticket(client, admin_hdrs)
    r_vis = await client.post(
        "/api/v1/visitors/passes",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_vis},
        json={
            "visitor_full_name": "KARTHIK VISITOR",
            "visitor_phone": "9876543210",
            "locality_summary": "Coimbatore North",
            "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
            "host_identity_id": person["id"],
            "host_quarter_or_unit": "Qtr 88-C",
            "purpose_of_visit": "Meter Inspection",
            "checked_in_gate_id": "G2_MAIN",
        },
    )
    assert r_vis.status_code == 201, r_vis.text

    r_ba_pass = await client.post(
        "/api/v1/visitors/ba-checks",
        headers=admin_hdrs,
        json={
            "gate_id": "G2_MAIN",
            "device_serial": "ESSL-G2-IN-01",
            "analyzer_serial_no": "SC806-ALPHA-01",
            "subject_identity_id": person["id"],
            "bac_mg_per_100ml": 0.0,
            "result": BreathalyzerResult.PASS_ZERO_BAC.value,
            "notes": "Morning sober shift check",
        },
    )
    assert r_ba_pass.status_code == 201

    r_ba_fail = await client.post(
        "/api/v1/visitors/ba-checks",
        headers=admin_hdrs,
        json={
            "gate_id": "G5_TECH",
            "analyzer_serial_no": "SC806-BRAVO-02",
            "subject_identity_id": person["id"],
            "bac_mg_per_100ml": 42.5,
            "result": BreathalyzerResult.FAIL_POSITIVE_BAC.value,
            "notes": "Alcohol detected at G5",
        },
    )
    assert r_ba_fail.status_code == 201
    assert r_ba_fail.json()["auto_suspended_access"] is True

    # Query BA Register with filters
    r_reg = await client.get(
        "/api/v1/visitors/ba-checks",
        headers=admin_hdrs,
        params={"gate_id": "G5_TECH", "auto_suspended_only": True, "search": "SC806-BRAVO"},
    )
    assert r_reg.status_code == 200
    reg = r_reg.json()
    assert reg["total_count"] == 1
    assert reg["fail_positive_count"] == 1
    assert reg["auto_suspended_count"] == 1
    assert reg["items"][0]["analyzer_serial_no"] == "SC806-BRAVO-02"

    # Universal Search across all domains & RBAC audit log scoping
    srch_person = await client.get("/api/v1/search", headers=admin_hdrs, params={"q": "ANANYA"})
    assert srch_person.status_code == 200
    assert srch_person.json()["counts_by_category"][UniversalSearchCategory.IDENTITY.value] >= 1

    srch_plate = await client.get("/api/v1/search", headers=admin_hdrs, params={"q": "TN37XX9988"})
    assert srch_plate.status_code == 200
    assert srch_plate.json()["counts_by_category"][UniversalSearchCategory.VEHICLE.value] >= 1

    srch_vis = await client.get("/api/v1/search", headers=admin_hdrs, params={"q": "KARTHIK"})
    assert srch_vis.status_code == 200
    assert srch_vis.json()["counts_by_category"][UniversalSearchCategory.VISITOR_PASS.value] >= 1

    srch_ba = await client.get("/api/v1/search", headers=admin_hdrs, params={"q": "SC806-BRAVO"})
    assert srch_ba.status_code == 200
    assert srch_ba.json()["counts_by_category"][UniversalSearchCategory.BA_CHECK.value] >= 1

    srch_tpl = await client.get(
        "/api/v1/search",
        headers=admin_hdrs,
        params={"q": "Station Personnel", "category": UniversalSearchCategory.FORM_TEMPLATE.value},
    )
    assert srch_tpl.status_code == 200
    assert srch_tpl.json()["total_hits"] >= 1

    srch_fld = await client.get(
        "/api/v1/search",
        headers=admin_hdrs,
        params={"q": "RFID", "field_key": "rfid_card_no"},
    )
    assert srch_fld.status_code == 200
    assert srch_fld.json()["counts_by_category"][UniversalSearchCategory.FORM_FIELD.value] >= 1

    srch_dev = await client.get("/api/v1/search", headers=admin_hdrs, params={"q": "ESSL-G2-IN"})
    assert srch_dev.status_code == 200
    assert srch_dev.json()["counts_by_category"][UniversalSearchCategory.DEVICE.value] >= 1

    srch_op = await client.get("/api/v1/search", headers=admin_hdrs, params={"q": "CMD-ADMIN"})
    assert srch_op.status_code == 200
    assert srch_op.json()["counts_by_category"][UniversalSearchCategory.OPERATOR.value] >= 1

    # Audit logs visible to MASTER_ADMIN, restricted for DATA_FEEDER clerk
    srch_aud_admin = await client.get("/api/v1/search", headers=admin_hdrs, params={"q": "VEHICLE"})
    assert srch_aud_admin.status_code == 200
    assert (
        srch_aud_admin.json()["counts_by_category"][UniversalSearchCategory.AUDIT_EVENT.value] >= 1
    )

    srch_aud_clerk = await client.get("/api/v1/search", headers=clerk_hdrs, params={"q": "VEHICLE"})
    assert srch_aud_clerk.status_code == 200
    assert (
        srch_aud_clerk.json()["counts_by_category"][UniversalSearchCategory.AUDIT_EVENT.value] == 0
    )

    # Template + field value scoped search
    srch_scoped = await client.get(
        "/api/v1/search",
        headers=admin_hdrs,
        params={
            "template_key": FormTargetScope.PASS_MASTER_PERSONNEL.value,
            "field_key": "unit_or_org",
            "field_value": "RADAR BAY",
        },
    )
    assert srch_scoped.status_code == 200
    assert srch_scoped.json()["counts_by_category"][UniversalSearchCategory.IDENTITY.value] == 1


def test_alembic_0015_validity_24h_times_upgrade_and_downgrade(tmp_path: Path) -> None:
    """Verify Alembic 0001..0015 migration adds and cleanly drops 24H Time columns."""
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
    )
    modules: list[Any] = []
    for idx, fname in enumerate(filenames, start=1):
        spec = importlib.util.spec_from_file_location(f"m{idx:04d}_v24h", versions_dir / fname)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0015.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in modules:
                    mod.upgrade()

        insp = inspect(engine)
        id_cols = {c["name"] for c in insp.get_columns("identities")}
        veh_cols = {c["name"] for c in insp.get_columns("vehicles")}
        assert {"valid_from_time", "valid_until_time"}.issubset(id_cols)
        assert {"permit_valid_from_time", "permit_valid_until_time"}.issubset(veh_cols)

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].downgrade()

        insp_down = inspect(engine)
        assert "valid_from_time" not in {c["name"] for c in insp_down.get_columns("identities")}
        assert "permit_valid_until_time" not in {
            c["name"] for c in insp_down.get_columns("vehicles")
        }
    finally:
        engine.dispose()

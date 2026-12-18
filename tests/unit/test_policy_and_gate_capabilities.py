"""Unit tests for T-10 versioned policies, AOC switches, gate postures, & Tarang Shakti."""

from __future__ import annotations

import asyncio
import importlib.util
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.device import DeviceRecord
from core_server.models.operator import SystemOperator
from core_server.models.policy_governance import StationPolicyVersion
from core_server.services.live_event_bus import LiveEventBus
from core_server.services.policy_governance_service import PolicyGovernanceService
from shared_contracts.enums import (
    AdmsCommandVerb,
    AlertStatus,
    ComplianceAlertTier,
    DeviceOperationalMode,
    EnrollmentModule,
    GatePostureLevel,
    LaneType,
    LateExitActionMode,
    PoliceVerificationStatus,
    PresenceState,
    PunchDecision,
    ResidencyType,
    SecurityZone,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VerificationMethod,
    WatchdogAlertKind,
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
async def gov_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager, Any]]:
    """Boot Core Server with seeded operators and multi-gate Sulur FRT topology."""
    db_path = tmp_path / "policy_governance.db"
    settings = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}",
    )
    infra = InfraManager(settings)
    async with infra.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    topology = {spec.serial_number: spec for spec in build_afs_sulur_38_topology()}
    selected = (
        "ESSL-SULUR-001",  # PASS_SECTION (PASS_GATE_ENROLL_IN)
        "ESSL-SULUR-003",  # G2_MAIN (BIDIRECTIONAL_GATE)
        "ESSL-SULUR-015",  # G5_TECH (BIDIRECTIONAL_GATE)
        "ESSL-SULUR-021",  # G4_KV_SCHOOL (BIDIRECTIONAL_GATE)
        "ESSL-SULUR-024",  # G6_WELFARE (BIDIRECTIONAL_GATE)
        "ESSL-SULUR-026",  # G7_TARANG (DORMANT_STANDBY)
        "ESSL-SULUR-027",  # QRT_HANDHELD (HANDHELD_ROAMING)
    )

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
                    full_name="Duty Approver",
                    role=SystemRole.PASS_AUTHORIZER,
                    password_hash=fast_password_hasher("Auth!1234"),
                    device_pin=2,
                    can_approve_passes=True,
                ),
                SystemOperator(
                    service_no="FEEDER-01",
                    rank="Cpl",
                    full_name="Pass Clerk",
                    role=SystemRole.DATA_FEEDER,
                    password_hash=fast_password_hasher("Feeder!123"),
                    device_pin=3,
                    can_approve_passes=False,
                ),
                SystemOperator(
                    service_no="SENTRY-01",
                    rank="Sgt",
                    full_name="Main Gate Sentry",
                    role=SystemRole.GATE_SENTRY,
                    password_hash=fast_password_hasher("Sentry!123"),
                    device_pin=4,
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
                    last_known_ip=f"10.45.0.{idx}",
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
    device_serial: str = "ESSL-SULUR-001",
) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=hdrs,
        json={
            "device_serial": device_serial,
            "verify_method": VerificationMethod.FACE.value,
            "action": action,
        },
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["ticket"])


def _has_alembic() -> bool:
    return importlib.util.find_spec("alembic") is not None


@pytest.mark.skipif(not _has_alembic(), reason="alembic package not installed")
def test_alembic_0008_upgrade_downgrade_and_schema_parity(tmp_path: Path) -> None:
    """Verify reversible Alembic 0001..0008 upgrade, 0008 downgrade, and ORM table parity."""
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
    )
    modules: list[Any] = []
    for idx, fname in enumerate(filenames, start=1):
        spec = importlib.util.spec_from_file_location(f"m000{idx}_t10", versions_dir / fname)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    expected_tables = {
        "station_policy_versions",
        "gate_capability_profiles",
        "custom_access_rules",
        "role_capability_grants",
    }
    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0008.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in modules:
                    mod.upgrade()
        tables_at_head = set(inspect(engine).get_table_names())
        assert expected_tables.issubset(tables_at_head)
        assert (
            set(Base.metadata.tables.keys())
            - {
                "workstation_nodes",
                "edge_reconciled_events",
                "backup_snapshots",
                "operator_biometric_credentials",
                "identity_documents",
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

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].downgrade()
        tables_after_down = set(inspect(engine).get_table_names())
        assert not (expected_tables & tables_after_down)
        assert "security_watchdog_alerts" in tables_after_down

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].upgrade()
        assert expected_tables.issubset(set(inspect(engine).get_table_names()))
    finally:
        engine.dispose()


async def test_policy_versioning_instant_rollback_and_rbac(
    gov_env: tuple[httpx.AsyncClient, InfraManager, Any],
) -> None:
    """Verify bootstrap defaults, RBAC, versioned updates, 1-click rollback, and audit chain."""
    client, infra, app = gov_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    auth_hdrs = await _login(client, "AUTH-01", "Auth!1234")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")

    boot = (await client.get("/api/v1/policies/active", headers=feeder_hdrs)).json()
    assert boot["active_policy"]["version_no"] == 1
    assert (
        boot["active_policy"]["policy_payload"]["late_exit_action_mode"]
        == LateExitActionMode.ALLOW_WITH_ALERT.value
    )
    assert boot["active_policy"]["policy_payload"]["school_student_biometric_required"] is False
    assert boot["active_policy"]["policy_payload"]["provisional_pv_grace_days"] == 30
    assert len(boot["gate_capabilities"]) >= 7

    # Non-MASTER_ADMIN rejected (403); missing/invalid ticket rejected (403); replay rejected (409)
    t_auth = await _mint_ticket(client, auth_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_forbidden = await client.put(
        "/api/v1/policies/active",
        headers={**auth_hdrs, "X-Approver-Biometric-Ticket": t_auth},
        json={"change_summary": "Unauthorized attempt", "provisional_pv_grace_days": 15},
    )
    assert r_forbidden.status_code == 403

    r_no_ticket = await client.put(
        "/api/v1/policies/active",
        headers=admin_hdrs,
        json={"change_summary": "No ticket", "provisional_pv_grace_days": 15},
    )
    assert r_no_ticket.status_code == 403

    t_v2 = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_v2 = await client.put(
        "/api/v1/policies/active",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_v2},
        json={
            "change_summary": "Tighten MES cooldown & validity, enable HARD_DENY_EXIT",
            "default_duplicate_cooldown_sec": 120,
            "category_cooldown_overrides": {"MES_WORKER": 180},
            "max_validity_days_by_category": {"MES_WORKER": 180},
            "late_exit_action_mode": LateExitActionMode.HARD_DENY_EXIT.value,
            "vehicle_yellow_warning_days": 10,
            "vehicle_include_month_end_horizon": False,
        },
    )
    assert r_v2.status_code == 200, r_v2.text
    v2 = r_v2.json()
    assert v2["version_no"] == 2
    assert v2["is_active"] is True
    assert v2["policy_payload"]["category_cooldown_overrides"] == {"MES_WORKER": 180}
    assert v2["policy_payload"]["max_validity_days_by_category"]["MES_WORKER"] == 180
    assert v2["policy_payload"]["max_validity_days_by_category"]["IAF_SERVING"] == 1827

    # Single-use ticket replay fails with 409
    r_replay = await client.put(
        "/api/v1/policies/active",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_v2},
        json={"change_summary": "Replay test"},
    )
    assert r_replay.status_code == 409

    versions = (await client.get("/api/v1/policies/versions", headers=admin_hdrs)).json()
    assert [v["version_no"] for v in versions] == [2, 1]

    # Non-existent rollback version -> 404
    t_404 = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_404 = await client.post(
        "/api/v1/policies/rollback/999",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_404},
        json={"change_summary": "Invalid version"},
    )
    assert r_404.status_code == 404

    # 1-click rollback to v1 creates append-only v3 mirroring v1
    t_rb = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_rb = await client.post(
        "/api/v1/policies/rollback/1",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_rb},
        json={"change_summary": "Emergency revert to v1 baseline"},
    )
    assert r_rb.status_code == 200, r_rb.text
    v3 = r_rb.json()
    assert v3["version_no"] == 3
    assert v3["is_active"] is True
    assert (
        v3["policy_payload"]["late_exit_action_mode"] == LateExitActionMode.ALLOW_WITH_ALERT.value
    )
    assert v3["policy_payload"]["default_duplicate_cooldown_sec"] == 60
    assert v3["policy_payload"]["category_cooldown_overrides"] == {}

    async with infra.session_factory() as session:
        rows = (
            await session.scalars(
                select(StationPolicyVersion).order_by(StationPolicyVersion.version_no.asc())
            )
        ).all()
        assert [(r.version_no, r.is_active) for r in rows] == [
            (1, False),
            (2, False),
            (3, True),
        ]

    # Verify cache invalidation fallback reloads v3 accurately from DB
    policy_svc: PolicyGovernanceService = app.state.policy_governance_service
    policy_svc.invalidate_cache()
    reloaded = (await client.get("/api/v1/policies/active", headers=admin_hdrs)).json()
    assert reloaded["active_policy"]["version_no"] == 3

    chain = (await client.get("/api/v1/audit/verify-chain", headers=admin_hdrs)).json()
    assert chain["valid"] is True


async def test_aoc_policies_and_thresholds_end_to_end(
    gov_env: tuple[httpx.AsyncClient, InfraManager, Any],
) -> None:
    """Verify all 4 AOC policies, max validity, PV grace, yellow horizon, watchdog & late exit."""
    client, _infra, _app = gov_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")
    today_ist = datetime.now(_IST_TZ).date()

    # Enroll master IAF sponsor for host/visitor/vehicle tests
    t_m = await _mint_ticket(client, admin_hdrs)
    sponsor = (
        await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_m},
            json={
                "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
                "category": StationCategory.IAF_SERVING.value,
                "service_or_emp_no": "IAF-30101",
                "rank_or_title": "Sqn Ldr",
                "full_name": "Arjun Nair",
                "unit_or_org": "33 SQN",
                "residency_type": ResidencyType.INSIDE_QUARTER.value,
                "valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "valid_until": (today_ist + timedelta(days=1000)).isoformat(),
                "gate_permissions": [
                    {"gate_id": "G2_MAIN"},
                    {"gate_id": "G5_TECH"},
                ],
            },
        )
    ).json()

    # AOC 1 default: school-enroll leaves dormant student without device_pin
    t_s1 = await _mint_ticket(client, admin_hdrs)
    r_s1 = await client.post(
        "/api/v1/identities/school-enroll",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_s1},
        json={
            "school_code": "KV-SULUR",
            "school_name": "KV",
            "student_roll": "2026-101",
            "student_full_name": "Ananya Nair",
            "student_class_section": "6-B",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": today_ist.isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "guardians": [
                {
                    "full_name": "Meera Nair",
                    "relation_to_student": "MOTHER",
                    "residency_type": ResidencyType.INSIDE_QUARTER.value,
                }
            ],
        },
    )
    assert r_s1.status_code == 201, r_s1.text
    school_v1 = r_s1.json()
    assert school_v1["student"]["device_pin"] is None
    assert school_v1["guardians"][0]["device_pin"] is not None

    # AOC 2 default: DOMESTIC_GREEN visitor allowed without escort
    t_vis1 = await _mint_ticket(client, admin_hdrs)
    vis_blue_ok = await client.post(
        "/api/v1/visitors/passes",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_vis1},
        json={
            "visitor_full_name": "Plumber Kumar",
            "host_identity_id": sponsor["id"],
            "host_quarter_or_unit": "QTR-A12",
            "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
            "purpose_of_visit": "Quarter plumbing",
            "checked_in_gate_id": "G2_MAIN",
        },
    )
    assert vis_blue_ok.status_code == 201, vis_blue_ok.text

    # AOC 4 default: EX_SERVICEMAN without explicit gate_permissions gets G6_WELFARE & G2_MAIN
    t_esm1 = await _mint_ticket(client, admin_hdrs)
    esm = (
        await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_esm1},
            json={
                "enrollment_module": EnrollmentModule.SCHOOL_AND_VETERAN.value,
                "category": StationCategory.EX_SERVICEMAN.value,
                "echs_or_ppo_no": "ECHS-SULUR-8881",
                "rank_or_title": "HFO",
                "full_name": "Rajendran V",
                "unit_or_org": "VETERAN CELL",
                "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
                "valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            },
        )
    ).json()
    esm_gates = {g["gate_id"] for g in esm["gate_permissions"] if g["is_allowed"]}
    assert {"G6_WELFARE", "G2_MAIN"}.issubset(esm_gates)

    # Create shift window (08:00-17:00) on G2_MAIN for MES_WORKER
    t_win = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_ACCESS_WINDOW)
    await client.post(
        "/api/v1/access-windows",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_win},
        json={
            "window_code": "SHIFT_08_17",
            "adms_timezone_id": 2,
            "display_name": "0800-1700 Shift",
            "start_time_ist": "08:00:00",
            "end_time_ist": "17:00:00",
            "allowed_weekdays": [0, 1, 2, 3, 4, 5, 6],
            "allowed_gate_ids": ["G2_MAIN"],
        },
    )

    # Flip AOC policies & tight limits via PUT /active
    t_pol = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    pol_v2 = await client.put(
        "/api/v1/policies/active",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_pol},
        json={
            "change_summary": "Flip all 4 AOC policies + tight validity/yellow/watchdog",
            "school_student_biometric_required": True,
            "visitor_escort_zones": [
                SecurityZone.TECHNICAL_RED.value,
                SecurityZone.DOMESTIC_GREEN.value,
            ],
            "provisional_pv_allowed": True,
            "provisional_pv_grace_days": 10,
            "veteran_fast_track_enabled": True,
            "veteran_fast_track_gates": ["G6_WELFARE", "G2_MAIN", "G5_TECH"],
            "max_validity_days_by_category": {"MES_WORKER": 90},
            "category_cooldown_overrides": {"MES_WORKER": 90},
            "vehicle_yellow_warning_days": 5,
            "vehicle_include_month_end_horizon": False,
            "watchdog_max_outsider_hours": 2,
            "late_exit_action_mode": LateExitActionMode.ALLOW_WITH_ALERT.value,
        },
    )
    assert pol_v2.status_code == 200, pol_v2.text

    # AOC 1 flipped: school-enroll now allocates student device_pin automatically
    t_s2 = await _mint_ticket(client, admin_hdrs)
    r_s2 = await client.post(
        "/api/v1/identities/school-enroll",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_s2},
        json={
            "school_code": "KV-SULUR",
            "school_name": "KV",
            "student_roll": "2026-202",
            "student_full_name": "Karthik Nair",
            "student_class_section": "9-A",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": today_ist.isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "guardians": [
                {
                    "full_name": "Suresh Nair",
                    "relation_to_student": "FATHER",
                    "residency_type": ResidencyType.INSIDE_QUARTER.value,
                }
            ],
        },
    )
    assert r_s2.status_code == 201, r_s2.text
    school_v2 = r_s2.json()
    assert school_v2["student"]["device_pin"] is not None

    # AOC 2 flipped: DOMESTIC_GREEN visitor without escort now rejected (422)
    t_vis2 = await _mint_ticket(client, admin_hdrs)
    vis_blue_fail = await client.post(
        "/api/v1/visitors/passes",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_vis2},
        json={
            "visitor_full_name": "Unescorted Plumber",
            "host_identity_id": sponsor["id"],
            "host_quarter_or_unit": "QTR-A12",
            "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
            "purpose_of_visit": "Quarter repair",
            "checked_in_gate_id": "G2_MAIN",
        },
    )
    assert vis_blue_fail.status_code == 422

    # Max validity + AOC 3 PV grace: 120-day MES_WORKER rejected, 20-day PV rejected
    t_w_bad = await _mint_ticket(client, admin_hdrs)
    r_bad_span = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_w_bad},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-POL",
            "service_or_emp_no": "11",
            "full_name": "Over Span Worker",
            "unit_or_org": "MES CIVIL",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": today_ist.isoformat(),
            "valid_until": (today_ist + timedelta(days=120)).isoformat(),
        },
    )
    assert r_bad_span.status_code == 422

    t_w_pv = await _mint_ticket(client, admin_hdrs)
    r_bad_pv = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_w_pv},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-POL",
            "service_or_emp_no": "12",
            "full_name": "Over Grace PV",
            "unit_or_org": "MES CIVIL",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "pv_status": PoliceVerificationStatus.PROVISIONAL_ONLINE.value,
            "pv_valid_until": (today_ist + timedelta(days=20)).isoformat(),
            "valid_from": today_ist.isoformat(),
            "valid_until": (today_ist + timedelta(days=60)).isoformat(),
        },
    )
    assert r_bad_pv.status_code == 422

    # Auto-assigns 10-day grace when pv_valid_until omitted!
    t_w_ok = await _mint_ticket(client, admin_hdrs)
    worker = (
        await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_w_ok},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "org_prefix": "MES-POL",
                "service_or_emp_no": "13",
                "full_name": "Ramesh Policy Check",
                "unit_or_org": "MES CIVIL",
                "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
                "pv_status": PoliceVerificationStatus.PROVISIONAL_ONLINE.value,
                "valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "valid_until": (today_ist + timedelta(days=60)).isoformat(),
                "gate_permissions": [{"gate_id": "G2_MAIN", "window_code": "SHIFT_08_17"}],
            },
        )
    ).json()
    assert worker["pv_valid_until"] == (today_ist + timedelta(days=10)).isoformat()

    # Dynamic category cooldown override (90s for MES_WORKER): 75s apart = DUPLICATE_IGNORED
    # Use tomorrow (future_day) so ATTLOG timestamps are always chronologically after enrollment.
    future_day = today_ist + timedelta(days=1)
    w_pin = int(worker["device_pin"])
    t0 = datetime(future_day.year, future_day.month, future_day.day, 10, 0, 0, tzinfo=_IST_TZ)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
        content=f"{w_pin}\t{t0:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )
    w_out = (await client.get(f"/api/v1/identities/{worker['id']}", headers=admin_hdrs)).json()
    assert w_out["presence_state"] == PresenceState.OUTSIDE.value

    t_in_again = t0 + timedelta(seconds=100)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
        content=f"{w_pin}\t{t_in_again:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )
    t_75s = t_in_again + timedelta(seconds=75)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
        content=f"{w_pin}\t{t_75s:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )
    w_mid = (await client.get(f"/api/v1/identities/{worker['id']}", headers=admin_hdrs)).json()
    assert w_mid["presence_state"] == PresenceState.INSIDE.value

    # AOC 4 dynamic fast-track: veteran punches at newly added G5_TECH (INSIDE -> OUTSIDE)
    esm_pin = int(esm["device_pin"])
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-015", "table": "ATTLOG"},
        content=f"{esm_pin}\t{t0:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )
    esm_after = (await client.get(f"/api/v1/identities/{esm['id']}", headers=admin_hdrs)).json()
    assert esm_after["presence_state"] == PresenceState.OUTSIDE.value

    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-015", "table": "ATTLOG"},
        content=f"{esm_pin}\t{(t0 + timedelta(minutes=2)):%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )
    esm_in = (await client.get(f"/api/v1/identities/{esm['id']}", headers=admin_hdrs)).json()
    assert esm_in["presence_state"] == PresenceState.INSIDE.value

    # Dynamic Yellow horizon (5d, month-end disabled): 15d remaining -> GREEN
    t_veh = await _mint_ticket(client, admin_hdrs)
    veh = (
        await client.post(
            "/api/v1/vehicles",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_veh},
            json={
                "owner_identity_id": sponsor["id"],
                "plate_number": "TN38AB1111",
                "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
                "make_model": "Maruti Brezza",
                "color": "White",
                "rc_expiry": (today_ist + timedelta(days=90)).isoformat(),
                "dl_expiry": (today_ist + timedelta(days=90)).isoformat(),
                "insurance_expiry": (today_ist + timedelta(days=90)).isoformat(),
                "puc_expiry": (today_ist + timedelta(days=15)).isoformat(),
                "permit_valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "permit_valid_until": (today_ist + timedelta(days=90)).isoformat(),
            },
        )
    ).json()
    assert veh["compliance_report"]["alert_tier"] == ComplianceAlertTier.GREEN.value

    # Dynamic watchdog_max_outsider_hours=2 catches veteran INSIDE > 2h cleanly
    sweep = (
        await client.post(
            "/api/v1/command/watchdog/sweep",
            headers=sentry_hdrs,
            json={"as_of_time": (t0 + timedelta(hours=3)).isoformat()},
        )
    ).json()
    assert any(a["subject_id"] == esm["id"] for a in sweep)

    # Late-Exit ALLOW_WITH_ALERT: off-shift exit -> ACCEPTED_OUT + open alert!
    t_late = datetime(future_day.year, future_day.month, future_day.day, 21, 0, 0, tzinfo=_IST_TZ)
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
        content=f"{w_pin}\t{t_late:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )
    w_exit = (await client.get(f"/api/v1/identities/{worker['id']}", headers=admin_hdrs)).json()
    assert w_exit["presence_state"] == PresenceState.OUTSIDE.value
    late_alerts = (
        await client.get(
            "/api/v1/command/watchdog/alerts",
            headers=sentry_hdrs,
            params={
                "alert_kind": WatchdogAlertKind.LATE_EXIT_ATTEMPT.value,
                "status": AlertStatus.OPEN.value,
            },
        )
    ).json()
    assert any(a["subject_id"] == worker["id"] for a in late_alerts)

    # Disable provisional_pv_allowed -> PROVISIONAL_ONLINE rejected
    t_pol2 = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    await client.put(
        "/api/v1/policies/active",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_pol2},
        json={"change_summary": "Disable provisional PV", "provisional_pv_allowed": False},
    )
    t_w_dis = await _mint_ticket(client, admin_hdrs)
    r_dis = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_w_dis},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-POL",
            "service_or_emp_no": "14",
            "full_name": "Blocked Provisional",
            "unit_or_org": "MES CIVIL",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "pv_status": PoliceVerificationStatus.PROVISIONAL_ONLINE.value,
            "valid_from": today_ist.isoformat(),
            "valid_until": (today_ist + timedelta(days=30)).isoformat(),
        },
    )
    assert r_dis.status_code == 422


async def test_gate_self_upgrade_degrade_auto_restore_and_tarang_shakti(
    gov_env: tuple[httpx.AsyncClient, InfraManager, Any],
) -> None:
    """Verify HIGH_ALERT RFID lock & yellow block, DEGRADED 72h auto-restore, and Tarang Shakti."""
    client, infra, app = gov_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    today_ist = datetime.now(_IST_TZ).date()

    # Enroll active staff member on G2_MAIN & G5_TECH + Yellow vehicle
    t_id = await _mint_ticket(client, admin_hdrs)
    t_win = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_ACCESS_WINDOW)
    await client.post(
        "/api/v1/access-windows",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_win},
        json={
            "window_code": "DAY_08_17",
            "adms_timezone_id": 4,
            "display_name": "Day Shift",
            "start_time_ist": "08:00:00",
            "end_time_ist": "17:00:00",
            "allowed_weekdays": [0, 1, 2, 3, 4, 5, 6],
            "allowed_gate_ids": ["G2_MAIN", "G5_TECH"],
        },
    )
    staff = (
        await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_id},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "org_prefix": "MES-GATE",
                "service_or_emp_no": "501",
                "full_name": "Suresh Gate Tester",
                "unit_or_org": "MES ELECT",
                "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
                "valid_from": (today_ist - timedelta(days=1)).isoformat(),
                "valid_until": (today_ist + timedelta(days=90)).isoformat(),
                "gate_permissions": [
                    {"gate_id": "G2_MAIN", "window_code": "DAY_08_17"},
                    {"gate_id": "G5_TECH", "window_code": "DAY_08_17"},
                ],
            },
        )
    ).json()
    staff_pin = int(staff["device_pin"])

    t_veh = await _mint_ticket(client, admin_hdrs)
    await client.post(
        "/api/v1/vehicles",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_veh},
        json={
            "owner_identity_id": staff["id"],
            "plate_number": "TN38CD2222",
            "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
            "make_model": "Tata Nexon",
            "color": "Grey",
            "rc_expiry": (today_ist + timedelta(days=180)).isoformat(),
            "dl_expiry": (today_ist + timedelta(days=180)).isoformat(),
            "insurance_expiry": (today_ist + timedelta(days=180)).isoformat(),
            "puc_expiry": (today_ist + timedelta(days=15)).isoformat(),  # YELLOW tier
            "permit_valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "permit_valid_until": (today_ist + timedelta(days=180)).isoformat(),
        },
    )

    # 1. LEVEL_4_HIGH_ALERT guardrails & enforcement on G2_MAIN
    t_ha_bad = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_ha_bad = await client.put(
        "/api/v1/policies/gates/G2_MAIN/capabilities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_ha_bad},
        json={
            "posture_level": GatePostureLevel.LEVEL_4_HIGH_ALERT.value,
            "rfid_card_enabled": True,
        },
    )
    assert r_ha_bad.status_code == 422

    t_ha = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_ha = await client.put(
        "/api/v1/policies/gates/G2_MAIN/capabilities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_ha},
        json={
            "posture_level": GatePostureLevel.LEVEL_4_HIGH_ALERT.value,
            "random_ba_check_pct": 100,
        },
    )
    assert r_ha.status_code == 200, r_ha.text
    assert r_ha.json()["rfid_card_enabled"] is False
    assert r_ha.json()["block_yellow_vehicles"] is True

    # Staff enrolled via Pass Gate (ESSL-SULUR-001) starts INSIDE; RFID blocked keeps INSIDE!
    assert staff["presence_state"] == PresenceState.INSIDE.value
    future_day = today_ist + timedelta(days=1)
    punch_day = datetime(
        future_day.year, future_day.month, future_day.day, 10, 0, 0, tzinfo=_IST_TZ
    )
    await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
        content=f"{staff_pin}\t{punch_day:%Y-%m-%d %H:%M:%S}\t0\t4\t0\t0",
    )
    after_rfid = (await client.get(f"/api/v1/identities/{staff['id']}", headers=admin_hdrs)).json()
    assert after_rfid["presence_state"] == PresenceState.INSIDE.value

    async with infra.session_factory() as session:
        deletes = (
            await session.scalars(
                select(DeviceCommandQueue).where(
                    DeviceCommandQueue.device_serial == "ESSL-SULUR-003",
                    DeviceCommandQueue.command_verb == AdmsCommandVerb.USERINFO_DELETE,
                )
            )
        ).all()
        assert deletes == []

    # Face punch (verify_mode=15) ACCEPTED_OUT (INSIDE -> OUTSIDE) + 100% BA check prompt!
    bus: LiveEventBus = app.state.live_event_bus
    punch_2m = punch_day + timedelta(minutes=2)
    async with bus.subscribe_gate("G2_MAIN") as q_g2:
        await client.post(
            "/iclock/cdata.aspx",
            params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
            content=f"{staff_pin}\t{punch_2m:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
        )
        evt: GateWallLiveEvent = await asyncio.wait_for(q_g2.get(), timeout=2.0)
        assert evt.personnel_banner is not None
        assert evt.personnel_banner.ba_check_prompt_required is True
        assert evt.personnel_banner.decision is PunchDecision.ACCEPTED_OUT
        assert "[BA CHECK REQUIRED]" in evt.personnel_banner.headline_text

    # Yellow vehicle blocked on G2_MAIN HIGH_ALERT -> sentry_halt_required=True & DENIED_EXPIRED
    anpr_ha = (
        await client.post(
            "/api/v1/vehicles/edge/anpr-event",
            headers=admin_hdrs,
            json={
                "gate_id": "G2_MAIN",
                "lane_type": LaneType.FOUR_WHEELER.value,
                "camera_id": "ANPR-G2-L1",
                "raw_plate_text": "TN 38 CD 2222",
                "scanned_at": (punch_day + timedelta(minutes=3)).isoformat(),
            },
        )
    ).json()
    assert anpr_ha["alert_tier"] == ComplianceAlertTier.YELLOW.value
    assert anpr_ha["sentry_halt_required"] is True
    assert anpr_ha["movement_decision"] == PunchDecision.DENIED_EXPIRED.value
    assert anpr_ha["ba_check_prompt_required"] is True

    # 2. LEVEL_2_DEGRADED_HARDWARE guardrails & auto-restore on G5_TECH
    for bad_body in (
        {"posture_level": GatePostureLevel.LEVEL_2_DEGRADED_HARDWARE.value},
        {
            "posture_level": GatePostureLevel.LEVEL_2_DEGRADED_HARDWARE.value,
            "degraded_reason": "Camera offline",
        },
        {
            "posture_level": GatePostureLevel.LEVEL_2_DEGRADED_HARDWARE.value,
            "degraded_reason": "Camera offline",
            "auto_restore_at": (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
        },
        {
            "posture_level": GatePostureLevel.LEVEL_2_DEGRADED_HARDWARE.value,
            "degraded_reason": "Camera offline",
            "auto_restore_at": (datetime.now(UTC) + timedelta(hours=80)).isoformat(),
        },
    ):
        t_bad = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
        r_deg_bad = await client.put(
            "/api/v1/policies/gates/G5_TECH/capabilities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_bad},
            json=bad_body,
        )
        assert r_deg_bad.status_code == 422

    restore_ts = datetime.now(UTC) + timedelta(hours=48)
    t_deg = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_deg = await client.put(
        "/api/v1/policies/gates/G5_TECH/capabilities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_deg},
        json={
            "posture_level": GatePostureLevel.LEVEL_2_DEGRADED_HARDWARE.value,
            "anpr_enforcement_enabled": False,
            "tv_wall_broadcast_enabled": False,
            "time_window_check_enabled": False,
            "degraded_reason": "Tech gate ANPR & Smart TV maintenance window",
            "auto_restore_at": restore_ts.isoformat(),
        },
    )
    assert r_deg.status_code == 200, r_deg.text

    # Unregistered vehicle + off-shift punch bypassed on G5_TECH, ZERO TV broadcast emitted
    async with bus.subscribe_gate("G5_TECH") as q_g5:
        anpr_deg = (
            await client.post(
                "/api/v1/vehicles/edge/anpr-event",
                headers=admin_hdrs,
                json={
                    "gate_id": "G5_TECH",
                    "lane_type": LaneType.FOUR_WHEELER.value,
                    "camera_id": "ANPR-G5-L1",
                    "raw_plate_text": "TN99XY0001",
                },
            )
        ).json()
        assert anpr_deg["sentry_halt_required"] is False
        assert anpr_deg["primary_reason"].startswith("DEGRADED_ANPR_BYPASS:")

        offshift_g5 = datetime(
            future_day.year, future_day.month, future_day.day, 21, 30, 0, tzinfo=_IST_TZ
        )
        await client.post(
            "/iclock/cdata.aspx",
            params={"SN": "ESSL-SULUR-015", "table": "ATTLOG"},
            content=f"{staff_pin}\t{offshift_g5:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
        )
        assert q_g5.empty() is True

    # Auto-restore timer check at restore_ts + 1 minute -> LEVEL_3_STANDARD restored automatically
    policy_svc: PolicyGovernanceService = app.state.policy_governance_service
    async with infra.session_factory() as session:
        restored = await policy_svc.get_effective_gate_capability(
            session,
            "G5_TECH",
            as_of_time=restore_ts + timedelta(minutes=1),
        )
        assert restored.posture_level is GatePostureLevel.LEVEL_3_STANDARD
        assert restored.is_auto_restored is True
        assert restored.anpr_enforcement_enabled is True
        assert restored.tv_wall_broadcast_enabled is True
        assert restored.time_window_check_enabled is True

    # 3. 1-Click Tarang Shakti Mode on G7_TARANG (ESSL-SULUR-026)
    t_ts_on = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_ts_on = await client.post(
        "/api/v1/policies/tarang-shakti/toggle",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_ts_on},
        json={"activate": True, "reason": "Exercise Tarang Shakti surge gate activation"},
    )
    assert r_ts_on.status_code == 200, r_ts_on.text
    ts_on = r_ts_on.json()
    assert ts_on["activated"] is True
    assert ts_on["posture_level"] == GatePostureLevel.LEVEL_1_EMERGENCY_SCRAMBLE.value
    assert ts_on["operational_mode"] == DeviceOperationalMode.BIDIRECTIONAL_GATE.value
    assert "ESSL-SULUR-026" in ts_on["affected_device_serials"]
    assert ts_on["queued_commands"] >= 1

    # Staff without explicit G7_TARANG permission & off-shift punches cleanly on ESSL-SULUR-026!
    late_tarang = datetime(
        future_day.year, future_day.month, future_day.day, 22, 0, 0, tzinfo=_IST_TZ
    )
    r_punch_t = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-026", "table": "ATTLOG"},
        content=f"{staff_pin}\t{late_tarang:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0",
    )
    assert r_punch_t.status_code == 200
    after_t = (await client.get(f"/api/v1/identities/{staff['id']}", headers=admin_hdrs)).json()
    assert after_t["last_gate_id"] == "G7_TARANG"

    # Toggle back OFF -> returns to normal BIDIRECTIONAL_GATE (LEVEL_3_STANDARD) & purges surge
    t_ts_off = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_ts_off = await client.post(
        "/api/v1/policies/tarang-shakti/toggle",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_ts_off},
        json={"activate": False, "reason": "Exercise concluded, stand down G7"},
    )
    assert r_ts_off.status_code == 200, r_ts_off.text
    ts_off = r_ts_off.json()
    assert ts_off["activated"] is False
    assert ts_off["operational_mode"] == DeviceOperationalMode.BIDIRECTIONAL_GATE.value
    assert ts_off["posture_level"] == GatePostureLevel.LEVEL_3_STANDARD.value
    assert ts_off["queued_commands"] >= 1

    async with infra.session_factory() as session:
        del_cmds = (
            await session.scalars(
                select(DeviceCommandQueue).where(
                    DeviceCommandQueue.device_serial == "ESSL-SULUR-026",
                    DeviceCommandQueue.command_verb == AdmsCommandVerb.USERINFO_DELETE,
                )
            )
        ).all()
        assert len(del_cmds) >= 1

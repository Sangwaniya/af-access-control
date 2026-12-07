"""Tests for 5 enrollment modules, Pass Gate auto-IN, ApprovalLineage, and gate permissions."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.device import DeviceRecord
from core_server.models.identity import (
    DevicePinAllocator,
    IdentityGatePermission,
    IdentityProfile,
    IdentitySponsorLink,
    SchoolStudentGuardianLink,
)
from core_server.models.operator import SystemOperator
from core_server.security.auth_rbac import hash_password
from shared_contracts.enums import (
    DeviceOperationalMode,
    EnrollmentModule,
    LaneType,
    PoliceVerificationStatus,
    PresenceState,
    PunchDecision,
    ResidencyType,
    SponsorType,
    StationCategory,
    SystemRole,
    VerificationMethod,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_ACCESS_WINDOW,
    APPROVER_ACTION_PASS,
    evaluate_bidirectional_direction,
)

_FORBIDDEN_ID_KEYS = frozenset({"aadhaar", "aadhar", "uidai", "rrn", "mynumber"})


def _assert_no_forbidden_keys(obj: Any) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            lowered = str(k).lower()
            assert not any(tok in lowered for tok in _FORBIDDEN_ID_KEYS), f"Forbidden key: {k}"
            _assert_no_forbidden_keys(v)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_forbidden_keys(item)


@pytest.fixture
async def identity_client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    """Spin up Core Server with seeded authorizers, feeder, sentry, and station FRT terminals."""
    db_path = tmp_path / "identities_pass_gate.db"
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
                    password_hash=hash_password("CmdAdmin!123"),
                    can_approve_passes=True,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="28491-F",
                    rank="Wg Cdr",
                    full_name="WG CDR SHARMA",
                    role=SystemRole.PASS_AUTHORIZER,
                    password_hash=hash_password("Sharma!123"),
                    can_approve_passes=True,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="29104-F",
                    rank="Sqn Ldr",
                    full_name="SQN LDR VERMA",
                    role=SystemRole.PASS_AUTHORIZER,
                    password_hash=hash_password("Verma!123"),
                    can_approve_passes=True,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="FEEDER-01",
                    rank="Sgt",
                    full_name="SGT PASS CLERK",
                    role=SystemRole.DATA_FEEDER,
                    password_hash=hash_password("Feeder!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="SENTRY-01",
                    rank="Cpl",
                    full_name="CPL GATE SENTRY",
                    role=SystemRole.GATE_SENTRY,
                    password_hash=hash_password("Sentry!123"),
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
                    serial_number="ESSL-SULUR-002",
                    mac_address="02:43:53:00:00:02",
                    display_name="Pass Section Admin Desk",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PASS_COUNTER,
                    operational_mode=DeviceOperationalMode.ENROLLMENT_DESK,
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
                DeviceRecord(
                    serial_number="ESSL-SULUR-015",
                    mac_address="02:43:53:00:00:0F",
                    display_name="Technical Area Gate - Car Lane 1",
                    gate_id="G5_TECH",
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
            yield client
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
    device_serial: str,
    verify_method: str,
    action: str = APPROVER_ACTION_PASS,
) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": device_serial,
            "verify_method": verify_method,
            "action": action,
        },
    )
    assert resp.status_code == 200
    return str(resp.json()["ticket"])


async def test_pass_gate_auto_in_cooldown_desk_contrast_lineage_gates_and_school(
    identity_client: httpx.AsyncClient,
) -> None:
    """Exercise Pass Gate auto-IN, desk contrast, 5 modules, multi-house servant, and school."""
    admin_hdrs = await _login(identity_client, "CMD-ADMIN", "CmdAdmin!123")
    sharma_hdrs = await _login(identity_client, "28491-F", "Sharma!123")
    verma_hdrs = await _login(identity_client, "29104-F", "Verma!123")
    feeder_hdrs = await _login(identity_client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(identity_client, "SENTRY-01", "Sentry!123")

    # Seed GateAccessWindow (08:00-17:50, G2_MAIN + G5_TECH)
    win_ticket = await _mint_ticket(
        identity_client,
        admin_hdrs,
        device_serial="ESSL-SULUR-001",
        verify_method=VerificationMethod.FACE.value,
        action=APPROVER_ACTION_ACCESS_WINDOW,
    )
    win_resp = await identity_client.post(
        "/api/v1/access-windows",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": win_ticket},
        json={
            "window_code": "CONTRACTOR_DAY",
            "adms_timezone_id": 1,
            "display_name": "0800-1750 Contractor Shift",
            "start_time_ist": "08:00:00",
            "end_time_ist": "17:50:00",
            "allowed_weekdays": [0, 1, 2, 3, 4, 5],
            "allowed_gate_ids": ["G2_MAIN", "G5_TECH"],
        },
    )
    assert win_resp.status_code == 201

    # 1. Pass Gate Auto-IN + 60s Cooldown Proof (Contractor at Pass Gate Counter 1)
    pass_gate_ticket = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-001",
        verify_method=VerificationMethod.FACE.value,
    )
    contractor_resp = await identity_client.post(
        "/api/v1/identities",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": pass_gate_ticket},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-SUP",
            "service_or_emp_no": "104",
            "full_name": "RAMESH KUMAR",
            "unit_or_org": "MES AGE B/R",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "pv_reference_no": "CBE-PV-2026-104",
            "gov_id_verified_offline": True,
            "gov_id_type": "UIDAI_QR_OFFLINE",
            "valid_from": "2026-12-06",
            "valid_until": "2027-12-05",
            "gate_permissions": [
                {"gate_id": "G2_MAIN", "window_code": "CONTRACTOR_DAY"},
                {"gate_id": "G5_TECH", "window_code": "CONTRACTOR_DAY"},
            ],
        },
    )
    assert contractor_resp.status_code == 201
    contractor = contractor_resp.json()
    _assert_no_forbidden_keys(contractor)
    assert contractor.get("display_pass_code") == "MES-SUP-104"
    assert contractor["device_pin"] == 100001
    assert contractor["presence_state"] == PresenceState.INSIDE.value
    assert contractor["last_gate_id"] == "PASS_SECTION"

    tx_resp = await identity_client.get(
        "/api/v1/audit/transactions",
        headers=sharma_hdrs,
        params={"identity_id": contractor["id"]},
    )
    assert tx_resp.status_code == 200
    tx_rows = tx_resp.json()
    assert len(tx_rows) == 1
    assert tx_rows[0]["decision"] == PunchDecision.ACCEPTED_IN.value
    assert (
        tx_rows[0]["approver_lineage_snapshot"]["created_approval"]["approver_full_name"]
        == "WG CDR SHARMA"
    )

    detail_resp = await identity_client.get(
        f"/api/v1/identities/{contractor['id']}",
        headers=sentry_hdrs,
    )
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["approval_lineage"]["created_approval"]["approver_full_name"] == "WG CDR SHARMA"
    assert detail["approval_lineage"]["created_approval"]["device_display_name"] == (
        "Pass Gate Counter 1"
    )

    last_punch_dt = datetime.fromisoformat(detail["last_accepted_punch_at"])
    dup_decision, dup_state = evaluate_bidirectional_direction(
        PresenceState(detail["presence_state"]),
        last_punch_dt,
        last_punch_dt + timedelta(seconds=25),
    )
    assert dup_decision is PunchDecision.DUPLICATE_IGNORED
    assert dup_state is PresenceState.INSIDE

    out_decision, out_state = evaluate_bidirectional_direction(
        dup_state,
        last_punch_dt,
        last_punch_dt + timedelta(seconds=65),
    )
    assert out_decision is PunchDecision.ACCEPTED_OUT
    assert out_state is PresenceState.OUTSIDE

    # 2. Server-Controlled Gate x Time-Window Modification (Revoke G5_TECH)
    gate_ticket = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-001",
        verify_method=VerificationMethod.FACE.value,
    )
    gate_upd = await identity_client.put(
        f"/api/v1/identities/{contractor['id']}/gate-permissions",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": gate_ticket},
        json={"permissions": [{"gate_id": "G2_MAIN", "window_code": "CONTRACTOR_DAY"}]},
    )
    assert gate_upd.status_code == 200
    gate_plan = gate_upd.json()
    assert gate_plan["gates_to_upsert_userinfo"] == ["G2_MAIN"]
    assert "G5_TECH" in gate_plan["gates_to_delete_userinfo"]
    assert "DATA DELETE USERINFO" in gate_plan["adms_commands_by_gate"]["G5_TECH"][0]

    # 3. Office Desk Enrollment Contrast (Officer A + .F1 Govt-Employee Spouse at Admin Desk)
    desk_t1 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    off_a_resp = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": desk_t1},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "30112-f",
            "rank_or_title": "Sqn Ldr",
            "full_name": "ARJUN MENON",
            "unit_or_org": "43 WING",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "P-12/A",
            "valid_from": "2026-12-06",
            "valid_until": "2030-12-31",
        },
    )
    assert off_a_resp.status_code == 201
    off_a = off_a_resp.json()
    assert off_a.get("display_pass_code") == "30112-F"
    assert off_a["presence_state"] == PresenceState.INSIDE.value
    assert off_a["last_gate_id"] == "PASS_SECTION"
    assert off_a["last_accepted_punch_at"] is not None
    assert (
        len(
            (
                await identity_client.get(
                    "/api/v1/audit/transactions",
                    headers=sharma_hdrs,
                    params={"identity_id": off_a["id"]},
                )
            ).json()
        )
        == 1
    )

    desk_t2 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    spouse_resp = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": desk_t2},
        json={
            "enrollment_module": EnrollmentModule.DEPENDENT_FAMILY.value,
            "sponsor_identity_id": off_a["id"],
            "sponsor_type": SponsorType.AF_PERSONNEL.value,
            "relationship_label": "SPOUSE",
            "quarter_no": "P-12/A",
            "full_name": "MEERA MENON",
            "is_govt_employee": True,
            "service_or_emp_no": "CG-8821",
            "valid_from": "2026-12-06",
            "valid_until": "2029-12-31",
        },
    )
    assert spouse_resp.status_code == 201
    spouse = spouse_resp.json()
    assert spouse.get("display_pass_code") == "30112-F.F1"
    assert spouse["is_govt_employee"] is True
    assert spouse["presence_state"] == PresenceState.INSIDE.value
    assert spouse["approval_lineage"]["sponsor_service_no"] == "30112-F"

    # Second Officer B for Multi-House Servant Sponsor + Guest + Remaining Categories
    desk_t3 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    off_b_resp = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": desk_t3},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.DSC_PERSONNEL.value,
            "service_or_emp_no": "DSC-884910234",
            "rank_or_title": "Nk",
            "full_name": "BIKRAM SINGH",
            "unit_or_org": "DSC PLATOON",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "P-14/B",
            "valid_from": "2026-12-06",
            "valid_until": "2029-12-31",
        },
    )
    assert off_b_resp.status_code == 201
    off_b = off_b_resp.json()

    # 4. Multi-House Servant (.S1) + Renewal with Second Approver (SQN LDR VERMA, FINGERPRINT)
    pg_servant_t = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-001",
        verify_method=VerificationMethod.FACE.value,
    )
    servant_resp = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": pg_servant_t},
        json={
            "enrollment_module": EnrollmentModule.DOMESTIC_AND_GUEST.value,
            "category": StationCategory.DOMESTIC_SERVANT.value,
            "sponsors": [
                {
                    "sponsor_identity_id": off_a["id"],
                    "sponsor_type": SponsorType.AF_PERSONNEL.value,
                    "relationship_label": "HOUSEHOLD_MAID",
                    "quarter_no": "P-12/A",
                    "is_primary_sponsor": True,
                }
            ],
            "full_name": "LAKSHMI DEVI",
            "pv_status": PoliceVerificationStatus.PROVISIONAL_ONLINE.value,
            "valid_from": "2026-12-06",
            "valid_until": "2027-06-30",
        },
    )
    assert servant_resp.status_code == 201
    servant = servant_resp.json()
    assert servant.get("display_pass_code") == "30112-F.S1"
    servant_pin = servant["device_pin"]

    link_t = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-001",
        verify_method=VerificationMethod.FACE.value,
    )
    linked_resp = await identity_client.post(
        f"/api/v1/identities/{servant['id']}/sponsors",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": link_t},
        json={
            "sponsor_identity_id": off_b["id"],
            "sponsor_type": SponsorType.DSC_MES.value,
            "relationship_label": "HOUSEHOLD_MAID",
            "quarter_no": "P-14/B",
        },
    )
    assert linked_resp.status_code == 200
    linked_servant = linked_resp.json()
    assert linked_servant["device_pin"] == servant_pin
    assert linked_servant.get("display_pass_code") == "30112-F.S1"
    sponsor_quarters = {
        item["quarter_no"] for item in linked_servant["approval_lineage"]["active_sponsors"]
    }
    assert sponsor_quarters == {"P-12/A", "P-14/B"}

    renew_t = await _mint_ticket(
        identity_client,
        verma_hdrs,
        device_serial="ESSL-SULUR-001",
        verify_method=VerificationMethod.FINGERPRINT.value,
    )
    renewed_resp = await identity_client.post(
        f"/api/v1/identities/{servant['id']}/renew",
        headers={**verma_hdrs, "X-Approver-Biometric-Ticket": renew_t},
        json={
            "valid_until": "2028-06-30",
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "pv_reference_no": "PV-FINAL-900",
        },
    )
    assert renewed_resp.status_code == 200
    renewed = renewed_resp.json()
    assert renewed["valid_until"] == "2028-06-30"
    assert renewed["approval_lineage"]["created_approval"]["approver_full_name"] == "WG CDR SHARMA"
    assert renewed["approval_lineage"]["created_approval"]["verify_method"] == "FACE"
    assert (
        renewed["approval_lineage"]["last_renewal_approval"]["approver_full_name"]
        == "SQN LDR VERMA"
    )
    assert renewed["approval_lineage"]["last_renewal_approval"]["verify_method"] == "FINGERPRINT"

    # 5. School Guardian Now -> Student Later
    school_t = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    school_resp = await identity_client.post(
        "/api/v1/identities/school-enroll",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": school_t},
        json={
            "school_name": "KV",
            "student_roll": "2026-041",
            "student_full_name": "AARAV NAIR",
            "student_class_section": "CLASS-5B",
            "valid_from": "2026-12-06",
            "valid_until": "2027-05-31",
            "guardians": [
                {"full_name": "PRIYA NAIR", "relation_to_student": "MOTHER"},
                {"full_name": "RAVI NAIR", "relation_to_student": "FATHER"},
            ],
        },
    )
    assert school_resp.status_code == 201
    school_body = school_resp.json()
    student = school_body["student"]
    guardians = school_body["guardians"]
    assert student.get("display_pass_code") == "SCH-KV-2026-041"
    assert student["device_pin"] is None
    assert student["school_links"][0]["student_biometric_verification_enabled"] is False
    assert [g["display_pass_code"] for g in guardians] == [
        "SCH-KV-2026-041.P1",
        "SCH-KV-2026-041.P2",
    ]
    assert all(g["device_pin"] is not None for g in guardians)
    assert all(g["gate_permissions"][0]["gate_id"] == "G4_KV_SCHOOL" for g in guardians)

    act_t = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    activated_resp = await identity_client.post(
        f"/api/v1/identities/students/{student['id']}/activate-biometrics",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": act_t},
    )
    assert activated_resp.status_code == 200
    activated = activated_resp.json()
    assert activated["device_pin"] is not None and activated["device_pin"] >= 100001
    assert activated["school_links"][0]["student_biometric_verification_enabled"] is True

    # 6. Additional Modules/Categories: Quarter Guest, 2-Tier Mess Worker, ESM
    guest_t = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    guest_resp = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": guest_t},
        json={
            "enrollment_module": EnrollmentModule.DOMESTIC_AND_GUEST.value,
            "category": StationCategory.QUARTER_GUEST.value,
            "sponsors": [
                {
                    "sponsor_identity_id": off_a["id"],
                    "sponsor_type": SponsorType.AF_PERSONNEL.value,
                    "relationship_label": "VISITING_UNCLE",
                    "quarter_no": "P-12/A",
                }
            ],
            "full_name": "SURESH MENON",
            "valid_from": "2026-12-06",
            "valid_until": "2026-12-20",
        },
    )
    assert guest_resp.status_code == 201
    assert guest_resp.json().get("display_pass_code") == "30112-F.G1"

    mess_t = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    mess_admin_resp = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": mess_t},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.COMMERCIAL_SHOP_MESS.value,
            "org_prefix": "MESS",
            "service_or_emp_no": "02",
            "full_name": "AIRMEN MESS MANAGER",
            "valid_from": "2026-12-06",
            "valid_until": "2027-12-31",
        },
    )
    assert mess_admin_resp.status_code == 201
    mess_admin = mess_admin_resp.json()
    assert mess_admin.get("display_pass_code") == "MESS-02"

    helper_t = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    helper_resp = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": helper_t},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.COMMERCIAL_SHOP_MESS.value,
            "parent_contractor_id": mess_admin["id"],
            "sponsor_type": SponsorType.MESS_ADMIN.value,
            "relationship_label": "MESS_BOY",
            "full_name": "RAJU MESS HELPER",
            "valid_from": "2026-12-06",
            "valid_until": "2027-12-31",
        },
    )
    assert helper_resp.status_code == 201
    assert helper_resp.json().get("display_pass_code") == "MESS-02.W1"

    esm_t = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    esm_resp = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": esm_t},
        json={
            "enrollment_module": EnrollmentModule.SCHOOL_AND_VETERAN.value,
            "category": StationCategory.EX_SERVICEMAN.value,
            "echs_or_ppo_no": "CBE-9012",
            "full_name": "EX-MWO K. BALAN",
            "valid_from": "2026-12-06",
            "valid_until": "2028-12-31",
        },
    )
    assert esm_resp.status_code == 201
    assert esm_resp.json().get("display_pass_code") == "ESM-CBE-9012"

    # 7. Search filters + Audit Chain Verification + Zero Forbidden Columns Check
    search_resp = await identity_client.get(
        "/api/v1/identities",
        headers=sentry_hdrs,
        params={
            "display_pass_code": "30112-F.S1",
            "full_name": "LAKSHMI",
            "category": StationCategory.DOMESTIC_SERVANT.value,
            "presence_state": PresenceState.INSIDE.value,
        },
    )
    assert search_resp.status_code == 200
    assert len(search_resp.json()) == 1
    _assert_no_forbidden_keys(search_resp.json())

    for model_cls in (
        DevicePinAllocator,
        IdentityProfile,
        IdentitySponsorLink,
        IdentityGatePermission,
        SchoolStudentGuardianLink,
    ):
        for col_name in model_cls.__table__.columns.keys():
            assert not any(tok in col_name.lower() for tok in _FORBIDDEN_ID_KEYS)

    audit_resp = await identity_client.get("/api/v1/audit/verify-chain", headers=sharma_hdrs)
    assert audit_resp.status_code == 200
    audit_body = audit_resp.json()
    assert audit_body["valid"] is True
    assert audit_body["corrupted_seq_no"] is None
    assert audit_body["checked_count"] >= 20


async def test_identity_guardrails_rbac_dpdp_validation_and_conflicts(
    identity_client: httpx.AsyncClient,
) -> None:
    """Verify RBAC denials, missing/replayed tickets, DPDP-23 rejection, and 404/409/422 guards."""
    sharma_hdrs = await _login(identity_client, "28491-F", "Sharma!123")
    feeder_hdrs = await _login(identity_client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(identity_client, "SENTRY-01", "Sentry!123")

    # Missing ticket -> 403; Sentry cannot enroll -> 403
    no_ticket = await identity_client.post(
        "/api/v1/identities",
        headers=sharma_hdrs,
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "40001-F",
            "full_name": "NO TICKET",
            "valid_from": "2026-12-06",
            "valid_until": "2027-12-06",
        },
    )
    assert no_ticket.status_code == 403

    sentry_denied = await identity_client.post(
        "/api/v1/identities",
        headers={**sentry_hdrs, "X-Approver-Biometric-Ticket": "apv1.bad.sig"},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "40001-F",
            "full_name": "SENTRY DENIED",
            "valid_from": "2026-12-06",
            "valid_until": "2027-12-06",
        },
    )
    assert sentry_denied.status_code == 403

    # DPDP-23 violations rejected at schema boundary (422)
    dpdp_bad_key = await identity_client.post(
        "/api/v1/identities",
        headers=sharma_hdrs,
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "40001-F",
            "full_name": "BAD METADATA",
            "valid_from": "2026-12-06",
            "valid_until": "2027-12-06",
            "custom_metadata": {"aadhaarNumber": "123456789012"},
        },
    )
    assert dpdp_bad_key.status_code == 422

    dpdp_bad_digits = await identity_client.post(
        "/api/v1/identities",
        headers=sharma_hdrs,
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "40001-F",
            "full_name": "BAD 1234 5678 9012",
            "valid_from": "2026-12-06",
            "valid_until": "2027-12-06",
        },
    )
    assert dpdp_bad_digits.status_code == 422

    # >5 year span rejected (422); mismatched module/category rejected (422)
    too_long = await identity_client.post(
        "/api/v1/identities",
        headers=sharma_hdrs,
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "40001-F",
            "full_name": "TOO LONG",
            "valid_from": "2026-01-01",
            "valid_until": "2032-01-01",
        },
    )
    assert too_long.status_code == 422

    bad_cat = await identity_client.post(
        "/api/v1/identities",
        headers=sharma_hdrs,
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.DOMESTIC_SERVANT.value,
            "service_or_emp_no": "40001-F",
            "full_name": "WRONG CAT",
            "valid_from": "2026-12-06",
            "valid_until": "2027-12-06",
        },
    )
    assert bad_cat.status_code == 422

    # Valid enroll + replay ticket 409 + duplicate pass code 409 + DATA_FEEDER blocked on gates 403
    t1 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    ok = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t1},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.ALLIED_FORCE_DRDO.value,
            "service_or_emp_no": "DRDO-4412",
            "full_name": "DR S. VENKAT",
            "valid_from": "2026-12-06",
            "valid_until": "2027-12-06",
        },
    )
    assert ok.status_code == 201
    person_id = ok.json()["id"]

    replay = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t1},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.ALLIED_FORCE_DRDO.value,
            "service_or_emp_no": "DRDO-4413",
            "full_name": "REPLAY",
            "valid_from": "2026-12-06",
            "valid_until": "2027-12-06",
        },
    )
    assert replay.status_code == 409

    t2 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    dup_code = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t2},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.ALLIED_FORCE_DRDO.value,
            "service_or_emp_no": "DRDO-4412",
            "full_name": "DUP",
            "valid_from": "2026-12-06",
            "valid_until": "2027-12-06",
        },
    )
    assert dup_code.status_code == 409

    feeder_gate_denied = await identity_client.put(
        f"/api/v1/identities/{person_id}/gate-permissions",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": "unused"},
        json={"permissions": [{"gate_id": "G2_MAIN"}]},
    )
    assert feeder_gate_denied.status_code == 403

    missing_get = await identity_client.get(
        f"/api/v1/identities/{uuid4()}",
        headers=sentry_hdrs,
    )
    assert missing_get.status_code == 404


async def test_remaining_categories_school_individual_renew_and_gate_window_errors(
    identity_client: httpx.AsyncClient,
) -> None:
    """Exercise DEFENCE_CIVILIAN, PARTNER_AGENCY, single school enroll, renewals, and filters."""
    admin_hdrs = await _login(identity_client, "CMD-ADMIN", "CmdAdmin!123")
    sharma_hdrs = await _login(identity_client, "28491-F", "Sharma!123")

    win_ticket = await _mint_ticket(
        identity_client,
        admin_hdrs,
        device_serial="ESSL-SULUR-001",
        verify_method=VerificationMethod.FACE.value,
        action=APPROVER_ACTION_ACCESS_WINDOW,
    )
    await identity_client.post(
        "/api/v1/access-windows",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": win_ticket},
        json={
            "window_code": "MAIN_ONLY_DAY",
            "adms_timezone_id": 2,
            "display_name": "Main Gate Day",
            "start_time_ist": "08:00:00",
            "end_time_ist": "18:00:00",
            "allowed_weekdays": [0, 1, 2, 3, 4],
            "allowed_gate_ids": ["G2_MAIN"],
        },
    )

    # DEFENCE_CIVILIAN + PARTNER_AGENCY
    t1 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    civ = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t1},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.DEFENCE_CIVILIAN.value,
            "service_or_emp_no": "CIV-654321",
            "full_name": "K. NATARAJAN",
            "unit_or_org": "5 BRD",
            "valid_from": "2026-12-06",
            "valid_until": "2028-12-06",
        },
    )
    assert civ.status_code == 201
    civ_id = civ.json()["id"]

    t2 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    partner = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t2},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.PARTNER_AGENCY.value,
            "org_prefix": "IOC",
            "service_or_emp_no": "77",
            "full_name": "S. KARTHIK",
            "unit_or_org": "IOCL FUEL",
            "valid_from": "2026-12-06",
            "valid_until": "2027-12-06",
        },
    )
    assert partner.status_code == 201
    assert partner.json().get("display_pass_code") == "IOC-77"
    partner_id = partner.json()["id"]

    # Dormant student + guardian enrolled individually via /identities
    t3 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    dormant = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t3},
        json={
            "enrollment_module": EnrollmentModule.SCHOOL_AND_VETERAN.value,
            "category": StationCategory.SCHOOL_GUARDIAN_STUDENT.value,
            "school_code": "AF_SCHOOL",
            "student_roll": "2026-109",
            "dormant_student": True,
            "full_name": "DIVYA RAO",
            "valid_from": "2026-12-06",
            "valid_until": "2027-05-31",
        },
    )
    assert dormant.status_code == 201
    assert dormant.json()["device_pin"] is None
    dormant_id = dormant.json()["id"]

    t4 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    guardian = await identity_client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t4},
        json={
            "enrollment_module": EnrollmentModule.SCHOOL_AND_VETERAN.value,
            "category": StationCategory.SCHOOL_GUARDIAN_STUDENT.value,
            "school_code": "AF_SCHOOL",
            "student_roll": "2026-109",
            "relation_to_student": "GRANDMOTHER",
            "student_class_section": "CLASS-2A",
            "full_name": "KAMALA RAO",
            "valid_from": "2026-12-06",
            "valid_until": "2027-05-31",
        },
    )
    assert guardian.status_code == 201
    assert guardian.json().get("display_pass_code") == "SCH-AF_SCHOOL-2026-109.P1"

    # Activate student with explicit gate_permissions, then re-activate -> 409; non-student -> 422
    t5 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    act_ok = await identity_client.post(
        f"/api/v1/identities/students/{dormant_id}/activate-biometrics",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t5},
        json={"gate_permissions": [{"gate_id": "G4_KV_SCHOOL"}]},
    )
    assert act_ok.status_code == 200
    assert act_ok.json()["device_pin"] is not None

    t6 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    act_dup = await identity_client.post(
        f"/api/v1/identities/students/{dormant_id}/activate-biometrics",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t6},
    )
    assert act_dup.status_code == 409

    t7 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    act_non_student = await identity_client.post(
        f"/api/v1/identities/students/{civ_id}/activate-biometrics",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t7},
    )
    assert act_non_student.status_code == 422

    # Gate permission errors: unknown window_code (422), gate not in window (422), missing id (404)
    t8 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    bad_win = await identity_client.put(
        f"/api/v1/identities/{partner_id}/gate-permissions",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t8},
        json={"permissions": [{"gate_id": "G2_MAIN", "window_code": "NO_WINDOW"}]},
    )
    assert bad_win.status_code == 422

    t9 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    gate_mismatch = await identity_client.put(
        f"/api/v1/identities/{partner_id}/gate-permissions",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t9},
        json={"permissions": [{"gate_id": "G5_TECH", "window_code": "MAIN_ONLY_DAY"}]},
    )
    assert gate_mismatch.status_code == 422

    t10 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    ok_perm = await identity_client.put(
        f"/api/v1/identities/{partner_id}/gate-permissions",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t10},
        json={
            "permissions": [
                {"gate_id": "G2_MAIN", "window_code": "MAIN_ONLY_DAY", "is_allowed": True},
                {"gate_id": "G5_TECH", "is_allowed": False},
            ]
        },
    )
    assert ok_perm.status_code == 200
    assert ok_perm.json()["gates_to_upsert_userinfo"] == ["G2_MAIN"]
    assert ok_perm.json()["gates_to_delete_userinfo"] == ["G5_TECH"]

    # Renewal span > 5y rejected (422) and non-servant add-sponsor rejected (422)
    t11 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    bad_renew = await identity_client.post(
        f"/api/v1/identities/{partner_id}/renew",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t11},
        json={"valid_until": "2035-01-01"},
    )
    assert bad_renew.status_code == 422

    t12 = await _mint_ticket(
        identity_client,
        sharma_hdrs,
        device_serial="ESSL-SULUR-002",
        verify_method=VerificationMethod.FACE.value,
    )
    bad_sponsor = await identity_client.post(
        f"/api/v1/identities/{partner_id}/sponsors",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t12},
        json={
            "sponsor_identity_id": civ_id,
            "sponsor_type": SponsorType.AF_PERSONNEL.value,
            "relationship_label": "HELPER",
        },
    )
    assert bad_sponsor.status_code == 422

    # Search by service_or_emp_no, unit_or_org, status, enrollment_module
    filtered = await identity_client.get(
        "/api/v1/identities",
        headers=sharma_hdrs,
        params={
            "service_or_emp_no": "CIV-654321",
            "unit_or_org": "5 BRD",
            "status": "ACTIVE",
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
        },
    )
    assert filtered.status_code == 200
    assert len(filtered.json()) == 1

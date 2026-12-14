"""Tests for cascading revocation, multi-house servant guard, expiry/PV sweep, and Alembic 0003."""

from __future__ import annotations

import importlib.util
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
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
from core_server.security.auth_rbac import hash_password
from core_server.services.lifecycle_service import LifecycleService
from shared_contracts.enums import (
    DeviceOperationalMode,
    EdgeSyncAction,
    EnrollmentModule,
    IdentityStatus,
    LaneType,
    PoliceVerificationStatus,
    ResidencyType,
    SponsorType,
    StationCategory,
    StatusTransitionReason,
    SystemRole,
    VerificationMethod,
)
from shared_contracts.schemas import APPROVER_ACTION_PASS

_IST_TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture
async def lifecycle_env(
    tmp_path: Path,
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager, LifecycleService]]:
    """Spin up Core Server with seeded operators, Pass Gate, Desk, and Main/Tech gates."""
    db_path = tmp_path / "lifecycle_test.db"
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
            ]
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    lifecycle_service: LifecycleService = app.state.lifecycle_service
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield (client, infra, lifecycle_service)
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
    device_serial: str = "ESSL-SULUR-002",
    verify_method: str = VerificationMethod.FACE.value,
) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": device_serial,
            "verify_method": verify_method,
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert resp.status_code == 200
    return str(resp.json()["ticket"])


async def _enroll(
    client: httpx.AsyncClient,
    actor_headers: dict[str, str],
    approver_headers: dict[str, str],
    payload: dict[str, Any],
) -> dict[str, Any]:
    ticket = await _mint_ticket(client, approver_headers)
    resp = await client.post(
        "/api/v1/identities",
        headers={**actor_headers, "X-Approver-Biometric-Ticket": ticket},
        json=payload,
    )
    assert resp.status_code == 201, resp.text
    result: dict[str, Any] = resp.json()
    return result


async def test_multi_house_servant_survival_and_final_sponsor_drop(
    lifecycle_env: tuple[httpx.AsyncClient, InfraManager, LifecycleService],
) -> None:
    """Officer A POSTED_OUT cascades .F1/.G1, spares co-sponsored .S1 until Officer B drops."""
    client, infra, _ = lifecycle_env
    sharma_hdrs = await _login(client, "28491-F", "Sharma!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")

    today_ist = datetime.now(_IST_TZ).date()
    valid_from = (today_ist - timedelta(days=5)).isoformat()
    valid_until = (today_ist + timedelta(days=365)).isoformat()

    off_a = await _enroll(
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
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    off_b = await _enroll(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "31042-K",
            "rank_or_title": "Sqn Ldr",
            "full_name": "SQN LDR KARTHIK",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "P-12/B",
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )

    spouse_f1 = await _enroll(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.DEPENDENT_FAMILY.value,
            "sponsor_identity_id": off_a["id"],
            "sponsor_type": SponsorType.AF_PERSONNEL.value,
            "relationship_label": "SPOUSE",
            "quarter_no": "P-10/A",
            "full_name": "ANITA SHARMA",
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    guest_g1 = await _enroll(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.DOMESTIC_AND_GUEST.value,
            "category": StationCategory.QUARTER_GUEST.value,
            "sponsors": [
                {
                    "sponsor_identity_id": off_a["id"],
                    "sponsor_type": SponsorType.AF_PERSONNEL.value,
                    "relationship_label": "PARENT",
                    "quarter_no": "P-10/A",
                }
            ],
            "full_name": "R. K. SHARMA",
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    servant_s1 = await _enroll(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.DOMESTIC_AND_GUEST.value,
            "category": StationCategory.DOMESTIC_SERVANT.value,
            "sponsors": [
                {
                    "sponsor_identity_id": off_a["id"],
                    "sponsor_type": SponsorType.AF_PERSONNEL.value,
                    "relationship_label": "MAID",
                    "quarter_no": "P-10/A",
                    "is_primary_sponsor": True,
                },
                {
                    "sponsor_identity_id": off_b["id"],
                    "sponsor_type": SponsorType.AF_PERSONNEL.value,
                    "relationship_label": "MAID",
                    "quarter_no": "P-12/B",
                },
            ],
            "full_name": "KAVERI DEVI",
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    servant_s2 = await _enroll(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.DOMESTIC_AND_GUEST.value,
            "category": StationCategory.DOMESTIC_SERVANT.value,
            "sponsors": [
                {
                    "sponsor_identity_id": off_a["id"],
                    "sponsor_type": SponsorType.AF_PERSONNEL.value,
                    "relationship_label": "GARDENER",
                    "quarter_no": "P-10/A",
                    "is_primary_sponsor": True,
                },
                {
                    "sponsor_identity_id": off_b["id"],
                    "sponsor_type": SponsorType.AF_PERSONNEL.value,
                    "relationship_label": "GARDENER",
                    "quarter_no": "P-12/B",
                },
            ],
            "full_name": "RAJU MALI",
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )

    # Mark Officer A POSTED_OUT -> .F1 & .G1 become SUSPENDED; .S1 & .S2 stay ACTIVE
    post_out_ticket = await _mint_ticket(client, sharma_hdrs)
    post_out_resp = await client.post(
        f"/api/v1/lifecycle/identities/{off_a['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": post_out_ticket},
        json={
            "new_status": IdentityStatus.POSTED_OUT.value,
            "reason_note": "Posted out to AFS Hindon",
        },
    )
    assert post_out_resp.status_code == 200, post_out_resp.text
    post_out_body = post_out_resp.json()
    assert post_out_body["previous_status"] == IdentityStatus.ACTIVE.value
    assert post_out_body["new_status"] == IdentityStatus.POSTED_OUT.value

    cascaded_codes = {
        item["display_pass_code"]: item for item in post_out_body["cascaded_children"]
    }
    assert set(cascaded_codes.keys()) == {
        spouse_f1["display_pass_code"],
        guest_g1["display_pass_code"],
    }
    assert cascaded_codes[spouse_f1["display_pass_code"]]["new_status"] == "SUSPENDED"
    assert (
        cascaded_codes[spouse_f1["display_pass_code"]]["status_reason"]
        == "SPONSOR_POSTED_OUT:28491-F"
    )
    assert (
        cascaded_codes[guest_g1["display_pass_code"]]["status_reason"]
        == "SPONSOR_POSTED_OUT:28491-F"
    )

    assert set(post_out_body["spared_multi_sponsor_servants"]) == {
        servant_s1["display_pass_code"],
        servant_s2["display_pass_code"],
    }
    delete_pins = {
        d["device_pin"]
        for d in post_out_body["edge_directives"]
        if d["action"] == EdgeSyncAction.DELETE_USERINFO.value
    }
    assert delete_pins == {
        off_a["device_pin"],
        spouse_f1["device_pin"],
        guest_g1["device_pin"],
    }
    assert servant_s1["device_pin"] not in delete_pins
    assert all(
        d["adms_command_preview"].startswith("C:1:DATA DELETE USERINFO\tPIN=")
        for d in post_out_body["edge_directives"]
    )

    s1_detail = await client.get(f"/api/v1/identities/{servant_s1['id']}", headers=sharma_hdrs)
    assert s1_detail.status_code == 200
    assert s1_detail.json()["status"] == IdentityStatus.ACTIVE.value

    # Unlink Officer B from .S1 -> final active sponsor dropped, .S1 becomes SUSPENDED
    unlink_ticket = await _mint_ticket(client, sharma_hdrs)
    unlink_resp = await client.delete(
        f"/api/v1/lifecycle/identities/{servant_s1['id']}/sponsors/{off_b['id']}",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": unlink_ticket},
    )
    assert unlink_resp.status_code == 200, unlink_resp.text
    unlink_body = unlink_resp.json()
    assert unlink_body["new_status"] == IdentityStatus.SUSPENDED.value
    assert len(unlink_body["edge_directives"]) == 1
    assert unlink_body["edge_directives"][0]["action"] == EdgeSyncAction.DELETE_USERINFO.value
    assert unlink_body["edge_directives"][0]["device_pin"] == servant_s1["device_pin"]

    # Re-unlinking already inactive link -> 409; non-servant unlink -> 422; missing link -> 404
    dup_unlink_t = await _mint_ticket(client, sharma_hdrs)
    dup_unlink = await client.delete(
        f"/api/v1/lifecycle/identities/{servant_s1['id']}/sponsors/{off_b['id']}",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": dup_unlink_t},
    )
    assert dup_unlink.status_code == 409

    non_serv_t = await _mint_ticket(client, sharma_hdrs)
    non_serv = await client.delete(
        f"/api/v1/lifecycle/identities/{spouse_f1['id']}/sponsors/{off_a['id']}",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": non_serv_t},
    )
    assert non_serv.status_code == 422

    # Suspend Officer B -> remaining .S2 drops to SUSPENDED with DELETE_USERINFO
    susp_b_t = await _mint_ticket(client, sharma_hdrs)
    susp_b_resp = await client.post(
        f"/api/v1/lifecycle/identities/{off_b['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": susp_b_t},
        json={
            "new_status": IdentityStatus.SUSPENDED.value,
            "reason_note": "Temporary administrative suspension",
        },
    )
    assert susp_b_resp.status_code == 200
    susp_b_body = susp_b_resp.json()
    assert [c["display_pass_code"] for c in susp_b_body["cascaded_children"]] == [
        servant_s2["display_pass_code"]
    ]
    assert susp_b_body["cascaded_children"][0]["status_reason"] == "SPONSOR_SUSPENDED:31042-K"
    assert {d["device_pin"] for d in susp_b_body["edge_directives"]} == {
        off_b["device_pin"],
        servant_s2["device_pin"],
    }

    # Verify DB status_reason for .S1
    async with infra.session_factory() as session:
        s1_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(servant_s1["id"]))
            )
        ).scalar_one()
        assert s1_row.status_reason == StatusTransitionReason.SPONSOR_UNLINKED_LAST.value

    # POSTED_OUT Officer A cannot be directly flipped back to ACTIVE -> 409
    reinstate_a_t = await _mint_ticket(client, sharma_hdrs)
    reinstate_a = await client.post(
        f"/api/v1/lifecycle/identities/{off_a['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": reinstate_a_t},
        json={"new_status": IdentityStatus.ACTIVE.value, "reason_note": "Attempt bypass"},
    )
    assert reinstate_a.status_code == 409


async def test_safe_reinstatement_no_blacklist_leak_and_guardrails(
    lifecycle_env: tuple[httpx.AsyncClient, InfraManager, LifecycleService],
) -> None:
    """Reinstating MES-SUP-104 restores .W1 while preserving .W2 MANUAL_SUSPENSION."""
    client, infra, _ = lifecycle_env
    sharma_hdrs = await _login(client, "28491-F", "Sharma!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")

    today_ist = datetime.now(_IST_TZ).date()
    valid_from = (today_ist - timedelta(days=2)).isoformat()
    valid_until = (today_ist + timedelta(days=180)).isoformat()

    sup = await _enroll(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-SUP",
            "service_or_emp_no": "104",
            "full_name": "SUPERVISOR RAMESH",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    w1 = await _enroll(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "parent_contractor_id": sup["id"],
            "full_name": "WORKER ONE",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}, {"gate_id": "G5_TECH"}],
        },
    )
    w2 = await _enroll(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "parent_contractor_id": sup["id"],
            "full_name": "WORKER TWO",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )

    # Individually blacklist .W2 via MANUAL_SUSPENSION
    t_w2 = await _mint_ticket(client, sharma_hdrs)
    w2_susp = await client.post(
        f"/api/v1/lifecycle/identities/{w2['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_w2},
        json={
            "new_status": IdentityStatus.SUSPENDED.value,
            "reason_note": "Blacklisted for gate misconduct",
        },
    )
    assert w2_susp.status_code == 200
    assert w2_susp.json()["new_status"] == IdentityStatus.SUSPENDED.value

    # Suspend MES-SUP-104 -> .W1 cascades; .W2 keeps MANUAL_SUSPENSION
    t_sup_susp = await _mint_ticket(client, sharma_hdrs)
    sup_susp = await client.post(
        f"/api/v1/lifecycle/identities/{sup['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_sup_susp},
        json={
            "new_status": IdentityStatus.SUSPENDED.value,
            "reason_note": "Contract paperwork hold",
        },
    )
    assert sup_susp.status_code == 200
    sup_susp_body = sup_susp.json()
    assert len(sup_susp_body["cascaded_children"]) == 1
    assert sup_susp_body["cascaded_children"][0]["display_pass_code"] == w1["display_pass_code"]
    assert sup_susp_body["cascaded_children"][0]["status_reason"] == "SPONSOR_SUSPENDED:MES-SUP-104"

    # Reinstate MES-SUP-104 -> .W1 auto-reinstates with UPSERT_USERINFO, .W2 stays SUSPENDED
    t_sup_rein = await _mint_ticket(client, sharma_hdrs)
    sup_rein = await client.post(
        f"/api/v1/lifecycle/identities/{sup['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_sup_rein},
        json={
            "new_status": IdentityStatus.ACTIVE.value,
            "reason_note": "Contract verified and cleared",
        },
    )
    assert sup_rein.status_code == 200, sup_rein.text
    rein_body = sup_rein.json()
    assert rein_body["new_status"] == IdentityStatus.ACTIVE.value
    assert len(rein_body["cascaded_children"]) == 1
    assert rein_body["cascaded_children"][0]["display_pass_code"] == w1["display_pass_code"]
    assert rein_body["cascaded_children"][0]["new_status"] == IdentityStatus.ACTIVE.value
    assert (
        rein_body["cascaded_children"][0]["status_reason"]
        == StatusTransitionReason.SPONSOR_REINSTATED.value
    )
    upsert_gates = {
        (d["display_pass_code"], d["gate_id"])
        for d in rein_body["edge_directives"]
        if d["action"] == EdgeSyncAction.UPSERT_USERINFO.value
    }
    assert upsert_gates == {
        ("MES-SUP-104", "G2_MAIN"),
        (w1["display_pass_code"], "G2_MAIN"),
        (w1["display_pass_code"], "G5_TECH"),
    }
    assert all(
        d["adms_command_preview"].startswith("C:1:DATA UPDATE USERINFO\tPIN=")
        for d in rein_body["edge_directives"]
    )

    w2_detail = await client.get(f"/api/v1/identities/{w2['id']}", headers=sharma_hdrs)
    assert w2_detail.status_code == 200
    assert w2_detail.json()["status"] == IdentityStatus.SUSPENDED.value

    async with infra.session_factory() as session:
        w2_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(w2["id"]))
            )
        ).scalar_one()
        assert w2_row.status_reason == StatusTransitionReason.MANUAL_SUSPENSION.value

    # RBAC, ticket replay, missing ID, and DPDP guardrails
    no_ticket = await client.post(
        f"/api/v1/lifecycle/identities/{sup['id']}/status",
        headers=sharma_hdrs,
        json={"new_status": "SUSPENDED", "reason_note": "No ticket"},
    )
    assert no_ticket.status_code == 403

    replay = await client.post(
        f"/api/v1/lifecycle/identities/{sup['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_sup_rein},
        json={"new_status": "SUSPENDED", "reason_note": "Replay ticket"},
    )
    assert replay.status_code == 409

    sentry_blocked = await client.post(
        f"/api/v1/lifecycle/identities/{sup['id']}/status",
        headers={**sentry_hdrs, "X-Approver-Biometric-Ticket": "apv1.bad.sig"},
        json={"new_status": "SUSPENDED", "reason_note": "Sentry cannot suspend"},
    )
    assert sentry_blocked.status_code == 403

    dpdp_bad = await client.post(
        f"/api/v1/lifecycle/identities/{sup['id']}/status",
        headers=sharma_hdrs,
        json={"new_status": "SUSPENDED", "reason_note": "Aadhaar 1234 5678 9012"},
    )
    assert dpdp_bad.status_code == 422

    missing_t = await _mint_ticket(client, sharma_hdrs)
    missing_id = await client.post(
        f"/api/v1/lifecycle/identities/{uuid4()}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": missing_t},
        json={"new_status": "SUSPENDED", "reason_note": "Missing person"},
    )
    assert missing_id.status_code == 404


async def test_expiry_soft_delete_and_provisional_pv_grace_sweep(
    lifecycle_env: tuple[httpx.AsyncClient, InfraManager, LifecycleService],
) -> None:
    """Sweep marks expired passes SOFT_DELETED (preserving lineage) & PV grace SUSPENDED."""
    client, infra, lifecycle_service = lifecycle_env
    sharma_hdrs = await _login(client, "28491-F", "Sharma!123")

    today_ist = datetime.now(_IST_TZ).date()
    valid_from = (today_ist - timedelta(days=10)).isoformat()

    expiring = await _enroll(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.ALLIED_FORCE_DRDO.value,
            "service_or_emp_no": "DRDO-EXP-01",
            "full_name": "EXPIRED PASS USER",
            "valid_from": valid_from,
            "valid_until": (today_ist + timedelta(days=5)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )

    sup = await _enroll(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.COMMERCIAL_SHOP_MESS.value,
            "org_prefix": "MESS",
            "service_or_emp_no": "02",
            "full_name": "AIRMEN MESS MANAGER",
            "valid_from": valid_from,
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    pv_grace = await _enroll(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.COMMERCIAL_SHOP_MESS.value,
            "parent_contractor_id": sup["id"],
            "sponsor_type": SponsorType.MESS_ADMIN.value,
            "full_name": "PROVISIONAL PV HELPER",
            "pv_status": PoliceVerificationStatus.PROVISIONAL_ONLINE.value,
            "pv_valid_until": (today_ist + timedelta(days=10)).isoformat(),
            "valid_from": valid_from,
            "valid_until": (today_ist + timedelta(days=180)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )

    sweep_date = (today_ist + timedelta(days=20)).isoformat()
    sweep_ticket = await _mint_ticket(client, sharma_hdrs)
    sweep_resp = await client.post(
        "/api/v1/lifecycle/sweep-expired",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": sweep_ticket},
        json={"as_of_date": sweep_date},
    )
    assert sweep_resp.status_code == 200, sweep_resp.text
    sweep_body = sweep_resp.json()
    assert sweep_body["as_of_date"] == sweep_date
    assert sweep_body["soft_deleted_pass_codes"] == [expiring["display_pass_code"]]
    assert sweep_body["pv_expired_pass_codes"] == [pv_grace["display_pass_code"]]
    assert {d["display_pass_code"] for d in sweep_body["edge_directives"]} == {
        expiring["display_pass_code"],
        pv_grace["display_pass_code"],
    }
    assert all(
        d["action"] == EdgeSyncAction.DELETE_USERINFO.value for d in sweep_body["edge_directives"]
    )

    # Server row & full ApprovalLineage stay readable via GET /api/v1/identities/{id}
    exp_detail = await client.get(f"/api/v1/identities/{expiring['id']}", headers=sharma_hdrs)
    assert exp_detail.status_code == 200
    assert exp_detail.json()["status"] == IdentityStatus.SOFT_DELETED.value
    assert (
        exp_detail.json()["approval_lineage"]["created_approval"]["approver_full_name"]
        == "WG CDR SHARMA"
    )

    pv_detail = await client.get(f"/api/v1/identities/{pv_grace['id']}", headers=sharma_hdrs)
    assert pv_detail.status_code == 200
    assert pv_detail.json()["status"] == IdentityStatus.SUSPENDED.value

    async with infra.session_factory() as session:
        pv_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(pv_grace["id"]))
            )
        ).scalar_one()
        assert pv_row.status_reason == StatusTransitionReason.PV_GRACE_EXPIRED.value

        # Direct watchdog call with default as_of_date & approver_stamp=None is clean & idempotent
        watchdog = await lifecycle_service.run_expiry_and_pv_sweep(session)
        assert watchdog.soft_deleted_pass_codes == []
        assert watchdog.pv_expired_pass_codes == []

    # Reinstating SOFT_DELETED pass directly -> 409; expired valid_until while SUSPENDED -> 409
    t_exp = await _mint_ticket(client, sharma_hdrs)
    r_exp = await client.post(
        f"/api/v1/lifecycle/identities/{expiring['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_exp},
        json={"new_status": "ACTIVE", "reason_note": "Expired pass cannot bypass"},
    )
    assert r_exp.status_code == 409

    # Manual SOFT_DELETED revocation + dormant student without device_pin
    dormant = await _enroll(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.SCHOOL_AND_VETERAN.value,
            "category": StationCategory.SCHOOL_GUARDIAN_STUDENT.value,
            "school_code": "KV",
            "student_roll": "2026-888",
            "dormant_student": True,
            "full_name": "DORMANT STUDENT",
            "valid_from": valid_from,
            "valid_until": (today_ist + timedelta(days=90)).isoformat(),
        },
    )
    t_dormant = await _mint_ticket(client, sharma_hdrs)
    r_dormant = await client.post(
        f"/api/v1/lifecycle/identities/{dormant['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_dormant},
        json={"new_status": "SOFT_DELETED", "reason_note": "Student transferred out"},
    )
    assert r_dormant.status_code == 200
    assert r_dormant.json()["edge_directives"] == []

    # Roll back valid_until on suspended identity to verify valid_until < today_ist guard
    # and roll back pv_valid_until on pv_grace to test PV reinstatement block
    async with infra.session_factory() as session:
        sup_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(sup["id"]))
            )
        ).scalar_one()
        sup_row.status = IdentityStatus.SUSPENDED
        sup_row.valid_until = today_ist - timedelta(days=1)

        pv_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(pv_grace["id"]))
            )
        ).scalar_one()
        pv_row.pv_valid_until = today_ist - timedelta(days=1)
        await session.commit()

    t_past = await _mint_ticket(client, sharma_hdrs)
    r_past = await client.post(
        f"/api/v1/lifecycle/identities/{sup['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_past},
        json={"new_status": "ACTIVE", "reason_note": "Past validity date"},
    )
    assert r_past.status_code == 409

    t_pv = await _mint_ticket(client, sharma_hdrs)
    r_pv = await client.post(
        f"/api/v1/lifecycle/identities/{pv_grace['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_pv},
        json={"new_status": "ACTIVE", "reason_note": "PV expired cannot reinstate"},
    )
    assert r_pv.status_code == 409

    # Non-servant unlink -> 422
    t_miss_link = await _mint_ticket(client, sharma_hdrs)
    r_miss_link = await client.delete(
        f"/api/v1/lifecycle/identities/{pv_grace['id']}/sponsors/{uuid4()}",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_miss_link},
    )
    assert r_miss_link.status_code == 422

    chain_resp = await client.get("/api/v1/audit/verify-chain", headers=sharma_hdrs)
    assert chain_resp.status_code == 200
    assert chain_resp.json()["valid"] is True


def test_alembic_0003_upgrade_and_downgrade_on_sqlite(tmp_path: Path) -> None:
    """Verify Alembic 0001 -> 0002 -> 0003 upgrade and clean downgrade on SQLite."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    versions_dir = Path(__file__).resolve().parents[2] / "alembic" / "versions"
    modules: list[Any] = []
    for idx, filename in enumerate(
        (
            "0001_vault_devices_logs_audit.py",
            "0002_identities_hierarchy_and_permissions.py",
            "0003_lifecycle_reasons_and_qr_version.py",
        ),
        start=1,
    ):
        spec = importlib.util.spec_from_file_location(f"m000{idx}_t05", versions_dir / filename)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    m1, m2, m3 = modules
    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0003.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m1.upgrade()
                m2.upgrade()
                m3.upgrade()

            cols_after_up = {c["name"] for c in inspect(conn).get_columns("identities")}
            assert {"status_reason", "status_changed_at", "qr_slip_version"}.issubset(cols_after_up)

            with Operations.context(ctx):
                m3.downgrade()

            cols_after_down = {c["name"] for c in inspect(conn).get_columns("identities")}
            assert "status_reason" not in cols_after_down
            assert "status_changed_at" not in cols_after_down
            assert "qr_slip_version" not in cols_after_down

            with Operations.context(ctx):
                m2.downgrade()
                m1.downgrade()
    finally:
        engine.dispose()

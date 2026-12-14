"""Tests for User/Role edits, Admin ID+Pass vs FRT Bio rule, Auto IDs, ValidFrom & PWA."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.device import DeviceRecord, GateAccessWindow
from core_server.models.identity import IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.operator_biometric import OperatorBiometricCredential
from core_server.services.dual_id_allocator import DualIdAllocator
from core_server.services.network_probe import (
    lookup_kernel_arp_mac,
    normalize_mac,
    probe_lan_ip_mac,
    read_proc_net_arp,
)
from shared_contracts.enums import (
    AdmsCommandVerb,
    BiometricCredentialKind,
    DeviceOperationalMode,
    EnrollmentModule,
    IdentityStatus,
    LaneType,
    PoliceVerificationStatus,
    ResidencyType,
    StationCategory,
    SystemRole,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    ContractorInstitutionalEnrollRequest,
    IdentityUpdateRequest,
    LinkSpouseRequest,
    MasterPersonnelEnrollRequest,
)


@pytest.fixture
async def roles_and_auth_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager]]:
    db_path = tmp_path / "roles_pwa_bootstrap.db"
    settings = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}",
    )
    infra = InfraManager(settings)
    try:
        async with infra.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with infra.session_factory() as session:
            session.add_all(
                [
                    SystemOperator(
                        service_no="ADMIN-01",
                        rank="Wg Cdr",
                        full_name="STATION MASTER ADMIN",
                        role=SystemRole.MASTER_ADMIN,
                        password_hash=fast_password_hasher("AdminSecret#1"),
                        can_approve_passes=True,
                        device_pin=100001,
                        is_active=True,
                    ),
                    SystemOperator(
                        service_no="CLERK-01",
                        rank="Cpl",
                        full_name="DATA FEEDER CLERK",
                        role=SystemRole.DATA_FEEDER,
                        password_hash=fast_password_hasher("ClerkSecret#1"),
                        can_approve_passes=False,
                        is_active=True,
                    ),
                    DeviceRecord(
                        serial_number="PASS-FRT-01",
                        display_name="Pass Section Counter 1",
                        gate_id="PASS_SECTION",
                        lane_type=LaneType.PASS_COUNTER,
                        operational_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                        is_enabled=True,
                    ),
                    GateAccessWindow(
                        window_code="ALL-DAY",
                        adms_timezone_id=1,
                        display_name="24x7 All Gates",
                        start_time_ist=time(0, 0, 0),
                        end_time_ist=time(23, 59, 0),
                        allowed_weekdays=[0, 1, 2, 3, 4, 5, 6],
                        allowed_gate_ids=["G2_MAIN", "G5_TECH"],
                        is_active=True,
                        updated_by_service_no="ADMIN-01",
                    ),
                ]
            )
            await session.commit()

        app = create_app(settings=settings, infra=infra)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                yield client, infra
    finally:
        await infra.engine.dispose()


async def _login(client: httpx.AsyncClient, service_no: str, password: str) -> str:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["access_token"])


async def test_pwa_manifest_service_worker_and_icons_served(
    roles_and_auth_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    client, _ = roles_and_auth_env
    manifest = await client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    data = manifest.json()
    assert data["short_name"] == "Trident Access"
    assert any(icon["sizes"] == "192x192" for icon in data["icons"])
    assert any(icon["sizes"] == "512x512" for icon in data["icons"])

    sw = await client.get("/sw.js")
    assert sw.status_code == 200
    assert sw.headers.get("service-worker-allowed") == "/"
    assert 'addEventListener("fetch"' in sw.text

    icon = await client.get("/icons/icon-192.png")
    assert icon.status_code == 200
    assert icon.content.startswith(b"\x89PNG\r\n\x1a\n")


async def test_bootstrap_id_pass_approval_locks_once_approver_biometric_exists(
    roles_and_auth_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    client, infra = roles_and_auth_env
    clerk_token = await _login(client, "CLERK-01", "ClerkSecret#1")
    clerk_hdr = {"Authorization": f"Bearer {clerk_token}"}

    # Before any Admin/Verifier FRT biometric exists -> bootstrap ID+password is allowed
    status_before = await client.get("/api/v1/auth/approver-biometric-status", headers=clerk_hdr)
    assert status_before.status_code == 200
    assert status_before.json()["bootstrap_password_allowed"] is True
    assert status_before.json()["enrolled_officer_count"] == 0

    # Non-approver credentials rejected with 403
    non_approver = await client.post(
        "/api/v1/auth/approver-tickets/bootstrap-password",
        headers=clerk_hdr,
        json={
            "service_no": "CLERK-01",
            "password": "ClerkSecret#1",
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert non_approver.status_code == 403

    # Wrong Admin password rejected with 401
    bad_pw = await client.post(
        "/api/v1/auth/approver-tickets/bootstrap-password",
        headers=clerk_hdr,
        json={
            "service_no": "ADMIN-01",
            "password": "WrongPassword",
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert bad_pw.status_code == 401

    # Valid Admin ID + Password mints single-use pass approval ticket & issues pass
    good_bootstrap = await client.post(
        "/api/v1/auth/approver-tickets/bootstrap-password",
        headers=clerk_hdr,
        json={
            "service_no": "ADMIN-01",
            "password": "AdminSecret#1",
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert good_bootstrap.status_code == 200
    ticket = good_bootstrap.json()["ticket"]

    valid_from = date.today()
    valid_until = valid_from + timedelta(days=90)
    admin_token = await _login(client, "ADMIN-01", "AdminSecret#1")
    admin_hdr = {"Authorization": f"Bearer {admin_token}"}
    enroll = await client.post(
        "/api/v1/identities",
        headers={**admin_hdr, "X-Approver-Biometric-Ticket": ticket},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "full_name": "RAMESH KUMAR",
            "service_or_emp_no": None,
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "sponsor_type": "LABOUR_SUPERVISOR",
            "valid_from": valid_from.isoformat(),
            "valid_until": valid_until.isoformat(),
            "gate_permissions": [
                {"gate_id": "G2_MAIN", "window_code": "ALL-DAY", "is_allowed": True}
            ],
        },
    )
    assert enroll.status_code == 201, enroll.text
    assert enroll.json()["display_pass_code"] == "MES-0001"  # noqa: S105

    # Now enroll an Admin face credential -> bootstrap password MUST lock out immediately
    async with infra.session_factory() as session:
        admin_op = (
            await session.execute(
                select(SystemOperator).where(SystemOperator.service_no == "ADMIN-01")
            )
        ).scalar_one()
        session.add(
            OperatorBiometricCredential(
                operator_id=admin_op.id,
                credential_kind=BiometricCredentialKind.VISIBLE_FACE_BIODATA,
                slot_no=0,
                bio_type_code=9,
                template_encrypted="enc-dummy-face",
                payload_sha256="a" * 64,
                byte_size=128,
                captured_by_device_serial="PASS-FRT-01",
                captured_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )
        await session.commit()

    status_after = await client.get("/api/v1/auth/approver-biometric-status", headers=clerk_hdr)
    assert status_after.status_code == 200
    assert status_after.json()["bootstrap_password_allowed"] is False
    assert status_after.json()["enrolled_officer_count"] == 1
    assert status_after.json()["enrolled_service_nos"] == ["ADMIN-01"]

    blocked_bootstrap = await client.post(
        "/api/v1/auth/approver-tickets/bootstrap-password",
        headers=clerk_hdr,
        json={
            "service_no": "ADMIN-01",
            "password": "AdminSecret#1",
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert blocked_bootstrap.status_code == 403


async def test_auto_prefixed_non_serving_ids_and_valid_from_update(
    roles_and_auth_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    client, infra = roles_and_auth_env
    admin_token = await _login(client, "ADMIN-01", "AdminSecret#1")
    hdr = {"Authorization": f"Bearer {admin_token}"}

    # Serving IAF personnel still MUST provide service_or_emp_no
    with pytest.raises(ValidationError):
        MasterPersonnelEnrollRequest(
            enrollment_module=EnrollmentModule.MASTER_PERSONNEL,
            category=StationCategory.IAF_SERVING,
            full_name="SQN LDR TEST",
            service_or_emp_no="",
            residency_type=ResidencyType.INSIDE_QUARTER,
            valid_from=date.today(),
            valid_until=date.today() + timedelta(days=365),
        )

    # Pre-seed HAL-0001 in SystemOperator.service_no to test cross-table collision avoidance
    async with infra.session_factory() as session:
        allocator = DualIdAllocator()
        next_hal = await allocator.allocate_prefixed_non_serving_code(
            session,
            category=StationCategory.PARTNER_AGENCY,
            org_prefix="HAL",
        )
        assert next_hal == "HAL-0001"
        session.add(
            SystemOperator(
                service_no="HAL-0001",
                rank="Civ",
                full_name="PREEXISTING OP",
                role=SystemRole.COMMAND_VIEWER,
                password_hash="placeholder-phc-hash",  # noqa: S106
                can_approve_passes=False,
                is_active=True,
            )
        )
        await session.commit()

    async def bootstrap_ticket() -> str:
        t = await client.post(
            "/api/v1/auth/approver-tickets/bootstrap-password",
            headers=hdr,
            json={
                "service_no": "ADMIN-01",
                "password": "AdminSecret#1",
                "action": APPROVER_ACTION_PASS,
            },
        )
        assert t.status_code == 200
        return str(t.json()["ticket"])

    valid_from = date.today()
    valid_until = valid_from + timedelta(days=120)

    # Partner Agency omitting service_or_emp_no skips colliding HAL-0001 -> HAL-0002
    r_agency = await client.post(
        "/api/v1/identities",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.PARTNER_AGENCY.value,
            "full_name": "HAL ENGINEER ONE",
            "org_prefix": "HAL",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "sponsor_type": "PARTNER_ORG",
            "valid_from": valid_from.isoformat(),
            "valid_until": valid_until.isoformat(),
            "gate_permissions": [
                {"gate_id": "G5_TECH", "window_code": "ALL-DAY", "is_allowed": True}
            ],
        },
    )
    assert r_agency.status_code == 201, r_agency.text
    agency_data = r_agency.json()
    assert agency_data["display_pass_code"] == "HAL-0002"  # noqa: S105

    # Tier-2 worker under HAL-0002 gets alphabetical letter suffix .W1
    r_worker = await client.post(
        "/api/v1/identities",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.PARTNER_AGENCY.value,
            "full_name": "HAL TECHNICIAN TWO",
            "parent_contractor_id": agency_data["id"],
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "sponsor_type": "PARTNER_ORG",
            "valid_from": valid_from.isoformat(),
            "valid_until": valid_until.isoformat(),
            "gate_permissions": [
                {"gate_id": "G5_TECH", "window_code": "ALL-DAY", "is_allowed": True}
            ],
        },
    )
    assert r_worker.status_code == 201, r_worker.text
    assert r_worker.json()["display_pass_code"] == "HAL-0002.W1"  # noqa: S105

    # EX_SERVICEMAN without ECHS/PPO number auto-assigns ESM-0001
    r_esm = await client.post(
        "/api/v1/identities",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={
            "enrollment_module": EnrollmentModule.SCHOOL_AND_VETERAN.value,
            "category": StationCategory.EX_SERVICEMAN.value,
            "full_name": "VETERAN SGT NAIR",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": valid_from.isoformat(),
            "valid_until": valid_until.isoformat(),
            "gate_permissions": [
                {"gate_id": "G2_MAIN", "window_code": "ALL-DAY", "is_allowed": True}
            ],
        },
    )
    assert r_esm.status_code == 201, r_esm.text
    assert r_esm.json()["display_pass_code"] == "ESM-0001"  # noqa: S105

    # Edit BOTH valid_from and valid_until via /renew
    new_start = valid_from + timedelta(days=2)
    new_end = valid_from + timedelta(days=180)
    renew = await client.post(
        f"/api/v1/identities/{agency_data['id']}/renew",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={
            "valid_from": new_start.isoformat(),
            "valid_until": new_end.isoformat(),
        },
    )
    assert renew.status_code == 200, renew.text
    assert renew.json()["valid_from"] == new_start.isoformat()
    assert renew.json()["valid_until"] == new_end.isoformat()


async def test_admin_can_edit_operator_role_password_pin_and_guard_last_admin(
    roles_and_auth_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    client, infra = roles_and_auth_env
    admin_token = await _login(client, "ADMIN-01", "AdminSecret#1")
    hdr = {"Authorization": f"Bearer {admin_token}"}

    ops = (await client.get("/api/v1/operators", headers=hdr)).json()
    clerk = next(op for op in ops if op["service_no"] == "CLERK-01")
    admin = next(op for op in ops if op["service_no"] == "ADMIN-01")

    # Promoting CLERK-01 -> PASS_AUTHORIZER with password reset & FRT PIN allocation
    patch = await client.patch(
        f"/api/v1/operators/{clerk['id']}",
        headers=hdr,
        json={
            "rank": "Sgt",
            "full_name": "PROMOTED VERIFIER",
            "role": SystemRole.PASS_AUTHORIZER.value,
            "can_approve_passes": True,
            "new_password": "NewClerkPass#9",
            "enroll_on_frt": True,
        },
    )
    assert patch.status_code == 200, patch.text
    body = patch.json()
    assert body["role"] == SystemRole.PASS_AUTHORIZER.value
    assert body["can_approve_passes"] is True
    assert body["device_pin"] is not None

    # Login with new password succeeds
    new_tok = await _login(client, "CLERK-01", "NewClerkPass#9")
    assert new_tok

    # Verify ADMS USERINFO command queued to desk device for new PIN/name
    async with infra.session_factory() as session:
        queued = (
            (
                await session.execute(
                    select(DeviceCommandQueue).where(
                        DeviceCommandQueue.device_serial == "PASS-FRT-01"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert any(cmd.command_verb == AdmsCommandVerb.USERINFO_UPSERT for cmd in queued)

    # Guardrail: cannot demote or deactivate the sole active MASTER_ADMIN
    demote_last = await client.patch(
        f"/api/v1/operators/{admin['id']}",
        headers=hdr,
        json={"role": SystemRole.PASS_AUTHORIZER.value},
    )
    assert demote_last.status_code == 409


async def test_identity_edit_mutual_spouse_org_anchor_and_sort(
    roles_and_auth_env: tuple[httpx.AsyncClient, InfraManager],
    tmp_path: Path,
) -> None:
    client, infra = roles_and_auth_env
    admin_token = await _login(client, "ADMIN-01", "AdminSecret#1")
    hdr = {"Authorization": f"Bearer {admin_token}"}

    async def bootstrap_ticket() -> str:
        t = await client.post(
            "/api/v1/auth/approver-tickets/bootstrap-password",
            headers=hdr,
            json={
                "service_no": "ADMIN-01",
                "password": "AdminSecret#1",
                "action": APPROVER_ACTION_PASS,
            },
        )
        assert t.status_code == 200
        return str(t.json()["ticket"])

    valid_from = date.today()
    valid_until = valid_from + timedelta(days=180)

    # 1. Create Contractor / Shop Org Anchor (no FRT gate PIN allocated) -> link branch worker
    r_anchor = await client.post(
        "/api/v1/identities",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.COMMERCIAL_SHOP_MESS.value,
            "full_name": "SULUR MILK PARLOUR",
            "org_prefix": "SMP",
            "is_org_anchor_only": True,
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "sponsor_type": "SHOPKEEPER",
            "valid_from": valid_from.isoformat(),
            "valid_until": valid_until.isoformat(),
            "gate_permissions": [],
        },
    )
    assert r_anchor.status_code == 201, r_anchor.text
    anchor = r_anchor.json()
    assert anchor["display_pass_code"] == "SMP-0001"  # noqa: S105
    assert anchor["device_pin"] is None
    assert anchor["custom_metadata"].get("org_anchor_only") is True

    r_worker = await client.post(
        "/api/v1/identities",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.COMMERCIAL_SHOP_MESS.value,
            "full_name": "ARUN SHOP HELPER",
            "parent_contractor_id": anchor["id"],
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "sponsor_type": "SHOPKEEPER",
            "valid_from": valid_from.isoformat(),
            "valid_until": valid_until.isoformat(),
            "gate_permissions": [
                {"gate_id": "G2_MAIN", "window_code": "ALL-DAY", "is_allowed": True}
            ],
        },
    )
    assert r_worker.status_code == 201, r_worker.text
    worker = r_worker.json()
    assert worker["display_pass_code"] == "SMP-0001.W1"  # noqa: S105
    assert worker["device_pin"] is not None

    # Anchor details now include worker inside linked_dependents
    anchor_refreshed = (await client.get(f"/api/v1/identities/{anchor['id']}", headers=hdr)).json()
    assert any(
        dep["sponsor_identity_id"] == worker["id"]
        for dep in anchor_refreshed["approval_lineage"]["linked_dependents"]
    )

    # 2. Edit identity details while keeping UUID, device_pin, and display_pass_code immutable
    patch = await client.patch(
        f"/api/v1/identities/{worker['id']}",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={
            "full_name": "ARUN SHOP MANAGER",
            "phone": "9894012345",
            "quarter_or_address": "Shop Row 3, Sulur",
        },
    )
    assert patch.status_code == 200, patch.text
    edited = patch.json()
    assert edited["id"] == worker["id"]
    assert edited["device_pin"] == worker["device_pin"]
    assert edited["display_pass_code"] == worker["display_pass_code"]
    assert edited["full_name"] == "ARUN SHOP MANAGER"
    assert edited["phone"] == "9894012345"

    # 3. Enroll two Station Personnel & symmetrically link as Government-Employed Spouses
    sp1 = await client.post(
        "/api/v1/identities",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "full_name": "FLT LT A. RAO",
            "service_or_emp_no": "IAF-77001",
            "rank_or_title": "Flt Lt",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "Qtr 55-B",
            "valid_from": valid_from.isoformat(),
            "valid_until": valid_until.isoformat(),
            "gate_permissions": [
                {"gate_id": "G2_MAIN", "window_code": "ALL-DAY", "is_allowed": True}
            ],
        },
    )
    sp2 = await client.post(
        "/api/v1/identities",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.DEFENCE_CIVILIAN.value,
            "full_name": "DR M. RAO",
            "service_or_emp_no": "CIV-77002",
            "rank_or_title": "SMO",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "Qtr 55-B",
            "valid_from": valid_from.isoformat(),
            "valid_until": valid_until.isoformat(),
            "gate_permissions": [
                {"gate_id": "G2_MAIN", "window_code": "ALL-DAY", "is_allowed": True}
            ],
        },
    )
    assert sp1.status_code == 201 and sp2.status_code == 201
    sp1_id = sp1.json()["id"]
    sp2_id = sp2.json()["id"]

    link_res = await client.post(
        f"/api/v1/identities/{sp1_id}/link-spouse",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={"spouse_identity_id": sp2_id, "quarter_no": "Qtr 55-B"},
    )
    assert link_res.status_code == 200, link_res.text
    assert any(
        sp["sponsor_identity_id"] == sp2_id
        for sp in link_res.json()["approval_lineage"]["active_sponsors"]
    )
    sp2_view = (await client.get(f"/api/v1/identities/{sp2_id}", headers=hdr)).json()
    assert any(
        sp["sponsor_identity_id"] == sp1_id
        for sp in sp2_view["approval_lineage"]["active_sponsors"]
    )

    # 4. Sort order query verification
    sorted_updated = await client.get("/api/v1/identities?sort_by=recent_updated", headers=hdr)
    assert sorted_updated.status_code == 200
    codes = [row["display_pass_code"] for row in sorted_updated.json()]
    assert len(codes) >= 4
    sorted_code = await client.get("/api/v1/identities?sort_by=pass_code", headers=hdr)
    assert sorted_code.status_code == 200
    pass_codes = [row["display_pass_code"] for row in sorted_code.json()]
    assert pass_codes == sorted(pass_codes)
    sorted_expiry = await client.get("/api/v1/identities?sort_by=expiry_soon", headers=hdr)
    assert sorted_expiry.status_code == 200

    # 5. Edit PV/residency/govt/metadata fields, reactivate expired pass, and guard errors
    patch_full = await client.patch(
        f"/api/v1/identities/{sp2_id}",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={
            "phone": "   ",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "is_govt_employee": True,
            "gov_id_verified_offline": True,
            "pv_status": PoliceVerificationStatus.NOT_REQUIRED.value,
            "valid_from": valid_from.isoformat(),
            "valid_until": (valid_until + timedelta(days=10)).isoformat(),
            "custom_metadata": {"verified_note": "ok"},
        },
    )
    assert patch_full.status_code == 200, patch_full.text
    assert patch_full.json()["phone"] is None
    assert patch_full.json()["residency_type"] == ResidencyType.OUTSIDE_CIVIL.value

    # Expired status + extending valid_until via PATCH cleanly reinstates to ACTIVE
    async with infra.session_factory() as session:
        worker_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(worker["id"]))
            )
        ).scalar_one()
        worker_row.status = IdentityStatus.EXPIRED
        await session.commit()

    reactivated = await client.patch(
        f"/api/v1/identities/{worker['id']}",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={"valid_until": (valid_until + timedelta(days=5)).isoformat()},
    )
    assert reactivated.status_code == 200, reactivated.text
    assert reactivated.json()["status"] == IdentityStatus.ACTIVE.value

    # Bad valid_until < valid_from & missing ID -> 422 / 404
    bad_dates = await client.patch(
        f"/api/v1/identities/{worker['id']}",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={"valid_until": (valid_from - timedelta(days=30)).isoformat()},
    )
    assert bad_dates.status_code == 422
    not_found = await client.patch(
        f"/api/v1/identities/{uuid4()}",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={"phone": "9999988888"},
    )
    assert not_found.status_code == 404

    # Idempotent spouse re-link + self-link/inactive guardrails
    relink = await client.post(
        f"/api/v1/identities/{sp1_id}/link-spouse",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={"spouse_identity_id": sp2_id, "quarter_no": None},
    )
    assert relink.status_code == 200
    self_link = await client.post(
        f"/api/v1/identities/{sp1_id}/link-spouse",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={"spouse_identity_id": sp1_id},
    )
    assert self_link.status_code == 422

    # Schema-level validation edge branches
    with pytest.raises(ValidationError):
        ContractorInstitutionalEnrollRequest(
            enrollment_module=EnrollmentModule.CONTRACTOR_INSTITUTIONAL,
            category=StationCategory.MES_WORKER,
            full_name="INVALID ANCHOR WORKER",
            parent_contractor_id=uuid4(),
            is_org_anchor_only=True,
            residency_type=ResidencyType.OUTSIDE_CIVIL,
            valid_from=valid_from,
            valid_until=valid_until,
        )
    with pytest.raises(ValidationError):
        IdentityUpdateRequest(full_name="   ")
    with pytest.raises(ValidationError):
        IdentityUpdateRequest(valid_from=valid_from, valid_until=valid_from - timedelta(days=1))
    with pytest.raises(ValidationError):
        IdentityUpdateRequest(custom_metadata={"aadhaar": "123456789012"})
    req_partial = IdentityUpdateRequest(custom_metadata=None, pv_valid_until=None)
    assert req_partial.custom_metadata is None
    with pytest.raises(ValidationError):
        LinkSpouseRequest(spouse_identity_id=uuid4(), quarter_no="  ")
    assert LinkSpouseRequest(spouse_identity_id=uuid4(), quarter_no=None).quarter_no is None

    # Network probe ARP parsing, MAC normalization, & loopback probe unit checks
    assert normalize_mac(None) is None
    assert normalize_mac("00:00:00:00:00:00") is None
    assert normalize_mac("aa-bb-cc-dd-ee-ff") == "AA:BB:CC:DD:EE:FF"
    arp_file = tmp_path / "proc_net_arp"
    arp_file.write_text(
        "IP address       HW type     Flags       HW address            Mask     Device\n"
        "badline\n"
        "192.168.137.201  0x1         0x0         00:00:00:00:00:00     *        eno1\n"
        "192.168.137.202  0x1         0x2         aa:bb:cc:11:22:33     *        eno1\n",
        encoding="utf-8",
    )
    parsed_arp = read_proc_net_arp(arp_path=arp_file)
    assert parsed_arp == {"192.168.137.202": ("AA:BB:CC:11:22:33", "eno1")}
    assert lookup_kernel_arp_mac("not-an-ip", arp_path=arp_file) == (None, None)
    assert lookup_kernel_arp_mac("192.168.137.202", arp_path=arp_file) == (
        "AA:BB:CC:11:22:33",
        "eno1",
    )
    probe_res = await probe_lan_ip_mac("127.0.0.1", arp_path=arp_file)
    assert probe_res.ip_address == "127.0.0.1"

    # DualIdAllocator numeric/prefixed fallback & edge checks
    allocator = DualIdAllocator()
    assert allocator.build_contractor_top_pass_code(org_prefix="MES", code="MES-99") == "MES-99"
    async with infra.session_factory() as session:
        num_prefixed = await allocator.allocate_prefixed_non_serving_code(
            session,
            category=StationCategory.MES_WORKER,
            org_prefix="9",
        )
        assert num_prefixed == "MES9-0001"
        sp2_row = (
            await session.execute(select(IdentityProfile).where(IdentityProfile.id == UUID(sp2_id)))
        ).scalar_one()
        sp2_row.status = IdentityStatus.SUSPENDED
        await session.commit()

    # Inactive spouse link rejected + document 404 translations
    inactive_link = await client.post(
        f"/api/v1/identities/{sp1_id}/link-spouse",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={"spouse_identity_id": sp2_id},
    )
    assert inactive_link.status_code == 422
    assert (
        await client.get(f"/api/v1/identities/{uuid4()}/documents", headers=hdr)
    ).status_code == 404
    assert (
        await client.delete(f"/api/v1/identities/{sp1_id}/documents/{uuid4()}", headers=hdr)
    ).status_code == 404

    # Partial PATCH valid_until < existing valid_from hits service guard -> 422
    partial_bad_date = await client.patch(
        f"/api/v1/identities/{worker['id']}",
        headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
        json={"valid_until": (valid_from - timedelta(days=5)).isoformat()},
    )
    assert partial_bad_date.status_code == 422

    # Audit ledger category, actor, target, search, and time window filters
    now_utc = datetime.now(UTC)
    past_naive = (now_utc - timedelta(hours=1)).replace(tzinfo=None)
    for query_params in (
        {"category": "DEVICES"},
        {"category": "SECURITY_POLICY"},
        {"category": "IDENTITIES"},
        {
            "actor_service_no": "ADMIN",
            "target_type": "identities",
            "search": "IDENTITY_PROFILE_UPDATED",
            "start_time": past_naive.isoformat(),
            "end_time": now_utc.isoformat(),
        },
        {
            "start_time": (now_utc - timedelta(hours=2)).isoformat(),
            "end_time": (now_utc + timedelta(hours=1)).replace(tzinfo=None).isoformat(),
        },
    ):
        ledger_resp = await client.get("/api/v1/audit/ledger", params=query_params, headers=hdr)
        assert ledger_resp.status_code == 200, ledger_resp.text

    # Exercise operator, device, workstation, identity, and auth negative/404 paths
    missing_uuid = "00000000-0000-4000-8000-000000000999"

    ops_resp = await client.get(
        "/api/v1/operators",
        params={"approvers_only": True},
        headers=hdr,
    )
    assert ops_resp.status_code == 200, ops_resp.text
    first_op_id = ops_resp.json()[0]["id"]

    assert (
        await client.get(f"/api/v1/operators/{missing_uuid}/biometrics", headers=hdr)
    ).status_code == 404
    assert (
        await client.delete(f"/api/v1/operators/{missing_uuid}/biometrics", headers=hdr)
    ).status_code == 404
    assert (
        await client.post(
            f"/api/v1/operators/{missing_uuid}/trigger-enroll",
            json={"device_serial": "UNKNOWN-FRT-99"},
            headers=hdr,
        )
    ).status_code == 404
    assert (
        await client.post(
            f"/api/v1/operators/{first_op_id}/trigger-enroll",
            json={"device_serial": "UNKNOWN-FRT-99"},
            headers=hdr,
        )
    ).status_code == 404

    assert (await client.get("/api/v1/devices", headers=hdr)).status_code == 200
    assert (await client.get("/api/v1/devices/pending", headers=hdr)).status_code == 200
    assert (
        await client.post(
            "/api/v1/devices/pending/UNKNOWN-FRT-99/approve",
            json={"display_name": "Missing Gate FRT", "gate_id": "G2_MAIN"},
            headers=hdr,
        )
    ).status_code == 404
    assert (
        await client.patch(
            "/api/v1/devices/UNKNOWN-FRT-99",
            json={"display_name": "Missing Gate FRT"},
            headers=hdr,
        )
    ).status_code == 404
    assert (await client.delete("/api/v1/devices/UNKNOWN-FRT-99", headers=hdr)).status_code == 404

    assert (await client.get("/api/v1/edge-sync/nodes", headers=hdr)).status_code == 200
    assert (
        await client.patch(
            "/api/v1/edge-sync/nodes/UNKNOWN-WKS-99",
            json={"display_name": "Missing Workstation"},
            headers=hdr,
        )
    ).status_code == 404
    assert (
        await client.delete("/api/v1/edge-sync/nodes/UNKNOWN-WKS-99", headers=hdr)
    ).status_code == 404

    assert (await client.get(f"/api/v1/identities/{missing_uuid}", headers=hdr)).status_code == 404
    assert (
        await client.patch(
            f"/api/v1/identities/{missing_uuid}",
            headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
            json={"full_name": "No Matching Person"},
        )
    ).status_code == 404
    assert (
        await client.post(
            f"/api/v1/identities/{missing_uuid}/link-spouse",
            headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
            json={"spouse_identity_id": worker["id"]},
        )
    ).status_code == 404
    assert (
        await client.post(
            f"/api/v1/identities/{worker['id']}/link-spouse",
            headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
            json={"spouse_identity_id": worker["id"]},
        )
    ).status_code == 422
    assert (
        await client.post(
            f"/api/v1/identities/{worker['id']}/link-spouse",
            headers={**hdr, "X-Approver-Biometric-Ticket": await bootstrap_ticket()},
            json={"spouse_identity_id": missing_uuid},
        )
    ).status_code == 404

    bad_login = await client.post(
        "/api/v1/auth/login",
        json={"service_no": "ADMIN-01", "password": "WrongPassword!99"},
    )
    assert bad_login.status_code == 401

    # ADMS quarantine discovery -> dismiss pending -> approve pending -> update -> delete & probe
    q1 = await client.get("/iclock/cdata", params={"SN": "UNAPPROVED-FRT-01"})
    assert q1.status_code in (200, 403)
    pending_list = await client.get("/api/v1/devices/pending", headers=hdr)
    assert pending_list.status_code == 200
    assert any(d["serial_number"] == "UNAPPROVED-FRT-01" for d in pending_list.json())
    dismiss_resp = await client.delete("/api/v1/devices/UNAPPROVED-FRT-01", headers=hdr)
    assert dismiss_resp.status_code == 200
    assert dismiss_resp.json()["removed"] is True

    q2 = await client.get("/iclock/cdata", params={"SN": "UNAPPROVED-FRT-02"})
    assert q2.status_code in (200, 403)
    approve_resp = await client.post(
        "/api/v1/devices/pending/UNAPPROVED-FRT-02/approve",
        json={
            "display_name": "Approved Gate 2 FRT",
            "gate_id": "G2_MAIN",
            "last_known_ip": "192.168.137.202",
            "mac_address": "AA:BB:CC:DD:EE:02",
        },
        headers=hdr,
    )
    assert approve_resp.status_code == 201, approve_resp.text

    patch_dev_resp = await client.patch(
        "/api/v1/devices/UNAPPROVED-FRT-02",
        json={
            "display_name": "Relocated Gate 3 FRT",
            "gate_id": "G3_KADAMPADI",
            "lane_type": "FOUR_WHEELER",
            "dock_state": "GUMTI_DOCKED_SYNC",
            "duplicate_cooldown_sec": 45,
            "last_known_ip": "192.168.137.203",
            "mac_address": "AA:BB:CC:DD:EE:03",
        },
        headers=hdr,
    )
    assert patch_dev_resp.status_code == 200, patch_dev_resp.text
    assert (
        await client.delete("/api/v1/devices/UNAPPROVED-FRT-02", headers=hdr)
    ).status_code == 200

    assert (
        await client.post(
            "/api/v1/devices/probe-mac",
            json={"ip_address": "127.0.0.1"},
            headers=hdr,
        )
    ).status_code == 200
    assert (
        await client.post(
            "/api/v1/edge-sync/nodes/probe-mac",
            json={"ip_address": "127.0.0.1"},
            headers=hdr,
        )
    ).status_code == 200

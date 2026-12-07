"""Tests for offline HMAC QR sticky-slips, sticker rotation, and 1-ticket batch renewal."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import ValidationError

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.device import DeviceRecord
from core_server.models.operator import SystemOperator
from core_server.security.auth_rbac import hash_password
from core_server.security.qr_slip_signer import InvalidQrSlipError, QrSlipSigner
from shared_contracts.enums import (
    DeviceOperationalMode,
    EdgeSyncAction,
    EnrollmentModule,
    IdentityStatus,
    LaneType,
    PoliceVerificationStatus,
    StationCategory,
    SystemRole,
    VerificationMethod,
)
from shared_contracts.schemas import APPROVER_ACTION_PASS, BatchQrRenewRequest

_IST_TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture
async def qr_env(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    """Spin up Core Server with two PASS_AUTHORIZERs, clerk, sentry, and Pass Gate FRT."""
    db_path = tmp_path / "qr_batch_renew.db"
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
        session.add(
            DeviceRecord(
                serial_number="ESSL-SULUR-001",
                mac_address="02:43:53:00:00:01",
                display_name="Pass Gate Counter 1",
                gate_id="PASS_SECTION",
                lane_type=LaneType.PASS_COUNTER,
                operational_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                is_enabled=True,
            )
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
    verify_method: str = VerificationMethod.FACE.value,
) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": "ESSL-SULUR-001",
            "verify_method": verify_method,
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert resp.status_code == 200
    return str(resp.json()["ticket"])


def _tamper_one_byte(token: str, *, index_from_end: int = 3) -> str:
    chars = list(token)
    pos = len(chars) - index_from_end
    chars[pos] = "A" if chars[pos] != "A" else "B"
    return "".join(chars)


async def test_qr_sticky_slip_privacy_tamper_and_rotation(qr_env: httpx.AsyncClient) -> None:
    """Issue QR slip, verify zero-PII payload, reject 1-byte tamper, and rotate version."""
    sharma_hdrs = await _login(qr_env, "28491-F", "Sharma!123")
    feeder_hdrs = await _login(qr_env, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(qr_env, "SENTRY-01", "Sentry!123")

    today_ist = datetime.now(_IST_TZ).date()
    valid_from = (today_ist - timedelta(days=1)).isoformat()
    valid_until = (today_ist + timedelta(days=180)).isoformat()

    enroll_t = await _mint_ticket(qr_env, sharma_hdrs, verify_method=VerificationMethod.FACE.value)
    enroll_resp = await qr_env.post(
        "/api/v1/identities",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": enroll_t},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "33108-A",
            "rank_or_title": "Flt Lt",
            "full_name": "VIKRAM RATHORE",
            "phone": "9876543210",
            "quarter_or_address": "P-22/C",
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert enroll_resp.status_code == 201
    person = enroll_resp.json()

    slip_resp = await qr_env.get(
        f"/api/v1/lifecycle/identities/{person['id']}/qr-slip",
        headers=sentry_hdrs,
    )
    assert slip_resp.status_code == 200
    slip = slip_resp.json()
    assert slip["qr_slip_version"] == 1
    assert slip["device_pin"] == person["device_pin"]
    assert slip["qr_token"].startswith("AFS1.")

    # Privacy invariant: payload contains strictly {i, p, c, v} and zero phone/address
    _, payload_b64, _ = slip["qr_token"].split(".")
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    decoded_payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    assert set(decoded_payload.keys()) == {"i", "p", "c", "v"}
    assert "9876543210" not in slip["qr_token"]
    assert "P-22" not in slip["qr_token"]

    # Resolve via 2D scanner endpoint -> returns full ApprovalLineage & gate_permissions
    resolve_resp = await qr_env.post(
        "/api/v1/lifecycle/qr-slip/resolve",
        headers=feeder_hdrs,
        json={"qr_token": slip["qr_token"]},
    )
    assert resolve_resp.status_code == 200
    resolved = resolve_resp.json()
    assert resolved.get("display_pass_code") == "33108-A"
    assert resolved["approval_lineage"]["created_approval"]["approver_full_name"] == "WG CDR SHARMA"
    assert resolved["gate_permissions"][0]["gate_id"] == "G2_MAIN"

    # Tamper 1 byte in signature and 1 byte in payload -> 400/422 rejection
    sig_part = slip["qr_token"].split(".")[2]
    for bad_token in (
        _tamper_one_byte(slip["qr_token"], index_from_end=2),
        f"{_tamper_one_byte(f'AFS1.{payload_b64}', index_from_end=2)}.{sig_part}",
        f"BAD1.{payload_b64}.{sig_part}",
    ):
        tampered_resp = await qr_env.post(
            "/api/v1/lifecycle/qr-slip/resolve",
            headers=feeder_hdrs,
            json={"qr_token": bad_token},
        )
        assert tampered_resp.status_code in (400, 422)

    # Rotate QR slip -> old token rejected, new token resolves cleanly
    rot_ticket = await _mint_ticket(qr_env, sharma_hdrs)
    rot_resp = await qr_env.post(
        f"/api/v1/lifecycle/identities/{person['id']}/qr-slip/rotate",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": rot_ticket},
    )
    assert rot_resp.status_code == 200
    rotated = rot_resp.json()
    assert rotated["qr_slip_version"] == 2
    assert rotated["qr_token"] != slip["qr_token"]

    old_fail = await qr_env.post(
        "/api/v1/lifecycle/qr-slip/resolve",
        headers=feeder_hdrs,
        json={"qr_token": slip["qr_token"]},
    )
    assert old_fail.status_code in (400, 422)

    new_ok = await qr_env.post(
        "/api/v1/lifecycle/qr-slip/resolve",
        headers=feeder_hdrs,
        json={"qr_token": rotated["qr_token"]},
    )
    assert new_ok.status_code == 200
    assert new_ok.json()["id"] == person["id"]

    # Dormant student without device_pin cannot receive a QR sticky-slip
    stu_ticket = await _mint_ticket(qr_env, sharma_hdrs)
    stu_resp = await qr_env.post(
        "/api/v1/identities",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": stu_ticket},
        json={
            "enrollment_module": EnrollmentModule.SCHOOL_AND_VETERAN.value,
            "category": StationCategory.SCHOOL_GUARDIAN_STUDENT.value,
            "school_code": "KV",
            "student_roll": "2026-991",
            "dormant_student": True,
            "full_name": "ANANYA RATHORE",
            "valid_from": valid_from,
            "valid_until": valid_until,
        },
    )
    assert stu_resp.status_code == 201
    stu_qr_fail = await qr_env.get(
        f"/api/v1/lifecycle/identities/{stu_resp.json()['id']}/qr-slip",
        headers=feeder_hdrs,
    )
    assert stu_qr_fail.status_code == 422


async def test_month_end_sweep_and_one_ticket_batch_contractor_renewal(
    qr_env: httpx.AsyncClient,
) -> None:
    """Sweep 4 workers to SOFT_DELETED, renew atomically under 1 Verma FINGERPRINT ticket."""
    sharma_hdrs = await _login(qr_env, "28491-F", "Sharma!123")
    verma_hdrs = await _login(qr_env, "29104-F", "Verma!123")
    feeder_hdrs = await _login(qr_env, "FEEDER-01", "Feeder!123")

    today_ist = datetime.now(_IST_TZ).date()
    valid_from = (today_ist - timedelta(days=30)).isoformat()
    worker_exp = (today_ist + timedelta(days=5)).isoformat()
    sup_exp = (today_ist + timedelta(days=365)).isoformat()
    sweep_date = (today_ist + timedelta(days=10)).isoformat()
    renew_until = (today_ist + timedelta(days=120)).isoformat()

    sup_t = await _mint_ticket(qr_env, sharma_hdrs, verify_method=VerificationMethod.FACE.value)
    sup_resp = await qr_env.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": sup_t},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-SUP",
            "service_or_emp_no": "104",
            "full_name": "SUPERVISOR SURESH",
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "valid_from": valid_from,
            "valid_until": sup_exp,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert sup_resp.status_code == 201
    sup = sup_resp.json()

    workers: list[dict[str, Any]] = []
    worker_tokens: list[str] = []
    for idx in range(1, 5):
        wt = await _mint_ticket(qr_env, sharma_hdrs, verify_method=VerificationMethod.FACE.value)
        w_resp = await qr_env.post(
            "/api/v1/identities",
            headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": wt},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "parent_contractor_id": sup["id"],
                "full_name": f"LABOURER {idx}",
                "pv_status": PoliceVerificationStatus.VERIFIED.value,
                "valid_from": valid_from,
                "valid_until": worker_exp,
                "gate_permissions": [{"gate_id": "G2_MAIN"}],
            },
        )
        assert w_resp.status_code == 201
        w = w_resp.json()
        workers.append(w)

        slip_resp = await qr_env.get(
            f"/api/v1/lifecycle/identities/{w['id']}/qr-slip",
            headers=feeder_hdrs,
        )
        assert slip_resp.status_code == 200
        worker_tokens.append(slip_resp.json()["qr_token"])

    # Month-end sweep puts .W1..W4 into SOFT_DELETED
    sweep_t = await _mint_ticket(qr_env, sharma_hdrs)
    sweep_resp = await qr_env.post(
        "/api/v1/lifecycle/sweep-expired",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": sweep_t},
        json={"as_of_date": sweep_date},
    )
    assert sweep_resp.status_code == 200
    assert set(sweep_resp.json()["soft_deleted_pass_codes"]) == {
        w["display_pass_code"] for w in workers
    }

    # Renew all 4 in 1 request with ONE Verma FINGERPRINT ticket + duplicate ID deduplication
    batch_t = await _mint_ticket(
        qr_env,
        verma_hdrs,
        verify_method=VerificationMethod.FINGERPRINT.value,
    )
    renew_resp = await qr_env.post(
        "/api/v1/lifecycle/batch-renew",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": batch_t},
        json={
            "qr_tokens": worker_tokens,
            "identity_ids": [workers[0]["id"]],
            "new_valid_until": renew_until,
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "pv_reference_no": "CBE-BATCH-PV-2027",
            "pv_valid_until": renew_until,
        },
    )
    assert renew_resp.status_code == 200, renew_resp.text
    renew_body = renew_resp.json()
    assert renew_body["renewed_count"] == 4
    assert renew_body["renewed_pass_codes"] == [w["display_pass_code"] for w in workers]
    assert renew_body["approver_stamp"]["approver_full_name"] == "SQN LDR VERMA"
    assert renew_body["approver_stamp"]["verify_method"] == VerificationMethod.FINGERPRINT.value
    assert len(renew_body["edge_directives"]) == 4
    assert all(
        d["action"] == EdgeSyncAction.UPSERT_USERINFO.value for d in renew_body["edge_directives"]
    )

    for w in workers:
        detail_resp = await qr_env.get(f"/api/v1/identities/{w['id']}", headers=feeder_hdrs)
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        assert detail["status"] == IdentityStatus.ACTIVE.value
        assert detail["valid_until"] == renew_until
        assert (
            detail["approval_lineage"]["created_approval"]["approver_full_name"] == "WG CDR SHARMA"
        )
        assert detail["approval_lineage"]["created_approval"]["verify_method"] == "FACE"
        assert (
            detail["approval_lineage"]["last_renewal_approval"]["approver_full_name"]
            == "SQN LDR VERMA"
        )
        assert detail["approval_lineage"]["last_renewal_approval"]["verify_method"] == "FINGERPRINT"

    # Atomic rollback test: enroll Sup-2 + worker .W1, suspend Sup-2, attempt mixed batch renew
    sup2_t = await _mint_ticket(qr_env, sharma_hdrs)
    sup2 = (
        await qr_env.post(
            "/api/v1/identities",
            headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": sup2_t},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "org_prefix": "MES-SUP",
                "service_or_emp_no": "200",
                "full_name": "SUPERVISOR TWO",
                "valid_from": valid_from,
                "valid_until": sup_exp,
            },
        )
    ).json()
    sup2_w1_t = await _mint_ticket(qr_env, sharma_hdrs)
    sup2_w1 = (
        await qr_env.post(
            "/api/v1/identities",
            headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": sup2_w1_t},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "parent_contractor_id": sup2["id"],
                "full_name": "BLOCKED WORKER",
                "valid_from": valid_from,
                "valid_until": worker_exp,
            },
        )
    ).json()
    susp_sup2_t = await _mint_ticket(qr_env, sharma_hdrs)
    susp_sup2 = await qr_env.post(
        f"/api/v1/lifecycle/identities/{sup2['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": susp_sup2_t},
        json={"new_status": "SUSPENDED", "reason_note": "Supervisor suspended"},
    )
    assert susp_sup2.status_code == 200

    atomic_fail_t = await _mint_ticket(qr_env, verma_hdrs)
    longer_until = (today_ist + timedelta(days=200)).isoformat()
    atomic_fail = await qr_env.post(
        "/api/v1/lifecycle/batch-renew",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": atomic_fail_t},
        json={
            "qr_tokens": [worker_tokens[0]],
            "identity_ids": [sup2_w1["id"]],
            "new_valid_until": longer_until,
        },
    )
    assert atomic_fail.status_code == 409

    # Worker 1 from first batch was NOT mutated by aborted atomic batch
    w1_resp = await qr_env.get(f"/api/v1/identities/{workers[0]['id']}", headers=feeder_hdrs)
    assert w1_resp.json()["valid_until"] == renew_until

    # Additional batch-renew validation edges: past date (422), >5y span (422), missing id (404),
    # MANUAL_SUSPENSION (409), POSTED_OUT (409), and PV_GRACE_EXPIRED guard + recovery
    for bad_date in (
        (today_ist - timedelta(days=1)).isoformat(),
        (today_ist + timedelta(days=1900)).isoformat(),
    ):
        bt = await _mint_ticket(qr_env, verma_hdrs)
        bad_dt_resp = await qr_env.post(
            "/api/v1/lifecycle/batch-renew",
            headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": bt},
            json={"identity_ids": [sup["id"]], "new_valid_until": bad_date},
        )
        assert bad_dt_resp.status_code == 422

    miss_bt = await _mint_ticket(qr_env, verma_hdrs)
    miss_resp = await qr_env.post(
        "/api/v1/lifecycle/batch-renew",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": miss_bt},
        json={"identity_ids": [str(uuid4())], "new_valid_until": renew_until},
    )
    assert miss_resp.status_code == 404

    # Manually suspend worker 4 -> batch-renew blocked with 409; mark sup2 POSTED_OUT -> 409
    susp_w4_t = await _mint_ticket(qr_env, sharma_hdrs)
    await qr_env.post(
        f"/api/v1/lifecycle/identities/{workers[3]['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": susp_w4_t},
        json={"new_status": "SUSPENDED", "reason_note": "Manual blacklist"},
    )
    man_bt = await _mint_ticket(qr_env, verma_hdrs)
    man_resp = await qr_env.post(
        "/api/v1/lifecycle/batch-renew",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": man_bt},
        json={"identity_ids": [workers[3]["id"]], "new_valid_until": renew_until},
    )
    assert man_resp.status_code == 409

    po_t = await _mint_ticket(qr_env, sharma_hdrs)
    await qr_env.post(
        f"/api/v1/lifecycle/identities/{sup2['id']}/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": po_t},
        json={"new_status": "POSTED_OUT", "reason_note": "Contractor exited"},
    )
    po_bt = await _mint_ticket(qr_env, verma_hdrs)
    po_resp = await qr_env.post(
        "/api/v1/lifecycle/batch-renew",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": po_bt},
        json={"identity_ids": [sup2["id"]], "new_valid_until": renew_until},
    )
    assert po_resp.status_code == 409

    # PV_GRACE_EXPIRED worker requires updated PV on batch-renew
    pv_wt = await _mint_ticket(qr_env, sharma_hdrs)
    pv_worker = (
        await qr_env.post(
            "/api/v1/identities",
            headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": pv_wt},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "parent_contractor_id": sup["id"],
                "full_name": "PV GRACE LABOURER",
                "pv_status": PoliceVerificationStatus.PROVISIONAL_ONLINE.value,
                "pv_valid_until": worker_exp,
                "valid_from": valid_from,
                "valid_until": sup_exp,
                "gate_permissions": [{"gate_id": "G2_MAIN"}],
            },
        )
    ).json()
    pv_sweep_t = await _mint_ticket(qr_env, sharma_hdrs)
    await qr_env.post(
        "/api/v1/lifecycle/sweep-expired",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": pv_sweep_t},
        json={"as_of_date": sweep_date},
    )
    pv_fail_bt = await _mint_ticket(qr_env, verma_hdrs)
    pv_fail = await qr_env.post(
        "/api/v1/lifecycle/batch-renew",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": pv_fail_bt},
        json={"identity_ids": [pv_worker["id"]], "new_valid_until": renew_until},
    )
    assert pv_fail.status_code == 422

    pv_ok_bt = await _mint_ticket(qr_env, verma_hdrs)
    pv_ok = await qr_env.post(
        "/api/v1/lifecycle/batch-renew",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": pv_ok_bt},
        json={
            "identity_ids": [pv_worker["id"]],
            "new_valid_until": renew_until,
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "pv_reference_no": "PV-CLEAR-77",
        },
    )
    assert pv_ok.status_code == 200
    assert pv_ok.json()["renewed_count"] == 1

    # Verify audit hash chain stays unbroken
    chain = await qr_env.get("/api/v1/audit/verify-chain", headers=sharma_hdrs)
    assert chain.status_code == 200
    assert chain.json()["valid"] is True


def test_qr_signer_and_batch_request_validation_edges() -> None:
    """Verify QrSlipSigner error guards and BatchQrRenewRequest 1..100 boundary checks."""
    with pytest.raises(ValueError, match="at least 32"):
        QrSlipSigner("short-key")

    signer = QrSlipSigner("afs-sulur-unit-test-signing-key-0001")
    uid = uuid4()
    expected_code = "28491-F"
    token = signer.sign_slip(
        identity_id=uid,
        device_pin=100001,
        display_pass_code=expected_code,
        qr_slip_version=1,
    )
    claims = signer.verify_token(token, expected_version=1, expected_identity_id=uid)
    assert claims.device_pin == 100001

    with pytest.raises(InvalidQrSlipError, match="version mismatch"):
        signer.verify_token(token, expected_version=2)

    with pytest.raises(InvalidQrSlipError, match="identity mismatch"):
        signer.verify_token(token, expected_identity_id=uuid4())

    with pytest.raises(InvalidQrSlipError, match="Empty QR"):
        signer.verify_token("AFS1..sig")

    with pytest.raises(InvalidQrSlipError, match="base64url"):
        signer.verify_token("AFS1.not*valid*b64.sig")

    # Signed non-JSON payload & unexpected schema keys & invalid UUID
    raw_bad_json = b"not-json"
    bad_json_b64 = base64.urlsafe_b64encode(raw_bad_json).decode("ascii").rstrip("=")
    bad_json_sig = signer._compute_mac_b64(raw_bad_json)
    with pytest.raises(InvalidQrSlipError, match="Corrupted QR"):
        signer.verify_token(f"AFS1.{bad_json_b64}.{bad_json_sig}")

    raw_bad_keys = json.dumps({"i": str(uid), "p": 100001}).encode("utf-8")
    bad_keys_b64 = base64.urlsafe_b64encode(raw_bad_keys).decode("ascii").rstrip("=")
    bad_keys_sig = signer._compute_mac_b64(raw_bad_keys)
    with pytest.raises(InvalidQrSlipError, match="Unexpected QR"):
        signer.verify_token(f"AFS1.{bad_keys_b64}.{bad_keys_sig}")

    raw_bad_uuid = json.dumps({"i": "bad-uuid", "p": 100001, "c": "X", "v": 1}).encode("utf-8")
    bad_uuid_b64 = base64.urlsafe_b64encode(raw_bad_uuid).decode("ascii").rstrip("=")
    bad_uuid_sig = signer._compute_mac_b64(raw_bad_uuid)
    with pytest.raises(InvalidQrSlipError, match="Invalid UUID"):
        signer.verify_token(f"AFS1.{bad_uuid_b64}.{bad_uuid_sig}")

    with pytest.raises(ValueError, match="positive integer"):
        signer.sign_slip(
            identity_id=uid,
            device_pin=0,
            display_pass_code=expected_code,
            qr_slip_version=1,
        )

    with pytest.raises(ValueError, match=">= 1"):
        signer.sign_slip(
            identity_id=uid,
            device_pin=100001,
            display_pass_code=expected_code,
            qr_slip_version=0,
        )

    blank_code = "   "
    with pytest.raises(ValueError, match="blank"):
        signer.sign_slip(
            identity_id=uid,
            device_pin=100001,
            display_pass_code=blank_code,
            qr_slip_version=1,
        )

    with pytest.raises(ValidationError):
        BatchQrRenewRequest(
            qr_tokens=[],
            identity_ids=[],
            new_valid_until=datetime.now(_IST_TZ).date(),
        )

    with pytest.raises(ValidationError):
        BatchQrRenewRequest(
            identity_ids=[uuid4() for _ in range(101)],
            new_valid_until=datetime.now(_IST_TZ).date(),
        )

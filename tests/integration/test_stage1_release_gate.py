"""Stage 1 (v0.3.0) full end-to-end station release gate integration test."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import zlib
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.biometric import BiometricCredential
from core_server.models.identity import IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.vehicle import VehicleRecord
from shared_contracts.enums import (
    BiometricCredentialKind,
    BreathalyzerResult,
    ComplianceAlertTier,
    DeviceOperationalMode,
    EdgeSyncAction,
    EnrollmentModule,
    IdentityStatus,
    LaneType,
    PoliceVerificationStatus,
    PresenceState,
    PunchDecision,
    ResidencyType,
    RfidCardColorBatch,
    SecurityZone,
    SponsorType,
    StationCategory,
    StatusTransitionReason,
    SystemRole,
    VehicleCategory,
    VehicleStatus,
    VerificationMethod,
)
from shared_contracts.schemas import APPROVER_ACTION_PASS

_IST_TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture
async def stage1_client(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager]]:
    """Boot complete Stage 1 Core Server over a single cohesive SQLite DB session."""
    db_path = tmp_path / "stage1_release_gate.db"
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
                    service_no="AUTH-PASS-01",
                    rank="Sqn Ldr",
                    full_name="A. KRISHNAN",
                    role=SystemRole.PASS_AUTHORIZER,
                    password_hash=fast_password_hasher("Authorizer!123"),
                    can_approve_passes=True,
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
                    full_name="MAIN GATE SENTRY",
                    role=SystemRole.GATE_SENTRY,
                    password_hash=fast_password_hasher("Sentry!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
            ]
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://stage1.local") as client:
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


async def _mint_pass_ticket(
    client: httpx.AsyncClient,
    approver_hdrs: dict[str, str],
    device_serial: str = "ESSL-SULUR-001",
) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=approver_hdrs,
        json={
            "device_serial": device_serial,
            "verify_method": VerificationMethod.FACE.value,
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["ticket"])


async def test_stage1_release_gate_end_to_end(
    stage1_client: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify full Stage 1 (v0.3.0) across devices, 360 ID, bio vault, QR, RFID, BA, ANPR."""
    client, infra = stage1_client
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    auth_hdrs = await _login(client, "AUTH-PASS-01", "Authorizer!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")

    # 1. Register Pass Gate (PASS_GATE_ENROLL_IN) & Main Gate (BIDIRECTIONAL_GATE) + seed 200 RFID
    for dev in (
        {
            "serial_number": "ESSL-SULUR-001",
            "mac_address": "02:43:53:00:00:01",
            "display_name": "Pass Gate Counter 1",
            "gate_id": "PASS_SECTION",
            "lane_type": LaneType.PASS_COUNTER.value,
            "operational_mode": DeviceOperationalMode.PASS_GATE_ENROLL_IN.value,
            "last_known_ip": "10.43.10.1",
        },
        {
            "serial_number": "ESSL-SULUR-003",
            "mac_address": "02:43:53:00:00:03",
            "display_name": "Main Gate - Car Lane 1",
            "gate_id": "G2_MAIN",
            "lane_type": LaneType.FOUR_WHEELER.value,
            "operational_mode": DeviceOperationalMode.BIDIRECTIONAL_GATE.value,
            "last_known_ip": "10.43.10.3",
        },
    ):
        r_dev = await client.post("/api/v1/devices", headers=admin_hdrs, json=dev)
        assert r_dev.status_code == 201, r_dev.text

    r_seed = await client.post("/api/v1/visitors/rfid-cards/seed", headers=admin_hdrs)
    assert r_seed.status_code == 200
    assert r_seed.json()["total_cards"] == 200
    assert r_seed.json()["newly_seeded_count"] == 200

    today_ist = datetime.now(_IST_TZ).date()
    valid_from = (today_ist - timedelta(days=5)).isoformat()
    valid_until = (today_ist + timedelta(days=365)).isoformat()

    async def enroll_id(actor_hdrs: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
        ticket = await _mint_pass_ticket(client, auth_hdrs)
        resp = await client.post(
            "/api/v1/identities",
            headers={**actor_hdrs, "X-Approver-Biometric-Ticket": ticket},
            json=payload,
        )
        assert resp.status_code == 201, resp.text
        data: dict[str, Any] = resp.json()
        return data

    # 2. Enroll 28491-F, 31042-K, .F1, co-sponsored .S1, MES-SUP-104 + .W1, and 28491-F.C1
    off_sharma = await enroll_id(
        auth_hdrs,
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
            "gate_permissions": [{"gate_id": "G2_MAIN"}, {"gate_id": "G5_TECH"}],
        },
    )
    off_karthik = await enroll_id(
        auth_hdrs,
        {
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "31042-K",
            "rank_or_title": "Sqn Ldr",
            "full_name": "SQN LDR KARTHIK",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "P-14/C",
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    spouse_f1 = await enroll_id(
        feeder_hdrs,
        {
            "enrollment_module": EnrollmentModule.DEPENDENT_FAMILY.value,
            "sponsor_identity_id": off_sharma["id"],
            "sponsor_type": SponsorType.AF_PERSONNEL.value,
            "relationship_label": "SPOUSE",
            "quarter_no": "P-10/A",
            "full_name": "ANITA SHARMA",
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    servant_s1 = await enroll_id(
        feeder_hdrs,
        {
            "enrollment_module": EnrollmentModule.DOMESTIC_AND_GUEST.value,
            "category": StationCategory.DOMESTIC_SERVANT.value,
            "sponsors": [
                {
                    "sponsor_identity_id": off_sharma["id"],
                    "sponsor_type": SponsorType.AF_PERSONNEL.value,
                    "relationship_label": "HOUSEKEEPING",
                    "quarter_no": "P-10/A",
                    "is_primary_sponsor": True,
                },
                {
                    "sponsor_identity_id": off_karthik["id"],
                    "sponsor_type": SponsorType.AF_PERSONNEL.value,
                    "relationship_label": "HOUSEKEEPING",
                    "quarter_no": "P-14/C",
                },
            ],
            "full_name": "LAKSHMI DEVI",
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "pv_reference_no": "PV-SULUR-001",
            "pv_valid_until": valid_until,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    sup_104 = await enroll_id(
        auth_hdrs,
        {
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-SUP",
            "service_or_emp_no": "104",
            "full_name": "SUPERVISOR RAMESH",
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    worker_w1 = await enroll_id(
        feeder_hdrs,
        {
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "parent_contractor_id": sup_104["id"],
            "full_name": "RAVI KUMAR",
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}, {"gate_id": "G5_TECH"}],
        },
    )
    expected_worker_code = f"{sup_104['display_pass_code']}.W1"
    assert worker_w1["display_pass_code"] == expected_worker_code
    assert worker_w1["presence_state"] == PresenceState.INSIDE.value

    w1_tx = await client.get(
        "/api/v1/audit/transactions",
        headers=admin_hdrs,
        params={"identity_id": worker_w1["id"]},
    )
    assert w1_tx.status_code == 200
    assert any(tx["decision"] == PunchDecision.ACCEPTED_IN.value for tx in w1_tx.json())

    # Enroll Vehicle 28491-F.C1 (TN38BZ4512)
    t_veh = await _mint_pass_ticket(client, auth_hdrs)
    r_veh = await client.post(
        "/api/v1/vehicles",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_veh},
        json={
            "owner_identity_id": off_sharma["id"],
            "plate_number": "TN-38-BZ-4512",
            "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
            "make_model": "Honda City",
            "color": "White",
            "station_permit_no": "AFS-PERM-28491",
            "rc_number": "RC-TN38-BZ-4512",
            "rc_expiry": (today_ist + timedelta(days=365)).isoformat(),
            "dl_number": "DL-TN38-28491",
            "dl_holder_name": "WG CDR SHARMA",
            "dl_expiry": (today_ist + timedelta(days=365)).isoformat(),
            "insurance_policy_no": "INS-28491",
            "insurance_provider": "NIACL",
            "insurance_expiry": (today_ist + timedelta(days=180)).isoformat(),
            "puc_number": "PUC-28491",
            "puc_expiry": (today_ist + timedelta(days=180)).isoformat(),
            "permit_valid_from": valid_from,
            "permit_valid_until": valid_until,
        },
    )
    assert r_veh.status_code == 201, r_veh.text
    vehicle_c1 = r_veh.json()
    expected_c1_code = f"{off_sharma['display_pass_code']}.C1"
    assert vehicle_c1["vehicle_pass_code"] == expected_c1_code
    assert vehicle_c1["plate_number_normalized"] == "TN38BZ4512"

    # 3. Upload encrypted VISIBLE_FACE_BIODATA + BIOPHOTO for 28491-F and verify <2MB ADMS batching
    biodata_raw = b"ZAM70_FACE_TEMPLATE_BYTES_" * 20
    biophoto_raw = b"\xff\xd8\xff\xe0" + (b"FACEPHOTO" * 20_000)
    for cred_kind, raw_bytes in (
        (BiometricCredentialKind.VISIBLE_FACE_BIODATA, biodata_raw),
        (BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO, biophoto_raw),
    ):
        t_bio = await _mint_pass_ticket(client, auth_hdrs)
        r_bio = await client.post(
            f"/api/v1/biometrics/identities/{off_sharma['id']}/credentials",
            headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_bio},
            json={
                "credential_kind": cred_kind.value,
                "slot_no": 0,
                "template_b64": base64.b64encode(raw_bytes).decode("ascii"),
                "captured_by_device_serial": "ESSL-SULUR-001",
            },
        )
        assert r_bio.status_code == 200, r_bio.text

    async with infra.session_factory() as session:
        bio_rows = (
            (
                await session.execute(
                    select(BiometricCredential).where(
                        BiometricCredential.identity_id == UUID(off_sharma["id"])
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(bio_rows) == 2
        assert all(row.template_encrypted.startswith("v1:") for row in bio_rows)

    r_batches = await client.get(
        f"/api/v1/biometrics/identities/{off_sharma['id']}/adms-sync-batches",
        headers=auth_hdrs,
        params={"max_batch_bytes": 2_000_000},
    )
    assert r_batches.status_code == 200, r_batches.text
    batch_data = r_batches.json()
    assert batch_data["total_commands"] == 2
    assert all(len("\n".join(b).encode("utf-8")) <= 2_000_000 for b in batch_data["batches"])

    # 4. Scan TN38BZ4512 on Main Gate ANPR (GREEN -> INSIDE) + 3s rear dedup
    t_anpr = datetime.now(_IST_TZ).replace(microsecond=0)
    r_anpr_in = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={
            "raw_plate_text": "TN 38 BZ 4512",
            "gate_id": "G2_MAIN",
            "camera_id": "CAM_MAIN_FRONT",
            "ocr_confidence": 0.99,
            "scanned_at": t_anpr.isoformat(),
        },
    )
    assert r_anpr_in.status_code == 200, r_anpr_in.text
    assert r_anpr_in.json()["alert_tier"] == ComplianceAlertTier.GREEN.value
    assert r_anpr_in.json()["movement_decision"] == PunchDecision.ACCEPTED_IN.value
    assert r_anpr_in.json()["resulting_presence"] == PresenceState.INSIDE.value

    r_anpr_rear = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={
            "raw_plate_text": "TN-38-BZ-4512",
            "gate_id": "G2_MAIN",
            "camera_id": "CAM_MAIN_REAR",
            "ocr_confidence": 0.97,
            "scanned_at": (t_anpr + timedelta(seconds=3)).isoformat(),
        },
    )
    assert r_anpr_rear.status_code == 200
    assert r_anpr_rear.json()["movement_decision"] == PunchDecision.DUPLICATE_IGNORED.value
    assert r_anpr_rear.json()["resulting_presence"] == PresenceState.INSIDE.value

    # Onboard Technical Area Visitor via RAM-only offline QR with Escort 28491-F + RFID #170
    synthetic_aadhaar = "234567891357"
    qr_xml = (
        f'<PrintLetterBarcodeData uid="{synthetic_aadhaar}" name="Vikram Natarajan" '
        'gender="M" yob="1990" vtc="Peelamedu" dist="Coimbatore" state="Tamil Nadu"/>'
    )
    qr_b64 = base64.b64encode(zlib.compress(qr_xml.encode("utf-8"))).decode("ascii")
    t_vis = await _mint_pass_ticket(client, auth_hdrs)
    r_vis = await client.post(
        "/api/v1/visitors/passes",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_vis},
        json={
            "offline_qr_payload": qr_b64,
            "visitor_phone": "9876543210",
            "assigned_zone": SecurityZone.TECHNICAL_RED.value,
            "granular_subzones": ["COE", "COM"],
            "host_identity_id": off_sharma["id"],
            "host_quarter_or_unit": "43 WING TECH",
            "escort_identity_id": off_sharma["id"],
            "rfid_card_number": 170,
            "purpose_of_visit": "Avionics Calibration",
            "checked_in_gate_id": "G2_MAIN",
        },
    )
    assert r_vis.status_code == 201, r_vis.text
    vis_body = r_vis.json()
    assert vis_body["id_redaction_status"] == "[Aadhaar Redacted]"
    assert vis_body["rfid_card_color_batch"] == RfidCardColorBatch.RED_TECHNICAL.value
    assert vis_body["escort_display_pass_code"] == off_sharma["display_pass_code"]
    raw_vis_json = json.dumps(vis_body)
    raw_vis_no_uuids = re.sub(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        "",
        raw_vis_json,
        flags=re.IGNORECASE,
    )
    assert synthetic_aadhaar not in raw_vis_no_uuids
    assert synthetic_aadhaar[-4:] not in raw_vis_no_uuids
    assert hashlib.sha256(synthetic_aadhaar.encode("utf-8")).hexdigest() not in raw_vis_no_uuids

    # Log failing Breathalyzer (BA Check) on MES-SUP-104.W1 -> SUSPENDED
    r_ba = await client.post(
        "/api/v1/visitors/ba-checks",
        headers=sentry_hdrs,
        json={
            "gate_id": "G5_TECH",
            "analyzer_serial_no": "DRAGER-7510-S1",
            "subject_identity_id": worker_w1["id"],
            "bac_mg_per_100ml": 35.0,
            "result": BreathalyzerResult.FAIL_POSITIVE_BAC.value,
            "notes": "Positive BA at Technical Gate",
        },
    )
    assert r_ba.status_code == 201, r_ba.text
    assert r_ba.json()["auto_suspended_access"] is True
    assert r_ba.json()["subject_new_status"] == IdentityStatus.SUSPENDED.value
    assert r_ba.json()["subject_status_reason"] == StatusTransitionReason.FAILED_BA_CHECK.value
    assert any(
        d["action"] == EdgeSyncAction.DELETE_USERINFO.value for d in r_ba.json()["edge_directives"]
    )

    # 5. Post out 28491-F -> .F1 & .C1 lock out (TN38BZ4512 evaluates RED!), .S1 stays ACTIVE
    t_post_out = await _mint_pass_ticket(client, auth_hdrs)
    r_post_out = await client.post(
        f"/api/v1/lifecycle/identities/{off_sharma['id']}/status",
        headers={**auth_hdrs, "X-Approver-Biometric-Ticket": t_post_out},
        json={
            "new_status": IdentityStatus.POSTED_OUT.value,
            "reason_note": "Transferred to AFS Jodhpur",
        },
    )
    assert r_post_out.status_code == 200, r_post_out.text
    assert servant_s1["display_pass_code"] in r_post_out.json()["spared_multi_sponsor_servants"]

    f1_detail = (
        await client.get(f"/api/v1/identities/{spouse_f1['id']}", headers=auth_hdrs)
    ).json()
    assert f1_detail["status"] == IdentityStatus.SUSPENDED.value

    s1_detail = (
        await client.get(f"/api/v1/identities/{servant_s1['id']}", headers=auth_hdrs)
    ).json()
    assert s1_detail["status"] == IdentityStatus.ACTIVE.value

    c1_detail = (await client.get(f"/api/v1/vehicles/{vehicle_c1['id']}", headers=auth_hdrs)).json()
    assert c1_detail["status"] == VehicleStatus.SUSPENDED.value
    assert c1_detail["status_reason"] == "OWNER_POSTED_OUT:28491-F"
    assert c1_detail["compliance_report"]["alert_tier"] == ComplianceAlertTier.RED.value

    r_anpr_red = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=sentry_hdrs,
        json={
            "raw_plate_text": "TN38BZ4512",
            "gate_id": "G2_MAIN",
            "camera_id": "CAM_MAIN_FRONT",
            "scanned_at": (t_anpr + timedelta(seconds=120)).isoformat(),
        },
    )
    assert r_anpr_red.status_code == 200
    assert r_anpr_red.json()["alert_tier"] == ComplianceAlertTier.RED.value
    assert r_anpr_red.json()["sentry_halt_required"] is True
    assert r_anpr_red.json()["movement_decision"] == PunchDecision.DENIED_SUSPENDED.value
    assert r_anpr_red.json()["resulting_presence"] == PresenceState.INSIDE.value

    async with infra.session_factory() as session:
        c1_row = (
            await session.execute(
                select(VehicleRecord).where(VehicleRecord.id == UUID(vehicle_c1["id"]))
            )
        ).scalar_one()
        w1_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(worker_w1["id"]))
            )
        ).scalar_one()
        assert c1_row.status is VehicleStatus.SUSPENDED
        assert w1_row.status is IdentityStatus.SUSPENDED

    # 6. Verify SHA-256 forensic audit-chain integrity across all Stage 1 transactions
    verify_resp = await client.get("/api/v1/audit/verify-chain", headers=admin_hdrs)
    assert verify_resp.status_code == 200
    verify_body = verify_resp.json()
    assert verify_body["valid"] is True
    assert verify_body["corrupted_seq_no"] is None
    assert verify_body["checked_count"] > 15
    assert verify_body["latest_entry_hash"] is not None

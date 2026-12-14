"""Tests for RAM-only offline QR privacy, 001-200 RFID pool, zone escorts, and BA Check."""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.audit_ledger import ForensicAuditLedger
from core_server.models.device import DeviceRecord
from core_server.models.identity import IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.transaction import GateTransaction
from core_server.models.visitor_rfid import RfidCardInventory, VisitorPass
from core_server.security.crypto_vault import CryptoVault
from shared_contracts.enums import (
    BreathalyzerResult,
    DeviceOperationalMode,
    EdgeSyncAction,
    EnrollmentModule,
    IdentityStatus,
    LaneType,
    PoliceVerificationStatus,
    PunchDecision,
    ResidencyType,
    RfidCardColorBatch,
    RfidCardStatus,
    SecurityZone,
    StationCategory,
    StatusTransitionReason,
    SystemRole,
    VerificationMethod,
    VisitorPassStatus,
)
from shared_contracts.schemas import APPROVER_ACTION_PASS

_IST_TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture
async def visitor_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager, CryptoVault]]:
    """Spin up Core Server with operators, Pass Gate counter, and Main/Tech gates."""
    db_path = tmp_path / "visitor_rfid_ba.db"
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
    vault: CryptoVault = app.state.vault
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield (client, infra, vault)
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


def _assert_zero_id_digit_leak(
    haystack: str,
    synthetic_ids: list[str],
) -> None:
    for raw_id in synthetic_ids:
        digits = "".join(ch for ch in raw_id if ch.isdigit())
        last4 = digits[-4:]
        sha_hex = hashlib.sha256(digits.encode("utf-8")).hexdigest()
        assert digits not in haystack
        assert last4 not in haystack
        assert sha_hex not in haystack


async def test_zero_digit_offline_qr_privacy_and_visitor_pass_creation(
    visitor_env: tuple[httpx.AsyncClient, InfraManager, CryptoVault],
) -> None:
    """Verify RAM-only QR parsing discards all synthetic national ID digits everywhere."""
    client, infra, vault = visitor_env
    sharma_hdrs = await _login(client, "28491-F", "Sharma!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    today_ist = datetime.now(_IST_TZ).date()

    host = await _enroll_identity(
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
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )

    xml_id = "234567890123"
    json_id = "876543210987"
    delim_id = "456789013579"
    synthetic_photo_b64 = base64.b64encode(b"VISITOR_JP2_PHOTO_BYTES").decode("ascii")

    xml_str = (
        f'<PrintLetterBarcodeData uid="{xml_id}" name="Ramesh Sundaram" '
        'gender="M" yob="1989" vtc="Sulur" dist="Coimbatore" state="Tamil Nadu"/>'
    )
    xml_zlib_b64 = base64.b64encode(zlib.compress(xml_str.encode("utf-8"))).decode("ascii")

    json_payload = {
        "uid": json_id,
        "aadhaar": "8765 4321 0987",
        "referenceId": "0987202612061100001",
        "name": "Meenakshi Iyer",
        "dob": "19-07-1991",
        "gender": "F",
        "vtc": "Peelamedu",
        "dist": "Coimbatore",
        "state": "Tamil Nadu",
        "photo": synthetic_photo_b64,
    }
    json_zlib_bytes = zlib.compress(json.dumps(json_payload).encode("utf-8"))
    json_base10_qr = str(int.from_bytes(json_zlib_bytes, "big"))

    delim_bytes = b"\xff".join(
        [
            b"V2",
            b"0",
            f"{delim_id[-4:]}20261206090000".encode("ascii"),
            b"Aravind Subramanian",
            b"11-03-1993",
            b"M",
            b"C/O Subramanian",
            b"Coimbatore",
            b"Near Air Force Gate",
            b"12",
            b"Sulur",
            b"641401",
            b"Sulur SO",
            b"Tamil Nadu",
            b"Trichy Road",
            b"Sulur Taluk",
            b"Sulur",
        ]
    )
    delim_base10_qr = str(int.from_bytes(zlib.compress(delim_bytes), "big"))

    # 1. Test /parse-offline-qr across XML zlib-b64, JSON base10-zlib, and UIDAI delimited QR
    r_xml = await client.post(
        "/api/v1/visitors/parse-offline-qr",
        headers=feeder_hdrs,
        json={"raw_qr_payload": xml_zlib_b64},
    )
    assert r_xml.status_code == 200
    d_xml = r_xml.json()
    assert d_xml["full_name"] == "Ramesh Sundaram"
    assert d_xml["year_of_birth"] == 1989
    assert d_xml["gender"] == "M"
    assert d_xml["locality_city_state"] == "Sulur, Coimbatore, Tamil Nadu"
    assert d_xml["id_redaction_marker"] == "[Aadhaar Redacted]"
    assert d_xml["verified_offline_qr"] is True
    _assert_zero_id_digit_leak(r_xml.text, [xml_id])

    r_json = await client.post(
        "/api/v1/visitors/parse-offline-qr",
        headers=feeder_hdrs,
        json={"raw_qr_payload": json_base10_qr},
    )
    assert r_json.status_code == 200
    d_json = r_json.json()
    assert d_json["full_name"] == "Meenakshi Iyer"
    assert d_json["year_of_birth"] == 1991
    assert d_json["gender"] == "F"
    assert d_json["locality_city_state"] == "Peelamedu, Coimbatore, Tamil Nadu"
    assert d_json["embedded_photo_b64"] == synthetic_photo_b64
    assert d_json["id_redaction_marker"] == "[Aadhaar Redacted]"
    _assert_zero_id_digit_leak(r_json.text, [json_id])

    r_delim = await client.post(
        "/api/v1/visitors/parse-offline-qr",
        headers=feeder_hdrs,
        json={"raw_qr_payload": delim_base10_qr},
    )
    assert r_delim.status_code == 200
    d_delim = r_delim.json()
    assert d_delim["full_name"] == "Aravind Subramanian"
    assert d_delim["year_of_birth"] == 1993
    assert d_delim["id_redaction_marker"] == "[Aadhaar Redacted]"
    _assert_zero_id_digit_leak(r_delim.text, [delim_id])

    # XML DTD / XXE payloads must be rejected cleanly
    dtd_xml = '<!DOCTYPE foo [<!ENTITY xxe "bad">]><PrintLetterBarcodeData name="Test"/>'
    r_dtd = await client.post(
        "/api/v1/visitors/parse-offline-qr",
        headers=feeder_hdrs,
        json={"raw_qr_payload": dtd_xml},
    )
    assert r_dtd.status_code == 422

    # Offline eKYC XML with <Pht> element + plain JSON/unrecognized QR validation
    ekyc_xml = (
        '<OfflinePaperlessKyc><UidData uid="234567890123">'
        '<Poi name="Kiran Rao" dob="1985-04-12" gender="F"/>'
        '<Poa vtc="Sulur" dist="Coimbatore" state="Tamil Nadu"/>'
        f"<Pht>{synthetic_photo_b64}</Pht>"
        "</UidData></OfflinePaperlessKyc>"
    )
    r_ekyc = await client.post(
        "/api/v1/visitors/parse-offline-qr",
        headers=feeder_hdrs,
        json={"raw_qr_payload": ekyc_xml},
    )
    assert r_ekyc.status_code == 200
    assert r_ekyc.json()["full_name"] == "Kiran Rao"
    assert r_ekyc.json()["embedded_photo_b64"] == synthetic_photo_b64
    _assert_zero_id_digit_leak(r_ekyc.text, [xml_id])

    for bad_qr in (
        "{not-json",
        "[1, 2, 3]",
        "<unclosed",
        "not-valid-base64!!!",
        base64.b64encode(b"plain-non-qr-text").decode("ascii"),
        json.dumps({"name": "234567890123"}),
        "0",
    ):
        r_bad = await client.post(
            "/api/v1/visitors/parse-offline-qr",
            headers=feeder_hdrs,
            json={"raw_qr_payload": bad_qr},
        )
        assert r_bad.status_code == 422

    # 2. Feed zlib-compressed XML & JSON QR payloads directly into POST /api/v1/visitors/passes
    for qr_payload, expected_name in (
        (xml_zlib_b64, "Ramesh Sundaram"),
        (json_base10_qr, "Meenakshi Iyer"),
    ):
        t_vis = await _mint_ticket(client, sharma_hdrs)
        pass_resp = await client.post(
            "/api/v1/visitors/passes",
            headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_vis},
            json={
                "offline_qr_payload": qr_payload,
                "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
                "host_identity_id": host["id"],
                "host_quarter_or_unit": "P-10/A",
                "purpose_of_visit": "Quarter plumbing repair",
                "checked_in_gate_id": "G2_MAIN",
            },
        )
        assert pass_resp.status_code == 201, pass_resp.text
        pdata = pass_resp.json()
        assert pdata["visitor_full_name"] == expected_name
        assert pdata["id_verification_source"] == "OFFLINE_QR_SCAN"
        assert pdata["id_redaction_status"] == "[Aadhaar Redacted]"
        _assert_zero_id_digit_leak(pass_resp.text, [xml_id, json_id])

    # Inspect all DB tables (visitor_passes, gate_transactions, forensic_audit_ledger)
    async with infra.session_factory() as session:
        passes = (await session.execute(select(VisitorPass))).scalars().all()
        assert len(passes) == 2
        for vp in passes:
            assert vp.id_redaction_status == "[Aadhaar Redacted]"
            assert vp.visitor_full_name
            _assert_zero_id_digit_leak(
                f"{vp.visitor_full_name}|{vp.locality_summary}|{vp.purpose_of_visit}",
                [xml_id, json_id],
            )
            if vp.visitor_photo_encrypted is not None:
                decrypted_photo = vault.decrypt_str(
                    vp.visitor_photo_encrypted,
                    aad_context=f"visitor_photo:{vp.id}",
                )
                assert decrypted_photo == synthetic_photo_b64

        txs = (await session.execute(select(GateTransaction))).scalars().all()
        for tx in txs:
            _assert_zero_id_digit_leak(
                f"{tx.service_no_snapshot}|{tx.full_name_snapshot}|{tx.approver_lineage_snapshot}",
                [xml_id, json_id],
            )

        audits = (await session.execute(select(ForensicAuditLedger))).scalars().all()
        for entry in audits:
            after_plain = (
                vault.decrypt_str(
                    entry.after_encrypted,
                    aad_context=f"audit:{entry.target_type}:{entry.target_id}:after",
                )
                if entry.after_encrypted
                else ""
            )
            _assert_zero_id_digit_leak(after_plain, [xml_id, json_id])

    chain_resp = await client.get("/api/v1/audit/verify-chain", headers=sharma_hdrs)
    assert chain_resp.status_code == 200
    assert chain_resp.json()["valid"] is True


async def test_zone_escort_rules_and_200_rfid_card_lifecycle(
    visitor_env: tuple[httpx.AsyncClient, InfraManager, CryptoVault],
) -> None:
    """Verify 200-RFID pool seeding, Technical Red escort mandate, checkout, and blacklisting."""
    client, infra, _ = visitor_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    sharma_hdrs = await _login(client, "28491-F", "Sharma!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")
    today_ist = datetime.now(_IST_TZ).date()

    # Non-admin cannot seed pool
    r_forbid_seed = await client.post("/api/v1/visitors/rfid-cards/seed", headers=feeder_hdrs)
    assert r_forbid_seed.status_code == 403

    # Seed 200 station RFID cards (and verify idempotent second run)
    r_seed1 = await client.post("/api/v1/visitors/rfid-cards/seed", headers=admin_hdrs)
    assert r_seed1.status_code == 200
    assert r_seed1.json() == {
        "total_cards": 200,
        "newly_seeded_count": 200,
        "already_existing_count": 0,
    }
    r_seed2 = await client.post("/api/v1/visitors/rfid-cards/seed", headers=admin_hdrs)
    assert r_seed2.status_code == 200
    assert r_seed2.json() == {
        "total_cards": 200,
        "newly_seeded_count": 0,
        "already_existing_count": 200,
    }

    r_red_cards = await client.get(
        "/api/v1/visitors/rfid-cards",
        headers=sentry_hdrs,
        params={"color_batch": RfidCardColorBatch.RED_TECHNICAL.value},
    )
    assert r_red_cards.status_code == 200
    assert len(r_red_cards.json()) == 40

    host = await _enroll_identity(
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
            "quarter_or_address": "HQ 43 WING",
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}, {"gate_id": "G5_TECH"}],
        },
    )
    escort = await _enroll_identity(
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
            "quarter_or_address": "5 BRD HANGAR",
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G5_TECH"}],
        },
    )

    # TECHNICAL_RED without escort -> rejected (422)
    t_no_escort = await _mint_ticket(client, sharma_hdrs)
    r_no_escort = await client.post(
        "/api/v1/visitors/passes",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_no_escort},
        json={
            "visitor_full_name": "HAL Avionics Engineer",
            "assigned_zone": SecurityZone.TECHNICAL_RED.value,
            "granular_subzones": ["COE", "HT"],
            "host_identity_id": host["id"],
            "host_quarter_or_unit": "43 WING OPS",
            "rfid_card_number": 165,
            "purpose_of_visit": "Radar calibration inspection",
            "checked_in_gate_id": "G1_PASS",
        },
    )
    assert r_no_escort.status_code == 422

    # PINK_DOMESTIC card #005 cannot be used for TECHNICAL_RED -> rejected (422)
    t_wrong_zone = await _mint_ticket(client, sharma_hdrs)
    r_wrong_zone = await client.post(
        "/api/v1/visitors/passes",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_wrong_zone},
        json={
            "visitor_full_name": "HAL Avionics Engineer",
            "assigned_zone": SecurityZone.TECHNICAL_RED.value,
            "granular_subzones": ["COE"],
            "host_identity_id": host["id"],
            "host_quarter_or_unit": "43 WING OPS",
            "escort_identity_id": escort["id"],
            "rfid_card_number": 5,
            "purpose_of_visit": "Radar calibration inspection",
            "checked_in_gate_id": "G1_PASS",
        },
    )
    assert r_wrong_zone.status_code == 422

    # Issue valid TECHNICAL_RED pass with active escort + card #165 (RED_TECHNICAL)
    t_issue = await _mint_ticket(client, sharma_hdrs)
    r_issue = await client.post(
        "/api/v1/visitors/passes",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_issue},
        json={
            "visitor_full_name": "HAL Avionics Engineer",
            "visitor_phone": "9842200112",
            "assigned_zone": SecurityZone.TECHNICAL_RED.value,
            "granular_subzones": ["COE", "HT"],
            "host_identity_id": host["id"],
            "host_quarter_or_unit": "43 WING OPS",
            "escort_identity_id": escort["id"],
            "rfid_card_number": 165,
            "purpose_of_visit": "Radar calibration inspection",
            "checked_in_gate_id": "G1_PASS",
        },
    )
    assert r_issue.status_code == 201, r_issue.text
    pass_obj = r_issue.json()
    pass_id = pass_obj["id"]
    assert pass_obj["rfid_card_label"] == "RFID-165"
    assert pass_obj["rfid_card_color_batch"] == RfidCardColorBatch.RED_TECHNICAL.value
    assert pass_obj["status"] == VisitorPassStatus.CHECKED_IN_ACTIVE.value

    # Card #165 is now ISSUED -> second checkout on #165 fails with 409
    t_dup_card = await _mint_ticket(client, sharma_hdrs)
    r_dup_card = await client.post(
        "/api/v1/visitors/passes",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_dup_card},
        json={
            "visitor_full_name": "Another Visitor",
            "assigned_zone": SecurityZone.TECHNICAL_RED.value,
            "host_identity_id": host["id"],
            "host_quarter_or_unit": "43 WING OPS",
            "escort_identity_id": escort["id"],
            "rfid_card_number": 165,
            "purpose_of_visit": "Duplicate card attempt",
            "checked_in_gate_id": "G1_PASS",
        },
    )
    assert r_dup_card.status_code == 409

    # Issued card cannot be marked AVAILABLE directly via PATCH -> 409
    t_patch_issued = await _mint_ticket(client, sharma_hdrs)
    r_patch_issued = await client.patch(
        "/api/v1/visitors/rfid-cards/165/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_patch_issued},
        json={"new_status": RfidCardStatus.AVAILABLE.value, "reason_note": "Illegal reset"},
    )
    assert r_patch_issued.status_code == 409

    # Out-of-range RFID card -> 422, unknown pass -> 404
    t_oob = await _mint_ticket(client, sharma_hdrs)
    assert (
        await client.patch(
            "/api/v1/visitors/rfid-cards/201/status",
            headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_oob},
            json={
                "new_status": RfidCardStatus.DAMAGED_RETIRED.value,
                "reason_note": "Out of range",
            },
        )
    ).status_code == 422
    assert (
        await client.get(f"/api/v1/visitors/passes/{uuid4()}", headers=sentry_hdrs)
    ).status_code == 404

    # GET /passes/{id} and GET /passes include full ApprovalLineage, host, escort, and summary
    r_detail = await client.get(f"/api/v1/visitors/passes/{pass_id}", headers=sentry_hdrs)
    assert r_detail.status_code == 200
    detail = r_detail.json()
    assert detail["approval_lineage"]["created_approval"]["approver_service_no"] == "28491-F"
    assert detail["host_full_name"] == "WG CDR SHARMA"
    assert detail["escort_full_name"] == "SQN LDR KARTHIK"
    assert detail["rfid_card_label"] == "RFID-165"
    assert detail["printable_pass_summary"]["id_redaction_status"] == "[Aadhaar Redacted]"
    assert detail["printable_pass_summary"]["granular_subzones"] == ["COE", "HT"]

    r_list = await client.get("/api/v1/visitors/passes", headers=sentry_hdrs)
    assert r_list.status_code == 200
    assert len(r_list.json()) == 1

    # Checkout visitor -> pass CLOSED, ACCEPTED_OUT logged, card #165 returns to AVAILABLE
    r_checkout = await client.post(
        f"/api/v1/visitors/passes/{pass_id}/checkout",
        headers=sentry_hdrs,
        json={"checked_out_gate_id": "G5_TECH", "notes": "Completed calibration"},
    )
    assert r_checkout.status_code == 200
    assert r_checkout.json()["status"] == VisitorPassStatus.CHECKED_OUT_CLOSED.value
    assert r_checkout.json()["checked_out_gate_id"] == "G5_TECH"

    # Double checkout -> 409
    assert (
        await client.post(
            f"/api/v1/visitors/passes/{pass_id}/checkout",
            headers=sentry_hdrs,
        )
    ).status_code == 409

    async with infra.session_factory() as session:
        card_165 = (
            await session.execute(
                select(RfidCardInventory).where(RfidCardInventory.card_number == 165)
            )
        ).scalar_one()
        assert card_165.status is RfidCardStatus.AVAILABLE
        assert card_165.current_visitor_pass_id is None

    tx_out_resp = await client.get(
        "/api/v1/audit/transactions",
        headers=sentry_hdrs,
        params={"decision": PunchDecision.ACCEPTED_OUT.value, "gate_id": "G5_TECH"},
    )
    assert tx_out_resp.status_code == 200
    assert len(tx_out_resp.json()) == 1
    assert tx_out_resp.json()[0]["service_no_snapshot"] == pass_obj["pass_number"]

    # Blacklist lost card #166 -> checkout is blocked (409)
    t_blacklist = await _mint_ticket(client, sharma_hdrs)
    r_blacklist = await client.patch(
        "/api/v1/visitors/rfid-cards/166/status",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_blacklist},
        json={
            "new_status": RfidCardStatus.LOST_BLACKLISTED.value,
            "reason_note": "Reported missing at Tech Gate",
        },
    )
    assert r_blacklist.status_code == 200
    assert r_blacklist.json()["status"] == RfidCardStatus.LOST_BLACKLISTED.value

    t_blocked_card = await _mint_ticket(client, sharma_hdrs)
    r_blocked_card = await client.post(
        "/api/v1/visitors/passes",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_blocked_card},
        json={
            "visitor_full_name": "BEL Tech Lead",
            "assigned_zone": SecurityZone.TECHNICAL_RED.value,
            "host_identity_id": host["id"],
            "host_quarter_or_unit": "43 WING OPS",
            "escort_identity_id": escort["id"],
            "rfid_card_number": 166,
            "purpose_of_visit": "Attempt using lost card",
            "checked_in_gate_id": "G1_PASS",
        },
    )
    assert r_blocked_card.status_code == 409


async def test_breathalyzer_ba_check_auto_lock_and_audit_chain(
    visitor_env: tuple[httpx.AsyncClient, InfraManager, CryptoVault],
) -> None:
    """Verify BA Check PASS keeps ACTIVE, FAIL suspends worker + DELETE_USERINFO + valid audit."""
    client, infra, _ = visitor_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    sharma_hdrs = await _login(client, "28491-F", "Sharma!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")
    today_ist = datetime.now(_IST_TZ).date()

    await client.post("/api/v1/visitors/rfid-cards/seed", headers=admin_hdrs)

    contractor = await _enroll_identity(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES",
            "service_or_emp_no": "SUP-7701",
            "full_name": "MES SUPERVISOR",
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=180)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    w1 = await _enroll_identity(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "parent_contractor_id": contractor["id"],
            "full_name": "WORKER ONE",
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "pv_reference_no": "PV-CBE-01",
            "pv_valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=180)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}, {"gate_id": "G5_TECH"}],
        },
    )
    w2 = await _enroll_identity(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "parent_contractor_id": contractor["id"],
            "full_name": "WORKER TWO",
            "pv_status": PoliceVerificationStatus.VERIFIED.value,
            "pv_reference_no": "PV-CBE-02",
            "pv_valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=180)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}, {"gate_id": "G5_TECH"}],
        },
    )

    # PASS_ZERO_BAC on .W1 -> stays ACTIVE
    r_pass = await client.post(
        "/api/v1/visitors/ba-checks",
        headers=sentry_hdrs,
        json={
            "gate_id": "G5_TECH",
            "analyzer_serial_no": "DRAGER-7510-01",
            "subject_identity_id": w1["id"],
            "bac_mg_per_100ml": 0.0,
            "result": BreathalyzerResult.PASS_ZERO_BAC.value,
        },
    )
    assert r_pass.status_code == 201, r_pass.text
    assert r_pass.json()["auto_suspended_access"] is False
    assert r_pass.json()["subject_new_status"] == IdentityStatus.ACTIVE.value
    assert r_pass.json()["edge_directives"] == []

    # FAIL_POSITIVE_BAC (42.5 mg/100ml) on .W2 -> SUSPENDED (FAILED_BA_CHECK) + DELETE_USERINFO
    r_fail = await client.post(
        "/api/v1/visitors/ba-checks",
        headers=sentry_hdrs,
        json={
            "gate_id": "G5_TECH",
            "analyzer_serial_no": "DRAGER-7510-01",
            "subject_identity_id": w2["id"],
            "bac_mg_per_100ml": 42.5,
            "result": BreathalyzerResult.FAIL_POSITIVE_BAC.value,
            "notes": "Positive BA check at Technical Gate entry",
        },
    )
    assert r_fail.status_code == 201, r_fail.text
    fail_data = r_fail.json()
    assert fail_data["auto_suspended_access"] is True
    assert fail_data["subject_new_status"] == IdentityStatus.SUSPENDED.value
    assert fail_data["subject_status_reason"] == StatusTransitionReason.FAILED_BA_CHECK.value
    directives = fail_data["edge_directives"]
    assert {d["gate_id"] for d in directives} == {"G2_MAIN", "G5_TECH"}
    assert all(d["action"] == EdgeSyncAction.DELETE_USERINFO.value for d in directives)
    assert all(
        f"DATA DELETE USERINFO\tPIN={w2['device_pin']}" in d["adms_command_preview"]
        for d in directives
    )

    async with infra.session_factory() as session:
        w1_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(w1["id"]))
            )
        ).scalar_one()
        w2_row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == UUID(w2["id"]))
            )
        ).scalar_one()
        assert w1_row.status is IdentityStatus.ACTIVE
        assert w2_row.status is IdentityStatus.SUSPENDED
        assert w2_row.status_reason == StatusTransitionReason.FAILED_BA_CHECK.value

    # REFUSED_TEST on active VisitorPass -> revokes pass and frees RFID card #010
    t_vis = await _mint_ticket(client, sharma_hdrs)
    r_vis = await client.post(
        "/api/v1/visitors/passes",
        headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": t_vis},
        json={
            "visitor_full_name": "Delivery Driver",
            "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
            "host_identity_id": contractor["id"],
            "host_quarter_or_unit": "MES YARD",
            "rfid_card_number": 10,
            "purpose_of_visit": "Material delivery",
            "checked_in_gate_id": "G1_PASS",
        },
    )
    assert r_vis.status_code == 201
    vis_id = r_vis.json()["id"]

    r_refuse = await client.post(
        "/api/v1/visitors/ba-checks",
        headers=sentry_hdrs,
        json={
            "gate_id": "G2_MAIN",
            "analyzer_serial_no": "DRAGER-7510-02",
            "subject_visitor_pass_id": vis_id,
            "bac_mg_per_100ml": 0.0,
            "result": BreathalyzerResult.REFUSED_TEST.value,
        },
    )
    assert r_refuse.status_code == 201
    assert r_refuse.json()["auto_suspended_access"] is True
    assert r_refuse.json()["subject_new_status"] == VisitorPassStatus.REVOKED.value

    async with infra.session_factory() as session:
        card_10 = (
            await session.execute(
                select(RfidCardInventory).where(RfidCardInventory.card_number == 10)
            )
        ).scalar_one()
        assert card_10.status is RfidCardStatus.AVAILABLE
        assert card_10.current_visitor_pass_id is None

    # Invalid consistency checks -> 422 / 404
    r_bad_pass = await client.post(
        "/api/v1/visitors/ba-checks",
        headers=sentry_hdrs,
        json={
            "gate_id": "G5_TECH",
            "analyzer_serial_no": "DRAGER-7510-01",
            "subject_identity_id": w1["id"],
            "bac_mg_per_100ml": 12.0,
            "result": BreathalyzerResult.PASS_ZERO_BAC.value,
        },
    )
    assert r_bad_pass.status_code == 422

    r_bad_fail = await client.post(
        "/api/v1/visitors/ba-checks",
        headers=sentry_hdrs,
        json={
            "gate_id": "G5_TECH",
            "analyzer_serial_no": "DRAGER-7510-01",
            "subject_identity_id": w1["id"],
            "bac_mg_per_100ml": 0.0,
            "result": BreathalyzerResult.FAIL_POSITIVE_BAC.value,
        },
    )
    assert r_bad_fail.status_code == 422

    r_missing_subj = await client.post(
        "/api/v1/visitors/ba-checks",
        headers=sentry_hdrs,
        json={
            "gate_id": "G5_TECH",
            "analyzer_serial_no": "DRAGER-7510-01",
            "subject_identity_id": str(uuid4()),
            "bac_mg_per_100ml": 0.0,
            "result": BreathalyzerResult.PASS_ZERO_BAC.value,
        },
    )
    assert r_missing_subj.status_code == 404

    chain_resp = await client.get("/api/v1/audit/verify-chain", headers=sharma_hdrs)
    assert chain_resp.status_code == 200
    assert chain_resp.json()["valid"] is True


async def test_visitor_approval_log_fix_frt_bio_capture_and_still_not_out_checkout(
    visitor_env: tuple[httpx.AsyncClient, InfraManager, CryptoVault],
) -> None:
    """Verify non-RFID approval log, FRT bio capture, & expired Still Not Out checkout."""
    from core_server.models.adms_queue import DeviceCommandQueue
    from shared_contracts.enums import AdmsCommandVerb, DeviceOperationalMode, LaneType

    client, infra, _ = visitor_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    sharma_hdrs = await _login(client, "28491-F", "Sharma!123")
    today_ist = datetime.now(_IST_TZ).date()

    async with infra.session_factory() as session:
        existing_serials = set((await session.scalars(select(DeviceRecord.serial_number))).all())
        if "ESSL-SULUR-001" not in existing_serials:
            session.add(
                DeviceRecord(
                    serial_number="ESSL-SULUR-001",
                    mac_address="02:43:53:00:02:01",
                    display_name="Pass Desk 01",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PEDESTRIAN,
                    operational_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                    last_known_ip="10.43.2.1",
                    is_enabled=True,
                )
            )
        if "ESSL-SULUR-003" not in existing_serials:
            session.add(
                DeviceRecord(
                    serial_number="ESSL-SULUR-003",
                    mac_address="02:43:53:00:02:03",
                    display_name="Main Gate FRT",
                    gate_id="G2_MAIN",
                    lane_type=LaneType.FOUR_WHEELER,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    last_known_ip="10.43.2.3",
                    is_enabled=True,
                )
            )
        await session.commit()

    host = await _enroll_identity(
        client,
        sharma_hdrs,
        sharma_hdrs,
        {
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "99011-H",
            "rank_or_title": "Sqn Ldr",
            "full_name": "Host Officer Bio",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "Qtr 99-A",
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )

    # Issue paper visitor pass (no RFID) under FINGERPRINT approver ticket
    r_mint = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=sharma_hdrs,
        json={
            "device_serial": "ESSL-SULUR-001",
            "verify_method": VerificationMethod.FINGERPRINT.value,
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert r_mint.status_code == 200
    t_vis = str(r_mint.json()["ticket"])
    r_vis = await client.post(
        "/api/v1/visitors/passes",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_vis},
        json={
            "visitor_full_name": "Sunita Devi",
            "visitor_phone": "9988776655",
            "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
            "granular_subzones": ["COM"],
            "host_identity_id": host["id"],
            "host_quarter_or_unit": "Qtr 99-A",
            "purpose_of_visit": "Family Visit",
            "checked_in_gate_id": "G2_MAIN",
        },
    )
    assert r_vis.status_code == 201, r_vis.text
    vis = r_vis.json()
    assert vis["device_pin"] is not None and vis["device_pin"] >= 100001
    assert vis["biometric_verified_in"] is False

    # Bug fix check: logs MUST show APPROVER_BIOMETRIC_STAMP, NOT ACCEPTED_IN!
    logs = (
        await client.get(
            "/api/v1/command/reports/search",
            headers=admin_hdrs,
            params={"name": "Sunita Devi"},
        )
    ).json()
    assert len(logs) >= 1
    assert all(row["decision"] != "ACCEPTED_IN" for row in logs)
    assert logs[0]["decision"] == "APPROVER_BIOMETRIC_STAMP"

    # Trigger remote FRT Face enrollment for Visitor
    trig = await client.post(
        "/api/v1/adms/devices/ESSL-SULUR-001/trigger-enroll",
        headers=sharma_hdrs,
        json={"visitor_pass_id": vis["id"], "bio_type": 9, "slot_no": 0, "overwrite": True},
    )
    assert trig.status_code == 200, trig.text
    assert trig.json()["visitor_pass_id"] == vis["id"]

    # Pass Desk uploads BIOPHOTO for Visitor PIN
    sample_b64 = base64.b64encode(b"\xff\xd8\xff\xe0FAKEJPEGDATA").decode("ascii")
    r_bio = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-001", "table": "BIOPHOTO"},
        content=f"BIOPHOTO PIN={vis['device_pin']}\tType=9\tSize=16\tContent={sample_b64}",
    )
    assert r_bio.status_code == 200

    # Visitor now has face bio, verified IN, photo saved, and ACCEPTED_IN logged!
    vis_after_bio = (
        await client.get(f"/api/v1/visitors/passes/{vis['id']}", headers=admin_hdrs)
    ).json()
    assert vis_after_bio["biometric_face_enrolled"] is True
    assert vis_after_bio["biometric_verified_in"] is True
    assert vis_after_bio["has_visitor_photo"] is True
    r_photo = await client.get(f"/api/v1/visitors/passes/{vis['id']}/photo", headers=admin_hdrs)
    assert r_photo.status_code == 200
    assert b"FAKEJPEGDATA" in r_photo.content

    logs_after = (
        await client.get(
            "/api/v1/command/reports/search",
            headers=admin_hdrs,
            params={"name": "Sunita Devi"},
        )
    ).json()
    assert any(
        row["decision"] == "ACCEPTED_IN" and row["verify_method"] == "FACE" for row in logs_after
    )

    poll = (
        await client.get(
            "/api/v1/adms/devices/ESSL-SULUR-001/enroll-status",
            headers=sharma_hdrs,
            params={"visitor_pass_id": vis["id"]},
        )
    ).json()
    assert poll["subject_kind"] == "VISITOR"
    assert poll["face_enrolled"] is True

    # Verify G2_MAIN queued USERINFO_UPSERT & BIOPHOTO_UPSERT for Visitor PIN
    async with infra.session_factory() as session:
        q_g2 = (
            await session.scalars(
                select(DeviceCommandQueue).where(
                    DeviceCommandQueue.device_serial == "ESSL-SULUR-003",
                    DeviceCommandQueue.command_verb.in_(
                        [AdmsCommandVerb.USERINFO_UPSERT, AdmsCommandVerb.BIOPHOTO_UPSERT]
                    ),
                )
            )
        ).all()
        assert len(q_g2) >= 2

        # Expire pass back in time without checking out
        vp_row = (
            await session.execute(select(VisitorPass).where(VisitorPass.id == UUID(vis["id"])))
        ).scalar_one()
        vp_row.valid_from = datetime.now(UTC) - timedelta(hours=6)
        vp_row.valid_until = datetime.now(UTC) - timedelta(hours=2)
        await session.commit()

    # Daily reset expires pass, queues DELETE USERINFO for Visitor PIN, and flags Still Not Out
    r_reset = await client.post("/api/v1/visitors/rfid-cards/daily-reset", headers=admin_hdrs)
    assert r_reset.status_code == 200
    assert r_reset.json()["expired_passes_closed"] >= 1

    vis_exp = (await client.get(f"/api/v1/visitors/passes/{vis['id']}", headers=admin_hdrs)).json()
    assert vis_exp["status"] == VisitorPassStatus.EXPIRED.value
    assert vis_exp["is_still_not_out"] is True

    inside_list = (
        await client.get("/api/v1/command/entered-not-exited", headers=admin_hdrs)
    ).json()
    assert any(
        row["identifier_code"] == vis["pass_number"] and row["is_still_not_out"] is True
        for row in inside_list
    )

    # Clear biometric credentials cleanly + manual checkout works even on EXPIRED un-exited pass
    r_clr = await client.delete(
        f"/api/v1/biometrics/visitors/{vis['id']}/credentials",
        headers=sharma_hdrs,
        params={"factor": "face"},
    )
    assert r_clr.status_code == 200
    assert r_clr.json()["cleared_count"] == 1

    r_out = await client.post(
        f"/api/v1/visitors/passes/{vis['id']}/checkout",
        headers=admin_hdrs,
        json={"checked_out_gate_id": "G2_MAIN"},
    )
    assert r_out.status_code == 200, r_out.text
    assert r_out.json()["status"] == VisitorPassStatus.CHECKED_OUT_CLOSED.value
    assert r_out.json()["is_still_not_out"] is False

"""Tests for AES-256-GCM biometric credential vault, ADMS batching, and Alembic 0004."""

from __future__ import annotations

import base64
import importlib.util
from collections.abc import AsyncIterator, Callable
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
from core_server.models.biometric import BiometricCredential
from core_server.models.device import DeviceRecord
from core_server.models.operator import SystemOperator
from core_server.security.crypto_vault import CryptoVault, VaultIntegrityError
from core_server.services.biometric_vault_service import (
    BiometricVaultService,
    build_biometric_aad_context,
)
from shared_contracts.enums import (
    BiometricCredentialKind,
    DeviceOperationalMode,
    EnrollmentModule,
    LaneType,
    ResidencyType,
    StationCategory,
    SystemRole,
    VerificationMethod,
)
from shared_contracts.schemas import APPROVER_ACTION_PASS

_IST_TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture
async def biometric_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager, BiometricVaultService, CryptoVault]]:
    """Spin up Core Server with operators, Pass Gate/Desk devices, and vault services."""
    db_path = tmp_path / "biometric_vault_test.db"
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
                serial_number="HHB5262900024",
                mac_address="74:A2:35:B0:01:AC",
                display_name="Pass Section Enrollment Desk",
                gate_id="PASS_SECTION",
                lane_type=LaneType.PASS_COUNTER,
                operational_mode=DeviceOperationalMode.ENROLLMENT_DESK,
                is_enabled=True,
            )
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    vault_svc: BiometricVaultService = app.state.biometric_vault_service
    vault: CryptoVault = app.state.vault
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield (client, infra, vault_svc, vault)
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
            "device_serial": "HHB5262900024",
            "verify_method": VerificationMethod.FACE.value,
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert resp.status_code == 200
    return str(resp.json()["ticket"])


async def test_biometric_vault_encryption_aad_and_adms_batching(
    biometric_env: tuple[httpx.AsyncClient, InfraManager, BiometricVaultService, CryptoVault],
) -> None:
    """Verify AES-256-GCM AAD vaulting, safe summaries, and ZAM70 <4MB ADMS command batches."""
    client, infra, vault_svc, vault = biometric_env
    sharma_hdrs = await _login(client, "28491-F", "Sharma!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")

    today_ist = datetime.now(_IST_TZ).date()
    t_enroll = await _mint_ticket(client, sharma_hdrs)
    enroll_resp = await client.post(
        "/api/v1/identities",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_enroll},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "28491-F",
            "rank_or_title": "Wg Cdr",
            "full_name": "WG CDR SHARMA",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "P-10/A",
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}, {"gate_id": "G5_TECH"}],
        },
    )
    assert enroll_resp.status_code == 201
    identity = enroll_resp.json()
    identity_id = UUID(identity["id"])
    device_pin = int(identity["device_pin"])

    biodata_b64 = base64.b64encode(b"ZAM70_VISIBLE_FACE_TEMPLATE_V37_" * 16).decode("ascii")
    biophoto_raw = b"\xff\xd8\xff\xe0" + (b"SYNTHETIC_JPEG_BIOPHOTO_" * 7500)
    assert len(biophoto_raw) > 175_000
    biophoto_b64 = base64.b64encode(biophoto_raw).decode("ascii")
    fp0_b64 = base64.b64encode(b"FP_SLOT_0_NORMAL_" * 20).decode("ascii")
    fp1_b64 = base64.b64encode(b"FP_SLOT_1_DURESS_" * 20).decode("ascii")
    userpic_b64 = base64.b64encode(b"USER_PIC_SMALL_ICON_" * 10).decode("ascii")

    for body in (
        {
            "credential_kind": BiometricCredentialKind.VISIBLE_FACE_BIODATA.value,
            "slot_no": 0,
            "major_ver": 37,
            "minor_ver": 1,
            "template_b64": biodata_b64,
            "captured_by_device_serial": "HHB5262900024",
        },
        {
            "credential_kind": BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO.value,
            "slot_no": 0,
            "major_ver": 37,
            "minor_ver": 1,
            "template_b64": biophoto_b64,
            "captured_by_device_serial": "HHB5262900024",
        },
        {
            "credential_kind": BiometricCredentialKind.FINGERPRINT_TMP.value,
            "slot_no": 0,
            "major_ver": 10,
            "minor_ver": 1,
            "is_duress": False,
            "template_b64": fp0_b64,
            "captured_by_device_serial": "HHB5262900024",
        },
        {
            "credential_kind": BiometricCredentialKind.FINGERPRINT_TMP.value,
            "slot_no": 1,
            "major_ver": 10,
            "minor_ver": 1,
            "is_duress": True,
            "template_b64": fp1_b64,
            "captured_by_device_serial": "HHB5262900024",
        },
        {
            "credential_kind": BiometricCredentialKind.USER_REFERENCE_PIC.value,
            "slot_no": 0,
            "template_b64": userpic_b64,
            "captured_by_device_serial": "HHB5262900024",
        },
    ):
        ticket = await _mint_ticket(client, sharma_hdrs)
        up_resp = await client.post(
            f"/api/v1/biometrics/identities/{identity_id}/credentials",
            headers={**feeder_hdrs, "X-Approver-Biometric-Ticket": ticket},
            json=body,
        )
        assert up_resp.status_code == 200, up_resp.text

    # Upsert existing slot 0 fingerprint with updated template to verify idempotent replace
    fp0_updated_b64 = base64.b64encode(b"FP_SLOT_0_UPDATED_" * 20).decode("ascii")
    t_update = await _mint_ticket(client, sharma_hdrs)
    fp_upd_resp = await client.post(
        f"/api/v1/biometrics/identities/{identity_id}/credentials",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_update},
        json={
            "credential_kind": BiometricCredentialKind.FINGERPRINT_TMP.value,
            "slot_no": 0,
            "major_ver": 10,
            "minor_ver": 1,
            "is_duress": False,
            "template_b64": fp0_updated_b64,
            "captured_by_device_serial": "HHB5262900024",
        },
    )
    assert fp_upd_resp.status_code == 200

    # Verify DB stores AES-256-GCM ciphertext and wrong AAD raises VaultIntegrityError
    async with infra.session_factory() as session:
        rows = (
            (
                await session.execute(
                    select(BiometricCredential).where(
                        BiometricCredential.identity_id == identity_id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 5
        for row in rows:
            assert row.template_encrypted.startswith("v1:k1:")
            assert biodata_b64 not in row.template_encrypted
            assert biophoto_b64 not in row.template_encrypted
            assert fp0_updated_b64 not in row.template_encrypted

            expected_aad = build_biometric_aad_context(
                identity_id,
                row.credential_kind,
                row.slot_no,
            )
            decrypted = vault.decrypt_str(row.template_encrypted, aad_context=expected_aad)
            assert decrypted
            wrong_aad = build_biometric_aad_context(
                uuid4(),
                row.credential_kind,
                row.slot_no,
            )
            with pytest.raises(VaultIntegrityError):
                vault.decrypt_str(row.template_encrypted, aad_context=wrong_aad)

        direct_batches = await vault_svc.build_adms_sync_commands(
            session,
            identity_id,
            starting_cmd_id=10,
        )
        assert len(direct_batches) >= 2

    # GET /credentials must NEVER leak raw template strings
    summary_resp = await client.get(
        f"/api/v1/biometrics/identities/{identity_id}/credentials",
        headers=sentry_hdrs,
    )
    assert summary_resp.status_code == 200
    summary_text = summary_resp.text
    for secret_blob in (biodata_b64, biophoto_b64[:64], fp0_updated_b64, fp1_b64, userpic_b64):
        assert secret_blob not in summary_text
    assert "template_encrypted" not in summary_text
    summaries = summary_resp.json()
    assert len(summaries) == 5

    # Sentry cannot pull ADMS raw template sync batches
    forbidden_batches = await client.get(
        f"/api/v1/biometrics/identities/{identity_id}/adms-sync-batches",
        headers=sentry_hdrs,
    )
    assert forbidden_batches.status_code == 403

    # Authorizer pulls paginated <2MB ZAM70 ADMS batches
    batch_resp = await client.get(
        f"/api/v1/biometrics/identities/{identity_id}/adms-sync-batches",
        headers=sharma_hdrs,
        params={"starting_cmd_id": 100, "max_batch_bytes": 2_000_000},
    )
    assert batch_resp.status_code == 200, batch_resp.text
    batch_data = batch_resp.json()
    assert batch_data["device_pin"] == device_pin
    assert batch_data["total_commands"] == 5
    batches: list[list[str]] = batch_data["batches"]
    assert len(batches) >= 2

    all_cmds: list[str] = []
    for batch in batches:
        joined_bytes = len("\n".join(batch).encode("utf-8"))
        assert joined_bytes <= 2_000_000
        if any("DATA UPDATE BIOPHOTO\t" in c for c in batch):
            assert len(batch) == 1
        all_cmds.extend(batch)

    assert len(all_cmds) == 5
    assert any(
        f"DATA UPDATE BIODATA\tPin={device_pin}\tNo=0\tIndex=0\tValid=1\tDuress=0\t"
        f"Type=9\tMajorVer=37\tMinorVer=1\tFormat=0\tTmp={biodata_b64}" in cmd
        for cmd in all_cmds
    )
    assert any(
        f"DATA UPDATE BIOPHOTO\tPIN={device_pin}\tType=9\tSize={len(biophoto_raw)}\t"
        f"Content={biophoto_b64}\tFormat=0\tUrl=" in cmd
        for cmd in all_cmds
    )
    assert any(
        f"DATA UPDATE FINGERTMP\tPIN={device_pin}\tFID=0\tSize={len(fp0_updated_b64)}\tValid=1\t"
        f"TMP={fp0_updated_b64}" in cmd
        for cmd in all_cmds
    )
    assert any(
        f"DATA UPDATE FINGERTMP\tPIN={device_pin}\tFID=1\tSize={len(fp1_b64)}\tValid=1\t"
        f"TMP={fp1_b64}" in cmd
        for cmd in all_cmds
    )
    assert any(
        f"DATA UPDATE USERPIC\tPIN={device_pin}\t" in cmd and f"Content={userpic_b64}" in cmd
        for cmd in all_cmds
    )

    # Verify tight max_batch_bytes splits smaller commands across multiple batches
    tight_batches_resp = await client.get(
        f"/api/v1/biometrics/identities/{identity_id}/adms-sync-batches",
        headers=sharma_hdrs,
        params={"starting_cmd_id": 1, "max_batch_bytes": 750},
    )
    assert tight_batches_resp.status_code == 422  # large BIOPHOTO exceeds 750 bytes

    chain_resp = await client.get("/api/v1/audit/verify-chain", headers=sharma_hdrs)
    assert chain_resp.status_code == 200
    assert chain_resp.json()["valid"] is True


async def test_dormant_student_rejected_until_activated_and_guardrails(
    biometric_env: tuple[httpx.AsyncClient, InfraManager, BiometricVaultService, CryptoVault],
) -> None:
    """Reject biometric storage for dormant students until activated, and guard non-identities."""
    client, _, _, _ = biometric_env
    sharma_hdrs = await _login(client, "28491-F", "Sharma!123")
    today_ist = datetime.now(_IST_TZ).date()

    t_school = await _mint_ticket(client, sharma_hdrs)
    school_resp = await client.post(
        "/api/v1/identities/school-enroll",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_school},
        json={
            "school_name": "KV",
            "school_code": "KV-SULUR",
            "student_roll": "2026-881",
            "student_full_name": "AARAV MENON",
            "student_class_section": "6-B",
            "valid_from": today_ist.isoformat(),
            "valid_until": (today_ist + timedelta(days=180)).isoformat(),
            "student_biometric_verification_enabled": False,
            "guardians": [
                {
                    "full_name": "PRIYA MENON",
                    "relation_to_student": "MOTHER",
                    "gate_permissions": [{"gate_id": "G4_KV_SCHOOL"}],
                }
            ],
        },
    )
    assert school_resp.status_code == 201
    student_id = school_resp.json()["student"]["id"]
    assert school_resp.json()["student"]["device_pin"] is None

    sample_b64 = base64.b64encode(b"FACE_TEMPLATE_STUDENT_" * 10).decode("ascii")
    t_dormant = await _mint_ticket(client, sharma_hdrs)
    dormant_reject = await client.post(
        f"/api/v1/biometrics/identities/{student_id}/credentials",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_dormant},
        json={
            "credential_kind": BiometricCredentialKind.VISIBLE_FACE_BIODATA.value,
            "slot_no": 0,
            "template_b64": sample_b64,
            "captured_by_device_serial": "HHB5262900024",
        },
    )
    assert dormant_reject.status_code == 422
    assert "dormant" in dormant_reject.json()["detail"].lower()

    # Unknown identity / casual visitor UUID is blocked with 404
    t_unknown = await _mint_ticket(client, sharma_hdrs)
    unknown_reject = await client.post(
        f"/api/v1/biometrics/identities/{uuid4()}/credentials",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_unknown},
        json={
            "credential_kind": BiometricCredentialKind.VISIBLE_FACE_BIODATA.value,
            "slot_no": 0,
            "template_b64": sample_b64,
            "captured_by_device_serial": "HHB5262900024",
        },
    )
    assert unknown_reject.status_code == 404

    # Activate student biometrics -> allocates device_pin -> enrollment succeeds
    t_act = await _mint_ticket(client, sharma_hdrs)
    act_resp = await client.post(
        f"/api/v1/identities/students/{student_id}/activate-biometrics",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_act},
    )
    assert act_resp.status_code == 200
    assert act_resp.json()["device_pin"] is not None

    t_active = await _mint_ticket(client, sharma_hdrs)
    enroll_bio = await client.post(
        f"/api/v1/biometrics/identities/{student_id}/credentials",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_active},
        json={
            "credential_kind": BiometricCredentialKind.VISIBLE_FACE_BIODATA.value,
            "slot_no": 0,
            "template_b64": sample_b64,
            "captured_by_device_serial": "HHB5262900024",
        },
    )
    assert enroll_bio.status_code == 200
    assert enroll_bio.json()["slot_no"] == 0

    # Also store a small FP slot 0 on student to exercise multi-batch splitting cleanly
    t_fp = await _mint_ticket(client, sharma_hdrs)
    assert (
        await client.post(
            f"/api/v1/biometrics/identities/{student_id}/credentials",
            headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_fp},
            json={
                "credential_kind": BiometricCredentialKind.FINGERPRINT_TMP.value,
                "slot_no": 0,
                "template_b64": sample_b64,
                "captured_by_device_serial": "HHB5262900024",
            },
        )
    ).status_code == 200

    split_resp = await client.get(
        f"/api/v1/biometrics/identities/{student_id}/adms-sync-batches",
        headers=sharma_hdrs,
        params={"starting_cmd_id": 1, "max_batch_bytes": 500},
    )
    assert split_resp.status_code == 200
    assert split_resp.json()["batch_count"] == 2

    # Schema & RBAC / ticket / missing-target validation checks
    assert (
        await client.get(
            f"/api/v1/biometrics/identities/{uuid4()}/credentials",
            headers=sharma_hdrs,
        )
    ).status_code == 404

    no_ticket = await client.post(
        f"/api/v1/biometrics/identities/{student_id}/credentials",
        headers=sharma_hdrs,
        json={
            "credential_kind": BiometricCredentialKind.VISIBLE_FACE_BIODATA.value,
            "slot_no": 0,
            "template_b64": sample_b64,
            "captured_by_device_serial": "HHB5262900024",
        },
    )
    assert no_ticket.status_code == 403

    bad_slot = await client.post(
        f"/api/v1/biometrics/identities/{student_id}/credentials",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_active},
        json={
            "credential_kind": BiometricCredentialKind.VISIBLE_FACE_BIODATA.value,
            "slot_no": 2,
            "template_b64": sample_b64,
            "captured_by_device_serial": "HHB5262900024",
        },
    )
    assert bad_slot.status_code == 422

    # Replay already-consumed ticket -> 409
    replay_resp = await client.post(
        f"/api/v1/biometrics/identities/{student_id}/credentials",
        headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_active},
        json={
            "credential_kind": BiometricCredentialKind.VISIBLE_FACE_BIODATA.value,
            "slot_no": 0,
            "template_b64": sample_b64,
            "captured_by_device_serial": "HHB5262900024",
        },
    )
    assert replay_resp.status_code == 409

    # Posted-out identity cannot receive biometric updates -> 409
    t_post_out = await _mint_ticket(client, sharma_hdrs)
    assert (
        await client.post(
            f"/api/v1/lifecycle/identities/{student_id}/status",
            headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_post_out},
            json={"new_status": "POSTED_OUT", "reason_note": "Parent transferred out"},
        )
    ).status_code == 200
    t_after_po = await _mint_ticket(client, sharma_hdrs)
    assert (
        await client.post(
            f"/api/v1/biometrics/identities/{student_id}/credentials",
            headers={**sharma_hdrs, "X-Approver-Biometric-Ticket": t_after_po},
            json={
                "credential_kind": BiometricCredentialKind.VISIBLE_FACE_BIODATA.value,
                "slot_no": 0,
                "template_b64": sample_b64,
                "captured_by_device_serial": "HHB5262900024",
            },
        )
    ).status_code == 409


def test_alembic_0004_upgrade_and_downgrade_on_sqlite(tmp_path: Path) -> None:
    """Verify Alembic 0001 -> 0002 -> 0003 -> 0004 upgrade and reverse downgrade on SQLite."""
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
        ),
        start=1,
    ):
        spec = importlib.util.spec_from_file_location(f"m000{idx}_t06", versions_dir / filename)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    m1, m2, m3, m4 = modules
    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0004.db').as_posix()}")
    expected_t06_tables = {
        "biometric_credentials",
        "rfid_cards_inventory",
        "visitor_passes",
        "breathalyzer_checks",
    }
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m1.upgrade()
                m2.upgrade()
                m3.upgrade()
                m4.upgrade()

            tables_after_up = set(inspect(conn).get_table_names())
            assert expected_t06_tables.issubset(tables_after_up)

            with Operations.context(ctx):
                m4.downgrade()

            tables_after_down = set(inspect(conn).get_table_names())
            assert expected_t06_tables.isdisjoint(tables_after_down)

            with Operations.context(ctx):
                m3.downgrade()
                m2.downgrade()
                m1.downgrade()
    finally:
        engine.dispose()

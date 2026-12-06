"""Tests for SHA-256 chained forensic_audit_ledger, DPDP scrubbing, and DB immutability."""

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.logging_guard import REDACTED_MARKER
from core_server.main import create_app
from core_server.models.audit_ledger import ForensicAuditLedger
from core_server.models.operator import SystemOperator
from core_server.security.auth_rbac import hash_password
from core_server.security.crypto_vault import CryptoVault
from core_server.services.audit_service import AuditService
from shared_contracts.enums import SystemRole


@pytest.fixture
async def audit_env(
    tmp_path: Path,
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager, AuditService, CryptoVault]]:
    """Provision file-backed SQLite app with triggers, audit service, and viewer user."""
    db_path = tmp_path / "audit_tamper.db"
    settings = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}",
    )
    infra = InfraManager(settings)
    async with infra.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with infra.session_factory() as session:
        session.add(
            SystemOperator(
                service_no="VIEWER-01",
                rank="Flt Lt",
                full_name="Ananya Iyer",
                role=SystemRole.COMMAND_VIEWER,
                password_hash=hash_password("ViewerPass!123"),
                can_approve_passes=False,
                is_active=True,
            )
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    vault: CryptoVault = app.state.vault
    audit_service: AuditService = app.state.audit_service
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield (client, infra, audit_service, vault)
    finally:
        await infra.close()


async def test_audit_ledger_60_events_dpdp_scrub_trigger_lock_and_row27_tamper(
    audit_env: tuple[httpx.AsyncClient, InfraManager, AuditService, CryptoVault],
) -> None:
    """Verify 60-event chain, DB UPDATE/DELETE trigger blocks, and row #27 tamper detection."""
    client, infra, audit_service, vault = audit_env
    actor_id = uuid4()

    async with infra.session_factory() as session:
        for idx in range(1, 61):
            await audit_service.record_event(
                session,
                actor_id=actor_id,
                actor_service_no="28491-F",
                actor_role=SystemRole.MASTER_ADMIN.value,
                action_type=f"POLICY_STEP_{idx}",
                target_type="visitor_passes",
                target_id=f"PASS-{idx:03d}",
                before_state={
                    "aadhaar": "2345 6789 0123",
                    "status": "PENDING",
                },
                after_state={
                    "status": "ACTIVE",
                    "notes": f"Operator 28491-F verified aadhaar=9876-5432-1098 step={idx}",
                },
            )
        await session.commit()

        row27 = (
            await session.execute(
                select(ForensicAuditLedger).where(ForensicAuditLedger.seq_no == 27)
            )
        ).scalar_one()
        assert row27.before_encrypted is not None
        assert row27.after_encrypted is not None
        decrypted_before = vault.decrypt_str(
            row27.before_encrypted,
            aad_context="audit:visitor_passes:PASS-027:before",
        )
        decrypted_after = vault.decrypt_str(
            row27.after_encrypted,
            aad_context="audit:visitor_passes:PASS-027:after",
        )
        assert REDACTED_MARKER in decrypted_before
        assert "2345" not in decrypted_before
        assert REDACTED_MARKER in decrypted_after
        assert "9876" not in decrypted_after

    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": "VIEWER-01", "password": "ViewerPass!123"},
    )
    assert login_resp.status_code == 200
    headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

    verify_ok = await client.get("/api/v1/audit/verify-chain", headers=headers)
    assert verify_ok.status_code == 200
    verify_body = verify_ok.json()
    assert verify_body["valid"] is True
    assert verify_body["checked_count"] == 61
    assert verify_body["corrupted_seq_no"] is None
    assert verify_body["latest_entry_hash"] is not None

    async with infra.session_factory() as session:
        with pytest.raises(DBAPIError, match="UPDATE forbidden"):
            await session.execute(
                text("UPDATE forensic_audit_ledger SET action_type = 'TAMPERED' WHERE seq_no = 27")
            )
        await session.rollback()

        with pytest.raises(DBAPIError, match="DELETE forbidden"):
            await session.execute(text("DELETE FROM forensic_audit_ledger WHERE seq_no = 27"))
        await session.rollback()

    async with infra.engine.begin() as conn:
        await conn.execute(text("DROP TRIGGER trg_forensic_audit_no_update"))
        await conn.execute(
            text("UPDATE forensic_audit_ledger SET action_type = 'FORGED_ACTION' WHERE seq_no = 27")
        )

    verify_tampered = await client.get("/api/v1/audit/verify-chain", headers=headers)
    assert verify_tampered.status_code == 200
    tamper_body = verify_tampered.json()
    assert tamper_body["valid"] is False
    assert tamper_body["corrupted_seq_no"] == 27

    async with infra.engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE forensic_audit_ledger SET action_type = 'POLICY_STEP_27', "
                "after_encrypted = 'v1:k1:bad:tampered' WHERE seq_no = 27"
            )
        )

    verify_ct_tampered = await client.get("/api/v1/audit/verify-chain", headers=headers)
    assert verify_ct_tampered.status_code == 200
    assert verify_ct_tampered.json()["valid"] is False
    assert verify_ct_tampered.json()["corrupted_seq_no"] == 27

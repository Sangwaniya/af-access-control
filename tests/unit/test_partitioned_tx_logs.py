"""Tests for partitioned gate_transactions idempotency, lineage, and PG16 DDL."""

from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.schema import CreateTable

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.logging_guard import REDACTED_MARKER
from core_server.main import create_app
from core_server.models.operator import SystemOperator
from core_server.models.transaction import build_monthly_partition_ddl
from core_server.security.auth_rbac import hash_password
from core_server.security.crypto_vault import CryptoVault
from core_server.services.transaction_logger import TransactionLogger
from shared_contracts.enums import PresenceState, PunchDecision, SystemRole, VerificationMethod
from shared_contracts.schemas import ApprovalLineageSummary, ApproverStampRecord


def test_monthly_partition_ddl_compilation_and_bounds() -> None:
    """Verify PostgreSQL 16 monthly partition DDL generation including year rollover."""
    dec_ddl = build_monthly_partition_ddl(2026, 12)
    assert len(dec_ddl) == 3
    assert "CREATE TABLE IF NOT EXISTS gate_transactions_y2026m12" in dec_ddl[0]
    assert "PARTITION OF gate_transactions" in dec_ddl[0]
    assert (
        "FOR VALUES FROM ('2026-12-01T00:00:00+05:30') TO ('2027-01-01T00:00:00+05:30')"
        in (dec_ddl[0])
    )
    assert "USING BRIN (event_time)" in dec_ddl[1]
    assert "(identity_id, event_time DESC)" in dec_ddl[2]

    # Verify PostgreSQL dialect emits PARTITION BY RANGE (event_time) on the parent table
    pg_engine = create_async_engine("postgresql+asyncpg://afs:afs@127.0.0.1:5432/afs")
    create_sql = str(
        CreateTable(Base.metadata.tables["gate_transactions"]).compile(
            dialect=pg_engine.sync_engine.dialect
        )
    )
    assert "PARTITION BY RANGE (event_time)" in create_sql

    with pytest.raises(ValueError, match="month"):
        build_monthly_partition_ddl(2026, 13)
    with pytest.raises(ValueError, match="year"):
        build_monthly_partition_ddl(1999, 1)


@pytest.fixture
async def tx_env(
    tmp_path: Path,
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager, TransactionLogger, CryptoVault]]:
    """Create app + DB for testing Pass Gate initial ACCEPTED_IN logs and queries."""
    db_path = tmp_path / "partitioned_tx.db"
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
                service_no="SENTRY-TX",
                rank="Sgt",
                full_name="R. Deshmukh",
                role=SystemRole.GATE_SENTRY,
                password_hash=hash_password("SentryTx!123"),
                can_approve_passes=False,
                is_active=True,
            )
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    tx_logger: TransactionLogger = app.state.tx_logger
    vault: CryptoVault = app.state.vault
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield (client, infra, tx_logger, vault)
    finally:
        await infra.close()


async def test_pass_gate_initial_accepted_in_lineage_dedup_and_query(
    tx_env: tuple[httpx.AsyncClient, InfraManager, TransactionLogger, CryptoVault],
    ist_zone: ZoneInfo,
) -> None:
    """Verify Pass Gate initial IN logs ApproverLineage, scrubs raw payload, and deduplicates."""
    client, infra, tx_logger, vault = tx_env
    event_time = datetime(2026, 12, 5, 9, 15, 0, tzinfo=ist_zone)
    person_id = uuid4()

    approver_stamp = ApproverStampRecord(
        approver_identity_id=uuid4(),
        approver_service_no="28491-F",
        approver_rank="Sqn Ldr",
        approver_full_name="A. Krishnan",
        verify_method=VerificationMethod.FACE,
        device_serial="PASSGATE01",
        device_display_name="Pass Gate - Counter 1",
        approved_at=event_time,
    )
    lineage = ApprovalLineageSummary(
        created_approval=approver_stamp,
        sponsor_service_no="30112-F",
        sponsor_full_name="Gp Capt V. Nair",
    )

    async with infra.session_factory() as session:
        tx_1, created_1 = await tx_logger.log_transaction(
            session,
            event_time=event_time,
            device_serial="passgate01",
            device_display_name="Pass Gate - Counter 1",
            gate_id="PASS_SECTION",
            device_pin=100042,
            verify_method=VerificationMethod.FACE,
            decision=PunchDecision.ACCEPTED_IN,
            resulting_presence=PresenceState.INSIDE,
            identity_id=person_id,
            service_no_snapshot="CON-100042.C",
            full_name_snapshot="Ramesh Babu",
            category_snapshot="CONTRACTOR",
            approver_lineage=lineage,
            raw_payload={"pin": 100042, "aadhaar": "2345 6789 0123", "status": "0"},
        )
        assert created_1 is True
        assert tx_1.raw_payload_encrypted is not None

        decrypted_raw = vault.decrypt_str(
            tx_1.raw_payload_encrypted,
            aad_context=f"gate_tx:{tx_1.event_uid}",
        )
        assert REDACTED_MARKER in decrypted_raw
        assert "2345" not in decrypted_raw

        tx_dup, created_dup = await tx_logger.log_transaction(
            session,
            event_time=event_time,
            device_serial="PASSGATE01",
            device_display_name="Pass Gate - Counter 1",
            gate_id="PASS_SECTION",
            device_pin=100042,
            verify_method=VerificationMethod.FACE,
            decision=PunchDecision.ACCEPTED_IN,
            resulting_presence=PresenceState.INSIDE,
            identity_id=person_id,
        )
        assert created_dup is False
        assert tx_dup.event_uid == tx_1.event_uid

        tx_out, created_out = await tx_logger.log_transaction(
            session,
            event_time=event_time + timedelta(minutes=10),
            device_serial="MAINGATE01",
            device_display_name="Main Gate - Pedestrian 1",
            gate_id="G2_MAIN",
            device_pin=100042,
            verify_method=VerificationMethod.FACE,
            decision=PunchDecision.ACCEPTED_OUT,
            resulting_presence=PresenceState.OUTSIDE,
            identity_id=person_id,
            raw_payload="100042\t2026-12-05 09:25:00\taadhaar=998877665544",
        )
        assert created_out is True
        assert tx_out.raw_payload_encrypted is not None
        await session.commit()

    login = await client.post(
        "/api/v1/auth/login",
        json={"service_no": "SENTRY-TX", "password": "SentryTx!123"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    query_resp = await client.get(
        "/api/v1/audit/transactions",
        headers=headers,
        params={
            "gate_id": "PASS_SECTION",
            "device_serial": "PASSGATE01",
            "identity_id": str(person_id),
            "decision": "ACCEPTED_IN",
        },
    )
    assert query_resp.status_code == 200
    rows = query_resp.json()
    assert len(rows) == 1
    assert rows[0]["device_display_name"] == "Pass Gate - Counter 1"
    assert (
        rows[0]["approver_lineage_snapshot"]["created_approval"]["approver_service_no"] == "28491-F"
    )


def test_alembic_initial_migration_executes_cleanly_on_sqlite(tmp_path: Path) -> None:
    """Verify Alembic 0001 upgrade and downgrade execute cleanly without errors."""
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    migration_path = (
        Path(__file__).resolve().parents[2]
        / "alembic"
        / "versions"
        / "0001_vault_devices_logs_audit.py"
    )
    spec = importlib.util.spec_from_file_location("m0001", migration_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    sync_engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_smoke.db').as_posix()}")
    try:
        with sync_engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                module.upgrade()
                module.downgrade()
    finally:
        sync_engine.dispose()

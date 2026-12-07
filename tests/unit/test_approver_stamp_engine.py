"""Tests for the single-use 60s Face/Fingerprint Approver Stamp Ticket engine."""

from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from redis.exceptions import RedisError

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.device import DeviceRecord
from core_server.models.operator import SystemOperator
from core_server.security.approver_stamp import (
    ApproverBiometricError,
    ApproverTicketManager,
    TicketReplayError,
    TicketValidationError,
)
from core_server.security.auth_rbac import hash_password
from shared_contracts.enums import (
    DeviceOperationalMode,
    LaneType,
    SystemRole,
    VerificationMethod,
)
from shared_contracts.schemas import APPROVER_ACTION_PASS


async def test_approver_ticket_engine_lifecycle_and_guardrails(ist_zone: ZoneInfo) -> None:
    """Verify minting, single-use consume, replay 409 semantics, expiry, and biometric guards."""
    manager = ApproverTicketManager(secret_key="x" * 48, ttl_sec=60)
    t0 = datetime(2026, 12, 5, 11, 0, 0, tzinfo=ist_zone)
    approver_id = uuid4()

    for bio in (VerificationMethod.FACE, VerificationMethod.FINGERPRINT):
        ticket, stamp, expires_at = await manager.mint_ticket(
            approver_id=approver_id,
            approver_service_no="28491-F",
            approver_rank="Sqn Ldr",
            approver_full_name="A. Iyer",
            role=SystemRole.PASS_AUTHORIZER,
            can_approve_passes=True,
            verify_method=bio,
            device_serial="PASSGATE01",
            device_display_name="Pass Gate Desk 1",
            device_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
            action=APPROVER_ACTION_PASS,
            now=t0,
        )
        assert expires_at == t0 + timedelta(seconds=60)
        assert stamp.verify_method is bio

        consumed = await manager.consume_ticket(
            ticket,
            expected_action=APPROVER_ACTION_PASS,
            now=t0 + timedelta(seconds=15),
        )
        assert consumed == stamp

        with pytest.raises(TicketReplayError, match="already consumed"):
            await manager.consume_ticket(
                ticket,
                expected_action=APPROVER_ACTION_PASS,
                now=t0 + timedelta(seconds=20),
            )

    with pytest.raises(ApproverBiometricError, match="RFID_CARD"):
        await manager.mint_ticket(
            approver_id=approver_id,
            approver_service_no="28491-F",
            approver_rank="Sqn Ldr",
            approver_full_name="A. Iyer",
            role=SystemRole.PASS_AUTHORIZER,
            can_approve_passes=True,
            verify_method=VerificationMethod.RFID_CARD,
            device_serial="PASSGATE01",
            device_display_name="Pass Gate Desk 1",
            device_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
            action=APPROVER_ACTION_PASS,
            now=t0,
        )

    with pytest.raises(ApproverBiometricError, match="BIDIRECTIONAL_GATE"):
        await manager.mint_ticket(
            approver_id=approver_id,
            approver_service_no="28491-F",
            approver_rank="Sqn Ldr",
            approver_full_name="A. Iyer",
            role=SystemRole.PASS_AUTHORIZER,
            can_approve_passes=True,
            verify_method=VerificationMethod.FACE,
            device_serial="MAINGATE01",
            device_display_name="Main Gate Car Lane 1",
            device_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
            action=APPROVER_ACTION_PASS,
            now=t0,
        )

    with pytest.raises(ApproverBiometricError, match="CAN_APPROVE_PASS"):
        await manager.mint_ticket(
            approver_id=approver_id,
            approver_service_no="99999-C",
            approver_rank="Clk",
            approver_full_name="Data Feeder",
            role=SystemRole.DATA_FEEDER,
            can_approve_passes=False,
            verify_method=VerificationMethod.FACE,
            device_serial="ENROLL01",
            device_display_name="Enrollment Desk",
            device_mode=DeviceOperationalMode.ENROLLMENT_DESK,
            action=APPROVER_ACTION_PASS,
            now=t0,
        )

    ticket_exp, _, _ = await manager.mint_ticket(
        approver_id=approver_id,
        approver_service_no="28491-F",
        approver_rank="Sqn Ldr",
        approver_full_name="A. Iyer",
        role=SystemRole.MASTER_ADMIN,
        can_approve_passes=True,
        verify_method=VerificationMethod.FACE,
        device_serial="ENROLL01",
        device_display_name="Enrollment Desk",
        device_mode=DeviceOperationalMode.ENROLLMENT_DESK,
        action=APPROVER_ACTION_PASS,
        now=t0,
    )
    with pytest.raises(TicketValidationError, match="action mismatch"):
        await manager.consume_ticket(ticket_exp, expected_action="OTHER_ACTION", now=t0)
    with pytest.raises(TicketValidationError, match="expired"):
        await manager.consume_ticket(
            ticket_exp,
            expected_action=APPROVER_ACTION_PASS,
            now=t0 + timedelta(seconds=61),
        )
    with pytest.raises(TicketValidationError, match="signature mismatch"):
        await manager.consume_ticket(f"{ticket_exp[:-4]}XXXX", expected_action=APPROVER_ACTION_PASS)


async def test_approver_ticket_valkey_and_island_mode_fallback(ist_zone: ZoneInfo) -> None:
    """Verify Valkey GETDEL atomic consumption and fallback when Valkey is offline."""
    mock_valkey = MagicMock()
    mock_valkey.set = AsyncMock(return_value=True)
    mock_valkey.getdel = AsyncMock(side_effect=["1", None])

    manager = ApproverTicketManager(secret_key="v" * 48, ttl_sec=60, valkey=mock_valkey)
    t0 = datetime(2026, 12, 5, 11, 30, 0, tzinfo=ist_zone)
    ticket, _, _ = await manager.mint_ticket(
        approver_id=uuid4(),
        approver_service_no="28491-F",
        approver_rank="Wg Cdr",
        approver_full_name="R. Nair",
        role=SystemRole.MASTER_ADMIN,
        can_approve_passes=True,
        verify_method=VerificationMethod.FACE,
        device_serial="PASSGATE01",
        device_display_name="Pass Gate",
        device_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
        action=APPROVER_ACTION_PASS,
        now=t0,
    )
    await manager.consume_ticket(ticket, expected_action=APPROVER_ACTION_PASS, now=t0)
    with pytest.raises(TicketReplayError):
        await manager.consume_ticket(ticket, expected_action=APPROVER_ACTION_PASS, now=t0)

    mock_valkey.set = AsyncMock(side_effect=RedisError("connection refused"))
    mock_valkey.getdel = AsyncMock(side_effect=RedisError("connection refused"))
    ticket_island, _, _ = await manager.mint_ticket(
        approver_id=uuid4(),
        approver_service_no="28491-F",
        approver_rank="Wg Cdr",
        approver_full_name="R. Nair",
        role=SystemRole.MASTER_ADMIN,
        can_approve_passes=True,
        verify_method=VerificationMethod.FINGERPRINT,
        device_serial="PASSGATE01",
        device_display_name="Pass Gate",
        device_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
        action=APPROVER_ACTION_PASS,
        now=t0,
    )
    await manager.consume_ticket(ticket_island, expected_action=APPROVER_ACTION_PASS, now=t0)
    with pytest.raises(TicketReplayError):
        await manager.consume_ticket(ticket_island, expected_action=APPROVER_ACTION_PASS, now=t0)


@pytest.fixture
async def approver_api_client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    """Create FastAPI app with seeded authorizer, Pass Gate FRT, and Gate FRT."""
    db_path = tmp_path / "approver_engine.db"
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
                service_no="AUTH-01",
                rank="Sqn Ldr",
                full_name="Deepak Verma",
                role=SystemRole.PASS_AUTHORIZER,
                password_hash=hash_password("AuthPass!123"),
                can_approve_passes=True,
                is_active=True,
            )
        )
        session.add_all(
            [
                DeviceRecord(
                    serial_number="PASSGATE01",
                    mac_address="AA:BB:CC:DD:EE:01",
                    display_name="Pass Gate - Counter 1",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PASS_COUNTER,
                    operational_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="MAINGATE01",
                    mac_address="AA:BB:CC:DD:EE:02",
                    display_name="Main Gate - Car Lane 1",
                    gate_id="G2_MAIN",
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


async def test_approver_ticket_endpoint_guards(approver_api_client: httpx.AsyncClient) -> None:
    """Verify HTTP 200 for FACE/FINGERPRINT and HTTP 422 for RFID or gate terminal."""
    login = await approver_api_client.post(
        "/api/v1/auth/login",
        json={"service_no": "AUTH-01", "password": "AuthPass!123"},
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    ok_resp = await approver_api_client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": "PASSGATE01",
            "verify_method": "FACE",
            "action": "PASS_APPROVAL",
        },
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["ttl_sec"] == 60
    assert ok_resp.json()["approver_stamp"]["device_display_name"] == "Pass Gate - Counter 1"

    rfid_resp = await approver_api_client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": "PASSGATE01",
            "verify_method": "RFID_CARD",
            "action": "PASS_APPROVAL",
        },
    )
    assert rfid_resp.status_code == 422

    gate_resp = await approver_api_client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": "MAINGATE01",
            "verify_method": "FINGERPRINT",
            "action": "PASS_APPROVAL",
        },
    )
    assert gate_resp.status_code == 422

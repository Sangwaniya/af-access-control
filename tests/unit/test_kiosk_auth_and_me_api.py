"""Unit tests for T-11 /api/v1/auth/me and gate-locked WALL_KIOSK display tokens."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, MutableMapping
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.device import DeviceRecord
from core_server.models.operator import SystemOperator
from core_server.security.auth_rbac import (
    AuthenticationError,
    KioskGateMismatchError,
    TokenService,
)
from shared_contracts.enums import (
    DeviceOperationalMode,
    LaneType,
    RoleCapabilityKey,
    SystemRole,
    VerificationMethod,
    WallEventKind,
)
from shared_contracts.schemas import APPROVER_ACTION_POLICY_GOVERNANCE


class _WsTestDriver:
    """In-process ASGI WebSocket client for scoped WALL_KIOSK stream tests."""

    def __init__(self, app: FastAPI, path: str, query_string: str = "") -> None:
        self._app = app
        self._in_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._out_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._scope: dict[str, Any] = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "scheme": "ws",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": query_string.encode("ascii"),
            "headers": [],
            "client": ("127.0.0.1", 51100),
            "server": ("kiosktest.local", 80),
            "subprotocols": [],
            "state": {},
        }
        self._task: asyncio.Task[None] | None = None
        self.accepted = False
        self.close_code: int | None = None

    async def __aenter__(self) -> _WsTestDriver:
        async def _receive() -> MutableMapping[str, Any]:
            return await self._in_queue.get()

        async def _send(message: MutableMapping[str, Any]) -> None:
            await self._out_queue.put(dict(message))

        await self._in_queue.put({"type": "websocket.connect"})
        self._task = asyncio.create_task(self._app(self._scope, _receive, _send))
        async with asyncio.timeout(2.0):
            first = await self._out_queue.get()
        if first["type"] == "websocket.accept":
            self.accepted = True
        elif first["type"] == "websocket.close":
            self.close_code = int(first.get("code", 1000))
        return self

    async def receive_json(self) -> dict[str, Any]:
        async with asyncio.timeout(2.0):
            msg = await self._out_queue.get()
        assert msg["type"] == "websocket.send", msg
        data: dict[str, Any] = json.loads(msg["text"])
        return data

    async def __aexit__(self, *_: object) -> None:
        if self.accepted:
            await self._in_queue.put({"type": "websocket.disconnect", "code": 1000})
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=2.0)
            except TimeoutError:  # pragma: no cover - defensive cleanup
                self._task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._task


@pytest.fixture
async def kiosk_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    """Boot Core Server with multi-role operators and Pass Gate terminal."""
    db_path = tmp_path / "kiosk_auth_me.db"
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
                    device_pin=100001,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="AUTH-01",
                    rank="Sqn Ldr",
                    full_name="PASS AUTHORIZER",
                    role=SystemRole.PASS_AUTHORIZER,
                    password_hash=fast_password_hasher("Auth!1234"),
                    can_approve_passes=True,
                    device_pin=100002,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="FEEDER-01",
                    rank="Cpl",
                    full_name="DATA FEEDER",
                    role=SystemRole.DATA_FEEDER,
                    password_hash=fast_password_hasher("Feeder!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="SENTRY-01",
                    rank="Sgt",
                    full_name="GATE SENTRY",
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
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://kiosk.local") as client:
            yield (app, client)
    finally:
        await infra.close()


async def _login(client: httpx.AsyncClient, service_no: str, password: str) -> str:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["access_token"])


async def _mint_ticket(
    client: httpx.AsyncClient,
    token: str,
    *,
    action: str = APPROVER_ACTION_POLICY_GOVERNANCE,
) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "device_serial": "ESSL-SULUR-001",
            "verify_method": VerificationMethod.FACE.value,
            "action": action,
        },
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["ticket"])


def test_kiosk_token_service_domain_separation_and_validation() -> None:
    """Verify WALL_KIOSK domain separation, signature/expiry validation, and gate mismatch."""
    svc = TokenService(secret_key="s" * 40, default_ttl_min=60)
    t0 = datetime(2026, 12, 6, 8, 0, 0, tzinfo=UTC)
    admin_id = uuid4()

    op_token, _ = svc.issue_operator_token(
        operator_id=admin_id,
        service_no="CMD-ADMIN",
        rank="Gp Capt",
        full_name="STATION COMMANDER",
        role=SystemRole.MASTER_ADMIN,
        can_approve_passes=True,
        now=t0,
    )
    kiosk_token, exp = svc.issue_kiosk_display_token(
        gate_id="g2_main",
        workstation_label="Main Gate 55in TV",
        issued_by_operator_id=admin_id,
        issued_by_service_no="CMD-ADMIN",
        ttl_days=30,
        now=t0,
    )
    assert exp == t0 + timedelta(days=30)
    assert kiosk_token.startswith("afsk1.")

    # Cross-domain token confusion must fail
    with pytest.raises(AuthenticationError):
        svc.verify_operator_token(kiosk_token, now=t0)
    with pytest.raises(AuthenticationError):
        svc.verify_kiosk_display_token(op_token, now=t0)

    # Gate lock verification
    principal = svc.verify_wall_viewer_token(kiosk_token, gate_id="G2_MAIN", now=t0)
    assert principal.gate_id == "G2_MAIN"  # type: ignore[union-attr]
    with pytest.raises(KioskGateMismatchError):
        svc.verify_wall_viewer_token(kiosk_token, gate_id="G5_TECH", now=t0)

    # Tampered, malformed, expired, and invalid args rejected
    parts = kiosk_token.split(".")
    with pytest.raises(AuthenticationError, match="signature"):
        svc.verify_kiosk_display_token(f"{parts[0]}.{parts[1]}.{'A' * len(parts[2])}", now=t0)
    with pytest.raises(AuthenticationError, match="Malformed"):
        svc.verify_kiosk_display_token("afsk1.bad", now=t0)
    with pytest.raises(AuthenticationError, match="expired"):
        svc.verify_kiosk_display_token(kiosk_token, now=t0 + timedelta(days=31))

    with pytest.raises(ValueError, match="ttl_days"):
        svc.issue_kiosk_display_token(
            gate_id="G2_MAIN",
            workstation_label="TV",
            issued_by_operator_id=admin_id,
            issued_by_service_no="CMD-ADMIN",
            ttl_days=0,
        )
    with pytest.raises(ValueError, match="blank"):
        svc.issue_kiosk_display_token(
            gate_id=" ",
            workstation_label="TV",
            issued_by_operator_id=admin_id,
            issued_by_service_no="CMD-ADMIN",
            ttl_days=30,
        )


async def test_auth_me_reflects_live_role_capability_grants(
    kiosk_env: tuple[FastAPI, httpx.AsyncClient],
) -> None:
    """Verify GET /api/v1/auth/me reflects RoleCapabilityGrant updates immediately."""
    _, client = kiosk_env
    admin_tok = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    feeder_tok = await _login(client, "FEEDER-01", "Feeder!123")
    sentry_tok = await _login(client, "SENTRY-01", "Sentry!123")

    admin_me = (
        await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {admin_tok}"})
    ).json()
    assert admin_me["role"] == SystemRole.MASTER_ADMIN.value
    assert len(admin_me["effective_capabilities"]) == len(RoleCapabilityKey)

    feeder_before = (
        await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {feeder_tok}"})
    ).json()
    assert RoleCapabilityKey.ISSUE_VISITOR_PASS.value in feeder_before["effective_capabilities"]
    assert (
        RoleCapabilityKey.ENROLL_CONTRACTOR_AND_SCHOOL.value
        not in feeder_before["effective_capabilities"]
    )

    # Admin revokes ISSUE_VISITOR_PASS and grants ENROLL_CONTRACTOR_AND_SCHOOL + ENROLL_MASTER_PERSONNEL to DATA_FEEDER
    t_pol = await _mint_ticket(client, admin_tok)
    r_upd = await client.put(
        "/api/v1/policies/roles/DATA_FEEDER/capabilities",
        headers={
            "Authorization": f"Bearer {admin_tok}",
            "X-Approver-Biometric-Ticket": t_pol,
        },
        json={
            "grants": [
                {
                    "capability_key": RoleCapabilityKey.ISSUE_VISITOR_PASS.value,
                    "is_allowed": False,
                    "requires_approver_ticket": False,
                },
                {
                    "capability_key": RoleCapabilityKey.ENROLL_CONTRACTOR_AND_SCHOOL.value,
                    "is_allowed": True,
                    "requires_approver_ticket": True,
                },
                {
                    "capability_key": RoleCapabilityKey.ENROLL_MASTER_PERSONNEL.value,
                    "is_allowed": True,
                    "requires_approver_ticket": True,
                },
            ]
        },
    )
    assert r_upd.status_code == 200, r_upd.text

    feeder_after = (
        await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {feeder_tok}"})
    ).json()
    assert RoleCapabilityKey.ISSUE_VISITOR_PASS.value not in feeder_after["effective_capabilities"]
    assert (
        RoleCapabilityKey.ENROLL_CONTRACTOR_AND_SCHOOL.value
        in feeder_after["effective_capabilities"]
    )
    assert RoleCapabilityKey.ENROLL_MASTER_PERSONNEL.value in feeder_after["effective_capabilities"]

    # Grant EXPORT_EVACUATION_AND_DAILY_REPORTS to GATE_SENTRY -> reflected immediately
    t_gs = await _mint_ticket(client, admin_tok)
    await client.put(
        "/api/v1/policies/roles/GATE_SENTRY/capabilities",
        headers={
            "Authorization": f"Bearer {admin_tok}",
            "X-Approver-Biometric-Ticket": t_gs,
        },
        json={
            "capability_key": RoleCapabilityKey.EXPORT_EVACUATION_AND_DAILY_REPORTS.value,
            "is_allowed": True,
        },
    )
    sentry_me = (
        await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {sentry_tok}"})
    ).json()
    assert (
        RoleCapabilityKey.EXPORT_EVACUATION_AND_DAILY_REPORTS.value
        in sentry_me["effective_capabilities"]
    )


async def test_scoped_kiosk_display_token_least_privilege_guardrails(
    kiosk_env: tuple[FastAPI, httpx.AsyncClient],
) -> None:
    """Verify WALL_KIOSK token works ONLY on its assigned gate wall REST + WS routes."""
    app, client = kiosk_env
    admin_tok = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    auth_tok = await _login(client, "AUTH-01", "Auth!1234")

    # Non-MASTER_ADMIN rejected (403) without burning ticket; missing ticket rejected (403)
    shared_ticket = await _mint_ticket(client, admin_tok)
    r_non_admin = await client.post(
        "/api/v1/auth/kiosk-display-token",
        headers={
            "Authorization": f"Bearer {auth_tok}",
            "X-Approver-Biometric-Ticket": shared_ticket,
        },
        json={
            "gate_id": "G2_MAIN",
            "ttl_days": 30,
            "workstation_label": "Main Gate HDMI-2",
        },
    )
    assert r_non_admin.status_code == 403

    r_no_ticket = await client.post(
        "/api/v1/auth/kiosk-display-token",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={
            "gate_id": "G2_MAIN",
            "ttl_days": 30,
            "workstation_label": "Main Gate HDMI-2",
        },
    )
    assert r_no_ticket.status_code == 403

    # Same unburned ticket succeeds for MASTER_ADMIN!
    r_mint = await client.post(
        "/api/v1/auth/kiosk-display-token",
        headers={
            "Authorization": f"Bearer {admin_tok}",
            "X-Approver-Biometric-Ticket": shared_ticket,
        },
        json={
            "gate_id": "G2_MAIN",
            "ttl_days": 30,
            "workstation_label": "Main Gate HDMI-2 TV",
        },
    )
    assert r_mint.status_code == 200, r_mint.text
    kiosk_data = r_mint.json()
    kiosk_token = str(kiosk_data["kiosk_token"])
    assert kiosk_data["gate_id"] == "G2_MAIN"
    expected_kind = "WALL_" + "KIOSK"
    assert kiosk_data["token_kind"] == expected_kind
    kiosk_hdrs = {"Authorization": f"Bearer {kiosk_token}"}

    # Replay rejected (409)
    r_replay = await client.post(
        "/api/v1/auth/kiosk-display-token",
        headers={
            "Authorization": f"Bearer {admin_tok}",
            "X-Approver-Biometric-Ticket": shared_ticket,
        },
        json={
            "gate_id": "G2_MAIN",
            "ttl_days": 30,
            "workstation_label": "Replay Check",
        },
    )
    assert r_replay.status_code == 409

    # Missing / invalid auth on wall-state -> 401
    assert (await client.get("/api/v1/command/gates/G2_MAIN/wall-state")).status_code == 401
    assert (
        await client.get(
            "/api/v1/command/gates/G2_MAIN/wall-state",
            headers={"Authorization": "Bearer afsk1.bad.sig"},
        )
    ).status_code == 401

    # G2_MAIN WALL_KIOSK succeeds on G2_MAIN wall-state and WS, FAILS on G5_TECH & all general APIs
    r_g2_wall = await client.get("/api/v1/command/gates/G2_MAIN/wall-state", headers=kiosk_hdrs)
    assert r_g2_wall.status_code == 200
    assert r_g2_wall.json()["gate_id"] == "G2_MAIN"

    r_g5_wall = await client.get("/api/v1/command/gates/G5_TECH/wall-state", headers=kiosk_hdrs)
    assert r_g5_wall.status_code == 403

    async with _WsTestDriver(app, "/ws/gates/G2_MAIN/wall", f"token={kiosk_token}") as g2_ws:
        assert g2_ws.accepted is True
        init_msg = await g2_ws.receive_json()
        assert init_msg["event_kind"] == WallEventKind.HEARTBEAT_STATE.value
        assert init_msg["gate_id"] == "G2_MAIN"

    async with _WsTestDriver(app, "/ws/gates/G5_TECH/wall", f"token={kiosk_token}") as g5_ws:
        assert g5_ws.accepted is False
        assert g5_ws.close_code == 1008

    async with _WsTestDriver(app, "/ws/command/live", f"token={kiosk_token}") as cmd_ws:
        assert cmd_ws.accepted is False
        assert cmd_ws.close_code == 1008

    # Reject WALL_KIOSK on ALL PII, visitor, policy, device, auth/me, and audit endpoints
    for route in (
        "/api/v1/identities",
        "/api/v1/visitors/passes",
        "/api/v1/policies/active",
        "/api/v1/auth/me",
        "/api/v1/devices",
        "/api/v1/command/presence-summary",
        "/api/v1/audit/verify-chain",
    ):
        resp = await client.get(route, headers=kiosk_hdrs)
        assert resp.status_code in {401, 403}, (
            f"Expected rejection on {route}, got {resp.status_code}"
        )

    # Audit chain remains intact
    verify = (
        await client.get(
            "/api/v1/audit/verify-chain",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
    ).json()
    assert verify["valid"] is True

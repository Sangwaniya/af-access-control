"""Unit and API tests for EDGE_NODE isolation, encrypted outbox, delta pagination & Alembic 0009."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import sqlite3
from collections.abc import AsyncIterator, Callable, MutableMapping
from contextlib import suppress
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, inspect, update

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.audit_ledger import ForensicAuditLedger
from core_server.models.operator import SystemOperator
from core_server.models.transaction import GateTransaction
from core_server.models.workstation_node import WorkstationNode
from core_server.security.auth_rbac import AuthenticationError, TokenService
from core_server.security.crypto_vault import CryptoVault, VaultIntegrityError
from edge_agent.config import EdgeSettings
from edge_agent.edge_store import EdgeStore
from edge_agent.main import create_edge_app
from edge_agent.sync_worker import EdgeSyncWorker
from shared_contracts.enums import (
    BiometricCredentialKind,
    BreathalyzerResult,
    ComplianceAlertTier,
    DeviceDockState,
    DeviceOperationalMode,
    EdgeOperatingMode,
    EdgeOutboxEventKind,
    EnrollmentModule,
    GatePostureLevel,
    IdentityStatus,
    LaneType,
    ManualCheckoutSubjectKind,
    PlateFormat,
    PoliceVerificationStatus,
    PresenceState,
    PunchDecision,
    ResidencyType,
    RfidCardColorBatch,
    RfidCardStatus,
    RuleEffectKind,
    RuleTargetScope,
    SecurityZone,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VehicleStatus,
    VerificationMethod,
    VisitorPassStatus,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
    CustomAccessRuleResponse,
    DeviceResponse,
    EdgeDeltaSnapshotResponse,
    EdgeOutboxEventItem,
    EdgePolicyBundlePayload,
    GateAccessWindowResponse,
    GateCapabilityProfileResponse,
    GateLedVehicleBannerPayload,
    GatePermissionInput,
    IdentityEdgeCacheItem,
    OfflineAdmsPunchPayload,
    OfflineVehicleAnprPayload,
    RfidCardResponse,
    RuleConditionSpec,
    StationPolicyPayload,
    StationPolicyVersionResponse,
    VehicleEdgeCacheItem,
    VisitorPassEdgeCacheItem,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")


class _AsgiWsProbe:
    """Minimal ASGI WebSocket client to verify EDGE_NODE token rejection on wall streams."""

    def __init__(self, app: FastAPI, path: str, query_string: str) -> None:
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
            "client": ("127.0.0.1", 52001),
            "server": ("edge-auth-test.local", 80),
            "subprotocols": [],
            "state": {},
        }
        self._task: asyncio.Task[None] | None = None
        self.accepted = False
        self.close_code: int | None = None

    async def __aenter__(self) -> _AsgiWsProbe:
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


def _has_alembic() -> bool:
    return importlib.util.find_spec("alembic") is not None


@pytest.fixture
async def core_edge_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[FastAPI, InfraManager, httpx.AsyncClient]]:
    """Spin up Core Server with SQLite backend and seeded MASTER_ADMIN + GATE_SENTRY."""
    db_path = tmp_path / "edge_unit_core.db"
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
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://edge-unit.local",
        ) as client:
            yield (app, infra, client)
    finally:
        await infra.close()


async def _login_token(client: httpx.AsyncClient, service_no: str, password: str) -> str:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["access_token"])


async def _mint_ticket(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    *,
    action: str = APPROVER_ACTION_PASS,
) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": "ESSL-SULUR-001",
            "verify_method": VerificationMethod.FACE.value,
            "action": action,
        },
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["ticket"])


async def test_edge_node_token_least_privilege_and_registration_audit(
    core_edge_env: tuple[FastAPI, InfraManager, httpx.AsyncClient],
) -> None:
    """Verify EDGE_NODE token domain separation, HTTP guardrails, node disable & audit trail."""
    app, infra, client = core_edge_env

    # Direct TokenService unit check: zero cross-domain acceptance
    signing_key = "-".join(["unit", "test", "hmac", "signing", "key", "32", "bytes", "long!"])
    tok_svc = TokenService(secret_key=signing_key)
    node_id = uuid4()
    edge_unit_tok, _ = tok_svc.issue_edge_node_token(
        node_id=node_id,
        workstation_code="WKS-G2-MAIN",
        assigned_gate_id="G2_MAIN",
        is_hot_standby=True,
    )
    assert edge_unit_tok.startswith("afse1.")
    parsed_edge = tok_svc.verify_edge_node_token(edge_unit_tok)
    assert parsed_edge.node_id == node_id
    assert parsed_edge.workstation_code == "WKS-G2-MAIN"
    assert parsed_edge.assigned_gate_id == "G2_MAIN"
    assert parsed_edge.is_hot_standby is True

    with pytest.raises(AuthenticationError):
        tok_svc.verify_operator_token(edge_unit_tok)
    with pytest.raises(AuthenticationError):
        tok_svc.verify_kiosk_display_token(edge_unit_tok)
    with pytest.raises(AuthenticationError):
        tok_svc.verify_wall_viewer_token(edge_unit_tok, gate_id="G2_MAIN")

    admin_tok = await _login_token(client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_tok = await _login_token(client, "SENTRY-01", "Sentry!123")
    admin_hdrs = {"Authorization": f"Bearer {admin_tok}"}
    sentry_hdrs = {"Authorization": f"Bearer {sentry_tok}"}

    # Register Pass Gate approver FRT + Main Gate FRT
    for serial, gate_id, name, op_mode in (
        (
            "ESSL-SULUR-001",
            "PASS_SECTION",
            "Pass Gate Desk FRT",
            DeviceOperationalMode.ENROLLMENT_DESK,
        ),
        ("ESSL-SULUR-003", "G2_MAIN", "Main Gate In FRT", DeviceOperationalMode.BIDIRECTIONAL_GATE),
    ):
        r_dev = await client.post(
            "/api/v1/devices",
            headers=admin_hdrs,
            json={
                "serial_number": serial,
                "display_name": name,
                "gate_id": gate_id,
                "lane_type": LaneType.PEDESTRIAN.value,
                "operational_mode": op_mode.value,
                "duplicate_cooldown_sec": 60,
                "last_known_ip": "10.48.0.10",
            },
        )
        assert r_dev.status_code == 201, r_dev.text

    # Non-MASTER_ADMIN rejected
    r_non_admin = await client.post(
        "/api/v1/edge-sync/nodes/register",
        headers=sentry_hdrs,
        json={
            "workstation_code": "WKS-G2-MAIN",
            "display_name": "Main Gate PC",
            "assigned_gate_id": "G2_MAIN",
            "is_hot_standby": True,
        },
    )
    assert r_non_admin.status_code == 403

    # Missing biometric ticket rejected
    r_no_ticket = await client.post(
        "/api/v1/edge-sync/nodes/register",
        headers=admin_hdrs,
        json={
            "workstation_code": "WKS-G2-MAIN",
            "display_name": "Main Gate PC",
            "assigned_gate_id": "G2_MAIN",
            "is_hot_standby": True,
        },
    )
    assert r_no_ticket.status_code == 403

    # Valid registration mints EDGE_NODE token and writes immutable audit event
    t_reg = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_reg = await client.post(
        "/api/v1/edge-sync/nodes/register",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_reg},
        json={
            "workstation_code": "WKS-G2-MAIN",
            "display_name": "Main Gate Workstation",
            "assigned_gate_id": "G2_MAIN",
            "lan_ip_address": "10.48.2.21",
            "is_hot_standby": True,
            "ttl_days": 365,
        },
    )
    assert r_reg.status_code == 200, r_reg.text
    reg_data = r_reg.json()
    edge_token = str(reg_data["edge_node_token"])
    expected_kind = "_".join(["EDGE", "NODE"])
    assert reg_data["token_kind"] == expected_kind
    assert edge_token.startswith("afse1.")
    edge_hdrs = {"Authorization": f"Bearer {edge_token}"}

    # Mint WALL_KIOSK token too
    t_kiosk = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_kiosk = await client.post(
        "/api/v1/auth/kiosk-display-token",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_kiosk},
        json={
            "gate_id": "G2_MAIN",
            "ttl_days": 30,
            "workstation_label": "Main Gate TV",
        },
    )
    assert r_kiosk.status_code == 200, r_kiosk.text
    kiosk_hdrs = {"Authorization": f"Bearer {r_kiosk.json()['kiosk_token']}"}

    # EDGE_NODE allowed on edge-sync endpoints
    assert (await client.get("/api/v1/edge-sync/delta", headers=edge_hdrs)).status_code == 200
    r_hb = await client.post(
        "/api/v1/edge-sync/heartbeat",
        headers=edge_hdrs,
        json={
            "operating_mode": EdgeOperatingMode.ONLINE_SYNCED.value,
            "outbox_pending_count": 0,
            "ssd_free_gb": 850.5,
            "hdd_free_gb": 910.2,
            "software_version": "0.8.5",
        },
    )
    assert r_hb.status_code == 200, r_hb.text

    # EDGE_NODE rejected (401/403) on operator & wall-kiosk endpoints
    for forbidden_path in (
        "/api/v1/identities",
        "/api/v1/policies/active",
        "/api/v1/edge-sync/nodes",
        "/api/v1/command/gates/G2_MAIN/wall-state",
    ):
        denied = await client.get(forbidden_path, headers=edge_hdrs)
        assert denied.status_code in {401, 403}, f"{forbidden_path} allowed EDGE_NODE!"

    # EDGE_NODE rejected on /ws/gates/{gate_id}/wall WebSocket
    async with _AsgiWsProbe(app, "/ws/gates/G2_MAIN/wall", f"token={edge_token}") as ws_probe:
        assert ws_probe.accepted is False
        assert ws_probe.close_code == 1008

    # OPERATOR and WALL_KIOSK rejected on edge-sync endpoints
    for non_edge_hdrs in (admin_hdrs, sentry_hdrs, kiosk_hdrs):
        r_deny_delta = await client.get("/api/v1/edge-sync/delta", headers=non_edge_hdrs)
        assert r_deny_delta.status_code == 401
        assert (
            await client.post(
                "/api/v1/edge-sync/heartbeat",
                headers=non_edge_hdrs,
                json={"operating_mode": EdgeOperatingMode.ONLINE_SYNCED.value},
            )
        ).status_code == 401
        assert (
            await client.post(
                "/api/v1/edge-sync/reconcile-batch",
                headers=non_edge_hdrs,
                json={
                    "events": [
                        {
                            "outbox_event_id": str(uuid4()),
                            "event_kind": EdgeOutboxEventKind.OFFLINE_ADMS_PUNCH.value,
                            "occurred_at": datetime.now(UTC).isoformat(),
                            "gate_id": "G2_MAIN",
                            "payload": {
                                "device_serial": "ESSL-SULUR-003",
                                "device_display_name": "Main Gate In FRT",
                                "device_pin": 1001,
                                "verify_method": VerificationMethod.FACE.value,
                                "decision": PunchDecision.DENIED_GATE_UNAUTHORIZED.value,
                                "raw_attlog_line": "1001\t2026-12-07 08:00:00\t0\t15",
                            },
                        }
                    ]
                },
            )
        ).status_code == 401

    # Audit ledger verified
    r_audit = await client.get("/api/v1/audit/verify-chain", headers=admin_hdrs)
    assert r_audit.status_code == 200
    assert r_audit.json()["valid"] is True
    async with infra.session_factory() as session:
        from sqlalchemy import select

        actions = (await session.execute(select(ForensicAuditLedger.action_type))).scalars().all()
        assert "WORKSTATION_NODE_REGISTERED" in actions

        # Disabling node immediately blocks EDGE_NODE calls with 403
        await session.execute(
            update(WorkstationNode)
            .where(WorkstationNode.workstation_code == "WKS-G2-MAIN")
            .values(is_enabled=False)
        )
        await session.commit()

    assert (await client.get("/api/v1/edge-sync/delta", headers=edge_hdrs)).status_code == 403
    assert (
        await client.post(
            "/api/v1/edge-sync/heartbeat",
            headers=edge_hdrs,
            json={"operating_mode": EdgeOperatingMode.ONLINE_SYNCED.value},
        )
    ).status_code == 403


async def test_edge_store_encrypted_outbox_wal_and_aad_tamper_detection(tmp_path: Path) -> None:
    """Verify WAL SQLite mode, AES-256-GCM outbox encryption at rest, and AAD tamper detection."""
    db_file = tmp_path / "edge_vault_test.sqlite3"
    key_b64 = base64.b64encode(b"T" * 32).decode("ascii")
    vault = CryptoVault(active_key_id="k1", active_key_b64=key_b64)
    store = EdgeStore(db_path=db_file, workstation_code="WKS-G2-MAIN", vault=vault)
    await store.initialize()

    # Verify WAL journal mode is active
    with sqlite3.connect(db_file) as raw_conn:
        mode = raw_conn.execute("PRAGMA journal_mode;").fetchone()
        assert mode is not None and str(mode[0]).lower() == "wal"

    t0 = datetime(2026, 12, 7, 3, 0, 0, tzinfo=UTC)
    ev1 = EdgeOutboxEventItem(
        outbox_event_id=uuid4(),
        event_kind=EdgeOutboxEventKind.OFFLINE_ADMS_PUNCH,
        occurred_at=t0,
        gate_id="G2_MAIN",
        payload=OfflineAdmsPunchPayload(
            device_serial="ESSL-SULUR-003",
            device_display_name="Main Gate In FRT",
            device_pin=1001,
            verify_method=VerificationMethod.FACE,
            decision=PunchDecision.ACCEPTED_IN,
            resulting_presence=PresenceState.INSIDE,
            raw_attlog_line="SECRET_PIN_1001\t2026-12-07 08:30:00\t0\t15",
        ),
    )
    ev2 = EdgeOutboxEventItem(
        outbox_event_id=uuid4(),
        event_kind=EdgeOutboxEventKind.OFFLINE_VEHICLE_ANPR,
        occurred_at=t0 + timedelta(seconds=30),
        gate_id="G2_MAIN",
        payload=OfflineVehicleAnprPayload(
            raw_plate_text="TN38BZ4512",
            plate_number_normalized="TN38BZ4512",
            plate_format=PlateFormat.CIVILIAN_HSRP,
            lane_type=LaneType.FOUR_WHEELER,
            alert_tier=ComplianceAlertTier.GREEN,
            primary_reason="GREEN_COMPLIANT",
            movement_decision=PunchDecision.ACCEPTED_IN,
            resulting_presence=PresenceState.INSIDE,
            led_banner_snapshot=GateLedVehicleBannerPayload(
                gate_id="G2_MAIN",
                scanned_at=t0 + timedelta(seconds=30),
                plate_display="TN38BZ4512",
                plate_format=PlateFormat.CIVILIAN_HSRP,
                alert_tier=ComplianceAlertTier.GREEN,
                primary_reason="GREEN_COMPLIANT",
                headline_banner="GREEN ALLOW — TN38BZ4512 (ACCEPTED_IN)",
                movement_decision=PunchDecision.ACCEPTED_IN,
                resulting_presence=PresenceState.INSIDE,
                sentry_halt_required=False,
            ),
        ),
    )
    await store.enqueue_outbox_event(ev2)
    await store.enqueue_outbox_event(ev1)

    # Confirm ciphertext at rest leaks zero plaintext identifiers
    with sqlite3.connect(db_file) as raw_conn:
        rows = raw_conn.execute(
            "SELECT outbox_event_id, payload_encrypted FROM edge_outbox_queue "
            "ORDER BY occurred_at ASC"
        ).fetchall()
        assert len(rows) == 2
        for _, ciphertext in rows:
            assert str(ciphertext).startswith("v1:k1:")
            assert "SECRET_PIN_1001" not in str(ciphertext)
            assert "TN38BZ4512" not in str(ciphertext)

    # Normal chronological decryption succeeds (ev1 before ev2 despite reverse insertion)
    pending = await store.read_pending_outbox()
    assert [item.outbox_event_id for item in pending] == [ev1.outbox_event_id, ev2.outbox_event_id]

    # Wrong workstation AAD must fail decryption
    wrong_ws_store = EdgeStore(db_path=db_file, workstation_code="WKS-G5-TECH", vault=vault)
    await wrong_ws_store.initialize()
    with pytest.raises(VaultIntegrityError):
        await wrong_ws_store.read_pending_outbox()

    # Tampered ciphertext in SQLite must fail GCM verification
    with sqlite3.connect(db_file) as raw_conn:
        first_id, first_ct = raw_conn.execute(
            "SELECT outbox_event_id, payload_encrypted FROM edge_outbox_queue LIMIT 1"
        ).fetchone()
        parts = str(first_ct).split(":")
        flipped = ("B" if parts[3][0] != "B" else "C") + parts[3][1:]
        tampered = f"{parts[0]}:{parts[1]}:{parts[2]}:{flipped}"
        raw_conn.execute(
            "UPDATE edge_outbox_queue SET payload_encrypted = ? WHERE outbox_event_id = ?",
            (tampered, first_id),
        )
        raw_conn.commit()

    with pytest.raises(VaultIntegrityError):
        await store.read_pending_outbox()


async def test_edge_delta_pagination_and_zero_biometric_projection(
    core_edge_env: tuple[FastAPI, InfraManager, httpx.AsyncClient],
) -> None:
    """Verify cursor /delta pagination (limit=2), watermark increments & zero template leaks."""
    _, _, client = core_edge_env
    admin_tok = await _login_token(client, "CMD-ADMIN", "CmdAdmin!123")
    admin_hdrs = {"Authorization": f"Bearer {admin_tok}"}

    for serial, gate_id, op_mode in (
        ("ESSL-SULUR-001", "PASS_SECTION", DeviceOperationalMode.ENROLLMENT_DESK),
        ("ESSL-SULUR-003", "G2_MAIN", DeviceOperationalMode.BIDIRECTIONAL_GATE),
    ):
        r_dev = await client.post(
            "/api/v1/devices",
            headers=admin_hdrs,
            json={
                "serial_number": serial,
                "display_name": f"Device {serial}",
                "gate_id": gate_id,
                "lane_type": LaneType.PEDESTRIAN.value,
                "operational_mode": op_mode.value,
                "duplicate_cooldown_sec": 60,
            },
        )
        assert r_dev.status_code == 201, r_dev.text

    today_ist = datetime.now(_IST_TZ).date()
    valid_from = (today_ist - timedelta(days=1)).isoformat()
    valid_until = (today_ist + timedelta(days=180)).isoformat()

    created_identity_ids: list[str] = []
    created_plates: list[str] = []
    for idx in range(1, 4):
        t_id = await _mint_ticket(client, admin_hdrs)
        r_id = await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_id},
            json={
                "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
                "category": StationCategory.IAF_SERVING.value,
                "service_or_emp_no": f"3100{idx}-A",
                "rank_or_title": "Sqn Ldr",
                "full_name": f"OFFICER DELTA {idx}",
                "unit_or_org": "43 WING",
                "residency_type": ResidencyType.INSIDE_QUARTER.value,
                "valid_from": valid_from,
                "valid_until": valid_until,
                "gate_permissions": [{"gate_id": "G2_MAIN"}],
            },
        )
        assert r_id.status_code == 201, r_id.text
        created_identity_ids.append(str(r_id.json()["id"]))

        if idx == 1:
            t_bio = await _mint_ticket(client, admin_hdrs)
            r_bio = await client.post(
                f"/api/v1/biometrics/identities/{created_identity_ids[0]}/credentials",
                headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_bio},
                json={
                    "credential_kind": BiometricCredentialKind.VISIBLE_FACE_BIODATA.value,
                    "slot_no": 0,
                    "bio_type_code": 9,
                    "major_ver": 37,
                    "minor_ver": 1,
                    "template_b64": base64.b64encode(b"secret-face-binary-blob").decode("ascii"),
                    "captured_by_device_serial": "ESSL-SULUR-001",
                },
            )
            assert r_bio.status_code == 200, r_bio.text

        plate = f"TN38CD100{idx}"
        created_plates.append(plate)
        t_veh = await _mint_ticket(client, admin_hdrs)
        r_veh = await client.post(
            "/api/v1/vehicles",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_veh},
            json={
                "owner_identity_id": created_identity_ids[-1],
                "plate_number": plate,
                "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
                "make_model": "Tata Safari",
                "color": "White",
                "rc_expiry": (today_ist + timedelta(days=200)).isoformat(),
                "dl_expiry": (today_ist + timedelta(days=200)).isoformat(),
                "insurance_expiry": (today_ist + timedelta(days=200)).isoformat(),
                "puc_expiry": (today_ist + timedelta(days=200)).isoformat(),
                "permit_valid_from": valid_from,
                "permit_valid_until": valid_until,
            },
        )
        assert r_veh.status_code == 201, r_veh.text

    # Seed RFID pool and issue 1 visitor pass with sensitive encrypted photo that stays excluded
    r_seed = await client.post("/api/v1/visitors/rfid-cards/seed", headers=admin_hdrs)
    assert r_seed.status_code == 200
    t_vis = await _mint_ticket(client, admin_hdrs)
    r_vis = await client.post(
        "/api/v1/visitors/passes",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_vis},
        json={
            "visitor_full_name": "PAGINATION VISITOR",
            "visitor_photo_b64": base64.b64encode(b"secret-visitor-photo").decode("ascii"),
            "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
            "host_identity_id": created_identity_ids[0],
            "host_quarter_or_unit": "OMQ-14",
            "rfid_card_number": 10,
            "purpose_of_visit": "Family Visit",
            "checked_in_gate_id": "G2_MAIN",
        },
    )
    assert r_vis.status_code == 201, r_vis.text

    # Register workstation node & pull paginated delta with limit=2
    t_node = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_node = await client.post(
        "/api/v1/edge-sync/nodes/register",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_node},
        json={
            "workstation_code": "WKS-G2-MAIN",
            "display_name": "Main Gate PC",
            "assigned_gate_id": "G2_MAIN",
            "is_hot_standby": True,
        },
    )
    assert r_node.status_code == 200, r_node.text
    edge_hdrs = {"Authorization": f"Bearer {r_node.json()['edge_node_token']}"}

    pages = 0
    cursor: str | None = None
    first_watermark: str | None = None
    collected_identities: list[str] = []
    collected_plates: list[str] = []
    raw_payload_dump: list[str] = []

    while True:
        params: dict[str, Any] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        resp = await client.get("/api/v1/edge-sync/delta", headers=edge_hdrs, params=params)
        assert resp.status_code == 200, resp.text
        raw_payload_dump.append(resp.text)
        body = resp.json()
        pages += 1
        if pages == 1:
            first_watermark = str(body["server_watermark_utc"])
        collected_identities.extend(str(item["id"]) for item in body["identities"])
        collected_plates.extend(str(item["plate_number_normalized"]) for item in body["vehicles"])
        if not body["has_more"]:
            break
        cursor = str(body["next_cursor"])

    assert pages >= 2
    assert set(created_identity_ids) == set(collected_identities)
    assert len(collected_identities) == len(set(collected_identities))
    assert set(created_plates) == set(collected_plates)
    assert len(collected_plates) == len(set(collected_plates))

    joined_json = "\n".join(raw_payload_dump)
    for forbidden in (
        "template_encrypted",
        "template_b64",
        "visitor_photo_encrypted",
        "visitor_photo_b64",
        base64.b64encode(b"secret-face-binary-blob").decode("ascii"),
        base64.b64encode(b"secret-visitor-photo").decode("ascii"),
    ):
        assert forbidden not in joined_json

    # Incremental delta pull at first_watermark returns empty identities/vehicles until new update
    assert first_watermark is not None
    r_inc_empty = await client.get(
        "/api/v1/edge-sync/delta",
        headers=edge_hdrs,
        params={"since_utc": first_watermark, "limit": 10},
    )
    assert r_inc_empty.status_code == 200
    assert json.loads(r_inc_empty.text)["identities"] == []

    # Enroll one incremental vehicle and assert only that vehicle appears since watermark
    t_inc_veh = await _mint_ticket(client, admin_hdrs)
    r_new_veh = await client.post(
        "/api/v1/vehicles",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_inc_veh},
        json={
            "owner_identity_id": created_identity_ids[0],
            "plate_number": "TN38CD9999",
            "vehicle_category": VehicleCategory.TWO_WHEELER.value,
            "make_model": "Honda Activa",
            "color": "Grey",
            "rc_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "dl_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "insurance_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "puc_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "permit_valid_from": valid_from,
            "permit_valid_until": valid_until,
        },
    )
    assert r_new_veh.status_code == 201, r_new_veh.text

    r_inc_new = await client.get(
        "/api/v1/edge-sync/delta",
        headers=edge_hdrs,
        params={"since_utc": first_watermark, "limit": 10},
    )
    assert r_inc_new.status_code == 200
    inc_data = r_inc_new.json()
    assert [item["plate_number_normalized"] for item in inc_data["vehicles"]] == ["TN38CD9999"]
    assert inc_data["has_more"] is False


@pytest.mark.skipif(not _has_alembic(), reason="alembic package not installed")
def test_alembic_0009_upgrade_downgrade_and_schema_parity(tmp_path: Path) -> None:
    """Verify reversible Alembic 0001..0009 upgrade, 0009 downgrade, and full ORM parity."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    versions_dir = Path(__file__).resolve().parents[2] / "alembic" / "versions"
    filenames = (
        "0001_vault_devices_logs_audit.py",
        "0002_identities_hierarchy_and_permissions.py",
        "0003_lifecycle_reasons_and_qr_version.py",
        "0004_biometrics_visitors_rfid_ba.py",
        "0005_vehicles_documents_and_anpr_logs.py",
        "0006_adms_command_queue.py",
        "0007_security_watchdog_alerts.py",
        "0008_dynamic_policies_capabilities_and_rules.py",
        "0009_workstation_nodes_and_edge_sync.py",
    )
    modules: list[Any] = []
    for idx, fname in enumerate(filenames, start=1):
        spec = importlib.util.spec_from_file_location(f"m000{idx}_t12", versions_dir / fname)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0009.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in modules:
                    mod.upgrade()
        tables_at_head = set(inspect(engine).get_table_names())
        assert {"workstation_nodes", "edge_reconciled_events"}.issubset(tables_at_head)
        assert (
            set(Base.metadata.tables.keys())
            - {
                "workstation_nodes",
                "edge_reconciled_events",
                "backup_snapshots",
                "operator_biometric_credentials",
                "identity_documents",
                "software_releases",
                "pending_adms_devices",
                "dynamic_form_templates",
                "dynamic_form_template_versions",
                "form_field_attachments",
                "pass_card_templates",
                "station_unit_catalog",
                "station_sponsor_type_catalog",
            }
        ).issubset(tables_at_head)

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].downgrade()
        tables_after_down = set(inspect(engine).get_table_names())
        assert "workstation_nodes" not in tables_after_down
        assert "edge_reconciled_events" not in tables_after_down

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].upgrade()
        tables_reup = set(inspect(engine).get_table_names())
        assert {"workstation_nodes", "edge_reconciled_events"}.issubset(tables_reup)
    finally:
        engine.dispose()


async def test_island_evaluator_all_gates_rules_vehicles_visitors_and_http_guards(
    tmp_path: Path,
) -> None:
    """Exercise IslandEvaluator branches, edge HTTP/WS error paths & ADMS terminal modes."""
    hmac_key = "-".join(["island", "branch", "matrix", "hmac", "32", "bytes", "long!"])
    aes_key_b64 = base64.b64encode(b"E" * 32).decode("ascii")
    edge_settings = EdgeSettings(
        APP_ENV="test",
        WORKSTATION_CODE="WKS-G2-MAIN",
        ASSIGNED_GATE_ID="G2_MAIN",
        IS_HOT_STANDBY=True,
        LOCAL_DB_PATH=str(tmp_path / "edge_matrix.sqlite3"),
        AUTH_TOKEN_SECRET=hmac_key,
        MASTER_ENCRYPTION_KEY_B64=aes_key_b64,
    )
    edge_app = create_edge_app(settings=edge_settings)
    edge_store: EdgeStore = edge_app.state.edge_store
    await edge_store.initialize()

    tok_svc = TokenService(secret_key=hmac_key)
    sentry_tok, _ = tok_svc.issue_operator_token(
        operator_id=uuid4(),
        service_no="SENTRY-M1",
        rank="Cpl",
        full_name="MATRIX SENTRY",
        role=SystemRole.GATE_SENTRY,
        can_approve_passes=False,
    )
    viewer_tok, _ = tok_svc.issue_operator_token(
        operator_id=uuid4(),
        service_no="VIEW-M1",
        rank="Flt Lt",
        full_name="MATRIX VIEWER",
        role=SystemRole.COMMAND_VIEWER,
        can_approve_passes=False,
    )
    edge_node_tok, _ = tok_svc.issue_edge_node_token(
        node_id=uuid4(),
        workstation_code="WKS-G2-MAIN",
        assigned_gate_id="G2_MAIN",
        is_hot_standby=True,
    )
    g5_kiosk_tok, _ = tok_svc.issue_kiosk_display_token(
        gate_id="G5_TECH",
        issued_by_operator_id=uuid4(),
        issued_by_service_no="CMD-M1",
        workstation_label="Tech Gate TV",
    )
    sentry_hdrs = {"Authorization": f"Bearer {sentry_tok}"}
    viewer_hdrs = {"Authorization": f"Bearer {viewer_tok}"}
    edge_hdrs = {"Authorization": f"Bearer {edge_node_tok}"}
    g5_kiosk_hdrs = {"Authorization": f"Bearer {g5_kiosk_tok}"}

    now_utc = datetime.now(UTC)
    today_ist = datetime.now(_IST_TZ).date()
    valid_from = today_ist - timedelta(days=5)
    valid_until = today_ist + timedelta(days=90)

    # Seed rich offline delta snapshot directly onto NVMe store
    policy_bundle = EdgePolicyBundlePayload(
        active_policy=StationPolicyVersionResponse(
            version_no=2,
            policy_id=uuid4(),
            is_active=True,
            change_summary="Matrix policy",
            policy_payload=StationPolicyPayload(
                veteran_fast_track_enabled=True,
                veteran_fast_track_gates=["G2_MAIN"],
            ),
            created_by_service_no="CMD-ADMIN",
            created_at=now_utc,
        ),
        gate_capabilities=[
            GateCapabilityProfileResponse(
                gate_id="G2_MAIN",
                posture_level=GatePostureLevel.LEVEL_4_HIGH_ALERT,
                biometric_face_enabled=True,
                biometric_finger_enabled=True,
                rfid_card_enabled=False,
                anpr_enforcement_enabled=True,
                block_yellow_vehicles=True,
                tv_wall_broadcast_enabled=True,
                time_window_check_enabled=True,
                random_ba_check_pct=100,
                updated_by_service_no="CMD-ADMIN",
                updated_at=now_utc,
            ),
            GateCapabilityProfileResponse(
                gate_id="G5_TECH",
                posture_level=GatePostureLevel.LEVEL_2_DEGRADED_HARDWARE,
                biometric_face_enabled=True,
                biometric_finger_enabled=True,
                rfid_card_enabled=True,
                anpr_enforcement_enabled=False,
                block_yellow_vehicles=False,
                tv_wall_broadcast_enabled=True,
                time_window_check_enabled=False,
                random_ba_check_pct=0,
                updated_by_service_no="CMD-ADMIN",
                updated_at=now_utc,
            ),
        ],
        custom_rules=[
            CustomAccessRuleResponse(
                id=uuid4(),
                rule_code="RULE-DENY-PARTNER",
                display_name="Block Partner at G2",
                priority=10,
                is_enabled=True,
                target_scope=RuleTargetScope.PERSONNEL_PUNCH,
                conditions=RuleConditionSpec(
                    gate_ids=["G2_MAIN"],
                    categories=[StationCategory.PARTNER_AGENCY],
                ),
                effect_kind=RuleEffectKind.DENY_ACCESS,
                effect_value_int=None,
                rule_message="Partners prohibited at G2",
                valid_from=None,
                valid_until=None,
                created_by_service_no="CMD-ADMIN",
                updated_at=now_utc,
            ),
            CustomAccessRuleResponse(
                id=uuid4(),
                rule_code="RULE-BA-4W",
                display_name="BA Check 4W",
                priority=20,
                is_enabled=True,
                target_scope=RuleTargetScope.VEHICLE_ANPR,
                conditions=RuleConditionSpec(
                    gate_ids=["G2_MAIN"],
                    vehicle_categories=[VehicleCategory.FOUR_WHEELER],
                ),
                effect_kind=RuleEffectKind.REQUIRE_BA_CHECK_PROMPT,
                effect_value_int=None,
                rule_message="Mandatory BA check",
                valid_from=None,
                valid_until=None,
                created_by_service_no="CMD-ADMIN",
                updated_at=now_utc,
            ),
        ],
        access_windows=[
            GateAccessWindowResponse(
                id=uuid4(),
                window_code="NARROW_WIN",
                adms_timezone_id=2,
                display_name="Morning Narrow Window",
                start_time_ist=time(9, 0),
                end_time_ist=time(10, 0),
                allowed_weekdays=[0, 1, 2, 3, 4, 5, 6],
                allowed_gate_ids=["G2_MAIN"],
                is_active=True,
                updated_by_service_no="CMD-ADMIN",
                updated_at=now_utc,
                adms_command_preview="DATA UPDATE timezone ...",
            )
        ],
    )

    vet_id = uuid4()
    win_id = uuid4()
    exp_id = uuid4()
    part_id = uuid4()
    host_id = uuid4()
    veh_yel_id = uuid4()
    veh_blk_id = uuid4()
    veh_exp_id = uuid4()
    veh_spec_id = uuid4()
    vp_id = uuid4()

    delta = EdgeDeltaSnapshotResponse(
        server_watermark_utc=now_utc,
        active_policy_bundle=policy_bundle,
        devices=[
            DeviceResponse(
                id=uuid4(),
                serial_number="ESSL-SULUR-001",
                mac_address=None,
                display_name="Pass Desk",
                gate_id="PASS_SECTION",
                lane_type=LaneType.PEDESTRIAN,
                operational_mode=DeviceOperationalMode.ENROLLMENT_DESK,
                dock_state=DeviceDockState.OUTDOOR_MOUNTED,
                duplicate_cooldown_sec=60,
                last_known_ip="10.48.0.1",
                last_seen_at=now_utc,
                attlog_stamp="0",
                operlog_stamp="0",
                is_enabled=True,
                created_at=now_utc,
                updated_at=now_utc,
            ),
            DeviceResponse(
                id=uuid4(),
                serial_number="ESSL-SULUR-003",
                mac_address=None,
                display_name="Main Gate FRT",
                gate_id="G2_MAIN",
                lane_type=LaneType.PEDESTRIAN,
                operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                dock_state=DeviceDockState.OUTDOOR_MOUNTED,
                duplicate_cooldown_sec=60,
                last_known_ip="10.48.2.10",
                last_seen_at=now_utc,
                attlog_stamp="0",
                operlog_stamp="0",
                is_enabled=True,
                created_at=now_utc,
                updated_at=now_utc,
            ),
            DeviceResponse(
                id=uuid4(),
                serial_number="ESSL-SULUR-015",
                mac_address=None,
                display_name="Tech Handheld",
                gate_id="G5_TECH",
                lane_type=LaneType.PEDESTRIAN,
                operational_mode=DeviceOperationalMode.HANDHELD_ROAMING,
                dock_state=DeviceDockState.OFFLINE_ROAMING,
                duplicate_cooldown_sec=60,
                last_known_ip="10.48.5.15",
                last_seen_at=now_utc,
                attlog_stamp="0",
                operlog_stamp="0",
                is_enabled=True,
                created_at=now_utc,
                updated_at=now_utc,
            ),
            DeviceResponse(
                id=uuid4(),
                serial_number="ESSL-SULUR-099",
                mac_address=None,
                display_name="Dormant Reserve",
                gate_id="G2_MAIN",
                lane_type=LaneType.PEDESTRIAN,
                operational_mode=DeviceOperationalMode.DORMANT_STANDBY,
                dock_state=DeviceDockState.OUTDOOR_MOUNTED,
                duplicate_cooldown_sec=60,
                last_known_ip="10.48.2.99",
                last_seen_at=now_utc,
                attlog_stamp="0",
                operlog_stamp="0",
                is_enabled=True,
                created_at=now_utc,
                updated_at=now_utc,
            ),
        ],
        identities=[
            IdentityEdgeCacheItem(
                id=host_id,
                device_pin=100,
                display_pass_code=str(10001) + "-A",
                full_name="ACTIVE OFFICER",
                rank_or_title="Wg Cdr",
                category=StationCategory.IAF_SERVING,
                unit_or_org="43 WG",
                residency_type=ResidencyType.INSIDE_QUARTER,
                status=IdentityStatus.ACTIVE,
                pv_status=PoliceVerificationStatus.NOT_REQUIRED,
                valid_from=valid_from,
                valid_until=valid_until,
                presence_state=PresenceState.OUTSIDE,
                gate_permissions=[GatePermissionInput(gate_id="G2_MAIN")],
                updated_at=now_utc,
            ),
            IdentityEdgeCacheItem(
                id=vet_id,
                device_pin=102,
                display_pass_code="VET-" + "102",
                full_name="VETERAN MEMBER",
                category=StationCategory.EX_SERVICEMAN,
                residency_type=ResidencyType.OUTSIDE_CIVIL,
                status=IdentityStatus.ACTIVE,
                pv_status=PoliceVerificationStatus.NOT_REQUIRED,
                valid_from=valid_from,
                valid_until=valid_until,
                presence_state=PresenceState.OUTSIDE,
                gate_permissions=[GatePermissionInput(gate_id="G2_MAIN")],
                updated_at=now_utc,
            ),
            IdentityEdgeCacheItem(
                id=win_id,
                device_pin=103,
                display_pass_code="MES-WIN-" + "103",
                full_name="WINDOW WORKER",
                category=StationCategory.MES_WORKER,
                residency_type=ResidencyType.OUTSIDE_CIVIL,
                status=IdentityStatus.ACTIVE,
                pv_status=PoliceVerificationStatus.VERIFIED,
                valid_from=valid_from,
                valid_until=valid_until,
                presence_state=PresenceState.OUTSIDE,
                gate_permissions=[GatePermissionInput(gate_id="G2_MAIN", window_code="NARROW_WIN")],
                updated_at=now_utc,
            ),
            IdentityEdgeCacheItem(
                id=exp_id,
                device_pin=104,
                display_pass_code="EXP-" + "104",
                full_name="EXPIRED CIVILIAN",
                category=StationCategory.DEFENCE_CIVILIAN,
                residency_type=ResidencyType.OUTSIDE_CIVIL,
                status=IdentityStatus.ACTIVE,
                pv_status=PoliceVerificationStatus.NOT_REQUIRED,
                valid_from=today_ist - timedelta(days=30),
                valid_until=today_ist - timedelta(days=1),
                presence_state=PresenceState.OUTSIDE,
                gate_permissions=[GatePermissionInput(gate_id="G2_MAIN")],
                updated_at=now_utc,
            ),
            IdentityEdgeCacheItem(
                id=part_id,
                device_pin=105,
                display_pass_code="PRT-" + "105",
                full_name="PARTNER WORKER",
                category=StationCategory.PARTNER_AGENCY,
                residency_type=ResidencyType.OUTSIDE_CIVIL,
                status=IdentityStatus.ACTIVE,
                pv_status=PoliceVerificationStatus.VERIFIED,
                valid_from=valid_from,
                valid_until=valid_until,
                presence_state=PresenceState.OUTSIDE,
                gate_permissions=[GatePermissionInput(gate_id="G2_MAIN")],
                updated_at=now_utc,
            ),
        ],
        vehicles=[
            VehicleEdgeCacheItem(
                id=veh_yel_id,
                vehicle_pass_code=f"{31001}-C1",
                plate_number_normalized="TN38YE0001",
                plate_format=PlateFormat.CIVILIAN_HSRP,
                owner_identity_id=host_id,
                owner_status=IdentityStatus.ACTIVE,
                owner_valid_until=valid_until,
                vehicle_category=VehicleCategory.FOUR_WHEELER,
                make_model="Swift",
                color="White",
                rc_expiry=valid_until,
                dl_expiry=valid_until,
                insurance_expiry=today_ist + timedelta(days=5),
                puc_expiry=valid_until,
                permit_valid_from=valid_from,
                permit_valid_until=valid_until,
                status=VehicleStatus.ACTIVE,
                is_blacklisted=False,
                presence_state=PresenceState.OUTSIDE,
                updated_at=now_utc,
            ),
            VehicleEdgeCacheItem(
                id=veh_blk_id,
                vehicle_pass_code=f"{31001}-C2",
                plate_number_normalized="TN38BL0002",
                plate_format=PlateFormat.CIVILIAN_HSRP,
                owner_identity_id=host_id,
                owner_status=IdentityStatus.ACTIVE,
                owner_valid_until=valid_until,
                vehicle_category=VehicleCategory.FOUR_WHEELER,
                make_model="Alto",
                color="Black",
                rc_expiry=valid_until,
                dl_expiry=valid_until,
                insurance_expiry=valid_until,
                puc_expiry=valid_until,
                permit_valid_from=valid_from,
                permit_valid_until=valid_until,
                status=VehicleStatus.BLACKLISTED,
                is_blacklisted=True,
                presence_state=PresenceState.OUTSIDE,
                updated_at=now_utc,
            ),
            VehicleEdgeCacheItem(
                id=veh_exp_id,
                vehicle_pass_code=f"{31001}-C3",
                plate_number_normalized="TN38EX0003",
                plate_format=PlateFormat.CIVILIAN_HSRP,
                owner_identity_id=host_id,
                owner_status=IdentityStatus.ACTIVE,
                owner_valid_until=valid_until,
                vehicle_category=VehicleCategory.TWO_WHEELER,
                make_model="Pulsar",
                color="Blue",
                rc_expiry=today_ist - timedelta(days=2),
                dl_expiry=valid_until,
                insurance_expiry=valid_until,
                puc_expiry=valid_until,
                permit_valid_from=valid_from,
                permit_valid_until=valid_until,
                status=VehicleStatus.ACTIVE,
                is_blacklisted=False,
                presence_state=PresenceState.OUTSIDE,
                updated_at=now_utc,
            ),
            VehicleEdgeCacheItem(
                id=veh_spec_id,
                vehicle_pass_code=f"{31001}-C4",
                plate_number_normalized="IAFPLANT01",
                plate_format=PlateFormat.SPECIAL_INSTITUTIONAL,
                owner_identity_id=host_id,
                owner_status=IdentityStatus.ACTIVE,
                owner_valid_until=valid_until,
                vehicle_category=VehicleCategory.EMERGENCY_CONVOY,
                make_model="Fire Tender",
                color="Red",
                rc_expiry=valid_until,
                dl_expiry=valid_until,
                insurance_expiry=valid_until,
                puc_expiry=valid_until,
                permit_valid_from=valid_from,
                permit_valid_until=valid_until,
                status=VehicleStatus.ACTIVE,
                is_blacklisted=False,
                presence_state=PresenceState.INSIDE,
                updated_at=now_utc,
            ),
        ],
        visitor_passes=[
            VisitorPassEdgeCacheItem(
                id=vp_id,
                pass_number=f"VIS-20261207-{55:04d}",
                visitor_full_name="VISITOR EDGE",
                assigned_zone=SecurityZone.DOMESTIC_GREEN,
                host_identity_id=host_id,
                host_quarter_or_unit="43 WG",
                rfid_card_number=55,
                purpose_of_visit="Maintenance",
                checked_in_gate_id="G2_MAIN",
                valid_from=now_utc - timedelta(hours=1),
                valid_until=now_utc + timedelta(hours=4),
                status=VisitorPassStatus.CHECKED_IN_ACTIVE,
                updated_at=now_utc,
            )
        ],
        rfid_cards=[
            RfidCardResponse(
                card_number=55,
                card_label="RFID-055",
                hardware_rfid_uid="A5F00037",
                color_batch=RfidCardColorBatch.PINK_DOMESTIC,
                allowed_zone=SecurityZone.DOMESTIC_GREEN,
                status=RfidCardStatus.ISSUED,
                current_visitor_pass_id=vp_id,
                updated_at=now_utc,
            )
        ],
    )
    await edge_store.apply_delta_snapshot(delta)

    transport = httpx.ASGITransport(app=edge_app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://edge-matrix.local",
    ) as client:
        # ADMS protocol edge modes + error routes
        assert (
            await client.post(
                "/iclock/cdata",
                params={"SN": "ESSL-SULUR-003", "table": "OPTIONS"},
                content="",
            )
        ).text == "OK"
        assert (
            await client.post(
                "/iclock/cdata",
                params={"SN": "ESSL-SULUR-003", "table": "OPERLOG", "Stamp": "7"},
                content="OPLOG 1\n",
            )
        ).text == "OK: 1"
        assert (await client.get("/iclock/getrequest", params={"SN": "BAD-SN"})).status_code == 403
        assert (
            await client.post("/iclock/devicecmd", params={"SN": "BAD-SN"}, content="X")
        ).status_code == 403
        assert (
            await client.post(
                "/iclock/cdata",
                params={"SN": "BAD-SN", "table": "ATTLOG"},
                content="102\t2026-12-07 12:00:00\t0\t15\n",
            )
        ).status_code == 403

        # Enrollment desk & dormant standby terminals + unregistered pin + veteran/window/expired
        assert (
            await client.post(
                "/iclock/cdata",
                params={"SN": "ESSL-SULUR-001", "table": "ATTLOG"},
                content="102\t2026-12-07 12:00:00\t0\t15\n",
            )
        ).text == "OK: 1"
        assert (
            await client.post(
                "/iclock/cdata",
                params={"SN": "ESSL-SULUR-099", "table": "ATTLOG"},
                content="102\t2026-12-07 12:00:00\t0\t15\n",
            )
        ).text == "OK: 1"
        assert (
            await client.post(
                "/iclock/cdata",
                params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
                content=(
                    "999999\t2026-12-07 12:00:00\t0\t15\n"
                    "102\t2026-12-07 12:00:05\t0\t15\n"
                    "103\t2026-12-07 22:30:00\t0\t15\n"
                    "104\t2026-12-07 12:00:10\t0\t15\n"
                    "105\t2026-12-07 12:00:15\t0\t15\n"
                    "100\t2026-12-07 12:00:20\t0\t2\n"
                    "100\t2026-12-07 12:00:25\t0\t4\n"
                    "badline\n"
                ),
            )
        ).text == "OK: 6"
        assert (
            await client.post(
                "/iclock/cdata",
                params={"SN": "ESSL-SULUR-015", "table": "ATTLOG"},
                content="103\t2026-12-07 22:30:00\t0\t15\n",
            )
        ).text == "OK: 1"

        # ANPR variants: high-alert Yellow block at G2, degraded bypass at G5, blacklist, expired
        r_yel_g2 = await client.post(
            "/api/v1/edge/anpr-event",
            headers=edge_hdrs,
            json={"raw_plate_text": "TN38YE0001", "gate_id": "G2_MAIN"},
        )
        assert r_yel_g2.status_code == 200
        assert r_yel_g2.json()["movement_decision"] == PunchDecision.DENIED_EXPIRED.value

        r_yel_g5 = await client.post(
            "/api/v1/edge/anpr-event",
            headers=sentry_hdrs,
            json={"raw_plate_text": "TN38YE0001", "gate_id": "G5_TECH"},
        )
        assert r_yel_g5.status_code == 200
        assert r_yel_g5.json()["movement_decision"] == PunchDecision.ACCEPTED_IN.value

        r_blk = await client.post(
            "/api/v1/edge/anpr-event",
            headers=sentry_hdrs,
            json={"raw_plate_text": "TN38BL0002", "gate_id": "G2_MAIN"},
        )
        assert r_blk.json()["movement_decision"] == PunchDecision.DENIED_SUSPENDED.value

        r_exp = await client.post(
            "/api/v1/edge/anpr-event",
            headers=sentry_hdrs,
            json={"raw_plate_text": "TN38EX0003", "gate_id": "G2_MAIN"},
        )
        assert r_exp.json()["movement_decision"] == PunchDecision.DENIED_EXPIRED.value

        r_unk = await client.post(
            "/api/v1/edge/anpr-event",
            headers=sentry_hdrs,
            json={"raw_plate_text": "TN38UN9999", "gate_id": "G2_MAIN"},
        )
        assert r_unk.json()["movement_decision"] == PunchDecision.DENIED_GATE_UNAUTHORIZED.value

        r_bad_plate = await client.post(
            "/api/v1/edge/anpr-event",
            headers=sentry_hdrs,
            json={"raw_plate_text": "!!!", "gate_id": "G2_MAIN"},
        )
        assert r_bad_plate.status_code == 422

        # Manual checkout for SPECIAL_INSTITUTIONAL vehicle + VISITOR_PASS + error responses
        r_mc_veh = await client.post(
            "/api/v1/edge/manual-checkout",
            headers=sentry_hdrs,
            json={
                "subject_kind": ManualCheckoutSubjectKind.VEHICLE.value,
                "subject_id": str(veh_spec_id),
                "gate_id": "G2_MAIN",
                "reason_note": "Convoy fire tender departed",
            },
        )
        assert r_mc_veh.status_code == 200
        assert r_mc_veh.json()["resulting_state"] == PresenceState.OUTSIDE.value

        assert (
            await client.post(
                "/api/v1/edge/manual-checkout",
                headers=sentry_hdrs,
                json={
                    "subject_kind": ManualCheckoutSubjectKind.VEHICLE.value,
                    "subject_id": str(veh_spec_id),
                    "gate_id": "G2_MAIN",
                    "reason_note": "Duplicate checkout check",
                },
            )
        ).status_code == 409

        r_mc_vp = await client.post(
            "/api/v1/edge/manual-checkout",
            headers=sentry_hdrs,
            json={
                "subject_kind": ManualCheckoutSubjectKind.VISITOR_PASS.value,
                "subject_id": str(vp_id),
                "gate_id": "G2_MAIN",
                "reason_note": "Manual visitor pass exit",
            },
        )
        assert r_mc_vp.status_code == 200
        assert r_mc_vp.json()["rfid_card_released"] == 55

        # Already checked out visitor -> 409; missing visitor -> 404
        assert (
            await client.post(
                f"/api/v1/edge/visitors/{vp_id}/checkout",
                headers=sentry_hdrs,
                json={"notes": "Already out"},
            )
        ).status_code == 409
        assert (
            await client.post(
                f"/api/v1/edge/visitors/{uuid4()}/checkout",
                headers=sentry_hdrs,
                json={},
            )
        ).status_code == 404

        # Visitor BA check positive test (missing visitor -> 404; missing identity -> 404)
        assert (
            await client.post(
                "/api/v1/edge/ba-checks",
                headers=sentry_hdrs,
                json={
                    "gate_id": "G2_MAIN",
                    "analyzer_serial_no": "ALCO-1",
                    "subject_visitor_pass_id": str(uuid4()),
                    "bac_mg_per_100ml": 25.0,
                    "result": BreathalyzerResult.FAIL_POSITIVE_BAC.value,
                },
            )
        ).status_code == 404

        # Auth guards on edge HTTP & WebSocket routes
        assert (await client.post("/api/v1/edge/anpr-event", json={})).status_code == 401
        assert (
            await client.post(
                "/api/v1/edge/anpr-event",
                headers=viewer_hdrs,
                json={"raw_plate_text": "TN38YE0001", "gate_id": "G2_MAIN"},
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/edge/manual-checkout",
                headers=viewer_hdrs,
                json={
                    "subject_kind": ManualCheckoutSubjectKind.IDENTITY.value,
                    "subject_id": str(host_id),
                    "gate_id": "G2_MAIN",
                    "reason_note": "Denied role check",
                },
            )
        ).status_code == 403
        assert (
            await client.get("/api/v1/edge/gates/G2_MAIN/wall-state", headers=g5_kiosk_hdrs)
        ).status_code == 403

    async with _AsgiWsProbe(
        edge_app,
        "/ws/edge/gates/G2_MAIN/wall",
        f"token={g5_kiosk_tok}",
    ) as wrong_gate_ws:
        assert wrong_gate_ws.accepted is False
        assert wrong_gate_ws.close_code == 1008

    async with _AsgiWsProbe(edge_app, "/ws/edge/gates/G2_MAIN/wall", "") as no_tok_ws:
        assert no_tok_ws.accepted is False
        assert no_tok_ws.close_code == 1008


async def test_edge_store_delta_replaces_recreated_unique_records(
    tmp_path: Path,
) -> None:
    """Re-onboarded records reusing unique keys with a new UUID must upsert cleanly."""
    key_b64 = base64.b64encode(b"k" * 32).decode("ascii")
    store = EdgeStore(
        db_path=tmp_path / "unique_replace.sqlite3",
        workstation_code="WKS-G2-MAIN",
        vault=CryptoVault(active_key_id="k1", active_key_b64=key_b64),
    )
    await store.initialize()

    now_utc = datetime.now(UTC)
    today = now_utc.date()
    policy_bundle = EdgePolicyBundlePayload(
        active_policy=StationPolicyVersionResponse(
            version_no=1,
            policy_id=uuid4(),
            is_active=True,
            change_summary="Baseline",
            policy_payload=StationPolicyPayload(),
            created_by_service_no="CMD-ADMIN-1",
            created_at=now_utc,
        )
    )

    old_dev_id, new_dev_id = uuid4(), uuid4()
    old_person_id, new_person_id = uuid4(), uuid4()
    old_veh_id, new_veh_id = uuid4(), uuid4()
    old_vp_id, new_vp_id = uuid4(), uuid4()
    person_code = "-".join(["IAF", "1001"])
    veh_code = f"{person_code}.C1"
    vp_code = "-".join(["VIS", "0001"])

    def _make_delta(
        dev_id: Any,
        person_id: Any,
        veh_id: Any,
        vp_id: Any,
        dev_name: str,
    ) -> EdgeDeltaSnapshotResponse:
        return EdgeDeltaSnapshotResponse(
            server_watermark_utc=now_utc,
            active_policy_bundle=policy_bundle,
            devices=[
                DeviceResponse(
                    id=dev_id,
                    serial_number="HHB5262900024",
                    mac_address=None,
                    display_name=dev_name,
                    gate_id="G2_MAIN",
                    lane_type=LaneType.PEDESTRIAN,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    dock_state=DeviceDockState.OUTDOOR_MOUNTED,
                    duplicate_cooldown_sec=30,
                    last_known_ip="192.168.137.50",
                    last_seen_at=now_utc,
                    attlog_stamp="0",
                    operlog_stamp="0",
                    is_enabled=True,
                    created_at=now_utc,
                    updated_at=now_utc,
                )
            ],
            identities=[
                IdentityEdgeCacheItem(
                    id=person_id,
                    device_pin=1001,
                    display_pass_code=person_code,
                    full_name=f"User {dev_name}",
                    category=StationCategory.IAF_SERVING,
                    residency_type=ResidencyType.INSIDE_QUARTER,
                    status=IdentityStatus.ACTIVE,
                    pv_status=PoliceVerificationStatus.NOT_REQUIRED,
                    valid_from=today,
                    valid_until=today + timedelta(days=30),
                    presence_state=PresenceState.OUTSIDE,
                    gate_permissions=[],
                    updated_at=now_utc,
                )
            ],
            vehicles=[
                VehicleEdgeCacheItem(
                    id=veh_id,
                    vehicle_pass_code=veh_code,
                    plate_number_normalized="TN38AA1234",
                    plate_format=PlateFormat.CIVILIAN_HSRP,
                    owner_identity_id=person_id,
                    vehicle_category=VehicleCategory.FOUR_WHEELER,
                    make_model="Honda City",
                    color="White",
                    permit_valid_from=today,
                    permit_valid_until=today + timedelta(days=30),
                    status=VehicleStatus.ACTIVE,
                    is_blacklisted=False,
                    presence_state=PresenceState.OUTSIDE,
                    updated_at=now_utc,
                )
            ],
            visitor_passes=[
                VisitorPassEdgeCacheItem(
                    id=vp_id,
                    pass_number=vp_code,
                    visitor_full_name="Guest Visitor",
                    assigned_zone=SecurityZone.DOMESTIC_GREEN,
                    granular_subzones=[],
                    host_identity_id=person_id,
                    host_quarter_or_unit="43 WG",
                    purpose_of_visit="Official",
                    checked_in_gate_id="G2_MAIN",
                    valid_from=now_utc,
                    valid_until=now_utc + timedelta(hours=4),
                    status=VisitorPassStatus.CHECKED_IN_ACTIVE,
                    updated_at=now_utc,
                )
            ],
            has_more=False,
        )

    await store.apply_delta_snapshot(
        _make_delta(old_dev_id, old_person_id, old_veh_id, old_vp_id, "Old FRT")
    )
    await store.apply_delta_snapshot(
        _make_delta(new_dev_id, new_person_id, new_veh_id, new_vp_id, "Replaced FRT")
    )

    assert await store.get_device_by_serial("HHB5262900024") is not None
    dev_after = await store.get_device_by_serial("HHB5262900024")
    assert dev_after is not None and dev_after.id == new_dev_id
    id_after = await store.get_identity_by_code_or_pin("1001")
    assert id_after is not None and id_after.id == new_person_id
    veh_after = await store.get_vehicle_by_plate("TN38AA1234")
    assert veh_after is not None and veh_after.id == new_veh_id


async def test_core_and_worker_gate_recent_punches_pagination(
    core_edge_env: tuple[FastAPI, InfraManager, httpx.AsyncClient],
    tmp_path: Path,
) -> None:
    """Verify Core + EdgeSyncWorker gate-filtered recent punch-in pagination and fetch-more."""
    _, infra, client = core_edge_env
    admin_tok = await _login_token(client, "CMD-ADMIN", "CmdAdmin!123")
    admin_hdrs = {"Authorization": f"Bearer {admin_tok}"}

    async with infra.session_factory() as session:
        now_utc = datetime.now(UTC)
        ids = [uuid4(), uuid4(), uuid4()]
        for idx, uid in enumerate(ids):
            session.add(
                GateTransaction(
                    event_uid=f"evt-pg-{idx}",
                    event_time=now_utc - timedelta(minutes=10 - idx),
                    device_serial="ESSL-G2-MAIN-01",
                    device_display_name="G2 Main FRT",
                    gate_id="G2_MAIN" if idx < 2 else "G5_TECH",
                    device_pin=7001 + idx,
                    verify_method=VerificationMethod.FACE,
                    decision=PunchDecision.ACCEPTED_IN,
                    resulting_presence=PresenceState.INSIDE,
                    identity_id=uid,
                    service_no_snapshot=f"IAF-700{idx}",
                    full_name_snapshot=f"Paged User {idx}",
                    category_snapshot="IAF_SERVING",
                )
            )
        # Add an ACCEPTED_OUT row on G2_MAIN that entry_only=true must skip
        session.add(
            GateTransaction(
                event_uid="evt-pg-exit",
                event_time=now_utc + timedelta(seconds=10),
                device_serial="ESSL-G2-MAIN-01",
                device_display_name="G2 Main FRT",
                gate_id="G2_MAIN",
                device_pin=7099,
                verify_method=VerificationMethod.FACE,
                decision=PunchDecision.ACCEPTED_OUT,
                resulting_presence=PresenceState.OUTSIDE,
                identity_id=uuid4(),
                service_no_snapshot="IAF-7099",
                full_name_snapshot="Exit Only User",
                category_snapshot="IAF_SERVING",
            )
        )
        await session.commit()

    p1_resp = await client.get(
        "/api/v1/edge-sync/recent-punches",
        headers=admin_hdrs,
        params={"gate_id": "G2_MAIN", "limit": 1, "offset": 0, "entry_only": True},
    )
    assert p1_resp.status_code == 200
    p1 = p1_resp.json()
    assert p1["gate_id"] == "G2_MAIN"
    assert p1["total_count"] == 2
    assert p1["has_more"] is True
    assert len(p1["items"]) == 1

    p2_resp = await client.get(
        "/api/v1/edge-sync/recent-punches",
        headers=admin_hdrs,
        params={"gate_id": "G2_MAIN", "limit": 1, "offset": 1, "entry_only": True},
    )
    assert p2_resp.status_code == 200
    assert p2_resp.json()["has_more"] is False
    assert len(p2_resp.json()["items"]) == 1

    # Exercise EdgeSyncWorker Core fetch-more path against ASGI Core app
    key_b64 = base64.b64encode(b"z" * 32).decode("ascii")
    edge_store = EdgeStore(
        db_path=tmp_path / "worker_pg.sqlite3",
        workstation_code="WKS-G2-MAIN",
        vault=CryptoVault(active_key_id="k1", active_key_b64=key_b64),
    )
    await edge_store.initialize()
    edge_cfg = EdgeSettings(
        WORKSTATION_CODE="WKS-G2-MAIN",
        ASSIGNED_GATE_ID="G2_MAIN",
        CORE_SERVER_URL="http://edge-unit.local",
        EDGE_NODE_TOKEN=admin_tok,
        LOCAL_DB_PATH=str(tmp_path / "worker_pg.sqlite3"),
        MASTER_ENCRYPTION_KEY_B64=key_b64,
        AUTH_TOKEN_SECRET="-".join(["secret"] * 8),
    )
    worker = EdgeSyncWorker(settings=edge_cfg, store=edge_store, http_client=client)
    first_page = await worker.list_recent_punches_page(
        gate_id="G2_MAIN", limit=1, offset=0, entry_only=True, refresh_from_core=True
    )
    assert first_page.has_more is True
    second_page = await worker.list_recent_punches_page(
        gate_id="G2_MAIN", limit=1, offset=1, entry_only=True, refresh_from_core=False
    )
    assert len(second_page.items) == 1
    assert second_page.items[0].identity_id != first_page.items[0].identity_id

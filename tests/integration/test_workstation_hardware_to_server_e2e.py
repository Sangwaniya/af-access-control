"""End-to-end Workstation Hardware Bridge -> ML110 Server & Offline Failover tests (T-14)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, MutableMapping, Sequence
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.identity import IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.vehicle import VehicleGateLog
from core_server.models.visitor_rfid import BreathalyzerCheck
from edge_agent.config import EdgeSettings
from edge_agent.edge_store import EdgeStore
from edge_agent.main import create_edge_app
from edge_agent.sync_worker import EdgeSyncWorker
from shared_contracts.enums import (
    AdmsCommandVerb,
    BreathalyzerResult,
    DeviceOperationalMode,
    EdgeOperatingMode,
    EnrollmentModule,
    IdentityStatus,
    LaneType,
    ResidencyType,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VerificationMethod,
    WallEventKind,
)
from shared_contracts.schemas import APPROVER_ACTION_PASS, APPROVER_ACTION_POLICY_GOVERNANCE

_IST_TZ = ZoneInfo("Asia/Kolkata")
_SHARED_SIGNING_KEY = "-".join(["t14", "e2e", "shared", "hmac", "secret", "at", "least", "32b!"])


class _AsgiEdgeWallWsClient:
    """In-process ASGI WebSocket client attached to afs-edge-agent local TV stream."""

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
            "client": ("127.0.0.1", 53110),
            "server": ("127.0.0.1", 8085),
            "subprotocols": [],
            "state": {},
        }
        self._task: asyncio.Task[None] | None = None
        self.accepted = False

    async def __aenter__(self) -> _AsgiEdgeWallWsClient:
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
        return self

    async def receive_json(self) -> dict[str, Any]:
        async with asyncio.timeout(3.0):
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


class _SpyTransport(httpx.AsyncBaseTransport):
    """Records all upstream HTTP paths and request bodies forwarded to ML110."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner
        self.recorded_requests: list[tuple[str, str, bytes]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = request.content if request.content else b""
        self.recorded_requests.append((request.method, request.url.path, body))
        return await self._inner.handle_async_request(request)


class _BrokenLanTransport(httpx.AsyncBaseTransport):
    """Simulates a severed fiber link to ML110."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Fiber link severed", request=request)


class _ProgrammableAdbRunner:
    """Mock ADB runner returning configurable live BAC readings."""

    def __init__(self, bac_value: float) -> None:
        self.bac_value = bac_value

    async def run(self, args: Sequence[str], *, timeout_sec: float) -> tuple[int, bytes, bytes]:
        del timeout_sec
        if args == ["devices", "-l"]:
            return (0, b"List of devices attached\nSC806MAIN01 device model:SC806\n", b"")
        if len(args) >= 3 and args[2] == "shell":
            return (
                0,
                b"1733570000 4096\n  level: 95\n  USB powered: true\nCLK:2026-12-07 17:45:00\n",
                b"",
            )
        if (
            len(args) >= 5
            and args[2:4] == ["exec-out", "cat"]
            and args[4] == "/sdcard/user/afs_live_capture.json"
        ):
            payload = json.dumps(
                {
                    "value": self.bac_value,
                    "unit": "mg/100mL",
                    "test_mode": "Auto",
                    "device_no": "A602405",
                    "date": "2026/12/07",
                    "time": "17:45:00",
                }
            ).encode("utf-8")
            return (0, payload, b"")
        return (1, b"", b"unsupported mock command")


@pytest.fixture
async def e2e_hw_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[FastAPI, InfraManager, httpx.AsyncClient, _SpyTransport, Settings]]:
    """Boot ML110 Core Server with spy transport and seeded operators."""
    core_db_path = tmp_path / "ml110_hw_e2e.db"
    core_settings = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{core_db_path.as_posix()}",
        AUTH_TOKEN_SECRET=_SHARED_SIGNING_KEY,
    )
    infra = InfraManager(core_settings)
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

    core_app = create_app(settings=core_settings, infra=infra)
    spy_transport = _SpyTransport(httpx.ASGITransport(app=core_app))
    try:
        async with httpx.AsyncClient(
            transport=spy_transport,
            base_url="http://ml110-core.local",
        ) as core_client:
            yield (core_app, infra, core_client, spy_transport, core_settings)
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


async def test_workstation_hardware_online_push_and_fiber_cut_failover_e2e(
    e2e_hw_env: tuple[FastAPI, InfraManager, httpx.AsyncClient, _SpyTransport, Settings],
    tmp_path: Path,
) -> None:
    """Verify online local-to-ML110 hardware push AND offline fiber-cut outbox reconciliation."""
    _core_app, infra, core_client, spy_transport, core_settings = e2e_hw_env
    admin_tok = await _login(core_client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_tok = await _login(core_client, "SENTRY-01", "Sentry!123")
    admin_hdrs = {"Authorization": f"Bearer {admin_tok}"}
    sentry_hdrs = {"Authorization": f"Bearer {sentry_tok}"}

    # 1. Provision Desk FRT, Main Gate FRT, Officer, Vehicle & Workers W1/W2
    for serial, gate_id, name, mode, ip in (
        (
            "ESSL-SULUR-001",
            "PASS_SECTION",
            "Pass Gate Desk FRT",
            DeviceOperationalMode.ENROLLMENT_DESK,
            "10.48.0.1",
        ),
        (
            "ESSL-SULUR-003",
            "G2_MAIN",
            "Main Gate In FRT",
            DeviceOperationalMode.BIDIRECTIONAL_GATE,
            "10.48.2.103",
        ),
    ):
        r_dev = await core_client.post(
            "/api/v1/devices",
            headers=admin_hdrs,
            json={
                "serial_number": serial,
                "display_name": name,
                "gate_id": gate_id,
                "lane_type": LaneType.PEDESTRIAN.value,
                "operational_mode": mode.value,
                "duplicate_cooldown_sec": 60,
                "last_known_ip": ip,
            },
        )
        assert r_dev.status_code == 201, r_dev.text

    today_ist = datetime.now(_IST_TZ).date()
    valid_from = (today_ist - timedelta(days=1)).isoformat()
    valid_until = (today_ist + timedelta(days=180)).isoformat()

    t_off = await _mint_ticket(core_client, admin_hdrs)
    r_off = await core_client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_off},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "28491-F",
            "rank_or_title": "Wg Cdr",
            "full_name": "RAJESH SHARMA",
            "unit_or_org": "43 WING",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_off.status_code == 201, r_off.text
    officer = r_off.json()

    t_veh = await _mint_ticket(core_client, admin_hdrs)
    r_veh = await core_client.post(
        "/api/v1/vehicles",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_veh},
        json={
            "owner_identity_id": officer["id"],
            "plate_number": "TN38BZ4512",
            "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
            "make_model": "Honda City",
            "color": "White",
            "rc_expiry": (today_ist + timedelta(days=240)).isoformat(),
            "dl_expiry": (today_ist + timedelta(days=240)).isoformat(),
            "insurance_expiry": (today_ist + timedelta(days=240)).isoformat(),
            "puc_expiry": (today_ist + timedelta(days=240)).isoformat(),
            "permit_valid_from": valid_from,
            "permit_valid_until": valid_until,
        },
    )
    assert r_veh.status_code == 201, r_veh.text

    t_sup = await _mint_ticket(core_client, admin_hdrs)
    r_sup = await core_client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_sup},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES-SUP",
            "service_or_emp_no": "104",
            "full_name": "SUPERVISOR ONE ZERO FOUR",
            "unit_or_org": "MES SULUR",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_sup.status_code == 201, r_sup.text
    sup = r_sup.json()

    workers: list[dict[str, Any]] = []
    for name in ("WORKER ONE", "WORKER TWO"):
        t_w = await _mint_ticket(core_client, admin_hdrs)
        r_w = await core_client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_w},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "parent_contractor_id": sup["id"],
                "full_name": name,
                "unit_or_org": "MES SULUR",
                "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
                "valid_from": valid_from,
                "valid_until": valid_until,
                "gate_permissions": [{"gate_id": "G2_MAIN"}],
            },
        )
        assert r_w.status_code == 201, r_w.text
        workers.append(r_w.json())
    w1, w2 = workers[0], workers[1]

    # Mint kiosk token & register WKS-G2-MAIN
    t_kiosk = await _mint_ticket(core_client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    kiosk_tok = str(
        (
            await core_client.post(
                "/api/v1/auth/kiosk-display-token",
                headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_kiosk},
                json={
                    "gate_id": "G2_MAIN",
                    "ttl_days": 30,
                    "workstation_label": "Main Gate 55-inch HDMI-2 TV",
                },
            )
        ).json()["kiosk_token"]
    )
    t_wks = await _mint_ticket(core_client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_wks = await core_client.post(
        "/api/v1/edge-sync/nodes/register",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_wks},
        json={
            "workstation_code": "WKS-G2-MAIN",
            "display_name": "Main Gate Workstation",
            "assigned_gate_id": "G2_MAIN",
            "is_hot_standby": True,
        },
    )
    assert r_wks.status_code == 200, r_wks.text
    edge_token = str(r_wks.json()["edge_node_token"])

    # 2. Boot WKS-G2-MAIN with all 3 local hardware bridges enabled & sync online
    adb_mock = _ProgrammableAdbRunner(bac_value=45.0)
    edge_settings = EdgeSettings(
        APP_ENV="test",
        WORKSTATION_CODE="WKS-G2-MAIN",
        ASSIGNED_GATE_ID="G2_MAIN",
        IS_HOT_STANDBY=True,
        LOCAL_DB_PATH=str(tmp_path / "nvme_edge" / "edge_cache.sqlite3"),
        STORAGE_SSD_PATH=str(tmp_path),
        CORE_SERVER_URL="http://ml110-core.local",
        EDGE_NODE_TOKEN=edge_token,
        AUTH_TOKEN_SECRET=_SHARED_SIGNING_KEY,
        MASTER_ENCRYPTION_KEY_B64=core_settings.MASTER_ENCRYPTION_KEY_B64,
        ACTIVE_KEY_ID=core_settings.ACTIVE_KEY_ID,
        ENABLE_LOCAL_QR_READER=True,
        ENABLE_LOCAL_ADB_BA=True,
        ENABLE_LOCAL_ANPR=True,
        ANPR_CAMERA_IDS=["G2_CAM_ENTRY_FRONT", "G2_CAM_ENTRY_REAR"],
    )
    edge_app = create_edge_app(
        settings=edge_settings,
        sync_client=core_client,
        adb_runner=adb_mock,
    )
    edge_store: EdgeStore = edge_app.state.edge_store
    sync_worker: EdgeSyncWorker = edge_app.state.sync_worker
    await edge_store.initialize()

    sync_report = await sync_worker.run_sync_cycle()
    assert sync_report.operating_mode is EdgeOperatingMode.ONLINE_SYNCED

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=edge_app),
        base_url="http://127.0.0.1:8085",
    ) as edge_client:
        # Verify same-origin SPA & safe CORS headers
        spa_resp = await edge_client.get("/", headers={"Origin": "http://127.0.0.1:8085"})
        assert spa_resp.status_code == 200
        assert "text/html" in spa_resp.headers["content-type"]
        assert spa_resp.headers.get("access-control-allow-origin") == "http://127.0.0.1:8085"

        evil_resp = await edge_client.get(
            "/api/v1/edge/hardware/capabilities",
            headers={**sentry_hdrs, "Origin": "https://evil.example.com"},
        )
        assert evil_resp.status_code == 200
        assert "access-control-allow-origin" not in evil_resp.headers

        # === PHASE A: ONLINE LOCAL-TO-SERVER FLOW ===
        spy_transport.recorded_requests.clear()
        sample_aadhaar = "".join(["9988", "7766", "5544"])
        raw_visitor_qr = (
            f'<PrintLetterBarcodeData uid="{sample_aadhaar}" name="Karthik Subramanian" '
            'gender="M" yob="1991" vtc="Sulur" dist="Coimbatore" state="Tamil Nadu"/>'
        )
        qr_resp = await edge_client.post(
            "/api/v1/edge/hardware/qr/decode",
            headers=sentry_hdrs,
            json={"raw_qr_payload": raw_visitor_qr, "strict_mode": False},
        )
        assert qr_resp.status_code == 200, qr_resp.text
        qr_data = qr_resp.json()
        assert qr_data["demographics"]["full_name"] == "Karthik Subramanian"
        assert qr_data["id_redaction_marker"] == "[Aadhaar Redacted]"
        assert sample_aadhaar not in qr_resp.text

        # Assert core_server NEVER received /parse-offline-qr or raw QR bytes
        for _method, path, body in spy_transport.recorded_requests:
            assert "/parse-offline-qr" not in path
            assert sample_aadhaar.encode("ascii") not in body
            assert b"PrintLetterBarcodeData" not in body

        # Trigger ADB BA Check (45.0 mg/100mL) on W1 -> immediately suspends on BOTH WKS and ML110
        ba_w1_resp = await edge_client.post(
            "/api/v1/edge/hardware/ba/capture-and-submit",
            headers=sentry_hdrs,
            json={"subject_identity_id": w1["id"]},
        )
        assert ba_w1_resp.status_code == 201, ba_w1_resp.text
        assert ba_w1_resp.json()["result"] == BreathalyzerResult.FAIL_POSITIVE_BAC.value
        assert ba_w1_resp.json()["auto_suspended_access"] is True
        assert ba_w1_resp.json()["subject_new_status"] == IdentityStatus.SUSPENDED.value

        # Verify W1 suspended locally & on ML110 immediately with ADMS delete queued
        w1_local = await edge_store.get_identity_by_id(UUID(w1["id"]))
        assert w1_local is not None and w1_local.status is IdentityStatus.SUSPENDED
        assert await edge_store.count_pending_outbox() == 0

        async with infra.session_factory() as session:
            w1_db = (
                await session.execute(
                    select(IdentityProfile).where(IdentityProfile.id == UUID(w1["id"]))
                )
            ).scalar_one()
            assert w1_db.status is IdentityStatus.SUSPENDED
            del_cmds = (
                (
                    await session.execute(
                        select(DeviceCommandQueue).where(
                            DeviceCommandQueue.identity_id == UUID(w1["id"]),
                            DeviceCommandQueue.command_verb == AdmsCommandVerb.USERINFO_DELETE,
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(del_cmds) >= 1

        # Local Edge ANPR detection (TN38BZ4512) -> TV WS + ML110 VehicleGateLog
        async with _AsgiEdgeWallWsClient(
            edge_app,
            "/ws/edge/gates/G2_MAIN/wall",
            query_string=f"token={kiosk_tok}",
        ) as wall_ws:
            assert wall_ws.accepted
            initial_hb = await wall_ws.receive_json()
            assert initial_hb["event_kind"] == WallEventKind.HEARTBEAT_STATE.value

            t_anpr_1 = datetime(2026, 12, 7, 17, 50, 0, tzinfo=ZoneInfo("UTC"))
            anpr_1 = await edge_client.post(
                "/api/v1/edge/hardware/anpr/ingest",
                headers=sentry_hdrs,
                json={
                    "raw_plate_text": "TN38BZ4512",
                    "gate_id": "G2_MAIN",
                    "camera_id": "G2_CAM_ENTRY_FRONT",
                    "scanned_at": t_anpr_1.isoformat(),
                },
            )
            assert anpr_1.status_code == 200, anpr_1.text
            assert anpr_1.json()["upstream_synced"] is True
            assert anpr_1.json()["outbox_queued"] is False

            tv_event = await wall_ws.receive_json()
            assert tv_event["event_kind"] == WallEventKind.VEHICLE_ANPR_DECISION.value
            assert tv_event["vehicle_banner"]["plate_display"] == "TN38BZ4512"

        async with infra.session_factory() as session:
            logs_online = (
                (
                    await session.execute(
                        select(VehicleGateLog).where(
                            VehicleGateLog.plate_number_normalized == "TN38BZ4512"
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(logs_online) == 1

        # === PHASE B: OFFLINE FIBER-CUT HARDWARE FLOW ===
        broken_client = httpx.AsyncClient(
            transport=_BrokenLanTransport(),
            base_url="http://ml110-core.local",
        )
        sync_worker.set_http_client(broken_client)

        try:
            adb_mock.bac_value = 22.5
            ba_w2_resp = await edge_client.post(
                "/api/v1/edge/hardware/ba/capture-and-submit",
                headers=sentry_hdrs,
                json={"subject_identity_id": w2["id"]},
            )
            assert ba_w2_resp.status_code == 201, ba_w2_resp.text
            assert ba_w2_resp.json()["subject_new_status"] == IdentityStatus.SUSPENDED.value

            async with _AsgiEdgeWallWsClient(
                edge_app,
                "/ws/edge/gates/G2_MAIN/wall",
                query_string=f"token={kiosk_tok}",
            ) as offline_ws:
                assert offline_ws.accepted
                _ = await offline_ws.receive_json()

                anpr_2 = await edge_client.post(
                    "/api/v1/edge/hardware/anpr/ingest",
                    headers=sentry_hdrs,
                    json={
                        "raw_plate_text": "TN38BZ4512",
                        "gate_id": "G2_MAIN",
                        "camera_id": "G2_CAM_ENTRY_REAR",
                        "scanned_at": (t_anpr_1 + timedelta(seconds=90)).isoformat(),
                    },
                )
                assert anpr_2.status_code == 200, anpr_2.text
                assert anpr_2.json()["upstream_synced"] is False
                assert anpr_2.json()["outbox_queued"] is True
                assert anpr_2.json()["operating_mode"] == EdgeOperatingMode.ISLAND_AUTONOMOUS.value

                offline_tv_evt = await offline_ws.receive_json()
                assert offline_tv_evt["vehicle_banner"]["plate_display"] == "TN38BZ4512"

            # Verify both offline events are encrypted & queued in edge_outbox_queue
            assert await edge_store.count_pending_outbox() == 2
            w2_local = await edge_store.get_identity_by_id(UUID(w2["id"]))
            assert w2_local is not None and w2_local.status is IdentityStatus.SUSPENDED
        finally:
            await broken_client.aclose()

        # Restore ML110 link -> run sync -> 100% reconciliation & valid audit chain
        sync_worker.set_http_client(core_client)
        recovered_report = await sync_worker.run_sync_cycle()
        assert recovered_report.operating_mode is EdgeOperatingMode.ONLINE_SYNCED
        assert recovered_report.flushed_outbox_events == 2
        assert recovered_report.outbox_pending_count == 0

        async with infra.session_factory() as session:
            w2_db = (
                await session.execute(
                    select(IdentityProfile).where(IdentityProfile.id == UUID(w2["id"]))
                )
            ).scalar_one()
            assert w2_db.status is IdentityStatus.SUSPENDED

            ba_rows = (await session.execute(select(BreathalyzerCheck))).scalars().all()
            assert len(ba_rows) == 2

            veh_logs = (
                (
                    await session.execute(
                        select(VehicleGateLog).where(
                            VehicleGateLog.plate_number_normalized == "TN38BZ4512"
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(veh_logs) == 2

        chain_resp = await core_client.get("/api/v1/audit/verify-chain", headers=admin_hdrs)
        assert chain_resp.status_code == 200, chain_resp.text
        assert chain_resp.json()["valid"] is True

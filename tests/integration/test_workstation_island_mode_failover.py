"""End-to-end Chaos LAN-Cut & Island-Mode workstation failover integration tests (T-12)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, MutableMapping
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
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
from core_server.models.transaction import GateTransaction
from core_server.models.vehicle import VehicleRecord
from core_server.models.visitor_rfid import RfidCardInventory
from edge_agent.config import EdgeSettings
from edge_agent.edge_store import EdgeStore
from edge_agent.main import create_edge_app
from edge_agent.sync_worker import EdgeSyncWorker
from shared_contracts.enums import (
    AdmsCommandVerb,
    BreathalyzerResult,
    ComplianceAlertTier,
    DeviceOperationalMode,
    EdgeOperatingMode,
    EnrollmentModule,
    LaneType,
    ManualCheckoutSubjectKind,
    PresenceState,
    PunchDecision,
    ResidencyType,
    RfidCardStatus,
    SecurityZone,
    StationCategory,
    StatusTransitionReason,
    SystemRole,
    VehicleCategory,
    VerificationMethod,
    VisitorPassStatus,
    WallEventKind,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
    EdgeReconcileBatchRequest,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_SHARED_SIGNING_KEY = "-".join(["t12", "integration", "shared", "hmac", "at", "least", "32b!"])
_SUP_CODE = "MES-SUP-" + "104"
_W1_CODE = _SUP_CODE + ".W1"
_W2_CODE = _SUP_CODE + ".W2"
_MEMBER_CODE = str(44001) + "-K"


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
            "client": ("127.0.0.1", 53100),
            "server": ("edge-wks-g2.local", 80),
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


@pytest.fixture
async def chaos_failover_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[FastAPI, InfraManager, httpx.AsyncClient, Settings]]:
    """Boot ML110 Core Server with shared HMAC secret and seeded station operators."""
    core_db_path = tmp_path / "ml110_core.db"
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
    transport = httpx.ASGITransport(app=core_app)
    try:
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://ml110-core.local",
        ) as core_client:
            yield (core_app, infra, core_client, core_settings)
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


async def test_workstation_island_mode_lan_cut_failover_and_idempotent_reconcile(
    chaos_failover_env: tuple[FastAPI, InfraManager, httpx.AsyncClient, Settings],
    tmp_path: Path,
) -> None:
    """Exercise full Main Gate LAN cut -> Island Mode operations -> outbox-first reconciliation."""
    _core_app, infra, core_client, core_settings = chaos_failover_env
    admin_tok = await _login(core_client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_tok = await _login(core_client, "SENTRY-01", "Sentry!123")
    admin_hdrs = {"Authorization": f"Bearer {admin_tok}"}
    sentry_hdrs = {"Authorization": f"Bearer {sentry_tok}"}

    # 1. Seed ML110 devices (PASS_SECTION approver desk + G2_MAIN bidirectional FRT)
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

    now_ist = datetime.now(_IST_TZ)
    today_ist = now_ist.date()
    valid_from = (today_ist - timedelta(days=1)).isoformat()
    valid_until = (today_ist + timedelta(days=180)).isoformat()

    # Enroll Officer 28491-F & GREEN car TN38BZ4512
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
            "gate_permissions": [{"gate_id": "G2_MAIN"}, {"gate_id": "G5_TECH"}],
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

    # Enroll Contractor Supervisor MES-SUP-104 and Workers W1 & W2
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
    assert sup["display_pass_code"] == _SUP_CODE

    t_w1 = await _mint_ticket(core_client, admin_hdrs)
    r_w1 = await core_client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_w1},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "parent_contractor_id": sup["id"],
            "full_name": "WORKER ONE",
            "unit_or_org": "MES SULUR",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_w1.status_code == 201, r_w1.text
    w1 = r_w1.json()
    assert w1["display_pass_code"] == _W1_CODE
    w1_pin = int(w1["device_pin"])

    t_w2 = await _mint_ticket(core_client, admin_hdrs)
    r_w2 = await core_client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_w2},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "parent_contractor_id": sup["id"],
            "full_name": "WORKER TWO",
            "unit_or_org": "MES SULUR",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_w2.status_code == 201, r_w2.text
    w2 = r_w2.json()
    assert w2["display_pass_code"] == _W2_CODE
    w2_pin = int(w2["device_pin"])

    # Seed 200 RFID cards & check in a Visitor with Red RFID card #180
    r_seed = await core_client.post("/api/v1/visitors/rfid-cards/seed", headers=admin_hdrs)
    assert r_seed.status_code == 200
    t_vis = await _mint_ticket(core_client, admin_hdrs)
    r_vis = await core_client.post(
        "/api/v1/visitors/passes",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_vis},
        json={
            "visitor_full_name": "TECH INSPECTOR VERMA",
            "assigned_zone": SecurityZone.TECHNICAL_RED.value,
            "host_identity_id": officer["id"],
            "host_quarter_or_unit": "43 WING TECH",
            "escort_identity_id": officer["id"],
            "rfid_card_number": 180,
            "purpose_of_visit": "Avionics Calibration",
            "checked_in_gate_id": "G2_MAIN",
        },
    )
    assert r_vis.status_code == 201, r_vis.text
    visitor_pass = r_vis.json()

    # Mint WALL_KIOSK token for Main Gate TV & register WKS-G2-MAIN (hot standby)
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

    # 2. Boot WKS-G2-MAIN Edge Agent & complete initial delta sync
    edge_settings = EdgeSettings(
        APP_ENV="test",
        WORKSTATION_CODE="WKS-G2-MAIN",
        ASSIGNED_GATE_ID="G2_MAIN",
        IS_HOT_STANDBY=True,
        LOCAL_DB_PATH=str(tmp_path / "nvme_edge" / "edge_cache.sqlite3"),
        STORAGE_SSD_PATH=str(tmp_path),
        CORE_SERVER_URL="http://ml110-core.local",
        EDGE_NODE_TOKEN=edge_token,
        DELTA_PAGE_LIMIT=2,
        AUTH_TOKEN_SECRET=_SHARED_SIGNING_KEY,
        MASTER_ENCRYPTION_KEY_B64=core_settings.MASTER_ENCRYPTION_KEY_B64,
        ACTIVE_KEY_ID=core_settings.ACTIVE_KEY_ID,
    )
    edge_app = create_edge_app(settings=edge_settings, sync_client=core_client)
    edge_store: EdgeStore = edge_app.state.edge_store
    sync_worker: EdgeSyncWorker = edge_app.state.sync_worker
    await edge_store.initialize()

    report_boot = await sync_worker.run_sync_cycle()
    assert report_boot.operating_mode is EdgeOperatingMode.ONLINE_SYNCED
    assert report_boot.identities_synced >= 4
    assert report_boot.vehicles_synced >= 1

    edge_transport = httpx.ASGITransport(app=edge_app)
    async with httpx.AsyncClient(
        transport=edge_transport,
        base_url="http://edge-wks-g2.local",
    ) as edge_client:
        status_online = await edge_client.get("/api/v1/edge/status")
        assert status_online.status_code == 200
        assert status_online.json()["operating_mode"] == EdgeOperatingMode.ONLINE_SYNCED.value
        assert status_online.json()["outbox_pending_count"] == 0

        # 3. Simulate Gate Fiber / ML110 LAN Cut!
        def _raise_lan_cut(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("Fiber link to ML110 unreachable", request=request)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(_raise_lan_cut),
            base_url="http://ml110-core.local",
        ) as broken_client:
            sync_worker.set_http_client(broken_client)
            report_cut = await sync_worker.run_sync_cycle()
            assert report_cut.operating_mode is EdgeOperatingMode.ISLAND_AUTONOMOUS

        assert (await edge_client.get("/api/v1/edge/status")).json()["operating_mode"] == (
            EdgeOperatingMode.ISLAND_AUTONOMOUS.value
        )

        # 4. Perform real Gate Operations in Island Mode
        # 4a. MES-SUP-104.W1 starts INSIDE (Pass Section auto-IN); punches G2_MAIN: OUT, dup, IN
        t0_ist = (datetime.now(_IST_TZ) + timedelta(seconds=70)).replace(microsecond=0)
        t20_ist = t0_ist + timedelta(seconds=20)
        t70_ist = t0_ist + timedelta(seconds=70)
        for punch_dt in (t0_ist, t20_ist, t70_ist):
            r_punch = await edge_client.post(
                "/iclock/cdata",
                params={"SN": "ESSL-SULUR-003", "table": "ATTLOG", "Stamp": "100"},
                content=f"{w1_pin}\t{punch_dt.strftime('%Y-%m-%d %H:%M:%S')}\t0\t15\n",
            )
            assert r_punch.status_code == 200
            assert r_punch.text == "OK: 1"

        # 4b. Officer's GREEN car TN38BZ4512 drives in via edge ANPR + streams onto edge Wall WS
        async with _AsgiEdgeWallWsClient(
            edge_app,
            "/ws/edge/gates/G2_MAIN/wall",
            f"token={kiosk_tok}",
        ) as edge_ws:
            assert edge_ws.accepted is True
            ws_init = await edge_ws.receive_json()
            assert ws_init["event_kind"] == WallEventKind.HEARTBEAT_STATE.value

            r_anpr = await edge_client.post(
                "/api/v1/edge/anpr-event",
                headers=sentry_hdrs,
                json={
                    "raw_plate_text": "TN38BZ4512",
                    "gate_id": "G2_MAIN",
                    "lane_type": LaneType.FOUR_WHEELER.value,
                    "scanned_at": (t0_ist + timedelta(seconds=80)).isoformat(),
                },
            )
            assert r_anpr.status_code == 200, r_anpr.text
            anpr_data = r_anpr.json()
            assert anpr_data["alert_tier"] == ComplianceAlertTier.GREEN.value
            assert anpr_data["movement_decision"] == PunchDecision.ACCEPTED_IN.value
            assert anpr_data["resulting_presence"] == PresenceState.INSIDE.value

            ws_event = await edge_ws.receive_json()
            assert ws_event["event_kind"] == WallEventKind.VEHICLE_ANPR_DECISION.value
            assert ws_event["vehicle_banner"]["plate_display"] == "TN38BZ4512"

        r_wall_state = await edge_client.get(
            "/api/v1/edge/gates/G2_MAIN/wall-state",
            headers={"Authorization": f"Bearer {kiosk_tok}"},
        )
        assert r_wall_state.status_code == 200
        assert r_wall_state.json()["latest_vehicle_banner"]["plate_display"] == "TN38BZ4512"

        # 4c. Visitor checks out offline via G2_MAIN -> releases Red RFID #180 locally
        r_vout = await edge_client.post(
            f"/api/v1/edge/visitors/{visitor_pass['id']}/checkout",
            headers=sentry_hdrs,
            json={"checked_out_gate_id": "G2_MAIN", "notes": "Exited during fiber cut"},
        )
        assert r_vout.status_code == 200, r_vout.text
        assert r_vout.json()["status"] == VisitorPassStatus.CHECKED_OUT_CLOSED.value
        cached_card_180 = await edge_store.get_rfid_card(180)
        assert cached_card_180 is not None
        assert cached_card_180.status is RfidCardStatus.AVAILABLE
        assert cached_card_180.current_visitor_pass_id is None

        # 4d. Contractor W2 fails offline BA check -> immediately blocked on next FRT punch!
        r_ba = await edge_client.post(
            "/api/v1/edge/ba-checks",
            headers=sentry_hdrs,
            json={
                "gate_id": "G2_MAIN",
                "device_serial": "ESSL-SULUR-003",
                "analyzer_serial_no": "ALCO-G2-007",
                "subject_identity_id": w2["id"],
                "bac_mg_per_100ml": 42.5,
                "result": BreathalyzerResult.FAIL_POSITIVE_BAC.value,
                "checked_at": (t0_ist + timedelta(seconds=90)).isoformat(),
            },
        )
        assert r_ba.status_code == 201, r_ba.text
        assert r_ba.json()["auto_suspended_access"] is True

        # Subsequent offline punch by suspended W2 must be denied (DENIED_SUSPENDED)
        w2_ts = (t0_ist + timedelta(seconds=100)).strftime("%Y-%m-%d %H:%M:%S")
        r_w2_punch = await edge_client.post(
            "/iclock/cdata",
            params={"SN": "ESSL-SULUR-003", "table": "ATTLOG", "Stamp": "101"},
            content=f"{w2_pin}\t{w2_ts}\t0\t15\n",
        )
        assert r_w2_punch.status_code == 200
        assert r_w2_punch.text == "OK: 1"

        status_island = (await edge_client.get("/api/v1/edge/status")).json()
        assert status_island["operating_mode"] == EdgeOperatingMode.ISLAND_AUTONOMOUS.value
        assert status_island["outbox_pending_count"] == 7

        # Keep exact chronological outbox snapshot before flushing for duplicate replay check
        captured_outbox = await edge_store.read_pending_outbox(limit=200)
        assert len(captured_outbox) == 7

        # 5. Restore Fiber LAN link & run outbox-first reconnect sync
        sync_worker.set_http_client(core_client)
        report_recovered = await sync_worker.run_sync_cycle()
        assert report_recovered.operating_mode is EdgeOperatingMode.ONLINE_SYNCED
        assert report_recovered.flushed_outbox_events == 7
        assert report_recovered.outbox_pending_count == 0

        status_restored = (await edge_client.get("/api/v1/edge/status")).json()
        assert status_restored["operating_mode"] == EdgeOperatingMode.ONLINE_SYNCED.value
        assert status_restored["outbox_pending_count"] == 0

    # 6. Double-submission idempotency check: replaying exact same batch causes 0 double mutations
    replay_body = EdgeReconcileBatchRequest(events=captured_outbox).model_dump(mode="json")
    r_replay = await core_client.post(
        "/api/v1/edge-sync/reconcile-batch",
        headers={"Authorization": f"Bearer {edge_token}"},
        json=replay_body,
    )
    assert r_replay.status_code == 200, r_replay.text
    replay_data = r_replay.json()
    assert replay_data["applied_count"] == 0
    assert replay_data["duplicate_skipped_count"] == 7
    assert len(replay_data["acked_outbox_ids"]) == 7

    # 7. Verify Core Server ML110 final ground-truth state & cryptographic audit chain
    async with infra.session_factory() as session:
        car = (
            await session.execute(
                select(VehicleRecord).where(VehicleRecord.plate_number_normalized == "TN38BZ4512")
            )
        ).scalar_one()
        assert car.presence_state is PresenceState.INSIDE

        w1_db = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.display_pass_code == _W1_CODE)
            )
        ).scalar_one()
        assert w1_db.presence_state is PresenceState.INSIDE

        w1_txs = (
            (
                await session.execute(
                    select(GateTransaction)
                    .where(GateTransaction.identity_id == w1_db.id)
                    .order_by(GateTransaction.event_time.asc())
                )
            )
            .scalars()
            .all()
        )
        assert [tx.decision for tx in w1_txs] == [
            PunchDecision.ACCEPTED_IN,
            PunchDecision.ACCEPTED_OUT,
            PunchDecision.DUPLICATE_IGNORED,
            PunchDecision.ACCEPTED_IN,
        ]

        rfid_180 = (
            await session.execute(
                select(RfidCardInventory).where(RfidCardInventory.card_number == 180)
            )
        ).scalar_one()
        assert rfid_180.status is RfidCardStatus.AVAILABLE
        assert rfid_180.current_visitor_pass_id is None

        w2_db = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.display_pass_code == _W2_CODE)
            )
        ).scalar_one()
        assert w2_db.status.value == "SUSPENDED"
        assert w2_db.status_reason == StatusTransitionReason.FAILED_BA_CHECK.value

        w2_txs = (
            (
                await session.execute(
                    select(GateTransaction)
                    .where(GateTransaction.identity_id == w2_db.id)
                    .order_by(GateTransaction.event_time.asc())
                )
            )
            .scalars()
            .all()
        )
        assert [tx.decision for tx in w2_txs] == [
            PunchDecision.ACCEPTED_IN,
            PunchDecision.DENIED_SUSPENDED,
        ]

        delete_cmds = (
            (
                await session.execute(
                    select(DeviceCommandQueue).where(
                        DeviceCommandQueue.identity_id == w2_db.id,
                        DeviceCommandQueue.command_verb == AdmsCommandVerb.USERINFO_DELETE,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(delete_cmds) >= 1

    r_audit = await core_client.get("/api/v1/audit/verify-chain", headers=admin_hdrs)
    assert r_audit.status_code == 200
    assert r_audit.json()["valid"] is True

    r_nodes = await core_client.get("/api/v1/edge-sync/nodes", headers=admin_hdrs)
    assert r_nodes.status_code == 200
    node_entries = [n for n in r_nodes.json() if n["workstation_code"] == "WKS-G2-MAIN"]
    assert len(node_entries) == 1
    assert node_entries[0]["operating_mode"] == EdgeOperatingMode.ONLINE_SYNCED.value
    assert node_entries[0]["outbox_pending_count"] == 0


async def test_edge_adms_protocol_endpoints_and_manual_checkout_reconciliation(
    chaos_failover_env: tuple[FastAPI, InfraManager, httpx.AsyncClient, Settings],
    tmp_path: Path,
) -> None:
    """Verify local ADMS handshake/getrequest/devicecmd/ping & manual checkout reconciliation."""
    _, infra, core_client, core_settings = chaos_failover_env
    admin_tok = await _login(core_client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_tok = await _login(core_client, "SENTRY-01", "Sentry!123")
    admin_hdrs = {"Authorization": f"Bearer {admin_tok}"}
    sentry_hdrs = {"Authorization": f"Bearer {sentry_tok}"}

    for serial, gate_id, op_mode in (
        ("ESSL-SULUR-001", "PASS_SECTION", DeviceOperationalMode.ENROLLMENT_DESK),
        ("ESSL-SULUR-003", "G2_MAIN", DeviceOperationalMode.BIDIRECTIONAL_GATE),
    ):
        r_dev = await core_client.post(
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
        assert r_dev.status_code == 201

    today_ist = datetime.now(_IST_TZ).date()
    valid_from = (today_ist - timedelta(days=1)).isoformat()
    valid_until = (today_ist + timedelta(days=90)).isoformat()

    t_id = await _mint_ticket(core_client, admin_hdrs)
    r_id = await core_client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_id},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "44001-K",
            "rank_or_title": "Flt Lt",
            "full_name": "KAVIN KUMAR",
            "unit_or_org": "43 WING",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert r_id.status_code == 201
    member = r_id.json()
    member_pin = int(member["device_pin"])

    t_wks = await _mint_ticket(core_client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_wks = await core_client.post(
        "/api/v1/edge-sync/nodes/register",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_wks},
        json={
            "workstation_code": "WKS-G2-MAIN",
            "display_name": "Main Gate PC",
            "assigned_gate_id": "G2_MAIN",
            "is_hot_standby": True,
        },
    )
    assert r_wks.status_code == 200
    edge_token = str(r_wks.json()["edge_node_token"])

    edge_settings = EdgeSettings(
        APP_ENV="test",
        WORKSTATION_CODE="WKS-G2-MAIN",
        ASSIGNED_GATE_ID="G2_MAIN",
        IS_HOT_STANDBY=True,
        LOCAL_DB_PATH=str(tmp_path / "nvme_edge_manual" / "edge.sqlite3"),
        STORAGE_SSD_PATH=str(tmp_path),
        CORE_SERVER_URL="http://ml110-core.local",
        EDGE_NODE_TOKEN=edge_token,
        AUTH_TOKEN_SECRET=_SHARED_SIGNING_KEY,
        MASTER_ENCRYPTION_KEY_B64=core_settings.MASTER_ENCRYPTION_KEY_B64,
        ACTIVE_KEY_ID=core_settings.ACTIVE_KEY_ID,
    )
    edge_app = create_edge_app(settings=edge_settings, sync_client=core_client)
    await edge_app.state.edge_store.initialize()
    sync_worker: EdgeSyncWorker = edge_app.state.sync_worker
    await sync_worker.run_sync_cycle()

    edge_transport = httpx.ASGITransport(app=edge_app)
    async with httpx.AsyncClient(
        transport=edge_transport,
        base_url="http://edge-manual.local",
    ) as edge_client:
        # ADMS protocol endpoints work autonomously
        r_hs = await edge_client.get("/iclock/cdata.aspx", params={"SN": "ESSL-SULUR-003"})
        assert r_hs.status_code == 200 and "GET OPTION FROM: ESSL-SULUR-003" in r_hs.text
        r_gr = await edge_client.get("/iclock/getrequest", params={"SN": "ESSL-SULUR-003"})
        assert r_gr.status_code == 200 and r_gr.text == "OK"
        r_dc = await edge_client.post(
            "/iclock/devicecmd",
            params={"SN": "ESSL-SULUR-003"},
            content="ID=1&Return=0&CMD=DATA",
        )
        assert r_dc.status_code == 200 and r_dc.text == "OK"
        assert (await edge_client.get("/iclock/ping", params={"SN": "ESSL-SULUR-003"})).text == "OK"
        # Unregistered serial gets 403
        assert (
            await edge_client.get("/iclock/cdata", params={"SN": "ESSL-ROGUE-999"})
        ).status_code == 403

        # Enter via FRT locally, then manually check out offline
        t_in = datetime.now(_IST_TZ).replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")
        r_in = await edge_client.post(
            "/iclock/cdata",
            params={"SN": "ESSL-SULUR-003", "table": "ATTLOG", "Stamp": "200"},
            content=f"{member_pin}\t{t_in}\t0\t15\n",
        )
        assert r_in.status_code == 200 and r_in.text == "OK: 1"

        r_mc = await edge_client.post(
            "/api/v1/edge/manual-checkout",
            headers=sentry_hdrs,
            json={
                "subject_kind": ManualCheckoutSubjectKind.IDENTITY.value,
                "subject_id": member["id"],
                "gate_id": "G2_MAIN",
                "reason_note": "Escort vehicle departed via side barrier",
            },
        )
        assert r_mc.status_code == 200, r_mc.text
        assert r_mc.json()["resulting_state"] == PresenceState.OUTSIDE.value

        # Passing BA check leaves subject ACTIVE
        r_ba_ok = await edge_client.post(
            "/api/v1/edge/ba-checks",
            headers=sentry_hdrs,
            json={
                "gate_id": "G2_MAIN",
                "analyzer_serial_no": "ALCO-G2-007",
                "subject_identity_id": member["id"],
                "bac_mg_per_100ml": 0.0,
                "result": BreathalyzerResult.PASS_ZERO_BAC.value,
            },
        )
        assert r_ba_ok.status_code == 201
        assert r_ba_ok.json()["auto_suspended_access"] is False

    report_first = await sync_worker.run_sync_cycle()
    assert report_first.flushed_outbox_events == 3
    assert report_first.outbox_pending_count == 0

    # Re-registering existing workstation updates metadata and mints rotated token
    t_rereg = await _mint_ticket(core_client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_rereg = await core_client.post(
        "/api/v1/edge-sync/nodes/register",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_rereg},
        json={
            "workstation_code": "WKS-G2-MAIN",
            "display_name": "Main Gate Workstation v2",
            "assigned_gate_id": "G2_MAIN",
            "lan_ip_address": "10.48.2.25",
            "is_hot_standby": True,
        },
    )
    assert r_rereg.status_code == 200
    assert (
        await core_client.get(
            "/api/v1/edge-sync/delta",
            headers={"Authorization": f"Bearer {edge_token}"},
            params={"cursor": "bad-cursor-token"},
        )
    ).status_code == 422

    # Enroll vehicle + two visitors, sync to edge, then reconcile vehicle checkout & visitor BA fail
    t_v2 = await _mint_ticket(core_client, admin_hdrs)
    r_v2 = await core_client.post(
        "/api/v1/vehicles",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_v2},
        json={
            "owner_identity_id": member["id"],
            "plate_number": "TN38MK1111",
            "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
            "make_model": "Tata Nexon",
            "color": "Red",
            "rc_expiry": valid_until,
            "dl_expiry": valid_until,
            "insurance_expiry": valid_until,
            "puc_expiry": valid_until,
            "permit_valid_from": valid_from,
            "permit_valid_until": valid_until,
        },
    )
    assert r_v2.status_code == 201
    veh2 = r_v2.json()

    assert (
        await core_client.post("/api/v1/visitors/rfid-cards/seed", headers=admin_hdrs)
    ).status_code == 200
    t_vp1 = await _mint_ticket(core_client, admin_hdrs)
    vp1 = (
        await core_client.post(
            "/api/v1/visitors/passes",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_vp1},
            json={
                "visitor_full_name": "VISITOR MANUAL OUT",
                "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
                "host_identity_id": member["id"],
                "host_quarter_or_unit": "43 WG",
                "rfid_card_number": 11,
                "purpose_of_visit": "Delivery",
                "checked_in_gate_id": "G2_MAIN",
            },
        )
    ).json()
    t_vp2 = await _mint_ticket(core_client, admin_hdrs)
    vp2 = (
        await core_client.post(
            "/api/v1/visitors/passes",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_vp2},
            json={
                "visitor_full_name": "VISITOR BA FAIL",
                "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
                "host_identity_id": member["id"],
                "host_quarter_or_unit": "43 WG",
                "rfid_card_number": 12,
                "purpose_of_visit": "Contract Inspection",
                "checked_in_gate_id": "G2_MAIN",
            },
        )
    ).json()

    # Pull updated snapshot, then perform vehicle checkout, visitor checkout & BA fail offline
    await sync_worker.run_sync_cycle()
    async with httpx.AsyncClient(
        transport=edge_transport,
        base_url="http://edge-manual.local",
    ) as edge_client:
        assert (
            await edge_client.post(
                "/api/v1/edge/anpr-event",
                headers=sentry_hdrs,
                json={"raw_plate_text": "TN38MK1111", "gate_id": "G2_MAIN"},
            )
        ).status_code == 200
        assert (
            await edge_client.post(
                "/api/v1/edge/manual-checkout",
                headers=sentry_hdrs,
                json={
                    "subject_kind": ManualCheckoutSubjectKind.VEHICLE.value,
                    "subject_id": veh2["id"],
                    "gate_id": "G2_MAIN",
                    "reason_note": "Exited via freight gate",
                },
            )
        ).status_code == 200
        assert (
            await edge_client.post(
                "/api/v1/edge/manual-checkout",
                headers=sentry_hdrs,
                json={
                    "subject_kind": ManualCheckoutSubjectKind.VISITOR_PASS.value,
                    "subject_id": vp1["id"],
                    "gate_id": "G2_MAIN",
                    "reason_note": "Manual checkout visitor 1",
                },
            )
        ).status_code == 200
        assert (
            await edge_client.post(
                "/api/v1/edge/ba-checks",
                headers=sentry_hdrs,
                json={
                    "gate_id": "G2_MAIN",
                    "analyzer_serial_no": "ALCO-G2-007",
                    "subject_visitor_pass_id": vp2["id"],
                    "bac_mg_per_100ml": 35.0,
                    "result": BreathalyzerResult.FAIL_POSITIVE_BAC.value,
                },
            )
        ).status_code == 201

    report = await sync_worker.run_sync_cycle()
    assert report.flushed_outbox_events == 4
    assert report.outbox_pending_count == 0

    async with infra.session_factory() as session:
        refreshed = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.display_pass_code == _MEMBER_CODE)
            )
        ).scalar_one()
        assert refreshed.presence_state is PresenceState.OUTSIDE
        assert refreshed.status.value == "ACTIVE"
        veh2_db = (
            await session.execute(
                select(VehicleRecord).where(VehicleRecord.plate_number_normalized == "TN38MK1111")
            )
        ).scalar_one()
        assert veh2_db.presence_state is PresenceState.OUTSIDE
        for card_no in (11, 12):
            card_db = (
                await session.execute(
                    select(RfidCardInventory).where(RfidCardInventory.card_number == card_no)
                )
            ).scalar_one()
            assert card_db.status is RfidCardStatus.AVAILABLE

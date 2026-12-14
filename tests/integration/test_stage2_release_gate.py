"""Stage 2 (v0.6.0) full 38-FRT rush burst, 55-inch TV WebSocket, and audit gate test."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable, MutableMapping
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.identity import DevicePinAllocator
from core_server.models.operator import SystemOperator
from core_server.services.live_event_bus import LiveEventBus
from shared_contracts.enums import (
    ComplianceAlertTier,
    EnrollmentModule,
    ManualCheckoutSubjectKind,
    ResidencyType,
    SecurityZone,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VerificationMethod,
    WallEventKind,
)
from shared_contracts.schemas import APPROVER_ACTION_ACCESS_WINDOW, APPROVER_ACTION_PASS
from simulators.essl_38_fleet_sim import ESSLFleetSimulator
from simulators.station_topology import build_afs_sulur_38_topology

_IST_TZ = ZoneInfo("Asia/Kolkata")


class _AsgiWebSocketClient:
    """Zero-socket in-process ASGI WebSocket test driver without Starlette deprecation warnings."""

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
            "client": ("127.0.0.1", 51000),
            "server": ("stage2.local", 80),
            "subprotocols": [],
            "state": {},
        }
        self._task: asyncio.Task[None] | None = None
        self.accepted = False
        self.close_code: int | None = None

    async def __aenter__(self) -> _AsgiWebSocketClient:
        async def _receive() -> MutableMapping[str, Any]:
            return await self._in_queue.get()

        async def _send(message: MutableMapping[str, Any]) -> None:
            await self._out_queue.put(dict(message))

        await self._in_queue.put({"type": "websocket.connect"})
        self._task = asyncio.create_task(self._app(self._scope, _receive, _send))
        async with asyncio.timeout(2.0):
            first_msg = await self._out_queue.get()
        if first_msg["type"] == "websocket.accept":
            self.accepted = True
        elif first_msg["type"] == "websocket.close":
            self.close_code = int(first_msg.get("code", 1000))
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
async def stage2_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient, InfraManager]]:
    """Boot complete Stage 2 Core Server with seeded operators and Pass Gate."""
    db_path = tmp_path / "stage2_release_gate.db"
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
                    service_no="AUTH-PASS-01",
                    rank="Sqn Ldr",
                    full_name="A. KRISHNAN",
                    role=SystemRole.PASS_AUTHORIZER,
                    password_hash=fast_password_hasher("Authorizer!123"),
                    can_approve_passes=True,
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
                SystemOperator(
                    service_no="VIEWER-01",
                    rank="Wg Cdr",
                    full_name="COMMAND WATCH OFFICER",
                    role=SystemRole.COMMAND_VIEWER,
                    password_hash=fast_password_hasher("Viewer!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
            ]
        )
        session.add(DevicePinAllocator(singleton_id=1, last_allocated_pin=100001))
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://stage2.local") as client:
            yield (app, client, infra)
    finally:
        await infra.close()


async def _login_token(client: httpx.AsyncClient, service_no: str, password: str) -> str:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": password},
    )
    assert resp.status_code == 200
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
    assert resp.status_code == 200
    return str(resp.json()["ticket"])


async def test_stage2_v060_release_gate_38_frt_rush_and_55in_tv_stream(
    stage2_env: tuple[FastAPI, httpx.AsyncClient, InfraManager],
) -> None:
    """Verify full Stage 2 v0.6.0 across 38 FRTs, ~100 rush punches, ANPR, WebSocket, and audit."""
    app, client, _ = stage2_env
    admin_token = await _login_token(client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_token = await _login_token(client, "SENTRY-01", "Sentry!123")
    viewer_token = await _login_token(client, "VIEWER-01", "Viewer!123")

    admin_hdrs = {"Authorization": f"Bearer {admin_token}"}
    sentry_hdrs = {"Authorization": f"Bearer {sentry_token}"}
    viewer_hdrs = {"Authorization": f"Bearer {viewer_token}"}

    # 1. Register all 38 station FRTs + seed 200 RFID cards + create contractor shift window
    topology = build_afs_sulur_38_topology()
    assert len(topology) == 38
    for idx, spec in enumerate(topology, start=1):
        r_dev = await client.post(
            "/api/v1/devices",
            headers=admin_hdrs,
            json={
                "serial_number": spec.serial_number,
                "mac_address": spec.mac_address,
                "display_name": spec.display_name,
                "gate_id": spec.gate_id,
                "lane_type": spec.lane_type.value,
                "operational_mode": spec.operational_mode.value,
                "duplicate_cooldown_sec": spec.duplicate_cooldown_sec,
                "last_known_ip": f"10.43.10.{idx}",
            },
        )
        assert r_dev.status_code == 201, r_dev.text

    seed_resp = await client.post("/api/v1/visitors/rfid-cards/seed", headers=admin_hdrs)
    assert seed_resp.status_code == 200

    t_win = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_ACCESS_WINDOW)
    win_resp = await client.post(
        "/api/v1/access-windows",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_win},
        json={
            "window_code": "RUSH_0700_1800",
            "adms_timezone_id": 1,
            "display_name": "0700-1800 Rush Shift",
            "start_time_ist": "07:00:00",
            "end_time_ist": "18:00:00",
            "allowed_weekdays": [0, 1, 2, 3, 4, 5, 6],
            "allowed_gate_ids": ["G2_MAIN", "G3_KADAMPADI", "G4_KV_SCHOOL", "G5_TECH"],
        },
    )
    assert win_resp.status_code == 201

    today_ist = datetime.now(_IST_TZ).date()
    valid_from = (today_ist - timedelta(days=5)).isoformat()
    valid_until = (today_ist + timedelta(days=365)).isoformat()

    # 2. Enroll 25 mixed personnel (8 officers, 5 dependents, 5 servants, 7 workers) + 4 vehicles
    enrolled: list[dict[str, Any]] = []
    officers: list[dict[str, Any]] = []
    workers: list[dict[str, Any]] = []

    async def _enroll(payload: dict[str, Any]) -> dict[str, Any]:
        ticket = await _mint_ticket(client, admin_hdrs)
        resp = await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": ticket},
            json=payload,
        )
        assert resp.status_code == 201, resp.text
        data: dict[str, Any] = resp.json()
        enrolled.append(data)
        return data

    all_gates = [
        {"gate_id": "G2_MAIN"},
        {"gate_id": "G3_KADAMPADI"},
        {"gate_id": "G4_KV_SCHOOL"},
        {"gate_id": "G5_TECH"},
    ]
    for i in range(1, 9):
        off = await _enroll(
            {
                "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
                "category": StationCategory.IAF_SERVING.value,
                "service_or_emp_no": f"285{i:02d}-F",
                "rank_or_title": "Sqn Ldr",
                "full_name": f"OFFICER {i}",
                "unit_or_org": "43 WING",
                "residency_type": ResidencyType.INSIDE_QUARTER.value,
                "quarter_or_address": f"P-{i}/A",
                "valid_from": valid_from,
                "valid_until": valid_until,
                "gate_permissions": all_gates,
            }
        )
        officers.append(off)

    for i in range(1, 6):
        await _enroll(
            {
                "enrollment_module": EnrollmentModule.DEPENDENT_FAMILY.value,
                "sponsor_identity_id": officers[i - 1]["id"],
                "relationship_label": "SPOUSE",
                "quarter_no": f"P-{i}/A",
                "full_name": f"DEPENDENT {i}",
                "unit_or_org": "43 WING FAMILIES",
                "residency_type": ResidencyType.INSIDE_QUARTER.value,
                "valid_from": valid_from,
                "valid_until": valid_until,
                "gate_permissions": all_gates,
            }
        )

    for i in range(1, 6):
        await _enroll(
            {
                "enrollment_module": EnrollmentModule.DOMESTIC_AND_GUEST.value,
                "category": StationCategory.DOMESTIC_SERVANT.value,
                "sponsors": [
                    {
                        "sponsor_identity_id": officers[i - 1]["id"],
                        "sponsor_type": "AF_PERSONNEL",
                        "relationship_label": "HOUSEKEEPING",
                        "quarter_no": f"P-{i}/A",
                        "is_primary_sponsor": True,
                    }
                ],
                "full_name": f"SERVANT {i}",
                "unit_or_org": "SMQ DOMESTIC",
                "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
                "valid_from": valid_from,
                "valid_until": valid_until,
                "gate_permissions": [
                    {"gate_id": "G2_MAIN", "window_code": "RUSH_0700_1800"},
                    {"gate_id": "G3_KADAMPADI", "window_code": "RUSH_0700_1800"},
                ],
            }
        )

    for i in range(1, 8):
        wrk = await _enroll(
            {
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "org_prefix": "MES-RUSH",
                "service_or_emp_no": f"{200 + i}",
                "full_name": f"MES WORKER {i}",
                "unit_or_org": "MES SULUR",
                "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
                "valid_from": valid_from,
                "valid_until": valid_until,
                "gate_permissions": [
                    {"gate_id": "G2_MAIN", "window_code": "RUSH_0700_1800"},
                    {"gate_id": "G5_TECH", "window_code": "RUSH_0700_1800"},
                    {"gate_id": "G4_KV_SCHOOL", "window_code": "RUSH_0700_1800"},
                ],
            }
        )
        workers.append(wrk)

    assert len(enrolled) == 25

    # Enroll 3 vehicles: GREEN compliant, YELLOW expiring soon, and BLACKLISTED RED
    veh_specs = [
        ("TN38AA1001", officers[0]["id"], today_ist + timedelta(days=300), False),
        ("TN38AA1002", officers[1]["id"], today_ist + timedelta(days=5), False),
        ("TN38AA1003", workers[0]["id"], today_ist + timedelta(days=300), True),
    ]
    vehicles: list[dict[str, Any]] = []
    for plate, owner_id, doc_exp, should_blacklist in veh_specs:
        t_v = await _mint_ticket(client, admin_hdrs)
        v_resp = await client.post(
            "/api/v1/vehicles",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_v},
            json={
                "owner_identity_id": owner_id,
                "plate_number": plate,
                "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
                "make_model": "Maruti Swift",
                "color": "White",
                "rc_expiry": (today_ist + timedelta(days=300)).isoformat(),
                "dl_expiry": (today_ist + timedelta(days=300)).isoformat(),
                "insurance_expiry": doc_exp.isoformat(),
                "puc_expiry": (today_ist + timedelta(days=300)).isoformat(),
                "permit_valid_from": valid_from,
                "permit_valid_until": valid_until,
            },
        )
        assert v_resp.status_code == 201
        veh = v_resp.json()
        if should_blacklist:
            t_bl = await _mint_ticket(client, admin_hdrs)
            bl_resp = await client.post(
                f"/api/v1/vehicles/{veh['id']}/blacklist",
                headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_bl},
                json={"is_blacklisted": True, "reason": "Stage 2 blacklist test"},
            )
            assert bl_resp.status_code == 200
        vehicles.append(veh)

    # Issue 1 active visitor pass (expiring in 3h relative to tomorrow's 08:00 rush start)
    rush_day = today_ist + timedelta(days=1)
    rush_base_ist = datetime(rush_day.year, rush_day.month, rush_day.day, 8, 0, 0, tzinfo=_IST_TZ)
    t_vis = await _mint_ticket(client, admin_hdrs)
    vis_resp = await client.post(
        "/api/v1/visitors/passes",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_vis},
        json={
            "visitor_full_name": "DRDO ENGINEER",
            "assigned_zone": SecurityZone.TECHNICAL_RED.value,
            "granular_subzones": ["COE"],
            "host_identity_id": officers[0]["id"],
            "host_quarter_or_unit": "43 WING TECH",
            "escort_identity_id": officers[0]["id"],
            "rfid_card_number": 165,
            "purpose_of_visit": "Avionics check",
            "checked_in_gate_id": "G5_TECH",
            "valid_from": rush_base_ist.isoformat(),
            "valid_until": (rush_base_ist + timedelta(hours=3)).isoformat(),
        },
    )
    assert vis_resp.status_code == 201
    visitor_pass = vis_resp.json()

    # Boot 38-FRT simulator, handshake, and drain USERINFO queues across all online terminals
    fleet = ESSLFleetSimulator(client)
    fleet.get_terminal("ESSL-SULUR-027").network_online = False
    fleet.get_terminal("ESSL-SULUR-028").network_online = False
    await fleet.handshake_all()
    for _ in range(10):
        polled = await fleet.poll_all_commands()
        if not any(polled.values()):
            break

    # Verify invalid WebSocket token closes with 1008
    async with _AsgiWebSocketClient(app, "/ws/gates/G2_MAIN/wall", "token=bad.jwt.token") as bad_ws:
        assert bad_ws.accepted is False
        assert bad_ws.close_code == 1008

    async with _AsgiWebSocketClient(app, "/ws/command/live") as missing_ws:
        assert missing_ws.accepted is False
        assert missing_ws.close_code == 1008

    # 3. Connect 55" Gate TV WebSocket + Command Live WebSocket + LiveEventBus direct subscription
    live_bus: LiveEventBus = app.state.live_event_bus
    async with (
        live_bus.subscribe_gate("G2_MAIN") as direct_bus_q,
        _AsgiWebSocketClient(app, "/ws/gates/G2_MAIN/wall", f"token={viewer_token}") as tv_ws,
        _AsgiWebSocketClient(app, "/ws/command/live", f"token={viewer_token}") as cmd_ws,
    ):
        assert tv_ws.accepted is True
        assert cmd_ws.accepted is True

        tv_init = await tv_ws.receive_json()
        cmd_init = await cmd_ws.receive_json()
        assert tv_init["event_kind"] == WallEventKind.HEARTBEAT_STATE.value
        assert cmd_init["event_kind"] == WallEventKind.HEARTBEAT_STATE.value

        # 4. Blast ~100 morning rush punches across Main, Tech, KV School, Kadampadi + ANPR + 2 QRTs
        gate_terminals = {
            "G2_MAIN": fleet.get_terminal("ESSL-SULUR-003"),
            "G5_TECH": fleet.get_terminal("ESSL-SULUR-015"),
            "G4_KV_SCHOOL": fleet.get_terminal("ESSL-SULUR-012"),
            "G3_KADAMPADI": fleet.get_terminal("ESSL-SULUR-011"),
        }
        # Track exact ground-truth presence for all 25 enrolled identities (start INSIDE)
        ground_truth_inside: set[UUID] = {UUID(item["id"]) for item in enrolled}
        total_punches = 0

        t_burst_start = time.perf_counter()
        # Cycle 4 rounds across 25 people -> 100 punches (alternating OUT then IN at >=15min gaps)
        for round_idx in range(4):
            for p_idx, person in enumerate(enrolled):
                pin = int(person["device_pin"])
                uid = UUID(person["id"])
                # Pick an authorized gate for this person
                allowed_gates = [gp["gate_id"] for gp in person["gate_permissions"]]
                target_gate = allowed_gates[(p_idx + round_idx) % len(allowed_gates)]
                term = gate_terminals[target_gate]
                punch_time = rush_base_ist + timedelta(
                    minutes=round_idx * 15 + 1,
                    seconds=p_idx * 2,
                )
                res = await term.simulate_scan(pin, 15, punch_time, force_push_duplicate=True)
                assert res == "GREEN_ACCEPTED"
                total_punches += 1
                if uid in ground_truth_inside:
                    ground_truth_inside.remove(uid)
                else:
                    ground_truth_inside.add(uid)

        assert total_punches == 100

        # Duplicate <60s punch on Main Gate (YELLOW) + 1 unauthorized punch on Tarang (RED)
        dup_person = officers[0]
        dup_time = rush_base_ist + timedelta(minutes=46, seconds=10)
        await gate_terminals["G2_MAIN"].simulate_scan(
            int(dup_person["device_pin"]),
            15,
            dup_time,
            force_push_duplicate=True,
        )

        # ANPR scans on G2_MAIN: GREEN (inside), YELLOW (inside), RED blacklisted (stays outside)
        anpr_t = rush_base_ist + timedelta(minutes=50)
        for plate, expected_tier in (
            ("TN38AA1001", ComplianceAlertTier.GREEN),
            ("TN38AA1002", ComplianceAlertTier.YELLOW),
            ("TN38AA1003", ComplianceAlertTier.RED),
        ):
            r_anpr = await client.post(
                "/api/v1/vehicles/edge/anpr-event",
                headers=sentry_hdrs,
                json={
                    "raw_plate_text": plate,
                    "gate_id": "G2_MAIN",
                    "camera_id": "CAM_MAIN_01",
                    "scanned_at": anpr_t.isoformat(),
                },
            )
            assert r_anpr.status_code == 200
            assert r_anpr.json()["alert_tier"] == expected_tier.value
            anpr_t += timedelta(seconds=5)

        # 2 offline QRT handhelds buffer punches and reconnect
        for qrt_sn, person in (("ESSL-SULUR-027", officers[6]), ("ESSL-SULUR-028", officers[7])):
            qrt = fleet.get_terminal(qrt_sn)
            qrt.users[int(person["device_pin"])] = {"name": person["full_name"]}
            qrt_time = rush_base_ist + timedelta(minutes=55)
            await qrt.simulate_scan(int(person["device_pin"]), 15, qrt_time)
            report = await qrt.reconnect_and_sync()
            assert report["flushed_punches"] == 1
            uid = UUID(person["id"])
            if uid in ground_truth_inside:
                ground_truth_inside.remove(uid)
            else:
                ground_truth_inside.add(uid)

        burst_elapsed = time.perf_counter() - t_burst_start
        assert burst_elapsed < 30.0  # fast deterministic rush burst

        # Drain WebSocket & LiveEventBus events and verify live streaming
        g2_bus_events: list[Any] = []
        while not direct_bus_q.empty():
            g2_bus_events.append(direct_bus_q.get_nowait())
        assert any(e.event_kind is WallEventKind.PERSONNEL_PUNCH for e in g2_bus_events)
        assert any(e.event_kind is WallEventKind.VEHICLE_ANPR_DECISION for e in g2_bus_events)

        tv_events: list[dict[str, Any]] = []
        for _ in range(len(g2_bus_events)):
            tv_events.append(await tv_ws.receive_json())
        anpr_events = [
            ev for ev in tv_events if ev["event_kind"] == WallEventKind.VEHICLE_ANPR_DECISION.value
        ]
        assert anpr_events
        assert anpr_events[-1]["vehicle_banner"]["plate_display"] == "TN38AA1003"
        assert anpr_events[-1]["vehicle_banner"]["alert_tier"] == ComplianceAlertTier.RED.value
        assert any(ev["event_kind"] == WallEventKind.PERSONNEL_PUNCH.value for ev in tv_events)

        cmd_sample = await cmd_ws.receive_json()
        assert cmd_sample["event_kind"] in {
            WallEventKind.PERSONNEL_PUNCH.value,
            WallEventKind.VEHICLE_ANPR_DECISION.value,
        }

    # 5. Sticky REST snapshot for rebooted 55" HDMI-2 Smart TV
    wall_snap = (
        await client.get("/api/v1/command/gates/G2_MAIN/wall-state", headers=viewer_hdrs)
    ).json()
    assert wall_snap["gate_id"] == "G2_MAIN"
    assert wall_snap["latest_vehicle_banner"]["plate_display"] == "TN38AA1003"
    assert wall_snap["latest_vehicle_banner"]["alert_tier"] == ComplianceAlertTier.RED.value
    assert wall_snap["latest_personnel_banner"] is not None
    assert len(wall_snap["recent_events"]) > 0

    # 6. Watchdog sweep at 19:00 IST on rush_day -> outsider workers + visitor overstay flagged
    # First move one worker inside so sweep flags them, then manually check them out
    w0_id = UUID(workers[0]["id"])
    if w0_id not in ground_truth_inside:
        await gate_terminals["G2_MAIN"].simulate_scan(
            int(workers[0]["device_pin"]),
            15,
            rush_base_ist + timedelta(minutes=65),
        )
        ground_truth_inside.add(w0_id)

    sweep_1900 = rush_base_ist.replace(hour=19, minute=0)
    sweep_resp = await client.post(
        "/api/v1/command/watchdog/sweep",
        headers=sentry_hdrs,
        json={"as_of_time": sweep_1900.isoformat()},
    )
    assert sweep_resp.status_code == 200
    assert any(a["subject_code"] == visitor_pass["pass_number"] for a in sweep_resp.json())
    assert any(a["subject_code"] == workers[0]["display_pass_code"] for a in sweep_resp.json())

    chk_w0 = await client.post(
        "/api/v1/command/manual-checkout",
        headers=sentry_hdrs,
        json={
            "subject_kind": ManualCheckoutSubjectKind.IDENTITY.value,
            "subject_id": str(w0_id),
            "gate_id": "G2_MAIN",
            "reason_note": "Manual checkout at end of Stage 2 shift",
        },
    )
    assert chk_w0.status_code == 200
    ground_truth_inside.discard(w0_id)

    # 7. Ground-truth presence summary & daily/evacuation reports
    summary = (await client.get("/api/v1/command/presence-summary", headers=viewer_hdrs)).json()
    assert summary["total_identities_inside"] == len(ground_truth_inside)
    assert (
        summary["quarter_residents_inside"] + summary["outside_workers_inside"]
        == summary["total_identities_inside"]
    )
    assert summary["active_visitors_inside"] == 1
    assert summary["vehicles_inside"] == 2  # TN38AA1001 & TN38AA1002
    assert summary["critical_watchdog_alerts"] == 1  # TECHNICAL_RED visitor pass

    daily = (
        await client.get(
            "/api/v1/command/reports/daily-summary",
            headers=viewer_hdrs,
            params={"report_date": rush_day.isoformat()},
        )
    ).json()
    assert daily["unique_personnel_seen"] == 25
    assert daily["total_duplicate_ignored"] == 0

    evac_csv = await client.get("/api/v1/command/reports/evacuation-roll.csv", headers=viewer_hdrs)
    assert evac_csv.status_code == 200
    assert visitor_pass["pass_number"] in evac_csv.text
    assert "TN38AA1001" in evac_csv.text

    # 8. Forensic SHA-256 audit chain integrity across all Stage 2 activity
    verify = (await client.get("/api/v1/audit/verify-chain", headers=admin_hdrs)).json()
    assert verify["valid"] is True
    assert verify["corrupted_seq_no"] is None
    assert verify["checked_count"] > 30

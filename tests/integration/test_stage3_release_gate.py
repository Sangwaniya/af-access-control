"""Stage 3 (v0.8.0) Zero-CDN Air-Gap Bundle Audit & Governance-to-Wall Release Gate."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable, MutableMapping
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.operator import SystemOperator
from shared_contracts.enums import (
    ComplianceAlertTier,
    DeviceOperationalMode,
    EnrollmentModule,
    GatePostureLevel,
    LaneType,
    PunchDecision,
    ResidencyType,
    RuleEffectKind,
    RuleTargetScope,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VerificationMethod,
    WallEventKind,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
)
from simulators.essl_38_fleet_sim import ESSLFleetSimulator
from simulators.station_topology import build_afs_sulur_38_topology

_IST_TZ = ZoneInfo("Asia/Kolkata")
_REPO_ROOT = Path(__file__).resolve().parents[2]
_UI_DIST_DIR = _REPO_ROOT / "apps" / "core_server" / "ui_dist"

_FORBIDDEN_CDN_TOKENS = (
    "googleapis",
    "gstatic",
    "unpkg",
    "jsdelivr",
    "cloudflare",
    "cdn.",
    "fonts.g",
    "polyfill.io",
)
_HTTP_URL_RE = re.compile(r"https?://[^\s\"'`<>)]{0,80}")
_ALLOWED_STATIC_LIB_URL_PREFIXES = (
    "http://www.w3.org/",
    "https://react.dev/errors/",
)
_SENSITIVE_ID_RE = re.compile(
    r"(?:\b\d{4}[ -]\d{4}[ -]\d{4}\b|(?:aadhaar|aadhar|uidai|mynumber)\s*[:=]\s*\d{4,})",
    re.IGNORECASE,
)


class _AsgiWallWsClient:
    """In-process ASGI WebSocket client for Stage 3 Gate TV streaming verification."""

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
            "client": ("127.0.0.1", 51200),
            "server": ("stage3.local", 80),
            "subprotocols": [],
            "state": {},
        }
        self._task: asyncio.Task[None] | None = None
        self.accepted = False
        self.close_code: int | None = None

    async def __aenter__(self) -> _AsgiWallWsClient:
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
async def stage3_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    """Boot complete Stage 3 Core Server with SPA static hosting and seeded admin."""
    db_path = tmp_path / "stage3_release_gate.db"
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
        async with httpx.AsyncClient(transport=transport, base_url="http://stage3.local") as client:
            yield (app, client)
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


async def test_air_gapped_ui_dist_zero_cdn_audit_and_spa_csp(
    stage3_env: tuple[FastAPI, httpx.AsyncClient],
) -> None:
    """Audit ui_dist for zero CDNs/external URLs/PII and verify FastAPI SPA serving + CSP."""
    _, client = stage3_env

    index_html = _UI_DIST_DIR / "index.html"
    assets_dir = _UI_DIST_DIR / "assets"
    assert index_html.is_file(), "ui_dist/index.html missing — run make ui-build"
    js_files = list(assets_dir.glob("*.js"))
    css_files = list(assets_dir.glob("*.css"))
    assert js_files, "Compiled JS bundle missing in ui_dist/assets/"
    assert css_files, "Compiled CSS bundle missing in ui_dist/assets/"

    # Scan every compiled asset byte-for-byte
    for asset_path in [index_html, *js_files, *css_files]:
        content = asset_path.read_text(encoding="utf-8")
        lowered = content.lower()
        for cdn_token in _FORBIDDEN_CDN_TOKENS:
            assert cdn_token not in lowered, (
                f"Forbidden CDN token {cdn_token!r} found in {asset_path.name}"
            )
        assert _SENSITIVE_ID_RE.search(content) is None, (
            f"Potential unredacted national ID pattern found in {asset_path.name}"
        )

        urls = _HTTP_URL_RE.findall(content)
        if asset_path.suffix in {".html", ".css"}:
            assert urls == [], f"Unexpected external URLs in {asset_path.name}: {urls}"
        else:
            disallowed = [
                url for url in urls if not url.startswith(_ALLOWED_STATIC_LIB_URL_PREFIXES)
            ]
            assert disallowed == [], (
                f"External runtime URLs found in {asset_path.name}: {disallowed}"
            )

    # Verify FastAPI serves SPA entrypoints & compiled assets with hardened offline CSP
    expected_csp = (
        "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self'; "
        "connect-src 'self' data: blob: ws: wss:; "
        "manifest-src 'self'; worker-src 'self' blob:; "
        "frame-src 'self' blob: data:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
    )
    for spa_route in ("/", "/login", "/app/command", "/wall/G2_MAIN"):
        resp = await client.get(spa_route)
        assert resp.status_code == 200, f"{spa_route} returned {resp.status_code}"
        assert "AFS Sulur" in resp.text
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["X-Frame-Options"] == "DENY"
        assert resp.headers["Content-Security-Policy"] == expected_csp

    asset_resp = await client.get(f"/assets/{js_files[0].name}")
    assert asset_resp.status_code == 200
    assert asset_resp.headers["Content-Security-Policy"] == expected_csp

    # API routes retain strict default-src 'self' without shadowing
    health_resp = await client.get("/api/v1/system/health")
    assert health_resp.status_code == 200
    assert health_resp.headers["Content-Security-Policy"] == "default-src 'self'"


async def test_stage3_v080_governance_to_wall_end_to_end_gate(
    stage3_env: tuple[FastAPI, httpx.AsyncClient],
) -> None:
    """Verify Tarang Shakti, HIGH_ALERT, BA rule -> simulator punch -> WALL_KIOSK WS & rollback."""
    app, client = stage3_env
    admin_tok = await _login_token(client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_tok = await _login_token(client, "SENTRY-01", "Sentry!123")
    admin_hdrs = {"Authorization": f"Bearer {admin_tok}"}
    sentry_hdrs = {"Authorization": f"Bearer {sentry_tok}"}

    # 1. Register key station terminals (PASS_SECTION, G2_MAIN, G5_TECH, G7_TARANG)
    topology = {spec.serial_number: spec for spec in build_afs_sulur_38_topology()}
    selected_specs = [
        topology["ESSL-SULUR-001"],  # PASS_SECTION
        topology["ESSL-SULUR-003"],  # G2_MAIN
        topology["ESSL-SULUR-015"],  # G5_TECH
        topology["ESSL-SULUR-026"],  # G7_TARANG
    ]
    for idx, spec in enumerate(selected_specs, start=1):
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
                "last_known_ip": f"10.48.0.{idx}",
            },
        )
        assert r_dev.status_code == 201, r_dev.text

    today_ist = datetime.now(_IST_TZ).date()
    valid_from = (today_ist - timedelta(days=1)).isoformat()
    valid_until = (today_ist + timedelta(days=180)).isoformat()

    # Enroll MES worker + Yellow-tier vehicle
    t_wrk = await _mint_ticket(client, admin_hdrs)
    worker = (
        await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_wrk},
            json={
                "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
                "category": StationCategory.MES_WORKER.value,
                "org_prefix": "MES-STG3",
                "service_or_emp_no": "701",
                "full_name": "STAGE THREE TESTER",
                "unit_or_org": "MES SULUR",
                "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
                "valid_from": valid_from,
                "valid_until": valid_until,
                "gate_permissions": [
                    {"gate_id": "G2_MAIN"},
                    {"gate_id": "G5_TECH"},
                ],
            },
        )
    ).json()
    worker_pin = int(worker["device_pin"])

    t_veh = await _mint_ticket(client, admin_hdrs)
    r_veh = await client.post(
        "/api/v1/vehicles",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_veh},
        json={
            "owner_identity_id": worker["id"],
            "plate_number": "TN38BZ4512",
            "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
            "make_model": "Maruti Dzire",
            "color": "Silver",
            "rc_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "dl_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "insurance_expiry": (today_ist + timedelta(days=12)).isoformat(),  # YELLOW
            "puc_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "permit_valid_from": valid_from,
            "permit_valid_until": valid_until,
        },
    )
    assert r_veh.status_code == 201

    # 2. Mint scoped WALL_KIOSK token for G2_MAIN
    t_kiosk = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    kiosk_resp = await client.post(
        "/api/v1/auth/kiosk-display-token",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_kiosk},
        json={
            "gate_id": "G2_MAIN",
            "ttl_days": 30,
            "workstation_label": "Main Gate 55-inch HDMI-2 TV",
        },
    )
    assert kiosk_resp.status_code == 200, kiosk_resp.text
    kiosk_token = str(kiosk_resp.json()["kiosk_token"])

    # 3. Toggle G7_TARANG Tarang Shakti ON
    t_ts = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_ts = await client.post(
        "/api/v1/policies/tarang-shakti/toggle",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_ts},
        json={"activate": True, "reason": "Stage 3 Tarang Shakti readiness check"},
    )
    assert r_ts.status_code == 200, r_ts.text
    assert r_ts.json()["posture_level"] == GatePostureLevel.LEVEL_1_EMERGENCY_SCRAMBLE.value
    assert r_ts.json()["operational_mode"] == DeviceOperationalMode.BIDIRECTIONAL_GATE.value

    # 4. Self-upgrade G2_MAIN to LEVEL_4_HIGH_ALERT
    t_ha = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_ha = await client.put(
        "/api/v1/policies/gates/G2_MAIN/capabilities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_ha},
        json={"posture_level": GatePostureLevel.LEVEL_4_HIGH_ALERT.value},
    )
    assert r_ha.status_code == 200, r_ha.text
    assert r_ha.json()["rfid_card_enabled"] is False
    assert r_ha.json()["block_yellow_vehicles"] is True

    # 5. Add [BA CHECK REQUIRED] custom rule on G2_MAIN
    t_rule = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_rule = await client.post(
        "/api/v1/policies/rules",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_rule},
        json={
            "rule_code": "RULE-STAGE3-BA",
            "display_name": "Stage 3 Mandatory BA Screening",
            "priority": 50,
            "target_scope": RuleTargetScope.PERSONNEL_PUNCH.value,
            "conditions": {
                "gate_ids": ["G2_MAIN"],
                "categories": [StationCategory.MES_WORKER.value],
            },
            "effect_kind": RuleEffectKind.REQUIRE_BA_CHECK_PROMPT.value,
            "rule_message": "Mandatory BA Check at Main Gate",
        },
    )
    assert r_rule.status_code == 201, r_rule.text

    # 6. Sync queued ADMS commands into terminals, then stream onto /ws/gates/G2_MAIN/wall
    fleet = ESSLFleetSimulator(client, specs=selected_specs)
    await fleet.reconnect_all()
    g2_term = fleet.get_terminal("ESSL-SULUR-003")

    async with _AsgiWallWsClient(app, "/ws/gates/G2_MAIN/wall", f"token={kiosk_token}") as wall_ws:
        assert wall_ws.accepted is True
        init_msg = await wall_ws.receive_json()
        assert init_msg["event_kind"] == WallEventKind.HEARTBEAT_STATE.value

        punch_ts = datetime(
            (today_ist + timedelta(days=1)).year,
            (today_ist + timedelta(days=1)).month,
            (today_ist + timedelta(days=1)).day,
            10,
            0,
            0,
            tzinfo=_IST_TZ,
        )
        res = await g2_term.simulate_scan(worker_pin, 15, punch_ts, force_push_duplicate=True)
        assert res == "GREEN_ACCEPTED"

        ws_punch = await wall_ws.receive_json()
        assert ws_punch["event_kind"] == WallEventKind.PERSONNEL_PUNCH.value
        assert ws_punch["personnel_banner"]["display_pass_code"] == worker["display_pass_code"]
        assert ws_punch["personnel_banner"]["ba_check_prompt_required"] is True
        assert "[BA CHECK REQUIRED]" in ws_punch["personnel_banner"]["headline_text"]

        # Trigger ANPR on G2_MAIN HIGH_ALERT (YELLOW vehicle blocked!)
        anpr_resp = await client.post(
            "/api/v1/vehicles/edge/anpr-event",
            headers=sentry_hdrs,
            json={
                "raw_plate_text": "TN38BZ4512",
                "gate_id": "G2_MAIN",
                "lane_type": LaneType.FOUR_WHEELER.value,
                "scanned_at": (punch_ts + timedelta(seconds=15)).isoformat(),
            },
        )
        assert anpr_resp.status_code == 200
        assert anpr_resp.json()["alert_tier"] == ComplianceAlertTier.YELLOW.value
        assert anpr_resp.json()["movement_decision"] == PunchDecision.DENIED_EXPIRED.value

        ws_anpr = await wall_ws.receive_json()
        assert ws_anpr["event_kind"] == WallEventKind.VEHICLE_ANPR_DECISION.value
        assert ws_anpr["vehicle_banner"]["plate_display"] == "TN38BZ4512"
        assert ws_anpr["vehicle_banner"]["sentry_halt_required"] is True

    # Verify sticky wall-state via WALL_KIOSK token on G2_MAIN and rejection on G5_TECH
    snap = await client.get(
        "/api/v1/command/gates/G2_MAIN/wall-state",
        headers={"Authorization": f"Bearer {kiosk_token}"},
    )
    assert snap.status_code == 200
    assert snap.json()["latest_personnel_banner"]["ba_check_prompt_required"] is True
    assert snap.json()["latest_vehicle_banner"]["plate_display"] == "TN38BZ4512"

    assert (
        await client.get(
            "/api/v1/command/gates/G5_TECH/wall-state",
            headers={"Authorization": f"Bearer {kiosk_token}"},
        )
    ).status_code == 403

    # 7. Publish policy v2 and roll back to v1, then verify SHA-256 forensic audit chain
    t_p2 = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_p2 = await client.put(
        "/api/v1/policies/active",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_p2},
        json={
            "change_summary": "Stage 3 temporary tightening",
            "default_duplicate_cooldown_sec": 90,
        },
    )
    assert r_p2.status_code == 200
    assert r_p2.json()["version_no"] == 2

    t_rb = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_POLICY_GOVERNANCE)
    r_rb = await client.post(
        "/api/v1/policies/rollback/1",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_rb},
        json={"change_summary": "Stage 3 gate rollback to v1"},
    )
    assert r_rb.status_code == 200
    assert r_rb.json()["version_no"] == 3
    assert r_rb.json()["policy_payload"]["default_duplicate_cooldown_sec"] == 60

    chain = (await client.get("/api/v1/audit/verify-chain", headers=admin_hdrs)).json()
    assert chain["valid"] is True
    assert chain["corrupted_seq_no"] is None

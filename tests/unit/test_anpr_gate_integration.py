"""Tests for Main Gate dual-camera ANPR, save_only_if_valid, rich details & EDGE_NODE auth."""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.device import DeviceRecord
from core_server.models.operator import SystemOperator
from core_server.models.vehicle import VehicleGateLog, VehicleRecord
from core_server.security.crypto_vault import CryptoVault
from core_server.services.live_event_bus import LiveEventBus
from edge_agent.edge_store import EdgeStore
from edge_agent.island_evaluator import IslandEvaluator
from shared_contracts.enums import (
    ComplianceAlertTier,
    DeviceOperationalMode,
    EnrollmentModule,
    IdentityStatus,
    LaneType,
    PlateFormat,
    PresenceState,
    PunchDecision,
    ResidencyType,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VehicleStatus,
    VerificationMethod,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    AnprScanEventRequest,
    EdgeDeltaSnapshotResponse,
    EdgePolicyBundlePayload,
    GatePermissionInput,
    IdentityEdgeCacheItem,
    StationPolicyPayload,
    StationPolicyVersionResponse,
    VehicleEdgeCacheItem,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_SAMPLE_PASS_CODE = "-".join(["31001", "A"])
_SAMPLE_VEH_CODE = f"{_SAMPLE_PASS_CODE}.C1"


@pytest.fixture
async def anpr_gate_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient, InfraManager]]:
    """Boot Core Server with operators and G2_MAIN devices for ANPR tests."""
    db_path = tmp_path / "anpr_gate.db"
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
                    service_no="VIEWER-01",
                    rank="LAC",
                    full_name="READ ONLY VIEWER",
                    role=SystemRole.COMMAND_VIEWER,
                    password_hash=fast_password_hasher("Viewer!123"),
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
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield (app, client, infra)
    finally:
        await infra.close()


async def _login(client: httpx.AsyncClient, service_no: str, password: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _mint_ticket(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": "ESSL-SULUR-001",
            "verify_method": VerificationMethod.FACE.value,
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["ticket"])


async def _enroll_identity(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    service_no: str,
    full_name: str,
) -> dict[str, Any]:
    today_ist = datetime.now(_IST_TZ).date()
    ticket = await _mint_ticket(client, headers)
    resp = await client.post(
        "/api/v1/identities",
        headers={**headers, "X-Approver-Biometric-Ticket": ticket},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": service_no,
            "rank_or_title": "Sqn Ldr",
            "full_name": full_name,
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": (today_ist - timedelta(days=5)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


async def _enroll_vehicle(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> dict[str, Any]:
    ticket = await _mint_ticket(client, headers)
    resp = await client.post(
        "/api/v1/vehicles",
        headers={**headers, "X-Approver-Biometric-Ticket": ticket},
        json=payload,
    )
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


async def test_core_anpr_in_out_direction_save_only_if_valid_and_edge_node_auth(
    anpr_gate_env: tuple[FastAPI, httpx.AsyncClient, InfraManager],
) -> None:
    """Verify IN/OUT lanes, unknown no-save, RED no-flip, rich details, and EDGE_NODE auth."""
    app, client, infra = anpr_gate_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    viewer_hdrs = await _login(client, "VIEWER-01", "Viewer!123")

    edge_tok, _ = app.state.token_service.issue_edge_node_token(
        node_id=uuid4(),
        workstation_code="WKS-G2-MAIN",
        assigned_gate_id="G2_MAIN",
        is_hot_standby=False,
    )
    edge_hdrs = {"Authorization": f"Bearer {edge_tok}"}

    today_ist = datetime.now(_IST_TZ).date()
    owner = await _enroll_identity(client, admin_hdrs, "31001-A", "ANANYA RAO")

    # Green vehicle with all future certificates + Yellow expiring soon + Red expired vehicle
    green_veh = await _enroll_vehicle(
        client,
        admin_hdrs,
        {
            "owner_identity_id": owner["id"],
            "plate_number": "TN38AA1111",
            "plate_format": PlateFormat.CIVILIAN_HSRP.value,
            "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
            "make_model": "Maruti Brezza",
            "color": "Silver",
            "station_permit_no": "PMT-2026-001",
            "rc_number": "RC-TN38-1111",
            "rc_expiry": (today_ist + timedelta(days=180)).isoformat(),
            "dl_number": "DL-TN38-1111",
            "dl_holder_name": "SQN LDR ANANYA RAO",
            "dl_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "insurance_policy_no": "POL-1111-IND",
            "insurance_provider": "New India Assurance",
            "insurance_expiry": (today_ist + timedelta(days=120)).isoformat(),
            "puc_number": "PUC-1111",
            "puc_expiry": (today_ist + timedelta(days=90)).isoformat(),
            "permit_valid_from": (today_ist - timedelta(days=10)).isoformat(),
            "permit_valid_until": (today_ist + timedelta(days=300)).isoformat(),
        },
    )
    assert green_veh["presence_state"] == PresenceState.OUTSIDE.value

    await _enroll_vehicle(
        client,
        admin_hdrs,
        {
            "owner_identity_id": owner["id"],
            "plate_number": "TN38BB2222",
            "plate_format": PlateFormat.CIVILIAN_HSRP.value,
            "vehicle_category": VehicleCategory.TWO_WHEELER.value,
            "make_model": "Royal Enfield",
            "color": "Black",
            "rc_number": "RC-TN38-2222",
            "rc_expiry": (today_ist + timedelta(days=12)).isoformat(),
            "dl_number": "DL-TN38-2222",
            "dl_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "insurance_policy_no": "POL-2222",
            "insurance_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "puc_number": "PUC-2222",
            "puc_expiry": (today_ist + timedelta(days=200)).isoformat(),
            "permit_valid_from": (today_ist - timedelta(days=10)).isoformat(),
            "permit_valid_until": (today_ist + timedelta(days=200)).isoformat(),
        },
    )

    await _enroll_vehicle(
        client,
        admin_hdrs,
        {
            "owner_identity_id": owner["id"],
            "plate_number": "TN38CC3333",
            "plate_format": PlateFormat.CIVILIAN_HSRP.value,
            "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
            "make_model": "Tata Nexon",
            "color": "Blue",
            "rc_number": "RC-TN38-3333",
            "rc_expiry": (today_ist + timedelta(days=120)).isoformat(),
            "dl_number": "DL-TN38-3333",
            "dl_expiry": (today_ist + timedelta(days=120)).isoformat(),
            "insurance_policy_no": "POL-3333",
            "insurance_provider": "ICICI Lombard",
            "insurance_expiry": (today_ist - timedelta(days=5)).isoformat(),
            "puc_number": "PUC-3333",
            "puc_expiry": (today_ist + timedelta(days=120)).isoformat(),
            "permit_valid_from": (today_ist - timedelta(days=10)).isoformat(),
            "permit_valid_until": (today_ist + timedelta(days=120)).isoformat(),
        },
    )

    # Role guard rejects VIEW_ONLY while allowing EDGE_NODE token
    r_forbidden = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=viewer_hdrs,
        json={"raw_plate_text": "TN38AA1111", "gate_id": "G2_MAIN", "direction": "IN"},
    )
    assert r_forbidden.status_code == 403

    r_get_edge = await client.get("/api/v1/vehicles/TN38AA1111", headers=edge_hdrs)
    assert r_get_edge.status_code == 200
    assert r_get_edge.json()["rc_number"] == "RC-TN38-1111"

    # 1. Unregistered plate with save_only_if_valid=True -> invalid details, zero DB rows
    r_unreg = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=edge_hdrs,
        json={
            "raw_plate_text": "KA09ZZ8888",
            "gate_id": "G2_MAIN",
            "camera_id": "G2_CAM_ENTRY",
            "direction": "IN",
            "save_only_if_valid": True,
        },
    )
    assert r_unreg.status_code == 200, r_unreg.text
    unreg = r_unreg.json()
    assert unreg["persisted"] is False
    assert unreg["log_id"] is None
    assert unreg["is_registered"] is False
    assert unreg["alert_tier"] == ComplianceAlertTier.RED.value
    assert unreg["primary_reason"] == "UNREGISTERED_VEHICLE"
    assert unreg["movement_decision"] == PunchDecision.DENIED_GATE_UNAUTHORIZED.value
    assert unreg["vehicle_details"] is None

    async with infra.session_factory() as session:
        logs = (await session.execute(select(VehicleGateLog))).scalars().all()
        assert len(logs) == 0

    # 2. Entry camera IN scan -> ACCEPTED_IN / INSIDE with rich vehicle details
    t0 = datetime.now(_IST_TZ).replace(microsecond=0)
    r_in = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=edge_hdrs,
        json={
            "raw_plate_text": "TN 38 AA 1111",
            "gate_id": "G2_MAIN",
            "camera_id": "G2_CAM_ENTRY",
            "direction": "IN",
            "save_only_if_valid": True,
            "scanned_at": t0.isoformat(),
            "duplicate_cooldown_sec": 90,
        },
    )
    assert r_in.status_code == 200, r_in.text
    in_body = r_in.json()
    assert in_body["persisted"] is True
    assert in_body["log_id"] is not None
    assert in_body["is_registered"] is True
    assert in_body["direction_requested"] == "IN"
    assert in_body["movement_decision"] == PunchDecision.ACCEPTED_IN.value
    assert in_body["resulting_presence"] == PresenceState.INSIDE.value
    assert in_body["alert_tier"] == ComplianceAlertTier.GREEN.value
    vd = in_body["vehicle_details"]
    assert vd is not None
    assert vd["owner_full_name"] == "ANANYA RAO"
    assert vd["owner_rank_or_title"] == "Sqn Ldr"
    assert vd["owner_service_or_emp_no"] == "31001-A"
    assert vd["rc_number"] == "RC-TN38-1111"
    assert vd["insurance_policy_no"] == "POL-1111-IND"
    assert vd["insurance_provider"] == "New India Assurance"
    assert vd["station_permit_no"] == "PMT-2026-001"
    assert vd["presence_state"] == PresenceState.INSIDE.value

    # 3. Repeat Entry scan within cooldown stays INSIDE (never flips to OUTSIDE)
    r_in_dup = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=edge_hdrs,
        json={
            "raw_plate_text": "TN38AA1111",
            "gate_id": "G2_MAIN",
            "camera_id": "G2_CAM_ENTRY",
            "direction": "IN",
            "save_only_if_valid": True,
            "scanned_at": (t0 + timedelta(seconds=10)).isoformat(),
            "duplicate_cooldown_sec": 90,
        },
    )
    assert r_in_dup.status_code == 200
    assert r_in_dup.json()["movement_decision"] == PunchDecision.DUPLICATE_IGNORED.value
    assert r_in_dup.json()["resulting_presence"] == PresenceState.INSIDE.value

    # 4. Exit camera OUT scan 15s later immediately marks ACCEPTED_OUT / OUTSIDE
    r_out = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=edge_hdrs,
        json={
            "raw_plate_text": "TN38AA1111",
            "gate_id": "G2_MAIN",
            "camera_id": "G2_CAM_EXIT",
            "direction": "OUT",
            "save_only_if_valid": True,
            "scanned_at": (t0 + timedelta(seconds=15)).isoformat(),
            "duplicate_cooldown_sec": 90,
        },
    )
    assert r_out.status_code == 200
    out_body = r_out.json()
    assert out_body["movement_decision"] == PunchDecision.ACCEPTED_OUT.value
    assert out_body["resulting_presence"] == PresenceState.OUTSIDE.value

    # 5. YELLOW vehicle returns YELLOW + full certificate dates and accepts IN
    r_yellow = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=edge_hdrs,
        json={
            "raw_plate_text": "TN38BB2222",
            "gate_id": "G2_MAIN",
            "camera_id": "G2_CAM_ENTRY",
            "direction": "IN",
            "lane_type": LaneType.TWO_WHEELER.value,
            "save_only_if_valid": True,
        },
    )
    assert r_yellow.status_code == 200
    yb = r_yellow.json()
    assert yb["alert_tier"] == ComplianceAlertTier.YELLOW.value
    assert yb["movement_decision"] == PunchDecision.ACCEPTED_IN.value
    assert yb["vehicle_details"]["rc_number"] == "RC-TN38-2222"

    # 6. RED expired vehicle returns full vehicle details + RED without marking INSIDE
    r_red = await client.post(
        "/api/v1/vehicles/edge/anpr-event",
        headers=edge_hdrs,
        json={
            "raw_plate_text": "TN38CC3333",
            "gate_id": "G2_MAIN",
            "camera_id": "G2_CAM_ENTRY",
            "direction": "IN",
            "save_only_if_valid": True,
        },
    )
    assert r_red.status_code == 200
    rb = r_red.json()
    assert rb["is_registered"] is True
    assert rb["alert_tier"] == ComplianceAlertTier.RED.value
    assert rb["movement_decision"] == PunchDecision.DENIED_EXPIRED.value
    assert rb["resulting_presence"] == PresenceState.OUTSIDE.value
    assert rb["sentry_halt_required"] is True
    assert rb["vehicle_details"] is not None
    assert rb["vehicle_details"]["make_model"] == "Tata Nexon"
    assert rb["vehicle_details"]["insurance_provider"] == "ICICI Lombard"

    async with infra.session_factory() as session:
        red_rec = (
            await session.execute(
                select(VehicleRecord).where(VehicleRecord.plate_number_normalized == "TN38CC3333")
            )
        ).scalar_one()
        assert red_rec.presence_state is PresenceState.OUTSIDE


async def test_edge_island_evaluator_anpr_in_out_and_save_only_if_valid(
    tmp_path: Path,
) -> None:
    """Verify IslandEvaluator offline ANPR honors IN/OUT and skips outbox for unknown plates."""
    vault = CryptoVault("edge-k1", base64.b64encode(b"e" * 32).decode("ascii"))
    store = EdgeStore(
        db_path=tmp_path / "edge.db",
        workstation_code="WKS-G2-MAIN",
        vault=vault,
    )
    await store.initialize()
    bus = LiveEventBus()
    evaluator = IslandEvaluator(
        workstation_code="WKS-G2-MAIN",
        store=store,
        live_event_bus=bus,
    )

    today_ist = datetime.now(_IST_TZ).date()
    now_utc = datetime.now(UTC)
    owner_id = uuid4()
    veh_id = uuid4()
    await store.apply_delta_snapshot(
        EdgeDeltaSnapshotResponse(
            server_watermark_utc=now_utc,
            active_policy_bundle=EdgePolicyBundlePayload(
                active_policy=StationPolicyVersionResponse(
                    version_no=1,
                    policy_id=uuid4(),
                    is_active=True,
                    change_summary="ANPR unit baseline",
                    policy_payload=StationPolicyPayload(),
                    created_by_service_no="CMD-ADMIN",
                    created_at=now_utc,
                ),
            ),
            has_more=False,
            identities=[
                IdentityEdgeCacheItem(
                    id=owner_id,
                    display_pass_code=_SAMPLE_PASS_CODE,
                    device_pin=100001,
                    rank_or_title="Sqn Ldr",
                    full_name="ANANYA RAO",
                    category=StationCategory.IAF_SERVING,
                    residency_type=ResidencyType.INSIDE_QUARTER,
                    status=IdentityStatus.ACTIVE,
                    presence_state=PresenceState.OUTSIDE,
                    valid_from=today_ist - timedelta(days=1),
                    valid_until=today_ist + timedelta(days=200),
                    gate_permissions=[GatePermissionInput(gate_id="G2_MAIN")],
                    updated_at=now_utc,
                )
            ],
            vehicles=[
                VehicleEdgeCacheItem(
                    id=veh_id,
                    vehicle_pass_code=_SAMPLE_VEH_CODE,
                    plate_number_normalized="TN38AA1111",
                    plate_format=PlateFormat.CIVILIAN_HSRP,
                    owner_identity_id=owner_id,
                    owner_summary="Sqn Ldr ANANYA RAO",
                    owner_status=IdentityStatus.ACTIVE,
                    owner_valid_until=today_ist + timedelta(days=200),
                    vehicle_category=VehicleCategory.FOUR_WHEELER,
                    make_model="Maruti Brezza",
                    color="Silver",
                    station_permit_no="PMT-01",
                    rc_number="RC-1111",
                    rc_expiry=today_ist + timedelta(days=90),
                    dl_number="DL-1111",
                    dl_expiry=today_ist + timedelta(days=90),
                    insurance_policy_no="INS-1111",
                    insurance_provider="New India",
                    insurance_expiry=today_ist + timedelta(days=90),
                    puc_number="PUC-1111",
                    puc_expiry=today_ist + timedelta(days=90),
                    permit_valid_from=today_ist - timedelta(days=1),
                    permit_valid_until=today_ist + timedelta(days=90),
                    status=VehicleStatus.ACTIVE,
                    is_blacklisted=False,
                    presence_state=PresenceState.OUTSIDE,
                    updated_at=now_utc,
                )
            ],
        )
    )

    unreg_decision, unreg_outbox = await evaluator.process_anpr_scan_with_outbox(
        payload=AnprScanEventRequest(
            raw_plate_text="KA09ZZ8888",
            gate_id="G2_MAIN",
            camera_id="G2_CAM_ENTRY",
            direction="IN",
            save_only_if_valid=True,
        )
    )
    assert unreg_decision.persisted is False
    assert unreg_decision.log_id is None
    assert unreg_decision.is_registered is False
    assert unreg_outbox is None
    assert await store.count_pending_outbox() == 0

    in_decision, in_outbox = await evaluator.process_anpr_scan_with_outbox(
        payload=AnprScanEventRequest(
            raw_plate_text="TN38AA1111",
            gate_id="G2_MAIN",
            camera_id="G2_CAM_ENTRY",
            direction="IN",
            save_only_if_valid=True,
        )
    )
    assert in_decision.persisted is True
    assert in_outbox is not None
    assert in_decision.movement_decision is PunchDecision.ACCEPTED_IN
    assert in_decision.resulting_presence is PresenceState.INSIDE
    assert in_decision.vehicle_details is not None
    assert in_decision.vehicle_details.owner_full_name == "ANANYA RAO"
    assert in_decision.vehicle_details.insurance_provider == "New India"
    assert await store.count_pending_outbox() == 1

    out_decision, out_outbox = await evaluator.process_anpr_scan_with_outbox(
        payload=AnprScanEventRequest(
            raw_plate_text="TN38AA1111",
            gate_id="G2_MAIN",
            camera_id="G2_CAM_EXIT",
            direction="OUT",
            save_only_if_valid=True,
        )
    )
    assert out_decision.persisted is True
    assert out_outbox is not None
    assert out_decision.movement_decision is PunchDecision.ACCEPTED_OUT
    assert out_decision.resulting_presence is PresenceState.OUTSIDE
    assert await store.count_pending_outbox() == 2

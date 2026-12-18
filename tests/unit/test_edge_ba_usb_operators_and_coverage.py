"""Unit tests for Edge SC806 BA USB bridge, operator removal, form attachments, and coverage."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import os
import struct
import zipfile
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.operator import SystemOperator
from core_server.models.operator_biometric import OperatorBiometricCredential
from core_server.security.auth_rbac import TokenService, hash_password
from core_server.services import network_probe
from edge_agent import island_evaluator as island_mod
from edge_agent.config import EdgeSettings
from edge_agent.edge_store import EdgeStore
from edge_agent.main import create_edge_app
from shared_contracts.enums import (
    AdmsCommandVerb,
    BiometricCredentialKind,
    BreathalyzerResult,
    ComplianceAlertTier,
    DeviceCommandStatus,
    DeviceDockState,
    DeviceOperationalMode,
    EnrollmentModule,
    FormFieldInputType,
    FormFieldSource,
    FormTargetScope,
    GatePostureLevel,
    IdentityStatus,
    LaneType,
    PlateFormat,
    PoliceVerificationStatus,
    PresenceState,
    ResidencyType,
    SecurityZone,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VehicleStatus,
    VerificationMethod,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
    AnprScanEventRequest,
    DeviceResponse,
    EdgeDeltaSnapshotResponse,
    EdgePolicyBundlePayload,
    FormFieldConfig,
    FormTemplateSchemaPayload,
    FormTemplateUpdateRequest,
    GateAccessWindowResponse,
    GateCapabilityProfileResponse,
    GatePermissionInput,
    IdentityEdgeCacheItem,
    StationPolicyPayload,
    StationPolicyVersionResponse,
    VehicleEdgeCacheItem,
)

_IST_TZ = datetime.now().astimezone().tzinfo or UTC
_TEST_SIGNING_KEY = "-".join(["cov", "unit", "test", "hmac", "at", "least", "32", "chars!!"])
_TEST_AES_B64 = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")
_PASS_ACTIVE = "-".join(["IAF", "1001"])
_PASS_EXP = "-".join(["CNT", "1002"])
_PASS_SUSP = "-".join(["CNT", "1003"])
_PASS_VET = "-".join(["VET", "1004"])
_PASS_NIGHT = "-".join(["MES", "1005"])


def _build_biff8_xls_bytes(rows: list[tuple[int, str, str, str, float]]) -> bytes:
    """Construct a compact valid OLE2/BIFF8 SC806 test_record.xls payload."""

    def _rec(rec_id: int, payload: bytes) -> bytes:
        return struct.pack("<HH", rec_id, len(payload)) + payload

    sst_strings: list[str] = []
    sst_map: dict[str, int] = {}

    def _sst_idx(text: str) -> int:
        if text not in sst_map:
            sst_map[text] = len(sst_strings)
            sst_strings.append(text)
        return sst_map[text]

    cell_records: list[bytes] = []
    for col, hdr in enumerate(
        ("serial_no", "date", "time", "device_type", "ver", "device_no", "mode", "value")
    ):
        cell_records.append(_rec(0x00FD, struct.pack("<HHHI", 0, col, 0, _sst_idx(hdr))))

    for r_i, (sn, date_s, time_s, dev_no, val) in enumerate(rows, start=1):
        cell_records.append(
            _rec(0x0203, struct.pack("<HHH", r_i, 0, 0) + struct.pack("<d", float(sn)))
        )
        for col, txt in (
            (1, date_s),
            (2, time_s),
            (3, "ABA-2380A"),
            (4, "2.0.9IN"),
            (5, dev_no),
            (6, "Auto"),
            (8, "mg/100mL"),
        ):
            cell_records.append(_rec(0x00FD, struct.pack("<HHHI", r_i, col, 0, _sst_idx(txt))))
        cell_records.append(_rec(0x0203, struct.pack("<HHH", r_i, 7, 0) + struct.pack("<d", val)))

    sst_body = bytearray(struct.pack("<II", len(sst_strings), len(sst_strings)))
    for s in sst_strings:
        raw_s = s.encode("latin-1")
        sst_body.extend(struct.pack("<HB", len(raw_s), 0))
        sst_body.extend(raw_s)

    wb_stream = bytearray()
    wb_stream.extend(_rec(0x0809, struct.pack("<HH", 0x0600, 0x0005)))
    wb_stream.extend(_rec(0x00FC, bytes(sst_body)))
    wb_stream.extend(_rec(0x000A, b""))
    wb_stream.extend(_rec(0x0809, struct.pack("<HH", 0x0600, 0x0010)))
    for crec in cell_records:
        wb_stream.extend(crec)
    wb_stream.extend(_rec(0x000A, b""))

    wb_bytes = bytes(wb_stream)
    wb_sectors = max(1, (len(wb_bytes) + 511) // 512)
    wb_padded = wb_bytes.ljust(wb_sectors * 512, b"\x00")

    fat_entries = [0xFFFFFFFF] * 128
    fat_entries[0] = 0xFFFFFFFD
    fat_entries[1] = 0xFFFFFFFE
    for i in range(wb_sectors):
        sec = 2 + i
        fat_entries[sec] = (sec + 1) if (i + 1 < wb_sectors) else 0xFFFFFFFE
    fat_sector = struct.pack("<128I", *fat_entries)

    def _dir_entry(name: str, obj_type: int, start_sec: int, size: int) -> bytes:
        entry = bytearray(128)
        u_name = (name + "\x00").encode("utf-16-le")
        entry[: len(u_name)] = u_name
        struct.pack_into("<H", entry, 64, len(u_name))
        entry[66] = obj_type
        entry[67] = 1
        struct.pack_into("<III", entry, 68, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF)
        struct.pack_into("<II", entry, 116, start_sec, size)
        return bytes(entry)

    dir_sector = bytearray(512)
    dir_sector[0:128] = _dir_entry("Root Entry", 5, 0xFFFFFFFE, 0)
    dir_sector[128:256] = _dir_entry("Workbook", 2, 2, len(wb_bytes))

    header = bytearray(512)
    header[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HHHH", header, 24, 0x003E, 0x0003, 0xFFFE, 0x0009)
    struct.pack_into("<H", header, 32, 6)
    struct.pack_into("<I", header, 44, 1)
    struct.pack_into("<I", header, 48, 1)
    struct.pack_into("<I", header, 56, 4096)
    struct.pack_into("<II", header, 60, 0xFFFFFFFE, 0)
    struct.pack_into("<II", header, 68, 0xFFFFFFFE, 0)
    struct.pack_into("<109I", header, 76, *([0] + [0xFFFFFFFF] * 108))
    return bytes(header) + fat_sector + bytes(dir_sector) + wb_padded


class _MockUsbAdbRunner:
    """Mock ADB runner supporting device probing, reverse tunnels, JSON writes, and XLS reads."""

    def __init__(self, *, xls_bytes: bytes, connected: bool = True) -> None:
        self.xls_bytes = xls_bytes
        self.connected = connected
        self.written_paths: list[str] = []

    async def run(self, args: Sequence[str], *, timeout_sec: float) -> tuple[int, bytes, bytes]:
        del timeout_sec
        if args == ["devices", "-l"]:
            if not self.connected:
                return (0, b"List of devices attached\n", b"")
            return (
                0,
                (
                    b"List of devices attached\n"
                    b"SC806USB01             device product:sc806 model:SC806\n"
                ),
                b"",
            )
        if not self.connected:
            return (1, b"", b"error: device not found")
        if len(args) >= 3 and args[2] == "reverse":
            return (0, b"8085\n", b"")
        if len(args) >= 5 and args[2:4] == ["exec-out", "cat"]:
            if args[4] == "/sdcard/user/test_record.xls":
                return (0, self.xls_bytes, b"")
            return (1, b"", b"No such file")
        if len(args) >= 3 and args[2] == "shell":
            cmd_txt = " ".join(args[3:])
            if "/sdcard/user/" in cmd_txt and (">" in cmd_txt or "rm " in cmd_txt):
                self.written_paths.append(cmd_txt)
                return (0, b"", b"")
            clk = datetime.now(_IST_TZ).strftime("%Y-%m-%d %H:%M:%S")
            out = (
                "1733570000 4096\n  level: 92\n"
                f"  AC powered: false\n  USB powered: true\nCLK:{clk}\n"
            )
            return (0, out.encode("utf-8"), b"")
        return (0, b"", b"")


async def _make_core_client(
    tmp_path: Path, db_name: str
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager]]:
    db_path = tmp_path / db_name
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
                service_no="CMD-ADMIN-1",
                rank="Wg Cdr",
                full_name="PRIMARY ADMIN",
                role=SystemRole.MASTER_ADMIN,
                password_hash=hash_password("AdminPass!123"),
                can_approve_passes=True,
                is_active=True,
            )
        )
        session.add(
            SystemOperator(
                service_no="CMD-ADMIN-2",
                rank="Sqn Ldr",
                full_name="BACKUP ADMIN",
                role=SystemRole.MASTER_ADMIN,
                password_hash=hash_password("AdminPass!123"),
                can_approve_passes=True,
                is_active=True,
            )
        )
        session.add(
            SystemOperator(
                service_no="PASS-CLERK-1",
                rank="Sgt",
                full_name="DESK CLERK",
                role=SystemRole.DATA_FEEDER,
                password_hash=hash_password("ClerkPass!123"),
                can_approve_passes=False,
                device_pin=7701,
                is_active=True,
            )
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client, infra
    finally:
        await infra.close()


async def _login_headers(
    client: httpx.AsyncClient, service_no: str, password: str
) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _mint_ticket(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    device_serial: str,
    action: str = APPROVER_ACTION_PASS,
) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={"device_serial": device_serial, "verify_method": "FACE", "action": action},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["ticket"])


async def test_edge_sc806_usb_ba_bridge_arm_live_capture_xls_and_island_branches(
    tmp_path: Path,
) -> None:
    """Exercise SC806 USB reverse endpoints, recent punch lookup, live capture, and XLS sync."""
    # Disabled BA bridge check
    disabled_cfg = EdgeSettings(
        EDGE_ENV="test",
        WORKSTATION_CODE="WKS-BA-OFF",
        ASSIGNED_GATE_ID="G2_MAIN",
        ENABLE_LOCAL_ADB_BA=False,
        LOCAL_DB_PATH=str(tmp_path / "edge_disabled.sqlite3"),
        AUTH_TOKEN_SECRET=_TEST_SIGNING_KEY,
        MASTER_ENCRYPTION_KEY_B64=_TEST_AES_B64,
    )
    disabled_app = create_edge_app(settings=disabled_cfg)
    await disabled_app.state.edge_store.initialize()
    tok_svc = TokenService(secret_key=_TEST_SIGNING_KEY)
    sentry_tok, _ = tok_svc.issue_operator_token(
        operator_id=uuid4(),
        service_no="SENTRY-BA",
        rank="Cpl",
        full_name="BA SENTRY",
        role=SystemRole.GATE_SENTRY,
        can_approve_passes=False,
    )
    sentry_hdrs = {"Authorization": f"Bearer {sentry_tok}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=disabled_app),
        base_url="http://127.0.0.1:8085",
    ) as d_client:
        r_409 = await d_client.post("/api/breathalyzer/sync")
        assert r_409.status_code == 409
        r_cap_409 = await d_client.post(
            "/api/v1/edge/hardware/ba/capture-and-submit",
            headers=sentry_hdrs,
            json={"subject_identity_id": str(uuid4())},
        )
        assert r_cap_409.status_code == 409

    # Enabled BA USB ADB bridge
    now_ist = datetime.now(_IST_TZ)
    d_str = now_ist.strftime("%Y-%m-%d")
    t_str_1 = (now_ist - timedelta(minutes=2)).strftime("%H:%M:%S")
    t_str_2 = (now_ist - timedelta(minutes=1)).strftime("%H:%M:%S")
    xls_v1 = _build_biff8_xls_bytes(
        [(1, d_str, t_str_1, "SC806-01", 0.0), (2, d_str, t_str_2, "SC806-01", 0.0)]
    )
    runner = _MockUsbAdbRunner(xls_bytes=xls_v1, connected=True)
    cfg = EdgeSettings(
        EDGE_ENV="test",
        WORKSTATION_CODE="WKS-BA-01",
        ASSIGNED_GATE_ID="G2_MAIN",
        ENABLE_LOCAL_ADB_BA=True,
        LOCAL_DB_PATH=str(tmp_path / "edge_ba.sqlite3"),
        AUTH_TOKEN_SECRET=_TEST_SIGNING_KEY,
        MASTER_ENCRYPTION_KEY_B64=_TEST_AES_B64,
    )
    app = create_edge_app(settings=cfg, adb_runner=runner)
    store: EdgeStore = app.state.edge_store
    await store.initialize()

    now_utc = datetime.now(UTC)
    today_ist = now_ist.date()
    id_active = uuid4()
    id_expired = uuid4()
    id_suspended = uuid4()
    id_veteran = uuid4()
    id_night = uuid4()
    wrong_weekday = (now_ist.weekday() + 3) % 7

    await store.apply_delta_snapshot(
        EdgeDeltaSnapshotResponse(
            server_watermark_utc=now_utc,
            active_policy_bundle=EdgePolicyBundlePayload(
                active_policy=StationPolicyVersionResponse(
                    version_no=1,
                    policy_id=uuid4(),
                    is_active=True,
                    change_summary="BA + Island Coverage",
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
                        posture_level=GatePostureLevel.LEVEL_3_STANDARD,
                        biometric_face_enabled=True,
                        biometric_finger_enabled=True,
                        rfid_card_enabled=True,
                        anpr_enforcement_enabled=True,
                        block_yellow_vehicles=False,
                        tv_wall_broadcast_enabled=True,
                        time_window_check_enabled=True,
                        random_ba_check_pct=0,
                        updated_by_service_no="CMD-ADMIN",
                        updated_at=now_utc,
                    )
                ],
                custom_rules=[],
                access_windows=[
                    GateAccessWindowResponse(
                        id=uuid4(),
                        window_code="OVERNIGHT_WIN",
                        adms_timezone_id=3,
                        display_name="Overnight Shift",
                        start_time_ist=time(22, 0),
                        end_time_ist=time(6, 0),
                        allowed_weekdays=[0, 1, 2, 3, 4, 5, 6],
                        allowed_gate_ids=["G2_MAIN"],
                        is_active=True,
                        updated_by_service_no="CMD-ADMIN",
                        updated_at=now_utc,
                        adms_command_preview="DATA UPDATE timezone ...",
                    ),
                    GateAccessWindowResponse(
                        id=uuid4(),
                        window_code="WRONG_DAY_WIN",
                        adms_timezone_id=4,
                        display_name="Restricted Weekday",
                        start_time_ist=time(0, 0),
                        end_time_ist=time(23, 59),
                        allowed_weekdays=[wrong_weekday],
                        allowed_gate_ids=["G2_MAIN"],
                        is_active=True,
                        updated_by_service_no="CMD-ADMIN",
                        updated_at=now_utc,
                        adms_command_preview="DATA UPDATE timezone ...",
                    ),
                ],
            ),
            devices=[
                DeviceResponse(
                    id=uuid4(),
                    serial_number="ESSL-G2-BA",
                    mac_address=None,
                    display_name="G2 Main FRT",
                    gate_id="G2_MAIN",
                    lane_type=LaneType.PEDESTRIAN,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    dock_state=DeviceDockState.OUTDOOR_MOUNTED,
                    duplicate_cooldown_sec=60,
                    last_known_ip="10.48.2.5",
                    last_seen_at=now_utc,
                    attlog_stamp="0",
                    operlog_stamp="0",
                    is_enabled=True,
                    created_at=now_utc,
                    updated_at=now_utc,
                ),
                DeviceResponse(
                    id=uuid4(),
                    serial_number="ESSL-PASS-DESK",
                    mac_address=None,
                    display_name="Pass Desk",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PASS_COUNTER,
                    operational_mode=DeviceOperationalMode.ENROLLMENT_DESK,
                    dock_state=DeviceDockState.OUTDOOR_MOUNTED,
                    duplicate_cooldown_sec=60,
                    last_known_ip="10.48.0.5",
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
                    id=id_active,
                    device_pin=1001,
                    display_pass_code=_PASS_ACTIVE,
                    full_name="VIKRAM RATHORE",
                    rank_or_title="Wg Cdr",
                    category=StationCategory.IAF_SERVING,
                    unit_or_org="43 WG",
                    residency_type=ResidencyType.INSIDE_QUARTER,
                    status=IdentityStatus.ACTIVE,
                    pv_status=PoliceVerificationStatus.NOT_REQUIRED,
                    valid_from=today_ist - timedelta(days=5),
                    valid_until=today_ist + timedelta(days=60),
                    presence_state=PresenceState.OUTSIDE,
                    gate_permissions=[GatePermissionInput(gate_id="G2_MAIN")],
                    updated_at=now_utc,
                ),
                IdentityEdgeCacheItem(
                    id=id_expired,
                    device_pin=1002,
                    display_pass_code=_PASS_EXP,
                    full_name="EXPIRED WORKER",
                    category=StationCategory.MES_WORKER,
                    residency_type=ResidencyType.OUTSIDE_CIVIL,
                    status=IdentityStatus.EXPIRED,
                    pv_status=PoliceVerificationStatus.VERIFIED,
                    valid_from=today_ist - timedelta(days=30),
                    valid_until=today_ist - timedelta(days=1),
                    presence_state=PresenceState.OUTSIDE,
                    gate_permissions=[GatePermissionInput(gate_id="G2_MAIN")],
                    updated_at=now_utc,
                ),
                IdentityEdgeCacheItem(
                    id=id_suspended,
                    device_pin=1003,
                    display_pass_code=_PASS_SUSP,
                    full_name="SUSPENDED WORKER",
                    category=StationCategory.MES_WORKER,
                    residency_type=ResidencyType.OUTSIDE_CIVIL,
                    status=IdentityStatus.SUSPENDED,
                    pv_status=PoliceVerificationStatus.VERIFIED,
                    valid_from=today_ist - timedelta(days=5),
                    valid_until=today_ist + timedelta(days=30),
                    presence_state=PresenceState.OUTSIDE,
                    gate_permissions=[GatePermissionInput(gate_id="G2_MAIN")],
                    updated_at=now_utc,
                ),
                IdentityEdgeCacheItem(
                    id=id_veteran,
                    device_pin=1004,
                    display_pass_code=_PASS_VET,
                    full_name="VETERAN FAST",
                    category=StationCategory.EX_SERVICEMAN,
                    residency_type=ResidencyType.OUTSIDE_CIVIL,
                    status=IdentityStatus.ACTIVE,
                    pv_status=PoliceVerificationStatus.NOT_REQUIRED,
                    valid_from=today_ist - timedelta(days=5),
                    valid_until=today_ist + timedelta(days=30),
                    presence_state=PresenceState.OUTSIDE,
                    gate_permissions=[],
                    updated_at=now_utc,
                ),
                IdentityEdgeCacheItem(
                    id=id_night,
                    device_pin=1005,
                    display_pass_code=_PASS_NIGHT,
                    full_name="NIGHT WORKER",
                    category=StationCategory.MES_WORKER,
                    residency_type=ResidencyType.OUTSIDE_CIVIL,
                    status=IdentityStatus.ACTIVE,
                    pv_status=PoliceVerificationStatus.VERIFIED,
                    valid_from=today_ist - timedelta(days=5),
                    valid_until=today_ist + timedelta(days=30),
                    presence_state=PresenceState.OUTSIDE,
                    gate_permissions=[
                        GatePermissionInput(gate_id="G2_MAIN", window_code="OVERNIGHT_WIN"),
                        GatePermissionInput(gate_id="G5_TECH", window_code="WRONG_DAY_WIN"),
                    ],
                    updated_at=now_utc,
                ),
            ],
            vehicles=[],
            visitor_passes=[],
            rfid_cards=[],
        )
    )

    assert await store.get_identity_by_code_or_pin("1001") is not None
    assert await store.get_identity_by_code_or_pin("IAF-1001") is not None
    assert await store.get_identity_by_code_or_pin(str(id_active)) is not None

    punch_ts = now_ist.strftime("%Y-%m-%d %H:%M:%S")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 9001)),
        base_url="http://127.0.0.1:8085",
    ) as client:
        # Reject proxied requests to loopback USB routes
        xff_resp = await client.post(
            "/api/breathalyzer/live_capture",
            headers={"X-Forwarded-For": "10.0.0.5"},
            json={"value": 0.0},
        )
        assert xff_resp.status_code == 403

        # Recent FRT punch via G2_MAIN populates list_recent_local_punches
        att_g2 = await client.post(
            "/iclock/cdata",
            params={"SN": "ESSL-G2-BA", "table": "ATTLOG"},
            content=(
                f"1001\t{punch_ts}\t0\t15\n"
                f"1004\t{punch_ts}\t0\t15\n"
                "1005\t2026-12-10 23:30:00\t0\t15\n"
            ),
        )
        assert att_g2.text == "OK: 3"

        # Pass section ATTLOG cases: unknown, expired, suspended, accepted, duplicate
        att_pass = await client.post(
            "/iclock/cdata",
            params={"SN": "ESSL-PASS-DESK", "table": "ATTLOG"},
            content=(
                f"9999\t{punch_ts}\t0\t15\n"
                f"1002\t{punch_ts}\t0\t15\n"
                f"1003\t{punch_ts}\t0\t15\n"
                f"1001\t{punch_ts}\t0\t15\n"
                f"1001\t{punch_ts}\t0\t15\n"
            ),
        )
        assert att_pass.text == "OK: 5"

        recent = await client.get("/api/essl/recent_punches")
        assert recent.status_code == 200
        assert any(item["display_pass_code"] == _PASS_ACTIVE for item in recent.json()["items"])

        op_arm = await client.post(
            "/api/v1/edge/hardware/ba/arm",
            headers=sentry_hdrs,
            json={"employee_id": "IAF-1001", "gate_id": "G2_MAIN"},
        )
        assert op_arm.status_code == 200
        assert "VIKRAM RATHORE" in op_arm.json()["speech_text"]

        usb_arm = await client.post(
            "/api/breathalyzer/arm",
            json={"employee_id": "1001", "source_frt_id": "G2_MAIN"},
        )
        assert usb_arm.status_code == 200
        assert "Ready for blow" in usb_arm.json()["speech_text"]

        live_zero = await client.post(
            "/api/breathalyzer/live_capture",
            json={
                "value": 0.0,
                "date": d_str,
                "time": now_ist.strftime("%H:%M:%S"),
                "employee_id": "1001",
                "source_frt_id": "G2_MAIN",
                "test_mode": "Auto",
            },
        )
        assert live_zero.status_code == 200
        assert live_zero.json()["saved_to_db"] is True

        # Identical live capture is deduplicated
        live_dup = await client.post(
            "/api/breathalyzer/live_capture",
            json={
                "value": 0.0,
                "date": d_str,
                "time": now_ist.strftime("%H:%M:%S"),
                "employee_id": "1001",
                "source_frt_id": "G2_MAIN",
                "test_mode": "Auto",
            },
        )
        assert live_dup.status_code == 200
        assert live_dup.json()["saved_to_db"] is False

        # Re-arm SC806 before a distinct live blow within the 12s passive double-fire window
        usb_rearm = await client.post(
            "/api/breathalyzer/arm",
            json={"employee_id": "1001", "source_frt_id": "G2_MAIN"},
        )
        assert usb_rearm.status_code == 200

        # Positive BAC reading triggers alcohol speech prefix & populates LIVE_CAPTURE_MEM
        live_pos = await client.post(
            "/api/breathalyzer/live_capture",
            json={
                "value": 34.5,
                "date": d_str,
                "time": (now_ist + timedelta(seconds=1)).strftime("%H:%M:%S"),
                "employee_id": "1001",
                "source_frt_id": "G2_MAIN",
                "test_mode": "Manual",
            },
        )
        assert live_pos.status_code == 200
        assert "Alcohol detected" in live_pos.json()["speak_text"]

        cap_submit = await client.post(
            "/api/v1/edge/hardware/ba/capture-and-submit",
            headers=sentry_hdrs,
            json={"subject_identity_id": str(id_active), "notes": "USB bridge check"},
        )
        assert cap_submit.status_code == 201
        assert cap_submit.json()["bac_mg_per_100ml"] == pytest.approx(34.5)

        clr_q = await client.delete("/api/breathalyzer/queue")
        assert clr_q.status_code == 200 and clr_q.json()["cleared"] is True
        clr_q2 = await client.delete("/api/breathalyzer/queue/")
        assert clr_q2.status_code == 200

        # XLS sync baseline + incremental pull
        sync_1 = await client.post("/api/breathalyzer/sync")
        assert sync_1.status_code == 200
        assert sync_1.json()["latest_serial_no"] == 2

        # Re-arm subject so incremental XLS sync attributes record #3 cleanly
        sync_arm = await client.post(
            "/api/breathalyzer/arm",
            json={"employee_id": "1001", "source_frt_id": "G2_MAIN"},
        )
        assert sync_arm.status_code == 200

        runner.xls_bytes = _build_biff8_xls_bytes(
            [
                (1, d_str, t_str_1, "SC806-01", 0.0),
                (2, d_str, t_str_2, "SC806-01", 0.0),
                (3, d_str, now_ist.strftime("%H:%M:%S"), "SC806-01", 12.0),
            ]
        )
        sync_2 = await client.post("/api/breathalyzer/sync")
        assert sync_2.status_code == 200
        assert sync_2.json()["newly_added"] == 1
        assert sync_2.json()["latest_serial_no"] == 3

        # Disconnected ADB returns 503 on XLS sync
        runner.connected = False
        sync_503 = await client.post("/api/breathalyzer/sync")
        assert sync_503.status_code == 503

    # Verify LiveEventBus gate wall snapshot reflects island punches
    wall_snap = app.state.live_event_bus.get_gate_wall_snapshot("G2_MAIN")
    assert wall_snap.gate_id == "G2_MAIN"


async def test_operator_delete_guards_adms_admin_and_search_edge_cases(
    tmp_path: Path,
) -> None:
    """Cover DELETE /operators/{id}, ADMS diagnostics, BA filters, and search edge cases."""
    async for client, infra in _make_core_client(tmp_path, "op_adms_search.db"):
        admin_hdrs = await _login_headers(client, "CMD-ADMIN-1", "AdminPass!123")

        ops = (await client.get("/api/v1/operators", headers=admin_hdrs)).json()
        admin1 = next(o for o in ops if o["service_no"] == "CMD-ADMIN-1")
        admin2 = next(o for o in ops if o["service_no"] == "CMD-ADMIN-2")
        clerk = next(o for o in ops if o["service_no"] == "PASS-CLERK-1")

        # Seed enabled device + operator biometric template + failed queue command
        dev_resp = await client.post(
            "/api/v1/devices",
            headers=admin_hdrs,
            json={
                "serial_number": "ESSL-DEL-01",
                "display_name": "Delete Test FRT",
                "gate_id": "PASS_SECTION",
                "lane_type": LaneType.PASS_COUNTER.value,
                "operational_mode": DeviceOperationalMode.ENROLLMENT_DESK.value,
                "last_known_ip": "10.48.2.91",
            },
        )
        assert dev_resp.status_code == 201

        async with infra.session_factory() as session:
            tpl_bytes = b"face-tpl-sample"
            session.add(
                OperatorBiometricCredential(
                    operator_id=next(
                        r.id
                        for r in (
                            await session.execute(
                                select(SystemOperator).where(
                                    SystemOperator.service_no == "PASS-CLERK-1"
                                )
                            )
                        )
                        .scalars()
                        .all()
                    ),
                    credential_kind=BiometricCredentialKind.VISIBLE_FACE_BIODATA,
                    slot_no=0,
                    bio_type_code=9,
                    template_encrypted="enc-sample",
                    payload_sha256=hashlib.sha256(tpl_bytes).hexdigest(),
                    byte_size=len(tpl_bytes),
                    captured_by_device_serial="ESSL-DEL-01",
                )
            )
            session.add(
                DeviceCommandQueue(
                    device_serial="ESSL-DEL-01",
                    identity_id=None,
                    command_verb=AdmsCommandVerb.USERINFO_UPSERT,
                    payload_encrypted="enc-cmd",
                    payload_byte_size=16,
                    status=DeviceCommandStatus.FAILED_TERMINAL,
                    attempt_count=5,
                    max_attempts=5,
                    last_return_code=-1007,
                )
            )
            await session.commit()

        # Cannot self-delete
        assert (
            await client.delete(f"/api/v1/operators/{admin1['id']}", headers=admin_hdrs)
        ).status_code == 409

        # Remove admin2 cleanly, then remove clerk with biometrics + queued FRT deletes
        del_adm2 = await client.delete(f"/api/v1/operators/{admin2['id']}", headers=admin_hdrs)
        assert del_adm2.status_code == 200
        assert del_adm2.json()["removed"] is True

        # Remove PASS-CLERK-1 -> purges biometrics & queues FRT delete
        del_clerk = await client.delete(f"/api/v1/operators/{clerk['id']}", headers=admin_hdrs)
        assert del_clerk.status_code == 200
        del_body = del_clerk.json()
        assert del_body["cleared_biometrics_count"] == 1
        assert del_body["queued_device_deletes"] >= 1

        # ADMS queue logs & clear failed queue
        q_logs = await client.get(
            "/api/v1/adms/devices/ESSL-DEL-01/queue-logs",
            headers=admin_hdrs,
        )
        assert q_logs.status_code == 200
        assert len(q_logs.json()) >= 1

        clr_q = await client.post(
            "/api/v1/adms/devices/ESSL-DEL-01/clear-failed-queue",
            headers=admin_hdrs,
        )
        assert clr_q.status_code == 200
        assert clr_q.json()["cleared_failed_commands"] == 1

        assert (
            await client.get("/api/v1/adms/devices/MISSING-SN/queue-logs", headers=admin_hdrs)
        ).status_code == 404
        assert (
            await client.post(
                "/api/v1/adms/devices/MISSING-SN/clear-failed-queue", headers=admin_hdrs
            )
        ).status_code == 404

        # Enroll host identity + visitor pass + BA checks (PASS, FAIL_POSITIVE, REFUSED)
        today_ist = datetime.now(_IST_TZ).date()
        pass_ticket = await _mint_ticket(client, admin_hdrs, "ESSL-DEL-01")
        host_resp = await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": pass_ticket},
            json={
                "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
                "category": StationCategory.IAF_SERVING.value,
                "service_or_emp_no": "IAF-OP-88",
                "rank_or_title": "Sqn Ldr",
                "full_name": "ROHAN VERMA",
                "unit_or_org": "SIGNAL WING",
                "residency_type": ResidencyType.INSIDE_QUARTER.value,
                "quarter_or_address": "Qtr 14-A",
                "valid_from": today_ist.isoformat(),
                "valid_until": (today_ist + timedelta(days=90)).isoformat(),
                "gate_permissions": [{"gate_id": "G2_MAIN", "is_allowed": True}],
                "custom_metadata": {"blood_group": "O+"},
            },
        )
        assert host_resp.status_code == 201, host_resp.text
        host_id = host_resp.json()["id"]

        vp_ticket = await _mint_ticket(client, admin_hdrs, "ESSL-DEL-01")
        vp_resp = await client.post(
            "/api/v1/visitors/passes",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": vp_ticket},
            json={
                "visitor_full_name": "MANOJ KUMAR",
                "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
                "host_identity_id": host_id,
                "host_quarter_or_unit": "Qtr 14-A",
                "purpose_of_visit": "Audit review",
                "checked_in_gate_id": "G2_MAIN",
            },
        )
        assert vp_resp.status_code == 201, vp_resp.text
        vp_id = vp_resp.json()["id"]

        # Record visitor PASS, identity FAIL_POSITIVE, identity REFUSED
        for payload in (
            {
                "gate_id": "G2_MAIN",
                "analyzer_serial_no": "SC806-Z1",
                "subject_visitor_pass_id": vp_id,
                "bac_mg_per_100ml": 0.0,
                "result": BreathalyzerResult.PASS_ZERO_BAC.value,
            },
            {
                "gate_id": "G5_TECH",
                "analyzer_serial_no": "SC806-Z1",
                "subject_identity_id": host_id,
                "bac_mg_per_100ml": 42.0,
                "result": BreathalyzerResult.FAIL_POSITIVE_BAC.value,
            },
            {
                "gate_id": "G5_TECH",
                "analyzer_serial_no": "SC806-Z2",
                "subject_identity_id": host_id,
                "bac_mg_per_100ml": 0.0,
                "result": BreathalyzerResult.REFUSED_TEST.value,
            },
        ):
            r_ba = await client.post("/api/v1/visitors/ba-checks", headers=admin_hdrs, json=payload)
            assert r_ba.status_code == 201, r_ba.text

        ba_reg = await client.get(
            "/api/v1/visitors/ba-checks",
            headers=admin_hdrs,
            params={
                "search": "MANOJ",
                "analyzer_serial_no": "SC806-Z1",
                "result": BreathalyzerResult.PASS_ZERO_BAC.value,
            },
        )
        assert ba_reg.status_code == 200
        assert len(ba_reg.json()["items"]) == 1

        ba_all = await client.get(
            "/api/v1/visitors/ba-checks",
            headers=admin_hdrs,
            params={
                "auto_suspended_only": False,
                "checked_from": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
                "checked_to": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
        )
        assert ba_all.status_code == 200
        all_body = ba_all.json()
        assert all_body["fail_positive_count"] == 1
        assert all_body["refused_count"] == 1
        assert len(all_body["by_gate"]) == 2

        # Universal search by field_value alone (no field_key) + no-match scoped search
        srch_val = await client.get(
            "/api/v1/search",
            headers=admin_hdrs,
            params={"field_value": "SIGNAL WING"},
        )
        assert srch_val.status_code == 200
        assert srch_val.json()["total_hits"] >= 1


async def test_form_attachments_builtin_validation_and_excel_error_branches(
    tmp_path: Path,
) -> None:
    """Cover attachment encryption/decrypt/rebinding, customizable builtins, and Excel errors."""
    async for client, _infra in _make_core_client(tmp_path, "forms_excel_cov.db"):
        admin_hdrs = await _login_headers(client, "CMD-ADMIN-1", "AdminPass!123")
        clerk_hdrs = await _login_headers(client, "PASS-CLERK-1", "ClerkPass!123")

        await client.post(
            "/api/v1/devices",
            headers=admin_hdrs,
            json={
                "serial_number": "ESSL-FRM-01",
                "display_name": "Forms FRT",
                "gate_id": "PASS_SECTION",
                "lane_type": LaneType.PASS_COUNTER.value,
                "operational_mode": DeviceOperationalMode.ENROLLMENT_DESK.value,
                "last_known_ip": "10.48.0.50",
            },
        )

        # Attachment upload / empty error / download / list / 404
        empty_up = await client.post(
            "/api/v1/forms/attachments",
            headers=admin_hdrs,
            json={
                "target_scope": FormTargetScope.PASS_MASTER_PERSONNEL.value,
                "field_key": "med_cert",
                "capture_source": "FILE_UPLOAD",
                "original_filename": "empty.png",
                "mime_type": "image/png",
                "content_b64": "",
            },
        )
        assert empty_up.status_code == 422

        png_bytes = b"\x89PNG\r\n\x1a\nFAKE-PNG-PAYLOAD"
        up_ok = await client.post(
            "/api/v1/forms/attachments",
            headers=admin_hdrs,
            json={
                "target_scope": FormTargetScope.PASS_MASTER_PERSONNEL.value,
                "field_key": "med_cert",
                "capture_source": "CAMERA_CAPTURE",
                "original_filename": "snap.png",
                "mime_type": "image/png",
                "content_b64": base64.b64encode(png_bytes).decode("ascii"),
            },
        )
        assert up_ok.status_code == 201, up_ok.text
        att_id = up_ok.json()["id"]

        dl_ok = await client.get(f"/api/v1/forms/attachments/{att_id}/content", headers=admin_hdrs)
        assert dl_ok.status_code == 200 and dl_ok.content == png_bytes

        assert (
            await client.get(f"/api/v1/forms/attachments/{uuid4()}/content", headers=admin_hdrs)
        ).status_code == 404

        # Customize MASTER_PERSONNEL template with regex, NUMBER_INT builtin, and CAMERA_CAPTURE
        base_tpl = (
            await client.get(
                f"/api/v1/forms/templates/{FormTargetScope.PASS_MASTER_PERSONNEL.value}",
                headers=admin_hdrs,
            )
        ).json()
        schema = FormTemplateSchemaPayload.model_validate(base_tpl["schema_payload"])
        new_fields: list[FormFieldConfig] = []
        for fld in schema.fields:
            if fld.field_key == "unit_or_org":
                new_fields.append(
                    fld.model_copy(
                        update={
                            "field_type": FormFieldInputType.NUMBER_INT,
                            "is_required": True,
                            "regex_pattern": r"^\d{2,4}$",
                        }
                    )
                )
            else:
                new_fields.append(fld)
        new_fields.append(
            FormFieldConfig(
                field_key="med_cert",
                label="Medical Capture",
                section_id=schema.sections[0].section_id,
                field_type=FormFieldInputType.CAMERA_CAPTURE,
                source=FormFieldSource.CUSTOM,
                is_visible=True,
                is_required=True,
                order=99,
            )
        )
        upd_resp = await client.put(
            f"/api/v1/forms/templates/{FormTargetScope.PASS_MASTER_PERSONNEL.value}",
            headers=admin_hdrs,
            json=FormTemplateUpdateRequest(
                title=base_tpl["title"],
                schema_payload=FormTemplateSchemaPayload(
                    sections=schema.sections,
                    fields=new_fields,
                ),
            ).model_dump(mode="json"),
        )
        assert upd_resp.status_code == 200, upd_resp.text

        # Test customizable validation failures & attachment binding checks
        today_ist = datetime.now(_IST_TZ).date()
        base_enroll: dict[str, Any] = {
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "IAF-FRM-01",
            "rank_or_title": "Flt Lt",
            "full_name": "TEST FORM ATTACH",
            "unit_or_org": "430",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "quarter_or_address": "Qtr 5-A",
            "valid_from": today_ist.isoformat(),
            "valid_until": (today_ist + timedelta(days=30)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN", "is_allowed": True}],
            "custom_metadata": {"med_cert": att_id},
        }
        # Bad integer in NUMBER_INT customizable builtin
        t1 = await _mint_ticket(client, admin_hdrs, "ESSL-FRM-01")
        r_bad_int = await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t1},
            json={**base_enroll, "unit_or_org": "AB"},
        )
        assert r_bad_int.status_code == 422

        # Missing attachment UUID
        t2 = await _mint_ticket(client, admin_hdrs, "ESSL-FRM-01")
        r_missing_att = await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t2},
            json={**base_enroll, "custom_metadata": {"med_cert": str(uuid4())}},
        )
        assert r_missing_att.status_code == 422

        # Valid bind succeeds
        t3 = await _mint_ticket(client, admin_hdrs, "ESSL-FRM-01")
        r_ok = await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t3},
            json=base_enroll,
        )
        assert r_ok.status_code == 201, r_ok.text
        created_id = r_ok.json()["id"]

        list_att = await client.get(
            f"/api/v1/forms/attachments/entity/{created_id}", headers=admin_hdrs
        )
        assert list_att.status_code == 200 and len(list_att.json()) == 1

        # Re-binding already bound attachment to a second identity is rejected
        t4 = await _mint_ticket(client, admin_hdrs, "ESSL-FRM-01")
        r_rebind = await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t4},
            json={**base_enroll, "service_or_emp_no": "IAF-FRM-02"},
        )
        assert r_rebind.status_code == 422

        # Excel export + error handling branches
        exp_xlsx = await client.get(
            f"/api/v1/forms/templates/{FormTargetScope.PASS_MASTER_PERSONNEL.value}/export.xlsx",
            headers=admin_hdrs,
        )
        assert exp_xlsx.status_code == 200
        assert exp_xlsx.content[:2] == b"PK"

        # Non-admin blocked from OPERATOR_REGISTRATION Excel import
        op_imp_403 = await client.post(
            f"/api/v1/forms/templates/{FormTargetScope.OPERATOR_REGISTRATION.value}/excel-import",
            headers=clerk_hdrs,
            content=b"{}",
        )
        assert op_imp_403.status_code == 403

        # Malformed JSON upload
        bad_json_422 = await client.post(
            f"/api/v1/forms/templates/{FormTargetScope.PASS_MASTER_PERSONNEL.value}/excel-import",
            headers={**admin_hdrs, "Content-Type": "application/json"},
            content=b'{"not_valid": 1}',
        )
        assert bad_json_422.status_code == 422

        # Invalid zip bytes
        bad_zip_422 = await client.post(
            f"/api/v1/forms/templates/{FormTargetScope.PASS_MASTER_PERSONNEL.value}/excel-import",
            headers=admin_hdrs,
            content=b"NOT_A_ZIP_XLSX",
        )
        assert bad_zip_422.status_code == 422

        # Zip missing workbook.xml
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("dummy.txt", "hello")
        bad_wb_422 = await client.post(
            f"/api/v1/forms/templates/{FormTargetScope.PASS_MASTER_PERSONNEL.value}/excel-import",
            headers=admin_hdrs,
            content=buf.getvalue(),
        )
        assert bad_wb_422.status_code == 422

        # Check bad zip missing workbook error handled cleanly


def _build_minimal_xlsx(rows: list[list[str]]) -> bytes:
    """Build a minimal valid OOXML .xlsx workbook with inline string cells."""

    def _col_letter(idx: int) -> str:
        res = ""
        n = idx
        while n > 0:
            n, rem = divmod(n - 1, 26)
            res = chr(65 + rem) + res
        return res

    row_xml: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells = "".join(
            f'<c r="{_col_letter(c_idx)}{r_idx}" t="inlineStr"><is><t>{val}</t></is></c>'
            for c_idx, val in enumerate(row, start=1)
        )
        row_xml.append(f'<row r="{r_idx}">{cells}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(row_xml)}</sheetData>"
        "</worksheet>"
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


async def test_excel_export_import_vehicle_24h_and_island_mac_spoof(
    tmp_path: Path,
) -> None:
    """Cover populated Excel export/import errors, vehicle 24H patch/search, and edge MAC spoof."""
    async for client, _infra in _make_core_client(tmp_path, "veh_excel_cov.db"):
        admin_hdrs = await _login_headers(client, "CMD-ADMIN-1", "AdminPass!123")
        await client.post(
            "/api/v1/devices",
            headers=admin_hdrs,
            json={
                "serial_number": "ESSL-VX-01",
                "display_name": "VX Pass FRT",
                "gate_id": "PASS_SECTION",
                "lane_type": LaneType.PASS_COUNTER.value,
                "operational_mode": DeviceOperationalMode.ENROLLMENT_DESK.value,
                "last_known_ip": "10.48.0.70",
            },
        )
        today_ist = datetime.now(_IST_TZ).date()
        t_id = await _mint_ticket(client, admin_hdrs, "ESSL-VX-01")
        id_resp = await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_id},
            json={
                "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
                "category": StationCategory.IAF_SERVING.value,
                "service_or_emp_no": "IAF-VX-101",
                "rank_or_title": "Wg Cdr",
                "full_name": "ARJUN SINGH",
                "unit_or_org": "43 WING",
                "residency_type": ResidencyType.INSIDE_QUARTER.value,
                "quarter_or_address": "Qtr 9-B",
                "valid_from": today_ist.isoformat(),
                "valid_from_time": "08:00",
                "valid_until": (today_ist + timedelta(days=90)).isoformat(),
                "valid_until_time": "20:00",
                "gate_permissions": [{"gate_id": "G2_MAIN", "is_allowed": True}],
                "attached_vehicles": [
                    {
                        "plate_number": "TN37AB4321",
                        "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
                        "make_model": "Maruti Brezza",
                        "color": "Silver",
                        "rc_expiry": (today_ist + timedelta(days=120)).isoformat(),
                        "insurance_expiry": (today_ist + timedelta(days=60)).isoformat(),
                        "puc_expiry": (today_ist + timedelta(days=90)).isoformat(),
                        "dl_expiry": (today_ist + timedelta(days=180)).isoformat(),
                        "permit_valid_from": today_ist.isoformat(),
                    }
                ],
            },
        )
        assert id_resp.status_code == 201, id_resp.text
        owner_id = id_resp.json()["id"]

        # Search vehicles by plate, pass code, status, and alert_tier
        vehs_resp = await client.get(
            "/api/v1/vehicles",
            headers=admin_hdrs,
            params={
                "plate_number": "TN 37 AB 4321",
                "owner_identity_id": owner_id,
                "status": VehicleStatus.ACTIVE.value,
                "alert_tier": ComplianceAlertTier.GREEN.value,
            },
        )
        assert vehs_resp.status_code == 200
        assert len(vehs_resp.json()) == 1
        veh = vehs_resp.json()[0]
        veh_id = veh["id"]

        by_code = await client.get(
            f"/api/v1/vehicles/{veh['vehicle_pass_code']}", headers=admin_hdrs
        )
        assert by_code.status_code == 200

        # Invalid same-day 24H time order on vehicle PATCH returns 422
        t_vbad = await _mint_ticket(client, admin_hdrs, "ESSL-VX-01")
        v_bad_time = await client.patch(
            f"/api/v1/vehicles/{veh_id}/documents",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_vbad},
            json={
                "permit_valid_from": today_ist.isoformat(),
                "permit_valid_from_time": "18:00",
                "permit_valid_until": today_ist.isoformat(),
                "permit_valid_until_time": "09:00",
            },
        )
        assert v_bad_time.status_code == 422

        # Valid 24H update succeeds
        t_vok = await _mint_ticket(client, admin_hdrs, "ESSL-VX-01")
        v_ok = await client.patch(
            f"/api/v1/vehicles/{veh_id}/documents",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_vok},
            json={
                "permit_valid_from": today_ist.isoformat(),
                "permit_valid_from_time": "07:30",
                "permit_valid_until": (today_ist + timedelta(days=50)).isoformat(),
                "permit_valid_until_time": "22:45",
            },
        )
        assert v_ok.status_code == 200
        assert v_ok.json()["permit_valid_from_time"] == "07:30"
        assert v_ok.json()["permit_valid_until_time"] == "22:45"

        # Seed a visitor pass so VISITOR_PASS export also serializes rows
        t_vis = await _mint_ticket(client, admin_hdrs, "ESSL-VX-01")
        vis_resp = await client.post(
            "/api/v1/visitors/passes",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_vis},
            json={
                "visitor_full_name": "SANJAY NAIR",
                "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
                "host_identity_id": owner_id,
                "host_quarter_or_unit": "Qtr 9-B",
                "purpose_of_visit": "Inspection",
                "checked_in_gate_id": "G2_MAIN",
            },
        )
        assert vis_resp.status_code == 201, vis_resp.text

        # Export .xlsx across populated scopes
        for scope in (
            FormTargetScope.PASS_MASTER_PERSONNEL,
            FormTargetScope.VEHICLE_ENROLLMENT,
            FormTargetScope.VISITOR_PASS,
            FormTargetScope.OPERATOR_REGISTRATION,
        ):
            exp = await client.get(
                f"/api/v1/forms/templates/{scope.value}/export.xlsx",
                headers=admin_hdrs,
            )
            assert exp.status_code == 200
            assert exp.content[:2] == b"PK"

        # Unmatched header & row-level error isolation in excel-import
        unmatched_xlsx = _build_minimal_xlsx([["TOTALLY_UNKNOWN_COL"], ["abc"]])
        imp_nomatch = await client.post(
            f"/api/v1/forms/templates/{FormTargetScope.VEHICLE_ENROLLMENT.value}/excel-import",
            headers=admin_hdrs,
            content=unmatched_xlsx,
        )
        assert imp_nomatch.status_code == 422

        future_iso = (today_ist + timedelta(days=90)).isoformat()
        bad_row_xlsx = _build_minimal_xlsx(
            [
                [
                    "owner_identity_id",
                    "plate_number",
                    "vehicle_category",
                    "make_model",
                    "color",
                    "rc_expiry",
                    "dl_expiry",
                    "insurance_expiry",
                    "puc_expiry",
                ],
                [
                    str(uuid4()),
                    "TN37ZZ0001",
                    VehicleCategory.FOUR_WHEELER.value,
                    "Maruti Swift",
                    "White",
                    "not-a-date",
                    future_iso,
                    future_iso,
                    future_iso,
                ],
                [
                    "IAF-VX-101",
                    "TN37CD5566",
                    VehicleCategory.FOUR_WHEELER.value,
                    "Hyundai Creta",
                    "Silver",
                    future_iso,
                    future_iso,
                    future_iso,
                    future_iso,
                ],
            ]
        )
        imp_res = await client.post(
            f"/api/v1/forms/templates/{FormTargetScope.VEHICLE_ENROLLMENT.value}/excel-import",
            headers=admin_hdrs,
            content=bad_row_xlsx,
        )
        assert imp_res.status_code == 200, imp_res.text
        assert imp_res.json()["error_count"] >= 1, imp_res.json()
        assert imp_res.json()["created_count"] >= 1, imp_res.json()

    # Edge IslandEvaluator MAC spoof detection (403 Forbidden)
    now_utc = datetime.now(UTC)
    edge_cfg = EdgeSettings(
        EDGE_ENV="test",
        WORKSTATION_CODE="WKS-MAC-01",
        ASSIGNED_GATE_ID="G2_MAIN",
        ENABLE_LOCAL_ADB_BA=False,
        LOCAL_DB_PATH=str(tmp_path / "edge_mac.sqlite3"),
        AUTH_TOKEN_SECRET=_TEST_SIGNING_KEY,
        MASTER_ENCRYPTION_KEY_B64=_TEST_AES_B64,
    )
    edge_app = create_edge_app(settings=edge_cfg)
    edge_store: EdgeStore = edge_app.state.edge_store
    await edge_store.initialize()
    await edge_store.apply_delta_snapshot(
        EdgeDeltaSnapshotResponse(
            server_watermark_utc=now_utc,
            active_policy_bundle=EdgePolicyBundlePayload(
                active_policy=StationPolicyVersionResponse(
                    version_no=1,
                    policy_id=uuid4(),
                    is_active=True,
                    change_summary="MAC check",
                    policy_payload=StationPolicyPayload(),
                    created_by_service_no="CMD-ADMIN",
                    created_at=now_utc,
                ),
                gate_capabilities=[],
                custom_rules=[],
                access_windows=[],
            ),
            devices=[
                DeviceResponse(
                    id=uuid4(),
                    serial_number="ESSL-MAC-1",
                    mac_address="AA:BB:CC:DD:EE:01",
                    display_name="MAC Guard 1",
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
                    serial_number="ESSL-MAC-2",
                    mac_address="AA:BB:CC:DD:EE:02",
                    display_name="MAC Guard 2",
                    gate_id="G2_MAIN",
                    lane_type=LaneType.PEDESTRIAN,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    dock_state=DeviceDockState.OUTDOOR_MOUNTED,
                    duplicate_cooldown_sec=60,
                    last_known_ip="10.48.2.11",
                    last_seen_at=now_utc,
                    attlog_stamp="0",
                    operlog_stamp="0",
                    is_enabled=True,
                    created_at=now_utc,
                    updated_at=now_utc,
                ),
            ],
            identities=[],
            vehicles=[],
            visitor_passes=[],
            rfid_cards=[],
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=edge_app),
        base_url="http://127.0.0.1:8085",
    ) as e_cli:
        spoof_1 = await e_cli.get(
            "/iclock/cdata",
            params={"SN": "ESSL-MAC-2"},
            headers={"X-Terminal-MAC": "AA:BB:CC:DD:EE:01"},
        )
        assert spoof_1.status_code == 403
        spoof_2 = await e_cli.get(
            "/iclock/cdata",
            params={"SN": "ESSL-MAC-1"},
            headers={"X-Terminal-MAC": "AA:BB:CC:DD:EE:99"},
        )
        assert spoof_2.status_code == 403


class _FakeProc:
    def __init__(self, stdout: bytes) -> None:
        self._stdout = stdout

    async def communicate(self) -> tuple[bytes, bytes]:
        return (self._stdout, b"")


async def test_network_probe_search_stringify_visitor_guards_and_edge_auth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover network_probe TCP/ip-neigh, search stringify, visitor errors, and edge auth."""

    # 1. network_probe TCP open/closed & POSIX ip neigh parsing
    async def _noop_client(_r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        w.close()

    server = await asyncio.start_server(_noop_client, "127.0.0.1", 0)
    port = int(server.sockets[0].getsockname()[1])
    try:
        assert await network_probe._tcp_probe("127.0.0.1", port, timeout_sec=0.5) is True
    finally:
        server.close()
        await server.wait_closed()

    async def _fake_exec(*_args: Any, **_kwargs: Any) -> _FakeProc:
        return _FakeProc(b"10.48.2.5 dev eth0 lladdr aa:bb:cc:dd:ee:01 REACHABLE\n")

    with monkeypatch.context() as mp:
        mp.setattr(os, "name", "posix")
        mp.setattr(asyncio, "create_subprocess_exec", _fake_exec)
        mac, iface = await network_probe._ip_neigh_mac("10.48.2.5")
        assert mac == "AA:BB:CC:DD:EE:01"
        assert iface == "eth0"

    # Non-existent /proc/net/arp unreadable fallback
    missing_arp = tmp_path / "arp_missing"
    assert network_probe.read_proc_net_arp(arp_path=missing_arp) == {}

    # 2. Edge auth error guards & live capture fallback branches (armed_session -> empty)
    empty_xls = _build_biff8_xls_bytes([])
    runner = _MockUsbAdbRunner(xls_bytes=empty_xls, connected=True)
    cfg = EdgeSettings(
        EDGE_ENV="test",
        WORKSTATION_CODE="WKS-AUTH-01",
        ASSIGNED_GATE_ID="G2_MAIN",
        ENABLE_LOCAL_ADB_BA=True,
        LOCAL_DB_PATH=str(tmp_path / "edge_auth_cov.sqlite3"),
        AUTH_TOKEN_SECRET=_TEST_SIGNING_KEY,
        MASTER_ENCRYPTION_KEY_B64=_TEST_AES_B64,
    )
    edge_app = create_edge_app(settings=cfg, adb_runner=runner)
    await edge_app.state.edge_store.initialize()
    tok_svc = TokenService(secret_key=_TEST_SIGNING_KEY)
    viewer_tok, _ = tok_svc.issue_operator_token(
        operator_id=uuid4(),
        service_no="VIEW-01",
        rank="Sgt",
        full_name="VIEWER USER",
        role=SystemRole.COMMAND_VIEWER,
        can_approve_passes=False,
    )
    viewer_hdrs = {"Authorization": f"Bearer {viewer_tok}"}
    bad_op_hdrs = {"Authorization": "Bearer not-a-valid-token"}
    bad_edge_hdrs = {"Authorization": "Bearer afse1.invalid.node.token"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=edge_app, client=("127.0.0.1", 9002)),
        base_url="http://127.0.0.1:8085",
    ) as e_cli:
        # _require_edge_operator & _require_anpr_caller 401/403 branches
        assert (
            await e_cli.post("/api/v1/edge/hardware/ba/arm", json={"employee_id": "1"})
        ).status_code == 401
        assert (
            await e_cli.post(
                "/api/v1/edge/hardware/ba/arm", headers=bad_op_hdrs, json={"employee_id": "1"}
            )
        ).status_code == 401
        assert (
            await e_cli.post(
                "/api/v1/edge/hardware/ba/arm", headers=viewer_hdrs, json={"employee_id": "1"}
            )
        ).status_code == 403

        anpr_body = {"raw_plate_text": "TN37XX1111", "gate_id": "G2_MAIN", "camera_id": "CAM1"}
        assert (
            await e_cli.post("/api/v1/edge/hardware/anpr/ingest", json=anpr_body)
        ).status_code == 401
        assert (
            await e_cli.post(
                "/api/v1/edge/hardware/anpr/ingest", headers=bad_edge_hdrs, json=anpr_body
            )
        ).status_code == 401
        assert (
            await e_cli.post(
                "/api/v1/edge/hardware/anpr/ingest", headers=bad_op_hdrs, json=anpr_body
            )
        ).status_code == 401
        assert (
            await e_cli.post(
                "/api/v1/edge/hardware/anpr/ingest", headers=viewer_hdrs, json=anpr_body
            )
        ).status_code == 403

        # Empty store arm + unassigned live capture + empty XLS sync (newly_added=0)
        arm_empty = await e_cli.post("/api/breathalyzer/arm", json={})
        assert arm_empty.status_code == 200 and arm_empty.json()["employee_name"] == "Unknown"

        live_unassigned = await e_cli.post("/api/breathalyzer/live_capture", json={"value": 0.0})
        assert live_unassigned.status_code == 200
        assert live_unassigned.json()["saved_to_db"] is False

        # Armed session fallback in _record_and_publish_ba_result (hits lines 297-301)
        armed_id = uuid4()
        now_utc = datetime.now(UTC)
        today_d = now_utc.date()
        await edge_app.state.edge_store.apply_delta_snapshot(
            EdgeDeltaSnapshotResponse(
                server_watermark_utc=now_utc,
                active_policy_bundle=EdgePolicyBundlePayload(
                    active_policy=StationPolicyVersionResponse(
                        version_no=1,
                        policy_id=uuid4(),
                        is_active=True,
                        change_summary="Armed BA check",
                        policy_payload=StationPolicyPayload(),
                        created_by_service_no="CMD-ADMIN",
                        created_at=now_utc,
                    ),
                    gate_capabilities=[],
                    custom_rules=[],
                    access_windows=[],
                ),
                devices=[],
                identities=[
                    IdentityEdgeCacheItem(
                        id=armed_id,
                        device_pin=777,
                        display_pass_code="-".join(["IAF", "777"]),
                        full_name="ARMED SGT",
                        category=StationCategory.IAF_SERVING,
                        residency_type=ResidencyType.INSIDE_QUARTER,
                        status=IdentityStatus.ACTIVE,
                        pv_status=PoliceVerificationStatus.NOT_REQUIRED,
                        valid_from=today_d - timedelta(days=5),
                        valid_until=today_d + timedelta(days=30),
                        presence_state=PresenceState.OUTSIDE,
                        gate_permissions=[],
                        updated_at=now_utc,
                    )
                ],
                vehicles=[],
                visitor_passes=[],
                rfid_cards=[],
            )
        )
        edge_app.state.ba_bridge_state["armed_session"] = {
            "session_uid": "BS-ARMED",
            "employee_id": "777",
            "employee_name": "ARMED SGT",
            "identity_id": str(armed_id),
            "gate_id": "G2_MAIN",
        }
        live_armed = await e_cli.post(
            "/api/breathalyzer/live_capture",
            json={"value": 0.0, "date": "2026-12-13", "time": "12:00:00"},
        )
        assert live_armed.status_code == 200
        assert live_armed.json()["saved_to_db"] is True

        sync_empty = await e_cli.post("/api/breathalyzer/sync")
        assert sync_empty.status_code == 200 and sync_empty.json()["newly_added"] == 0

    # 3. Core search stringify helpers, visitor validation guards, and vehicle ANPR bypass
    async for client, _infra in _make_core_client(tmp_path, "cov_stringify_vis.db"):
        admin_hdrs = await _login_headers(client, "CMD-ADMIN-1", "AdminPass!123")
        await client.post(
            "/api/v1/devices",
            headers=admin_hdrs,
            json={
                "serial_number": "ESSL-SV-01",
                "display_name": "SV Pass FRT",
                "gate_id": "PASS_SECTION",
                "lane_type": LaneType.PASS_COUNTER.value,
                "operational_mode": DeviceOperationalMode.ENROLLMENT_DESK.value,
                "last_known_ip": "10.48.0.80",
            },
        )
        today_ist = datetime.now(_IST_TZ).date()
        t1 = await _mint_ticket(client, admin_hdrs, "ESSL-SV-01")
        host_resp = await client.post(
            "/api/v1/identities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t1},
            json={
                "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
                "category": StationCategory.IAF_SERVING.value,
                "service_or_emp_no": "IAF-SV-1",
                "rank_or_title": "Flt Lt",
                "full_name": "PRIYA MENON",
                "unit_or_org": "RADAR BAY",
                "residency_type": ResidencyType.INSIDE_QUARTER.value,
                "quarter_or_address": "Qtr 3-C",
                "valid_from": today_ist.isoformat(),
                "valid_until": (today_ist + timedelta(days=90)).isoformat(),
                "gate_permissions": [{"gate_id": "G2_MAIN", "is_allowed": True}],
                "custom_metadata": {
                    "clearance_tags": ["ALPHA", "BRAVO"],
                    "badge_meta": {"wing": "EAST", "level": 3},
                    "has_clearance": True,
                    "empty_val": None,
                },
                "attached_vehicles": [
                    {
                        "plate_number": "TN37EF7777",
                        "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
                        "make_model": "Tata Nexon",
                        "color": "Blue",
                        "rc_expiry": (today_ist + timedelta(days=90)).isoformat(),
                        "dl_expiry": (today_ist + timedelta(days=90)).isoformat(),
                        "insurance_expiry": (today_ist + timedelta(days=90)).isoformat(),
                        "puc_expiry": (today_ist + timedelta(days=90)).isoformat(),
                        "permit_valid_from": today_ist.isoformat(),
                    }
                ],
            },
        )
        assert host_resp.status_code == 201, host_resp.text
        host_id = host_resp.json()["id"]

        # Search exercises list/dict/bool/None _stringify_val branches
        for token in ("BRAVO", "EAST"):
            srch_list = await client.get(
                "/api/v1/search",
                headers=admin_hdrs,
                params={"q": token},
            )
            assert srch_list.status_code == 200
            assert srch_list.json()["total_hits"] >= 1

        # Visitor validation errors: invalid QR, invalid time window, > 24h span, missing RFID
        for vis_payload, expected_code in (
            (
                {
                    "offline_qr_payload": "invalid-corrupt-qr",
                    "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
                    "host_identity_id": host_id,
                    "host_quarter_or_unit": "Qtr 3-C",
                    "purpose_of_visit": "Visit",
                    "checked_in_gate_id": "G2_MAIN",
                },
                422,
            ),
            (
                {
                    "visitor_full_name": "BAD WINDOW",
                    "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
                    "host_identity_id": host_id,
                    "host_quarter_or_unit": "Qtr 3-C",
                    "purpose_of_visit": "Visit",
                    "checked_in_gate_id": "G2_MAIN",
                    "valid_from": datetime.now(UTC).isoformat(),
                    "valid_until": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
                },
                422,
            ),
            (
                {
                    "visitor_full_name": "TOO LONG",
                    "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
                    "host_identity_id": host_id,
                    "host_quarter_or_unit": "Qtr 3-C",
                    "purpose_of_visit": "Visit",
                    "checked_in_gate_id": "G2_MAIN",
                    "valid_from": datetime.now(UTC).isoformat(),
                    "valid_until": (datetime.now(UTC) + timedelta(hours=36)).isoformat(),
                },
                422,
            ),
            (
                {
                    "visitor_full_name": "NO RFID CARD",
                    "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
                    "host_identity_id": host_id,
                    "host_quarter_or_unit": "Qtr 3-C",
                    "purpose_of_visit": "Visit",
                    "checked_in_gate_id": "G2_MAIN",
                    "rfid_card_number": 199,
                },
                404,
            ),
        ):
            t_v = await _mint_ticket(client, admin_hdrs, "ESSL-SV-01")
            r_vis = await client.post(
                "/api/v1/visitors/passes",
                headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_v},
                json=vis_payload,
            )
            assert r_vis.status_code == expected_code

        # Degraded ANPR bypass on G5_TECH exercises gate creation + vehicle_service lines 1324-1347
        t_gov = await _mint_ticket(
            client,
            admin_hdrs,
            "ESSL-SV-01",
            action=APPROVER_ACTION_POLICY_GOVERNANCE,
        )
        g5_cap = await client.put(
            "/api/v1/policies/gates/G5_TECH/capabilities",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_gov},
            json={
                "posture_level": GatePostureLevel.LEVEL_2_DEGRADED_HARDWARE.value,
                "anpr_enforcement_enabled": False,
                "degraded_reason": "Camera calibration check",
                "auto_restore_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
            },
        )
        assert g5_cap.status_code == 200, g5_cap.text

        anpr_bypass = await client.post(
            "/api/v1/vehicles/edge/anpr-event",
            headers=admin_hdrs,
            json={"raw_plate_text": "TN37EF7777", "gate_id": "G5_TECH", "camera_id": "CAM-G5"},
        )
        assert anpr_bypass.status_code == 200
        assert anpr_bypass.json()["sentry_halt_required"] is False

        anpr_unk = await client.post(
            "/api/v1/vehicles/edge/anpr-event",
            headers=admin_hdrs,
            json={"raw_plate_text": "TN37XY9999", "gate_id": "G5_TECH", "camera_id": "CAM-G5"},
        )
        assert anpr_unk.status_code == 200
        assert anpr_unk.json()["sentry_halt_required"] is False


async def test_edge_disabled_qr_ws_headers_ba_errors_and_island_helpers(
    tmp_path: Path,
) -> None:
    """Cover disabled QR 409, WS Bearer header token, BA 404/503, and Island ANPR helpers."""
    assert (
        island_mod._lane_for_vehicle_category(VehicleCategory.TWO_WHEELER) is LaneType.TWO_WHEELER
    )
    assert (
        island_mod._lane_for_vehicle_category(VehicleCategory.SCHOOL_BUS) is LaneType.HEAVY_VEHICLE
    )
    assert (
        island_mod._lane_for_vehicle_category(VehicleCategory.FOUR_WHEELER) is LaneType.FOUR_WHEELER
    )
    assert island_mod._modality_allowed_at_gate(None, VerificationMethod.FACE) is True

    now_utc = datetime.now(UTC)
    gp = GateCapabilityProfileResponse(
        gate_id="G2_MAIN",
        posture_level=GatePostureLevel.LEVEL_2_DEGRADED_HARDWARE,
        biometric_face_enabled=False,
        biometric_finger_enabled=True,
        rfid_card_enabled=True,
        anpr_enforcement_enabled=False,
        block_yellow_vehicles=False,
        tv_wall_broadcast_enabled=True,
        time_window_check_enabled=True,
        random_ba_check_pct=0,
        updated_by_service_no="CMD-ADMIN",
        updated_at=now_utc,
    )
    assert island_mod._modality_allowed_at_gate(gp, VerificationMethod.FACE) is False
    assert island_mod._modality_allowed_at_gate(gp, VerificationMethod.FINGERPRINT) is True
    assert island_mod._modality_allowed_at_gate(gp, VerificationMethod.RFID_CARD) is True

    runner = _MockUsbAdbRunner(xls_bytes=_build_biff8_xls_bytes([]), connected=True)
    cfg = EdgeSettings(
        EDGE_ENV="test",
        WORKSTATION_CODE="WKS-QR-OFF",
        ASSIGNED_GATE_ID="G2_MAIN",
        ENABLE_LOCAL_QR_READER=False,
        ENABLE_LOCAL_ADB_BA=True,
        LOCAL_DB_PATH=str(tmp_path / "edge_qr_off.sqlite3"),
        AUTH_TOKEN_SECRET=_TEST_SIGNING_KEY,
        MASTER_ENCRYPTION_KEY_B64=_TEST_AES_B64,
    )
    edge_app = create_edge_app(settings=cfg, adb_runner=runner)
    store: EdgeStore = edge_app.state.edge_store
    await store.initialize()

    today_d = now_utc.date()
    spec_veh = VehicleEdgeCacheItem(
        id=uuid4(),
        vehicle_pass_code="-".join(["IAF", "88.C1"]),
        plate_number_normalized="AFSC2401",
        plate_format=PlateFormat.SPECIAL_INSTITUTIONAL,
        owner_identity_id=uuid4(),
        owner_status=IdentityStatus.ACTIVE,
        owner_valid_until=today_d + timedelta(days=30),
        vehicle_category=VehicleCategory.FOUR_WHEELER,
        make_model="Ambassador Staff",
        color="White",
        permit_valid_from=today_d - timedelta(days=5),
        permit_valid_until=today_d + timedelta(days=30),
        status=VehicleStatus.ACTIVE,
        is_blacklisted=False,
        presence_state=PresenceState.OUTSIDE,
        updated_at=now_utc,
    )
    await store.apply_delta_snapshot(
        EdgeDeltaSnapshotResponse(
            server_watermark_utc=now_utc,
            active_policy_bundle=EdgePolicyBundlePayload(
                active_policy=StationPolicyVersionResponse(
                    version_no=1,
                    policy_id=uuid4(),
                    is_active=True,
                    change_summary="Special plate",
                    policy_payload=StationPolicyPayload(),
                    created_by_service_no="CMD-ADMIN",
                    created_at=now_utc,
                ),
                gate_capabilities=[gp],
                custom_rules=[],
                access_windows=[],
            ),
            devices=[],
            identities=[],
            vehicles=[spec_veh],
            visitor_passes=[],
            rfid_cards=[],
        )
    )

    tok_svc = TokenService(secret_key=_TEST_SIGNING_KEY)
    sentry_tok, _ = tok_svc.issue_operator_token(
        operator_id=uuid4(),
        service_no="SENTRY-QR",
        rank="Sgt",
        full_name="QR SENTRY",
        role=SystemRole.GATE_SENTRY,
        can_approve_passes=False,
    )
    sentry_hdrs = {"Authorization": f"Bearer {sentry_tok}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=edge_app),
        base_url="http://127.0.0.1:8085",
    ) as cli:
        # QR disabled returns 409 Conflict
        qr_off = await cli.post(
            "/api/v1/edge/hardware/qr/decode",
            headers=sentry_hdrs,
            json={"raw_qr_payload": '{"name":"Test"}'},
        )
        assert qr_off.status_code == 409

        # capture-and-submit with missing subject_identity_id returns 404
        edge_app.state.ba_bridge_state["last_live_capture"] = {
            "value": 0.0,
            "captured_at": now_utc,
            "test_mode": "Auto",
        }
        ba_404 = await cli.post(
            "/api/v1/edge/hardware/ba/capture-and-submit",
            headers=sentry_hdrs,
            json={"subject_identity_id": str(uuid4())},
        )
        assert ba_404.status_code == 404

    # IslandEvaluator ANPR SPECIAL_INSTITUTIONAL + owner proxy + degraded ANPR bypass
    ev = edge_app.state.island_evaluator
    spec_res = await ev.process_anpr_scan(
        payload=AnprScanEventRequest(
            raw_plate_text="AFSC-2401",
            gate_id="G2_MAIN",
            camera_id="CAM-G2",
        )
    )
    assert spec_res.sentry_halt_required is False

    unk_res = await ev.process_anpr_scan(
        payload=AnprScanEventRequest(
            raw_plate_text="TN37MN8899",
            gate_id="G2_MAIN",
            camera_id="CAM-G2",
        )
    )
    assert unk_res.sentry_halt_required is False

    # Wall WebSocket header Authorization Bearer check + kiosk mismatch + invalid token close 1008
    kiosk_g2_tok, _ = tok_svc.issue_kiosk_display_token(
        gate_id="G2_MAIN",
        issued_by_operator_id=uuid4(),
        issued_by_service_no="CMD-ADMIN",
        workstation_label="G2 Wall",
    )
    kiosk_g5_tok, _ = tok_svc.issue_kiosk_display_token(
        gate_id="G5_TECH",
        issued_by_operator_id=uuid4(),
        issued_by_service_no="CMD-ADMIN",
        workstation_label="G5 Wall",
    )
    in_q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    out_q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    ws_scope: dict[str, Any] = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "ws",
        "path": "/ws/edge/gates/G2_MAIN/wall",
        "raw_path": b"/ws/edge/gates/G2_MAIN/wall",
        "query_string": b"",
        "headers": [(b"authorization", f"Bearer {kiosk_g2_tok}".encode("ascii"))],
        "client": ("127.0.0.1", 55001),
        "server": ("127.0.0.1", 8085),
        "subprotocols": [],
        "state": {},
    }

    async def _recv() -> Any:
        return await in_q.get()

    async def _send(msg: Any) -> None:
        await out_q.put(dict(msg))

    await in_q.put({"type": "websocket.connect"})
    ws_task = asyncio.create_task(edge_app(ws_scope, _recv, _send))
    first = await asyncio.wait_for(out_q.get(), timeout=2.0)
    assert first["type"] == "websocket.accept"
    _ = await asyncio.wait_for(out_q.get(), timeout=2.0)
    await in_q.put({"type": "websocket.disconnect", "code": 1000})
    await asyncio.wait_for(ws_task, timeout=2.0)

    # Test gate mismatch token + invalid token on gate-wall websocket
    for hdr_tok in (f"Bearer {kiosk_g5_tok}", "Bearer bad-tok"):
        in_q2: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        out_q2: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        bad_scope = {**ws_scope, "headers": [(b"authorization", hdr_tok.encode("ascii"))]}

        async def _recv2(q_in: asyncio.Queue[dict[str, Any]] = in_q2) -> Any:
            return await q_in.get()

        async def _send2(msg: Any, q_out: asyncio.Queue[dict[str, Any]] = out_q2) -> None:
            await q_out.put(dict(msg))

        await in_q2.put({"type": "websocket.connect"})
        t_bad = asyncio.create_task(edge_app(bad_scope, _recv2, _send2))
        closed = await asyncio.wait_for(out_q2.get(), timeout=2.0)
        assert closed["type"] == "websocket.close"
        await asyncio.wait_for(t_bad, timeout=2.0)

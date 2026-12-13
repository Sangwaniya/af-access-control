"""Unit tests for Workstation QR Reader, ADB Breathalyzer, and Edge ANPR adapters (T-14)."""

from __future__ import annotations

import asyncio
import base64
import gzip
import json
import struct
import zlib
from collections.abc import MutableMapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

import edge_agent.hardware.qr_reader_adapter as qr_mod
from core_server.logging_guard import configure_logging
from core_server.security.auth_rbac import TokenService
from core_server.security.qr_slip_signer import QrSlipSigner
from edge_agent.config import EdgeSettings
from edge_agent.edge_store import EdgeStore
from edge_agent.hardware.adb_ba_adapter import (
    AdbCommandError,
    AdbDeviceError,
    AdbValidationError,
    SubprocessAdbRunner,
    WorkstationAdbBreathalyzerAdapter,
    parse_sc806_biff8_xls,
    validate_adb_serial,
)
from edge_agent.hardware.anpr_edge_adapter import EdgeAnprAdapter
from edge_agent.hardware.qr_reader_adapter import (
    EdgeHardwareDisabledError,
    QrDecodeError,
    QrSignatureVerificationError,
    SerialDeviceQrListener,
    WorkstationQrReaderAdapter,
)
from edge_agent.island_evaluator import IslandEvaluator
from edge_agent.main import create_edge_app
from edge_agent.upstream_bridge import UpstreamBridge
from shared_contracts.enums import (
    BreathalyzerResult,
    DeviceDockState,
    DeviceOperationalMode,
    EdgeHardwareDeviceState,
    EdgeHardwareEventKind,
    EdgeOutboxEventKind,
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
    AnprScanEventRequest,
    DeviceResponse,
    EdgeDeltaSnapshotResponse,
    EdgeOutboxEventItem,
    EdgePolicyBundlePayload,
    GatePermissionInput,
    IdentityEdgeCacheItem,
    OfflineAdmsPunchPayload,
    StationPolicyPayload,
    StationPolicyVersionResponse,
    VehicleEdgeCacheItem,
)

_TEST_SIGNING_KEY = "-".join(["t14", "unit", "test", "hmac", "at", "least", "32", "chars!"])
_TEST_AES_B64 = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")
_PASS_CODE_SAMPLE = "-".join(["IAF", "31892"])
_VEH_CODE_SAMPLE = f"{_PASS_CODE_SAMPLE}.C1"


def _build_minimal_biff8_xls(rows: list[tuple[int, str, str, str, float]]) -> bytes:
    """Build a valid OLE2/BIFF8 .xls binary containing SC806 20-column test rows."""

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
    # Header row 0
    for col, hdr in enumerate(
        ("serial_no", "date", "time", "device_type", "ver", "device_no", "mode", "value")
    ):
        idx = _sst_idx(hdr)
        cell_records.append(_rec(0x00FD, struct.pack("<HHHI", 0, col, 0, idx)))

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
            idx = _sst_idx(txt)
            cell_records.append(_rec(0x00FD, struct.pack("<HHHI", r_i, col, 0, idx)))
        cell_records.append(_rec(0x0203, struct.pack("<HHH", r_i, 7, 0) + struct.pack("<d", val)))

    sst_body = bytearray(struct.pack("<II", len(sst_strings), len(sst_strings)))
    for s in sst_strings:
        raw_s = s.encode("latin-1")
        sst_body.extend(struct.pack("<HB", len(raw_s), 0))
        sst_body.extend(raw_s)

    wb_stream = bytearray()
    wb_stream.extend(_rec(0x0809, struct.pack("<HH", 0x0600, 0x0005)))  # Globals BOF
    wb_stream.extend(_rec(0x00FC, bytes(sst_body)))
    wb_stream.extend(_rec(0x000A, b""))  # Globals EOF
    wb_stream.extend(_rec(0x0809, struct.pack("<HH", 0x0600, 0x0010)))  # Worksheet BOF
    for crec in cell_records:
        wb_stream.extend(crec)
    wb_stream.extend(_rec(0x000A, b""))  # Worksheet EOF

    wb_bytes = bytes(wb_stream)
    sector_size = 512
    wb_sectors = max(1, (len(wb_bytes) + sector_size - 1) // sector_size)
    wb_padded = wb_bytes.ljust(wb_sectors * sector_size, b"\x00")

    # Layout: sector 0 = FAT, sector 1 = Directory, sectors 2..(2+wb_sectors-1) = Workbook
    fat_entries = [0xFFFFFFFF] * 128
    fat_entries[0] = 0xFFFFFFFD  # FAT sector
    fat_entries[1] = 0xFFFFFFFE  # Directory end of chain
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
    struct.pack_into("<I", header, 44, 1)  # 1 FAT sector
    struct.pack_into("<I", header, 48, 1)  # First dir sector = 1
    struct.pack_into("<I", header, 56, 4096)
    struct.pack_into("<II", header, 60, 0xFFFFFFFE, 0)
    struct.pack_into("<II", header, 68, 0xFFFFFFFE, 0)
    difat = [0] + [0xFFFFFFFF] * 108
    struct.pack_into("<109I", header, 76, *difat)

    return bytes(header) + fat_sector + bytes(dir_sector) + wb_padded


class _MockAdbRunner:
    """Deterministic offline ADB subprocess mock."""

    def __init__(
        self,
        *,
        devices_stdout: str = (
            "List of devices attached\nSC806DEV01             device product:sc806 model:SC806\n"
        ),
        shell_stdout: str = (
            "1733570000 4096\n  level: 91\n  AC powered: false\n"
            "  USB powered: true\nCLK:2026-12-07 17:30:00\n"
        ),
        live_json: bytes | None = None,
        xls_bytes: bytes | None = None,
        raise_timeout: bool = False,
    ) -> None:
        self.commands: list[list[str]] = []
        self.devices_stdout = devices_stdout
        self.shell_stdout = shell_stdout
        self.live_json = live_json
        self.xls_bytes = xls_bytes
        self.raise_timeout = raise_timeout

    async def run(self, args: Sequence[str], *, timeout_sec: float) -> tuple[int, bytes, bytes]:
        del timeout_sec
        self.commands.append(list(args))
        if self.raise_timeout:
            raise AdbCommandError("ADB command timed out after 8.0s")
        if args == ["devices", "-l"]:
            return (0, self.devices_stdout.encode("utf-8"), b"")
        if len(args) >= 3 and args[2] == "shell":
            return (0, self.shell_stdout.encode("utf-8"), b"")
        if len(args) >= 5 and args[2:4] == ["exec-out", "cat"]:
            target = args[4]
            if target == "/sdcard/user/afs_live_capture.json":
                if self.live_json is not None:
                    return (0, self.live_json, b"")
                return (1, b"", b"No such file")
            if target == "/sdcard/user/test_record.xls":
                if self.xls_bytes is not None:
                    return (0, self.xls_bytes, b"")
                return (1, b"", b"No such file")
        return (1, b"", b"unsupported mock command")


def _make_settings(tmp_path: Path, **overrides: object) -> EdgeSettings:
    defaults: dict[str, object] = {
        "WORKSTATION_CODE": "WKS-G2-MAIN",
        "ASSIGNED_GATE_ID": "G2_MAIN",
        "LOCAL_DB_PATH": str(tmp_path / "edge.sqlite3"),
        "MASTER_ENCRYPTION_KEY_B64": _TEST_AES_B64,
        "AUTH_TOKEN_SECRET": _TEST_SIGNING_KEY,
        "ENABLE_LOCAL_QR_READER": True,
        "ENABLE_LOCAL_ADB_BA": True,
        "ENABLE_LOCAL_ANPR": True,
        "ANPR_CAMERA_IDS": ["G2_CAM_ENTRY_FRONT", "G2_CAM_ENTRY_REAR"],
    }
    defaults.update(overrides)
    return EdgeSettings(**defaults)  # type: ignore[arg-type]


def test_qr_reader_zero_digit_dpdp23_privacy_and_sticky_slip(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Verify RAM-only Aadhaar/PAN/AFS1 QR decoding discards all sensitive ID digits."""
    cfg = _make_settings(tmp_path)
    configure_logging(cfg)
    adapter = WorkstationQrReaderAdapter(enabled=True, auth_token_secret=_TEST_SIGNING_KEY)

    sample_aadhaar = "987654321098"
    # 1. XML Aadhaar QR (legacy unsigned)
    xml_qr = (
        f'<PrintLetterBarcodeData uid="{sample_aadhaar}" name="Vikram Rathore" '
        'gender="M" yob="1992" vtc="Sulur" dist="Coimbatore" state="Tamil Nadu"/>'
    )
    res_xml = adapter.decode(xml_qr, strict_mode=False)
    assert res_xml.qr_kind == "VISITOR_AADHAAR"
    assert res_xml.demographics is not None
    assert res_xml.demographics.full_name == "Vikram Rathore"
    assert res_xml.demographics.year_of_birth == 1992
    assert res_xml.demographics.locality_city_state == "Sulur, Coimbatore, Tamil Nadu"
    assert res_xml.id_redaction_marker == "[Aadhaar Redacted]"
    assert sample_aadhaar not in res_xml.model_dump_json()
    assert "1098" not in res_xml.model_dump_json()

    # Strict mode blocks unsigned legacy XML
    with pytest.raises(QrSignatureVerificationError):
        adapter.decode(xml_qr, strict_mode=True)

    # 2. Compressed UIDAI Secure QR decimal format (0xFF-delimited + fake 256B trailing sig)
    secure_fields = (
        b"V2\xff0\xff109820261207120000000\xffAnanya Krishnan\xff15-04-1995\xffF"
        b"\xffS/O Krishnan\xffCoimbatore\xffNear AF Stn\xffSulur\xffSulur\xff641401"
        b"\xffSulur SO\xffTamil Nadu\xffMain Rd\xffSulur\xffSulur\xff9999"
    )
    fake_sig = b"\xaa" * 256
    compressed = zlib.compress(secure_fields + fake_sig)
    secure_decimal_qr = str(int.from_bytes(compressed, "big"))
    res_sec = adapter.decode(secure_decimal_qr, strict_mode=False)
    assert res_sec.qr_kind == "VISITOR_AADHAAR"
    assert res_sec.demographics is not None
    assert res_sec.demographics.full_name == "Ananya Krishnan"
    assert res_sec.demographics.year_of_birth == 1995
    assert res_sec.signature_verified is False
    assert "1098" not in res_sec.model_dump_json()

    with pytest.raises(QrSignatureVerificationError):
        adapter.decode(secure_decimal_qr, strict_mode=True)

    # 3. Internal station pass sticky-slip (AFS1.<payload>.<mac>)
    signer = QrSlipSigner(_TEST_SIGNING_KEY)
    id_uuid = uuid4()
    slip_token = signer.sign_slip(
        identity_id=id_uuid,
        device_pin=100042,
        display_pass_code=_PASS_CODE_SAMPLE,
        qr_slip_version=2,
    )
    res_slip = adapter.decode(slip_token)
    assert res_slip.qr_kind == "STATION_STICKY_SLIP"
    assert res_slip.sticky_slip_verified is True
    assert res_slip.sticky_slip_identity_id == id_uuid
    assert res_slip.sticky_slip_device_pin == 100042
    assert res_slip.sticky_slip_display_pass_code == _PASS_CODE_SAMPLE

    # Tampered sticky-slip rejected
    with pytest.raises(QrSignatureVerificationError):
        adapter.decode(slip_token[:-4] + "XXXX")

    # 4. Legacy PAN QR text
    pan_qr = "PAN: ABCDE1234F\nName: Rajeev Menon\nDOB: 12/08/1988"
    res_pan = adapter.decode(pan_qr, strict_mode=False)
    assert res_pan.qr_kind == "VISITOR_PAN"
    assert res_pan.demographics is not None
    assert res_pan.demographics.full_name == "Rajeev Menon"
    assert "ABCDE1234F" not in res_pan.model_dump_json()

    # Verify zero Aadhaar digits leaked to structlog stdout
    captured_logs = capsys.readouterr().out
    assert sample_aadhaar not in captured_logs


def test_adb_serial_injection_guard_and_disabled_qr_adapter(tmp_path: Path) -> None:
    """Reject malicious ADB_TARGET_SERIAL payloads and disabled QR bridge calls."""
    for malicious in ("; rm -rf /", "1234 && id", "$(whoami)", "ab", "a" * 70):
        with pytest.raises(AdbValidationError):
            validate_adb_serial(malicious)
        with pytest.raises(ValueError):
            _make_settings(tmp_path, ADB_TARGET_SERIAL=malicious)

    assert validate_adb_serial("SC806-DEV_01:5555") == "SC806-DEV_01:5555"

    disabled_qr = WorkstationQrReaderAdapter(enabled=False, auth_token_secret=_TEST_SIGNING_KEY)
    with pytest.raises(EdgeHardwareDisabledError):
        disabled_qr.decode('{"name":"Test"}')


async def test_adb_ba_adapter_states_biff8_parsing_and_timeouts() -> None:
    """Verify ADB states (READY, UNAUTHORIZED, DISCONNECTED, TIMEOUT) and BIFF8 .xls parsing."""
    xls_bytes = _build_minimal_biff8_xls(
        [
            (101, "2026/12/07", "17:15:00", "A602405", 0.0),
            (102, "2026/12/07", "17:20:00", "A602405", 38.4),
        ]
    )
    parsed_rows = parse_sc806_biff8_xls(xls_bytes)
    assert len(parsed_rows) == 2
    assert parsed_rows[1].serial_no == 102
    assert parsed_rows[1].value == pytest.approx(38.4, rel=1e-3)

    # 1. CONNECTED_READY via BIFF8 fallback -> FAIL_POSITIVE_BAC
    runner = _MockAdbRunner(xls_bytes=xls_bytes)
    adapter = WorkstationAdbBreathalyzerAdapter(enabled=True, runner=runner)
    health = await adapter.probe_device_health()
    assert health.state is EdgeHardwareDeviceState.CONNECTED_READY
    assert health.device_serial == "SC806DEV01"
    assert health.device_model == "SC806"
    assert health.battery_level == 91
    assert health.usb_powered is True

    reading = await adapter.capture_ba_reading()
    assert reading.bac_mg_per_100ml == pytest.approx(38.4, rel=1e-3)
    assert reading.result is BreathalyzerResult.FAIL_POSITIVE_BAC
    assert reading.analyzer_serial_no == "A602405"
    assert reading.source_kind == "BIFF8_XLS"

    # 2. Live JSON 0.0 reading -> PASS_ZERO_BAC
    live_runner = _MockAdbRunner(
        live_json=json.dumps(
            {
                "value": 0.0,
                "unit": "mg/100mL",
                "test_mode": "Passive",
                "device_no": "A602406",
                "date": "2026/12/07",
                "time": "17:25:00",
            }
        ).encode("utf-8")
    )
    live_adapter = WorkstationAdbBreathalyzerAdapter(enabled=True, runner=live_runner)
    zero_reading = await live_adapter.capture_ba_reading()
    assert zero_reading.bac_mg_per_100ml == 0.0
    assert zero_reading.result is BreathalyzerResult.PASS_ZERO_BAC
    assert zero_reading.analyzer_serial_no == "A602406"
    assert zero_reading.source_kind == "LIVE_JSON"

    # 3. Refused test
    refused = await live_adapter.capture_ba_reading(refused_test=True)
    assert refused.result is BreathalyzerResult.REFUSED_TEST

    # 4. DEVICE_UNAUTHORIZED & DISCONNECTED & TIMEOUT
    unauth_adapter = WorkstationAdbBreathalyzerAdapter(
        enabled=True,
        runner=_MockAdbRunner(devices_stdout="List of devices attached\nSC806DEV01 unauthorized\n"),
    )
    assert (
        await unauth_adapter.probe_device_health()
    ).state is EdgeHardwareDeviceState.DEVICE_UNAUTHORIZED

    disconn_adapter = WorkstationAdbBreathalyzerAdapter(
        enabled=True,
        runner=_MockAdbRunner(devices_stdout="List of devices attached\n"),
    )
    assert (
        await disconn_adapter.probe_device_health()
    ).state is EdgeHardwareDeviceState.DISCONNECTED

    timeout_adapter = WorkstationAdbBreathalyzerAdapter(
        enabled=True,
        runner=_MockAdbRunner(raise_timeout=True),
    )
    assert (
        await timeout_adapter.probe_device_health()
    ).state is EdgeHardwareDeviceState.DISCONNECTED

    # 5. Disabled on Pass Section PC
    disabled_adapter = WorkstationAdbBreathalyzerAdapter(enabled=False, runner=runner)
    assert (
        await disabled_adapter.probe_device_health()
    ).state is EdgeHardwareDeviceState.DISABLED_ON_THIS_WORKSTATION

    # 6. SubprocessAdbRunner rejects unsafe binary path
    with pytest.raises(AdbValidationError):
        SubprocessAdbRunner(adb_binary="adb; rm -rf /")


async def test_edge_http_409_when_disabled_and_anpr_burst_dedup(tmp_path: Path) -> None:
    """Verify Pass Section returns 409 for ADB BA/ANPR and Main Gate collapses <3s ANPR bursts."""
    # Pass Section workstation: QR enabled, ADB BA & ANPR disabled
    pass_cfg = _make_settings(
        tmp_path / "pass",
        WORKSTATION_CODE="WKS-G1-PASS",
        ASSIGNED_GATE_ID="G1_TRICHY",
        ENABLE_LOCAL_QR_READER=True,
        ENABLE_LOCAL_ADB_BA=False,
        ENABLE_LOCAL_ANPR=False,
    )
    pass_app = create_edge_app(settings=pass_cfg)
    await pass_app.state.edge_store.initialize()

    tok_svc = TokenService(_TEST_SIGNING_KEY)
    sentry_token, _ = tok_svc.issue_operator_token(
        operator_id=uuid4(),
        service_no="IAF-44001",
        rank="Sgt",
        full_name="Sgt V. Karthik",
        role=SystemRole.GATE_SENTRY,
        can_approve_passes=False,
    )
    auth_headers = {"Authorization": f"Bearer {sentry_token}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=pass_app),
        base_url="http://127.0.0.1:8085",
    ) as client:
        caps = await client.get("/api/v1/edge/hardware/capabilities", headers=auth_headers)
        assert caps.status_code == 200
        assert caps.json()["adb_ba_enabled"] is False
        assert caps.json()["adb_ba_status"] == "DISABLED_ON_THIS_WORKSTATION"

        ba_resp = await client.post(
            "/api/v1/edge/hardware/ba/capture-and-submit",
            headers=auth_headers,
            json={"subject_identity_id": str(uuid4())},
        )
        assert ba_resp.status_code == 409

        anpr_resp = await client.post(
            "/api/v1/edge/hardware/anpr/ingest",
            headers=auth_headers,
            json={"raw_plate_text": "TN38BZ4512", "gate_id": "G1_TRICHY"},
        )
        assert anpr_resp.status_code == 409

    # Main Gate ANPR intra-lane 3s burst collapse
    main_cfg = _make_settings(tmp_path / "main")
    store = EdgeStore(
        db_path=main_cfg.LOCAL_DB_PATH,
        workstation_code=main_cfg.WORKSTATION_CODE,
        vault=pass_app.state.vault,
    )
    await store.initialize()
    owner_id = uuid4()
    veh_id = uuid4()
    now_utc = datetime.now(UTC)
    await store.apply_delta_snapshot(
        EdgeDeltaSnapshotResponse(
            server_watermark_utc=now_utc,
            active_policy_bundle=EdgePolicyBundlePayload(
                active_policy=StationPolicyVersionResponse(
                    version_no=1,
                    policy_id=uuid4(),
                    is_active=True,
                    change_summary="Unit test baseline",
                    policy_payload=StationPolicyPayload(),
                    created_by_service_no="CMD-ADMIN",
                    created_at=now_utc,
                ),
            ),
            has_more=False,
            identities=[
                IdentityEdgeCacheItem(
                    id=owner_id,
                    display_pass_code=_PASS_CODE_SAMPLE,
                    device_pin=100001,
                    full_name="Sqn Ldr Arjun Rao",
                    category=StationCategory.IAF_SERVING,
                    residency_type=ResidencyType.INSIDE_QUARTER,
                    status=IdentityStatus.ACTIVE,
                    presence_state=PresenceState.OUTSIDE,
                    valid_from=now_utc.date(),
                    valid_until=(now_utc + timedelta(days=365)).date(),
                    updated_at=now_utc,
                )
            ],
            vehicles=[
                VehicleEdgeCacheItem(
                    id=veh_id,
                    vehicle_pass_code=_VEH_CODE_SAMPLE,
                    plate_number_normalized="TN38BZ4512",
                    plate_format=PlateFormat.CIVILIAN_HSRP,
                    owner_identity_id=owner_id,
                    vehicle_category=VehicleCategory.FOUR_WHEELER,
                    make_model="Honda City",
                    color="White",
                    status=VehicleStatus.ACTIVE,
                    is_blacklisted=False,
                    presence_state=PresenceState.OUTSIDE,
                    permit_valid_from=now_utc.date(),
                    permit_valid_until=(now_utc + timedelta(days=365)).date(),
                    updated_at=now_utc,
                )
            ],
        )
    )
    evaluator = IslandEvaluator(
        workstation_code=main_cfg.WORKSTATION_CODE,
        store=store,
        live_event_bus=pass_app.state.live_event_bus,
    )
    bridge = UpstreamBridge(settings=main_cfg, store=store)
    anpr = EdgeAnprAdapter(
        enabled=True,
        camera_ids=["G2_CAM_ENTRY_FRONT"],
        dedup_window_sec=3.0,
        evaluator=evaluator,
        upstream_bridge=bridge,
    )
    t0 = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
    first = await anpr.ingest_scan(
        AnprScanEventRequest(
            raw_plate_text="TN 38 BZ 4512",
            gate_id="G2_MAIN",
            camera_id="G2_CAM_ENTRY_FRONT",
            scanned_at=t0,
        )
    )
    second_burst = await anpr.ingest_scan(
        AnprScanEventRequest(
            raw_plate_text="TN38BZ4512",
            gate_id="G2_MAIN",
            camera_id="G2_CAM_ENTRY_FRONT",
            scanned_at=t0 + timedelta(seconds=1.5),
        )
    )
    assert first.deduplicated is False
    assert second_burst.deduplicated is True
    assert anpr.get_camera_health()[0].events_seen == 2
    assert anpr.get_camera_health()[0].status == "ONLINE"


async def test_serial_qr_listener_and_subprocess_adb_runner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify SerialDeviceQrListener file reading and SubprocessAdbRunner exec-array behavior."""
    serial_file = tmp_path / "ttyACM0"
    serial_file.write_text('{"name": "Lakshmi Narayanan", "yob": 1990}\n', encoding="utf-8")
    listener = SerialDeviceQrListener(str(serial_file))
    decoded_events: list[str] = []

    async def _on_qr(resp: Any) -> None:
        if resp.demographics is not None:
            decoded_events.append(resp.demographics.full_name)

    qr_adapter = WorkstationQrReaderAdapter(
        enabled=True,
        auth_token_secret=_TEST_SIGNING_KEY,
        serial_listener=listener,
        on_decoded=_on_qr,
    )
    line = await listener.read_line()
    assert line is not None
    await qr_adapter.process_serial_line(line)
    assert decoded_events == ["Lakshmi Narayanan"]
    await qr_adapter.stop_serial_listener()

    # Background serial listener task lifecycle
    bg_events: list[str] = []

    class _QueueListener:
        def __init__(self) -> None:
            self._items = ['{"name":"Serial BG User","yob":1991}']

        async def read_line(self) -> str | None:
            if self._items:
                return self._items.pop(0)
            await asyncio.sleep(0.01)
            return None

        async def close(self) -> None:
            self._items.clear()

    async def _on_bg(resp: Any) -> None:
        if resp.demographics is not None:
            bg_events.append(resp.demographics.full_name)

    bg_adapter = WorkstationQrReaderAdapter(
        enabled=True,
        auth_token_secret=_TEST_SIGNING_KEY,
        serial_listener=_QueueListener(),
        on_decoded=_on_bg,
    )
    bg_adapter.start_serial_listener()
    await asyncio.sleep(0.05)
    await bg_adapter.stop_serial_listener()
    assert bg_events == ["Serial BG User"]
    assert bg_adapter.latest_decoded is not None

    class _FakeProc:
        def __init__(self, rc: int, out: bytes, err: bytes, hang: bool = False) -> None:
            self.returncode = rc
            self._out = out
            self._err = err
            self._hang = hang
            self.killed = False

        async def communicate(self) -> tuple[bytes, bytes]:
            if self._hang:
                await asyncio.sleep(0.5)
            return (self._out, self._err)

        def kill(self) -> None:
            self.killed = True
            self._hang = False

    recorded_exec: list[tuple[Any, ...]] = []

    async def _fake_exec_ok(*args: Any, **_kwargs: Any) -> _FakeProc:
        recorded_exec.append(args)
        return _FakeProc(0, b"List of devices attached\n", b"")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec_ok)
    runner = SubprocessAdbRunner(adb_binary="adb")
    rc, out, _ = await runner.run(["devices", "-l"], timeout_sec=2.0)
    assert rc == 0
    assert b"List of devices" in out
    assert recorded_exec[0][1:] == ("devices", "-l")

    async def _fake_exec_hang(*_args: Any, **_kwargs: Any) -> _FakeProc:
        return _FakeProc(1, b"", b"", hang=True)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec_hang)
    with pytest.raises(AdbCommandError, match="timed out"):
        await runner.run(["devices", "-l"], timeout_sec=0.05)

    async def _fake_exec_missing(*_args: Any, **_kwargs: Any) -> _FakeProc:
        raise FileNotFoundError("adb")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec_missing)
    with pytest.raises(AdbCommandError, match="not found"):
        await runner.run(["devices", "-l"], timeout_sec=1.0)


def _pack_pan_numeric_qr(raw_bytes: bytes) -> str:
    """Pack raw SecureCode bytes into 13-bit 4-digit decimal chunks (inverse of unpack)."""
    out: list[str] = []
    acc = 0
    bit_count = 0
    for b in raw_bytes:
        acc |= b << bit_count
        bit_count += 8
        while bit_count >= 13:
            chunk = acc & 0x1FFF
            out.append(f"{chunk:04d}")
            acc >>= 13
            bit_count -= 13
    if bit_count > 0:
        out.append(f"{acc:04d}")
    return "".join(out)


def test_uidai_rsa_and_pan_ecdsa_verified_qr_and_ekyc_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise RSA-2048 Aadhaar Secure QR, ECDSA P-384 PAN QR, eKYC XML, and error guards."""
    rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(qr_mod, "_UIDAI_KEYS", (rsa_priv.public_key(),))

    # 1. Signed Aadhaar V3 Secure QR (18 delimited fields + gzip + JPEG + 64B hashes)
    fields = (
        b"V3\xff3\xff123420261207120000000\xffDeepa Ramanathan\xff22-07-1993\xffF"
        b"\xffD/O Ramanathan\xffCoimbatore\xffNear AF\xff42A\xffSulur\xff641401"
        b"\xffSulur SO\xffTamil Nadu\xffMain Rd\xffSulur\xffSulur\xff9876\xff"
    )
    fake_jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\xff\xd9"
    email_mobile_hashes = b"\x11" * 32 + b"\x22" * 32
    signed_data = fields + fake_jpeg + email_mobile_hashes
    sig = rsa_priv.sign(signed_data, padding.PKCS1v15(), hashes.SHA256())
    gz_payload = gzip.compress(signed_data + sig)
    decimal_qr = str(int.from_bytes(gz_payload, "big"))

    adapter = WorkstationQrReaderAdapter(enabled=True, auth_token_secret=_TEST_SIGNING_KEY)
    res_rsa = adapter.decode(decimal_qr, strict_mode=True)
    assert res_rsa.qr_kind == "VISITOR_AADHAAR"
    assert res_rsa.signature_verified is True
    assert res_rsa.signature_algo == "SHA256withRSA"
    assert res_rsa.demographics is not None
    assert res_rsa.demographics.full_name == "Deepa Ramanathan"
    assert res_rsa.demographics.embedded_photo_b64 is not None

    # 2. Signed Enhanced PAN QR (ECDSA P-384)
    ec_priv = ec.generate_private_key(ec.SECP384R1())
    monkeypatch.setattr(
        qr_mod,
        "_PAN_ECC_KEYS",
        {"key_1": ec_priv.public_key(), "key_2": ec_priv.public_key()},
    )
    pii_values = [b"ABCDE1234F", b"Suresh Babu", b"K. Babu", b"10-05-1985"]
    pii_blob = b"".join(b"\x08\x02" + bytes([len(v)]) + v for v in pii_values)
    compressed_pii = zlib.compress(pii_blob)
    inner_payload = struct.pack(">H", 0x0302) + compressed_pii
    # BitsSwapped(control_type:3=5, exceed_len:1=1, char_set:4=0) -> 0x0D
    meta_byte = int(f"{(5 << 5) | (1 << 4):08b}"[::-1], 2)
    block_bytes = bytes([meta_byte]) + struct.pack(">H", len(inner_payload)) + inner_payload
    header_bytes = bytes([3, 0]) + struct.pack(">I", 0x1E) + bytes([0]) + struct.pack(">H", 0)
    message_bytes = header_bytes + bytes([1]) + block_bytes + bytes([0])
    der_sig = ec_priv.sign(message_bytes, ec.ECDSA(hashes.SHA384()))
    r_int, s_int = decode_dss_signature(der_sig)
    raw_sig = r_int.to_bytes(48, "big") + s_int.to_bytes(48, "big")
    trailer = bytes([0x01, 0x00, 0x00, 0x00]) + struct.pack(">H", len(raw_sig)) + raw_sig
    pan_decimal_qr = _pack_pan_numeric_qr(message_bytes + trailer)

    res_pan = adapter.decode(pan_decimal_qr, strict_mode=True)
    assert res_pan.qr_kind == "VISITOR_PAN"
    assert res_pan.signature_verified is True
    assert res_pan.signature_algo == "ECDSA-P384"
    assert res_pan.demographics is not None
    assert res_pan.demographics.full_name == "Suresh Babu"
    assert res_pan.demographics.year_of_birth == 1985

    # Tampered PAN signature fails strict_mode=True
    tampered_trailer = (
        bytes([0x01, 0x00, 0x00, 0x00]) + struct.pack(">H", len(raw_sig)) + (b"\x00" * 96)
    )
    tampered_pan_qr = _pack_pan_numeric_qr(message_bytes + tampered_trailer)
    with pytest.raises(QrSignatureVerificationError):
        adapter.decode(tampered_pan_qr, strict_mode=True)

    # 3. eKYC XML + DTD rejection + Generic JSON + invalid QR errors
    sample_png = base64.b64encode(b"FAKEPNG").decode("ascii")
    ekyc_xml = (
        "<OfflinePaperlessKyc><UidData>"
        f'<Poi name="Meera Iyer" dob="01-01-1998" gender="F"/><Poa dist="Coimbatore" state="TN"/>'
        f"<Pht>{sample_png}</Pht></UidData></OfflinePaperlessKyc>"
    )
    res_ekyc = adapter.decode(ekyc_xml, strict_mode=True)
    assert res_ekyc.demographics is not None
    assert res_ekyc.demographics.full_name == "Meera Iyer"
    assert res_ekyc.demographics.embedded_photo_b64 == sample_png

    with pytest.raises(QrDecodeError, match="DTD/ENTITY"):
        adapter.decode('<!DOCTYPE foo><PrintLetterBarcodeData name="X"/>')
    with pytest.raises(QrDecodeError, match="empty"):
        adapter.decode("   ")
    with pytest.raises(QrDecodeError):
        adapter.decode("https://not-a-visitor-qr")

    res_json = adapter.decode('{"name": "Arvind Kumar", "yob": 1994, "city": "Sulur"}')
    assert res_json.qr_kind == "VISITOR_GENERIC"
    assert res_json.demographics is not None
    assert res_json.demographics.full_name == "Arvind Kumar"

    # 4. BIFF8 LABEL (0x0204), RK (0x027E), and MULRK (0x00BD) coverage
    def _biff_rec(rec_id: int, payload: bytes) -> bytes:
        return struct.pack("<HH", rec_id, len(payload)) + payload

    rk_int_105 = (105 << 2) | 0x02
    rk_div_100 = (3840 << 2) | 0x03  # 38.40
    lbl_date = b"2026/12/07"
    lbl_time = b"17:40:00"
    biff_ws = bytearray()
    biff_ws.extend(_biff_rec(0x0809, struct.pack("<HH", 0x0600, 0x0010)))
    biff_ws.extend(_biff_rec(0x027E, struct.pack("<HHHI", 0, 0, 0, rk_int_105)))
    biff_ws.extend(_biff_rec(0x0204, struct.pack("<HHHH", 0, 1, 0, len(lbl_date)) + lbl_date))
    biff_ws.extend(_biff_rec(0x0204, struct.pack("<HHHH", 0, 2, 0, len(lbl_time)) + lbl_time))
    biff_ws.extend(
        _biff_rec(
            0x00BD,
            struct.pack("<HH", 0, 7) + struct.pack("<HI", 0, rk_div_100) + struct.pack("<H", 7),
        )
    )
    biff_ws.extend(_biff_rec(0x000A, b""))
    wb_bytes = bytes(biff_ws).ljust(512, b"\x00")
    fat_entries = [0xFFFFFFFF] * 128
    fat_entries[0] = 0xFFFFFFFD
    fat_entries[1] = 0xFFFFFFFE
    fat_entries[2] = 0xFFFFFFFE
    dir_sec = bytearray(512)
    for idx, (nm, ot, ss, sz) in enumerate(
        (("Root Entry", 5, 0xFFFFFFFE, 0), ("Workbook", 2, 2, len(biff_ws)))
    ):
        off = idx * 128
        un = (nm + "\x00").encode("utf-16-le")
        dir_sec[off : off + len(un)] = un
        struct.pack_into("<H", dir_sec, off + 64, len(un))
        dir_sec[off + 66] = ot
        dir_sec[off + 67] = 1
        struct.pack_into("<II", dir_sec, off + 116, ss, sz)
    hdr = bytearray(512)
    hdr[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HHHH", hdr, 24, 0x003E, 0x0003, 0xFFFE, 0x0009)
    struct.pack_into("<I", hdr, 44, 1)
    struct.pack_into("<I", hdr, 48, 1)
    struct.pack_into("<II", hdr, 68, 0xFFFFFFFE, 0)
    struct.pack_into("<109I", hdr, 76, *([0] + [0xFFFFFFFF] * 108))
    rk_records = parse_sc806_biff8_xls(
        bytes(hdr) + struct.pack("<128I", *fat_entries) + bytes(dir_sec) + wb_bytes
    )
    assert len(rk_records) == 1
    assert rk_records[0].serial_no == 105
    assert rk_records[0].value == pytest.approx(38.4, rel=1e-2)


async def test_edge_hardware_ws_and_http_error_routes(tmp_path: Path) -> None:
    """Exercise /ws/edge/hardware/events, /ba/status, SPA routes, and 422/503/409 responses."""
    cfg = _make_settings(
        tmp_path,
        ENABLE_LOCAL_QR_READER=True,
        ENABLE_LOCAL_ADB_BA=True,
        ENABLE_LOCAL_ANPR=True,
    )
    bad_adb_runner = _MockAdbRunner(devices_stdout="List of devices attached\n")
    app = create_edge_app(settings=cfg, adb_runner=bad_adb_runner)
    await app.state.edge_store.initialize()

    with pytest.raises(ValueError, match="Not a valid OLE2"):
        parse_sc806_biff8_xls(b"not-an-xls")

    adb_err_adapter = WorkstationAdbBreathalyzerAdapter(enabled=True, runner=bad_adb_runner)
    with pytest.raises(AdbDeviceError):
        await adb_err_adapter.capture_ba_reading()

    tok_svc = TokenService(_TEST_SIGNING_KEY)
    sentry_tok, _ = tok_svc.issue_operator_token(
        operator_id=uuid4(),
        service_no="IAF-44001",
        rank="Sgt",
        full_name="Sgt V. Karthik",
        role=SystemRole.GATE_SENTRY,
        can_approve_passes=False,
    )
    headers = {"Authorization": f"Bearer {sentry_tok}"}

    # WebSocket hardware events (missing token -> close 1008, valid token -> heartbeat + QR event)
    async def _probe_ws(query: str) -> tuple[bool, list[dict[str, Any]]]:
        in_q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        out_q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        scope: dict[str, Any] = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "scheme": "ws",
            "path": "/ws/edge/hardware/events",
            "raw_path": b"/ws/edge/hardware/events",
            "query_string": query.encode("ascii"),
            "headers": [],
            "client": ("127.0.0.1", 53120),
            "server": ("127.0.0.1", 8085),
            "subprotocols": [],
            "state": {},
        }

        async def _recv() -> MutableMapping[str, Any]:
            return await in_q.get()

        async def _send(msg: MutableMapping[str, Any]) -> None:
            await out_q.put(dict(msg))

        await in_q.put({"type": "websocket.connect"})
        task = asyncio.create_task(app(scope, _recv, _send))
        first = await asyncio.wait_for(out_q.get(), timeout=2.0)
        if first["type"] != "websocket.accept":
            await asyncio.wait_for(task, timeout=2.0)
            return (False, [])
        hb_msg = await asyncio.wait_for(out_q.get(), timeout=2.0)
        events = [json.loads(hb_msg["text"])]

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8085",
        ) as cli:
            await cli.post(
                "/api/v1/edge/hardware/qr/decode",
                headers=headers,
                json={"raw_qr_payload": '{"name":"WS Visitor","yob":1992}'},
            )
        qr_msg = await asyncio.wait_for(out_q.get(), timeout=2.0)
        events.append(json.loads(qr_msg["text"]))
        await in_q.put({"type": "websocket.disconnect", "code": 1000})
        with suppress(TimeoutError, asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2.0)
        return (True, events)

    accepted_bad, _ = await _probe_ws("")
    assert accepted_bad is False
    accepted_invalid, _ = await _probe_ws("token=bad-token")
    assert accepted_invalid is False
    accepted_ok, ws_events = await _probe_ws(f"token={sentry_tok}")
    assert accepted_ok is True
    assert ws_events[0]["event_kind"] == "HEARTBEAT"
    assert ws_events[1]["event_kind"] == "LOCAL_QR_DECODED"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8085",
    ) as client:
        ba_status = await client.get("/api/v1/edge/hardware/ba/status", headers=headers)
        assert ba_status.status_code == 200
        assert ba_status.json()["state"] == "DISCONNECTED"

        ba_503 = await client.post(
            "/api/v1/edge/hardware/ba/capture-and-submit",
            headers=headers,
            json={"subject_identity_id": str(uuid4())},
        )
        assert ba_503.status_code == 503

        qr_422 = await client.post(
            "/api/v1/edge/hardware/qr/decode",
            headers=headers,
            json={"raw_qr_payload": "not-valid-qr"},
        )
        assert qr_422.status_code == 422

        anpr_422 = await client.post(
            "/api/v1/edge/hardware/anpr/ingest",
            headers=headers,
            json={"raw_plate_text": "???", "gate_id": "G2_MAIN"},
        )
        assert anpr_422.status_code == 422

        for spa_path in ("/login", "/app/command", "/wall/G2_MAIN"):
            r_spa = await client.get(spa_path)
            assert r_spa.status_code == 200
            assert "text/html" in r_spa.headers["content-type"]

    # Additional edge coverage: shifted gender-index Secure QR, malformed/out-of-range live JSON,
    # disabled capture_ba_reading, and UpstreamBridge non-synced enqueue path
    qr_adapter = WorkstationQrReaderAdapter(enabled=True, auth_token_secret=_TEST_SIGNING_KEY)
    shifted_fields = (
        b"V4\xff0\xffEXTRA\xff123420261207120000000\xffSonia Verma\xff05-05-1995\xffF"
        b"\xffC/O Verma\xffCoimbatore\xffNear AF\xff10B\xffSulur\xff641401\xffSulur"
        b"\xffTamil Nadu\xffMain Rd\xffSulur\xffSulur\xff9999\xff"
    )
    shifted_decimal = str(int.from_bytes(zlib.compress(shifted_fields), "big"))
    res_shifted = qr_adapter.decode(shifted_decimal, strict_mode=False)
    assert res_shifted.demographics is not None
    assert res_shifted.demographics.full_name == "Sonia Verma"

    with pytest.raises(EdgeHardwareDisabledError):
        await WorkstationAdbBreathalyzerAdapter(
            enabled=False, runner=bad_adb_runner
        ).capture_ba_reading()

    out_of_range_adapter = WorkstationAdbBreathalyzerAdapter(
        enabled=True,
        runner=_MockAdbRunner(live_json=b'{"value": 999.0}'),
    )
    with pytest.raises(AdbDeviceError, match="Out-of-range"):
        await out_of_range_adapter.capture_ba_reading()

    bad_json_adapter = WorkstationAdbBreathalyzerAdapter(
        enabled=True,
        runner=_MockAdbRunner(live_json=b"{bad-json"),
    )
    with pytest.raises(AdbDeviceError, match="Failed to pull SC806"):
        await bad_json_adapter.capture_ba_reading()


async def test_gate_filtered_recent_punches_pagination_and_adb_popup_flow(
    tmp_path: Path,
) -> None:
    """Verify gate-filtered recent-10 punch-in pagination, SC806 push, and WS popup events."""
    cfg = _make_settings(tmp_path / "gate_ba_popup")

    class _PopupAdbRunner(_MockAdbRunner):
        def __init__(self) -> None:
            super().__init__()
            self.written_roster: dict[str, Any] | None = None

        async def run(
            self, args: Sequence[str], *, timeout_sec: float
        ) -> tuple[int, bytes, bytes]:
            self.commands.append(list(args))
            if args == ["devices", "-l"]:
                return (0, self.devices_stdout.encode("utf-8"), b"")
            if len(args) >= 3 and args[2] == "reverse":
                return (0, b"", b"")
            if len(args) >= 5 and args[2:4] == ["shell", "cat >"]:
                return (0, b"", b"")
            if len(args) >= 3 and args[2] == "shell":
                cmd_str = " ".join(args[3:])
                if "/sdcard/user/afs_roster.json" in cmd_str and "printf '%s' '" in cmd_str:
                    b64_part = cmd_str.split("printf '%s' '", 1)[1].split("'", 1)[0]
                    self.written_roster = json.loads(
                        base64.b64decode(b64_part).decode("utf-8")
                    )
                    return (0, b"OK", b"")
                return (0, self.shell_stdout.encode("utf-8"), b"")
            return await super().run(args, timeout_sec=timeout_sec)

    runner = _PopupAdbRunner()
    edge_app = create_edge_app(settings=cfg, adb_runner=runner)
    await edge_app.state.edge_store.initialize()

    now_utc = datetime.now(UTC)
    today = now_utc.date()
    policy_bundle = EdgePolicyBundlePayload(
        active_policy=StationPolicyVersionResponse(
            version_no=1,
            policy_id=uuid4(),
            is_active=True,
            change_summary="BA popup test",
            policy_payload=StationPolicyPayload(),
            created_by_service_no="CMD-ADMIN-1",
            created_at=now_utc,
        )
    )

    identities: list[IdentityEdgeCacheItem] = []
    g2_ids: list[Any] = []
    pass_ids: list[Any] = []
    for idx in range(15):
        uid = uuid4()
        pin = 5001 + idx
        target_gate = "G2_MAIN" if idx < 13 else "G5_TECH"
        if idx < 13:
            g2_ids.append(uid)
        else:
            pass_ids.append(uid)
        identities.append(
            IdentityEdgeCacheItem(
                id=uid,
                device_pin=pin,
                display_pass_code=f"IAF-{pin}",
                full_name=f"Member {idx + 1}",
                rank_or_title="Sgt",
                category=StationCategory.IAF_SERVING,
                residency_type=ResidencyType.INSIDE_QUARTER,
                status=IdentityStatus.ACTIVE,
                presence_state=PresenceState.OUTSIDE,
                gate_permissions=[GatePermissionInput(gate_id=target_gate)],
                valid_from=today - timedelta(days=1),
                valid_until=today + timedelta(days=30),
                updated_at=now_utc,
            )
        )

    await edge_app.state.edge_store.apply_delta_snapshot(
        EdgeDeltaSnapshotResponse(
            server_watermark_utc=now_utc,
            active_policy_bundle=policy_bundle,
            devices=[
                DeviceResponse(
                    id=uuid4(),
                    serial_number="ESSL-G2-ENT",
                    mac_address=None,
                    display_name="G2 Main Entry FRT",
                    gate_id="G2_MAIN",
                    lane_type=LaneType.PEDESTRIAN,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    dock_state=DeviceDockState.OUTDOOR_MOUNTED,
                    duplicate_cooldown_sec=30,
                    last_known_ip="10.48.2.21",
                    last_seen_at=now_utc,
                    is_enabled=True,
                    attlog_stamp="0",
                    operlog_stamp="0",
                    created_at=now_utc,
                    updated_at=now_utc,
                ),
                DeviceResponse(
                    id=uuid4(),
                    serial_number="ESSL-PASS-ENT",
                    mac_address=None,
                    display_name="Pass Entry FRT",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PASS_COUNTER,
                    operational_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                    dock_state=DeviceDockState.OUTDOOR_MOUNTED,
                    duplicate_cooldown_sec=30,
                    last_known_ip="10.48.2.22",
                    last_seen_at=now_utc,
                    is_enabled=True,
                    attlog_stamp="0",
                    operlog_stamp="0",
                    created_at=now_utc,
                    updated_at=now_utc,
                ),
            ],
            identities=identities,
            has_more=False,
        )
    )

    for idx in range(13):
        ev_id = uuid4()
        ts = now_utc - timedelta(minutes=20 - idx)
        await edge_app.state.edge_store.enqueue_outbox_event(
            EdgeOutboxEventItem(
                outbox_event_id=ev_id,
                event_kind=EdgeOutboxEventKind.OFFLINE_ADMS_PUNCH,
                occurred_at=ts,
                gate_id="G2_MAIN",
                payload=OfflineAdmsPunchPayload(
                    device_serial="ESSL-G2-ENT",
                    device_display_name="G2 Main Entry FRT",
                    device_pin=5001 + idx,
                    identity_id=g2_ids[idx],
                    verify_method=VerificationMethod.FACE,
                    decision=PunchDecision.ACCEPTED_IN,
                    resulting_presence=PresenceState.INSIDE,
                    raw_attlog_line=f"{5001 + idx}\t2026-12-13 23:00:00\t0\t15",
                ),
            )
        )
    # Seed PASS_SECTION punches + an ACCEPTED_OUT event that must be excluded for G2_MAIN BA
    for p_idx, p_uid in enumerate(pass_ids):
        ev_id = uuid4()
        ts = now_utc + timedelta(seconds=10 + p_idx)
        await edge_app.state.edge_store.enqueue_outbox_event(
            EdgeOutboxEventItem(
                outbox_event_id=ev_id,
                event_kind=EdgeOutboxEventKind.OFFLINE_ADMS_PUNCH,
                occurred_at=ts,
                gate_id="PASS_SECTION",
                payload=OfflineAdmsPunchPayload(
                    device_serial="ESSL-PASS-ENT",
                    device_display_name="Pass Entry FRT",
                    device_pin=5014 + p_idx,
                    identity_id=p_uid,
                    verify_method=VerificationMethod.FACE,
                    decision=PunchDecision.ACCEPTED_IN,
                    resulting_presence=PresenceState.INSIDE,
                    raw_attlog_line=f"{5014 + p_idx}\t2026-12-13 23:00:10\t0\t15",
                ),
            )
        )
    exit_id = uuid4()
    await edge_app.state.edge_store.enqueue_outbox_event(
        EdgeOutboxEventItem(
            outbox_event_id=exit_id,
            event_kind=EdgeOutboxEventKind.OFFLINE_ADMS_PUNCH,
            occurred_at=now_utc + timedelta(seconds=30),
            gate_id="G2_MAIN",
            payload=OfflineAdmsPunchPayload(
                device_serial="ESSL-G2-ENT",
                device_display_name="G2 Main Entry FRT",
                device_pin=5999,
                identity_id=uuid4(),
                verify_method=VerificationMethod.FACE,
                decision=PunchDecision.ACCEPTED_OUT,
                resulting_presence=PresenceState.OUTSIDE,
                raw_attlog_line="5999\t2026-12-13 23:00:30\t0\t15",
            ),
        )
    )

    tok_svc = TokenService(_TEST_SIGNING_KEY)
    sentry_tok, _ = tok_svc.issue_operator_token(
        operator_id=uuid4(),
        service_no="SENTRY-1",
        rank="Sgt",
        full_name="Sentry One",
        role=SystemRole.GATE_SENTRY,
        can_approve_passes=False,
    )
    headers = {"Authorization": f"Bearer {sentry_tok}"}

    async with edge_app.state.hardware_event_bus.subscribe() as hw_q:
        health = await edge_app.state.sync_worker.poll_adb_ba_status_and_sync()
        assert health is not None and health.state is EdgeHardwareDeviceState.CONNECTED_READY
        evt = hw_q.get_nowait()
        assert evt.event_kind is EdgeHardwareEventKind.ADB_BA_STATUS_CHANGED
        assert evt.adb_ba_status is not None
        assert evt.adb_ba_status.device_serial == "SC806DEV01"

    assert runner.written_roster is not None
    assert runner.written_roster["gate_id"] == "G2_MAIN"
    assert len(runner.written_roster["items"]) == 10
    assert runner.written_roster["has_more"] is True
    assert runner.written_roster["total_count"] == 13
    assert any(
        cmd[2:] == [
            "shell",
            "am",
            "start",
            "-n",
            "com.afs.breathcapsule/.PunchPopupActivity",
            "-f",
            "0x30000000",
            "--es",
            "gate_id",
            "G2_MAIN",
            "--es",
            "workstation_code",
            "WKS-G2-MAIN",
            "--ez",
            "auto_popup",
            "true",
        ]
        for cmd in runner.commands
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=edge_app, client=("127.0.0.1", 9001)),
        base_url="http://127.0.0.1:8085",
    ) as client:
        page1 = await client.get(
            "/api/v1/edge/hardware/ba/recent-punches",
            headers=headers,
            params={"limit": 10, "offset": 0},
        )
        assert page1.status_code == 200
        p1 = page1.json()
        assert p1["gate_id"] == "G2_MAIN"
        assert len(p1["items"]) == 10
        assert p1["has_more"] is True
        assert p1["total_count"] == 13
        assert all(item["gate_id"] == "G2_MAIN" for item in p1["items"])

        page2 = await client.get(
            "/api/v1/edge/hardware/ba/recent-punches",
            headers=headers,
            params={"limit": 10, "offset": 10},
        )
        assert page2.status_code == 200
        p2 = page2.json()
        assert len(p2["items"]) == 3
        assert p2["has_more"] is False
        assert p2["total_count"] == 13

        usb_p1 = await client.get("/api/essl/recent_punches", params={"limit": 10, "offset": 0})
        assert usb_p1.status_code == 200
        assert usb_p1.json()["gate_id"] == "G2_MAIN"
        assert len(usb_p1.json()["items"]) == 10
        assert usb_p1.json()["has_more"] is True

        usb_p2 = await client.get("/api/essl/recent_punches", params={"limit": 10, "offset": 10})
        assert usb_p2.status_code == 200
        assert len(usb_p2.json()["items"]) == 3
        assert usb_p2.json()["has_more"] is False

        push_resp = await client.post(
            "/api/v1/edge/hardware/ba/push-roster",
            headers=headers,
            json={"limit": 10, "open_popup": True},
        )
        assert push_resp.status_code == 200
        assert push_resp.json()["pushed"] is True
        assert push_resp.json()["pushed_count"] == 10

        push_via_get = await client.get(
            "/api/v1/edge/hardware/ba/recent-punches",
            headers=headers,
            params={"limit": 10, "offset": 0, "refresh": True, "push_to_device": True},
        )
        assert push_via_get.status_code == 200
        assert push_via_get.json()["has_more"] is True

    fake_apk = tmp_path / "dummy.apk"
    fake_apk.write_bytes(b"PK\x03\x04dummy-apk")

    class _ApkInstallRunner(_MockAdbRunner):
        def __init__(self) -> None:
            super().__init__()
            self.installed = False

        async def run(
            self, args: Sequence[str], *, timeout_sec: float
        ) -> tuple[int, bytes, bytes]:
            self.commands.append(list(args))
            if len(args) >= 3 and args[2] == "install":
                self.installed = True
                return (0, b"Success\n", b"")
            if len(args) >= 3 and args[2] == "shell" and "pm path" in " ".join(args[3:]):
                return (1, b"", b"")
            return await super().run(args, timeout_sec=timeout_sec)

    apk_runner = _ApkInstallRunner()
    apk_adapter = WorkstationAdbBreathalyzerAdapter(enabled=True, runner=apk_runner)
    assert await apk_adapter.ensure_companion_apk_installed("SC806DEV01", fake_apk) is True
    assert apk_runner.installed is True
    assert await apk_adapter.ensure_companion_apk_installed("SC806DEV01", fake_apk) is True

    class _ApkFailRunner(_MockAdbRunner):
        async def run(
            self, args: Sequence[str], *, timeout_sec: float
        ) -> tuple[int, bytes, bytes]:
            if len(args) >= 3 and args[2] == "install":
                return (1, b"", b"INSTALL_FAILED_ABORTED")
            if len(args) >= 3 and args[2] == "shell" and "pm path" in " ".join(args[3:]):
                return (1, b"", b"")
            return await super().run(args, timeout_sec=timeout_sec)

    fail_apk_adapter = WorkstationAdbBreathalyzerAdapter(enabled=True, runner=_ApkFailRunner())
    assert await fail_apk_adapter.ensure_companion_apk_installed("SC806DEV01", fake_apk) is False

    disabled_apk_adapter = WorkstationAdbBreathalyzerAdapter(enabled=False, runner=apk_runner)
    assert (
        await disabled_apk_adapter.ensure_companion_apk_installed("SC806DEV01", fake_apk)
        is False
    )
    await disabled_apk_adapter.sync_roster_to_device("SC806DEV01", roster_items=[])
    await disabled_apk_adapter.trigger_device_popup(
        "SC806DEV01", gate_id="G2_MAIN", workstation_code="WKS-G2-MAIN"
    )

    edge_app.state.sync_worker.start_background_loop()
    await edge_app.state.sync_worker.stop_background_loop()

    # Exercise Core recent-punches fetch error handling cleanly
    async def _err_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("core offline", request=request)

    err_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_err_handler),
        base_url="http://core-offline.local",
    )
    edge_app.state.sync_worker._http_client = err_client
    assert (
        await edge_app.state.sync_worker._fetch_core_recent_punches(
            gate_id="G2_MAIN", limit=10, offset=0, entry_only=True
        )
        is None
    )
    await err_client.aclose()

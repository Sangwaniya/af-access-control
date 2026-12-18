"""Workstation-local Android ADB Breathalyzer driver (ABA-2380A / SC806).

Implements:
- Strict ADB serial regex validation (^[A-Za-z0-9._:-]{3,64}$) & exec-array subprocesses
- Injectable AdbRunnerProtocol for deterministic offline unit/integration testing
- Pure-Python OLE2 / BIFF8 .xls parser for /sdcard/user/test_record.xls (20-col schema)
- Live JSON / BIFF8 reading capture + battery/USB/AC/clock-offset health probing
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import shlex
import shutil
import struct
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import structlog

from core_server.logging_guard import scrub_value
from edge_agent.hardware.qr_reader_adapter import EdgeHardwareDisabledError
from shared_contracts.enums import BreathalyzerResult, EdgeHardwareDeviceState
from shared_contracts.schemas import AdbBreathalyzerStatusResponse

_logger = structlog.get_logger(__name__)
_IST_TZ = ZoneInfo("Asia/Kolkata")
_ADB_SERIAL_RE = re.compile(r"^[A-Za-z0-9._:-]{3,64}$")
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_FREE_SECT = 0xFFFFFFFF
_END_OF_CHAIN = 0xFFFFFFFE
_MODEL_TOKEN_RE = re.compile(r"\bmodel:([^\s]+)")
_BATTERY_LEVEL_RE = re.compile(r"level:\s*(\d+)")
_CLK_RE = re.compile(r"CLK:(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})")
_XLS_STAT_RE = re.compile(r"XLS_STAT:([^\r\n]+)")
_APK_VERSION_RE = re.compile(r"versionCode=(\d+)")
_SAFE_ADB_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_COMPANION_APK_VERSION_CODE = 6
_BA_ACCESSIBILITY_COMPONENT = "com.afs.breathcapsule/com.afs.breathcapsule.BaAccessibilityService"


class AdbValidationError(ValueError):
    """Raised when an ADB serial or command parameter fails injection validation."""


class AdbCommandError(RuntimeError):
    """Raised when an ADB subprocess times out or returns a non-zero exit code."""


class AdbDeviceError(RuntimeError):
    """Raised when no authorized ADB Breathalyzer is ready on this workstation."""


def validate_adb_serial(serial: str) -> str:
    """Validate ADB device serial against strict allowlist to block shell injection."""
    cleaned = serial.strip()
    if not _ADB_SERIAL_RE.fullmatch(cleaned):
        raise AdbValidationError(
            f"Invalid ADB target serial {serial!r}: must match ^[A-Za-z0-9._:-]{{3,64}}$"
        )
    return cleaned


@dataclass(frozen=True, slots=True)
class Sc806XlsRecord:
    """Normalized record parsed from SC806 /sdcard/user/test_record.xls (20 columns)."""

    serial_no: int
    date: str
    time: str
    device_type: str
    version: str
    device_no: str
    test_mode: str
    value: float
    unit: str
    image: str
    finger_id: str


@dataclass(frozen=True, slots=True)
class AdbBreathalyzerReading:
    """Normalized Breathalyzer measurement extracted from the attached Android device."""

    bac_mg_per_100ml: float
    result: BreathalyzerResult
    analyzer_serial_no: str
    device_serial: str
    test_mode: str
    captured_at: datetime
    source_kind: str


class AdbRunnerProtocol(Protocol):
    """Injectable async runner executing ADB CLI commands without a shell."""

    async def run(
        self,
        args: Sequence[str],
        *,
        timeout_sec: float,
    ) -> tuple[int, bytes, bytes]:
        """Run `adb <args>` and return (returncode, stdout_bytes, stderr_bytes)."""
        ...


class SubprocessAdbRunner:
    """Production async ADB runner using asyncio.create_subprocess_exec (shell=False)."""

    def __init__(self, adb_binary: str = "adb") -> None:
        cleaned = adb_binary.strip()
        if not cleaned or any(ch in cleaned for ch in (";", "&", "|", "`", "$", "\n", "\r")):
            raise AdbValidationError(f"Unsafe ADB binary path: {adb_binary!r}")
        self._adb_binary = cleaned

    def _resolve_executable(self) -> str:
        resolved = shutil.which(self._adb_binary)
        return resolved if resolved is not None else self._adb_binary

    async def run(
        self,
        args: Sequence[str],
        *,
        timeout_sec: float,
    ) -> tuple[int, bytes, bytes]:
        executable = self._resolve_executable()
        try:
            proc = await asyncio.create_subprocess_exec(
                executable,
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise AdbCommandError(f"ADB executable not found: {self._adb_binary}") from exc

        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        except TimeoutError as exc:
            proc.kill()
            await proc.communicate()
            raise AdbCommandError(f"ADB command timed out after {timeout_sec:.1f}s") from exc

        return (proc.returncode if proc.returncode is not None else 1, stdout, stderr)


def _read_ole2_chain(
    data: bytes,
    fat: list[int],
    start_sector: int,
    sector_size: int,
) -> bytes:
    chunks: list[bytes] = []
    sector = start_sector
    visited: set[int] = set()
    while 0 <= sector < len(fat) and sector not in visited:
        visited.add(sector)
        offset = (sector + 1) * sector_size
        if offset + sector_size > len(data):
            chunks.append(data[offset:])
            break
        chunks.append(data[offset : offset + sector_size])
        nxt = fat[sector]
        if nxt >= _END_OF_CHAIN or nxt == _FREE_SECT:
            break
        sector = nxt
    return b"".join(chunks)


def _decode_biff8_rk(rk_val: int) -> float:
    is_div_100 = bool(rk_val & 0x01)
    is_int = bool(rk_val & 0x02)
    if is_int:
        signed_val = struct.unpack("<i", struct.pack("<I", rk_val & 0xFFFFFFFC))[0] >> 2
        val = float(signed_val)
    else:
        raw_double = struct.pack("<II", 0, rk_val & 0xFFFFFFFC)
        val = struct.unpack("<d", raw_double)[0]
    return val / 100.0 if is_div_100 else val


def _advance_sst_chunk_if_needed(
    chunks: list[bytes],
    chunk_idx: int,
    pos: int,
) -> tuple[int, int]:
    while chunk_idx < len(chunks) and pos >= len(chunks[chunk_idx]):
        chunk_idx += 1
        pos = 0
    return chunk_idx, pos


def _read_sst_bytes(
    chunks: list[bytes],
    chunk_idx: int,
    pos: int,
    count: int,
) -> tuple[bytes, int, int]:
    out = bytearray()
    remaining = count
    while remaining > 0:
        chunk_idx, pos = _advance_sst_chunk_if_needed(chunks, chunk_idx, pos)
        if chunk_idx >= len(chunks):
            break
        chunk = chunks[chunk_idx]
        take = min(remaining, len(chunk) - pos)
        out.extend(chunk[pos : pos + take])
        pos += take
        remaining -= take
    return bytes(out), chunk_idx, pos


def _decode_biff8_sst_string(
    chunks: list[bytes],
    chunk_idx: int,
    pos: int,
) -> tuple[str, int, int]:
    hdr, chunk_idx, pos = _read_sst_bytes(chunks, chunk_idx, pos, 3)
    if len(hdr) < 3:
        return "", len(chunks), 0
    char_count = struct.unpack_from("<H", hdr, 0)[0]
    flags = hdr[2]
    is_high_byte = bool(flags & 0x01)
    has_ext = bool(flags & 0x04)
    has_rich = bool(flags & 0x08)

    rich_runs = 0
    if has_rich:
        raw_rich, chunk_idx, pos = _read_sst_bytes(chunks, chunk_idx, pos, 2)
        if len(raw_rich) == 2:
            rich_runs = struct.unpack_from("<H", raw_rich, 0)[0]
    ext_size = 0
    if has_ext:
        raw_ext, chunk_idx, pos = _read_sst_bytes(chunks, chunk_idx, pos, 4)
        if len(raw_ext) == 4:
            ext_size = struct.unpack_from("<I", raw_ext, 0)[0]

    text_parts: list[str] = []
    chars_left = char_count
    while chars_left > 0 and chunk_idx < len(chunks):
        if pos >= len(chunks[chunk_idx]):
            chunk_idx += 1
            pos = 0
            if chunk_idx >= len(chunks) or not chunks[chunk_idx]:
                break
            # BIFF8 inserts a 1-byte high-byte flag at CONTINUE boundaries mid-string.
            is_high_byte = bool(chunks[chunk_idx][0] & 0x01)
            pos = 1
        chunk = chunks[chunk_idx]
        char_width = 2 if is_high_byte else 1
        avail_chars = (len(chunk) - pos) // char_width
        if avail_chars <= 0:
            pos = len(chunk)
            continue
        take_chars = min(chars_left, avail_chars)
        byte_len = take_chars * char_width
        text_parts.append(
            chunk[pos : pos + byte_len].decode(
                "utf-16-le" if is_high_byte else "latin-1",
                errors="replace",
            )
        )
        pos += byte_len
        chars_left -= take_chars

    trailing_bytes = (rich_runs * 4) + ext_size
    if trailing_bytes > 0:
        _, chunk_idx, pos = _read_sst_bytes(chunks, chunk_idx, pos, trailing_bytes)

    return "".join(text_parts), chunk_idx, pos


def _parse_sst_strings(records: list[tuple[int, bytes]]) -> list[str]:
    sst_payloads: list[bytes] = []
    in_sst = False
    for rec_id, rec_data in records:
        if rec_id == 0x00FC:
            sst_payloads = [rec_data]
            in_sst = True
        elif rec_id == 0x003C and in_sst:
            sst_payloads.append(rec_data)
        elif in_sst:
            break

    if not sst_payloads or len(sst_payloads[0]) < 8:
        return []
    unique_count = struct.unpack_from("<I", sst_payloads[0], 4)[0]
    chunk_idx = 0
    pos = 8
    strings: list[str] = []
    for _ in range(unique_count):
        chunk_idx, pos = _advance_sst_chunk_if_needed(sst_payloads, chunk_idx, pos)
        if chunk_idx >= len(sst_payloads):
            break
        text, chunk_idx, pos = _decode_biff8_sst_string(sst_payloads, chunk_idx, pos)
        strings.append(text)
    return strings


def _extract_workbook_stream(xls_bytes: bytes) -> bytes:
    if len(xls_bytes) < 512 or not xls_bytes.startswith(_OLE2_MAGIC):
        raise ValueError("Not a valid OLE2 BIFF8 .xls binary")

    sector_shift = struct.unpack_from("<H", xls_bytes, 30)[0]
    sector_size = 1 << sector_shift
    first_dir_sector = struct.unpack_from("<I", xls_bytes, 48)[0]

    difat_sectors: list[int] = list(struct.unpack_from("<109I", xls_bytes, 76))
    fat_sectors = [sec for sec in difat_sectors if sec < _END_OF_CHAIN and sec != _FREE_SECT]

    fat: list[int] = []
    entries_per_sector = sector_size // 4
    for fat_sec in fat_sectors:
        off = (fat_sec + 1) * sector_size
        block = xls_bytes[off : off + sector_size]
        if len(block) < entries_per_sector * 4:
            continue
        fat.extend(struct.unpack_from(f"<{entries_per_sector}I", block, 0))

    dir_bytes = _read_ole2_chain(xls_bytes, fat, first_dir_sector, sector_size)
    wb_start_sector: int | None = None
    wb_size = 0
    for idx in range(0, len(dir_bytes), 128):
        entry = dir_bytes[idx : idx + 128]
        if len(entry) < 128:
            break
        name_len = struct.unpack_from("<H", entry, 64)[0]
        if name_len < 2 or name_len > 64:
            continue
        entry_name = entry[: name_len - 2].decode("utf-16-le", errors="ignore")
        if entry_name in {"Workbook", "Book"}:
            wb_start_sector = struct.unpack_from("<I", entry, 116)[0]
            wb_size = struct.unpack_from("<I", entry, 120)[0]
            break

    if wb_start_sector is None:
        raise ValueError("OLE2 container does not contain a Workbook/Book stream")

    stream = _read_ole2_chain(xls_bytes, fat, wb_start_sector, sector_size)
    return stream[:wb_size] if wb_size > 0 else stream


def parse_sc806_biff8_xls(xls_bytes: bytes) -> list[Sc806XlsRecord]:
    """Parse SC806 20-column BIFF8 .xls binary purely in Python without xlrd/pandas."""
    stream = _extract_workbook_stream(xls_bytes)
    records: list[tuple[int, bytes]] = []
    pos = 0
    while pos + 4 <= len(stream):
        rec_id, rec_len = struct.unpack_from("<HH", stream, pos)
        pos += 4
        rec_data = stream[pos : pos + rec_len]
        pos += rec_len
        records.append((rec_id, rec_data))

    sst = _parse_sst_strings(records)
    rows: dict[int, dict[int, str | float]] = {}
    in_worksheet = False
    bof_depth = 0

    for rec_id, rec_data in records:
        if rec_id == 0x0809 and len(rec_data) >= 4:
            sub_type = struct.unpack_from("<H", rec_data, 2)[0]
            bof_depth += 1
            if sub_type == 0x0010:
                in_worksheet = True
        elif rec_id == 0x000A:
            bof_depth = max(0, bof_depth - 1)
            if bof_depth == 0:
                in_worksheet = False
        elif not in_worksheet:
            continue
        elif rec_id == 0x00FD and len(rec_data) >= 10:  # LABELSST
            row, col, _xf, sst_idx = struct.unpack_from("<HHHI", rec_data, 0)
            val_str = sst[sst_idx] if 0 <= sst_idx < len(sst) else ""
            rows.setdefault(row, {})[col] = val_str
        elif rec_id == 0x0204 and len(rec_data) >= 8:  # LABEL
            row, col, _xf, str_len = struct.unpack_from("<HHHH", rec_data, 0)
            rows.setdefault(row, {})[col] = rec_data[8 : 8 + str_len].decode(
                "latin-1", errors="replace"
            )
        elif rec_id == 0x0203 and len(rec_data) >= 14:  # NUMBER
            row, col, _xf = struct.unpack_from("<HHH", rec_data, 0)
            num_val = struct.unpack_from("<d", rec_data, 6)[0]
            rows.setdefault(row, {})[col] = num_val
        elif rec_id == 0x027E and len(rec_data) >= 10:  # RK
            row, col, _xf, rk_val = struct.unpack_from("<HHHI", rec_data, 0)
            rows.setdefault(row, {})[col] = _decode_biff8_rk(rk_val)
        elif rec_id == 0x00BD and len(rec_data) >= 6:  # MULRK
            row, first_col = struct.unpack_from("<HH", rec_data, 0)
            last_col = struct.unpack_from("<H", rec_data, len(rec_data) - 2)[0]
            rk_offset = 4
            for col in range(first_col, last_col + 1):
                if rk_offset + 6 > len(rec_data) - 2:
                    break
                rk_val = struct.unpack_from("<I", rec_data, rk_offset + 2)[0]
                rows.setdefault(row, {})[col] = _decode_biff8_rk(rk_val)
                rk_offset += 6

    parsed_records: list[Sc806XlsRecord] = []
    for row_idx in sorted(rows):
        cells = rows[row_idx]
        raw_sn = cells.get(0)
        if raw_sn is None:
            continue
        try:
            serial_no = int(float(str(raw_sn).strip()))
        except ValueError:
            continue  # Skip header row
        raw_bac = cells.get(7, 0.0)
        try:
            bac_val = max(0.0, min(500.0, float(str(raw_bac).strip())))
        except ValueError:
            bac_val = 0.0

        parsed_records.append(
            Sc806XlsRecord(
                serial_no=serial_no,
                date=str(cells.get(1, "")).strip().replace("-", "/"),
                time=str(cells.get(2, "")).strip(),
                device_type=str(cells.get(3, "ABA-2380A")).strip() or "ABA-2380A",
                version=str(cells.get(4, "")).strip(),
                device_no=str(cells.get(5, "")).strip(),
                test_mode=str(cells.get(6, "Auto")).strip() or "Auto",
                value=bac_val,
                unit=str(cells.get(8, "mg/100mL")).strip() or "mg/100mL",
                image=str(cells.get(18, "")).strip(),
                finger_id=str(cells.get(19, "")).strip(),
            )
        )
    return parsed_records


def _parse_adb_devices_output(
    stdout_text: str,
    *,
    preferred_serial: str | None,
) -> tuple[EdgeHardwareDeviceState, str | None, str | None, str | None]:
    devices: list[tuple[str, str, str | None]] = []
    for line in stdout_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("List of devices"):
            continue
        parts = stripped.split()
        if len(parts) < 2:
            continue
        serial_raw, state_tok = parts[0], parts[1].lower()
        try:
            serial = validate_adb_serial(serial_raw)
        except AdbValidationError:
            continue
        model_match = _MODEL_TOKEN_RE.search(stripped)
        model = model_match.group(1) if model_match else None
        devices.append((serial, state_tok, model))

    if preferred_serial is not None:
        matched = [item for item in devices if item[0] == preferred_serial]
        if not matched:
            return (
                EdgeHardwareDeviceState.DISCONNECTED,
                preferred_serial,
                None,
                f"Pinned ADB device {preferred_serial} not connected",
            )
        serial, state_tok, model = matched[0]
    elif devices:
        ready = [item for item in devices if item[1] == "device"]
        serial, state_tok, model = ready[0] if ready else devices[0]
    else:
        return (
            EdgeHardwareDeviceState.DISCONNECTED,
            None,
            None,
            "No USB Android Breathalyzer detected via ADB",
        )

    if state_tok == "device":
        return (EdgeHardwareDeviceState.CONNECTED_READY, serial, model, "USB ADB device ready")
    if state_tok == "unauthorized":
        return (
            EdgeHardwareDeviceState.DEVICE_UNAUTHORIZED,
            serial,
            model,
            "Accept USB debugging RSA prompt on Breathalyzer screen",
        )
    return (
        EdgeHardwareDeviceState.DISCONNECTED,
        serial,
        model,
        f"ADB device state is {state_tok}",
    )


def _detect_qualcomm_storage_usb_serial() -> str | None:
    """Detect Qualcomm SC806 USB hardware when attached in Mass Storage (05c6:f000) mode."""
    usb_root = Path("/sys/bus/usb/devices")
    if not usb_root.is_dir():
        return None
    with suppress(OSError):
        for vendor_file in usb_root.glob("*/idVendor"):
            node_dir = vendor_file.parent
            vid = vendor_file.read_text(encoding="utf-8", errors="ignore").strip().lower()
            pid_file = node_dir / "idProduct"
            pid = (
                pid_file.read_text(encoding="utf-8", errors="ignore").strip().lower()
                if pid_file.is_file()
                else ""
            )
            if vid == "05c6" and pid == "f000":
                serial_file = node_dir / "serial"
                if serial_file.is_file():
                    raw_sn = serial_file.read_text(encoding="utf-8", errors="ignore").strip()
                    if raw_sn and _ADB_SERIAL_RE.fullmatch(raw_sn):
                        return raw_sn
                return "USB-05C6:F000"
    return None


def _parse_device_timestamp(date_str: str, time_str: str, clock_offset_sec: float) -> datetime:
    if date_str and time_str:
        normalized_date = date_str.replace("-", "/")
        for fmt in ("%Y/%m/%d %H:%M:%S", "%d/%m/%Y %H:%M:%S"):
            try:
                naive_ist = datetime.strptime(f"{normalized_date} {time_str}", fmt)
                adjusted = naive_ist - timedelta(seconds=clock_offset_sec)
                return adjusted.replace(tzinfo=_IST_TZ).astimezone(UTC)
            except ValueError:
                continue
    return datetime.now(UTC)


class WorkstationAdbBreathalyzerAdapter:
    """Async ADB Breathalyzer driver for Main Gate & Tech Gate workstations."""

    def __init__(
        self,
        *,
        enabled: bool,
        adb_binary: str = "adb",
        target_serial: str | None = None,
        command_timeout_sec: float = 8.0,
        runner: AdbRunnerProtocol | None = None,
    ) -> None:
        self._enabled = enabled
        self._target_serial = validate_adb_serial(target_serial) if target_serial else None
        self._timeout_sec = command_timeout_sec
        self._runner: AdbRunnerProtocol = runner or SubprocessAdbRunner(adb_binary=adb_binary)
        self._last_reading_at: datetime | None = None
        self._last_clock_offset_sec: float = 0.0
        self._last_roster_sha256: dict[str, str] = {}
        self._last_records_sha256: dict[str, str] = {}
        self._last_xls_stat_by_serial: dict[str, str] = {}
        self._cleaned_dummy_serials: set[str] = set()
        self._companion_checked_serials: set[str] = set()
        self._overlay_started_serials: set[str] = set()

    def get_last_xls_stat(self, serial: str) -> str | None:
        """Return latest observed mtime/size signature for /sdcard/user/test_record.xls."""
        return self._last_xls_stat_by_serial.get(serial)

    def invalidate_device_session_caches(self, serial: str | None = None) -> None:
        """Reset per-device roster/overlay caches on disconnect or configuration change."""
        if serial is None:
            self._last_roster_sha256.clear()
            self._last_records_sha256.clear()
            self._overlay_started_serials.clear()
            return
        self._last_roster_sha256.pop(serial, None)
        self._last_records_sha256.pop(serial, None)
        self._overlay_started_serials.discard(serial)

    def invalidate_companion_check(self, serial: str | None = None) -> None:
        """Force re-verifying companion APK installation if service invocation fails."""
        if serial is None:
            self._companion_checked_serials.clear()
            return
        self._companion_checked_serials.discard(serial)

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def probe_device_health(self) -> AdbBreathalyzerStatusResponse:
        """Probe USB ADB Breathalyzer readiness, battery, USB/AC power, and clock drift."""
        if not self._enabled:
            return AdbBreathalyzerStatusResponse(
                enabled=False,
                state=EdgeHardwareDeviceState.DISABLED_ON_THIS_WORKSTATION,
                detail="ADB Breathalyzer bridge is disabled on this workstation",
            )

        try:
            rc, stdout_b, stderr_b = await self._runner.run(
                ["devices", "-l"],
                timeout_sec=self._timeout_sec,
            )
        except AdbCommandError as exc:
            _logger.warning("adb_devices_probe_failed", **scrub_value({"detail": str(exc)}))
            return AdbBreathalyzerStatusResponse(
                enabled=True,
                state=EdgeHardwareDeviceState.DISCONNECTED,
                device_serial=self._target_serial,
                detail=str(exc),
            )

        if rc != 0:
            err_txt = stderr_b.decode("utf-8", errors="replace").strip() or f"adb exit {rc}"
            return AdbBreathalyzerStatusResponse(
                enabled=True,
                state=EdgeHardwareDeviceState.DISCONNECTED,
                device_serial=self._target_serial,
                detail=err_txt[:180],
            )

        state, serial, model, detail = _parse_adb_devices_output(
            stdout_b.decode("utf-8", errors="replace"),
            preferred_serial=self._target_serial,
        )
        if (
            state is EdgeHardwareDeviceState.DISCONNECTED
            and serial is None
            and isinstance(self._runner, SubprocessAdbRunner)
        ):
            usb_sn = _detect_qualcomm_storage_usb_serial()
            if usb_sn is not None:
                serial = usb_sn
                model = "SC806 (USB Storage Mode)"
                detail = (
                    f"USB cable detected ({usb_sn}, 05c6:f000) in Storage/Charge mode — "
                    "re-enable USB Debugging / File Transfer on BA screen"
                )
        if state is not EdgeHardwareDeviceState.CONNECTED_READY or serial is None:
            return AdbBreathalyzerStatusResponse(
                enabled=True,
                state=state,
                device_serial=serial,
                device_model=model,
                last_reading_at=self._last_reading_at,
                detail=detail,
            )

        battery_level: int | None = None
        usb_powered: bool | None = None
        ac_powered: bool | None = None
        clock_offset_sec: float | None = None

        probe_cmd = (
            "echo 'XLS_STAT:'$(stat -c '%Y_%s' /sdcard/user/test_record.xls 2>/dev/null "
            "|| echo 'NO_STAT'); "
            "dumpsys battery 2>/dev/null | grep -E 'level:|AC powered:|USB powered:'; "
            "echo 'CLK:'$(date '+%Y-%m-%d %H:%M:%S')"
        )
        try:
            rc2, probe_out, _ = await self._runner.run(
                ["-s", serial, "shell", probe_cmd],
                timeout_sec=self._timeout_sec,
            )
            if rc2 == 0:
                probe_text = probe_out.decode("utf-8", errors="replace")
                xls_match = _XLS_STAT_RE.search(probe_text)
                if xls_match:
                    self._last_xls_stat_by_serial[serial] = xls_match.group(1).strip()
                lvl_match = _BATTERY_LEVEL_RE.search(probe_text)
                if lvl_match:
                    battery_level = int(lvl_match.group(1))
                if "USB powered:" in probe_text:
                    usb_powered = "USB powered: true" in probe_text
                if "AC powered:" in probe_text:
                    ac_powered = "AC powered: true" in probe_text
                clk_match = _CLK_RE.search(probe_text)
                if clk_match:
                    dev_dt = datetime.strptime(clk_match.group(1), "%Y-%m-%d %H:%M:%S").replace(
                        tzinfo=_IST_TZ
                    )
                    now_ist = datetime.now(UTC).astimezone(_IST_TZ)
                    clock_offset_sec = round((dev_dt - now_ist).total_seconds(), 2)
                    self._last_clock_offset_sec = clock_offset_sec
        except AdbCommandError:
            pass

        return AdbBreathalyzerStatusResponse(
            enabled=True,
            state=EdgeHardwareDeviceState.CONNECTED_READY,
            device_serial=serial,
            device_model=model,
            battery_level=battery_level,
            usb_powered=usb_powered,
            ac_powered=ac_powered,
            clock_offset_sec=clock_offset_sec,
            last_reading_at=self._last_reading_at,
            detail=detail,
        )

    async def ensure_reverse_tunnel(
        self,
        serial: str,
        *,
        device_port: int = 8000,
        host_port: int = 8085,
    ) -> bool:
        """Ensure ADB reverse tunnel forwards SC806 localhost:<device_port> to edge agent."""
        if not self._enabled:
            return False
        norm_serial = validate_adb_serial(serial)
        target_spec = f"tcp:{device_port}"
        host_spec = f"tcp:{host_port}"
        try:
            rc, out_b, _ = await self._runner.run(
                ["-s", norm_serial, "reverse", "--list"],
                timeout_sec=self._timeout_sec,
            )
            if rc == 0:
                listing = out_b.decode("utf-8", errors="replace")
                if target_spec in listing and host_spec in listing:
                    return True
            rc2, _, _ = await self._runner.run(
                ["-s", norm_serial, "reverse", target_spec, host_spec],
                timeout_sec=self._timeout_sec,
            )
            return rc2 == 0
        except AdbCommandError:
            return False

    async def write_json_file_on_device(
        self,
        serial: str,
        remote_path: str,
        payload: Any,
    ) -> bool:
        """Write JSON payload to SC806 storage without shell-interpolation hazards."""
        if not self._enabled:
            return False
        norm_serial = validate_adb_serial(serial)
        encoded = base64.b64encode(
            json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        ).decode("ascii")
        cmd = (
            "mkdir -p /sdcard/user && "
            f"printf '%s' '{encoded}' | base64 -d > '{remote_path}.tmp' && "
            f"mv '{remote_path}.tmp' '{remote_path}'"
        )
        try:
            rc, _, _ = await self._runner.run(
                ["-s", norm_serial, "shell", cmd],
                timeout_sec=self._timeout_sec,
            )
            return rc == 0
        except AdbCommandError:
            return False

    async def clear_stale_session_files(
        self,
        serial: str,
        *,
        force: bool = False,
    ) -> None:
        """Remove old demo/dummy afs_active_session.json & bindings when BA initializes."""
        if not self._enabled:
            return
        norm_serial = validate_adb_serial(serial)
        if not force and norm_serial in self._cleaned_dummy_serials:
            return
        if not force:
            try:
                rc, out_b, _ = await self._runner.run(
                    ["-s", norm_serial, "exec-out", "cat", "/sdcard/user/afs_active_session.json"],
                    timeout_sec=self._timeout_sec,
                )
                if rc != 0 or not out_b.strip():
                    self._cleaned_dummy_serials.add(norm_serial)
                    return
                with suppress(ValueError, TypeError):
                    parsed = json.loads(out_b.decode("utf-8", errors="ignore"))
                    if isinstance(parsed, dict) and str(parsed.get("session_uid") or "").startswith(
                        "BS-"
                    ):
                        # Keep legitimate live selections intact across USB cable reconnects.
                        self._cleaned_dummy_serials.add(norm_serial)
                        return
            except AdbCommandError:
                return
        try:
            await self._runner.run(
                [
                    "-s",
                    norm_serial,
                    "shell",
                    "rm -f /sdcard/user/afs_active_session.json "
                    "/sdcard/user/afs_bindings.json "
                    "/sdcard/user/afs_live_capture.json",
                ],
                timeout_sec=self._timeout_sec,
            )
            self._cleaned_dummy_serials.add(norm_serial)
        except AdbCommandError:
            pass

    async def sync_roster_to_device(
        self,
        serial: str,
        *,
        roster_items: list[dict[str, Any]],
        has_armed_session: bool = False,
        armed_session: dict[str, Any] | None = None,
        gate_id: str | None = None,
        punch_direction: str = "IN",
        device_serials: list[str] | None = None,
        disconnect_grace_sec: int = 300,
        workstation_code: str | None = None,
        has_more: bool = False,
        total_count: int | None = None,
    ) -> None:
        """Ensure ADB reverse tunnel, clear stale dummy JSON, and push live FRT punches."""
        if not self._enabled:
            return
        norm_serial = validate_adb_serial(serial)
        await self.ensure_reverse_tunnel(norm_serial)
        is_armed = has_armed_session or (armed_session is not None)
        if not is_armed:
            await self.clear_stale_session_files(norm_serial, force=False)
        body: dict[str, Any] = {
            "items": roster_items,
            "gate_id": gate_id,
            "punch_direction": punch_direction,
            "device_serials": list(device_serials or []),
            "disconnect_grace_sec": max(0, min(3600, int(disconnect_grace_sec))),
            "workstation_code": workstation_code,
            "has_more": has_more,
            "total_count": total_count if total_count is not None else len(roster_items),
            "armed_session": armed_session,
        }
        digest = hashlib.sha256(
            json.dumps(body, sort_keys=True, ensure_ascii=True).encode("utf-8")
        ).hexdigest()
        if self._last_roster_sha256.get(norm_serial) == digest:
            return
        ok = await self.write_json_file_on_device(
            norm_serial,
            "/sdcard/user/afs_roster.json",
            body,
        )
        if ok:
            self._last_roster_sha256[norm_serial] = digest

    async def sync_records_to_device(
        self,
        serial: str,
        *,
        records: list[dict[str, Any]],
    ) -> bool:
        """Push latest recorded BA checks (with Name & ID) to SC806 offline cache JSON."""
        if not self._enabled:
            return False
        norm_serial = validate_adb_serial(serial)
        body: dict[str, Any] = {"items": records[:25]}
        digest = hashlib.sha256(
            json.dumps(body, sort_keys=True, ensure_ascii=True).encode("utf-8")
        ).hexdigest()
        if self._last_records_sha256.get(norm_serial) == digest:
            return False
        ok = await self.write_json_file_on_device(
            norm_serial,
            "/sdcard/user/afs_ba_records.json",
            body,
        )
        if ok:
            self._last_records_sha256[norm_serial] = digest
        return ok

    async def notify_records_updated(self, serial: str) -> None:
        """Notify floating overlay on SC806 to refresh its BA Records view."""
        if not self._enabled:
            return
        norm_serial = validate_adb_serial(serial)
        broadcast_args = [
            "am",
            "broadcast",
            "-a",
            "com.afs.breathcapsule.ACTION_RECORDS_UPDATED",
            "-p",
            "com.afs.breathcapsule",
        ]
        shell_cmd = " ".join(shlex.quote(arg) for arg in broadcast_args)
        with suppress(AdbCommandError):
            await self._runner.run(
                ["-s", norm_serial, "shell", shell_cmd],
                timeout_sec=self._timeout_sec,
            )

    async def _grant_companion_overlay_permissions(self, norm_serial: str) -> None:
        """Grant SYSTEM_ALERT_WINDOW, storage, and accessibility permissions silently over ADB."""
        perm_cmd = (
            "appops set com.afs.breathcapsule SYSTEM_ALERT_WINDOW allow 2>/dev/null || true; "
            "pm grant com.afs.breathcapsule android.permission.READ_EXTERNAL_STORAGE "
            "2>/dev/null || true; "
            "pm grant com.afs.breathcapsule android.permission.WRITE_EXTERNAL_STORAGE "
            "2>/dev/null || true; "
            "cur=$(settings get secure enabled_accessibility_services 2>/dev/null); "
            'case "$cur" in '
            "*com.afs.breathcapsule*) ;; "
            "''|null) settings put secure enabled_accessibility_services "
            f"'{_BA_ACCESSIBILITY_COMPONENT}' 2>/dev/null || true ;; "
            "*) settings put secure enabled_accessibility_services "
            f'"$cur:{_BA_ACCESSIBILITY_COMPONENT}" 2>/dev/null || true ;; '
            "esac; "
            "settings put secure accessibility_enabled 1 2>/dev/null || true; "
            "cur_usb=$(getprop sys.usb.config 2>/dev/null); "
            'case "$cur_usb" in *mtp*|*ptp*) '
            'if [ "$(settings get global adb_enabled 2>/dev/null)" = "1" ]; then '
            "svc usb setFunction none 2>/dev/null || true; "
            "fi ;; esac"
        )
        with suppress(AdbCommandError):
            await self._runner.run(
                ["-s", norm_serial, "shell", perm_cmd],
                timeout_sec=self._timeout_sec,
            )

    async def ensure_companion_apk_installed(
        self,
        serial: str,
        apk_path: Path,
        *,
        provisioned_version: int | None = None,
    ) -> bool:
        """Install or upgrade companion BA APK on first plug; skip redundant probes afterwards."""
        if not self._enabled or not await asyncio.to_thread(apk_path.is_file):
            return False
        norm_serial = validate_adb_serial(serial)
        if norm_serial in self._companion_checked_serials:
            return True
        if provisioned_version is not None and provisioned_version >= _COMPANION_APK_VERSION_CODE:
            self._companion_checked_serials.add(norm_serial)
            return True
        pm_probe_cmd = (
            "(/system/bin/pm path com.afs.breathcapsule 2>/dev/null "
            "|| pm path com.afs.breathcapsule 2>/dev/null) && "
            "(dumpsys package com.afs.breathcapsule 2>/dev/null | grep -m1 versionCode= || true)"
        )
        with suppress(AdbCommandError):
            rc, out_b, _ = await self._runner.run(
                [
                    "-s",
                    norm_serial,
                    "shell",
                    pm_probe_cmd,
                ],
                timeout_sec=self._timeout_sec,
            )
            out_txt = out_b.decode("utf-8", errors="replace")
            ver_match = _APK_VERSION_RE.search(out_txt)
            installed_ver = int(ver_match.group(1)) if ver_match else 0
            if rc == 0 and "package:" in out_txt and installed_ver >= _COMPANION_APK_VERSION_CODE:
                await self._grant_companion_overlay_permissions(norm_serial)
                self._companion_checked_serials.add(norm_serial)
                return True
            install_rc, _, err_b = await self._runner.run(
                ["-s", norm_serial, "install", "-r", "-g", str(apk_path)],
                timeout_sec=max(self._timeout_sec, 30.0),
            )
            if install_rc != 0 and "package:" in out_txt:
                await self._runner.run(
                    ["-s", norm_serial, "uninstall", "com.afs.breathcapsule"],
                    timeout_sec=max(self._timeout_sec, 15.0),
                )
                install_rc, _, err_b = await self._runner.run(
                    ["-s", norm_serial, "install", "-g", str(apk_path)],
                    timeout_sec=max(self._timeout_sec, 30.0),
                )
            if install_rc == 0:
                await self._grant_companion_overlay_permissions(norm_serial)
                self._companion_checked_serials.add(norm_serial)
                self._overlay_started_serials.discard(norm_serial)
                _logger.info(
                    "adb_ba_companion_apk_installed",
                    serial=norm_serial,
                    version_code=_COMPANION_APK_VERSION_CODE,
                )
                return True
            _logger.warning(
                "adb_ba_companion_apk_install_failed",
                serial=norm_serial,
                detail=err_b.decode("utf-8", errors="replace").strip()[:160],
            )
        return False

    async def ensure_floating_overlay_running(
        self,
        serial: str,
        *,
        gate_id: str,
        workstation_code: str,
        auto_expand: bool = False,
        refresh_over_http: bool = False,
    ) -> bool:
        """Start the floating BR overlay service on SC806 in one ADB command."""
        return await self.trigger_device_popup(
            serial,
            gate_id=gate_id,
            workstation_code=workstation_code,
            auto_open=auto_expand,
            refresh_over_http=refresh_over_http,
        )

    async def trigger_device_popup(
        self,
        serial: str,
        *,
        gate_id: str,
        workstation_code: str,
        auto_open: bool = False,
        roster_count: int = 0,
        armed_session: dict[str, Any] | None = None,
        event_note: str | None = None,
        refresh_over_http: bool = False,
        punch_direction: str | None = None,
        disconnect_grace_sec: int | None = None,
    ) -> bool:
        """Invoke or update floating overlay service inside BR via a single ADB startservice."""
        if not self._enabled:
            return False
        norm_serial = validate_adb_serial(serial)
        safe_gate = (
            gate_id.strip().upper() if _SAFE_ADB_TOKEN_RE.fullmatch(gate_id.strip()) else "G2_MAIN"
        )
        safe_wks = (
            workstation_code.strip().upper()
            if _SAFE_ADB_TOKEN_RE.fullmatch(workstation_code.strip())
            else "WKS-GATE"
        )
        svc_args: list[str] = [
            "-n",
            "com.afs.breathcapsule/.FloatingBaOverlayService",
            "-a",
            "com.afs.breathcapsule.ACTION_ROSTER_UPDATED",
            "--es",
            "gate_id",
            safe_gate,
            "--es",
            "workstation_code",
            safe_wks,
            "--ei",
            "roster_count",
            str(roster_count),
            "--ez",
            "auto_expand",
            "true" if auto_open else "false",
            "--ez",
            "armed_active",
            "true" if armed_session is not None else "false",
            "--ez",
            "refresh_over_http",
            "true" if refresh_over_http else "false",
        ]
        if armed_session is not None:
            emp_name = str(armed_session.get("employee_name") or "").strip()
            pass_code = str(
                armed_session.get("display_pass_code") or armed_session.get("employee_id") or ""
            ).strip()
            if emp_name:
                svc_args.extend(["--es", "armed_employee_name", emp_name[:80]])
            if pass_code:
                svc_args.extend(["--es", "armed_pass_code", pass_code[:40]])
        if event_note and event_note.strip():
            svc_args.extend(["--es", "event_note", event_note.strip()[:180]])
        if punch_direction and punch_direction.strip().upper() in {"IN", "OUT", "BOTH"}:
            svc_args.extend(["--es", "punch_direction", punch_direction.strip().upper()])
        if disconnect_grace_sec is not None:
            svc_args.extend(
                ["--ei", "disconnect_grace_sec", str(max(0, min(3600, int(disconnect_grace_sec))))]
            )
        arg_tail = " ".join(shlex.quote(arg) for arg in svc_args)
        svc_cmd = f"am startservice {arg_tail} 2>&1 || am start-foreground-service {arg_tail} 2>&1"
        with suppress(AdbCommandError):
            rc, out_b, err_b = await self._runner.run(
                ["-s", norm_serial, "shell", svc_cmd],
                timeout_sec=self._timeout_sec,
            )
            combined = (
                out_b.decode("utf-8", errors="replace")
                + "\n"
                + err_b.decode("utf-8", errors="replace")
            ).lower()
            if rc == 0 and "not found" not in combined and "does not exist" not in combined:
                self._overlay_started_serials.add(norm_serial)
                return True
        self._overlay_started_serials.discard(norm_serial)
        return False

    async def pull_xls_records(self, serial: str) -> list[Sc806XlsRecord]:
        """Wait for SC806 test_record.xls flush stability, then pull and parse BIFF8 XLS."""
        norm_serial = validate_adb_serial(serial)
        pull_timeout = max(self._timeout_sec, 12.0)

        # SC806 ExcelUtil rewrites ~5.2 MB XLS over ~8-10s on USB connect or History export.
        # Wait until file size >= 512 and two consecutive stats match before streaming bytes.
        prev_stat: str | None = None
        for _ in range(16):
            with suppress(AdbCommandError):
                rc_s, out_s, _ = await self._runner.run(
                    [
                        "-s",
                        norm_serial,
                        "shell",
                        "stat -c '%Y_%s' /sdcard/user/test_record.xls 2>/dev/null || echo NONE",
                    ],
                    timeout_sec=self._timeout_sec,
                )
                if rc_s == 0:
                    cur_stat = out_s.decode("utf-8", errors="replace").strip()
                    size_ok = False
                    if "_" in cur_stat:
                        with suppress(ValueError):
                            size_ok = int(cur_stat.rsplit("_", 1)[1]) >= 512
                    if size_ok and cur_stat == prev_stat:
                        break
                    prev_stat = cur_stat if size_ok else None
            await asyncio.sleep(0.7)

        last_err: str = "empty output"
        for attempt in range(4):
            rc, xls_bytes, stderr_b = await self._runner.run(
                ["-s", norm_serial, "exec-out", "cat", "/sdcard/user/test_record.xls"],
                timeout_sec=pull_timeout,
            )
            if rc == 0 and len(xls_bytes) >= 512 and xls_bytes.startswith(_OLE2_MAGIC):
                try:
                    return parse_sc806_biff8_xls(xls_bytes)
                except ValueError as exc:
                    last_err = f"Unreadable SC806 BIFF8 .xls stream: {exc}"
            else:
                last_err = stderr_b.decode("utf-8", errors="replace").strip() or (
                    "empty or mid-write XLS stream" if rc == 0 else f"adb exit {rc}"
                )
            if attempt < 3:
                await asyncio.sleep(0.9)
        raise AdbDeviceError(f"Failed to pull SC806 test_record.xls: {last_err}")

    async def capture_ba_reading(
        self,
        *,
        analyzer_serial_override: str | None = None,
        refused_test: bool = False,
    ) -> AdbBreathalyzerReading:
        """Capture and normalize the latest Breathalyzer test from the USB Android device."""
        if not self._enabled:
            raise EdgeHardwareDisabledError(
                "Local ADB Breathalyzer bridge is disabled on this workstation"
            )

        status_snapshot = await self.probe_device_health()
        if (
            status_snapshot.state is not EdgeHardwareDeviceState.CONNECTED_READY
            or status_snapshot.device_serial is None
        ):
            raise AdbDeviceError(
                status_snapshot.detail
                or f"ADB Breathalyzer unavailable ({status_snapshot.state.value})"
            )

        serial = validate_adb_serial(status_snapshot.device_serial)
        clock_offset = status_snapshot.clock_offset_sec or self._last_clock_offset_sec

        if refused_test:
            now_utc = datetime.now(UTC)
            self._last_reading_at = now_utc
            return AdbBreathalyzerReading(
                bac_mg_per_100ml=0.0,
                result=BreathalyzerResult.REFUSED_TEST,
                analyzer_serial_no=(analyzer_serial_override or f"SC806-{serial}").upper(),
                device_serial=serial,
                test_mode="Refused",
                captured_at=now_utc,
                source_kind="MANUAL_REFUSAL",
            )

        # 1. Try real-time JSON capture exported by ResultCaptureService.java
        live_reading = await self._try_read_live_json(
            serial=serial,
            clock_offset_sec=clock_offset,
            analyzer_serial_override=analyzer_serial_override,
        )
        if live_reading is not None:
            self._last_reading_at = live_reading.captured_at
            return live_reading

        # 2. Fallback to BIFF8 /sdcard/user/test_record.xls over exec-out
        records = await self.pull_xls_records(serial)

        if not records:
            raise AdbDeviceError("SC806 test_record.xls contains zero breathalyzer records")

        latest = max(records, key=lambda item: item.serial_no)
        bac_val = round(float(latest.value), 3)
        if bac_val < 0.0 or bac_val > 500.0:
            raise AdbDeviceError(f"Out-of-range BAC value reported by SC806: {bac_val}")

        result = (
            BreathalyzerResult.PASS_ZERO_BAC
            if bac_val == 0.0
            else BreathalyzerResult.FAIL_POSITIVE_BAC
        )
        captured_at = _parse_device_timestamp(latest.date, latest.time, clock_offset)
        analyzer_no = (analyzer_serial_override or latest.device_no or f"SC806-{serial}").upper()
        self._last_reading_at = captured_at
        _logger.info(
            "adb_ba_reading_captured",
            **scrub_value(
                {
                    "device_serial": serial,
                    "analyzer_serial_no": analyzer_no,
                    "bac_mg_per_100ml": bac_val,
                    "result": result.value,
                    "source_kind": "BIFF8_XLS",
                }
            ),
        )
        return AdbBreathalyzerReading(
            bac_mg_per_100ml=bac_val,
            result=result,
            analyzer_serial_no=analyzer_no,
            device_serial=serial,
            test_mode=latest.test_mode,
            captured_at=captured_at,
            source_kind="BIFF8_XLS",
        )

    async def _try_read_live_json(
        self,
        *,
        serial: str,
        clock_offset_sec: float,
        analyzer_serial_override: str | None,
    ) -> AdbBreathalyzerReading | None:
        try:
            rc, stdout_b, _ = await self._runner.run(
                ["-s", serial, "exec-out", "cat", "/sdcard/user/afs_live_capture.json"],
                timeout_sec=self._timeout_sec,
            )
        except AdbCommandError:
            return None

        if rc != 0 or not stdout_b:
            return None
        raw_text = stdout_b.decode("utf-8", errors="replace").strip()
        if not raw_text.startswith("{"):
            return None
        try:
            parsed: dict[str, Any] = json.loads(raw_text)
        except json.JSONDecodeError:
            return None
        if "value" not in parsed:
            return None

        try:
            bac_val = round(float(parsed["value"]), 3)
        except (TypeError, ValueError):
            return None
        if bac_val < 0.0 or bac_val > 500.0:
            raise AdbDeviceError(f"Out-of-range live BAC reading from SC806: {bac_val}")

        result = (
            BreathalyzerResult.PASS_ZERO_BAC
            if bac_val == 0.0
            else BreathalyzerResult.FAIL_POSITIVE_BAC
        )
        captured_at = _parse_device_timestamp(
            str(parsed.get("date") or ""),
            str(parsed.get("time") or ""),
            clock_offset_sec,
        )
        raw_dev_no = str(parsed.get("device_no") or "").strip()
        analyzer_no = (analyzer_serial_override or raw_dev_no or f"SC806-{serial}").upper()
        test_mode = str(parsed.get("test_mode") or "Auto").strip() or "Auto"
        return AdbBreathalyzerReading(
            bac_mg_per_100ml=bac_val,
            result=result,
            analyzer_serial_no=analyzer_no,
            device_serial=serial,
            test_mode=test_mode,
            captured_at=captured_at,
            source_kind="LIVE_JSON",
        )

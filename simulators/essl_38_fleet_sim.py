"""Stateful eSSL Earth Face Pro ADMS wire-protocol and 38-terminal fleet simulator."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import re
from collections import deque
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from shared_contracts.enums import DeviceDockState, DeviceOperationalMode
from shared_contracts.schemas import DeviceRegistrySpec
from simulators.station_topology import build_afs_sulur_38_topology

ADMS_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_ADMS_CMD_ID = 2_147_483_647
ALLOWED_ADMS_TABLES = frozenset(
    {
        "user",
        "USERINFO",
        "timezone",
        "userauthorize",
        "biodata",
        "biophoto",
        "BIODATA",
        "BIOPHOTO",
        "FINGERTMP",
        "FP",
        "USERPIC",
    }
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_EMBEDDED_KV_RE = re.compile(r"\s+\S+=")
_ADMS_WEEKDAY_FIELD_MAP: dict[str, int] = {
    "MonTime1": 0,
    "TueTime1": 1,
    "WedTime1": 2,
    "ThuTime1": 3,
    "FriTime1": 4,
    "SatTime1": 5,
    "SunTime1": 6,
}


def _parse_strict_int(raw: str) -> int | None:
    """Parse signed base-10 integer string strictly, returning None if invalid."""
    stripped = raw.strip()
    if not stripped:
        return None
    digits = stripped[1:] if stripped.startswith(("+", "-")) else stripped
    if not digits.isdigit():
        return None
    return int(stripped)


def _parse_adms_date(raw: str | None) -> date | None:
    """Parse YYYYMMDD or YYYY-MM-DD validity dates; treat 0/empty as unbounded."""
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned == "0":
        return None
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Invalid ADMS date format: {raw!r}")


def _time_in_adms_span(scan_ist: datetime, encoded_span: int) -> bool:
    """Evaluate whether IST timestamp falls inside an eSSL ((start<<16)|end) slot."""
    if encoded_span <= 0:
        return False
    start_hhmm = (encoded_span >> 16) & 0xFFFF
    end_hhmm = encoded_span & 0xFFFF
    scan_hhmm = scan_ist.hour * 100 + scan_ist.minute
    if start_hhmm <= end_hhmm:
        return start_hhmm <= scan_hhmm <= end_hhmm
    return scan_hhmm >= start_hhmm or scan_hhmm <= end_hhmm


def _extract_leading_cmd_id(prefix_bytes: bytes) -> int:
    """Best-effort extraction of positive C:<id>: prefix for overflow ACKs."""
    prefix = prefix_bytes.decode("ascii", errors="ignore")
    if not prefix.startswith("C:"):
        return 0
    parts = prefix.split(":", 2)
    if len(parts) < 2:
        return 0
    parsed = _parse_strict_int(parts[1])
    if parsed is None or parsed < 1 or parsed > MAX_ADMS_CMD_ID:
        return 0
    return parsed


def _parse_tab_kv_fields(raw_fields: list[str]) -> dict[str, str] | None:
    """Parse strict tab-separated Key=Value pairs; return None on malformed syntax."""
    parsed: dict[str, str] = {}
    for item in raw_fields:
        if not item:
            return None
        key, sep, val = item.partition("=")
        if not sep or not key or any(ch.isspace() for ch in key):
            return None
        if _EMBEDDED_KV_RE.search(val):
            return None
        parsed[key] = val
    return parsed


class SimulatedEarthFaceTerminal:
    """Stateful eSSL Earth Face Pro firmware & ADMS HTTP push/pull terminal simulator."""

    def __init__(
        self,
        spec: DeviceRegistrySpec,
        client: httpx.AsyncClient,
        *,
        ip_address: str = "10.43.10.1",
        network_online: bool = True,
        dock_state: DeviceDockState | None = None,
        duplicate_punch_interval_min: int = 1,
        pushver: str = "3.1.2",
        use_aspx: bool = False,
        device_type: str | None = None,
    ) -> None:
        self.spec = spec
        self.client = client
        self.serial_number = spec.serial_number
        self.mac_address = spec.mac_address
        self.gate_id = spec.gate_id
        self.lane_type = spec.lane_type
        self.operational_mode = spec.operational_mode

        self.ip_address = str(ipaddress.ip_address(ip_address.strip()))
        self.network_online = network_online
        self.dock_state = dock_state or (
            DeviceDockState.OFFLINE_ROAMING
            if spec.operational_mode is DeviceOperationalMode.HANDHELD_ROAMING
            else DeviceDockState.OUTDOOR_MOUNTED
        )
        self.duplicate_punch_interval_min = duplicate_punch_interval_min
        self.pushver = pushver
        self.use_aspx = use_aspx
        self.device_type = device_type

        self.users: dict[int, dict[str, Any]] = {}
        self.timezones: dict[int, dict[int, int]] = {}
        self.authorizations: dict[int, set[int]] = {}
        self.bio_templates: dict[tuple[int, int], bytes] = {}
        self.offline_punch_buffer: deque[str] = deque(maxlen=300_000)
        self.last_scan_by_pin: dict[int, datetime] = {}
        self.handshake_options: dict[str, str] = {}
        self.ack_history: list[dict[str, Any]] = []
        self._stamp_seq = 1

    def _request_headers(self) -> dict[str, str]:
        headers = {
            "X-Forwarded-For": self.ip_address,
            "X-Terminal-IP": self.ip_address,
            "X-Terminal-Serial": self.serial_number,
        }
        if self.mac_address is not None:
            headers["X-Terminal-MAC"] = self.mac_address
        return headers

    def _next_stamp(self) -> str:
        stamp = str(self._stamp_seq)
        self._stamp_seq += 1
        return stamp

    def _route(self, name: str) -> str:
        suffix = ".aspx" if self.use_aspx else ""
        return f"/iclock/{name}{suffix}"

    async def _push_cdata(self, table: str, body: str) -> httpx.Response:
        resp = await self.client.post(
            self._route("cdata"),
            params={"SN": self.serial_number, "table": table, "Stamp": self._next_stamp()},
            content=body,
            headers=self._request_headers(),
        )
        resp.raise_for_status()
        return resp

    async def _post_device_ack(
        self,
        *,
        cmd_id: int | str,
        return_code: int,
        cmd_name: str,
    ) -> None:
        ack_payload = f"ID={cmd_id}&Return={return_code}&CMD={cmd_name}"
        resp = await self.client.post(
            self._route("devicecmd"),
            params={"SN": self.serial_number},
            content=ack_payload,
            headers=self._request_headers(),
        )
        resp.raise_for_status()
        self.ack_history.append(
            {
                "cmd_id": cmd_id,
                "return_code": return_code,
                "cmd": cmd_name,
            }
        )

    async def ping(self) -> httpx.Response:
        """Send keepalive GET /iclock/ping(.aspx) request."""
        resp = await self.client.get(
            self._route("ping"),
            params={"SN": self.serial_number},
            headers=self._request_headers(),
        )
        resp.raise_for_status()
        return resp

    async def handshake(self) -> dict[str, str]:
        """Perform GET /iclock/cdata(.aspx) handshake and apply server-pushed options."""
        params: dict[str, str] = {
            "SN": self.serial_number,
            "options": "all",
            "pushver": self.pushver,
            "language": "69",
        }
        if self.device_type is not None:
            params["DeviceType"] = self.device_type
        resp = await self.client.get(
            self._route("cdata"),
            params=params,
            headers=self._request_headers(),
        )
        resp.raise_for_status()
        options: dict[str, str] = {}
        for line in resp.text.splitlines():
            key, sep, val = line.partition("=")
            if sep:
                options[key.strip()] = val.strip()
        self.handshake_options = options
        if "DuplicatePunchInterval" in options:
            parsed_dup = _parse_strict_int(options["DuplicatePunchInterval"])
            if parsed_dup is not None and parsed_dup >= 0:
                self.duplicate_punch_interval_min = parsed_dup
        return options

    def dock_in_gumti(self, indoor_ip: str) -> None:
        """Swap indoor Gumti Ethernet IP while preserving immutable serial and MAC."""
        self.ip_address = str(ipaddress.ip_address(indoor_ip.strip()))
        self.dock_state = DeviceDockState.GUMTI_DOCKED_SYNC

    def _is_pin_authorized_for_time(self, pin: int, scan_ist: datetime) -> bool:
        user = self.users.get(pin)
        if user is None:
            return False

        scan_date = scan_ist.date()
        start_date: date | None = user.get("start_date")
        end_date: date | None = user.get("end_date")
        if start_date is not None and scan_date < start_date:
            return False
        if end_date is not None and scan_date > end_date:
            return False

        if pin not in self.authorizations:
            return True

        allowed_tz_ids = self.authorizations[pin]
        for tz_id in allowed_tz_ids:
            tz_windows = self.timezones.get(tz_id)
            if tz_windows is None:
                continue
            encoded_span = tz_windows.get(scan_ist.weekday(), 0)
            if _time_in_adms_span(scan_ist, encoded_span):
                return True
        return False

    async def simulate_scan(
        self,
        pin: int,
        verify_mode: int,
        scan_time: datetime,
        *,
        force_push_duplicate: bool = False,
    ) -> str:
        """Evaluate terminal validity, timezone, and duplicate rules; push or buffer ATTLOG."""
        scan_ist = (
            scan_time.replace(tzinfo=_IST_TZ)
            if scan_time.tzinfo is None
            else scan_time.astimezone(_IST_TZ)
        )
        if not self._is_pin_authorized_for_time(pin, scan_ist):
            return "RED_UNAUTHORIZED"

        dup_window_sec = self.duplicate_punch_interval_min * 60
        last_scan = self.last_scan_by_pin.get(pin)
        is_duplicate = (
            last_scan is not None and 0 <= (scan_ist - last_scan).total_seconds() < dup_window_sec
        )
        if is_duplicate and not force_push_duplicate:
            return "YELLOW_DUPLICATE_LOCAL"

        if not is_duplicate:
            self.last_scan_by_pin[pin] = scan_ist

        attlog_line = f"{pin}\t{scan_ist:%Y-%m-%d %H:%M:%S}\t0\t{verify_mode}\t0\t0\t0\t0\t0\t0"
        if self.network_online:
            await self._push_cdata("ATTLOG", attlog_line)
        else:
            self.offline_punch_buffer.append(attlog_line)

        return "YELLOW_DUPLICATE_LOCAL" if is_duplicate else "GREEN_ACCEPTED"

    def _apply_data_command(
        self,
        op: str,
        table: str,
        fields: dict[str, str],
    ) -> int:
        if table in {"user", "USERINFO"}:
            pin_raw = fields["Pin"] if "Pin" in fields else fields.get("PIN", "")
            pin = _parse_strict_int(pin_raw)
            if pin is None or pin <= 0:
                return -1
            if op == "DELETE":
                self.users.pop(pin, None)
                self.authorizations.pop(pin, None)
                for key in [k for k in self.bio_templates if k[0] == pin]:
                    del self.bio_templates[key]
                return 0
            start_raw = (
                fields.get("StartDatetime")
                if "StartDatetime" in fields
                else fields.get("StartTime")
            )
            end_raw = (
                fields.get("EndDatetime") if "EndDatetime" in fields else fields.get("EndTime")
            )
            try:
                start_date = _parse_adms_date(start_raw)
                end_date = _parse_adms_date(end_raw)
            except ValueError:
                return -1
            self.users[pin] = {
                "name": fields.get("Name", ""),
                "start_date": start_date,
                "end_date": end_date,
                "group": fields.get("Grp", "1"),
                "card": fields.get("Card", ""),
                "pri": fields.get("Pri", "0"),
                "tz": fields.get("TZ", ""),
            }
            return 0

        if table == "timezone":
            if self.device_type == "att":
                return -1004
            tz_id = _parse_strict_int(fields.get("TimezoneId", ""))
            if tz_id is None or tz_id < 1 or tz_id > 50:
                return -1
            if op == "DELETE":
                self.timezones.pop(tz_id, None)
                return 0
            weekday_windows: dict[int, int] = {day: 0 for day in range(7)}
            for field_name, py_day in _ADMS_WEEKDAY_FIELD_MAP.items():
                if field_name in fields:
                    encoded = _parse_strict_int(fields[field_name])
                    if encoded is None or encoded < 0:
                        return -1
                    weekday_windows[py_day] = encoded
            self.timezones[tz_id] = weekday_windows
            return 0

        if table == "userauthorize":
            pin = _parse_strict_int(fields.get("Pin", ""))
            if pin is None or pin <= 0:
                return -1
            if op == "DELETE":
                if "AuthorizeTimezoneId" in fields:
                    tz_id = _parse_strict_int(fields["AuthorizeTimezoneId"])
                    if tz_id is None:
                        return -1
                    self.authorizations.setdefault(pin, set()).discard(tz_id)
                else:
                    self.authorizations[pin] = set()
                return 0
            tz_id = _parse_strict_int(fields.get("AuthorizeTimezoneId", ""))
            if tz_id is None or tz_id < 1:
                return -1
            self.authorizations.setdefault(pin, set()).add(tz_id)
            return 0

        # biodata / biophoto / fp / userpic
        pin = _parse_strict_int(fields.get("Pin") or fields.get("PIN") or "")
        if pin is None or pin <= 0:
            return -1
        bio_type: int | None
        if table in {"FP", "FINGERTMP"}:
            bio_type = 1
        elif table == "USERPIC":
            bio_type = 0
        else:
            bio_type = _parse_strict_int(fields.get("Type") or fields.get("TYPE") or "9")
        if bio_type is None or bio_type < 0:
            return -1
        if op == "DELETE":
            self.bio_templates.pop((pin, bio_type), None)
            return 0
        raw_blob = (fields.get("Tmp") or fields.get("TMP") or fields.get("Content") or "").encode(
            "utf-8"
        )
        self.bio_templates[(pin, bio_type)] = raw_blob
        return 0

    async def _execute_enroll_bio(self, fields: dict[str, str]) -> int:
        pin = _parse_strict_int(fields.get("PIN", ""))
        bio_type = _parse_strict_int(fields.get("TYPE", ""))
        bio_no = _parse_strict_int(fields.get("NO", "0"))
        if pin is None or pin <= 0 or bio_type is None or bio_type < 0 or bio_no is None:
            return -1

        digest_seed = f"{self.serial_number}:{pin}:{bio_type}:{bio_no}".encode()
        template_bytes = hashlib.sha256(digest_seed).digest() * 4
        photo_bytes = hashlib.sha512(digest_seed).digest() * 4
        self.bio_templates[(pin, bio_type)] = template_bytes

        if self.network_online:
            b64_template = base64.b64encode(template_bytes).decode("ascii")
            b64_photo = base64.b64encode(photo_bytes).decode("ascii")
            biodata_line = (
                f"BIODATA Pin={pin}\tNo={bio_no}\tIndex=0\tValid=1\tDuress=0\t"
                f"Type={bio_type}\tMajorVer=5\tMinorVer=8\tFormat=0\tTmp={b64_template}"
            )
            biophoto_line = (
                f"BIOPHOTO PIN={pin}\tType={bio_type}\tSize={len(photo_bytes)}\t"
                f"Content={b64_photo}\tFormat=0\tUrl=0"
            )
            await self._push_cdata("BIODATA", biodata_line)
            await self._push_cdata("BIOPHOTO", biophoto_line)
        return 0

    async def _execute_command_line(self, raw_line: str) -> dict[str, Any]:
        if not raw_line.startswith("C:"):
            await self._post_device_ack(cmd_id=0, return_code=-2, cmd_name="UNKNOWN")
            return {"cmd_id": 0, "return_code": -2, "cmd": "UNKNOWN"}

        parts = raw_line.split(":", 2)
        if len(parts) < 3:
            await self._post_device_ack(cmd_id=0, return_code=-2, cmd_name="UNKNOWN")
            return {"cmd_id": 0, "return_code": -2, "cmd": "UNKNOWN"}

        raw_id, cmd_body = parts[1], parts[2]
        if not raw_id.isdigit():
            await self._post_device_ack(cmd_id=raw_id, return_code=-2, cmd_name="UNKNOWN")
            return {"cmd_id": raw_id, "return_code": -2, "cmd": "UNKNOWN"}

        cmd_id = int(raw_id)
        if cmd_id < 1 or cmd_id > MAX_ADMS_CMD_ID:
            await self._post_device_ack(cmd_id=cmd_id, return_code=-2, cmd_name="UNKNOWN")
            return {"cmd_id": cmd_id, "return_code": -2, "cmd": "UNKNOWN"}

        segments = cmd_body.split("\t")
        header_tokens = segments[0].split(None, 3)
        if not header_tokens:
            await self._post_device_ack(cmd_id=cmd_id, return_code=-1, cmd_name="UNKNOWN")
            return {"cmd_id": cmd_id, "return_code": -1, "cmd": "UNKNOWN"}

        verb = header_tokens[0]
        if verb == "INFO" and len(header_tokens) == 1 and len(segments) == 1:
            await self._post_device_ack(cmd_id=cmd_id, return_code=0, cmd_name="INFO")
            return {"cmd_id": cmd_id, "return_code": 0, "cmd": "INFO"}

        if verb == "DATA":
            has_inline_userinfo_field = (
                len(header_tokens) == 4
                and header_tokens[2] == "USERINFO"
                and "=" in header_tokens[3]
            )
            if (
                len(header_tokens) not in {3, 4}
                or (len(header_tokens) == 4 and not has_inline_userinfo_field)
                or header_tokens[1] not in {"UPDATE", "DELETE"}
                or header_tokens[2] not in ALLOWED_ADMS_TABLES
            ):
                await self._post_device_ack(cmd_id=cmd_id, return_code=-1, cmd_name="DATA")
                return {"cmd_id": cmd_id, "return_code": -1, "cmd": "DATA"}

            raw_fields = (
                [header_tokens[3], *segments[1:]] if has_inline_userinfo_field else segments[1:]
            )
            if not raw_fields:
                await self._post_device_ack(cmd_id=cmd_id, return_code=-1, cmd_name="DATA")
                return {"cmd_id": cmd_id, "return_code": -1, "cmd": "DATA"}

            fields = _parse_tab_kv_fields(raw_fields)
            if fields is None:
                await self._post_device_ack(cmd_id=cmd_id, return_code=-1, cmd_name="DATA")
                return {"cmd_id": cmd_id, "return_code": -1, "cmd": "DATA"}

            ret = self._apply_data_command(header_tokens[1], header_tokens[2], fields)
            await self._post_device_ack(cmd_id=cmd_id, return_code=ret, cmd_name="DATA")
            return {"cmd_id": cmd_id, "return_code": ret, "cmd": "DATA"}

        if verb == "ENROLL_BIO" and len(header_tokens) == 1 and len(segments) >= 2:
            fields = _parse_tab_kv_fields(segments[1:])
            if fields is None:
                await self._post_device_ack(cmd_id=cmd_id, return_code=-1, cmd_name="ENROLL_BIO")
                return {"cmd_id": cmd_id, "return_code": -1, "cmd": "ENROLL_BIO"}
            ret = await self._execute_enroll_bio(fields)
            await self._post_device_ack(cmd_id=cmd_id, return_code=ret, cmd_name="ENROLL_BIO")
            return {"cmd_id": cmd_id, "return_code": ret, "cmd": "ENROLL_BIO"}

        if verb == "CANCEL_ENROLL" and len(header_tokens) == 1:
            await self._post_device_ack(cmd_id=cmd_id, return_code=0, cmd_name="CANCEL_ENROLL")
            return {"cmd_id": cmd_id, "return_code": 0, "cmd": "CANCEL_ENROLL"}

        if (
            verb == "SET"
            and len(header_tokens) >= 2
            and header_tokens[1].upper() in {"OPTION", "OPTIONS"}
        ):
            await self._post_device_ack(cmd_id=cmd_id, return_code=0, cmd_name="SET_OPTION")
            return {"cmd_id": cmd_id, "return_code": 0, "cmd": "SET_OPTION"}

        if verb == "CLEAR" and len(header_tokens) == 2 and header_tokens[1].upper() == "LOG":
            await self._post_device_ack(cmd_id=cmd_id, return_code=0, cmd_name="CLEAR_LOG")
            return {"cmd_id": cmd_id, "return_code": 0, "cmd": "CLEAR_LOG"}

        await self._post_device_ack(cmd_id=cmd_id, return_code=-1, cmd_name=verb)
        return {"cmd_id": cmd_id, "return_code": -1, "cmd": verb}

    async def poll_commands_once(self) -> list[dict[str, Any]]:
        """Poll GET /iclock/getrequest(.aspx) once, enforce 4MB ceiling, and execute commands."""
        resp = await self.client.get(
            self._route("getrequest"),
            params={"SN": self.serial_number},
            headers=self._request_headers(),
        )
        resp.raise_for_status()

        if len(resp.content) > ADMS_MAX_RESPONSE_BYTES:
            cmd_id = _extract_leading_cmd_id(resp.content[:128])
            await self._post_device_ack(cmd_id=cmd_id, return_code=-15106, cmd_name="OVERFLOW")
            return [{"cmd_id": cmd_id, "return_code": -15106, "cmd": "OVERFLOW"}]

        body = resp.text.strip()
        if not body or body == "OK":
            return []

        results: list[dict[str, Any]] = []
        for line in resp.text.splitlines():
            if not line.strip():
                continue
            results.append(await self._execute_command_line(line))
        return results

    async def reconnect_and_sync(self, batch_size: int = 100) -> dict[str, Any]:
        """Bring terminal online, flush buffered offline punches in order, and pull commands."""
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        self.network_online = True
        handshake_opts = await self.handshake()

        flushed_punches = 0
        while self.offline_punch_buffer:
            chunk = [
                self.offline_punch_buffer[idx]
                for idx in range(min(batch_size, len(self.offline_punch_buffer)))
            ]
            await self._push_cdata("ATTLOG", "\n".join(chunk))
            for _ in range(len(chunk)):
                self.offline_punch_buffer.popleft()
            flushed_punches += len(chunk)

        executed_commands: list[dict[str, Any]] = []
        for _ in range(100):
            batch_results = await self.poll_commands_once()
            if not batch_results:
                break
            executed_commands.extend(batch_results)
            if any(item["return_code"] == -15106 for item in batch_results):
                break

        return {
            "handshake": handshake_opts,
            "flushed_punches": flushed_punches,
            "executed_commands": executed_commands,
        }


class ESSLFleetSimulator:
    """Fleet coordinator managing all 38 simulated AFS Sulur Earth Face Pro terminals."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        specs: Sequence[DeviceRegistrySpec] | None = None,
        *,
        base_ip_prefix: str = "10.43.10",
    ) -> None:
        resolved_specs = list(specs) if specs is not None else build_afs_sulur_38_topology()
        self.client = client
        self.terminals: dict[str, SimulatedEarthFaceTerminal] = {
            spec.serial_number: SimulatedEarthFaceTerminal(
                spec=spec,
                client=client,
                ip_address=f"{base_ip_prefix}.{idx}",
                network_online=True,
            )
            for idx, spec in enumerate(resolved_specs, start=1)
        }

    def get_terminal(self, serial_number: str) -> SimulatedEarthFaceTerminal:
        """Look up a simulated terminal by normalized serial number."""
        normalized = serial_number.strip().upper()
        if normalized not in self.terminals:
            raise KeyError(f"Unknown terminal serial_number: {normalized}")
        return self.terminals[normalized]

    def by_gate(self, gate_id: str) -> list[SimulatedEarthFaceTerminal]:
        """Return all terminals assigned to the specified gate_id."""
        target = gate_id.strip()
        return [term for term in self.terminals.values() if term.gate_id == target]

    async def handshake_all(self) -> dict[str, dict[str, str]]:
        """Run ADMS handshake across all currently online terminals."""
        results: dict[str, dict[str, str]] = {}
        for serial, terminal in self.terminals.items():
            if terminal.network_online:
                results[serial] = await terminal.handshake()
        return results

    async def poll_all_commands(self) -> dict[str, list[dict[str, Any]]]:
        """Poll getrequest across all currently online terminals."""
        results: dict[str, list[dict[str, Any]]] = {}
        for serial, terminal in self.terminals.items():
            if terminal.network_online:
                results[serial] = await terminal.poll_commands_once()
        return results

    async def reconnect_all(self, batch_size: int = 100) -> dict[str, dict[str, Any]]:
        """Reconnect and sync all terminals in the simulated fleet."""
        results: dict[str, dict[str, Any]] = {}
        for serial, terminal in self.terminals.items():
            results[serial] = await terminal.reconnect_and_sync(batch_size=batch_size)
        return results

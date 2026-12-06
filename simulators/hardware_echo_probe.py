"""Bench ADMS packet sniffer & two-way command injector for eSSL Earth Face Pro testing.

Run standalone:
    python -m simulators.hardware_echo_probe --port 8080 --out ./probe_captures.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from collections import defaultdict, deque
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar, Literal
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, model_validator

from core_server.logging_guard import scrub_sensitive_identifiers

_IST_TZ = ZoneInfo("Asia/Kolkata")
_SAFE_SN_RE = re.compile(r"[^A-Za-z0-9_-]")
_MAX_CMD_ID = 2_147_483_647
_MAX_POLL_COMMANDS = 5
_TRANS_FLAG_VALUE = (
    "TransData\tAttLog\tOpLog\tAttPhoto\tEnrollUser\tChgUser\t"
    "EnrollFP\tChgFP\tFPImag\tFACE\tUserPic\tBioPhoto"
)

ProbeCommandPreset = Literal[
    "info",
    "sync_test_user",
    "set_timezone_1",
    "authorize_pin_tz1",
    "enroll_face_100001",
    "delete_user_100001",
]

_PRESET_PAYLOADS: dict[ProbeCommandPreset, tuple[str, ...]] = {
    "info": ("INFO",),
    "sync_test_user": (
        "DATA UPDATE user\tPin=100001\tName=WG CDR TEST\tPri=0\tVerify=0\tGrp=1\t"
        "StartTime=20260101\tEndTime=20291231",
    ),
    "set_timezone_1": (
        "DATA UPDATE timezone\tTimezoneId=1\tSunTime1=0\tMonTime1=52430550\t"
        "TueTime1=52430550\tWedTime1=52430550\tThuTime1=52430550\t"
        "FriTime1=52430550\tSatTime1=52430550",
    ),
    "authorize_pin_tz1": (
        "DATA DELETE userauthorize\tPin=100001",
        "DATA UPDATE userauthorize\tPin=100001\tAuthorizeTimezoneId=1\tAuthorizeDoorId=1",
    ),
    "enroll_face_100001": ("ENROLL_BIO\tTYPE=9\tNO=0\tPIN=100001\tRETRY=3\tOVERWRITE=1\tMODE=1",),
    "delete_user_100001": ("DATA DELETE user\tPin=100001",),
}


class ProbeCommandRequest(BaseModel):
    """Bench request body for queueing either a raw ADMS payload or a named preset."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")

    raw_payload: str | None = None
    preset: ProbeCommandPreset | None = None

    @model_validator(mode="after")
    def _validate_command_choice(self) -> ProbeCommandRequest:
        has_raw = self.raw_payload is not None
        has_preset = self.preset is not None
        if has_raw == has_preset:
            raise ValueError("Provide exactly one of 'raw_payload' or 'preset'")
        if self.raw_payload is not None and not self.raw_payload.strip():
            raise ValueError("raw_payload must not be blank")
        return self


def _sanitize_serial(raw_sn: str | None) -> str:
    """Sanitize query serial number before echoing into ADMS plain-text responses."""
    if not raw_sn:
        return "UNKNOWN"
    cleaned = _SAFE_SN_RE.sub("", raw_sn.strip())
    return cleaned or "UNKNOWN"


def _is_int_string(value: str) -> bool:
    """Return True when value parses cleanly as a signed base-10 integer."""
    stripped = value.strip()
    if stripped.startswith(("+", "-")):
        return stripped[1:].isdigit()
    return stripped.isdigit()


def _coerce_int_or_str(value: str) -> int | str:
    """Parse integer strings while preserving non-numeric strings verbatim."""
    stripped = value.strip()
    if _is_int_string(stripped):
        return int(stripped)
    return stripped


def _extract_attlog_verify_mode(line: str) -> int | None:
    """Extract integer verify_mode from an ADMS ATTLOG row."""
    parts = line.split("\t")
    if len(parts) >= 4 and _is_int_string(parts[3]):
        return int(parts[3].strip())
    for field in parts:
        key, sep, val = field.partition("=")
        if sep and key.strip().lower() == "verify" and _is_int_string(val):
            return int(val.strip())
    return None


def _parse_ack_line(line: str) -> dict[str, Any] | None:
    """Parse an ADMS devicecmd ACK line into ID, Return, and CMD, skipping metadata lines."""
    parsed: dict[str, str] = {}
    if "&" in line:
        for key, val in parse_qsl(line, keep_blank_values=True):
            parsed[key.strip()] = val.strip()
    else:
        for token in line.split("\t"):
            key, sep, val = token.partition("=")
            if sep:
                parsed[key.strip()] = val.strip()
    if "ID" not in parsed or "Return" not in parsed:
        return None
    return {
        "ID": _coerce_int_or_str(parsed["ID"]),
        "Return": _coerce_int_or_str(parsed["Return"]),
        "CMD": parsed.get("CMD", ""),
    }


def _append_jsonl_line(output_path: Path, line: str) -> None:
    """Append a single JSONL line synchronously in a worker thread."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("a", encoding="utf-8") as handle:
        handle.write(f"{line}\n")


class EchoProbeState:
    """Holds JSONL capture writer lock, per-SN command queues, and live summary metrics."""

    def __init__(self, output_path: Path) -> None:
        self.output_path = output_path
        self._write_lock = asyncio.Lock()
        self._next_cmd_id = 1
        self._command_queues: dict[str, deque[str]] = defaultdict(deque)
        self._serial_numbers: set[str] = set()
        self._pushver_values: set[str] = set()
        self._table_counts: dict[str, int] = defaultdict(int)
        self._verify_modes: set[int] = set()
        self._command_acks: list[dict[str, Any]] = []

    def _allocate_cmd_id(self) -> int:
        cmd_id = self._next_cmd_id
        self._next_cmd_id = 1 if cmd_id >= _MAX_CMD_ID else cmd_id + 1
        return cmd_id

    def enqueue_command(self, serial_number: str, command: str) -> None:
        """Queue a raw pre-formatted ADMS command (e.g. 'C:1001:INFO') for getrequest."""
        sn = _sanitize_serial(serial_number)
        self._command_queues[sn].append(command)

    def enqueue_payload(self, serial_number: str, payload: str) -> tuple[int, str]:
        """Assign an auto-incrementing 32-bit cmd_id and queue C:{cmd_id}:{payload}."""
        sn = _sanitize_serial(serial_number)
        cmd_id = self._allocate_cmd_id()
        command = f"C:{cmd_id}:{payload.strip('\r\n')}"
        self._command_queues[sn].append(command)
        return (cmd_id, command)

    def enqueue_preset(
        self,
        serial_number: str,
        preset: ProbeCommandPreset,
    ) -> list[tuple[int, str]]:
        """Expand a named bench preset into one or more sequential queued ADMS commands."""
        return [
            self.enqueue_payload(serial_number, payload) for payload in _PRESET_PAYLOADS[preset]
        ]

    def pop_command(self, serial_number: str) -> str | None:
        """Pop the next pending command for the given terminal serial number."""
        sn = _sanitize_serial(serial_number)
        queue = self._command_queues.get(sn)
        if not queue:
            return None
        return queue.popleft()

    def pop_commands(self, serial_number: str, max_items: int = _MAX_POLL_COMMANDS) -> list[str]:
        """Pop up to max_items FIFO commands for the given terminal serial number."""
        sn = _sanitize_serial(serial_number)
        queue = self._command_queues.get(sn)
        if not queue:
            return []
        batch: list[str] = []
        while queue and len(batch) < max_items:
            batch.append(queue.popleft())
        return batch

    def _observe_connection(self, serial_number: str, scrubbed_query: dict[str, Any]) -> None:
        raw_sn = scrubbed_query.get("SN")
        if isinstance(raw_sn, str) and raw_sn.strip():
            self._serial_numbers.add(serial_number)
        pushver = scrubbed_query.get("pushver")
        if isinstance(pushver, str) and pushver.strip():
            self._pushver_values.add(pushver.strip())

    def _observe_cdata_push(
        self,
        table_name: Any,
        scrubbed_body: str,
        line_count: int,
    ) -> None:
        normalized_table = (
            table_name.strip().upper() if isinstance(table_name, str) and table_name.strip() else ""
        )
        table_key = normalized_table or "UNKNOWN"
        self._table_counts[table_key] += line_count
        if table_key == "ATTLOG":
            for line in scrubbed_body.splitlines():
                if not line.strip():
                    continue
                verify_mode = _extract_attlog_verify_mode(line)
                if verify_mode is not None:
                    self._verify_modes.add(verify_mode)

    def _observe_device_acks(self, serial_number: str, scrubbed_body: str) -> None:
        for line in scrubbed_body.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            parsed_ack = _parse_ack_line(stripped)
            if parsed_ack is None:
                continue
            ack_entry = {
                "serial_number": serial_number,
                **parsed_ack,
            }
            scrubbed_ack = dict(scrub_sensitive_identifiers(None, "info", ack_entry))
            self._command_acks.append(scrubbed_ack)

    def build_summary(self) -> dict[str, Any]:
        """Return DPDP-scrubbed diagnostics across connected devices, tables, and ACKs."""
        summary: dict[str, Any] = {
            "serial_numbers": sorted(self._serial_numbers),
            "pushver_values": sorted(self._pushver_values),
            "table_counts": dict(sorted(self._table_counts.items())),
            "verify_modes": sorted(self._verify_modes),
            "command_acks": list(self._command_acks),
        }
        return dict(scrub_sensitive_identifiers(None, "info", summary))

    async def record_packet(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Scrub DPDP-23 identifiers and persist a packet capture line to JSONL."""
        record: dict[str, Any] = {
            "timestamp_ist": datetime.now(_IST_TZ).isoformat(),
            **payload,
        }
        scrubbed = dict(scrub_sensitive_identifiers(None, "info", record))
        serialized = json.dumps(scrubbed, ensure_ascii=False, sort_keys=True)
        async with self._write_lock:
            await asyncio.to_thread(_append_jsonl_line, self.output_path, serialized)
        return scrubbed


def create_echo_probe_app(output_path: Path | str = Path("probe_captures.jsonl")) -> FastAPI:
    """Create the standalone ADMS hardware echo probe FastAPI sub-app."""
    state = EchoProbeState(Path(output_path))
    probe_app = FastAPI(
        title="AFS Sulur — eSSL ADMS Hardware Echo Probe",
        version="0.1.0",
    )
    probe_app.state.echo_probe = state

    @probe_app.get("/iclock/cdata", response_class=PlainTextResponse)
    @probe_app.get("/iclock/cdata.aspx", response_class=PlainTextResponse)
    async def adms_handshake(request: Request) -> PlainTextResponse:
        query_params = dict(request.query_params)
        sn = _sanitize_serial(query_params.get("SN"))
        scrubbed = await state.record_packet(
            {
                "endpoint": request.url.path,
                "method": "GET",
                "serial_number": sn,
                "headers": dict(request.headers),
                "query_params": {
                    "SN": query_params.get("SN"),
                    "options": query_params.get("options"),
                    "pushver": query_params.get("pushver"),
                    "language": query_params.get("language"),
                    **query_params,
                },
            }
        )
        state._observe_connection(sn, scrubbed["query_params"])
        handshake_lines = (
            f"GET OPTION FROM: {sn}",
            "ATTLOGStamp=0",
            "OPERLOGStamp=0",
            "ATTPHOTOStamp=0",
            "BIODATAStamp=0",
            "BIOPHOTOStamp=0",
            "ErrorDelay=15",
            "Delay=3",
            "TransTimes=00:00;14:05",
            "TransInterval=1",
            f"TransFlag={_TRANS_FLAG_VALUE}",
            "TimeZone=330",
            "Realtime=1",
            "Encrypt=0",
            "ServerVer=3.1.2",
            "DuplicatePunchInterval=1",
        )
        return PlainTextResponse("\n".join(handshake_lines) + "\n")

    @probe_app.post("/iclock/cdata", response_class=PlainTextResponse)
    @probe_app.post("/iclock/cdata.aspx", response_class=PlainTextResponse)
    async def adms_push_cdata(request: Request) -> PlainTextResponse:
        query_params = dict(request.query_params)
        sn = _sanitize_serial(query_params.get("SN"))
        raw_bytes = await request.body()
        raw_body = raw_bytes.decode("utf-8", errors="replace")
        line_count = sum(1 for line in raw_body.splitlines() if line.strip())
        scrubbed = await state.record_packet(
            {
                "endpoint": request.url.path,
                "method": "POST",
                "serial_number": sn,
                "headers": dict(request.headers),
                "query_params": {
                    "SN": query_params.get("SN"),
                    "table": query_params.get("table"),
                    "Stamp": query_params.get("Stamp"),
                    **query_params,
                },
                "line_count": line_count,
                "raw_body": raw_body,
            }
        )
        state._observe_connection(sn, scrubbed["query_params"])
        state._observe_cdata_push(
            scrubbed["query_params"].get("table"),
            str(scrubbed["raw_body"]),
            line_count,
        )
        return PlainTextResponse(f"OK: {line_count}")

    @probe_app.get("/iclock/getrequest", response_class=PlainTextResponse)
    @probe_app.get("/iclock/getrequest.aspx", response_class=PlainTextResponse)
    async def adms_get_request(request: Request) -> PlainTextResponse:
        query_params = dict(request.query_params)
        sn = _sanitize_serial(query_params.get("SN"))
        commands = state.pop_commands(sn, max_items=_MAX_POLL_COMMANDS)
        reply = "\n".join(commands) if commands else "OK"
        scrubbed = await state.record_packet(
            {
                "endpoint": request.url.path,
                "method": "GET",
                "serial_number": sn,
                "headers": dict(request.headers),
                "query_params": {
                    "SN": query_params.get("SN"),
                    "INFO": query_params.get("INFO"),
                    **query_params,
                },
                "dispatched_command": commands[0] if commands else None,
                "dispatched_commands": commands,
            }
        )
        state._observe_connection(sn, scrubbed["query_params"])
        return PlainTextResponse(reply)

    @probe_app.post("/iclock/devicecmd", response_class=PlainTextResponse)
    @probe_app.post("/iclock/devicecmd.aspx", response_class=PlainTextResponse)
    async def adms_device_cmd_ack(request: Request) -> PlainTextResponse:
        query_params = dict(request.query_params)
        sn = _sanitize_serial(query_params.get("SN"))
        raw_bytes = await request.body()
        raw_body = raw_bytes.decode("utf-8", errors="replace")
        scrubbed = await state.record_packet(
            {
                "endpoint": request.url.path,
                "method": "POST",
                "serial_number": sn,
                "headers": dict(request.headers),
                "query_params": query_params,
                "raw_body": raw_body,
            }
        )
        state._observe_connection(sn, scrubbed["query_params"])
        state._observe_device_acks(sn, str(scrubbed["raw_body"]))
        return PlainTextResponse("OK")

    @probe_app.get("/iclock/ping", response_class=PlainTextResponse)
    @probe_app.get("/iclock/ping.aspx", response_class=PlainTextResponse)
    async def adms_ping(request: Request) -> PlainTextResponse:
        query_params = dict(request.query_params)
        sn = _sanitize_serial(query_params.get("SN"))
        scrubbed = await state.record_packet(
            {
                "endpoint": request.url.path,
                "method": "GET",
                "serial_number": sn,
                "headers": dict(request.headers),
                "query_params": query_params,
            }
        )
        state._observe_connection(sn, scrubbed["query_params"])
        return PlainTextResponse("OK")

    @probe_app.post("/iclock/fdata", response_class=PlainTextResponse)
    @probe_app.post("/iclock/fdata.aspx", response_class=PlainTextResponse)
    async def adms_push_fdata(request: Request) -> PlainTextResponse:
        query_params = dict(request.query_params)
        sn = _sanitize_serial(query_params.get("SN"))
        raw_bytes = await request.body()
        raw_body = raw_bytes.decode("utf-8", errors="replace")
        scrubbed = await state.record_packet(
            {
                "endpoint": request.url.path,
                "method": "POST",
                "serial_number": sn,
                "headers": dict(request.headers),
                "query_params": query_params,
                "raw_bytes_len": len(raw_bytes),
                "raw_body": raw_body,
            }
        )
        state._observe_connection(sn, scrubbed["query_params"])
        return PlainTextResponse("OK")

    @probe_app.post("/probe/commands/{serial_number}")
    async def enqueue_probe_command(
        serial_number: str,
        payload: ProbeCommandRequest,
    ) -> JSONResponse:
        """Queue a raw or preset ADMS command onto the target terminal FIFO queue."""
        sn = _sanitize_serial(serial_number)
        if payload.preset is not None:
            queued = state.enqueue_preset(sn, payload.preset)
        elif payload.raw_payload is not None:
            queued = [state.enqueue_payload(sn, payload.raw_payload)]
        else:  # pragma: no cover - guarded by ProbeCommandRequest validator
            raise ValueError("Provide either 'raw_payload' or 'preset'")
        response_data: dict[str, Any] = {
            "serial_number": sn,
            "queued_count": len(queued),
            "commands": [{"cmd_id": cmd_id, "command": command} for cmd_id, command in queued],
        }
        scrubbed = dict(scrub_sensitive_identifiers(None, "info", response_data))
        return JSONResponse(content=scrubbed)

    @probe_app.get("/probe/summary")
    async def get_probe_summary() -> JSONResponse:
        """Return scrubbed bench summary of connected terminals, tables, modes, and ACKs."""
        return JSONResponse(content=state.build_summary())

    return probe_app


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for running the ADMS bench probe."""
    parser = argparse.ArgumentParser(
        description="AFS Sulur eSSL Earth Face Pro ADMS HTTP echo probe",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Listen port (default: 8080)")
    parser.add_argument(
        "--out",
        default="./probe_captures.jsonl",
        help="Output JSONL capture file path (default: ./probe_captures.jsonl)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    """CLI entry point for standalone echo probe execution."""
    args = build_arg_parser().parse_args(argv)
    probe_app = create_echo_probe_app(output_path=Path(args.out))
    uvicorn.run(probe_app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":  # pragma: no cover
    main()

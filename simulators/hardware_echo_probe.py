"""Bench ADMS packet sniffer & echo probe for physical eSSL Earth Face Pro testing.

Run standalone:
    python -m simulators.hardware_echo_probe --port 8080 --out ./probe_captures.jsonl
"""

import argparse
import asyncio
import json
import re
from collections import defaultdict, deque
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse

from core_server.logging_guard import scrub_sensitive_identifiers

_IST_TZ = ZoneInfo("Asia/Kolkata")
_SAFE_SN_RE = re.compile(r"[^A-Za-z0-9_-]")


def _sanitize_serial(raw_sn: str | None) -> str:
    """Sanitize query serial number before echoing into ADMS plain-text responses."""
    if not raw_sn:
        return "UNKNOWN"
    cleaned = _SAFE_SN_RE.sub("", raw_sn.strip())
    return cleaned or "UNKNOWN"


def _append_jsonl_line(output_path: Path, line: str) -> None:
    """Append a single JSONL line synchronously in a worker thread."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("a", encoding="utf-8") as handle:
        handle.write(f"{line}\n")


class EchoProbeState:
    """Holds JSONL capture writer lock and in-memory per-device test command queues."""

    def __init__(self, output_path: Path) -> None:
        self.output_path = output_path
        self._write_lock = asyncio.Lock()
        self._command_queues: dict[str, deque[str]] = defaultdict(deque)

    def enqueue_command(self, serial_number: str, command: str) -> None:
        """Queue an ADMS command (e.g. 'C:1001:INFO') for the next getrequest poll."""
        sn = _sanitize_serial(serial_number)
        self._command_queues[sn].append(command)

    def pop_command(self, serial_number: str) -> str | None:
        """Pop the next pending command for the given terminal serial number."""
        sn = _sanitize_serial(serial_number)
        queue = self._command_queues.get(sn)
        if not queue:
            return None
        return queue.popleft()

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
    async def adms_handshake(request: Request) -> PlainTextResponse:
        query_params = dict(request.query_params)
        sn = _sanitize_serial(query_params.get("SN"))
        await state.record_packet(
            {
                "endpoint": "/iclock/cdata",
                "method": "GET",
                "serial_number": sn,
                "query_params": {
                    "SN": query_params.get("SN"),
                    "options": query_params.get("options"),
                    "pushver": query_params.get("pushver"),
                    "language": query_params.get("language"),
                    **query_params,
                },
            }
        )
        handshake_lines = (
            f"GET OPTION FROM: {sn}",
            "ATTLOGStamp=None",
            "OPERLOGStamp=9999",
            "ATTPHOTOStamp=None",
            "ErrorDelay=30",
            "Delay=5",
            "TimeZone=330",
            "Realtime=1",
            "Encrypt=0",
            "DuplicatePunchInterval=1",
        )
        return PlainTextResponse("\n".join(handshake_lines) + "\n")

    @probe_app.post("/iclock/cdata", response_class=PlainTextResponse)
    async def adms_push_cdata(request: Request) -> PlainTextResponse:
        query_params = dict(request.query_params)
        raw_bytes = await request.body()
        raw_body = raw_bytes.decode("utf-8", errors="replace")
        line_count = sum(1 for line in raw_body.splitlines() if line.strip())
        await state.record_packet(
            {
                "endpoint": "/iclock/cdata",
                "method": "POST",
                "serial_number": _sanitize_serial(query_params.get("SN")),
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
        return PlainTextResponse(f"OK: {line_count}")

    @probe_app.get("/iclock/getrequest", response_class=PlainTextResponse)
    async def adms_get_request(request: Request) -> PlainTextResponse:
        query_params = dict(request.query_params)
        sn = _sanitize_serial(query_params.get("SN"))
        pending_command = state.pop_command(sn)
        reply = pending_command if pending_command is not None else "OK"
        await state.record_packet(
            {
                "endpoint": "/iclock/getrequest",
                "method": "GET",
                "serial_number": sn,
                "query_params": {
                    "SN": query_params.get("SN"),
                    "INFO": query_params.get("INFO"),
                    **query_params,
                },
                "dispatched_command": pending_command,
            }
        )
        return PlainTextResponse(reply)

    @probe_app.post("/iclock/devicecmd", response_class=PlainTextResponse)
    async def adms_device_cmd_ack(request: Request) -> PlainTextResponse:
        query_params = dict(request.query_params)
        raw_bytes = await request.body()
        raw_body = raw_bytes.decode("utf-8", errors="replace")
        await state.record_packet(
            {
                "endpoint": "/iclock/devicecmd",
                "method": "POST",
                "serial_number": _sanitize_serial(query_params.get("SN")),
                "query_params": query_params,
                "raw_body": raw_body,
            }
        )
        return PlainTextResponse("OK")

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

"""Tests for the eSSL Earth Face Pro ADMS hardware echo probe simulator."""

import json
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

from core_server.logging_guard import REDACTED_MARKER
from simulators.hardware_echo_probe import (
    build_arg_parser,
    create_echo_probe_app,
    main,
)


async def test_essl_adms_full_lifecycle_and_jsonl_capture(tmp_path: Path) -> None:
    """Simulate handshake, ATTLOG push, heartbeat command dispatch, and ACK capture."""
    capture_path = tmp_path / "probe_captures.jsonl"
    probe_app = create_echo_probe_app(output_path=capture_path)
    transport = httpx.ASGITransport(app=probe_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://probe.local") as client:
        handshake = await client.get(
            "/iclock/cdata",
            params={
                "SN": "CLXE221260012",
                "options": "all",
                "pushver": "2.4.1",
                "language": "69",
            },
        )
        assert handshake.status_code == 200
        assert handshake.headers["content-type"].startswith("text/plain")
        assert "GET OPTION FROM: CLXE221260012" in handshake.text
        assert "ATTLOGStamp=None" in handshake.text
        assert "OPERLOGStamp=9999" in handshake.text
        assert "ATTPHOTOStamp=None" in handshake.text
        assert "ErrorDelay=30" in handshake.text
        assert "Delay=5" in handshake.text
        assert "TimeZone=330" in handshake.text
        assert "Realtime=1" in handshake.text
        assert "Encrypt=0" in handshake.text
        assert "DuplicatePunchInterval=1" in handshake.text

        punch_payload = (
            "100001\t2026-12-05 08:15:00\t0\t15\t0\t0\n"
            "100002\t2026-12-05 08:15:10\t0\t1\t0\t0\taadhaar=2345 6789 0123\n"
        )
        push_resp = await client.post(
            "/iclock/cdata",
            params={"SN": "CLXE221260012", "table": "ATTLOG", "Stamp": "9999"},
            content=punch_payload,
        )
        assert push_resp.status_code == 200
        assert push_resp.text == "OK: 2"

        poll_idle = await client.get(
            "/iclock/getrequest",
            params={"SN": "CLXE221260012", "INFO": "Ver=2.4,Users=42"},
        )
        assert poll_idle.status_code == 200
        assert poll_idle.text == "OK"

        probe_app.state.echo_probe.enqueue_command("CLXE221260012", "C:1001:INFO")
        poll_cmd = await client.get(
            "/iclock/getrequest",
            params={"SN": "CLXE221260012"},
        )
        assert poll_cmd.status_code == 200
        assert poll_cmd.text == "C:1001:INFO"

        ack_resp = await client.post(
            "/iclock/devicecmd",
            params={"SN": "CLXE221260012"},
            content="ID=1001&Return=0&CMD=INFO",
        )
        assert ack_resp.status_code == 200
        assert ack_resp.text == "OK"

        missing_sn_handshake = await client.get("/iclock/cdata")
        assert missing_sn_handshake.status_code == 200
        assert "GET OPTION FROM: UNKNOWN" in missing_sn_handshake.text

    lines = capture_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 6
    records = [json.loads(line) for line in lines]

    assert records[0]["endpoint"] == "/iclock/cdata"
    assert records[0]["method"] == "GET"
    assert records[0]["query_params"]["pushver"] == "2.4.1"
    assert records[0]["timestamp_ist"].endswith("+05:30")

    assert records[1]["endpoint"] == "/iclock/cdata"
    assert records[1]["method"] == "POST"
    assert records[1]["line_count"] == 2
    assert REDACTED_MARKER in records[1]["raw_body"]
    assert "2345 6789 0123" not in records[1]["raw_body"]

    assert records[2]["endpoint"] == "/iclock/getrequest"
    assert records[2]["dispatched_command"] is None

    assert records[3]["endpoint"] == "/iclock/getrequest"
    assert records[3]["dispatched_command"] == "C:1001:INFO"

    assert records[4]["endpoint"] == "/iclock/devicecmd"
    assert records[4]["raw_body"] == "ID=1001&Return=0&CMD=INFO"


def test_echo_probe_cli_argument_parsing_and_runner(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify CLI parser defaults and main() invocation of uvicorn.run."""
    out_file = tmp_path / "cli_capture.jsonl"
    parser = build_arg_parser()
    parsed = parser.parse_args(["--port", "9090", "--out", str(out_file)])
    assert parsed.host == "127.0.0.1"
    assert parsed.port == 9090
    assert parsed.out == str(out_file)

    mock_uvicorn_run = MagicMock()
    monkeypatch.setattr("simulators.hardware_echo_probe.uvicorn.run", mock_uvicorn_run)
    main(["--port", "9090", "--out", str(out_file)])
    mock_uvicorn_run.assert_called_once()
    call_kwargs = mock_uvicorn_run.call_args.kwargs
    assert call_kwargs["host"] == "127.0.0.1"
    assert call_kwargs["port"] == 9090

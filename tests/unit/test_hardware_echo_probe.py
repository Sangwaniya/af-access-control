"""Tests for the upgraded Push v3.x eSSL Earth Face Pro ADMS echo probe simulator."""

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
    """Verify Push v3.x handshake, ATTLOG capture, getrequest, ACK, and DPDP scrubbing."""
    capture_path = tmp_path / "probe_captures.jsonl"
    probe_app = create_echo_probe_app(output_path=capture_path)
    transport = httpx.ASGITransport(app=probe_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://probe.local") as client:
        handshake = await client.get(
            "/iclock/cdata",
            params={
                "SN": "CLXE221260012",
                "options": "all",
                "pushver": "3.1.2",
                "language": "69",
            },
            headers={"X-Aadhaar": "2345 6789 0123", "X-Note": "uidai=998877665544"},
        )
        assert handshake.status_code == 200
        assert handshake.headers["content-type"].startswith("text/plain")
        expected_lines = [
            "GET OPTION FROM: CLXE221260012",
            "ATTLOGStamp=0",
            "OPERLOGStamp=0",
            "ATTPHOTOStamp=0",
            "BIODATAStamp=0",
            "BIOPHOTOStamp=0",
            "ErrorDelay=15",
            "Delay=3",
            "TransTimes=00:00;14:05",
            "TransInterval=1",
            (
                "TransFlag=TransData\tAttLog\tOpLog\tAttPhoto\tEnrollUser\tChgUser\t"
                "EnrollFP\tChgFP\tFPImag\tFACE\tUserPic\tBioPhoto"
            ),
            "TimeZone=330",
            "Realtime=1",
            "Encrypt=0",
            "ServerVer=3.1.2",
            "DuplicatePunchInterval=1",
        ]
        for expected in expected_lines:
            assert expected in handshake.text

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
            params={"SN": "CLXE221260012", "INFO": "Ver=3.1,Users=42"},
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
    assert records[0]["query_params"]["pushver"] == "3.1.2"
    assert records[0]["headers"]["x-aadhaar"] == REDACTED_MARKER
    assert records[0]["headers"]["x-note"] == f"uidai={REDACTED_MARKER}"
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


async def test_probe_command_injection_presets_batching_and_summary(tmp_path: Path) -> None:
    """Verify preset/raw command queuing, 5-per-poll batching, ACK tracking, and summary."""
    capture_path = tmp_path / "bench_summary.jsonl"
    probe_app = create_echo_probe_app(output_path=capture_path)
    transport = httpx.ASGITransport(app=probe_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://probe.local") as client:
        # Validation errors on invalid /probe/commands payloads
        both_bad = await client.post(
            "/probe/commands/ESSL-SULUR-001",
            json={"raw_payload": "INFO", "preset": "info"},
        )
        assert both_bad.status_code == 422

        neither_bad = await client.post("/probe/commands/ESSL-SULUR-001", json={})
        assert neither_bad.status_code == 422

        blank_bad = await client.post(
            "/probe/commands/ESSL-SULUR-001",
            json={"raw_payload": "   "},
        )
        assert blank_bad.status_code == 422

        # Queue 7 commands via presets + raw payload (1+1+1+2+1+1 = 7)
        r_info = await client.post("/probe/commands/ESSL-SULUR-001", json={"preset": "info"})
        r_user = await client.post(
            "/probe/commands/ESSL-SULUR-001",
            json={"preset": "sync_test_user"},
        )
        r_tz = await client.post(
            "/probe/commands/ESSL-SULUR-001",
            json={"preset": "set_timezone_1"},
        )
        r_auth = await client.post(
            "/probe/commands/ESSL-SULUR-001",
            json={"preset": "authorize_pin_tz1"},
        )
        r_enroll = await client.post(
            "/probe/commands/ESSL-SULUR-001",
            json={"preset": "enroll_face_100001"},
        )
        r_del = await client.post(
            "/probe/commands/ESSL-SULUR-001",
            json={"preset": "delete_user_100001"},
        )
        assert r_info.status_code == 200
        assert r_info.json()["commands"] == [{"cmd_id": 1, "command": "C:1:INFO"}]
        assert r_user.json()["commands"][0]["cmd_id"] == 2
        assert "Pin=100001\tName=WG CDR TEST" in r_user.json()["commands"][0]["command"]
        assert "MonTime1=52430550" in r_tz.json()["commands"][0]["command"]
        assert r_auth.json()["queued_count"] == 2
        assert (
            r_auth.json()["commands"][0]["command"] == "C:4:DATA DELETE userauthorize\tPin=100001"
        )
        assert (
            r_auth.json()["commands"][1]["command"]
            == "C:5:DATA UPDATE userauthorize\tPin=100001\tAuthorizeTimezoneId=1\tAuthorizeDoorId=1"
        )
        assert (
            r_enroll.json()["commands"][0]["command"]
            == "C:6:ENROLL_BIO\tTYPE=9\tNO=0\tPIN=100001\tRETRY=3\tOVERWRITE=1\tMODE=1"
        )
        assert r_del.json()["commands"][0]["command"] == "C:7:DATA DELETE user\tPin=100001"

        # Poll returns max 5 lines, then remaining 2 lines, then OK
        poll_1 = await client.get("/iclock/getrequest", params={"SN": "ESSL-SULUR-001"})
        assert poll_1.status_code == 200
        batch_1 = poll_1.text.splitlines()
        assert len(batch_1) == 5
        assert batch_1[0] == "C:1:INFO"
        assert batch_1[4].startswith("C:5:DATA UPDATE userauthorize")

        poll_2 = await client.get("/iclock/getrequest", params={"SN": "ESSL-SULUR-001"})
        batch_2 = poll_2.text.splitlines()
        assert len(batch_2) == 2
        assert batch_2[0].startswith("C:6:ENROLL_BIO")
        assert batch_2[1] == "C:7:DATA DELETE user\tPin=100001"

        poll_3 = await client.get("/iclock/getrequest", params={"SN": "ESSL-SULUR-001"})
        assert poll_3.text == "OK"

        # Test raw_payload scrubbing and 32-bit cmd_id rollover
        probe_app.state.echo_probe._next_cmd_id = 2_147_483_647
        raw_resp = await client.post(
            "/probe/commands/ESSL-SULUR-002",
            json={"raw_payload": "CHECK aadhaar=2345 6789 0123"},
        )
        assert raw_resp.status_code == 200
        assert raw_resp.json()["commands"][0]["cmd_id"] == 2_147_483_647
        assert REDACTED_MARKER in raw_resp.json()["commands"][0]["command"]

        wrap_resp = await client.post(
            "/probe/commands/ESSL-SULUR-002",
            json={"raw_payload": "INFO"},
        )
        assert wrap_resp.json()["commands"][0]["cmd_id"] == 1
        assert probe_app.state.echo_probe.pop_command("ESSL-SULUR-002") is not None
        assert probe_app.state.echo_probe.pop_command("ESSL-SULUR-002") == "C:1:INFO"
        assert probe_app.state.echo_probe.pop_command("ESSL-SULUR-002") is None

        # Handshake + cdata across multiple tables and verify modes + Aadhaar scrubbing
        await client.get(
            "/iclock/cdata",
            params={"SN": "ESSL-SULUR-001", "options": "all", "pushver": "3.1.2"},
        )
        await client.post(
            "/iclock/cdata",
            params={"SN": "ESSL-SULUR-001", "table": "ATTLOG", "Stamp": "1"},
            content=(
                "\n"
                "100001\t2026-12-06 09:00:00\t0\t15\t0\t0\n"
                "PIN=100002\tVerify=1\tTime=2026-12-06 09:01:00\n"
                "bad_line_without_verify\n"
            ),
        )
        await client.post(
            "/iclock/cdata",
            params={"SN": "ESSL-SULUR-001", "table": "BIODATA", "Stamp": "2"},
            content="BIODATA Pin=100001\tType=9\tTmp=AAAA\n",
        )
        await client.post(
            "/iclock/cdata",
            params={"SN": "ESSL-SULUR-001", "table": "BIOPHOTO", "Stamp": "3"},
            content="BIOPHOTO PIN=100001\tType=9\tContent=BBBB\n",
        )
        await client.post(
            "/iclock/devicecmd",
            params={"SN": "ESSL-SULUR-001"},
            content=(
                "ID=1&Return=0&CMD=INFO\n"
                "ID=4\tReturn=0\tCMD=DATA\n"
                "ID=6&Return=0&CMD=ENROLL_BIO\taadhaar=3456 7890 1234\n"
            ),
        )

        summary_resp = await client.get("/probe/summary")
        assert summary_resp.status_code == 200
        summary = summary_resp.json()

        assert summary["serial_numbers"] == ["ESSL-SULUR-001"]
        assert summary["pushver_values"] == ["3.1.2"]
        assert summary["table_counts"] == {"ATTLOG": 3, "BIODATA": 1, "BIOPHOTO": 1}
        assert summary["verify_modes"] == [1, 15]
        assert len(summary["command_acks"]) == 3
        assert summary["command_acks"][0] == {
            "serial_number": "ESSL-SULUR-001",
            "ID": 1,
            "Return": 0,
            "CMD": "INFO",
        }
        assert summary["command_acks"][1]["ID"] == 4
        assert summary["command_acks"][1]["CMD"] == "DATA"
        assert "3456 7890 1234" not in json.dumps(summary)


def test_echo_probe_cli_argument_parsing_and_runner(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify CLI parser defaults to 127.0.0.1 and allows LAN bench overrides."""
    out_file = tmp_path / "cli_capture.jsonl"
    parser = build_arg_parser()
    default_parsed = parser.parse_args([])
    assert default_parsed.host == "127.0.0.1"
    assert default_parsed.port == 8080

    parsed = parser.parse_args(
        ["--host", "192.168.100.10", "--port", "9090", "--out", str(out_file)]
    )
    assert parsed.host == "192.168.100.10"
    assert parsed.port == 9090
    assert parsed.out == str(out_file)

    mock_uvicorn_run = MagicMock()
    monkeypatch.setattr("simulators.hardware_echo_probe.uvicorn.run", mock_uvicorn_run)
    main(["--port", "9090", "--out", str(out_file)])
    mock_uvicorn_run.assert_called_once()
    call_kwargs = mock_uvicorn_run.call_args.kwargs
    assert call_kwargs["host"] == "127.0.0.1"
    assert call_kwargs["port"] == 9090


async def test_essl_aspx_endpoints_and_ping_fdata_compatibility(tmp_path: Path) -> None:
    """Verify .aspx ADMS routes observed on physical eSSL Push v2.4.1 firmware."""
    capture_path = tmp_path / "aspx_probe.jsonl"
    probe_app = create_echo_probe_app(output_path=capture_path)
    transport = httpx.ASGITransport(app=probe_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://probe.local") as client:
        hs = await client.get(
            "/iclock/cdata.aspx",
            params={
                "SN": "HHB5262900024",
                "options": "all",
                "language": "69",
                "pushver": "2.4.1",
                "DeviceType": "att",
            },
        )
        assert hs.status_code == 200
        assert "GET OPTION FROM: HHB5262900024" in hs.text
        assert "TimeZone=330" in hs.text

        push = await client.post(
            "/iclock/cdata.aspx",
            params={"SN": "HHB5262900024", "table": "ATTLOG", "Stamp": "1"},
            content="100001\t2026-12-06 10:45:00\t0\t15\t0\t0\n",
        )
        assert push.status_code == 200
        assert push.text == "OK: 1"

        await client.post("/probe/commands/HHB5262900024", json={"preset": "info"})
        poll = await client.get("/iclock/getrequest.aspx", params={"SN": "HHB5262900024"})
        assert poll.status_code == 200
        assert poll.text == "C:1:INFO"

        ack = await client.post(
            "/iclock/devicecmd.aspx",
            params={"SN": "HHB5262900024"},
            content="ID=1&Return=0&CMD=INFO\n~DeviceName=x 2008\nMAC=74:a2:35:b0:01:ac\n",
        )
        assert ack.status_code == 200
        assert ack.text == "OK"

        ping_resp = await client.get("/iclock/ping.aspx", params={"SN": "HHB5262900024"})
        assert ping_resp.status_code == 200
        assert ping_resp.text == "OK"

        fdata_resp = await client.post(
            "/iclock/fdata.aspx",
            params={"SN": "HHB5262900024"},
            content="PHOTO=TEST",
        )
        assert fdata_resp.status_code == 200
        assert fdata_resp.text == "OK"

        summary = (await client.get("/probe/summary")).json()
        assert summary["serial_numbers"] == ["HHB5262900024"]
        assert summary["pushver_values"] == ["2.4.1"]
        assert summary["table_counts"] == {"ATTLOG": 1}
        assert summary["verify_modes"] == [15]
        assert len(summary["command_acks"]) == 1
        assert summary["command_acks"][0]["Return"] == 0

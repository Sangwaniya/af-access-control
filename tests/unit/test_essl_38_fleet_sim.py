"""Tests for the 38-FRT station topology and stateful eSSL Earth Face Pro wire simulator."""

import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from shared_contracts.enums import DeviceDockState, DeviceOperationalMode, LaneType
from simulators.essl_38_fleet_sim import (
    ADMS_MAX_RESPONSE_BYTES,
    ESSLFleetSimulator,
    SimulatedEarthFaceTerminal,
)
from simulators.hardware_echo_probe import create_echo_probe_app
from simulators.station_topology import build_afs_sulur_38_topology


def test_afs_sulur_38_topology_counts_serials_macs_and_modes() -> None:
    """Verify canonical 38-FRT topology gate distribution, unique SNs, and unique MACs."""
    specs = build_afs_sulur_38_topology()
    assert len(specs) == 38

    serials = [spec.serial_number for spec in specs]
    macs = [spec.mac_address for spec in specs]
    assert len(set(serials)) == 38
    assert len(set(macs)) == 38
    assert serials[0] == "ESSL-SULUR-001"
    assert serials[-1] == "ESSL-SULUR-038"
    assert macs[0] == "02:43:53:00:00:01"
    assert macs[-1] == "02:43:53:00:00:26"

    gate_counts = Counter(spec.gate_id for spec in specs)
    assert "QRT_HANDHELD" not in gate_counts
    assert dict(gate_counts) == {
        "PASS_SECTION": 2,
        "G1_TRICHY": 2,
        "G2_MAIN": 10,
        "G3_KADAMPADI": 3,
        "G4_KV_SCHOOL": 5,
        "G5_TECH": 10,
        "G6_WELFARE": 4,
        "G7_TARANG": 2,
    }

    g1_modes = {spec.operational_mode for spec in specs if spec.gate_id == "PASS_SECTION"}
    assert g1_modes == {
        DeviceOperationalMode.PASS_GATE_ENROLL_IN,
        DeviceOperationalMode.ENROLLMENT_DESK,
    }

    g2_specs = [spec for spec in specs if spec.gate_id == "G2_MAIN"]
    assert Counter(spec.lane_type for spec in g2_specs) == {
        LaneType.FOUR_WHEELER: 4,
        LaneType.TWO_WHEELER: 2,
        LaneType.PEDESTRIAN: 2,
        LaneType.QRT_MOBILE: 2,
    }
    assert all(
        (
            spec.operational_mode is DeviceOperationalMode.HANDHELD_ROAMING
            if spec.lane_type is LaneType.QRT_MOBILE
            else spec.operational_mode is DeviceOperationalMode.BIDIRECTIONAL_GATE
        )
        and spec.duplicate_cooldown_sec == 60
        for spec in g2_specs
    )

    g3_spec = next(spec for spec in specs if spec.gate_id == "G3_KADAMPADI")
    assert g3_spec.lane_type is LaneType.PEDESTRIAN
    assert g3_spec.operational_mode is DeviceOperationalMode.BIDIRECTIONAL_GATE

    g7_spec = next(
        spec
        for spec in specs
        if spec.gate_id == "G7_TARANG"
        and spec.operational_mode is DeviceOperationalMode.BIDIRECTIONAL_GATE
    )
    assert g7_spec.lane_type is LaneType.FOUR_WHEELER
    assert g7_spec.operational_mode is DeviceOperationalMode.BIDIRECTIONAL_GATE

    qrt_specs = [
        spec for spec in specs if spec.operational_mode is DeviceOperationalMode.HANDHELD_ROAMING
    ]
    assert len(qrt_specs) == 12
    assert all(
        spec.lane_type is LaneType.QRT_MOBILE
        and spec.gate_id
        in {
            "G1_TRICHY",
            "G2_MAIN",
            "G3_KADAMPADI",
            "G4_KV_SCHOOL",
            "G5_TECH",
            "G6_WELFARE",
            "G7_TARANG",
        }
        for spec in qrt_specs
    )


async def test_adms_wire_validation_errors_and_4mb_overflow(tmp_path: Path) -> None:
    """Verify strict parser catches -2 (bad ID), -1 (uppercase/syntax), and -15106 (>4MB)."""
    probe_app = create_echo_probe_app(output_path=tmp_path / "wire_errors.jsonl")
    transport = httpx.ASGITransport(app=probe_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://probe.local") as client:
        fleet = ESSLFleetSimulator(client)
        terminal = fleet.get_terminal("ESSL-SULUR-003")

        echo_state = probe_app.state.echo_probe
        echo_state.enqueue_command("ESSL-SULUR-003", "C:not_int:INFO")
        echo_state.enqueue_command("ESSL-SULUR-003", "C:0:INFO")
        echo_state.enqueue_command("ESSL-SULUR-003", "C:10:DATA UPDATE USER\tPin=100001\tName=BAD")
        echo_state.enqueue_command("ESSL-SULUR-003", "C:11:DATA UPDATE user Pin=100001")
        echo_state.enqueue_command("ESSL-SULUR-003", "C:12:DATA UPDATE user\tMalformedField")

        batch1 = await terminal.poll_commands_once()
        assert [item["return_code"] for item in batch1] == [-2, -2, -1, -1, -1]
        assert batch1[0]["cmd"] == "UNKNOWN"
        assert batch1[1]["cmd"] == "UNKNOWN"
        assert batch1[2]["cmd"] == "DATA"

        # Queue >4 MB payload to trigger -15106 firmware overflow protection
        oversized = "C:77:DATA UPDATE user\tPin=100001\tName=" + ("X" * ADMS_MAX_RESPONSE_BYTES)
        echo_state.enqueue_command("ESSL-SULUR-003", oversized)
        overflow_res = await terminal.poll_commands_once()
        assert overflow_res == [{"cmd_id": 77, "return_code": -15106, "cmd": "OVERFLOW"}]

        summary = (await client.get("/probe/summary")).json()
        returns = [ack["Return"] for ack in summary["command_acks"]]
        assert returns == [-2, -2, -1, -1, -1, -15106]


async def test_terminal_validity_dates_timezone_and_duplicate_guards(
    tmp_path: Path,
    ist_zone: ZoneInfo,
) -> None:
    """Verify 08:00-17:50 timezone window, date bounds, and local duplicate cooldown."""
    probe_app = create_echo_probe_app(output_path=tmp_path / "tz_physics.jsonl")
    transport = httpx.ASGITransport(app=probe_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://probe.local") as client:
        fleet = ESSLFleetSimulator(client)
        assert len(fleet.terminals) == 38
        assert len(fleet.by_gate("G2_MAIN")) == 10
        assert (
            sum(
                1
                for t in fleet.by_gate("G2_MAIN")
                if t.operational_mode is DeviceOperationalMode.BIDIRECTIONAL_GATE
            )
            == 8
        )

        await fleet.handshake_all()
        terminal = fleet.get_terminal("ESSL-SULUR-003")
        assert terminal.handshake_options["TimeZone"] == "330"

        # Unknown pin -> RED_UNAUTHORIZED
        mon_0915 = datetime(2026, 12, 7, 9, 15, 0, tzinfo=ist_zone)
        assert await terminal.simulate_scan(100001, 15, mon_0915) == "RED_UNAUTHORIZED"

        # Configure user, timezone 1 (08:00-17:50), and authorization via probe endpoints
        await client.post(
            "/probe/commands/ESSL-SULUR-003",
            json={
                "raw_payload": (
                    "DATA UPDATE user\tPin=100001\tName=WG CDR TEST\tPri=0\tVerify=0\t"
                    "Grp=1\tStartTime=20260101\tEndTime=20261231"
                )
            },
        )
        await client.post("/probe/commands/ESSL-SULUR-003", json={"preset": "set_timezone_1"})
        await client.post("/probe/commands/ESSL-SULUR-003", json={"preset": "authorize_pin_tz1"})

        polled = await fleet.poll_all_commands()
        assert len(polled["ESSL-SULUR-003"]) == 4
        assert all(item["return_code"] == 0 for item in polled["ESSL-SULUR-003"])

        # In-window Monday 09:15 -> GREEN_ACCEPTED
        assert await terminal.simulate_scan(100001, 15, mon_0915) == "GREEN_ACCEPTED"

        # Duplicate 20s later -> YELLOW_DUPLICATE_LOCAL without pushing
        assert (
            await terminal.simulate_scan(100001, 15, mon_0915 + timedelta(seconds=20))
            == "YELLOW_DUPLICATE_LOCAL"
        )
        # Force push duplicate -> YELLOW_DUPLICATE_LOCAL while pushing wire ATTLOG
        assert (
            await terminal.simulate_scan(
                100001,
                15,
                mon_0915 + timedelta(seconds=30),
                force_push_duplicate=True,
            )
            == "YELLOW_DUPLICATE_LOCAL"
        )

        # Off-window Monday 21:30 -> RED_UNAUTHORIZED
        mon_2130 = datetime(2026, 12, 7, 21, 30, 0, tzinfo=ist_zone)
        assert await terminal.simulate_scan(100001, 15, mon_2130) == "RED_UNAUTHORIZED"

        # Sunday 09:15 (SunTime1=0) -> RED_UNAUTHORIZED
        sun_0915 = datetime(2026, 12, 6, 9, 15, 0, tzinfo=ist_zone)
        assert await terminal.simulate_scan(100001, 15, sun_0915) == "RED_UNAUTHORIZED"

        # Expired date 2027-01-04 -> RED_UNAUTHORIZED
        expired_day = datetime(2027, 1, 4, 9, 15, 0, tzinfo=ist_zone)
        assert await terminal.simulate_scan(100001, 15, expired_day) == "RED_UNAUTHORIZED"

        # After 60s cooldown -> GREEN_ACCEPTED
        assert (
            await terminal.simulate_scan(100001, 15, mon_0915 + timedelta(seconds=65))
            == "GREEN_ACCEPTED"
        )

        summary = (await client.get("/probe/summary")).json()
        assert summary["table_counts"]["ATTLOG"] == 3


async def test_offline_handheld_30_scan_buffer_gumti_dock_and_enroll_bio(
    tmp_path: Path,
    ist_zone: ZoneInfo,
) -> None:
    """Verify 30 offline handheld scans flush in order, Gumti dock keeps MAC/SN, and ENROLL_BIO."""
    capture_path = tmp_path / "handheld_sync.jsonl"
    probe_app = create_echo_probe_app(output_path=capture_path)
    transport = httpx.ASGITransport(app=probe_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://probe.local") as client:
        fleet = ESSLFleetSimulator(client)
        handheld: SimulatedEarthFaceTerminal = fleet.get_terminal("ESSL-SULUR-027")
        original_sn = handheld.serial_number
        original_mac = handheld.mac_address
        assert handheld.dock_state.value == DeviceDockState.OFFLINE_ROAMING.value

        await client.post("/probe/commands/ESSL-SULUR-027", json={"preset": "sync_test_user"})
        await handheld.poll_commands_once()

        # Unplug handheld and record 30 sequential scans
        handheld.network_online = False
        t0 = datetime(2026, 12, 7, 10, 0, 0, tzinfo=ist_zone)
        for idx in range(30):
            scan_ts = t0 + timedelta(minutes=idx * 2)
            result = await handheld.simulate_scan(100001, 15, scan_ts)
            assert result == "GREEN_ACCEPTED"

        assert len(handheld.offline_punch_buffer) == 30
        pre_sync_summary = (await client.get("/probe/summary")).json()
        assert pre_sync_summary["table_counts"].get("ATTLOG", 0) == 0

        # Dock in Gumti with indoor IP while preserving SN + MAC
        handheld.dock_in_gumti("10.43.9.44")
        assert handheld.serial_number == original_sn
        assert handheld.mac_address == original_mac
        assert handheld.ip_address == "10.43.9.44"
        assert handheld.dock_state.value == DeviceDockState.GUMTI_DOCKED_SYNC.value

        # Queue ENROLL_BIO command while docked, then reconnect_and_sync
        await client.post("/probe/commands/ESSL-SULUR-027", json={"preset": "enroll_face_100001"})
        sync_report = await handheld.reconnect_and_sync(batch_size=10)
        assert sync_report["flushed_punches"] == 30
        assert len(handheld.offline_punch_buffer) == 0
        assert len(sync_report["executed_commands"]) == 1
        assert sync_report["executed_commands"][0]["return_code"] == 0
        assert (100001, 9) in handheld.bio_templates

        summary = (await client.get("/probe/summary")).json()
        assert summary["table_counts"]["ATTLOG"] == 30
        assert summary["table_counts"]["BIODATA"] == 1
        assert summary["table_counts"]["BIOPHOTO"] == 1

        # Verify all 30 timestamps arrived in strict FIFO chronological order
        captured_records = [
            json.loads(line) for line in capture_path.read_text(encoding="utf-8").splitlines()
        ]
        attlog_bodies = [
            rec["raw_body"]
            for rec in captured_records
            if rec["endpoint"] == "/iclock/cdata"
            and rec["method"] == "POST"
            and rec["query_params"].get("table") == "ATTLOG"
        ]
        assert len(attlog_bodies) == 3
        pushed_timestamps = [
            line.split("\t")[1] for body in attlog_bodies for line in body.splitlines()
        ]
        expected_timestamps = [
            (t0 + timedelta(minutes=idx * 2)).strftime("%Y-%m-%d %H:%M:%S") for idx in range(30)
        ]
        assert pushed_timestamps == expected_timestamps
        assert captured_records[-1]["headers"]["x-terminal-mac"] == original_mac
        assert captured_records[-1]["headers"]["x-forwarded-for"] == "10.43.9.44"

        # Exercise delete user and unknown terminal lookup error
        await client.post("/probe/commands/ESSL-SULUR-027", json={"preset": "delete_user_100001"})
        del_res = await handheld.poll_commands_once()
        assert del_res[0]["return_code"] == 0
        assert 100001 not in handheld.users

        with pytest.raises(KeyError, match="Unknown terminal"):
            fleet.get_terminal("ESSL-SULUR-999")


async def test_fleet_edge_commands_overnight_windows_and_syntax_guards(
    tmp_path: Path,
    ist_zone: ZoneInfo,
) -> None:
    """Exercise remaining ADMS commands, overnight slots, biodata ops, and fleet reconnect."""
    probe_app = create_echo_probe_app(output_path=tmp_path / "edge_cases.jsonl")
    transport = httpx.ASGITransport(app=probe_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://probe.local") as client:
        fleet = ESSLFleetSimulator(client)
        term = fleet.get_terminal("ESSL-SULUR-004")
        echo_state = probe_app.state.echo_probe

        # Malformed envelopes, space-separated KV, invalid dates/pins/tz, unknown verb
        bad_cmds = [
            "INFO",
            "C:10",
            "C:2147483648:INFO",
            "C:10:DATA UPDATE user\tPin=100001 Name=MissingTab",
            "C:11:DATA UPDATE user\tPin=100001\t",
            "C:12:DATA UPDATE user\tPin=bad",
            "C:13:DATA UPDATE user\tPin=100001\tStartTime=bad_date",
            "C:14:DATA UPDATE timezone\tTimezoneId=99",
            "C:15:DATA UPDATE timezone\tTimezoneId=2\tMonTime1=bad",
            "C:16:DATA UPDATE userauthorize\tPin=100001\tAuthorizeTimezoneId=0",
            "C:17:DATA DELETE userauthorize\tPin=100001\tAuthorizeTimezoneId=bad",
            "C:18:DATA UPDATE biodata\tPin=0\tType=9",
            "C:19:ENROLL_BIO\tPIN=100001",
            "C:20:ENROLL_BIO\tBadField",
            "C:21:REBOOT",
        ]
        for cmd in bad_cmds:
            echo_state.enqueue_command("ESSL-SULUR-004", cmd)

        res = await term.reconnect_and_sync()
        assert len(res["executed_commands"]) == len(bad_cmds)
        assert all(item["return_code"] in (-1, -2) for item in res["executed_commands"])

        # Valid INFO, ISO date, overnight timezone (2200 -> 0600), and biodata/auth ops
        overnight_span = (2200 << 16) | 600
        good_cmds = [
            "C:100:INFO",
            "C:101:DATA UPDATE user\tPin=100002\tName=NIGHT\tStartTime=2026-12-01\tEndTime=0",
            f"C:102:DATA UPDATE timezone\tTimezoneId=2\tMonTime1={overnight_span}",
            "C:103:DATA UPDATE userauthorize\tPin=100002\tAuthorizeTimezoneId=2",
            "C:104:DATA UPDATE biodata\tPin=100002\tType=9\tTmp=QUJDRA==",
            "C:105:DATA DELETE biodata\tPin=100002\tType=9",
        ]
        for cmd in good_cmds:
            echo_state.enqueue_command("ESSL-SULUR-004", cmd)

        good_res = await term.reconnect_and_sync()
        assert all(item["return_code"] == 0 for item in good_res["executed_commands"])

        # Future StartTime rejected; overnight 23:00 Monday accepted; 12:00 Monday rejected
        assert (
            await term.simulate_scan(100002, 15, datetime(2026, 11, 30, 23, 0, tzinfo=ist_zone))
            == "RED_UNAUTHORIZED"
        )
        assert (
            await term.simulate_scan(100002, 15, datetime(2026, 12, 7, 23, 0, tzinfo=ist_zone))
            == "GREEN_ACCEPTED"
        )
        assert (
            await term.simulate_scan(100002, 15, datetime(2026, 12, 7, 12, 0, tzinfo=ist_zone))
            == "RED_UNAUTHORIZED"
        )

        # Revoke single timezone then delete timezone
        echo_state.enqueue_command(
            "ESSL-SULUR-004",
            "C:106:DATA DELETE userauthorize\tPin=100002\tAuthorizeTimezoneId=2",
        )
        echo_state.enqueue_command("ESSL-SULUR-004", "C:107:DATA DELETE timezone\tTimezoneId=2")
        revoke_res = await term.poll_commands_once()
        assert [r["return_code"] for r in revoke_res] == [0, 0]
        assert (
            await term.simulate_scan(100002, 15, datetime(2026, 12, 7, 23, 5, tzinfo=ist_zone))
            == "RED_UNAUTHORIZED"
        )

        # Verify invalid batch_size guard and fleet reconnect_all
        with pytest.raises(ValueError, match="batch_size"):
            await term.reconnect_and_sync(batch_size=0)

        all_reconnected = await fleet.reconnect_all()
        assert len(all_reconnected) == 38

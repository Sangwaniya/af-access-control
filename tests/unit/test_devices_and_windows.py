"""Tests for server-named devices, Gumti roaming vs MAC spoof, and Gate x Time-Windows."""

from collections.abc import AsyncIterator
from datetime import time
from pathlib import Path

import httpx
import pytest

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.device import GateAccessWindow
from core_server.models.operator import SystemOperator
from core_server.security.auth_rbac import hash_password
from shared_contracts.enums import DeviceOperationalMode, LaneType, SystemRole
from shared_contracts.schemas import APPROVER_ACTION_ACCESS_WINDOW, APPROVER_ACTION_DEVICE_MODE


@pytest.fixture
async def fleet_client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    """Create FastAPI test client with seeded MASTER_ADMIN operator."""
    db_path = tmp_path / "devices_windows.db"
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
                service_no="CMD-ADMIN",
                rank="Wg Cdr",
                full_name="S. Subramanian",
                role=SystemRole.MASTER_ADMIN,
                password_hash=hash_password("CmdAdmin!123"),
                can_approve_passes=True,
                is_active=True,
            )
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client
    finally:
        await infra.close()


async def test_device_registry_gumti_roaming_mac_spoof_and_mode_biometric_lock(
    fleet_client: httpx.AsyncClient,
) -> None:
    """Test FRT registration, renaming, Gumti IP swap, MAC spoof 409, and mode ticket lock."""
    login = await fleet_client.post(
        "/api/v1/auth/login",
        json={"service_no": "CMD-ADMIN", "password": "CmdAdmin!123"},
    )
    assert login.status_code == 200
    auth_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    pass_desk = await fleet_client.post(
        "/api/v1/devices",
        headers=auth_headers,
        json={
            "serial_number": "clxe221260001",
            "mac_address": "aa-bb-cc-dd-ee-01",
            "display_name": "Pass Gate - Desk 1",
            "gate_id": "PASS_SECTION",
            "lane_type": LaneType.PASS_COUNTER.value,
            "operational_mode": DeviceOperationalMode.PASS_GATE_ENROLL_IN.value,
            "last_known_ip": "10.43.1.11",
        },
    )
    assert pass_desk.status_code == 201
    assert pass_desk.json()["serial_number"] == "CLXE221260001"
    assert pass_desk.json()["mac_address"] == "AA:BB:CC:DD:EE:01"

    gate_frt = await fleet_client.post(
        "/api/v1/devices",
        headers=auth_headers,
        json={
            "serial_number": "CLXE221260002",
            "mac_address": "AA:BB:CC:DD:EE:02",
            "display_name": "Main Gate - Lane 1",
            "gate_id": "G2_MAIN",
            "lane_type": LaneType.FOUR_WHEELER.value,
            "operational_mode": DeviceOperationalMode.BIDIRECTIONAL_GATE.value,
            "last_known_ip": "10.43.2.21",
        },
    )
    assert gate_frt.status_code == 201

    spoof_resp = await fleet_client.post(
        "/api/v1/devices",
        headers=auth_headers,
        json={
            "serial_number": "ROGUE999",
            "mac_address": "AA:BB:CC:DD:EE:02",
            "display_name": "Spoofed Terminal",
            "gate_id": "G2_MAIN",
            "lane_type": LaneType.PEDESTRIAN.value,
        },
    )
    assert spoof_resp.status_code == 409

    gumti_roam = await fleet_client.patch(
        "/api/v1/devices/CLXE221260002",
        headers=auth_headers,
        json={
            "display_name": "Main Gate - Car Lane 1 (Gumti Docked)",
            "dock_state": "GUMTI_DOCKED_SYNC",
            "last_known_ip": "10.43.9.44",
        },
    )
    assert gumti_roam.status_code == 200
    assert gumti_roam.json()["last_known_ip"] == "10.43.9.44"
    assert gumti_roam.json()["dock_state"] == "GUMTI_DOCKED_SYNC"

    blocked_mode = await fleet_client.patch(
        "/api/v1/devices/CLXE221260002",
        headers=auth_headers,
        json={"operational_mode": DeviceOperationalMode.DORMANT_STANDBY.value},
    )
    assert blocked_mode.status_code == 403

    mint_resp = await fleet_client.post(
        "/api/v1/auth/approver-tickets",
        headers=auth_headers,
        json={
            "device_serial": "CLXE221260001",
            "verify_method": "FACE",
            "action": APPROVER_ACTION_DEVICE_MODE,
        },
    )
    assert mint_resp.status_code == 200
    mode_ticket = mint_resp.json()["ticket"]

    mode_ok = await fleet_client.patch(
        "/api/v1/devices/CLXE221260002",
        headers={**auth_headers, "X-Approver-Biometric-Ticket": mode_ticket},
        json={"operational_mode": DeviceOperationalMode.DORMANT_STANDBY.value},
    )
    assert mode_ok.status_code == 200
    assert mode_ok.json()["operational_mode"] == "DORMANT_STANDBY"

    replay_mode = await fleet_client.patch(
        "/api/v1/devices/CLXE221260002",
        headers={**auth_headers, "X-Approver-Biometric-Ticket": mode_ticket},
        json={"is_enabled": False},
    )
    assert replay_mode.status_code == 409

    dup_serial = await fleet_client.post(
        "/api/v1/devices",
        headers=auth_headers,
        json={
            "serial_number": "CLXE221260002",
            "display_name": "Duplicate",
            "gate_id": "G2_MAIN",
            "lane_type": LaneType.PEDESTRIAN.value,
        },
    )
    assert dup_serial.status_code == 409

    missing_dev = await fleet_client.patch(
        "/api/v1/devices/MISSING999",
        headers=auth_headers,
        json={"display_name": "Nope"},
    )
    assert missing_dev.status_code == 404

    patch_spoof = await fleet_client.patch(
        "/api/v1/devices/CLXE221260002",
        headers=auth_headers,
        json={"mac_address": "AA:BB:CC:DD:EE:01"},
    )
    assert patch_spoof.status_code == 409

    listed = await fleet_client.get("/api/v1/devices", headers=auth_headers)
    assert listed.status_code == 200
    assert len(listed.json()) == 2


async def test_gate_access_window_crud_bounds_and_adms_timezone_command(
    fleet_client: httpx.AsyncClient,
) -> None:
    """Verify Gate x Time-Window ticket lock, 1..50 ADMS slot bounds, and tab formatting."""
    login = await fleet_client.post(
        "/api/v1/auth/login",
        json={"service_no": "CMD-ADMIN", "password": "CmdAdmin!123"},
    )
    auth_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    await fleet_client.post(
        "/api/v1/devices",
        headers=auth_headers,
        json={
            "serial_number": "PASSGATE01",
            "display_name": "Pass Gate Counter",
            "gate_id": "PASS_SECTION",
            "lane_type": LaneType.PASS_COUNTER.value,
            "operational_mode": DeviceOperationalMode.PASS_GATE_ENROLL_IN.value,
        },
    )

    no_ticket = await fleet_client.post(
        "/api/v1/access-windows",
        headers=auth_headers,
        json={
            "window_code": "CONTRACTOR_DAY",
            "adms_timezone_id": 7,
            "display_name": "0600-2030 Contractor Window",
            "start_time_ist": "06:00:00",
            "end_time_ist": "20:30:00",
            "allowed_weekdays": [0, 1, 2, 3, 4, 5],
            "allowed_gate_ids": ["G2_MAIN", "G3_TECH"],
        },
    )
    assert no_ticket.status_code == 403

    for bad_slot in (0, 51):
        bad_slot_resp = await fleet_client.post(
            "/api/v1/access-windows",
            headers=auth_headers,
            json={
                "window_code": f"BAD_{bad_slot}",
                "adms_timezone_id": bad_slot,
                "display_name": "Invalid Slot",
                "start_time_ist": "08:00:00",
                "end_time_ist": "18:00:00",
                "allowed_weekdays": [0],
                "allowed_gate_ids": ["G2_MAIN"],
            },
        )
        assert bad_slot_resp.status_code == 422

    mint_create = await fleet_client.post(
        "/api/v1/auth/approver-tickets",
        headers=auth_headers,
        json={
            "device_serial": "PASSGATE01",
            "verify_method": "FINGERPRINT",
            "action": APPROVER_ACTION_ACCESS_WINDOW,
        },
    )
    create_ticket = mint_create.json()["ticket"]

    created = await fleet_client.post(
        "/api/v1/access-windows",
        headers={**auth_headers, "X-Approver-Biometric-Ticket": create_ticket},
        json={
            "window_code": "CONTRACTOR_DAY",
            "adms_timezone_id": 7,
            "display_name": "0600-2030 Contractor Window",
            "start_time_ist": "06:00:00",
            "end_time_ist": "20:30:00",
            "allowed_weekdays": [0, 1, 2, 3, 4, 5],
            "allowed_gate_ids": ["G2_MAIN", "G3_TECH"],
        },
    )
    assert created.status_code == 201
    expected_span = (600 << 16) | 2030
    expected_cmd = (
        "C:1:DATA UPDATE timezone\tTimezoneId=7\t"
        f"SunTime1=0\tMonTime1={expected_span}\tTueTime1={expected_span}\t"
        f"WedTime1={expected_span}\tThuTime1={expected_span}\t"
        f"FriTime1={expected_span}\tSatTime1={expected_span}"
    )
    assert created.json()["adms_command_preview"] == expected_cmd

    mint_update = await fleet_client.post(
        "/api/v1/auth/approver-tickets",
        headers=auth_headers,
        json={
            "device_serial": "PASSGATE01",
            "verify_method": "FACE",
            "action": APPROVER_ACTION_ACCESS_WINDOW,
        },
    )
    update_ticket = mint_update.json()["ticket"]

    updated = await fleet_client.patch(
        "/api/v1/access-windows/CONTRACTOR_DAY",
        headers={**auth_headers, "X-Approver-Biometric-Ticket": update_ticket},
        json={
            "adms_timezone_id": 8,
            "display_name": "Updated Day Window",
            "start_time_ist": "07:00:00",
            "end_time_ist": "19:00:00",
            "allowed_weekdays": [0, 1, 2, 3, 4],
            "allowed_gate_ids": ["G2_MAIN"],
            "is_active": False,
        },
    )
    assert updated.status_code == 200
    assert updated.json()["is_active"] is False
    assert updated.json()["adms_timezone_id"] == 8

    replay_win = await fleet_client.patch(
        "/api/v1/access-windows/CONTRACTOR_DAY",
        headers={**auth_headers, "X-Approver-Biometric-Ticket": update_ticket},
        json={"is_active": True},
    )
    assert replay_win.status_code == 409

    mint_dup = await fleet_client.post(
        "/api/v1/auth/approver-tickets",
        headers=auth_headers,
        json={
            "device_serial": "PASSGATE01",
            "verify_method": "FACE",
            "action": APPROVER_ACTION_ACCESS_WINDOW,
        },
    )
    dup_code = await fleet_client.post(
        "/api/v1/access-windows",
        headers={**auth_headers, "X-Approver-Biometric-Ticket": mint_dup.json()["ticket"]},
        json={
            "window_code": "CONTRACTOR_DAY",
            "adms_timezone_id": 9,
            "display_name": "Dup Code",
            "start_time_ist": "07:00:00",
            "end_time_ist": "19:00:00",
            "allowed_weekdays": [0],
            "allowed_gate_ids": ["G2_MAIN"],
        },
    )
    assert dup_code.status_code == 409

    mint_dup_tz = await fleet_client.post(
        "/api/v1/auth/approver-tickets",
        headers=auth_headers,
        json={
            "device_serial": "PASSGATE01",
            "verify_method": "FACE",
            "action": APPROVER_ACTION_ACCESS_WINDOW,
        },
    )
    dup_tz = await fleet_client.post(
        "/api/v1/access-windows",
        headers={**auth_headers, "X-Approver-Biometric-Ticket": mint_dup_tz.json()["ticket"]},
        json={
            "window_code": "OTHER_CODE",
            "adms_timezone_id": 8,
            "display_name": "Dup TZ",
            "start_time_ist": "07:00:00",
            "end_time_ist": "19:00:00",
            "allowed_weekdays": [0],
            "allowed_gate_ids": ["G2_MAIN"],
        },
    )
    assert dup_tz.status_code == 409

    mint_missing = await fleet_client.post(
        "/api/v1/auth/approver-tickets",
        headers=auth_headers,
        json={
            "device_serial": "PASSGATE01",
            "verify_method": "FACE",
            "action": APPROVER_ACTION_ACCESS_WINDOW,
        },
    )
    missing_win = await fleet_client.patch(
        "/api/v1/access-windows/NO_SUCH_WINDOW",
        headers={**auth_headers, "X-Approver-Biometric-Ticket": mint_missing.json()["ticket"]},
        json={"is_active": True},
    )
    assert missing_win.status_code == 404

    listed = await fleet_client.get("/api/v1/access-windows", headers=auth_headers)
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    model_preview = GateAccessWindow(
        window_code="DIRECT",
        adms_timezone_id=1,
        display_name="Direct",
        start_time_ist=time(9, 0),
        end_time_ist=time(17, 0),
        allowed_weekdays=[0],
        allowed_gate_ids=["G2_MAIN"],
        updated_by_service_no="CMD-ADMIN",
    )
    with pytest.raises(ValueError, match="positive 32-bit integer"):
        model_preview.to_adms_timezone_command(0)

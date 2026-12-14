"""Unit tests for encrypted DeviceCommandQueue, AdmsSyncOrchestrator, and Alembic 0006."""

from __future__ import annotations

import base64
import importlib.util
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect, select, text

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.biometric import BiometricCredential
from core_server.models.device import DeviceRecord
from core_server.models.identity import IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.transaction import GateTransaction
from core_server.security.crypto_vault import CryptoVault, VaultIntegrityError
from core_server.services.adms_sync_orchestrator import (
    AdmsSyncOrchestrator,
    AdmsValidationError,
    build_adms_queue_aad_context,
)
from shared_contracts.enums import (
    AdmsCommandVerb,
    BiometricCredentialKind,
    DeviceCommandStatus,
    DeviceOperationalMode,
    EdgeSyncAction,
    EnrollmentModule,
    IdentityStatus,
    LaneType,
    PresenceState,
    PunchDecision,
    ResidencyType,
    StationCategory,
    SystemRole,
    VerificationMethod,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_ACCESS_WINDOW,
    APPROVER_ACTION_DEVICE_MODE,
    APPROVER_ACTION_PASS,
    DeviceCreateRequest,
    EdgeDeviceSyncDirective,
    GatePermissionInput,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture
async def queue_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager, AdmsSyncOrchestrator, CryptoVault]]:
    """Boot Core Server with devices and operators for queue/orchestrator unit tests."""
    db_path = tmp_path / "adms_queue_unit.db"
    settings = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}",
    )
    infra = InfraManager(settings)
    async with infra.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with infra.session_factory() as session:
        session.add_all(
            [
                SystemOperator(
                    service_no="CMD-ADMIN",
                    rank="Gp Capt",
                    full_name="STATION COMMANDER",
                    role=SystemRole.MASTER_ADMIN,
                    password_hash=fast_password_hasher("CmdAdmin!123"),
                    can_approve_passes=True,
                    device_pin=100001,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="FEEDER-01",
                    rank="Sgt",
                    full_name="PASS CLERK",
                    role=SystemRole.DATA_FEEDER,
                    password_hash=fast_password_hasher("Feeder!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="SENTRY-01",
                    rank="Cpl",
                    full_name="GATE SENTRY",
                    role=SystemRole.GATE_SENTRY,
                    password_hash=fast_password_hasher("Sentry!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
            ]
        )
        session.add_all(
            [
                DeviceRecord(
                    serial_number="ESSL-SULUR-001",
                    mac_address="02:43:53:00:00:01",
                    display_name="Pass Gate Counter 1",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PASS_COUNTER,
                    operational_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                    last_known_ip="10.43.10.1",
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-002",
                    mac_address="02:43:53:00:00:02",
                    display_name="Pass Section Admin Desk",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PASS_COUNTER,
                    operational_mode=DeviceOperationalMode.ENROLLMENT_DESK,
                    last_known_ip="10.43.10.2",
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-003",
                    mac_address="02:43:53:00:00:03",
                    display_name="Main Gate - Car Lane 1",
                    gate_id="G2_MAIN",
                    lane_type=LaneType.FOUR_WHEELER,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    last_known_ip="10.43.10.3",
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-015",
                    mac_address="02:43:53:00:00:0F",
                    display_name="Tech Gate - Car Lane 1",
                    gate_id="G5_TECH",
                    lane_type=LaneType.FOUR_WHEELER,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    last_known_ip="10.43.10.15",
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-026",
                    mac_address="02:43:53:00:00:1A",
                    display_name="Tarang Shakti Emergency Gate",
                    gate_id="G7_TARANG",
                    lane_type=LaneType.FOUR_WHEELER,
                    operational_mode=DeviceOperationalMode.DORMANT_STANDBY,
                    last_known_ip="10.43.10.26",
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-027",
                    mac_address="02:43:53:00:00:1B",
                    display_name="DSC QRT Handheld 01",
                    gate_id="G2_MAIN",
                    lane_type=LaneType.QRT_MOBILE,
                    operational_mode=DeviceOperationalMode.HANDHELD_ROAMING,
                    last_known_ip="10.43.10.27",
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SPARE-999",
                    mac_address="02:43:53:00:00:99",
                    display_name="Hot-Swap Spare Main Gate FRT",
                    gate_id="G2_MAIN",
                    lane_type=LaneType.PEDESTRIAN,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    last_known_ip="10.43.10.99",
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-DISABLED-01",
                    mac_address="02:43:53:00:00:98",
                    display_name="Disabled FRT",
                    gate_id="G2_MAIN",
                    lane_type=LaneType.PEDESTRIAN,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    last_known_ip="10.43.10.98",
                    is_enabled=False,
                ),
            ]
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    orchestrator: AdmsSyncOrchestrator = app.state.adms_sync_orchestrator
    vault: CryptoVault = app.state.vault
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield (client, infra, orchestrator, vault)
    finally:
        await infra.close()


async def _login(client: httpx.AsyncClient, service_no: str, password: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": password},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _mint_ticket(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    *,
    action: str = APPROVER_ACTION_PASS,
    device_serial: str = "ESSL-SULUR-001",
) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": device_serial,
            "verify_method": VerificationMethod.FACE.value,
            "action": action,
        },
    )
    assert resp.status_code == 200
    return str(resp.json()["ticket"])


async def test_encrypted_queue_pagination_superseding_stale_recovery_and_acks(
    queue_env: tuple[httpx.AsyncClient, InfraManager, AdmsSyncOrchestrator, CryptoVault],
) -> None:
    """Verify AES-256-GCM at rest, <1.8MB isolation, superseding, stale recovery, and ACKs."""
    client, infra, orchestrator, vault = queue_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    today_ist = datetime.now(_IST_TZ).date()

    # Enroll an active identity with G2_MAIN permission
    t_enroll = await _mint_ticket(client, admin_hdrs)
    enroll_resp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_enroll},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "28491-F",
            "rank_or_title": "Wg Cdr",
            "full_name": "WG CDR SHARMA",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert enroll_resp.status_code == 201
    identity = enroll_resp.json()
    identity_id = UUID(identity["id"])
    pin = int(identity["device_pin"])

    # Upload small BIODATA and large >128KB BIOPHOTO
    small_bio_b64 = base64.b64encode(b"FACE_BIODATA_SAMPLE_" * 10).decode("ascii")
    large_photo_raw = b"\xff\xd8\xff\xe0" + (b"JPEG_PIXEL_BLOCK" * 9_000)
    assert len(large_photo_raw) > 128_000
    large_photo_b64 = base64.b64encode(large_photo_raw).decode("ascii")

    for kind, b64_blob in (
        (BiometricCredentialKind.VISIBLE_FACE_BIODATA, small_bio_b64),
        (BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO, large_photo_b64),
    ):
        t_bio = await _mint_ticket(client, admin_hdrs)
        r_bio = await client.post(
            f"/api/v1/biometrics/identities/{identity_id}/credentials",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_bio},
            json={
                "credential_kind": kind.value,
                "slot_no": 0,
                "template_b64": b64_blob,
                "captured_by_device_serial": "ESSL-SULUR-001",
            },
        )
        assert r_bio.status_code == 200

    async with infra.session_factory() as session:
        # 1. Raw SQL must NEVER contain plaintext base64 blobs
        raw_rows = (
            await session.execute(
                text(
                    "SELECT cmd_id, device_serial, command_verb, status, payload_encrypted "
                    "FROM device_command_queue WHERE device_serial = 'ESSL-SULUR-027' "
                    "ORDER BY cmd_id ASC"
                )
            )
        ).all()
        assert len(raw_rows) >= 3
        for cmd_id, serial, _, _, encrypted_payload in raw_rows:
            assert cmd_id >= 1
            assert serial == "ESSL-SULUR-027"
            assert encrypted_payload.startswith("v1:k1:")
            assert small_bio_b64 not in encrypted_payload
            assert large_photo_b64[:40] not in encrypted_payload

        # Verify wrong AAD fails VaultIntegrityError
        queue_row = (
            await session.execute(
                select(DeviceCommandQueue)
                .where(DeviceCommandQueue.device_serial == "ESSL-SULUR-027")
                .limit(1)
            )
        ).scalar_one()
        with pytest.raises(VaultIntegrityError):
            vault.decrypt_str(
                queue_row.payload_encrypted,
                aad_context=build_adms_queue_aad_context("WRONG-SN", queue_row.command_uid),
            )

        # 2. Enqueue redundant USERINFO updates on offline handheld -> prior PENDING superseded
        await orchestrator.enqueue_command(
            session,
            device_serial="ESSL-SULUR-027",
            identity_id=identity_id,
            command_verb=AdmsCommandVerb.USERINFO_UPSERT,
            raw_body=f"DATA UPDATE USERINFO\tPIN={pin}\tName=OLD",
        )
        await orchestrator.enqueue_command(
            session,
            device_serial="ESSL-SULUR-027",
            identity_id=identity_id,
            command_verb=AdmsCommandVerb.USERINFO_UPSERT,
            raw_body=f"DATA UPDATE USERINFO\tPIN={pin}\tName=NEW",
        )
        superseded_count = len(
            (
                await session.execute(
                    select(DeviceCommandQueue).where(
                        DeviceCommandQueue.device_serial == "ESSL-SULUR-027",
                        DeviceCommandQueue.status == DeviceCommandStatus.SUPERSEDED,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert superseded_count >= 2

        # 3. Verify <1.8MB pagination isolates >128KB BIOPHOTO into its own single-command batch
        t0 = datetime.now(UTC)
        batch1 = await orchestrator.checkout_next_command_batch(
            session,
            "ESSL-SULUR-027",
            t0,
            max_bytes=1_800_000,
            max_items=10,
        )
        assert batch1 != "OK"
        assert "DATA UPDATE BIOPHOTO" not in batch1
        assert "DATA UPDATE BIODATA" in batch1

        batch2 = await orchestrator.checkout_next_command_batch(
            session,
            "ESSL-SULUR-027",
            t0 + timedelta(seconds=2),
            max_bytes=1_800_000,
            max_items=10,
        )
        batch2_lines = batch2.splitlines()
        assert len(batch2_lines) == 1
        assert "DATA UPDATE BIOPHOTO" in batch2_lines[0]
        assert len(batch2.encode("utf-8")) < 1_800_000

        # 4. Stale SENT recovery after 120s
        batch1_cmd_ids = [int(line.split(":", 2)[1]) for line in batch1.splitlines()]
        stale_recheck = await orchestrator.checkout_next_command_batch(
            session,
            "ESSL-SULUR-027",
            t0 + timedelta(seconds=125),
            stale_sent_sec=120,
        )
        rechecked_ids = [int(line.split(":", 2)[1]) for line in stale_recheck.splitlines()]
        assert batch1_cmd_ids[0] in rechecked_ids

        # 5. Terminal -1004 ACK marks FAILED_TERMINAL immediately; 0 marks ACKED_OK
        tz_row = await orchestrator.enqueue_command(
            session,
            device_serial="ESSL-SULUR-003",
            identity_id=None,
            command_verb=AdmsCommandVerb.RAW_ADMIN,
            raw_body="DATA UPDATE timezone\tTimezoneId=1\tMonTime1=52430550",
        )
        await orchestrator.checkout_next_command_batch(session, "ESSL-SULUR-003", t0)
        ack_count = await orchestrator.process_device_cmd_ack(
            session,
            "ESSL-SULUR-003",
            f"ID={tz_row.cmd_id}&Return=-1004&CMD=DATA\nID=0&Return=0&CMD=IGNORED\nbad_line",
            t0 + timedelta(seconds=5),
        )
        assert ack_count == 1
        refreshed_tz = (
            await session.execute(
                select(DeviceCommandQueue).where(DeviceCommandQueue.cmd_id == tz_row.cmd_id)
            )
        ).scalar_one()
        assert refreshed_tz.status is DeviceCommandStatus.FAILED_TERMINAL
        assert refreshed_tz.last_return_code == -1004

        # Transient error retries until max_attempts then marks FAILED_TERMINAL
        transient_row = await orchestrator.enqueue_command(
            session,
            device_serial="ESSL-SULUR-015",
            identity_id=None,
            command_verb=AdmsCommandVerb.DEVICE_INFO,
            raw_body="INFO",
            max_attempts=2,
        )
        await orchestrator.checkout_next_command_batch(session, "ESSL-SULUR-015", t0)
        await orchestrator.process_device_cmd_ack(
            session,
            "ESSL-SULUR-015",
            f"ID={transient_row.cmd_id}&Return=-15106&CMD=INFO",
            t0 + timedelta(seconds=1),
        )
        await session.refresh(transient_row)
        assert transient_row.status is DeviceCommandStatus.PENDING
        await orchestrator.checkout_next_command_batch(
            session,
            "ESSL-SULUR-015",
            t0 + timedelta(seconds=2),
        )
        await orchestrator.process_device_cmd_ack(
            session,
            "ESSL-SULUR-015",
            f"ID={transient_row.cmd_id}&Return=-15106&CMD=INFO",
            t0 + timedelta(seconds=3),
        )
        await session.refresh(transient_row)
        assert DeviceCommandStatus(transient_row.status) is DeviceCommandStatus.FAILED_TERMINAL

        # Stale SENT exhaustion at max_attempts -> FAILED_TERMINAL
        exhaust_row = await orchestrator.enqueue_command(
            session,
            device_serial="ESSL-SULUR-015",
            identity_id=None,
            command_verb=AdmsCommandVerb.DEVICE_INFO,
            raw_body="INFO",
            max_attempts=1,
        )
        await orchestrator.checkout_next_command_batch(session, "ESSL-SULUR-015", t0)
        await orchestrator.checkout_next_command_batch(
            session,
            "ESSL-SULUR-015",
            t0 + timedelta(seconds=200),
            stale_sent_sec=120,
        )
        await session.refresh(exhaust_row)
        assert DeviceCommandStatus(exhaust_row.status) is DeviceCommandStatus.FAILED_TERMINAL

        # Validation guards on enqueue_command & checkout_next_command_batch
        with pytest.raises(AdmsValidationError):
            await orchestrator.enqueue_command(
                session,
                device_serial="ESSL-SULUR-015",
                identity_id=None,
                command_verb=AdmsCommandVerb.RAW_ADMIN,
                raw_body="   ",
            )
        with pytest.raises(AdmsValidationError):
            await orchestrator.checkout_next_command_batch(
                session,
                "ESSL-SULUR-015",
                t0,
                max_bytes=10,
            )

        # apply_edge_directives covers synthetic and DB-backed UPSERT/DELETE
        directives = [
            EdgeDeviceSyncDirective(
                identity_id=identity_id,
                display_pass_code=identity["display_pass_code"],
                device_pin=pin,
                gate_id="G2_MAIN",
                action=EdgeSyncAction.UPSERT_USERINFO,
                adms_command_preview=f"C:1:DATA UPDATE USERINFO\tPIN={pin}\tName=SHARMA",
            ),
            EdgeDeviceSyncDirective(
                identity_id=uuid4(),
                display_pass_code="SYNTH-99",  # noqa: S106
                device_pin=199999,
                gate_id="G5_TECH",
                action=EdgeSyncAction.DELETE_USERINFO,
                adms_command_preview="C:1:DATA DELETE USERINFO\tPIN=199999",
            ),
        ]
        applied = await orchestrator.apply_edge_directives(session, directives)
        assert len(applied) >= 3
        await session.commit()

    # 6. Spare FRT full resync endpoint (with RBAC, ticket, and queued counts)
    t_resync = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_DEVICE_MODE)
    resync_resp = await client.post(
        "/api/v1/adms/devices/ESSL-SPARE-999/resync",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_resync},
    )
    assert resync_resp.status_code == 200, resync_resp.text
    assert resync_resp.json()["serial_number"] == "ESSL-SPARE-999"
    assert resync_resp.json()["queued_commands"] == 5  # USERINFO + BIODATA + BIOPHOTO + SET OPTIONs

    # Verify spare FRT receives commands on /iclock/getrequest.aspx
    spare_poll = await client.get(
        "/iclock/getrequest.aspx",
        params={"SN": "ESSL-SPARE-999"},
    )
    assert spare_poll.status_code == 200
    assert f"DATA UPDATE USERINFO\tPIN={pin}" in spare_poll.text


async def test_adms_admin_and_wire_edge_guards(
    queue_env: tuple[httpx.AsyncClient, InfraManager, AdmsSyncOrchestrator, CryptoVault],
) -> None:
    """Exercise admin endpoints, sentry override, OPERLOG FP/USERPIC, and error paths."""
    client, infra, _, _ = queue_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    feeder_hdrs = await _login(client, "FEEDER-01", "Feeder!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")
    today_ist = datetime.now(_IST_TZ).date()

    # Create a 24h access window for overnight test + standard enrollment
    t_win = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_ACCESS_WINDOW)
    win_resp = await client.post(
        "/api/v1/access-windows",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_win},
        json={
            "window_code": "NIGHT_SHIFT",
            "adms_timezone_id": 2,
            "display_name": "Night Guard 2200-0600",
            "start_time_ist": "22:00:00",
            "end_time_ist": "06:00:00",
            "allowed_weekdays": [0, 1, 2, 3, 4, 5, 6],
            "allowed_gate_ids": ["G2_MAIN"],
        },
    )
    assert win_resp.status_code == 201

    # Enroll user with NIGHT_SHIFT on G2_MAIN
    t_en = await _mint_ticket(client, admin_hdrs)
    en_resp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_en},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.DSC_PERSONNEL.value,
            "service_or_emp_no": "DSC-441",
            "rank_or_title": "Nk",
            "full_name": "NK BALAN",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=365)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN", "window_code": "NIGHT_SHIFT"}],
        },
    )
    assert en_resp.status_code == 201
    dsc = en_resp.json()
    dsc_id = UUID(dsc["id"])
    dsc_pin = int(dsc["device_pin"])

    # Desk latest ticket returns available=False before scan, 404 for unknown desk
    assert (
        await client.get(
            "/api/v1/adms/desks/ESSL-SULUR-001/latest-approver-ticket",
            headers=feeder_hdrs,
        )
    ).json()["available"] is False
    assert (
        await client.get(
            "/api/v1/adms/desks/UNKNOWN-SN/latest-approver-ticket",
            headers=feeder_hdrs,
        )
    ).status_code == 404

    # trigger-enroll validation guards: missing device (404), disabled (422), gate mode (422)
    assert (
        await client.post(
            "/api/v1/adms/devices/UNKNOWN-SN/trigger-enroll",
            headers=admin_hdrs,
            json={"identity_id": str(dsc_id), "bio_type": 9, "slot_no": 0},
        )
    ).status_code == 404
    assert (
        await client.post(
            "/api/v1/adms/devices/ESSL-DISABLED-01/trigger-enroll",
            headers=admin_hdrs,
            json={"identity_id": str(dsc_id), "bio_type": 9, "slot_no": 0},
        )
    ).status_code == 422
    assert (
        await client.post(
            "/api/v1/adms/devices/ESSL-SULUR-003/trigger-enroll",
            headers=admin_hdrs,
            json={"identity_id": str(dsc_id), "bio_type": 9, "slot_no": 0},
        )
    ).status_code == 422
    assert (
        await client.post(
            "/api/v1/adms/devices/ESSL-SULUR-001/trigger-enroll",
            headers=admin_hdrs,
            json={"identity_id": str(uuid4()), "bio_type": 9, "slot_no": 0},
        )
    ).status_code == 404

    # Unregistered / disabled / missing-SN wire requests -> 403
    assert (await client.get("/iclock/cdata", params={"SN": "BOGUS-99"})).status_code == 403
    assert (await client.get("/iclock/cdata")).status_code == 403
    assert (
        await client.get("/iclock/getrequest", params={"SN": "ESSL-DISABLED-01"})
    ).status_code == 403
    assert (
        await client.post("/iclock/devicecmd", params={"SN": "BOGUS-99"}, content="ID=1&Return=0")
    ).status_code == 403
    assert (
        await client.post("/iclock/cdata", params={"SN": "BOGUS-99", "table": "ATTLOG"})
    ).status_code == 403

    # ping / fdata / options return OK
    assert (await client.get("/iclock/ping.aspx", params={"SN": "ESSL-SULUR-003"})).text == "OK"
    assert (
        await client.post("/iclock/fdata.aspx", params={"SN": "ESSL-SULUR-003"}, content="ok")
    ).text == "OK"
    assert (
        await client.post(
            "/iclock/cdata.aspx",
            params={"SN": "ESSL-SULUR-003", "table": "options"},
            content="~MAC=02:43:53:00:00:03\t~Platform=ZAM70_TFT",
        )
    ).text == "OK"

    # ENROLLMENT_DESK ignores regular user punch without flipping presence_state
    desk_punch = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-002", "table": "ATTLOG"},
        content=f"{dsc_pin}\t{today_ist.isoformat()} 23:00:00\t0\t15\t0\t0",
    )
    assert desk_punch.status_code == 200
    assert (await client.get(f"/api/v1/identities/{dsc_id}", headers=admin_hdrs)).json()[
        "presence_state"
    ] == PresenceState.INSIDE.value

    # Overnight window allows 23:15 IST punch on G2_MAIN (toggles INSIDE -> OUTSIDE)
    night_punch = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG", "Stamp": "42"},
        content=f"{dsc_pin}\t{today_ist.isoformat()} 23:15:00\t0\t15\t0\t0",
    )
    assert night_punch.status_code == 200
    assert (await client.get(f"/api/v1/identities/{dsc_id}", headers=admin_hdrs)).json()[
        "presence_state"
    ] == PresenceState.OUTSIDE.value

    # Unknown PIN punch -> queues USERINFO_DELETE
    unk_punch = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
        content=f"999888\t{today_ist.isoformat()} 23:16:00\t0\t15\t0\t0",
    )
    assert unk_punch.status_code == 200
    assert (
        "DATA DELETE USERINFO\tPIN=999888"
        in (await client.get("/iclock/getrequest.aspx", params={"SN": "ESSL-SULUR-003"})).text
    )

    # OPERLOG with FP, USERPIC, OPLOG, USER on Enrollment Desk stores encrypted credentials
    fp_b64 = base64.b64encode(b"FINGERPRINT_MINUTIAE_" * 10).decode("ascii")
    pic_b64 = base64.b64encode(b"USER_AVATAR_JPG_" * 10).decode("ascii")
    oper_resp = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-002", "table": "OPERLOG", "Stamp": "99"},
        content=(
            f"OPLOG 3\t1\t{today_ist.isoformat()} 10:00:00\t0\t0\t0\t0\n"
            f"USER PIN={dsc_pin}\tName=NK BALAN\n"
            f"FP PIN={dsc_pin}\tFID=0\tSize=210\tValid=1\tTMP={fp_b64}\n"
            f"USERPIC PIN={dsc_pin}\tSize=160\tContent={pic_b64}\n"
        ),
    )
    assert oper_resp.status_code == 200
    async with infra.session_factory() as session:
        creds = (
            (
                await session.execute(
                    select(BiometricCredential).where(BiometricCredential.identity_id == dsc_id)
                )
            )
            .scalars()
            .all()
        )
        assert {c.credential_kind for c in creds} == {
            BiometricCredentialKind.FINGERPRINT_TMP,
            BiometricCredentialKind.USER_REFERENCE_PIC,
        }

    # Sentry cooldown override (requires valid ticket, logs SENTRY_OVERRIDE_BIO)
    no_ticket = await client.post(
        "/api/v1/adms/sentry-override",
        headers=sentry_hdrs,
        json={
            "identity_id": str(dsc_id),
            "device_serial": "ESSL-SULUR-003",
            "forced_direction": PresenceState.INSIDE.value,
            "reason_note": "Escorted urgent duty re-entry within 60s",
        },
    )
    assert no_ticket.status_code == 403

    t_override = await _mint_ticket(client, admin_hdrs)
    ok_override = await client.post(
        "/api/v1/adms/sentry-override",
        headers={**sentry_hdrs, "X-Approver-Biometric-Ticket": t_override},
        json={
            "identity_id": str(dsc_id),
            "device_serial": "ESSL-SULUR-003",
            "forced_direction": PresenceState.INSIDE.value,
            "reason_note": "Escorted urgent duty re-entry within 60s",
        },
    )
    assert ok_override.status_code == 200
    ov_data = ok_override.json()
    assert ov_data["resulting_presence"] == PresenceState.INSIDE.value
    assert ov_data["verify_method"] == VerificationMethod.SENTRY_OVERRIDE_BIO.value
    assert ov_data["decision"] == PunchDecision.ACCEPTED_IN.value

    # Expired pass scan -> DENIED_EXPIRED + USERINFO_DELETE
    async with infra.session_factory() as session:
        dsc_row = (
            await session.execute(select(IdentityProfile).where(IdentityProfile.id == dsc_id))
        ).scalar_one()
        dsc_row.status = IdentityStatus.EXPIRED
        await session.commit()

    exp_punch = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG"},
        content=f"{dsc_pin}\t{today_ist.isoformat()} 23:20:00\t0\t15\t0\t0",
    )
    assert exp_punch.status_code == 200
    assert (
        f"DATA DELETE USERINFO\tPIN={dsc_pin}"
        in (await client.get("/iclock/getrequest.aspx", params={"SN": "ESSL-SULUR-003"})).text
    )

    # Queues status endpoint
    queues = await client.get("/api/v1/adms/queues", headers=admin_hdrs)
    assert queues.status_code == 200
    assert len(queues.json()) == 8


async def test_qrt_handheld_gate_scoped_sync_and_rejection(
    queue_env: tuple[httpx.AsyncClient, InfraManager, AdmsSyncOrchestrator, CryptoVault],
) -> None:
    """QRT handhelds assign to real gates (G1-G7), reject QRT_HANDHELD, and sync per gate."""
    client, infra, _, _ = queue_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    today_ist = datetime.now(_IST_TZ).date()

    with pytest.raises(ValidationError, match="QRT_HANDHELD"):
        DeviceCreateRequest(
            serial_number="ESSL-QRT-BAD",
            display_name="Invalid QRT Gate",
            gate_id="QRT_HANDHELD",
            lane_type=LaneType.QRT_MOBILE,
            operational_mode=DeviceOperationalMode.HANDHELD_ROAMING,
        )
    with pytest.raises(ValidationError, match="QRT_HANDHELD"):
        GatePermissionInput(gate_id="QRT_HANDHELD")

    add_qrt = await client.post(
        "/api/v1/devices",
        headers=admin_hdrs,
        json={
            "serial_number": "ESSL-QRT-G5",
            "mac_address": "02:43:53:00:00:55",
            "display_name": "Tech QRT Handheld",
            "gate_id": "G5_TECH",
            "lane_type": LaneType.QRT_MOBILE.value,
            "operational_mode": DeviceOperationalMode.HANDHELD_ROAMING.value,
            "last_known_ip": "10.43.10.55",
        },
    )
    assert add_qrt.status_code == 201, add_qrt.text

    t_en = await _mint_ticket(client, admin_hdrs)
    en_resp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_en},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "QRT-G2-1",
            "rank_or_title": "Sqn Ldr",
            "full_name": "G2 ONLY OFFICER",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=90)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert en_resp.status_code == 201, en_resp.text
    uid = UUID(en_resp.json()["id"])
    pin = int(en_resp.json()["device_pin"])

    async with infra.session_factory() as session:
        g2_qrt_cmds = (
            await session.scalars(
                select(DeviceCommandQueue).where(
                    DeviceCommandQueue.device_serial == "ESSL-SULUR-027",
                    DeviceCommandQueue.identity_id == uid,
                    DeviceCommandQueue.command_verb == AdmsCommandVerb.USERINFO_UPSERT,
                )
            )
        ).all()
        g5_qrt_cmds = (
            await session.scalars(
                select(DeviceCommandQueue).where(
                    DeviceCommandQueue.device_serial == "ESSL-QRT-G5",
                    DeviceCommandQueue.identity_id == uid,
                    DeviceCommandQueue.command_verb == AdmsCommandVerb.USERINFO_UPSERT,
                )
            )
        ).all()
        assert len(g2_qrt_cmds) == 1
        assert len(g5_qrt_cmds) == 0

    # Unauthorized punch on G5 QRT handheld denies G2-only user instead of allowing all gates
    punch_ts = f"{today_ist.isoformat()} 10:00:00"
    r_punch = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-QRT-G5", "table": "ATTLOG"},
        content=f"{pin}\t{punch_ts}\t0\t15\t0\t0",
    )
    assert r_punch.status_code == 200
    async with infra.session_factory() as session:
        tx = (
            await session.scalars(
                select(GateTransaction).where(
                    GateTransaction.device_serial == "ESSL-QRT-G5",
                    GateTransaction.identity_id == uid,
                )
            )
        ).first()
        assert tx is not None
        assert tx.decision is PunchDecision.DENIED_GATE_UNAUTHORIZED

    # Moving ESSL-QRT-G5 to G2_MAIN syncs G2-authorized user onto the handheld
    t_mv = await _mint_ticket(client, admin_hdrs, action=APPROVER_ACTION_DEVICE_MODE)
    r_mv = await client.patch(
        "/api/v1/devices/ESSL-QRT-G5",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_mv},
        json={"gate_id": "G2_MAIN"},
    )
    assert r_mv.status_code == 200, r_mv.text
    async with infra.session_factory() as session:
        synced = (
            await session.scalars(
                select(DeviceCommandQueue).where(
                    DeviceCommandQueue.device_serial == "ESSL-QRT-G5",
                    DeviceCommandQueue.identity_id == uid,
                    DeviceCommandQueue.command_verb == AdmsCommandVerb.USERINFO_UPSERT,
                )
            )
        ).all()
        assert len(synced) >= 1


async def test_fp_command_uses_fingertmp_and_falls_back_to_biodata_on_1004(
    queue_env: tuple[httpx.AsyncClient, InfraManager, AdmsSyncOrchestrator, CryptoVault],
) -> None:
    """Upgrade legacy DATA UPDATE FP to FINGERTMP and fall back to BIODATA Type=1 on -1004."""
    _, infra, orchestrator, _ = queue_env
    t0 = datetime.now(UTC)

    async with infra.session_factory() as session:
        # 1. Already-queued legacy DATA UPDATE FP row is upgraded to FINGERTMP before dispatch
        legacy_row = await orchestrator.enqueue_command(
            session,
            device_serial="ESSL-SULUR-003",
            identity_id=None,
            command_verb=AdmsCommandVerb.FP_UPSERT,
            raw_body="DATA UPDATE FP\tPIN=1007\tFID=6\tSize=9\tValid=1\tTMP=QUJDREVGRw==",
        )
        wire_batch = await orchestrator.checkout_next_command_batch(
            session,
            "ESSL-SULUR-003",
            t0,
        )
        assert (
            f"C:{legacy_row.cmd_id}:DATA UPDATE FINGERTMP\tPIN=1007\tFID=6\t"
            f"Size=12\tValid=1\tTMP=QUJDREVGRw=="
        ) in wire_batch

        # 2. If firmware rejects FINGERTMP with -1004, orchestrator translates to BIODATA Type=1
        await orchestrator.process_device_cmd_ack(
            session,
            "ESSL-SULUR-003",
            f"ID={legacy_row.cmd_id}&Return=-1004&CMD=DATA",
            t0 + timedelta(seconds=2),
        )
        await session.refresh(legacy_row)
        assert legacy_row.status is DeviceCommandStatus.PENDING

        fallback_batch = await orchestrator.checkout_next_command_batch(
            session,
            "ESSL-SULUR-003",
            t0 + timedelta(seconds=3),
        )
        assert (
            f"C:{legacy_row.cmd_id}:DATA UPDATE BIODATA\tPin=1007\tNo=6\tIndex=0\tValid=1\t"
            f"Duress=0\tType=1\tMajorVer=10\tMinorVer=0\tFormat=0\tTmp=QUJDREVGRw=="
        ) in fallback_batch

        # 3. Succeeds if terminal ACKs BIODATA with Return=0
        await orchestrator.process_device_cmd_ack(
            session,
            "ESSL-SULUR-003",
            f"ID={legacy_row.cmd_id}&Return=0&CMD=DATA",
            t0 + timedelta(seconds=4),
        )
        await session.refresh(legacy_row)
        assert DeviceCommandStatus(legacy_row.status) is DeviceCommandStatus.ACKED_OK

        # 4. If BOTH FINGERTMP and BIODATA return -1004, second rejection marks FAILED_TERMINAL
        double_fail_row = await orchestrator.enqueue_command(
            session,
            device_serial="ESSL-SULUR-015",
            identity_id=None,
            command_verb=AdmsCommandVerb.FP_UPSERT,
            raw_body="DATA UPDATE FINGERTMP\tPIN=1008\tFID=1\tSize=8\tValid=1\tTMP=QUJDRA==",
        )
        await orchestrator.checkout_next_command_batch(session, "ESSL-SULUR-015", t0)
        await orchestrator.process_device_cmd_ack(
            session,
            "ESSL-SULUR-015",
            f"ID={double_fail_row.cmd_id}&Return=-1004&CMD=DATA",
            t0 + timedelta(seconds=1),
        )
        await session.refresh(double_fail_row)
        assert double_fail_row.status is DeviceCommandStatus.PENDING

        await orchestrator.checkout_next_command_batch(
            session,
            "ESSL-SULUR-015",
            t0 + timedelta(seconds=2),
        )
        await orchestrator.process_device_cmd_ack(
            session,
            "ESSL-SULUR-015",
            f"ID={double_fail_row.cmd_id}&Return=-1004&CMD=DATA",
            t0 + timedelta(seconds=3),
        )
        await session.refresh(double_fail_row)
        assert DeviceCommandStatus(double_fail_row.status) is DeviceCommandStatus.FAILED_TERMINAL
        assert double_fail_row.last_return_code == -1004


def test_alembic_0006_upgrade_and_downgrade_on_sqlite(tmp_path: Path) -> None:
    """Verify Alembic 0001..0006 upgrade and 0006 downgrade cleanly on SQLite."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    versions_dir = Path(__file__).resolve().parents[2] / "alembic" / "versions"
    filenames = (
        "0001_vault_devices_logs_audit.py",
        "0002_identities_hierarchy_and_permissions.py",
        "0003_lifecycle_reasons_and_qr_version.py",
        "0004_biometrics_visitors_rfid_ba.py",
        "0005_vehicles_documents_and_anpr_logs.py",
        "0006_adms_command_queue.py",
    )
    modules: list[Any] = []
    for idx, fname in enumerate(filenames, start=1):
        spec = importlib.util.spec_from_file_location(f"m000{idx}_t08", versions_dir / fname)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0006.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in modules:
                    mod.upgrade()

            assert "device_command_queue" in set(inspect(conn).get_table_names())

            with Operations.context(ctx):
                modules[-1].downgrade()

            assert "device_command_queue" not in set(inspect(conn).get_table_names())

            with Operations.context(ctx):
                for mod in reversed(modules[:-1]):
                    mod.downgrade()
    finally:
        engine.dispose()


async def test_cancel_enroll_1002_and_1004_ack_transitions_to_superseded(
    queue_env: tuple[httpx.AsyncClient, InfraManager, AdmsSyncOrchestrator, CryptoVault],
) -> None:
    """Benign -1002/-1004 on CANCEL_ENROLL clears queue as SUPERSEDED."""
    _, infra, orchestrator, _ = queue_env
    t0 = datetime(2026, 6, 1, 9, 0, 0, tzinfo=UTC)

    async with infra.session_factory() as session:
        cancel_1002 = await orchestrator.enqueue_command(
            session,
            device_serial="ESSL-SULUR-001",
            identity_id=None,
            command_verb=AdmsCommandVerb.RAW_ADMIN,
            raw_body="CANCEL_ENROLL\tPIN=1001",
            now_utc=t0,
        )
        cancel_1004 = await orchestrator.enqueue_command(
            session,
            device_serial="ESSL-SULUR-001",
            identity_id=None,
            command_verb=AdmsCommandVerb.RAW_ADMIN,
            raw_body="CANCEL_ENROLL\tPIN=1002",
            now_utc=t0,
        )
        unsupported_opt = await orchestrator.enqueue_command(
            session,
            device_serial="ESSL-SULUR-001",
            identity_id=None,
            command_verb=AdmsCommandVerb.RAW_ADMIN,
            raw_body="SET OPTION ReVerifyTime=1",
            now_utc=t0,
        )
        await session.commit()

        await orchestrator.checkout_next_command_batch(session, "ESSL-SULUR-001", t0)
        ack_body = "\n".join(
            [
                f"ID={cancel_1002.cmd_id}&Return=-1002&CMD=CANCEL_ENROLL",
                f"ID={cancel_1004.cmd_id}&Return=-1004&CMD=CANCEL_ENROLL",
                f"ID={unsupported_opt.cmd_id}&Return=-1002&CMD=SET_OPTION",
            ]
        )
        processed = await orchestrator.process_device_cmd_ack(
            session,
            "ESSL-SULUR-001",
            ack_body,
            t0 + timedelta(seconds=2),
        )
        await session.commit()
        assert processed == 3

        await session.refresh(cancel_1002)
        await session.refresh(cancel_1004)
        await session.refresh(unsupported_opt)

        assert DeviceCommandStatus(cancel_1002.status) is DeviceCommandStatus.SUPERSEDED
        assert cancel_1002.last_return_code == -1002
        assert cancel_1002.acked_at is not None

        assert DeviceCommandStatus(cancel_1004.status) is DeviceCommandStatus.SUPERSEDED
        assert cancel_1004.last_return_code == -1004
        assert cancel_1004.acked_at is not None

        assert DeviceCommandStatus(unsupported_opt.status) is DeviceCommandStatus.FAILED_TERMINAL
        assert unsupported_opt.last_return_code == -1002


async def test_gate_frt_pushes_duplicate_interval_options_on_connect_and_cooldown_update(
    queue_env: tuple[httpx.AsyncClient, InfraManager, AdmsSyncOrchestrator, CryptoVault],
) -> None:
    """Gate FRTs push DuplicatePunchInterval/ReVerifyTime options on connect and PATCH."""
    client, _, _, _ = queue_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")

    # Initial handshake on BIDIRECTIONAL_GATE auto-syncs duplicate interval options
    hs_gate = await client.get(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "options": "all"},
    )
    assert hs_gate.status_code == 200
    assert "DuplicatePunchInterval=1" in hs_gate.text

    poll_gate = await client.get(
        "/iclock/getrequest.aspx",
        params={"SN": "ESSL-SULUR-003"},
    )
    assert poll_gate.status_code == 200
    assert "SET OPTION DuplicatePunchInterval=1" in poll_gate.text
    assert "SET OPTION ReVerifyTime=1" in poll_gate.text

    # PASS_GATE_ENROLL_IN must NOT receive gate SET OPTION duplicate lockouts
    hs_desk = await client.get(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-001", "options": "all"},
    )
    assert hs_desk.status_code == 200
    poll_desk = await client.get(
        "/iclock/getrequest.aspx",
        params={"SN": "ESSL-SULUR-001"},
    )
    assert poll_desk.status_code == 200
    assert "SET OPTION DuplicatePunchInterval=" not in poll_desk.text

    # Updating duplicate_cooldown_sec via PATCH pushes updated interval minutes immediately
    patch_resp = await client.patch(
        "/api/v1/devices/ESSL-SULUR-003",
        headers=admin_hdrs,
        json={"duplicate_cooldown_sec": 120},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    assert patch_resp.json()["duplicate_cooldown_sec"] == 120

    hs_after = await client.get(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "options": "all"},
    )
    assert hs_after.status_code == 200
    assert "DuplicatePunchInterval=2" in hs_after.text

    poll_after = await client.get(
        "/iclock/getrequest.aspx",
        params={"SN": "ESSL-SULUR-003"},
    )
    assert poll_after.status_code == 200
    assert "SET OPTION DuplicatePunchInterval=2" in poll_after.text
    assert "SET OPTION ReVerifyTime=2" in poll_after.text


async def test_duplicate_punch_ignored_without_persisting_transaction(
    queue_env: tuple[httpx.AsyncClient, InfraManager, AdmsSyncOrchestrator, CryptoVault],
) -> None:
    """Repeat ADMS punch inside cooldown is ignored without storing DUPLICATE_IGNORED in DB."""
    client, infra, _, _ = queue_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    today_ist = datetime.now(_IST_TZ).date()

    t_en = await _mint_ticket(client, admin_hdrs)
    en_resp = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_en},
        json={
            "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
            "category": StationCategory.IAF_SERVING.value,
            "service_or_emp_no": "DUP-TEST-01",
            "rank_or_title": "Flt Lt",
            "full_name": "NO DUP STORE",
            "residency_type": ResidencyType.INSIDE_QUARTER.value,
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=30)).isoformat(),
            "gate_permissions": [{"gate_id": "G2_MAIN"}],
        },
    )
    assert en_resp.status_code == 201, en_resp.text
    uid = UUID(en_resp.json()["id"])
    pin = int(en_resp.json()["device_pin"])

    future_day = today_ist + timedelta(days=1)
    t0 = datetime(future_day.year, future_day.month, future_day.day, 10, 0, 0, tzinfo=_IST_TZ)
    r1 = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG", "Stamp": "300"},
        content=f"{pin}\t{t0:%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0\n",
    )
    assert r1.status_code == 200
    assert r1.text == "OK: 1"

    r2 = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "ESSL-SULUR-003", "table": "ATTLOG", "Stamp": "301"},
        content=f"{pin}\t{(t0 + timedelta(seconds=20)):%Y-%m-%d %H:%M:%S}\t0\t15\t0\t0\n",
    )
    assert r2.status_code == 200
    assert r2.text == "OK: 1"

    async with infra.session_factory() as session:
        txs = (
            await session.scalars(
                select(GateTransaction)
                .where(GateTransaction.identity_id == uid)
                .order_by(GateTransaction.event_time.asc())
            )
        ).all()
        assert [tx.decision for tx in txs] == [
            PunchDecision.ACCEPTED_IN,
            PunchDecision.ACCEPTED_OUT,
        ]

    daily_resp = await client.get(
        "/api/v1/command/reports/daily-summary",
        headers=admin_hdrs,
        params={"report_date": future_day.isoformat()},
    )
    assert daily_resp.status_code == 200, daily_resp.text
    assert daily_resp.json()["total_duplicate_ignored"] == 0

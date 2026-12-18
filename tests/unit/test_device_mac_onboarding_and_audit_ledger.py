"""Tests for LAN IP-MAC probing, FRT quarantine/approve, gate-swap sync, and audit ledger."""

from __future__ import annotations

import importlib.util
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import create_engine, inspect, select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.device import PendingAdmsDevice
from core_server.models.operator import SystemOperator
from core_server.models.workstation_node import EdgeReconciledEvent
from core_server.security.auth_rbac import hash_password
from core_server.services.network_probe import probe_lan_ip_mac
from shared_contracts.enums import (
    DeviceOperationalMode,
    EdgeOutboxEventKind,
    EnrollmentModule,
    LaneType,
    PresenceState,
    PunchDecision,
    ResidencyType,
    StationCategory,
    SystemRole,
    VerificationMethod,
    WorkstationRole,
)
from shared_contracts.schemas import APPROVER_ACTION_ACCESS_WINDOW, APPROVER_ACTION_DEVICE_MODE

_IST_TZ = ZoneInfo("Asia/Kolkata")


def _has_alembic() -> bool:
    return importlib.util.find_spec("alembic") is not None


@pytest.fixture
async def onboarding_env(tmp_path: Path) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager]]:
    """Create FastAPI test client with MASTER_ADMIN and non-admin operators."""
    db_path = tmp_path / "onboarding_audit.db"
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
                    rank="Wg Cdr",
                    full_name="Station Master Admin",
                    role=SystemRole.MASTER_ADMIN,
                    password_hash=hash_password("CmdAdmin!123"),
                    can_approve_passes=True,
                    device_pin=100001,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="SENTRY-01",
                    rank="Sgt",
                    full_name="Gate Duty Sentry",
                    role=SystemRole.GATE_SENTRY,
                    password_hash=hash_password("Sentry!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
            ]
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield (client, infra)
    finally:
        await infra.close()


async def _login(client: httpx.AsyncClient, service_no: str, password: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _mint_ticket(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    *,
    device_serial: str,
    action: str = APPROVER_ACTION_DEVICE_MODE,
) -> str:
    r = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": device_serial,
            "verify_method": VerificationMethod.FACE.value,
            "action": action,
        },
    )
    assert r.status_code == 200, r.text
    return str(r.json()["ticket"])


@pytest.mark.skipif(not _has_alembic(), reason="alembic package not installed")
def test_alembic_0013_upgrade_downgrade_and_schema_parity(tmp_path: Path) -> None:
    """Verify full Alembic 0001..0013 upgrade, 0013 downgrade, and ORM schema parity."""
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
        "0007_security_watchdog_alerts.py",
        "0008_dynamic_policies_capabilities_and_rules.py",
        "0009_workstation_nodes_and_edge_sync.py",
        "0010_ha_backups_and_standby_telemetry.py",
        "0011_remap_g1_pass_section_verifier_and_docs.py",
        "0012_software_releases_and_rollouts.py",
        "0013_device_mac_onboarding_and_workstation_roles.py",
    )
    modules: list[Any] = []
    for idx, fname in enumerate(filenames, start=1):
        spec = importlib.util.spec_from_file_location(f"m00{idx:02d}_t13", versions_dir / fname)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0013.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in modules:
                    mod.upgrade()

        inspector = inspect(engine)
        tables_at_head = set(inspector.get_table_names())
        assert (
            set(Base.metadata.tables.keys())
            - {
                "dynamic_form_templates",
                "dynamic_form_template_versions",
                "form_field_attachments",
                "pass_card_templates",
                "station_unit_catalog",
                "station_sponsor_type_catalog",
            }
        ).issubset(tables_at_head)
        dev_cols = {c["name"] for c in inspector.get_columns("devices")}
        wks_cols = {c["name"] for c in inspector.get_columns("workstation_nodes")}
        assert {"sync_pending_gate_purge", "sync_updated_at"}.issubset(dev_cols)
        assert {"mac_address", "workstation_role", "is_archived"}.issubset(wks_cols)

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].downgrade()
        assert "pending_adms_devices" not in set(inspect(engine).get_table_names())

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].upgrade()
        assert "pending_adms_devices" in set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


async def test_probe_lan_ip_mac_reads_proc_net_arp_cleanly(tmp_path: Path) -> None:
    """Verify /proc/net/arp parsing resolves MAC without shell injection."""
    arp_file = tmp_path / "arp"
    arp_file.write_text(
        "IP address       HW type     Flags       HW address            Mask     Device\n"
        "192.168.137.20   0x1         0x2         30:56:0f:db:96:1e     *        eno1\n"
        "192.168.137.99   0x1         0x0         00:00:00:00:00:00     *        eno1\n",
        encoding="utf-8",
    )
    res_ok = await probe_lan_ip_mac("192.168.137.20", arp_path=arp_file)
    assert res_ok.ip_address == "192.168.137.20"
    assert res_ok.mac_address == "30:56:0F:DB:96:1E"
    assert res_ok.interface == "eno1"

    res_incomplete = await probe_lan_ip_mac("192.168.137.99", arp_path=arp_file)
    assert res_incomplete.mac_address is None


async def test_adms_pending_quarantine_approve_and_delete(
    onboarding_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Unknown ADMS terminals quarantine in pending_adms_devices until approved or removed."""
    client, infra = onboarding_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")

    # Unknown FRT hits /iclock/cdata -> 403 and quarantined in pending_adms_devices
    r1 = await client.get(
        "/iclock/cdata.aspx",
        params={"SN": "FRT-NEW-202", "options": "all"},
        headers={"X-Forwarded-For": "192.168.137.202"},
    )
    assert r1.status_code == 403
    assert "UNREGISTERED DEVICE" in r1.text

    r2 = await client.get(
        "/iclock/cdata.aspx",
        params={"SN": "FRT-NEW-202", "options": "all"},
        headers={"X-Forwarded-For": "192.168.137.202"},
    )
    assert r2.status_code == 403

    # Non-admin cannot view pending queue or probe MAC
    assert (await client.get("/api/v1/devices/pending", headers=sentry_hdrs)).status_code == 403
    assert (
        await client.post(
            "/api/v1/devices/probe-mac",
            headers=sentry_hdrs,
            json={"ip_address": "192.168.137.202"},
        )
    ).status_code == 403

    pending_resp = await client.get("/api/v1/devices/pending", headers=admin_hdrs)
    assert pending_resp.status_code == 200
    pending_rows = pending_resp.json()
    assert len(pending_rows) == 1
    assert pending_rows[0]["serial_number"] == "FRT-NEW-202"
    assert pending_rows[0]["last_known_ip"] == "192.168.137.202"
    assert pending_rows[0]["seen_count"] == 2

    # Approve pending terminal -> binds MAC/IP/gate/role and clears quarantine
    approve_resp = await client.post(
        "/api/v1/devices/pending/FRT-NEW-202/approve",
        headers=admin_hdrs,
        json={
            "display_name": "Main Gate Entry Lane",
            "gate_id": "G2_MAIN",
            "lane_type": LaneType.FOUR_WHEELER.value,
            "operational_mode": DeviceOperationalMode.BIDIRECTIONAL_GATE.value,
            "last_known_ip": "192.168.137.202",
            "mac_address": "AA:BB:CC:DD:EE:02",
        },
    )
    assert approve_resp.status_code == 201, approve_resp.text
    approved = approve_resp.json()
    assert approved["serial_number"] == "FRT-NEW-202"
    assert approved["mac_address"] == "AA:BB:CC:DD:EE:02"
    assert approved["gate_id"] == "G2_MAIN"

    assert (await client.get("/api/v1/devices/pending", headers=admin_hdrs)).json() == []

    # Handshake now succeeds with 200 OK
    r3 = await client.get(
        "/iclock/cdata.aspx",
        params={"SN": "FRT-NEW-202", "options": "all"},
        headers={"X-Forwarded-For": "192.168.137.202"},
    )
    assert r3.status_code == 200

    # Delete registered terminal cleanly
    del_resp = await client.delete("/api/v1/devices/FRT-NEW-202", headers=admin_hdrs)
    assert del_resp.status_code == 200
    assert del_resp.json()["removed"] is True
    missing_del = await client.delete("/api/v1/devices/FRT-NEW-202", headers=admin_hdrs)
    assert missing_del.status_code == 404

    async with infra.session_factory() as session:
        rem = (await session.execute(select(PendingAdmsDevice))).scalars().all()
        assert rem == []


async def test_battery_frt_gate_swap_purge_resync_barrier(
    onboarding_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Moving an FRT between gates purges old-gate users and holds punches until ACKed."""
    client, infra = onboarding_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")

    # Register Pass Section counter (for tickets) + Battery FRT initially at G3_KADAMPADI
    assert (
        await client.post(
            "/api/v1/devices",
            headers=admin_hdrs,
            json={
                "serial_number": "ESSL-DESK-01",
                "mac_address": "00:11:22:33:44:01",
                "display_name": "Pass Section Counter",
                "gate_id": "PASS_SECTION",
                "lane_type": LaneType.PASS_COUNTER.value,
                "operational_mode": DeviceOperationalMode.PASS_GATE_ENROLL_IN.value,
            },
        )
    ).status_code == 201
    assert (
        await client.post(
            "/api/v1/devices",
            headers=admin_hdrs,
            json={
                "serial_number": "FRT-BATT-01",
                "mac_address": "00:11:22:33:44:99",
                "display_name": "Battery Spare FRT",
                "gate_id": "G3_KADAMPADI",
                "lane_type": LaneType.PEDESTRIAN.value,
                "operational_mode": DeviceOperationalMode.BIDIRECTIONAL_GATE.value,
            },
        )
    ).status_code == 201

    t_win = await _mint_ticket(
        client,
        admin_hdrs,
        device_serial="ESSL-DESK-01",
        action=APPROVER_ACTION_ACCESS_WINDOW,
    )
    assert (
        await client.post(
            "/api/v1/access-windows",
            headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_win},
            json={
                "window_code": "ALL-DAY-TEST",
                "adms_timezone_id": 1,
                "display_name": "24x7 Test Window",
                "start_time_ist": "00:00:00",
                "end_time_ist": "23:59:00",
                "allowed_weekdays": [0, 1, 2, 3, 4, 5, 6],
                "allowed_gate_ids": ["G2_MAIN", "G3_KADAMPADI"],
            },
        )
    ).status_code == 201

    today_ist = datetime.now(_IST_TZ).date()
    t_enroll = await _mint_ticket(
        client,
        admin_hdrs,
        device_serial="ESSL-DESK-01",
        action="PASS_APPROVAL",
    )
    r_id = await client.post(
        "/api/v1/identities",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_enroll},
        json={
            "enrollment_module": EnrollmentModule.CONTRACTOR_INSTITUTIONAL.value,
            "category": StationCategory.MES_WORKER.value,
            "org_prefix": "MES",
            "service_or_emp_no": "777",
            "full_name": "WORKER KADAM",
            "unit_or_org": "MES SULUR",
            "residency_type": ResidencyType.OUTSIDE_CIVIL.value,
            "valid_from": (today_ist - timedelta(days=1)).isoformat(),
            "valid_until": (today_ist + timedelta(days=180)).isoformat(),
            "gate_permissions": [
                {"gate_id": "G3_KADAMPADI", "window_code": "ALL-DAY-TEST"},
            ],
        },
    )
    assert r_id.status_code == 201, r_id.text
    worker = r_id.json()
    worker_id = worker["id"]
    worker_pin = int(worker["device_pin"])
    assert worker["presence_state"] == PresenceState.INSIDE.value

    # Flush initial USERINFO_UPSERT on FRT-BATT-01
    poll_1 = await client.get("/iclock/getrequest.aspx", params={"SN": "FRT-BATT-01"})
    assert poll_1.status_code == 200
    assert f"PIN={worker_pin}" in poll_1.text
    for line in poll_1.text.splitlines():
        if line.startswith("C:"):
            cmd_id = line.split(":", 2)[1]
            ack = await client.post(
                "/iclock/devicecmd.aspx",
                params={"SN": "FRT-BATT-01"},
                content=f"ID={cmd_id}&Return=0&CMD=DATA",
            )
            assert ack.status_code == 200

    # Reassign Battery FRT from G3_KADAMPADI -> G2_MAIN
    swap_resp = await client.patch(
        "/api/v1/devices/FRT-BATT-01",
        headers=admin_hdrs,
        json={"gate_id": "G2_MAIN", "display_name": "Main Gate Battery Temp"},
    )
    assert swap_resp.status_code == 200, swap_resp.text
    assert swap_resp.json()["sync_pending_gate_purge"] is True

    # Attempt ATTLOG punch BEFORE FRT pulls USERINFO_DELETE + ACKs -> MUST be held/denied!
    punch_ts = datetime.now(_IST_TZ).replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")
    blocked_att = await client.post(
        "/iclock/cdata.aspx",
        params={"SN": "FRT-BATT-01", "table": "ATTLOG", "Stamp": "10"},
        content=f"{worker_pin}\t{punch_ts}\t0\t15\t\t0\t0",
    )
    assert blocked_att.status_code == 200

    tx_rows = (
        await client.get(
            "/api/v1/audit/transactions",
            headers=admin_hdrs,
            params={"device_serial": "FRT-BATT-01"},
        )
    ).json()
    assert len(tx_rows) == 1
    assert tx_rows[0]["decision"] == PunchDecision.DENIED_GATE_UNAUTHORIZED.value

    after_blocked_id = (
        await client.get(f"/api/v1/identities/{worker_id}", headers=admin_hdrs)
    ).json()
    assert after_blocked_id["presence_state"] == PresenceState.INSIDE.value

    # Now FRT polls /getrequest -> gets USERINFO_DELETE for old gate worker and ACKs it
    poll_2 = await client.get("/iclock/getrequest.aspx", params={"SN": "FRT-BATT-01"})
    assert poll_2.status_code == 200
    assert f"DATA DELETE USERINFO\tPIN={worker_pin}" in poll_2.text
    for line in poll_2.text.splitlines():
        if line.startswith("C:"):
            cmd_id = line.split(":", 2)[1]
            ack = await client.post(
                "/iclock/devicecmd.aspx",
                params={"SN": "FRT-BATT-01"},
                content=f"ID={cmd_id}&Return=0&CMD=DATA",
            )
            assert ack.status_code == 200

    # Barrier clears automatically once commands are ACKed!
    devs = {
        d["serial_number"]: d
        for d in (await client.get("/api/v1/devices", headers=admin_hdrs)).json()
    }
    assert devs["FRT-BATT-01"]["sync_pending_gate_purge"] is False

    async with infra.session_factory() as session:
        del_cmds = (
            (
                await session.execute(
                    select(DeviceCommandQueue).where(
                        DeviceCommandQueue.device_serial == "FRT-BATT-01"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(del_cmds) >= 2


async def test_workstation_mac_binding_roles_update_and_delete(
    onboarding_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify Workstation 4 roles, MAC spoof block, update, and clean delete/archive."""
    client, infra = onboarding_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")

    assert (
        await client.post(
            "/api/v1/devices",
            headers=admin_hdrs,
            json={
                "serial_number": "ESSL-DESK-WKS",
                "display_name": "Pass Section Counter",
                "gate_id": "PASS_SECTION",
                "lane_type": LaneType.PASS_COUNTER.value,
                "operational_mode": DeviceOperationalMode.PASS_GATE_ENROLL_IN.value,
            },
        )
    ).status_code == 201

    t_reg = await _mint_ticket(client, admin_hdrs, device_serial="ESSL-DESK-WKS")
    reg_resp = await client.post(
        "/api/v1/edge-sync/nodes/register",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_reg},
        json={
            "workstation_code": "WKS-PASS-01",
            "display_name": "Pass Section PC",
            "assigned_gate_id": "PASS_SECTION",
            "lan_ip_address": "192.168.137.20",
            "mac_address": "30:56:0f:db:96:1e",
            "workstation_role": WorkstationRole.PASS_SECTION_WORKSTATION.value,
            "is_hot_standby": False,
        },
    )
    assert reg_resp.status_code == 200, reg_resp.text
    reg_body = reg_resp.json()
    assert reg_body["mac_address"] == "30:56:0F:DB:96:1E"
    assert reg_body["workstation_role"] == WorkstationRole.PASS_SECTION_WORKSTATION.value
    edge_tok = str(reg_body["edge_node_token"])

    # Heartbeat with matching MAC succeeds; spoofed MAC rejected with 403
    hb_ok = await client.post(
        "/api/v1/edge-sync/heartbeat",
        headers={
            "Authorization": f"Bearer {edge_tok}",
            "X-Workstation-MAC": "30:56:0F:DB:96:1E",
        },
        json={"operating_mode": "ONLINE_SYNCED", "outbox_pending_count": 0},
    )
    assert hb_ok.status_code == 200, hb_ok.text

    hb_spoof = await client.post(
        "/api/v1/edge-sync/heartbeat",
        headers={
            "Authorization": f"Bearer {edge_tok}",
            "X-Workstation-MAC": "AA:AA:AA:AA:AA:AA",
        },
        json={"operating_mode": "ONLINE_SYNCED", "outbox_pending_count": 0},
    )
    assert hb_spoof.status_code == 403

    # Update name/location without biometric ticket; changing role requires biometric ticket
    patch_meta = await client.patch(
        "/api/v1/edge-sync/nodes/WKS-PASS-01",
        headers=admin_hdrs,
        json={"display_name": "Main Gate Backup PC", "assigned_gate_id": "G2_MAIN"},
    )
    assert patch_meta.status_code == 200
    assert patch_meta.json()["display_name"] == "Main Gate Backup PC"

    patch_role_no_bio = await client.patch(
        "/api/v1/edge-sync/nodes/WKS-PASS-01",
        headers=admin_hdrs,
        json={"workstation_role": WorkstationRole.DATA_FEEDING_WORKSTATION.value},
    )
    assert patch_role_no_bio.status_code == 403

    t_role = await _mint_ticket(client, admin_hdrs, device_serial="ESSL-DESK-WKS")
    patch_role_ok = await client.patch(
        "/api/v1/edge-sync/nodes/WKS-PASS-01",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_role},
        json={"workstation_role": WorkstationRole.DATA_FEEDING_WORKSTATION.value},
    )
    assert patch_role_ok.status_code == 200
    assert (
        patch_role_ok.json()["workstation_role"] == WorkstationRole.DATA_FEEDING_WORKSTATION.value
    )

    # Delete workstation with NO reconciled events -> hard delete
    del_clean = await client.delete("/api/v1/edge-sync/nodes/WKS-PASS-01", headers=admin_hdrs)
    assert del_clean.status_code == 200
    assert del_clean.json()["archived_for_history"] is False
    assert (await client.get("/api/v1/edge-sync/nodes", headers=admin_hdrs)).json() == []

    # Register second workstation with historical reconciled event -> archived & MAC released
    t_reg2 = await _mint_ticket(client, admin_hdrs, device_serial="ESSL-DESK-WKS")
    r_wks2 = await client.post(
        "/api/v1/edge-sync/nodes/register",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": t_reg2},
        json={
            "workstation_code": "WKS-G5-TECH",
            "display_name": "Tech Gate PC",
            "assigned_gate_id": "G5_TECH",
            "workstation_role": WorkstationRole.TECH_GATE_WORKSTATION.value,
            "mac_address": "11:22:33:44:55:66",
        },
    )
    assert r_wks2.status_code == 200
    wks2_id = r_wks2.json()["node_id"]
    async with infra.session_factory() as session:
        from uuid import UUID

        session.add(
            EdgeReconciledEvent(
                outbox_event_id=uuid4(),
                node_id=UUID(wks2_id),
                workstation_code="WKS-G5-TECH",
                event_kind=EdgeOutboxEventKind.OFFLINE_ADMS_PUNCH,
                gate_id="G5_TECH",
                occurred_at=datetime.now(UTC),
                reconciled_at=datetime.now(UTC),
                result_summary="OK",
            )
        )
        await session.commit()

    del_hist = await client.delete("/api/v1/edge-sync/nodes/WKS-G5-TECH", headers=admin_hdrs)
    assert del_hist.status_code == 200
    assert del_hist.json()["archived_for_history"] is True
    assert (await client.get("/api/v1/edge-sync/nodes", headers=admin_hdrs)).json() == []


async def test_audit_ledger_admin_only_failed_login_and_filters(
    onboarding_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify failed login auditing, MASTER_ADMIN-only ledger access, and category filters."""
    client, _ = onboarding_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    sentry_hdrs = await _login(client, "SENTRY-01", "Sentry!123")

    # Failed login must return 401 and record OPERATOR_LOGIN_FAILED
    bad_login = await client.post(
        "/api/v1/auth/login",
        json={"service_no": "CMD-ADMIN", "password": "WrongPassword99"},
    )
    assert bad_login.status_code == 401

    # Non-admin denied /api/v1/audit/ledger
    assert (await client.get("/api/v1/audit/ledger", headers=sentry_hdrs)).status_code == 403

    # Query MASTER_ADMIN ledger filtered by failed login
    failed_ledger = await client.get(
        "/api/v1/audit/ledger",
        headers=admin_hdrs,
        params={"category": "AUTH", "action_type": "OPERATOR_LOGIN_FAILED"},
    )
    assert failed_ledger.status_code == 200, failed_ledger.text
    body = failed_ledger.json()
    assert body["total_count"] == 1
    assert body["items"][0]["action_type"] == "OPERATOR_LOGIN_FAILED"
    assert body["items"][0]["actor_id"] == "CMD-ADMIN"
    assert body["items"][0]["after_state"]["reason"] == "INVALID_PASSWORD"

    # Perform noisy GET requests and verify they never pollute forensic_audit_ledger
    await client.get("/api/v1/devices", headers=admin_hdrs)
    await client.get("/api/v1/edge-sync/nodes", headers=admin_hdrs)
    all_ledger = (await client.get("/api/v1/audit/ledger", headers=admin_hdrs)).json()
    assert all(
        row["action_type"] in {"OPERATOR_LOGIN", "OPERATOR_LOGIN_FAILED"}
        for row in all_ledger["items"]
    )

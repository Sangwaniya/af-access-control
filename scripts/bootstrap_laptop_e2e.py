"""One-click laptop E2E bench bootstrapper for AFS Sulur Core Server.

Usage:
    python -m scripts.bootstrap_laptop_e2e \
        --sn HHB5262900024 \
        --mac 74:A2:35:B0:01:AC \
        --base-url http://192.168.100.10:8080
"""

from __future__ import annotations

import argparse
import asyncio
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.device import DeviceRecord, GateAccessWindow
from core_server.models.identity import DevicePinAllocator
from core_server.models.operator import SystemOperator
from core_server.models.visitor_rfid import RfidCardInventory
from core_server.security.auth_rbac import TokenService, hash_password, verify_password
from core_server.security.crypto_vault import CryptoVault, VaultIntegrityError
from core_server.services.adms_sync_orchestrator import (
    AdmsSyncOrchestrator,
    build_adms_queue_aad_context,
)
from core_server.services.audit_service import AuditService
from core_server.services.biometric_vault_service import BiometricVaultService
from core_server.services.transaction_logger import TransactionLogger
from core_server.services.visitor_service import VisitorService
from shared_contracts.enums import (
    AdmsCommandVerb,
    DeviceCommandStatus,
    DeviceDockState,
    DeviceOperationalMode,
    LaneType,
    SystemRole,
)
from shared_contracts.schemas import DeviceRegistrySpec

DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///./laptop_e2e.db"
DEFAULT_BASE_URL = "http://127.0.0.1:8080"

ADMIN_SERVICE_NO = "ADMIN-01"
ADMIN_RANK = "WG CDR"
ADMIN_FULL_NAME = "Station Master Admin"
ADMIN_PASSWORD = "Sulur@43Wing"  # noqa: S105
ADMIN_DEVICE_PIN = 100001
ADMIN_FRT_NAME = "ADMIN AUTHORIZER"
MIN_LAST_ALLOCATED_PIN = 100010

BENCH_GATE_ID = "PASS_SECTION"
BENCH_DISPLAY_NAME = "Pass Section Counter 1 (Bench)"
BENCH_COOLDOWN_SEC = 60

ALL_DAY_WINDOW_CODE = "ALL-DAY"
ALL_DAY_TZ_ID = 1
ALL_DAY_DISPLAY_NAME = "24x7 Station All-Day Window"
ALL_DAY_WEEKDAYS: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6)
ALL_DAY_GATES: tuple[str, ...] = ("G1_TRICHY", "G2_MAIN", "G5_TECH")

KIOSK_TTL_DAYS = 30
KIOSK_WORKSTATION_LABEL = "Pass Gate Bench 55-inch TV"

_IST_TZ = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True, slots=True)
class BootstrapSummary:
    """Summary of idempotent laptop E2E bootstrap state and generated URLs."""

    database_url: str
    device_serial: str
    mac_address: str | None
    gate_id: str
    last_allocated_pin: int
    userinfo_command_id: int
    userinfo_command_queued: bool
    rfid_total_cards: int
    rfid_newly_seeded: int
    login_url: str
    wall_url: str
    kiosk_token: str
    kiosk_expires_at: datetime


def resolve_database_url(cli_database_url: str | None = None) -> str:
    """Resolve DATABASE_URL from CLI, environment, custom .env, or SQLite laptop default."""
    if cli_database_url is not None and cli_database_url.strip():
        return cli_database_url.strip()

    env_url = os.environ.get("DATABASE_URL", "").strip()
    if env_url:
        return env_url

    default_pg_url = str(Settings.model_fields["DATABASE_URL"].default)
    dotenv_settings = Settings()
    if dotenv_settings.DATABASE_URL != default_pg_url and dotenv_settings.DATABASE_URL.strip():
        return dotenv_settings.DATABASE_URL.strip()

    return DEFAULT_DATABASE_URL


def _build_admin_userinfo_body(now_utc: datetime) -> str:
    today_ist = now_utc.astimezone(_IST_TZ).date()
    valid_from = min(today_ist, date(2026, 1, 1))
    valid_until = max(today_ist + timedelta(days=1825), date(2031, 12, 31))
    return (
        "DATA UPDATE USERINFO\t"
        f"PIN={ADMIN_DEVICE_PIN}\t"
        f"Name={ADMIN_FRT_NAME}\t"
        "Pri=0\t"
        "Passwd=\t"
        "Card=\t"
        "Grp=1\t"
        "TZ=0000000100000000\t"
        f"StartDatetime={valid_from:%Y%m%d}\t"
        f"EndDatetime={valid_until:%Y%m%d}"
    )


def _command_targets_pin(command_body: str, pin: int) -> bool:
    target = f"PIN={pin}"
    target_lower = f"Pin={pin}"
    for segment in command_body.split("\t"):
        cleaned = segment.strip()
        if cleaned in {target, target_lower} or cleaned.endswith(
            (f" {target}", f" {target_lower}")
        ):
            return True
    return False


async def _seed_admin_operator(session: AsyncSession, now_utc: datetime) -> SystemOperator:
    pin_holder = (
        await session.execute(
            select(SystemOperator).where(SystemOperator.device_pin == ADMIN_DEVICE_PIN).limit(1)
        )
    ).scalar_one_or_none()
    if pin_holder is not None and pin_holder.service_no != ADMIN_SERVICE_NO:
        raise RuntimeError(
            f"device_pin {ADMIN_DEVICE_PIN} is already assigned to operator "
            f"{pin_holder.service_no!r}"
        )

    operator = (
        await session.execute(
            select(SystemOperator).where(SystemOperator.service_no == ADMIN_SERVICE_NO).limit(1)
        )
    ).scalar_one_or_none()

    if operator is None:
        operator = SystemOperator(
            service_no=ADMIN_SERVICE_NO,
            rank=ADMIN_RANK,
            full_name=ADMIN_FULL_NAME,
            role=SystemRole.MASTER_ADMIN,
            password_hash=hash_password(ADMIN_PASSWORD),
            can_approve_passes=True,
            device_pin=ADMIN_DEVICE_PIN,
            is_active=True,
            created_at=now_utc,
        )
        session.add(operator)
    else:
        operator.rank = ADMIN_RANK
        operator.full_name = ADMIN_FULL_NAME
        operator.role = SystemRole.MASTER_ADMIN
        operator.can_approve_passes = True
        operator.device_pin = ADMIN_DEVICE_PIN
        operator.is_active = True
        if not verify_password(ADMIN_PASSWORD, operator.password_hash):
            operator.password_hash = hash_password(ADMIN_PASSWORD)

    await session.flush()
    return operator


async def _ensure_pin_allocator(session: AsyncSession) -> DevicePinAllocator:
    allocator = (
        await session.execute(
            select(DevicePinAllocator).where(DevicePinAllocator.singleton_id == 1).limit(1)
        )
    ).scalar_one_or_none()
    if allocator is None:
        allocator = DevicePinAllocator(
            singleton_id=1,
            last_allocated_pin=MIN_LAST_ALLOCATED_PIN,
        )
        session.add(allocator)
    elif allocator.last_allocated_pin < MIN_LAST_ALLOCATED_PIN:
        allocator.last_allocated_pin = MIN_LAST_ALLOCATED_PIN

    await session.flush()
    return allocator


async def _register_bench_device(
    session: AsyncSession,
    spec: DeviceRegistrySpec,
    now_utc: datetime,
) -> DeviceRecord:
    if spec.mac_address is not None:
        mac_conflict = (
            await session.execute(
                select(DeviceRecord)
                .where(
                    DeviceRecord.mac_address == spec.mac_address,
                    DeviceRecord.serial_number != spec.serial_number,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if mac_conflict is not None:
            raise RuntimeError(
                f"MAC address {spec.mac_address} is already bound to serial "
                f"{mac_conflict.serial_number}"
            )

    device = (
        await session.execute(
            select(DeviceRecord).where(DeviceRecord.serial_number == spec.serial_number).limit(1)
        )
    ).scalar_one_or_none()
    if device is None:
        device = DeviceRecord(
            serial_number=spec.serial_number,
            mac_address=spec.mac_address,
            display_name=spec.display_name,
            gate_id=spec.gate_id,
            lane_type=spec.lane_type,
            operational_mode=spec.operational_mode,
            dock_state=DeviceDockState.OUTDOOR_MOUNTED,
            duplicate_cooldown_sec=spec.duplicate_cooldown_sec,
            is_enabled=True,
            created_at=now_utc,
            updated_at=now_utc,
        )
        session.add(device)
    else:
        if spec.mac_address is not None:
            device.mac_address = spec.mac_address
        device.display_name = spec.display_name
        device.gate_id = spec.gate_id
        device.lane_type = spec.lane_type
        device.operational_mode = spec.operational_mode
        device.duplicate_cooldown_sec = spec.duplicate_cooldown_sec
        device.is_enabled = True
        device.updated_at = now_utc

    await session.flush()
    return device


async def _ensure_admin_userinfo_queued(
    session: AsyncSession,
    *,
    device_serial: str,
    vault: CryptoVault,
    orchestrator: AdmsSyncOrchestrator,
    now_utc: datetime,
) -> tuple[DeviceCommandQueue, bool]:
    existing_rows = (
        (
            await session.execute(
                select(DeviceCommandQueue)
                .where(
                    DeviceCommandQueue.device_serial == device_serial,
                    DeviceCommandQueue.identity_id.is_(None),
                    DeviceCommandQueue.command_verb == AdmsCommandVerb.USERINFO_UPSERT,
                    DeviceCommandQueue.status.in_(
                        [
                            DeviceCommandStatus.PENDING,
                            DeviceCommandStatus.SENT,
                            DeviceCommandStatus.ACKED_OK,
                        ]
                    ),
                )
                .order_by(DeviceCommandQueue.cmd_id.asc())
            )
        )
        .scalars()
        .all()
    )
    for row in existing_rows:
        aad_context = build_adms_queue_aad_context(row.device_serial, row.command_uid)
        try:
            decrypted = vault.decrypt_str(row.payload_encrypted, aad_context=aad_context)
        except VaultIntegrityError:
            continue
        if _command_targets_pin(decrypted, ADMIN_DEVICE_PIN):
            return (row, False)

    queued_row = await orchestrator.enqueue_command(
        session,
        device_serial=device_serial,
        identity_id=None,
        command_verb=AdmsCommandVerb.USERINFO_UPSERT,
        raw_body=_build_admin_userinfo_body(now_utc),
        now_utc=now_utc,
    )
    return (queued_row, True)


async def _seed_all_day_window(session: AsyncSession, now_utc: datetime) -> GateAccessWindow:
    tz_conflict = (
        await session.execute(
            select(GateAccessWindow)
            .where(
                GateAccessWindow.adms_timezone_id == ALL_DAY_TZ_ID,
                GateAccessWindow.window_code != ALL_DAY_WINDOW_CODE,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if tz_conflict is not None:
        raise RuntimeError(
            f"adms_timezone_id {ALL_DAY_TZ_ID} is already assigned to window "
            f"{tz_conflict.window_code!r}"
        )

    window = (
        await session.execute(
            select(GateAccessWindow)
            .where(GateAccessWindow.window_code == ALL_DAY_WINDOW_CODE)
            .limit(1)
        )
    ).scalar_one_or_none()
    if window is None:
        window = GateAccessWindow(
            window_code=ALL_DAY_WINDOW_CODE,
            adms_timezone_id=ALL_DAY_TZ_ID,
            display_name=ALL_DAY_DISPLAY_NAME,
            start_time_ist=time(0, 0),
            end_time_ist=time(23, 59),
            allowed_weekdays=list(ALL_DAY_WEEKDAYS),
            allowed_gate_ids=list(ALL_DAY_GATES),
            is_active=True,
            updated_by_service_no=ADMIN_SERVICE_NO,
            updated_at=now_utc,
        )
        session.add(window)
    else:
        window.adms_timezone_id = ALL_DAY_TZ_ID
        window.display_name = ALL_DAY_DISPLAY_NAME
        window.start_time_ist = time(0, 0)
        window.end_time_ist = time(23, 59)
        window.allowed_weekdays = list(ALL_DAY_WEEKDAYS)
        window.allowed_gate_ids = list(ALL_DAY_GATES)
        window.is_active = True
        window.updated_by_service_no = ADMIN_SERVICE_NO
        window.updated_at = now_utc

    await session.flush()
    return window


async def bootstrap_laptop_e2e(
    *,
    serial_number: str,
    mac_address: str | None,
    base_url: str,
    database_url: str | None = None,
) -> BootstrapSummary:
    """Idempotently initialize schema, admin operator, bench FRT, RFID pool, and kiosk URL."""
    resolved_db_url = resolve_database_url(database_url)
    normalized_base_url = base_url.strip().rstrip("/")
    if not normalized_base_url:
        raise ValueError("base_url must not be blank")

    device_spec = DeviceRegistrySpec(
        serial_number=serial_number,
        mac_address=mac_address,
        display_name=BENCH_DISPLAY_NAME,
        gate_id=BENCH_GATE_ID,
        lane_type=LaneType.PASS_COUNTER,
        operational_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
        duplicate_cooldown_sec=BENCH_COOLDOWN_SEC,
    )

    settings = Settings(DATABASE_URL=resolved_db_url)
    infra = InfraManager(settings)
    vault = CryptoVault.from_settings(settings)
    token_service = TokenService.from_settings(settings)
    audit_service = AuditService(vault)
    tx_logger = TransactionLogger(vault)
    biometric_vault_service = BiometricVaultService(vault=vault, audit_service=audit_service)
    orchestrator = AdmsSyncOrchestrator(
        vault=vault,
        audit_service=audit_service,
        biometric_vault_service=biometric_vault_service,
    )
    visitor_service = VisitorService(
        vault=vault,
        audit_service=audit_service,
        tx_logger=tx_logger,
    )

    try:
        async with infra.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        now_utc = datetime.now(UTC)
        async with infra.session_factory() as session:
            admin_op = await _seed_admin_operator(session, now_utc)
            allocator = await _ensure_pin_allocator(session)
            device = await _register_bench_device(session, device_spec, now_utc)
            cmd_row, cmd_newly_queued = await _ensure_admin_userinfo_queued(
                session,
                device_serial=device.serial_number,
                vault=vault,
                orchestrator=orchestrator,
                now_utc=now_utc,
            )
            await _seed_all_day_window(session, now_utc)

            existing_rfid_count = int(
                (
                    await session.execute(select(func.count(RfidCardInventory.card_number)))
                ).scalar_one()
            )
            if existing_rfid_count < 200:
                admin_token, _ = token_service.issue_operator_token(
                    operator_id=admin_op.id,
                    service_no=admin_op.service_no,
                    rank=admin_op.rank,
                    full_name=admin_op.full_name,
                    role=admin_op.role,
                    can_approve_passes=admin_op.can_approve_passes,
                    now=now_utc,
                )
                admin_principal = token_service.verify_operator_token(admin_token, now=now_utc)
                rfid_resp = await visitor_service.seed_200_station_rfid_cards(
                    session,
                    principal=admin_principal,
                )
                rfid_total_cards = rfid_resp.total_cards
                rfid_newly_seeded = rfid_resp.newly_seeded_count
            else:
                await session.commit()
                rfid_total_cards = existing_rfid_count
                rfid_newly_seeded = 0

            kiosk_token, kiosk_expires_at = token_service.issue_kiosk_display_token(
                gate_id=BENCH_GATE_ID,
                workstation_label=KIOSK_WORKSTATION_LABEL,
                issued_by_operator_id=admin_op.id,
                issued_by_service_no=admin_op.service_no,
                ttl_days=KIOSK_TTL_DAYS,
                now=now_utc,
            )

            return BootstrapSummary(
                database_url=resolved_db_url,
                device_serial=device.serial_number,
                mac_address=device.mac_address,
                gate_id=device.gate_id,
                last_allocated_pin=allocator.last_allocated_pin,
                userinfo_command_id=cmd_row.cmd_id,
                userinfo_command_queued=cmd_newly_queued,
                rfid_total_cards=rfid_total_cards,
                rfid_newly_seeded=rfid_newly_seeded,
                login_url=f"{normalized_base_url}/login",
                wall_url=f"{normalized_base_url}/wall/{BENCH_GATE_ID}?kiosk_token={kiosk_token}",
                kiosk_token=kiosk_token,
                kiosk_expires_at=kiosk_expires_at,
            )
    finally:
        await infra.close()


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Idempotently bootstrap a local laptop E2E database and bench FRT.",
    )
    parser.add_argument(
        "--sn",
        required=True,
        help="Physical eSSL FRT serial number (e.g. HHB5262900024).",
    )
    parser.add_argument(
        "--mac",
        default=None,
        help="Optional eSSL FRT MAC address (e.g. 74:A2:35:B0:01:AC).",
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help=f"Core server base URL for operator and TV Wall links (default: {DEFAULT_BASE_URL}).",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Optional DATABASE_URL override (defaults to env DATABASE_URL or SQLite).",
    )
    return parser.parse_args(argv)


def _print_summary(summary: BootstrapSummary) -> None:
    queue_state = "QUEUED (NEW)" if summary.userinfo_command_queued else "ALREADY QUEUED"
    expires_ist = summary.kiosk_expires_at.astimezone(_IST_TZ).strftime("%Y-%m-%d %H:%M:%S IST")
    print("=" * 72)
    print("AFS SULUR LAPTOP E2E BOOTSTRAP COMPLETE")
    print("=" * 72)
    print(f"Database URL      : {summary.database_url}")
    print(f"Bench Terminal SN : {summary.device_serial} (MAC: {summary.mac_address or 'UNBOUND'})")
    print(f"Gate / Mode       : {summary.gate_id} / PASS_GATE_ENROLL_IN (60s cooldown)")
    print(f"PIN Allocator     : last_allocated_pin={summary.last_allocated_pin} (next=100011+)")
    print(f"FRT Admin Command : cmd_id={summary.userinfo_command_id} ({queue_state})")
    print(f"Access Window     : {ALL_DAY_WINDOW_CODE} (TZ=1, 00:00-23:59, Mon-Sun)")
    print(
        f"RFID Card Pool    : {summary.rfid_total_cards} cards "
        f"(newly seeded: {summary.rfid_newly_seeded})"
    )
    print("-" * 72)
    print(f"Login URL         : {summary.login_url}")
    print(f"Service No        : {ADMIN_SERVICE_NO}")
    print(f"Password          : {ADMIN_PASSWORD}")
    print(f"Operator Profile  : {ADMIN_RANK} {ADMIN_FULL_NAME} (PIN {ADMIN_DEVICE_PIN})")
    print("-" * 72)
    print(f'55" TV Wall URL   : {summary.wall_url}')
    print(f"Kiosk Token Exp   : {expires_ist}")
    print("=" * 72)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for laptop E2E bootstrapper."""
    args = _parse_args(argv)
    summary = asyncio.run(
        bootstrap_laptop_e2e(
            serial_number=args.sn,
            mac_address=args.mac,
            base_url=args.base_url,
            database_url=args.database_url,
        )
    )
    _print_summary(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

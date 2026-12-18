"""Encrypted watermark ADMS command queue orchestrator and fleet fan-out service."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from urllib.parse import parse_qsl
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.biometric import BiometricCredential
from core_server.models.device import DeviceRecord
from core_server.models.identity import IdentityGatePermission, IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.operator_biometric import OperatorBiometricCredential
from core_server.models.visitor_rfid import RfidCardInventory, VisitorPass
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.security.crypto_vault import CryptoVault
from core_server.services.audit_service import AuditService
from core_server.services.biometric_vault_service import (
    BiometricVaultService,
    build_visitor_adms_biometric_raw_commands,
    summarize_visitor_biometrics,
    visitor_zone_allowed_gates,
)
from shared_contracts.enums import (
    AdmsCommandVerb,
    BiometricCredentialKind,
    DeviceCommandStatus,
    DeviceOperationalMode,
    EdgeSyncAction,
    IdentityStatus,
    VisitorPassStatus,
)
from shared_contracts.schemas import (
    ApproverStampRecord,
    BiometricCredentialSummary,
    CancelRemoteEnrollRequest,
    CancelRemoteEnrollResponse,
    DeviceQueueLogEntryResponse,
    EdgeDeviceSyncDirective,
    RemoteEnrollStatusResponse,
    TriggerRemoteEnrollRequest,
    TriggerRemoteEnrollResponse,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_MAX_ADMS_CMD_ID = 2_147_483_647
_LARGE_PHOTO_ISOLATION_BYTES = 128_000
_DEFAULT_MAX_BATCH_BYTES = 1_800_000
_TERMINAL_FATAL_RETURN_CODES = frozenset({-1, -2, -3, -9, -18, -30, -1001, -1002, -1003, -1004})
_ADMS_RETURN_CODE_HINTS: dict[int, str] = {
    -1: "Rejected or cancelled by terminal",
    -2: "Malformed or unsupported ADMS command",
    -3: "Terminal storage error or screen busy in device menu",
    -9: "User PIN or biometric template slot invalid",
    -18: "Terminal biometric capacity full",
    -30: "Invalid ADMS command parameter",
    -1001: "Terminal feature unavailable",
    -1002: "Not supported by terminal firmware",
    -1003: "Access control setting disabled on device",
    -1004: "Command table not supported on this firmware",
    -15106: "Payload exceeded terminal size limit",
}


def describe_adms_return_code(ret_code: int | None) -> str:
    """Return a concise operator-friendly description for an ADMS Return code."""
    if ret_code is None:
        return "No terminal return code recorded"
    if ret_code == 0:
        return "Executed OK (Return=0)"
    hint = _ADMS_RETURN_CODE_HINTS.get(ret_code)
    if hint:
        return f"Return={ret_code} ({hint})"
    return f"Return={ret_code}"


_BIOMETRIC_UPSERT_VERBS = frozenset(
    {
        AdmsCommandVerb.BIODATA_UPSERT,
        AdmsCommandVerb.BIOPHOTO_UPSERT,
        AdmsCommandVerb.FP_UPSERT,
        AdmsCommandVerb.USERPIC_UPSERT,
    }
)
_USERINFO_VERBS = frozenset(
    {
        AdmsCommandVerb.USERINFO_UPSERT,
        AdmsCommandVerb.USERINFO_DELETE,
    }
)
_ALL_IDENTITY_SYNC_VERBS = _USERINFO_VERBS | _BIOMETRIC_UPSERT_VERBS
_DUPLICATE_INTERVAL_OPTION_MODES = frozenset(
    {
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
        DeviceOperationalMode.DEDICATED_ENTRY,
        DeviceOperationalMode.DEDICATED_EXIT,
        DeviceOperationalMode.HANDHELD_ROAMING,
    }
)


def compute_device_duplicate_interval_minutes(duplicate_cooldown_sec: int) -> int:
    """Convert backend second-level duplicate cooldown into integer ADMS option minutes."""
    if duplicate_cooldown_sec <= 0:
        return 0
    return max(1, (duplicate_cooldown_sec + 30) // 60)


class AdmsDeviceNotFoundError(LookupError):
    """Raised when a target hardware terminal serial number is not registered."""


class AdmsIdentityNotFoundError(LookupError):
    """Raised when a target identity record does not exist."""


class AdmsValidationError(ValueError):
    """Raised when device operational mode, PIN, or ADMS batch bounds are invalid."""


class AdmsConflictError(ValueError):
    """Raised when an operation conflicts with identity or terminal lifecycle state."""


def _ensure_aware_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _ensure_aware_utc_opt(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return _ensure_aware_utc(dt)


def _strip_cmd_prefix(command: str) -> str:
    cleaned = command.strip("\r\n")
    if cleaned.startswith("C:"):
        parts = cleaned.split(":", 2)
        if len(parts) == 3:
            return parts[2]
    return cleaned


def _classify_command_verb(raw_body: str) -> AdmsCommandVerb:
    if raw_body.startswith("DATA UPDATE USERINFO"):
        return AdmsCommandVerb.USERINFO_UPSERT
    if raw_body.startswith("DATA DELETE USERINFO"):
        return AdmsCommandVerb.USERINFO_DELETE
    if raw_body.startswith("DATA UPDATE BIODATA"):
        return AdmsCommandVerb.BIODATA_UPSERT
    if raw_body.startswith("DATA UPDATE BIOPHOTO"):
        return AdmsCommandVerb.BIOPHOTO_UPSERT
    if raw_body.startswith(("DATA UPDATE FINGERTMP", "DATA UPDATE FP")):
        return AdmsCommandVerb.FP_UPSERT
    if raw_body.startswith("DATA UPDATE USERPIC"):
        return AdmsCommandVerb.USERPIC_UPSERT
    if raw_body.startswith("ENROLL_BIO"):
        return AdmsCommandVerb.ENROLL_BIO
    if raw_body == "INFO":
        return AdmsCommandVerb.DEVICE_INFO
    return AdmsCommandVerb.RAW_ADMIN


def _parse_int_strict(raw: str) -> int | None:
    stripped = raw.strip()
    if not stripped:
        return None
    digits = stripped[1:] if stripped.startswith(("+", "-")) else stripped
    if not digits.isdigit():
        return None
    return int(stripped)


def _parse_ack_lines(raw_body: str) -> list[tuple[int, int, str]]:
    parsed_rows: list[tuple[int, int, str]] = []
    for line in raw_body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        kv: dict[str, str] = {}
        if "&" in stripped:
            for key, val in parse_qsl(stripped, keep_blank_values=True):
                kv[key.strip()] = val.strip()
        else:
            for token in stripped.split("\t"):
                key, sep, val = token.partition("=")
                if sep:
                    kv[key.strip()] = val.strip()
        if "ID" not in kv or "Return" not in kv:
            continue
        cmd_id = _parse_int_strict(kv["ID"])
        ret_code = _parse_int_strict(kv["Return"])
        if cmd_id is None or ret_code is None:
            continue
        if cmd_id < 1 or cmd_id > _MAX_ADMS_CMD_ID:
            continue
        parsed_rows.append((cmd_id, ret_code, kv.get("CMD", "")))
    return parsed_rows


def build_adms_queue_aad_context(device_serial: str, command_uid: UUID) -> str:
    """Return canonical AES-256-GCM AAD context binding an encrypted queue payload."""
    return f"adms_queue:{device_serial}:{command_uid}"


def is_operator_device_super_admin_active(
    operator: SystemOperator,
    *,
    today_ist: date,
) -> bool:
    """Return True when operator holds an active, unexpired standby Device Super Admin grant."""
    if not operator.is_active or not operator.is_device_super_admin:
        return False
    if operator.device_pin is None:
        return False
    return not (
        operator.device_admin_valid_until is not None
        and operator.device_admin_valid_until < today_ist
    )


def _format_operator_userinfo_command(operator: SystemOperator) -> str:
    clean_name = " ".join(f"{operator.rank} {operator.full_name}".split())[:24]
    return (
        f"DATA UPDATE USERINFO\t"
        f"PIN={operator.device_pin}\t"
        f"Name={clean_name}\t"
        f"Pri=14\t"
        f"Passwd=\t"
        f"Card=\t"
        f"Grp=1\t"
        f"TZ=0000000100000000"
    )


def _format_delete_bio_command(pin: int, kind: BiometricCredentialKind, slot_no: int) -> str:
    if kind is BiometricCredentialKind.VISIBLE_FACE_BIODATA:
        return f"DATA DELETE BIODATA\tPin={pin}\tType=9"
    if kind is BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO:
        return f"DATA DELETE BIOPHOTO\tPIN={pin}\tType=9"
    if kind is BiometricCredentialKind.FINGERPRINT_TMP:
        return f"DATA DELETE FINGERTMP\tPIN={pin}\tFID={slot_no}"
    return f"DATA DELETE USERPIC\tPIN={pin}"


def _parse_tab_kv_after_prefixes(
    body: str,
    prefixes: tuple[str, ...],
) -> dict[str, str] | None:
    """Parse tab-separated Key=Value pairs following any matching ADMS command prefix."""
    for prefix in prefixes:
        if body.startswith(prefix):
            rest = body[len(prefix) :]
            fields: dict[str, str] = {}
            for seg in rest.split("\t"):
                key, sep, val = seg.partition("=")
                if sep and key.strip():
                    fields[key.strip()] = val.strip()
            return fields
    return None


def _upgrade_legacy_fp_command(body: str) -> str | None:
    """Normalize queued legacy DATA UPDATE/DELETE FP commands to FINGERTMP."""
    upd_fields = _parse_tab_kv_after_prefixes(body, ("DATA UPDATE FP\t", "DATA UPDATE FP "))
    if upd_fields is not None:
        pin = upd_fields.get("PIN") or upd_fields.get("Pin") or ""
        tmp = upd_fields.get("TMP") or upd_fields.get("Tmp") or ""
        if not pin or not tmp:
            return None
        fid = upd_fields.get("FID") or upd_fields.get("No") or "0"
        valid = upd_fields.get("Valid") or "1"
        return (
            f"DATA UPDATE FINGERTMP\t"
            f"PIN={pin}\tFID={fid}\tSize={len(tmp)}\tValid={valid}\tTMP={tmp}"
        )

    del_fields = _parse_tab_kv_after_prefixes(body, ("DATA DELETE FP\t", "DATA DELETE FP "))
    if del_fields is not None:
        pin = del_fields.get("PIN") or del_fields.get("Pin") or ""
        if not pin:
            return None
        del_fid = del_fields.get("FID") or del_fields.get("No")
        if del_fid is not None and del_fid != "":
            return f"DATA DELETE FINGERTMP\tPIN={pin}\tFID={del_fid}"
        return f"DATA DELETE FINGERTMP\tPIN={pin}"

    return None


def _fallback_fp_command_on_1004(body: str) -> str | None:
    """Translate -1004 rejected FINGERTMP/legacy FP commands to the next supported dialect."""
    upgraded = _upgrade_legacy_fp_command(body)
    if upgraded is not None:
        return upgraded

    upd_fields = _parse_tab_kv_after_prefixes(
        body, ("DATA UPDATE FINGERTMP\t", "DATA UPDATE FINGERTMP ")
    )
    if upd_fields is not None:
        pin = upd_fields.get("PIN") or upd_fields.get("Pin") or ""
        tmp = upd_fields.get("TMP") or upd_fields.get("Tmp") or ""
        if not pin or not tmp:
            return None
        fid = upd_fields.get("FID") or upd_fields.get("No") or "0"
        valid = upd_fields.get("Valid") or "1"
        return (
            f"DATA UPDATE BIODATA\t"
            f"Pin={pin}\tNo={fid}\tIndex=0\tValid={valid}\t"
            f"Duress=0\tType=1\tMajorVer=10\tMinorVer=0\tFormat=0\tTmp={tmp}"
        )

    del_fields = _parse_tab_kv_after_prefixes(
        body, ("DATA DELETE FINGERTMP\t", "DATA DELETE FINGERTMP ")
    )
    if del_fields is not None:
        pin = del_fields.get("PIN") or del_fields.get("Pin") or ""
        if not pin:
            return None
        del_fid = del_fields.get("FID") or del_fields.get("No")
        if del_fid is not None and del_fid != "":
            return f"DATA DELETE BIODATA\tPin={pin}\tType=1\tNo={del_fid}"
        return f"DATA DELETE BIODATA\tPin={pin}\tType=1"

    return None


class AdmsSyncOrchestrator:
    """Encrypts, queues, deduplicates, paginates, and fans out ADMS terminal commands."""

    def __init__(
        self,
        *,
        vault: CryptoVault,
        audit_service: AuditService,
        biometric_vault_service: BiometricVaultService,
    ) -> None:
        self._vault = vault
        self._audit_service = audit_service
        self._biometric_vault_service = biometric_vault_service

    async def enqueue_command(
        self,
        session: AsyncSession,
        *,
        device_serial: str,
        identity_id: UUID | None,
        command_verb: AdmsCommandVerb,
        raw_body: str,
        max_attempts: int = 5,
        now_utc: datetime | None = None,
    ) -> DeviceCommandQueue:
        """Encrypt a raw ADMS command at rest and enqueue it with superseding guard."""
        norm_serial = device_serial.strip().upper()
        body = _strip_cmd_prefix(raw_body)
        if not body.strip():
            raise AdmsValidationError("ADMS command body must not be empty")

        if identity_id is not None and command_verb in _USERINFO_VERBS:
            verbs_to_supersede = (
                _ALL_IDENTITY_SYNC_VERBS
                if command_verb is AdmsCommandVerb.USERINFO_DELETE
                else _USERINFO_VERBS
            )
            await session.execute(
                update(DeviceCommandQueue)
                .where(
                    DeviceCommandQueue.device_serial == norm_serial,
                    DeviceCommandQueue.identity_id == identity_id,
                    DeviceCommandQueue.status == DeviceCommandStatus.PENDING,
                    DeviceCommandQueue.command_verb.in_(verbs_to_supersede),
                )
                .values(status=DeviceCommandStatus.SUPERSEDED)
            )

        command_uid = uuid4()
        aad_context = build_adms_queue_aad_context(norm_serial, command_uid)
        payload_encrypted = self._vault.encrypt_str(body, aad_context=aad_context)
        payload_byte_size = len(body.encode("utf-8"))
        queued_ts = _ensure_aware_utc(now_utc) if now_utc is not None else datetime.now(UTC)

        row = DeviceCommandQueue(
            command_uid=command_uid,
            device_serial=norm_serial,
            identity_id=identity_id,
            command_verb=command_verb,
            payload_encrypted=payload_encrypted,
            payload_byte_size=payload_byte_size,
            status=DeviceCommandStatus.PENDING,
            attempt_count=0,
            max_attempts=max_attempts,
            queued_at=queued_ts,
        )
        session.add(row)
        await session.flush()
        return row

    async def _supersede_pending_biometrics(
        self,
        session: AsyncSession,
        *,
        device_serial: str,
        identity_id: UUID,
    ) -> None:
        await session.execute(
            update(DeviceCommandQueue)
            .where(
                DeviceCommandQueue.device_serial == device_serial.strip().upper(),
                DeviceCommandQueue.identity_id == identity_id,
                DeviceCommandQueue.status == DeviceCommandStatus.PENDING,
                DeviceCommandQueue.command_verb.in_(_BIOMETRIC_UPSERT_VERBS),
            )
            .values(status=DeviceCommandStatus.SUPERSEDED)
        )

    async def _supersede_pending_enroll_commands(
        self,
        session: AsyncSession,
        *,
        device_serial: str,
    ) -> None:
        await session.execute(
            update(DeviceCommandQueue)
            .where(
                DeviceCommandQueue.device_serial == device_serial.strip().upper(),
                DeviceCommandQueue.command_verb == AdmsCommandVerb.ENROLL_BIO,
                DeviceCommandQueue.status.in_(
                    [DeviceCommandStatus.PENDING, DeviceCommandStatus.SENT]
                ),
            )
            .values(status=DeviceCommandStatus.SUPERSEDED)
        )

    async def _extract_operator_biometric_raw_commands(
        self,
        session: AsyncSession,
        operator_id: UUID,
    ) -> list[tuple[AdmsCommandVerb, str]]:
        full_cmds = await self._biometric_vault_service.build_operator_adms_commands(
            session,
            operator_id,
            starting_cmd_id=1,
        )
        raw_commands: list[tuple[AdmsCommandVerb, str]] = []
        for full_cmd in full_cmds:
            raw_body = _strip_cmd_prefix(full_cmd)
            raw_commands.append((_classify_command_verb(raw_body), raw_body))
        return raw_commands

    async def _enqueue_operators_for_desk_device(
        self,
        session: AsyncSession,
        *,
        device_serial: str,
        now_utc: datetime | None = None,
    ) -> int:
        effective_now = _ensure_aware_utc(now_utc) if now_utc is not None else datetime.now(UTC)
        today_ist = effective_now.astimezone(_IST_TZ).date()
        candidate_ops = (
            (
                await session.execute(
                    select(SystemOperator).where(
                        SystemOperator.is_active.is_(True),
                        SystemOperator.device_pin.is_not(None),
                        or_(
                            SystemOperator.can_approve_passes.is_(True),
                            SystemOperator.is_device_super_admin.is_(True),
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        queued = 0
        for op in candidate_ops:
            if not op.can_approve_passes and not is_operator_device_super_admin_active(
                op, today_ist=today_ist
            ):
                continue
            await self.enqueue_command(
                session,
                device_serial=device_serial,
                identity_id=None,
                command_verb=AdmsCommandVerb.USERINFO_UPSERT,
                raw_body=_format_operator_userinfo_command(op),
                now_utc=now_utc,
            )
            queued += 1
            for bio_verb, bio_body in await self._extract_operator_biometric_raw_commands(
                session, op.id
            ):
                await self.enqueue_command(
                    session,
                    device_serial=device_serial,
                    identity_id=None,
                    command_verb=bio_verb,
                    raw_body=bio_body,
                    now_utc=now_utc,
                )
                queued += 1
        return queued

    async def _enqueue_standby_super_admins_for_device(
        self,
        session: AsyncSession,
        *,
        device_serial: str,
        now_utc: datetime | None = None,
    ) -> int:
        effective_now = _ensure_aware_utc(now_utc) if now_utc is not None else datetime.now(UTC)
        today_ist = effective_now.astimezone(_IST_TZ).date()
        standby_ops = (
            (
                await session.execute(
                    select(SystemOperator).where(
                        SystemOperator.is_active.is_(True),
                        SystemOperator.is_device_super_admin.is_(True),
                        SystemOperator.device_pin.is_not(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        queued = 0
        for op in standby_ops:
            if not is_operator_device_super_admin_active(op, today_ist=today_ist):
                continue
            await self.enqueue_command(
                session,
                device_serial=device_serial,
                identity_id=None,
                command_verb=AdmsCommandVerb.USERINFO_UPSERT,
                raw_body=_format_operator_userinfo_command(op),
                now_utc=now_utc,
            )
            queued += 1
            for bio_verb, bio_body in await self._extract_operator_biometric_raw_commands(
                session, op.id
            ):
                await self.enqueue_command(
                    session,
                    device_serial=device_serial,
                    identity_id=None,
                    command_verb=bio_verb,
                    raw_body=bio_body,
                    now_utc=now_utc,
                )
                queued += 1
        return queued

    async def sync_operator_to_desk_devices(
        self,
        session: AsyncSession,
        operator_id: UUID,
        *,
        exclude_serial: str | None = None,
    ) -> int:
        """Push Pri=14 USERINFO + biometrics to desk FRTs (plus gates if Standby Admin)."""
        operator = (
            await session.execute(
                select(SystemOperator).where(SystemOperator.id == operator_id).limit(1)
            )
        ).scalar_one_or_none()
        if operator is None or not operator.is_active or operator.device_pin is None:
            return 0

        today_ist = datetime.now(UTC).astimezone(_IST_TZ).date()
        standby_active = is_operator_device_super_admin_active(operator, today_ist=today_ist)
        approver_active = bool(operator.can_approve_passes)
        if not standby_active and not approver_active:
            return 0

        stmt = select(DeviceRecord).where(DeviceRecord.is_enabled.is_(True))
        if standby_active:
            stmt = stmt.where(
                DeviceRecord.operational_mode != DeviceOperationalMode.DORMANT_STANDBY
            )
        else:
            stmt = stmt.where(
                DeviceRecord.operational_mode.in_(
                    [
                        DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                        DeviceOperationalMode.ENROLLMENT_DESK,
                    ]
                )
            )

        target_devices = (await session.execute(stmt)).scalars().all()
        if not target_devices:
            return 0

        bio_commands = await self._extract_operator_biometric_raw_commands(session, operator.id)
        exclude_norm = exclude_serial.strip().upper() if exclude_serial else None
        queued = 0
        for dev in target_devices:
            if exclude_norm and dev.serial_number == exclude_norm:
                continue
            await self.enqueue_command(
                session,
                device_serial=dev.serial_number,
                identity_id=None,
                command_verb=AdmsCommandVerb.USERINFO_UPSERT,
                raw_body=_format_operator_userinfo_command(operator),
            )
            queued += 1
            for bio_verb, bio_body in bio_commands:
                await self.enqueue_command(
                    session,
                    device_serial=dev.serial_number,
                    identity_id=None,
                    command_verb=bio_verb,
                    raw_body=bio_body,
                )
                queued += 1
        return queued

    async def revoke_operator_from_devices(
        self,
        session: AsyncSession,
        *,
        operator: SystemOperator,
        keep_on_desks: bool = False,
        now_utc: datetime | None = None,
    ) -> int:
        """Queue USERINFO_DELETE for an operator PIN across gate (and optionally desk) FRTs."""
        if operator.device_pin is None:
            return 0
        stmt = select(DeviceRecord).where(DeviceRecord.is_enabled.is_(True))
        if keep_on_desks:
            stmt = stmt.where(
                DeviceRecord.operational_mode.notin_(
                    [
                        DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                        DeviceOperationalMode.ENROLLMENT_DESK,
                    ]
                )
            )
        devices = (await session.execute(stmt)).scalars().all()
        queued = 0
        delete_body = f"DATA DELETE USERINFO\tPIN={operator.device_pin}"
        for dev in devices:
            await self.enqueue_command(
                session,
                device_serial=dev.serial_number,
                identity_id=None,
                command_verb=AdmsCommandVerb.USERINFO_DELETE,
                raw_body=delete_body,
                now_utc=now_utc,
            )
            queued += 1
        return queued

    async def _extract_biometric_raw_commands(
        self,
        session: AsyncSession,
        identity_id: UUID,
    ) -> list[tuple[AdmsCommandVerb, str]]:
        sync_resp = await self._biometric_vault_service.build_adms_sync_response(
            session,
            identity_id,
            starting_cmd_id=1,
            max_batch_bytes=2_000_000,
        )
        raw_commands: list[tuple[AdmsCommandVerb, str]] = []
        for batch in sync_resp.batches:
            for full_cmd in batch:
                raw_body = _strip_cmd_prefix(full_cmd)
                verb = _classify_command_verb(raw_body)
                raw_commands.append((verb, raw_body))
        return raw_commands

    async def _enqueue_identity_upsert_for_device(
        self,
        session: AsyncSession,
        *,
        device_serial: str,
        identity: IdentityProfile,
        bio_commands: Sequence[tuple[AdmsCommandVerb, str]],
    ) -> list[DeviceCommandQueue]:
        userinfo_body = _strip_cmd_prefix(identity.to_adms_userinfo_command(1))
        queued: list[DeviceCommandQueue] = [
            await self.enqueue_command(
                session,
                device_serial=device_serial,
                identity_id=identity.id,
                command_verb=AdmsCommandVerb.USERINFO_UPSERT,
                raw_body=userinfo_body,
            )
        ]
        await self._supersede_pending_biometrics(
            session,
            device_serial=device_serial,
            identity_id=identity.id,
        )
        for bio_verb, bio_body in bio_commands:
            queued.append(
                await self.enqueue_command(
                    session,
                    device_serial=device_serial,
                    identity_id=identity.id,
                    command_verb=bio_verb,
                    raw_body=bio_body,
                )
            )
        return queued

    async def _load_enabled_sync_devices(
        self,
        session: AsyncSession,
    ) -> tuple[list[DeviceRecord], list[DeviceRecord]]:
        stmt = (
            select(DeviceRecord)
            .where(
                DeviceRecord.is_enabled.is_(True),
                DeviceRecord.operational_mode.notin_(
                    [
                        DeviceOperationalMode.ENROLLMENT_DESK,
                        DeviceOperationalMode.DORMANT_STANDBY,
                    ]
                ),
            )
            .order_by(DeviceRecord.gate_id.asc(), DeviceRecord.serial_number.asc())
        )
        devices = list((await session.execute(stmt)).scalars().all())
        return (devices, [])

    async def _gates_with_active_prior_userinfo(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
        gate_devices: Sequence[DeviceRecord],
    ) -> set[str]:
        bidir_serials = [
            d.serial_number
            for d in gate_devices
            if d.operational_mode
            in {
                DeviceOperationalMode.BIDIRECTIONAL_GATE,
                DeviceOperationalMode.DEDICATED_ENTRY,
                DeviceOperationalMode.DEDICATED_EXIT,
                DeviceOperationalMode.HANDHELD_ROAMING,
            }
        ]
        if not bidir_serials:
            return set()
        stmt = (
            select(DeviceCommandQueue)
            .where(
                DeviceCommandQueue.identity_id == identity_id,
                DeviceCommandQueue.device_serial.in_(bidir_serials),
                DeviceCommandQueue.command_verb.in_(_USERINFO_VERBS),
                DeviceCommandQueue.status != DeviceCommandStatus.SUPERSEDED,
            )
            .order_by(DeviceCommandQueue.cmd_id.desc())
        )
        rows = (await session.execute(stmt)).scalars().all()
        latest_by_serial: dict[str, AdmsCommandVerb] = {}
        for row in rows:
            if row.device_serial not in latest_by_serial:
                latest_by_serial[row.device_serial] = row.command_verb
        return {
            serial
            for serial, verb in latest_by_serial.items()
            if verb is AdmsCommandVerb.USERINFO_UPSERT
        }

    async def _enqueue_visitor_upsert_for_device(
        self,
        session: AsyncSession,
        *,
        device_serial: str,
        visitor_pass: VisitorPass,
        card_hex: str = "",
        bio_commands: Sequence[tuple[AdmsCommandVerb, str]] = (),
        now_utc: datetime | None = None,
    ) -> list[DeviceCommandQueue]:
        if visitor_pass.device_pin is None or visitor_pass.device_pin < 1:
            return []
        safe_name = " ".join(visitor_pass.visitor_full_name.split())[:24]
        valid_from_ist = _ensure_aware_utc(visitor_pass.valid_from).astimezone(_IST_TZ)
        valid_until_ist = _ensure_aware_utc(visitor_pass.valid_until).astimezone(_IST_TZ)
        userinfo_body = (
            f"DATA UPDATE USERINFO\t"
            f"PIN={visitor_pass.device_pin}\t"
            f"Name={safe_name}\t"
            f"Pri=0\t"
            f"Passwd=\t"
            f"Card={card_hex}\t"
            f"Grp=1\t"
            f"TZ=0000000100000000\t"
            f"StartDatetime={valid_from_ist:%Y%m%d}\t"
            f"EndDatetime={valid_until_ist:%Y%m%d}"
        )
        rows: list[DeviceCommandQueue] = [
            await self.enqueue_command(
                session,
                device_serial=device_serial,
                identity_id=None,
                command_verb=AdmsCommandVerb.USERINFO_UPSERT,
                raw_body=userinfo_body,
                now_utc=now_utc,
            )
        ]
        for verb, raw_cmd in bio_commands:
            rows.append(
                await self.enqueue_command(
                    session,
                    device_serial=device_serial,
                    identity_id=None,
                    command_verb=verb,
                    raw_body=raw_cmd,
                    now_utc=now_utc,
                )
            )
        return rows

    async def enqueue_delete_visitor_pin(
        self,
        session: AsyncSession,
        *,
        device_pin: int | None,
        now_utc: datetime | None = None,
    ) -> int:
        """Queue DATA DELETE USERINFO for an expired, checked-out, or revoked visitor PIN."""
        if device_pin is None or device_pin < 1:
            return 0
        devices = (
            (await session.execute(select(DeviceRecord).where(DeviceRecord.is_enabled.is_(True))))
            .scalars()
            .all()
        )
        queued = 0
        delete_body = f"DATA DELETE USERINFO\tPIN={device_pin}"
        for device in devices:
            await self.enqueue_command(
                session,
                device_serial=device.serial_number,
                identity_id=None,
                command_verb=AdmsCommandVerb.USERINFO_DELETE,
                raw_body=delete_body,
                now_utc=now_utc,
            )
            queued += 1
        return queued

    async def sync_visitor_to_authorized_devices(
        self,
        session: AsyncSession,
        visitor_pass_id: UUID,
    ) -> list[DeviceCommandQueue]:
        """Fan out VisitorPass USERINFO + captured biometrics or USERINFO_DELETE across FRTs."""
        visitor_pass = (
            await session.execute(
                select(VisitorPass).where(VisitorPass.id == visitor_pass_id).limit(1)
            )
        ).scalar_one_or_none()
        if visitor_pass is None or visitor_pass.device_pin is None:
            return []

        devices = (
            (
                await session.execute(
                    select(DeviceRecord)
                    .where(
                        DeviceRecord.is_enabled.is_(True),
                        DeviceRecord.operational_mode != DeviceOperationalMode.DORMANT_STANDBY,
                    )
                    .order_by(DeviceRecord.gate_id.asc(), DeviceRecord.serial_number.asc())
                )
            )
            .scalars()
            .all()
        )
        if not devices:
            return []

        now_utc = datetime.now(UTC)
        is_live_active = (
            visitor_pass.status
            in {VisitorPassStatus.CHECKED_IN_ACTIVE, VisitorPassStatus.OVERSTAY_ALERT}
            and _ensure_aware_utc(visitor_pass.valid_until) >= now_utc
        )
        delete_body = f"DATA DELETE USERINFO\tPIN={visitor_pass.device_pin}"
        if not is_live_active:
            enqueued: list[DeviceCommandQueue] = []
            for device in devices:
                enqueued.append(
                    await self.enqueue_command(
                        session,
                        device_serial=device.serial_number,
                        identity_id=None,
                        command_verb=AdmsCommandVerb.USERINFO_DELETE,
                        raw_body=delete_body,
                        now_utc=now_utc,
                    )
                )
            return enqueued

        card_hex = ""
        if visitor_pass.rfid_card_number is not None:
            card_row = (
                await session.execute(
                    select(RfidCardInventory.hardware_rfid_uid)
                    .where(RfidCardInventory.card_number == visitor_pass.rfid_card_number)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if card_row:
                card_hex = str(card_row)

        raw_bio_strs = build_visitor_adms_biometric_raw_commands(self._vault, visitor_pass)
        bio_commands = [(_classify_command_verb(cmd), cmd) for cmd in raw_bio_strs]
        allowed_gates = visitor_zone_allowed_gates(
            visitor_pass.assigned_zone,
            checked_in_gate_id=visitor_pass.checked_in_gate_id,
        )
        enqueued = []
        for device in devices:
            is_permitted = device.gate_id in allowed_gates or device.operational_mode in {
                DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                DeviceOperationalMode.ENROLLMENT_DESK,
                DeviceOperationalMode.HANDHELD_ROAMING,
            }
            if is_permitted:
                enqueued.extend(
                    await self._enqueue_visitor_upsert_for_device(
                        session,
                        device_serial=device.serial_number,
                        visitor_pass=visitor_pass,
                        card_hex=card_hex,
                        bio_commands=bio_commands,
                        now_utc=now_utc,
                    )
                )
            else:
                enqueued.append(
                    await self.enqueue_command(
                        session,
                        device_serial=device.serial_number,
                        identity_id=None,
                        command_verb=AdmsCommandVerb.USERINFO_DELETE,
                        raw_body=delete_body,
                        now_utc=now_utc,
                    )
                )
        return enqueued

    async def _enqueue_active_visitors_for_device(
        self,
        session: AsyncSession,
        device: DeviceRecord,
        *,
        now_utc: datetime,
    ) -> int:
        if device.operational_mode is DeviceOperationalMode.DORMANT_STANDBY:
            return 0
        active_visitors = (
            (
                await session.execute(
                    select(VisitorPass).where(
                        VisitorPass.device_pin.is_not(None),
                        VisitorPass.status.in_(
                            [VisitorPassStatus.CHECKED_IN_ACTIVE, VisitorPassStatus.OVERSTAY_ALERT]
                        ),
                        VisitorPass.valid_until >= now_utc,
                    )
                )
            )
            .scalars()
            .all()
        )
        queued = 0
        for vp in active_visitors:
            allowed_gates = visitor_zone_allowed_gates(
                vp.assigned_zone,
                checked_in_gate_id=vp.checked_in_gate_id,
            )
            if device.gate_id not in allowed_gates and device.operational_mode not in {
                DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                DeviceOperationalMode.ENROLLMENT_DESK,
                DeviceOperationalMode.HANDHELD_ROAMING,
            }:
                continue
            raw_bio_strs = build_visitor_adms_biometric_raw_commands(self._vault, vp)
            bio_commands = [(_classify_command_verb(cmd), cmd) for cmd in raw_bio_strs]
            rows = await self._enqueue_visitor_upsert_for_device(
                session,
                device_serial=device.serial_number,
                visitor_pass=vp,
                bio_commands=bio_commands,
                now_utc=now_utc,
            )
            queued += len(rows)
        return queued

    async def sync_identity_to_authorized_devices(
        self,
        session: AsyncSession,
        identity_id: UUID,
        *,
        removed_gate_ids: Sequence[str] = (),
    ) -> list[DeviceCommandQueue]:
        """Fan out USERINFO + biometric credentials or USERINFO_DELETE across eligible FRTs."""
        identity = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == identity_id).limit(1)
            )
        ).scalar_one_or_none()
        if identity is None or identity.device_pin is None:
            return []

        gate_devices, handhelds = await self._load_enabled_sync_devices(session)
        if not gate_devices and not handhelds:
            return []

        perms = (
            (
                await session.execute(
                    select(IdentityGatePermission).where(
                        IdentityGatePermission.identity_id == identity.id
                    )
                )
            )
            .scalars()
            .all()
        )
        allowed_gates = {perm.gate_id for perm in perms if perm.is_allowed}
        denied_gates = {perm.gate_id for perm in perms if not perm.is_allowed} | {
            g.strip().upper() for g in removed_gate_ids if g.strip()
        }

        today_ist = datetime.now(_IST_TZ).date()
        is_live_active = (
            identity.status is IdentityStatus.ACTIVE and identity.valid_until >= today_ist
        )

        enqueued: list[DeviceCommandQueue] = []
        delete_body = _strip_cmd_prefix(identity.to_adms_delete_userinfo_command(1))

        if not is_live_active or not allowed_gates:
            for device in [*gate_devices, *handhelds]:
                enqueued.append(
                    await self.enqueue_command(
                        session,
                        device_serial=device.serial_number,
                        identity_id=identity.id,
                        command_verb=AdmsCommandVerb.USERINFO_DELETE,
                        raw_body=delete_body,
                    )
                )
            return enqueued

        bio_commands = await self._extract_biometric_raw_commands(session, identity.id)
        prior_upsert_serials = await self._gates_with_active_prior_userinfo(
            session,
            identity_id=identity.id,
            gate_devices=gate_devices,
        )

        for device in gate_devices:
            if device.gate_id in allowed_gates:
                enqueued.extend(
                    await self._enqueue_identity_upsert_for_device(
                        session,
                        device_serial=device.serial_number,
                        identity=identity,
                        bio_commands=bio_commands,
                    )
                )
            elif device.gate_id in denied_gates or device.serial_number in prior_upsert_serials:
                enqueued.append(
                    await self.enqueue_command(
                        session,
                        device_serial=device.serial_number,
                        identity_id=identity.id,
                        command_verb=AdmsCommandVerb.USERINFO_DELETE,
                        raw_body=delete_body,
                    )
                )

        for handheld in handhelds:
            enqueued.extend(
                await self._enqueue_identity_upsert_for_device(
                    session,
                    device_serial=handheld.serial_number,
                    identity=identity,
                    bio_commands=bio_commands,
                )
            )

        return enqueued

    async def apply_edge_directives(
        self,
        session: AsyncSession,
        directives: Sequence[EdgeDeviceSyncDirective],
    ) -> list[DeviceCommandQueue]:
        """Materialize EdgeDeviceSyncDirective items into encrypted device_command_queue rows."""
        if not directives:
            return []

        gate_devices, handhelds = await self._load_enabled_sync_devices(session)
        enqueued: list[DeviceCommandQueue] = []
        seen_ops: set[tuple[str, UUID, EdgeSyncAction]] = set()
        bio_cache: dict[UUID, list[tuple[AdmsCommandVerb, str]]] = {}

        for directive in directives:
            identity = (
                await session.execute(
                    select(IdentityProfile)
                    .where(IdentityProfile.id == directive.identity_id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            matching_gate_devices = [d for d in gate_devices if d.gate_id == directive.gate_id]

            if directive.action is EdgeSyncAction.UPSERT_USERINFO:
                if identity is not None and identity.device_pin is not None:
                    if identity.id not in bio_cache:
                        bio_cache[identity.id] = await self._extract_biometric_raw_commands(
                            session,
                            identity.id,
                        )
                    for target_dev in [*matching_gate_devices, *handhelds]:
                        key = (
                            target_dev.serial_number,
                            identity.id,
                            EdgeSyncAction.UPSERT_USERINFO,
                        )
                        if key in seen_ops:
                            continue
                        seen_ops.add(key)
                        enqueued.extend(
                            await self._enqueue_identity_upsert_for_device(
                                session,
                                device_serial=target_dev.serial_number,
                                identity=identity,
                                bio_commands=bio_cache[identity.id],
                            )
                        )
                else:
                    raw_body = _strip_cmd_prefix(directive.adms_command_preview)
                    for target_dev in [*matching_gate_devices, *handhelds]:
                        key = (
                            target_dev.serial_number,
                            directive.identity_id,
                            EdgeSyncAction.UPSERT_USERINFO,
                        )
                        if key in seen_ops:
                            continue
                        seen_ops.add(key)
                        enqueued.append(
                            await self.enqueue_command(
                                session,
                                device_serial=target_dev.serial_number,
                                identity_id=directive.identity_id,
                                command_verb=AdmsCommandVerb.USERINFO_UPSERT,
                                raw_body=raw_body,
                            )
                        )
                continue

            delete_body = (
                _strip_cmd_prefix(identity.to_adms_delete_userinfo_command(1))
                if identity is not None and identity.device_pin is not None
                else _strip_cmd_prefix(directive.adms_command_preview)
            )
            should_delete_handhelds = True
            if identity is not None:
                today_ist = datetime.now(_IST_TZ).date()
                is_live_active = (
                    identity.status is IdentityStatus.ACTIVE and identity.valid_until >= today_ist
                )
                if is_live_active:
                    allowed_count = len(
                        (
                            await session.execute(
                                select(IdentityGatePermission.id).where(
                                    IdentityGatePermission.identity_id == identity.id,
                                    IdentityGatePermission.is_allowed.is_(True),
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                    should_delete_handhelds = allowed_count == 0

            targets = (
                [*matching_gate_devices, *handhelds]
                if should_delete_handhelds
                else matching_gate_devices
            )
            for target_dev in targets:
                key = (
                    target_dev.serial_number,
                    directive.identity_id,
                    EdgeSyncAction.DELETE_USERINFO,
                )
                if key in seen_ops:
                    continue
                seen_ops.add(key)
                enqueued.append(
                    await self.enqueue_command(
                        session,
                        device_serial=target_dev.serial_number,
                        identity_id=directive.identity_id,
                        command_verb=AdmsCommandVerb.USERINFO_DELETE,
                        raw_body=delete_body,
                    )
                )

        return enqueued

    async def _load_desired_identities_for_device(
        self,
        session: AsyncSession,
        device: DeviceRecord,
        *,
        today_ist: datetime,
        include_all_active_station_users: bool = False,
    ) -> list[IdentityProfile]:
        stmt = (
            select(IdentityProfile)
            .join(
                IdentityGatePermission,
                IdentityGatePermission.identity_id == IdentityProfile.id,
            )
            .where(
                IdentityProfile.status == IdentityStatus.ACTIVE,
                IdentityProfile.valid_until >= today_ist.date(),
                IdentityProfile.device_pin.is_not(None),
                IdentityGatePermission.is_allowed.is_(True),
            )
            .order_by(IdentityProfile.device_pin.asc())
        )
        if not include_all_active_station_users:
            stmt = stmt.where(IdentityGatePermission.gate_id == device.gate_id)

        raw_identities = (await session.execute(stmt)).scalars().all()
        identities: list[IdentityProfile] = []
        seen_ids: set[UUID] = set()
        for row in raw_identities:
            if row.id not in seen_ids:
                seen_ids.add(row.id)
                identities.append(row)
        return identities

    async def _queue_identities_and_desk_operators(
        self,
        session: AsyncSession,
        device: DeviceRecord,
        identities: Sequence[IdentityProfile],
        *,
        now_utc: datetime,
    ) -> int:
        queued_count = 0
        for identity in identities:
            bio_commands = await self._extract_biometric_raw_commands(session, identity.id)
            rows = await self._enqueue_identity_upsert_for_device(
                session,
                device_serial=device.serial_number,
                identity=identity,
                bio_commands=bio_commands,
            )
            queued_count += len(rows)

        if device.operational_mode in {
            DeviceOperationalMode.PASS_GATE_ENROLL_IN,
            DeviceOperationalMode.ENROLLMENT_DESK,
        }:
            queued_count += await self._enqueue_operators_for_desk_device(
                session,
                device_serial=device.serial_number,
                now_utc=now_utc,
            )
        elif device.operational_mode is not DeviceOperationalMode.DORMANT_STANDBY:
            queued_count += await self._enqueue_standby_super_admins_for_device(
                session,
                device_serial=device.serial_number,
                now_utc=now_utc,
            )
        return queued_count

    async def enqueue_duplicate_interval_options(
        self,
        session: AsyncSession,
        device: DeviceRecord,
        *,
        now_utc: datetime | None = None,
    ) -> int:
        """Queue ZKTeco/eSSL ADMS duplicate-punch interval options for gate FRTs."""
        if not device.is_enabled or device.operational_mode not in _DUPLICATE_INTERVAL_OPTION_MODES:
            return 0

        interval_minutes = compute_device_duplicate_interval_minutes(device.duplicate_cooldown_sec)
        effective_now = _ensure_aware_utc(now_utc) if now_utc is not None else datetime.now(UTC)
        queued = 0
        for body in (
            f"SET OPTION DuplicatePunchInterval={interval_minutes}",
            f"SET OPTION ReVerifyTime={interval_minutes}",
        ):
            await self.enqueue_command(
                session,
                device_serial=device.serial_number,
                identity_id=None,
                command_verb=AdmsCommandVerb.RAW_ADMIN,
                raw_body=body,
                now_utc=effective_now,
            )
            queued += 1
        return queued

    def _is_benign_unsupported_raw_admin(self, row: DeviceCommandQueue) -> bool:
        aad_context = build_adms_queue_aad_context(row.device_serial, row.command_uid)
        try:
            decrypted_body = self._vault.decrypt_str(
                row.payload_encrypted,
                aad_context=aad_context,
            )
        except Exception:
            return False
        return decrypted_body.lstrip().startswith("CANCEL_ENROLL")

    async def resync_entire_device(
        self,
        session: AsyncSession,
        serial_number: str,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord | None = None,
        *,
        include_all_active_station_users: bool = False,
    ) -> int:
        """Repopulate all permitted ACTIVE identities and biometric templates onto a terminal."""
        norm_serial = serial_number.strip().upper()
        device = (
            await session.execute(
                select(DeviceRecord).where(DeviceRecord.serial_number == norm_serial).limit(1)
            )
        ).scalar_one_or_none()
        if device is None:
            raise AdmsDeviceNotFoundError(f"Device {norm_serial} not found")
        if not device.is_enabled:
            raise AdmsValidationError(f"Device {norm_serial} is currently disabled")

        now_utc = datetime.now(UTC)
        await session.execute(
            update(DeviceCommandQueue)
            .where(
                DeviceCommandQueue.device_serial == device.serial_number,
                DeviceCommandQueue.command_verb.in_(_ALL_IDENTITY_SYNC_VERBS),
                DeviceCommandQueue.status.in_(
                    [
                        DeviceCommandStatus.PENDING,
                        DeviceCommandStatus.SENT,
                        DeviceCommandStatus.FAILED_TERMINAL,
                    ]
                ),
            )
            .values(status=DeviceCommandStatus.SUPERSEDED)
        )

        identities = await self._load_desired_identities_for_device(
            session,
            device,
            today_ist=now_utc.astimezone(_IST_TZ),
            include_all_active_station_users=include_all_active_station_users,
        )
        identity_queued = await self._queue_identities_and_desk_operators(
            session,
            device,
            identities,
            now_utc=now_utc,
        )
        visitor_queued = await self._enqueue_active_visitors_for_device(
            session,
            device,
            now_utc=now_utc,
        )
        option_queued = await self.enqueue_duplicate_interval_options(
            session,
            device,
            now_utc=now_utc,
        )
        queued_count = identity_queued + visitor_queued + option_queued
        device.sync_updated_at = now_utc
        if identity_queued == 0 and device.sync_pending_gate_purge:
            device.sync_pending_gate_purge = False

        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="ADMS_DEVICE_FULL_RESYNC",
            target_type="devices",
            target_id=device.serial_number,
            after_state={
                "gate_id": device.gate_id,
                "operational_mode": device.operational_mode.value,
                "include_all_active_station_users": include_all_active_station_users,
                "synced_identities": len(identities),
                "queued_commands": queued_count,
            },
            approver_stamp=approver_stamp,
        )
        await session.flush()
        return queued_count

    async def auto_sync_device_on_connect(
        self,
        session: AsyncSession,
        device: DeviceRecord,
        *,
        now_utc: datetime | None = None,
    ) -> int:
        """Auto-queue active gate identities when an enabled terminal connects."""
        if (
            not device.is_enabled
            or device.operational_mode is DeviceOperationalMode.DORMANT_STANDBY
        ):
            return 0

        effective_now = _ensure_aware_utc(now_utc) if now_utc is not None else datetime.now(UTC)
        has_inflight = (
            await session.execute(
                select(DeviceCommandQueue.cmd_id)
                .where(
                    DeviceCommandQueue.device_serial == device.serial_number,
                    DeviceCommandQueue.command_verb.in_(_ALL_IDENTITY_SYNC_VERBS),
                    DeviceCommandQueue.status.in_(
                        [DeviceCommandStatus.PENDING, DeviceCommandStatus.SENT]
                    ),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if has_inflight is not None:
            return 0

        await session.execute(
            update(DeviceCommandQueue)
            .where(
                DeviceCommandQueue.device_serial == device.serial_number,
                DeviceCommandQueue.command_verb.in_(_ALL_IDENTITY_SYNC_VERBS),
                DeviceCommandQueue.status == DeviceCommandStatus.FAILED_TERMINAL,
            )
            .values(status=DeviceCommandStatus.SUPERSEDED)
        )

        identities: list[IdentityProfile] = []
        if device.operational_mode is not DeviceOperationalMode.ENROLLMENT_DESK:
            identities = await self._load_desired_identities_for_device(
                session,
                device,
                today_ist=effective_now.astimezone(_IST_TZ),
            )
        identity_queued = await self._queue_identities_and_desk_operators(
            session,
            device,
            identities,
            now_utc=effective_now,
        )
        option_queued = await self.enqueue_duplicate_interval_options(
            session,
            device,
            now_utc=effective_now,
        )
        queued_count = identity_queued + option_queued
        device.sync_updated_at = effective_now
        if identity_queued == 0 and device.sync_pending_gate_purge:
            device.sync_pending_gate_purge = False

        await self._audit_service.record_event(
            session,
            actor_id=None,
            actor_service_no="ADMS_AUTO_SYNC",
            actor_role="SYSTEM",
            action_type="ADMS_DEVICE_CONNECT_AUTO_SYNC",
            target_type="devices",
            target_id=device.serial_number,
            after_state={
                "gate_id": device.gate_id,
                "operational_mode": device.operational_mode.value,
                "synced_identities": len(identities),
                "queued_commands": queued_count,
            },
        )
        await session.flush()
        return queued_count

    async def sync_device_for_gate_or_role_change(
        self,
        session: AsyncSession,
        device: DeviceRecord,
        *,
        previous_gate_id: str | None,
        previous_mode: DeviceOperationalMode | None,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord | None = None,
        mark_sync_barrier: bool = True,
    ) -> int:
        """Purge unauthorized users and queue authorized users when a terminal changes gate/role."""
        norm_serial = device.serial_number.strip().upper()
        now_utc = datetime.now(UTC)

        await session.execute(
            update(DeviceCommandQueue)
            .where(
                DeviceCommandQueue.device_serial == norm_serial,
                DeviceCommandQueue.status == DeviceCommandStatus.PENDING,
                DeviceCommandQueue.command_verb.in_(_ALL_IDENTITY_SYNC_VERBS),
            )
            .values(status=DeviceCommandStatus.SUPERSEDED)
        )

        desired_identities: list[IdentityProfile] = []
        if device.is_enabled and device.operational_mode not in {
            DeviceOperationalMode.DORMANT_STANDBY,
            DeviceOperationalMode.ENROLLMENT_DESK,
        }:
            today_ist = now_utc.astimezone(_IST_TZ).date()
            stmt = (
                select(IdentityProfile)
                .join(
                    IdentityGatePermission,
                    IdentityGatePermission.identity_id == IdentityProfile.id,
                )
                .where(
                    IdentityProfile.status == IdentityStatus.ACTIVE,
                    IdentityProfile.valid_until >= today_ist,
                    IdentityProfile.device_pin.is_not(None),
                    IdentityGatePermission.is_allowed.is_(True),
                    IdentityGatePermission.gate_id == device.gate_id,
                )
                .order_by(IdentityProfile.device_pin.asc())
            )
            seen_ids: set[UUID] = set()
            for row in (await session.execute(stmt)).scalars().all():
                if row.id not in seen_ids:
                    seen_ids.add(row.id)
                    desired_identities.append(row)

        desired_ids = {identity.id for identity in desired_identities}

        prior_queued_ids = set(
            (
                await session.execute(
                    select(DeviceCommandQueue.identity_id).where(
                        DeviceCommandQueue.device_serial == norm_serial,
                        DeviceCommandQueue.command_verb == AdmsCommandVerb.USERINFO_UPSERT,
                        DeviceCommandQueue.status != DeviceCommandStatus.SUPERSEDED,
                        DeviceCommandQueue.identity_id.is_not(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        old_gate_ids: set[UUID] = set()
        if previous_gate_id is not None and previous_gate_id != device.gate_id:
            old_gate_ids = set(
                (
                    await session.execute(
                        select(IdentityGatePermission.identity_id).where(
                            IdentityGatePermission.gate_id == previous_gate_id,
                            IdentityGatePermission.is_allowed.is_(True),
                        )
                    )
                )
                .scalars()
                .all()
            )

        delete_target_ids = {
            uid
            for uid in (*prior_queued_ids, *old_gate_ids)
            if uid is not None and uid not in desired_ids
        }
        queued_deletes = 0
        if delete_target_ids:
            to_delete = (
                (
                    await session.execute(
                        select(IdentityProfile)
                        .where(
                            IdentityProfile.id.in_(delete_target_ids),
                            IdentityProfile.device_pin.is_not(None),
                        )
                        .order_by(IdentityProfile.device_pin.asc())
                    )
                )
                .scalars()
                .all()
            )
            for identity in to_delete:
                delete_body = _strip_cmd_prefix(identity.to_adms_delete_userinfo_command(1))
                await self.enqueue_command(
                    session,
                    device_serial=norm_serial,
                    identity_id=identity.id,
                    command_verb=AdmsCommandVerb.USERINFO_DELETE,
                    raw_body=delete_body,
                    now_utc=now_utc,
                )
                queued_deletes += 1

        desk_modes = {
            DeviceOperationalMode.PASS_GATE_ENROLL_IN,
            DeviceOperationalMode.ENROLLMENT_DESK,
        }
        if previous_mode in desk_modes and device.operational_mode not in desk_modes:
            ops = (
                (
                    await session.execute(
                        select(SystemOperator).where(SystemOperator.device_pin.is_not(None))
                    )
                )
                .scalars()
                .all()
            )
            for op in ops:
                if (
                    device.operational_mode is not DeviceOperationalMode.DORMANT_STANDBY
                    and is_operator_device_super_admin_active(op, today_ist=today_ist)
                ):
                    continue
                await self.enqueue_command(
                    session,
                    device_serial=norm_serial,
                    identity_id=None,
                    command_verb=AdmsCommandVerb.USERINFO_DELETE,
                    raw_body=f"DATA DELETE USERINFO\tPIN={op.device_pin}",
                    now_utc=now_utc,
                )
                queued_deletes += 1

        queued_upserts = 0
        for identity in desired_identities:
            bio_commands = await self._extract_biometric_raw_commands(session, identity.id)
            rows = await self._enqueue_identity_upsert_for_device(
                session,
                device_serial=norm_serial,
                identity=identity,
                bio_commands=bio_commands,
            )
            queued_upserts += len(rows)

        if device.is_enabled and device.operational_mode in desk_modes:
            queued_upserts += await self._enqueue_operators_for_desk_device(
                session,
                device_serial=norm_serial,
                now_utc=now_utc,
            )
        elif (
            device.is_enabled
            and device.operational_mode is not DeviceOperationalMode.DORMANT_STANDBY
        ):
            queued_upserts += await self._enqueue_standby_super_admins_for_device(
                session,
                device_serial=norm_serial,
                now_utc=now_utc,
            )

        identity_sync_queued = queued_deletes + queued_upserts
        queued_options = await self.enqueue_duplicate_interval_options(
            session,
            device,
            now_utc=now_utc,
        )
        total_queued = identity_sync_queued + queued_options
        device.sync_pending_gate_purge = bool(mark_sync_barrier and identity_sync_queued > 0)
        device.sync_updated_at = now_utc

        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="ADMS_DEVICE_GATE_ROLE_RESYNC",
            target_type="devices",
            target_id=norm_serial,
            after_state={
                "previous_gate_id": previous_gate_id,
                "new_gate_id": device.gate_id,
                "previous_mode": previous_mode.value if previous_mode is not None else None,
                "new_mode": device.operational_mode.value,
                "queued_deletes": queued_deletes,
                "queued_upserts": queued_upserts,
                "sync_pending_gate_purge": device.sync_pending_gate_purge,
            },
            approver_stamp=approver_stamp,
        )
        await session.flush()
        return total_queued

    async def purge_all_users_from_device(
        self,
        session: AsyncSession,
        serial_number: str,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> int:
        """Queue USERINFO_DELETE for all identities provisioned onto a dormant terminal."""
        norm_serial = serial_number.strip().upper()
        device = (
            await session.execute(
                select(DeviceRecord).where(DeviceRecord.serial_number == norm_serial).limit(1)
            )
        ).scalar_one_or_none()
        if device is None:
            raise AdmsDeviceNotFoundError(f"Device {norm_serial} not found")

        queued_ids = set(
            (
                await session.execute(
                    select(DeviceCommandQueue.identity_id).where(
                        DeviceCommandQueue.device_serial == device.serial_number,
                        DeviceCommandQueue.command_verb == AdmsCommandVerb.USERINFO_UPSERT,
                        DeviceCommandQueue.identity_id.is_not(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        gate_ids = set(
            (
                await session.execute(
                    select(IdentityGatePermission.identity_id).where(
                        IdentityGatePermission.gate_id == device.gate_id,
                        IdentityGatePermission.is_allowed.is_(True),
                    )
                )
            )
            .scalars()
            .all()
        )
        target_ids = {uid for uid in (*queued_ids, *gate_ids) if uid is not None}
        if not target_ids:
            return 0

        identities = (
            (
                await session.execute(
                    select(IdentityProfile)
                    .where(
                        IdentityProfile.id.in_(target_ids),
                        IdentityProfile.device_pin.is_not(None),
                    )
                    .order_by(IdentityProfile.device_pin.asc())
                )
            )
            .scalars()
            .all()
        )

        queued_count = 0
        for identity in identities:
            delete_body = _strip_cmd_prefix(identity.to_adms_delete_userinfo_command(1))
            await self.enqueue_command(
                session,
                device_serial=device.serial_number,
                identity_id=identity.id,
                command_verb=AdmsCommandVerb.USERINFO_DELETE,
                raw_body=delete_body,
            )
            queued_count += 1

        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="ADMS_DEVICE_USERS_PURGED",
            target_type="devices",
            target_id=device.serial_number,
            after_state={
                "gate_id": device.gate_id,
                "operational_mode": device.operational_mode.value,
                "purged_identities": len(identities),
                "queued_commands": queued_count,
            },
            approver_stamp=approver_stamp,
        )
        await session.flush()
        return queued_count

    async def trigger_remote_enroll(
        self,
        session: AsyncSession,
        serial_number: str,
        request: TriggerRemoteEnrollRequest,
        actor: OperatorPrincipal,
    ) -> TriggerRemoteEnrollResponse:
        """Enqueue USERINFO + ENROLL_BIO camera/sensor trigger onto a Pass Gate or Desk FRT."""
        norm_serial = serial_number.strip().upper()
        device = (
            await session.execute(
                select(DeviceRecord).where(DeviceRecord.serial_number == norm_serial).limit(1)
            )
        ).scalar_one_or_none()
        if device is None:
            raise AdmsDeviceNotFoundError(f"Device {norm_serial} not found")
        if not device.is_enabled:
            raise AdmsValidationError(f"Device {norm_serial} is currently disabled")
        if device.operational_mode not in {
            DeviceOperationalMode.PASS_GATE_ENROLL_IN,
            DeviceOperationalMode.ENROLLMENT_DESK,
        }:
            raise AdmsValidationError(
                f"Remote ENROLL_BIO requires PASS_GATE_ENROLL_IN or ENROLLMENT_DESK; "
                f"{device.serial_number} is {device.operational_mode.value}"
            )

        subject_id: UUID
        subject_pin: int
        subject_audit_label: str
        visitor_pass_target_id: UUID | None = None
        queue_identity_id: UUID | None = None
        userinfo_body: str
        audit_after: dict[str, object]

        if request.identity_id is not None:
            identity = (
                await session.execute(
                    select(IdentityProfile)
                    .where(IdentityProfile.id == request.identity_id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if identity is None:
                raise AdmsIdentityNotFoundError(f"Identity {request.identity_id} not found")
            if identity.device_pin is None:
                raise AdmsValidationError(
                    f"Identity {identity.display_pass_code} is dormant without "
                    "an allocated device_pin"
                )
            if identity.status in {IdentityStatus.POSTED_OUT, IdentityStatus.SOFT_DELETED}:
                raise AdmsConflictError(
                    f"Cannot trigger enrollment for {identity.status.value} identity "
                    f"{identity.display_pass_code}"
                )
            subject_id = identity.id
            subject_pin = identity.device_pin
            subject_audit_label = identity.display_pass_code
            queue_identity_id = identity.id
            userinfo_body = _strip_cmd_prefix(identity.to_adms_userinfo_command(1))
            audit_after = {
                "identity_id": str(identity.id),
                "display_pass_code": identity.display_pass_code,
                "device_pin": identity.device_pin,
                "bio_type": request.bio_type,
                "slot_no": request.slot_no,
            }
        else:
            visitor_pass = (
                await session.execute(
                    select(VisitorPass).where(VisitorPass.id == request.visitor_pass_id).limit(1)
                )
            ).scalar_one_or_none()
            if visitor_pass is None:
                raise AdmsIdentityNotFoundError(f"Visitor pass {request.visitor_pass_id} not found")
            if visitor_pass.device_pin is None:
                raise AdmsValidationError(
                    f"Visitor pass {visitor_pass.pass_number} has no allocated device_pin"
                )
            if visitor_pass.status in {
                VisitorPassStatus.CHECKED_OUT_CLOSED,
                VisitorPassStatus.REVOKED,
                VisitorPassStatus.EXPIRED,
            }:
                raise AdmsConflictError(
                    f"Cannot trigger biometric capture for {visitor_pass.status.value} pass "
                    f"{visitor_pass.pass_number}"
                )
            subject_id = visitor_pass.id
            visitor_pass_target_id = visitor_pass.id
            subject_pin = visitor_pass.device_pin
            subject_audit_label = visitor_pass.pass_number
            valid_from_ist = _ensure_aware_utc(visitor_pass.valid_from).astimezone(_IST_TZ)
            valid_until_ist = _ensure_aware_utc(visitor_pass.valid_until).astimezone(_IST_TZ)
            safe_name = " ".join(visitor_pass.visitor_full_name.split())[:24]
            userinfo_body = (
                f"DATA UPDATE USERINFO\t"
                f"PIN={visitor_pass.device_pin}\t"
                f"Name={safe_name}\t"
                f"Pri=0\t"
                f"Passwd=\t"
                f"Card=\t"
                f"Grp=1\t"
                f"TZ=0000000100000000\t"
                f"StartDatetime={valid_from_ist:%Y%m%d}\t"
                f"EndDatetime={valid_until_ist:%Y%m%d}"
            )
            audit_after = {
                "visitor_pass_id": str(visitor_pass.id),
                "pass_number": visitor_pass.pass_number,
                "device_pin": visitor_pass.device_pin,
                "bio_type": request.bio_type,
                "slot_no": request.slot_no,
            }

        await self._supersede_pending_enroll_commands(
            session,
            device_serial=device.serial_number,
        )
        userinfo_row = await self.enqueue_command(
            session,
            device_serial=device.serial_number,
            identity_id=queue_identity_id,
            command_verb=AdmsCommandVerb.USERINFO_UPSERT,
            raw_body=userinfo_body,
        )
        enroll_body = (
            f"ENROLL_BIO\t"
            f"TYPE={request.bio_type}\t"
            f"NO={request.slot_no}\t"
            f"PIN={subject_pin}\t"
            f"RETRY=3\t"
            f"OVERWRITE={int(request.overwrite)}\t"
            "MODE=1"
        )
        enroll_row = await self.enqueue_command(
            session,
            device_serial=device.serial_number,
            identity_id=queue_identity_id,
            command_verb=AdmsCommandVerb.ENROLL_BIO,
            raw_body=enroll_body,
            max_attempts=1,
        )

        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type=(
                "VISITOR_REMOTE_ENROLL_TRIGGERED"
                if visitor_pass_target_id is not None
                else "ADMS_REMOTE_ENROLL_TRIGGERED"
            ),
            target_type="devices",
            target_id=device.serial_number,
            after_state={
                **audit_after,
                "subject": subject_audit_label,
                "cmd_ids": [userinfo_row.cmd_id, enroll_row.cmd_id],
            },
        )
        await session.flush()

        return TriggerRemoteEnrollResponse(
            serial_number=device.serial_number,
            identity_id=subject_id,
            visitor_pass_id=visitor_pass_target_id,
            device_pin=subject_pin,
            bio_type=request.bio_type,
            slot_no=request.slot_no,
            queued_commands=2,
            cmd_ids=[userinfo_row.cmd_id, enroll_row.cmd_id],
        )

    async def trigger_operator_remote_enroll(
        self,
        session: AsyncSession,
        serial_number: str,
        operator: SystemOperator,
        *,
        bio_type: int,
        slot_no: int = 0,
        overwrite: bool = True,
        actor: OperatorPrincipal,
    ) -> TriggerRemoteEnrollResponse:
        """Queue USERINFO (Pri=14) + ENROLL_BIO for a Verifying Officer onto a desk FRT."""
        norm_serial = serial_number.strip().upper()
        device = (
            await session.execute(
                select(DeviceRecord).where(DeviceRecord.serial_number == norm_serial).limit(1)
            )
        ).scalar_one_or_none()
        if device is None:
            raise AdmsDeviceNotFoundError(f"Device {norm_serial} not found")
        if not device.is_enabled:
            raise AdmsValidationError(f"Device {norm_serial} is currently disabled")
        if device.operational_mode not in {
            DeviceOperationalMode.PASS_GATE_ENROLL_IN,
            DeviceOperationalMode.ENROLLMENT_DESK,
        }:
            raise AdmsValidationError(
                f"Remote ENROLL_BIO requires PASS_GATE_ENROLL_IN or ENROLLMENT_DESK; "
                f"{device.serial_number} is {device.operational_mode.value}"
            )
        if operator.device_pin is None:
            raise AdmsValidationError(
                f"Operator {operator.service_no} has no allocated desk FRT PIN"
            )

        await self._supersede_pending_enroll_commands(
            session,
            device_serial=device.serial_number,
        )
        userinfo_row = await self.enqueue_command(
            session,
            device_serial=device.serial_number,
            identity_id=None,
            command_verb=AdmsCommandVerb.USERINFO_UPSERT,
            raw_body=_format_operator_userinfo_command(operator),
        )
        enroll_body = (
            f"ENROLL_BIO\t"
            f"TYPE={bio_type}\t"
            f"NO={slot_no}\t"
            f"PIN={operator.device_pin}\t"
            f"RETRY=3\t"
            f"OVERWRITE={int(overwrite)}\t"
            "MODE=1"
        )
        enroll_row = await self.enqueue_command(
            session,
            device_serial=device.serial_number,
            identity_id=None,
            command_verb=AdmsCommandVerb.ENROLL_BIO,
            raw_body=enroll_body,
            max_attempts=1,
        )
        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="OPERATOR_REMOTE_ENROLL_TRIGGERED",
            target_type="system_operators",
            target_id=operator.service_no,
            after_state={
                "serial_number": device.serial_number,
                "device_pin": operator.device_pin,
                "bio_type": bio_type,
                "slot_no": slot_no,
                "cmd_ids": [userinfo_row.cmd_id, enroll_row.cmd_id],
            },
        )
        await session.flush()
        resolved_bio: Literal[1, 9] = 1 if bio_type == 1 else 9
        return TriggerRemoteEnrollResponse(
            serial_number=device.serial_number,
            identity_id=operator.id,
            device_pin=operator.device_pin,
            bio_type=resolved_bio,
            slot_no=slot_no,
            queued_commands=2,
            cmd_ids=[userinfo_row.cmd_id, enroll_row.cmd_id],
        )

    async def enqueue_clear_biometric_commands(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID | None,
        device_pin: int | None,
        cleared_pairs: Sequence[tuple[BiometricCredentialKind, int]],
        desk_only: bool = False,
    ) -> int:
        """Queue DATA DELETE commands (BIODATA/BIOPHOTO/FINGERTMP) to wipe stale templates."""
        if device_pin is None or not cleared_pairs:
            return 0
        stmt = select(DeviceRecord).where(DeviceRecord.is_enabled.is_(True))
        if desk_only:
            stmt = stmt.where(
                DeviceRecord.operational_mode.in_(
                    [
                        DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                        DeviceOperationalMode.ENROLLMENT_DESK,
                    ]
                )
            )
        devices = (await session.execute(stmt)).scalars().all()
        queued = 0
        seen_cmds: set[str] = set()
        raw_cmds: list[str] = []
        for kind, slot_no in cleared_pairs:
            cmd = _format_delete_bio_command(device_pin, kind, slot_no)
            if cmd not in seen_cmds:
                seen_cmds.add(cmd)
                raw_cmds.append(cmd)
        for device in devices:
            for raw_cmd in raw_cmds:
                await self.enqueue_command(
                    session,
                    device_serial=device.serial_number,
                    identity_id=identity_id,
                    command_verb=AdmsCommandVerb.RAW_ADMIN,
                    raw_body=raw_cmd,
                )
                queued += 1
        await session.flush()
        return queued

    async def cancel_remote_enroll(
        self,
        session: AsyncSession,
        serial_number: str,
        request: CancelRemoteEnrollRequest,
        actor: OperatorPrincipal,
    ) -> CancelRemoteEnrollResponse:
        """Cancel pending ENROLL_BIO commands and push CANCEL_ENROLL to close the FRT window."""
        norm_serial = serial_number.strip().upper()
        device = (
            await session.execute(
                select(DeviceRecord).where(DeviceRecord.serial_number == norm_serial).limit(1)
            )
        ).scalar_one_or_none()
        if device is None:
            raise AdmsDeviceNotFoundError(f"Device {norm_serial} not found")

        target_pin: int | None = None
        target_label: str = ""
        if request.identity_id is not None:
            identity = (
                await session.execute(
                    select(IdentityProfile)
                    .where(IdentityProfile.id == request.identity_id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if identity is None:
                raise AdmsIdentityNotFoundError(f"Identity {request.identity_id} not found")
            target_pin = identity.device_pin
            target_label = identity.display_pass_code
            upd_stmt = (
                update(DeviceCommandQueue)
                .where(
                    DeviceCommandQueue.device_serial == device.serial_number,
                    DeviceCommandQueue.identity_id == identity.id,
                    DeviceCommandQueue.command_verb == AdmsCommandVerb.ENROLL_BIO,
                    DeviceCommandQueue.status.in_(
                        [DeviceCommandStatus.PENDING, DeviceCommandStatus.SENT]
                    ),
                )
                .values(status=DeviceCommandStatus.SUPERSEDED)
            )
            res = await session.execute(upd_stmt)
            cancelled_rows = int(getattr(res, "rowcount", 0) or 0)
        elif request.visitor_pass_id is not None:
            visitor_pass = (
                await session.execute(
                    select(VisitorPass).where(VisitorPass.id == request.visitor_pass_id).limit(1)
                )
            ).scalar_one_or_none()
            if visitor_pass is None:
                raise AdmsIdentityNotFoundError(f"Visitor pass {request.visitor_pass_id} not found")
            target_pin = visitor_pass.device_pin
            target_label = visitor_pass.pass_number
            upd_stmt = (
                update(DeviceCommandQueue)
                .where(
                    DeviceCommandQueue.device_serial == device.serial_number,
                    DeviceCommandQueue.identity_id.is_(None),
                    DeviceCommandQueue.command_verb == AdmsCommandVerb.ENROLL_BIO,
                    DeviceCommandQueue.status.in_(
                        [DeviceCommandStatus.PENDING, DeviceCommandStatus.SENT]
                    ),
                )
                .values(status=DeviceCommandStatus.SUPERSEDED)
            )
            res = await session.execute(upd_stmt)
            cancelled_rows = int(getattr(res, "rowcount", 0) or 0)
        else:
            operator = (
                await session.execute(
                    select(SystemOperator).where(SystemOperator.id == request.operator_id).limit(1)
                )
            ).scalar_one_or_none()
            if operator is None:
                raise AdmsIdentityNotFoundError(f"Operator {request.operator_id} not found")
            target_pin = operator.device_pin
            target_label = operator.service_no
            upd_stmt = (
                update(DeviceCommandQueue)
                .where(
                    DeviceCommandQueue.device_serial == device.serial_number,
                    DeviceCommandQueue.identity_id.is_(None),
                    DeviceCommandQueue.command_verb == AdmsCommandVerb.ENROLL_BIO,
                    DeviceCommandQueue.status.in_(
                        [DeviceCommandStatus.PENDING, DeviceCommandStatus.SENT]
                    ),
                )
                .values(status=DeviceCommandStatus.SUPERSEDED)
            )
            res = await session.execute(upd_stmt)
            cancelled_rows = int(getattr(res, "rowcount", 0) or 0)

        cancel_cmd_id: int | None = None
        if target_pin is not None and device.is_enabled:
            cancel_row = await self.enqueue_command(
                session,
                device_serial=device.serial_number,
                identity_id=request.identity_id,
                command_verb=AdmsCommandVerb.RAW_ADMIN,
                raw_body=f"CANCEL_ENROLL\tPIN={target_pin}",
                max_attempts=1,
            )
            cancel_cmd_id = cancel_row.cmd_id

        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="ADMS_REMOTE_ENROLL_CANCELLED",
            target_type="devices",
            target_id=device.serial_number,
            after_state={
                "target_label": target_label,
                "reason": request.reason,
                "cancelled_queue_rows": cancelled_rows,
                "cancel_cmd_id": cancel_cmd_id,
            },
        )
        await session.flush()
        return CancelRemoteEnrollResponse(
            serial_number=device.serial_number,
            cancelled_queue_rows=cancelled_rows,
            cancel_cmd_id=cancel_cmd_id,
            status="CLOSED",
        )

    async def get_remote_enroll_status(
        self,
        session: AsyncSession,
        serial_number: str,
        *,
        identity_id: UUID | None = None,
        operator_id: UUID | None = None,
        visitor_pass_id: UUID | None = None,
        since: datetime | None = None,
    ) -> RemoteEnrollStatusResponse:
        """Poll captured Face/Finger credentials and queue progress during timed capture."""
        norm_serial = serial_number.strip().upper()
        device = (
            await session.execute(
                select(DeviceRecord).where(DeviceRecord.serial_number == norm_serial).limit(1)
            )
        ).scalar_one_or_none()
        if device is None:
            raise AdmsDeviceNotFoundError(f"Device {norm_serial} not found")
        provided_targets = sum(
            item is not None for item in (identity_id, operator_id, visitor_pass_id)
        )
        if provided_targets != 1:
            raise AdmsValidationError(
                "Specify exactly one of identity_id, operator_id, or visitor_pass_id"
            )

        since_utc = _ensure_aware_utc(since) if since is not None else None
        creds: list[BiometricCredentialSummary] = []
        subject_kind: Literal["IDENTITY", "OPERATOR", "VISITOR"] = "IDENTITY"
        subject_id: UUID
        device_pin: int | None
        q_identity_filter: UUID | None = None
        visitor_target_id: UUID | None = None

        if identity_id is not None:
            identity = (
                await session.execute(
                    select(IdentityProfile).where(IdentityProfile.id == identity_id).limit(1)
                )
            ).scalar_one_or_none()
            if identity is None:
                raise AdmsIdentityNotFoundError(f"Identity {identity_id} not found")
            subject_id = identity.id
            device_pin = identity.device_pin
            q_identity_filter = identity.id
            rows = (
                (
                    await session.execute(
                        select(BiometricCredential)
                        .where(BiometricCredential.identity_id == identity.id)
                        .order_by(BiometricCredential.updated_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            creds = [BiometricCredentialSummary.model_validate(row) for row in rows]
        elif visitor_pass_id is not None:
            subject_kind = "VISITOR"
            visitor_pass = (
                await session.execute(
                    select(VisitorPass).where(VisitorPass.id == visitor_pass_id).limit(1)
                )
            ).scalar_one_or_none()
            if visitor_pass is None:
                raise AdmsIdentityNotFoundError(f"Visitor pass {visitor_pass_id} not found")
            subject_id = visitor_pass.id
            visitor_target_id = visitor_pass.id
            device_pin = visitor_pass.device_pin
            _, _, creds = summarize_visitor_biometrics(self._vault, visitor_pass)
        else:
            subject_kind = "OPERATOR"
            if operator_id is None:
                raise AdmsValidationError("Specify exactly one of identity_id or operator_id")
            operator = (
                await session.execute(
                    select(SystemOperator).where(SystemOperator.id == operator_id).limit(1)
                )
            ).scalar_one_or_none()
            if operator is None:
                raise AdmsIdentityNotFoundError(f"Operator {operator_id} not found")
            subject_id = operator.id
            device_pin = operator.device_pin
            op_rows = (
                (
                    await session.execute(
                        select(OperatorBiometricCredential)
                        .where(OperatorBiometricCredential.operator_id == operator.id)
                        .order_by(OperatorBiometricCredential.updated_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            creds = [
                BiometricCredentialSummary(
                    id=r.id,
                    identity_id=operator.id,
                    credential_kind=r.credential_kind,
                    slot_no=r.slot_no,
                    bio_type_code=r.bio_type_code,
                    major_ver=r.major_ver,
                    minor_ver=r.minor_ver,
                    is_duress=r.is_duress,
                    payload_sha256=r.payload_sha256,
                    byte_size=r.byte_size,
                    captured_by_device_serial=r.captured_by_device_serial,
                    captured_at=_ensure_aware_utc(r.captured_at),
                    updated_at=_ensure_aware_utc(r.updated_at),
                )
                for r in op_rows
            ]

        kinds_present = {c.credential_kind for c in creds}
        face_enrolled = bool(
            kinds_present
            & {
                BiometricCredentialKind.VISIBLE_FACE_BIODATA,
                BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO,
            }
        )
        fingerprint_enrolled = BiometricCredentialKind.FINGERPRINT_TMP in kinds_present
        captured_since_kinds: list[BiometricCredentialKind] = []
        if since_utc is not None:
            for c in creds:
                upd = _ensure_aware_utc(c.updated_at)
                if upd >= since_utc and c.credential_kind not in captured_since_kinds:
                    captured_since_kinds.append(c.credential_kind)

        q_stmt = select(DeviceCommandQueue).where(
            DeviceCommandQueue.device_serial == device.serial_number,
            DeviceCommandQueue.command_verb == AdmsCommandVerb.ENROLL_BIO,
        )
        if q_identity_filter is not None:
            q_stmt = q_stmt.where(DeviceCommandQueue.identity_id == q_identity_filter)
        else:
            q_stmt = q_stmt.where(DeviceCommandQueue.identity_id.is_(None))
        if since_utc is not None:
            q_stmt = q_stmt.where(
                DeviceCommandQueue.queued_at >= (since_utc - timedelta(seconds=5))
            )
        latest_cmd = (
            await session.execute(q_stmt.order_by(DeviceCommandQueue.cmd_id.desc()).limit(1))
        ).scalar_one_or_none()
        last_error: str | None = None
        if latest_cmd is not None and (
            latest_cmd.status is DeviceCommandStatus.FAILED_TERMINAL
            or (latest_cmd.last_return_code is not None and latest_cmd.last_return_code < 0)
        ):
            code_desc = describe_adms_return_code(latest_cmd.last_return_code)
            is_face_enroll = False
            try:
                body = self._vault.decrypt_str(
                    latest_cmd.payload_encrypted,
                    aad_context=build_adms_queue_aad_context(
                        latest_cmd.device_serial,
                        latest_cmd.command_uid,
                    ),
                )
                is_face_enroll = "TYPE=9" in body.upper()
            except Exception:
                is_face_enroll = False
            if is_face_enroll and device_pin is not None:
                last_error = (
                    f"{code_desc} — FRT firmware rejected remote Face trigger. "
                    f"Enroll Face directly on the FRT touchscreen "
                    f"(M/OK → User Mgt → PIN {device_pin} → Face); "
                    "captured templates sync here automatically."
                )
            else:
                last_error = f"Terminal rejected enrollment: {code_desc}"

        return RemoteEnrollStatusResponse(
            serial_number=device.serial_number,
            subject_id=subject_id,
            subject_kind=subject_kind,
            visitor_pass_id=visitor_target_id,
            device_pin=device_pin,
            face_enrolled=face_enrolled,
            fingerprint_enrolled=fingerprint_enrolled,
            captured_since_start=bool(captured_since_kinds),
            captured_kinds=captured_since_kinds,
            queue_status=latest_cmd.status.value if latest_cmd is not None else None,
            last_error=last_error,
            credentials=creds,
        )

    async def checkout_next_command_batch(
        self,
        session: AsyncSession,
        serial_number: str,
        now_utc: datetime,
        *,
        max_bytes: int = _DEFAULT_MAX_BATCH_BYTES,
        max_items: int = 10,
        stale_sent_sec: int = 120,
    ) -> str:
        """Recover stale SENT rows and return a <1.8MB batch of encrypted ADMS commands."""
        if max_bytes < 64:
            raise AdmsValidationError("max_bytes must be at least 64")
        if max_items < 1:
            raise AdmsValidationError("max_items must be at least 1")

        norm_serial = serial_number.strip().upper()
        effective_now = _ensure_aware_utc(now_utc)

        sent_rows = (
            (
                await session.execute(
                    select(DeviceCommandQueue)
                    .where(
                        DeviceCommandQueue.device_serial == norm_serial,
                        DeviceCommandQueue.status == DeviceCommandStatus.SENT,
                    )
                    .order_by(DeviceCommandQueue.cmd_id.asc())
                )
            )
            .scalars()
            .all()
        )
        for sent_row in sent_rows:
            sent_at_utc = _ensure_aware_utc_opt(sent_row.sent_at)
            if (
                sent_at_utc is None
                or (effective_now - sent_at_utc).total_seconds() >= stale_sent_sec
            ):
                if sent_row.attempt_count < sent_row.max_attempts:
                    sent_row.status = DeviceCommandStatus.PENDING
                    sent_row.sent_at = None
                else:
                    sent_row.status = DeviceCommandStatus.FAILED_TERMINAL
                    sent_row.acked_at = effective_now
        await session.flush()

        pending_rows = (
            (
                await session.execute(
                    select(DeviceCommandQueue)
                    .where(
                        DeviceCommandQueue.device_serial == norm_serial,
                        DeviceCommandQueue.status == DeviceCommandStatus.PENDING,
                    )
                    .order_by(DeviceCommandQueue.cmd_id.asc())
                    .limit(max(max_items * 4, 40))
                )
            )
            .scalars()
            .all()
        )
        if not pending_rows:
            return "OK"

        selected_rows: list[DeviceCommandQueue] = []
        wire_lines: list[str] = []
        total_bytes = 0

        for row in pending_rows:
            if row.cmd_id < 1 or row.cmd_id > _MAX_ADMS_CMD_ID:
                row.status = DeviceCommandStatus.FAILED_TERMINAL
                row.last_return_code = -2
                row.acked_at = effective_now
                continue

            aad_context = build_adms_queue_aad_context(row.device_serial, row.command_uid)
            decrypted_body = self._vault.decrypt_str(
                row.payload_encrypted,
                aad_context=aad_context,
            )
            upgraded_body = _upgrade_legacy_fp_command(decrypted_body)
            if upgraded_body is not None:
                decrypted_body = upgraded_body
                row.payload_encrypted = self._vault.encrypt_str(
                    decrypted_body,
                    aad_context=aad_context,
                )
                row.payload_byte_size = len(decrypted_body.encode("utf-8"))
            wire_line = f"C:{row.cmd_id}:{decrypted_body}"
            line_bytes = len(wire_line.encode("utf-8"))

            if line_bytes > max_bytes:
                if not selected_rows:
                    row.status = DeviceCommandStatus.FAILED_TERMINAL
                    row.last_return_code = -15106
                    row.acked_at = effective_now
                    continue
                break

            is_large_photo = (
                row.command_verb
                in {AdmsCommandVerb.BIOPHOTO_UPSERT, AdmsCommandVerb.USERPIC_UPSERT}
                and row.payload_byte_size > _LARGE_PHOTO_ISOLATION_BYTES
            )
            if is_large_photo:
                if selected_rows:
                    break
                selected_rows.append(row)
                wire_lines.append(wire_line)
                break

            sep_cost = 1 if wire_lines else 0
            if wire_lines and (
                total_bytes + sep_cost + line_bytes > max_bytes or len(selected_rows) >= max_items
            ):
                break

            selected_rows.append(row)
            wire_lines.append(wire_line)
            total_bytes += sep_cost + line_bytes

            if len(selected_rows) >= max_items:
                break

        if not wire_lines:
            await session.flush()
            return "OK"

        for row in selected_rows:
            row.status = DeviceCommandStatus.SENT
            row.sent_at = effective_now
            row.attempt_count += 1
        await session.flush()
        return "\n".join(wire_lines)

    async def process_device_cmd_ack(
        self,
        session: AsyncSession,
        serial_number: str,
        raw_body: str,
        now_utc: datetime,
    ) -> int:
        """Process /iclock/devicecmd ACKs transitioning SENT -> ACKED_OK or FAILED_TERMINAL."""
        norm_serial = serial_number.strip().upper()
        effective_now = _ensure_aware_utc(now_utc)
        ack_items = _parse_ack_lines(raw_body)
        if not ack_items:
            return 0

        cmd_ids = sorted({cmd_id for cmd_id, _, _ in ack_items})
        rows = (
            (
                await session.execute(
                    select(DeviceCommandQueue).where(
                        DeviceCommandQueue.device_serial == norm_serial,
                        DeviceCommandQueue.cmd_id.in_(cmd_ids),
                    )
                )
            )
            .scalars()
            .all()
        )
        rows_by_id = {row.cmd_id: row for row in rows}

        processed = 0
        for cmd_id, ret_code, _ in ack_items:
            row = rows_by_id.get(cmd_id)
            if row is None:
                continue
            row.last_return_code = ret_code
            if ret_code == 0:
                row.status = DeviceCommandStatus.ACKED_OK
                row.acked_at = effective_now
            elif (
                row.command_verb is AdmsCommandVerb.RAW_ADMIN
                and ret_code in {-1002, -1004}
                and self._is_benign_unsupported_raw_admin(row)
            ):
                row.status = DeviceCommandStatus.SUPERSEDED
                row.acked_at = effective_now
            elif ret_code == -1004 and row.attempt_count < row.max_attempts:
                aad_context = build_adms_queue_aad_context(row.device_serial, row.command_uid)
                decrypted_body = self._vault.decrypt_str(
                    row.payload_encrypted,
                    aad_context=aad_context,
                )
                fallback_body = _fallback_fp_command_on_1004(decrypted_body)
                if fallback_body is not None:
                    row.payload_encrypted = self._vault.encrypt_str(
                        fallback_body,
                        aad_context=aad_context,
                    )
                    row.payload_byte_size = len(fallback_body.encode("utf-8"))
                    row.status = DeviceCommandStatus.PENDING
                    row.sent_at = None
                    row.acked_at = None
                else:
                    row.status = DeviceCommandStatus.FAILED_TERMINAL
                    row.acked_at = effective_now
            elif ret_code in _TERMINAL_FATAL_RETURN_CODES or row.attempt_count >= row.max_attempts:
                row.status = DeviceCommandStatus.FAILED_TERMINAL
                row.acked_at = effective_now
            else:
                row.status = DeviceCommandStatus.PENDING
                row.sent_at = None
            processed += 1

        await session.flush()

        if processed > 0:
            remaining_sync = (
                await session.execute(
                    select(DeviceCommandQueue.cmd_id)
                    .where(
                        DeviceCommandQueue.device_serial == norm_serial,
                        DeviceCommandQueue.command_verb.in_(_ALL_IDENTITY_SYNC_VERBS),
                        DeviceCommandQueue.status.in_(
                            [DeviceCommandStatus.PENDING, DeviceCommandStatus.SENT]
                        ),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if remaining_sync is None:
                device = (
                    await session.execute(
                        select(DeviceRecord)
                        .where(DeviceRecord.serial_number == norm_serial)
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if device is not None and device.sync_pending_gate_purge:
                    device.sync_pending_gate_purge = False
                    device.sync_updated_at = effective_now
                    await session.flush()

        return processed

    async def get_device_queue_logs(
        self,
        session: AsyncSession,
        serial_number: str,
        *,
        limit: int = 25,
    ) -> list[DeviceQueueLogEntryResponse]:
        """Return sanitized recent ADMS command queue entries for a hardware terminal."""
        norm_serial = serial_number.strip().upper()
        device = (
            await session.execute(
                select(DeviceRecord.serial_number)
                .where(DeviceRecord.serial_number == norm_serial)
                .limit(1)
            )
        ).scalar_one_or_none()
        if device is None:
            raise AdmsDeviceNotFoundError(f"Device {norm_serial} not found")

        rows = (
            (
                await session.execute(
                    select(DeviceCommandQueue)
                    .where(DeviceCommandQueue.device_serial == norm_serial)
                    .order_by(DeviceCommandQueue.cmd_id.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        entries: list[DeviceQueueLogEntryResponse] = []
        for row in rows:
            error_detail: str | None = None
            if row.status is DeviceCommandStatus.FAILED_TERMINAL or (
                row.last_return_code is not None and row.last_return_code < 0
            ):
                error_detail = describe_adms_return_code(row.last_return_code)
            entries.append(
                DeviceQueueLogEntryResponse(
                    cmd_id=row.cmd_id,
                    device_serial=row.device_serial,
                    command_verb=row.command_verb.value,
                    status=row.status.value,
                    attempt_count=row.attempt_count,
                    max_attempts=row.max_attempts,
                    last_return_code=row.last_return_code,
                    error_detail=error_detail,
                    queued_at=_ensure_aware_utc(row.queued_at),
                    sent_at=_ensure_aware_utc_opt(row.sent_at),
                    acked_at=_ensure_aware_utc_opt(row.acked_at),
                )
            )
        return entries

    async def clear_failed_device_queue(
        self,
        session: AsyncSession,
        serial_number: str,
    ) -> int:
        """Mark terminal FAILED_TERMINAL queue rows SUPERSEDED after operator review."""
        norm_serial = serial_number.strip().upper()
        device = (
            await session.execute(
                select(DeviceRecord.serial_number)
                .where(DeviceRecord.serial_number == norm_serial)
                .limit(1)
            )
        ).scalar_one_or_none()
        if device is None:
            raise AdmsDeviceNotFoundError(f"Device {norm_serial} not found")

        res = await session.execute(
            update(DeviceCommandQueue)
            .where(
                DeviceCommandQueue.device_serial == norm_serial,
                DeviceCommandQueue.status == DeviceCommandStatus.FAILED_TERMINAL,
            )
            .values(status=DeviceCommandStatus.SUPERSEDED)
        )
        await session.flush()
        return int(getattr(res, "rowcount", 0) or 0)

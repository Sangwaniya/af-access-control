"""Native Linux eSSL ADMS push/pull ingestion, 60s gate physics, and live desk approval."""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.logging_guard import scrub_value
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.device import (
    DeviceRecord,
    GateAccessWindow,
    HardwareSpoofAlertError,
    PendingAdmsDevice,
)
from core_server.models.identity import IdentityGatePermission, IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.transaction import GateTransaction
from core_server.models.visitor_rfid import RfidCardInventory, VisitorPass
from core_server.models.watchdog_alert import SecurityWatchdogAlert
from core_server.security.approver_stamp import ApproverTicketManager
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.security.crypto_vault import CryptoVault
from core_server.services.adms_sync_orchestrator import (
    AdmsDeviceNotFoundError,
    AdmsSyncOrchestrator,
    compute_device_duplicate_interval_minutes,
)
from core_server.services.audit_service import AuditService
from core_server.services.biometric_vault_service import (
    BiometricVaultService,
    save_visitor_biometric_entry,
    visitor_zone_allowed_gates,
)
from core_server.services.identity_service import IdentityConflictError, IdentityValidationError
from core_server.services.live_event_bus import LiveEventBus
from core_server.services.network_probe import lookup_kernel_arp_mac
from core_server.services.policy_governance_service import (
    PolicyGovernanceService,
    RuleEvaluationOutcome,
    compute_deterministic_ba_sample,
)
from core_server.services.transaction_logger import TransactionLogger
from shared_contracts.enums import (
    AdmsCommandVerb,
    AlertSeverity,
    AlertStatus,
    BiometricCredentialKind,
    ComplianceAlertTier,
    DeviceCommandStatus,
    DeviceDockState,
    DeviceOperationalMode,
    GatePostureLevel,
    IdentityStatus,
    LateExitActionMode,
    ManualCheckoutSubjectKind,
    PresenceState,
    PunchDecision,
    ResidencyType,
    RfidCardStatus,
    RuleTargetScope,
    StationCategory,
    SystemRole,
    VerificationMethod,
    VisitorPassStatus,
    WallEventKind,
    WatchdogAlertKind,
    parse_adms_verify_mode,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    ApprovalLineageSummary,
    ApproverStampRecord,
    BiometricCredentialUpsertRequest,
    DeskLatestApproverTicketResponse,
    GateCapabilityProfileResponse,
    GateWallLiveEvent,
    GateWallPersonnelBanner,
    StationPolicyPayload,
    WatchdogAlertResponse,
    evaluate_bidirectional_direction,
    evaluate_oneway_gate_direction,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_logger = structlog.get_logger(__name__)
_MAC_RE = re.compile(
    r"^([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})[:-]"
    r"([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})$"
)
_TRANS_FLAG_VALUE = (
    "TransData\tAttLog\tOpLog\tAttPhoto\tEnrollUser\tChgUser\t"
    "EnrollFP\tChgFP\tFPImag\tFACE\tUserPic\tBioPhoto"
)


class AdmsDeviceRejectedError(PermissionError):
    """Raised when an unknown, disabled, or MAC-spoofing terminal contacts /iclock/*."""


@dataclass(frozen=True, slots=True)
class _CachedDeskTicket:
    ticket: str
    approver_stamp: ApproverStampRecord
    expires_at_utc: datetime


def _ensure_aware_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _ensure_aware_utc_opt(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return _ensure_aware_utc(dt)


def _is_outside_identity_validity(identity: IdentityProfile, punch_ist: datetime) -> bool:
    punch_date = punch_ist.date()
    punch_hm = punch_ist.time().replace(second=0, microsecond=0)
    from_time = getattr(identity, "valid_from_time", None) or time(0, 0)
    until_time = getattr(identity, "valid_until_time", None) or time(23, 59)
    if punch_date < identity.valid_from or punch_date > identity.valid_until:
        return True
    if punch_date == identity.valid_from and punch_hm < from_time:
        return True
    if punch_date == identity.valid_until and punch_hm > until_time:
        return True
    return False


def _parse_int_strict(raw: str) -> int | None:
    stripped = raw.strip()
    if not stripped:
        return None
    digits = stripped[1:] if stripped.startswith(("+", "-")) else stripped
    if not digits.isdigit():
        return None
    return int(stripped)


def _normalize_mac_opt(raw: str | None) -> str | None:
    if raw is None:
        return None
    match = _MAC_RE.fullmatch(raw.strip())
    if match is None:
        return None
    return ":".join(part.upper() for part in match.groups())


def _normalize_ip_opt(raw: str | None) -> str | None:
    if raw is None:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        return str(ipaddress.ip_address(stripped))
    except ValueError:
        return None


def extract_client_ip(headers: Mapping[str, str], client_host: str | None) -> str | None:
    """Resolve terminal source IP from proxy headers or socket peer address."""
    lower_headers = {k.lower(): v for k, v in headers.items()}
    forwarded = lower_headers.get("x-forwarded-for")
    if forwarded:
        first_hop = forwarded.split(",", 1)[0].strip()
        resolved = _normalize_ip_opt(first_hop)
        if resolved is not None:
            return resolved
    for key in ("x-real-ip", "x-terminal-ip"):
        resolved = _normalize_ip_opt(lower_headers.get(key))
        if resolved is not None:
            return resolved
    return _normalize_ip_opt(client_host)


def extract_reported_mac(
    headers: Mapping[str, str],
    query_params: Mapping[str, str],
    raw_body: str | None = None,
) -> str | None:
    """Extract normalized MAC address from X-Terminal-MAC, ~MAC, INFO, or options payload."""
    lower_headers = {k.lower(): v for k, v in headers.items()}
    header_mac = _normalize_mac_opt(lower_headers.get("x-terminal-mac"))
    if header_mac is not None:
        return header_mac

    for key in ("~MAC", "MAC", "mac"):
        qp_mac = _normalize_mac_opt(query_params.get(key))
        if qp_mac is not None:
            return qp_mac

    info_raw = query_params.get("INFO") or query_params.get("info") or ""
    for token in info_raw.split(","):
        cleaned = token.strip()
        if cleaned.upper().startswith(("~MAC=", "MAC=")):
            cleaned = cleaned.split("=", 1)[1]
        info_mac = _normalize_mac_opt(cleaned)
        if info_mac is not None:
            return info_mac

    if raw_body:
        for line in raw_body.splitlines():
            for seg in line.split("\t"):
                key, sep, val = seg.partition("=")
                if sep and key.strip().upper() in {"~MAC", "MAC"}:
                    body_mac = _normalize_mac_opt(val)
                    if body_mac is not None:
                        return body_mac
    return None


def _parse_ist_punch_timestamp(raw_ts: str) -> datetime | None:
    cleaned = raw_ts.strip()
    if not cleaned:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            naive = datetime.strptime(cleaned, fmt)
            return naive.replace(tzinfo=_IST_TZ).astimezone(UTC)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=_IST_TZ).astimezone(UTC)
    return parsed.astimezone(UTC)


def _parse_kv_segments(line: str, prefix: str | None = None) -> dict[str, str]:
    text = line.strip()
    if prefix is not None:
        upper_text = text.upper()
        upper_pref = prefix.upper()
        if upper_text.startswith(f"{upper_pref} ") or upper_text.startswith(f"{upper_pref}\t"):
            text = text[len(prefix) + 1 :].lstrip()
    fields: dict[str, str] = {}
    for seg in text.split("\t"):
        key, sep, val = seg.partition("=")
        if sep and key.strip():
            fields[key.strip()] = val.strip()
    return fields


def _window_permits_punch(window: GateAccessWindow | None, punch_ist: datetime) -> bool:
    if window is None:
        return True
    if not window.is_active:
        return False
    if punch_ist.weekday() not in set(window.allowed_weekdays):
        return False
    punch_tod = punch_ist.time()
    start_t = window.start_time_ist
    end_t = window.end_time_ist
    if start_t <= end_t:
        return start_t <= punch_tod <= end_t
    return punch_tod >= start_t or punch_tod <= end_t


def _alert_tier_for_punch_decision(decision: PunchDecision) -> ComplianceAlertTier:
    if decision in {
        PunchDecision.ACCEPTED_IN,
        PunchDecision.ACCEPTED_OUT,
        PunchDecision.APPROVER_BIOMETRIC_STAMP,
    }:
        return ComplianceAlertTier.GREEN
    if decision is PunchDecision.DUPLICATE_IGNORED:
        return ComplianceAlertTier.YELLOW
    return ComplianceAlertTier.RED


def _build_personnel_wall_event(
    *,
    device: DeviceRecord,
    display_pass_code: str,
    full_name: str,
    rank_or_title: str | None,
    category: StationCategory | str,
    unit_or_org: str | None,
    decision: PunchDecision,
    resulting_presence: PresenceState | None,
    event_time: datetime,
    emitted_at: datetime,
    ba_check_prompt_required: bool = False,
) -> GateWallLiveEvent:
    alert_tier = _alert_tier_for_punch_decision(decision)
    if alert_tier is ComplianceAlertTier.GREEN:
        headline = f"GREEN {decision.value} — {display_pass_code} ({full_name})"
    elif alert_tier is ComplianceAlertTier.YELLOW:
        headline = f"YELLOW DUPLICATE COOLDOWN — {display_pass_code} ({full_name})"
    else:
        headline = f"RED {decision.value} — {display_pass_code} ({full_name})"
    if ba_check_prompt_required:
        headline = f"{headline} [BA CHECK REQUIRED]"

    banner = GateWallPersonnelBanner(
        gate_id=device.gate_id,
        device_display_name=device.display_name,
        display_pass_code=display_pass_code,
        full_name=full_name,
        rank_or_title=rank_or_title,
        category=category,
        unit_or_org=unit_or_org,
        decision=decision,
        resulting_presence=resulting_presence,
        alert_tier=alert_tier,
        headline_text=headline,
        ba_check_prompt_required=ba_check_prompt_required,
        event_time=event_time,
    )
    return GateWallLiveEvent(
        event_id=uuid4(),
        event_kind=WallEventKind.PERSONNEL_PUNCH,
        gate_id=device.gate_id,
        emitted_at=emitted_at,
        personnel_banner=banner,
    )


def _modality_allowed_at_gate(
    gate_profile: GateCapabilityProfileResponse | None,
    verify_method: VerificationMethod,
) -> bool:
    if gate_profile is None:
        return True
    if verify_method is VerificationMethod.FACE:
        return gate_profile.biometric_face_enabled
    if verify_method is VerificationMethod.FINGERPRINT:
        return gate_profile.biometric_finger_enabled
    if verify_method is VerificationMethod.RFID_CARD:
        return (
            gate_profile.rfid_card_enabled
            and gate_profile.posture_level is not GatePostureLevel.LEVEL_4_HIGH_ALERT
        )
    return True


def _resolve_effective_cooldown(
    *,
    device: DeviceRecord,
    identity: IdentityProfile,
    active_policy: StationPolicyPayload | None,
    rule_eval: RuleEvaluationOutcome | None,
) -> int:
    if rule_eval is not None and rule_eval.cooldown_override_sec is not None:
        return rule_eval.cooldown_override_sec
    if active_policy is not None:
        cat_override = active_policy.category_cooldown_overrides.get(identity.category.value)
        if cat_override is not None:
            return cat_override
        if device.duplicate_cooldown_sec == 60:
            return active_policy.default_duplicate_cooldown_sec
    return device.duplicate_cooldown_sec


def _evaluate_direction_for_mode(
    operational_mode: DeviceOperationalMode,
    current_state: PresenceState,
    last_accepted_at: datetime | None,
    event_time: datetime,
    cooldown_sec: int,
) -> tuple[PunchDecision, PresenceState]:
    if operational_mode is DeviceOperationalMode.DEDICATED_ENTRY:
        return evaluate_oneway_gate_direction(
            PresenceState.INSIDE,
            current_state,
            last_accepted_at,
            event_time,
            cooldown_sec,
        )
    if operational_mode is DeviceOperationalMode.DEDICATED_EXIT:
        return evaluate_oneway_gate_direction(
            PresenceState.OUTSIDE,
            current_state,
            last_accepted_at,
            event_time,
            cooldown_sec,
        )
    return evaluate_bidirectional_direction(
        current_state,
        last_accepted_at,
        event_time,
        cooldown_sec,
    )


class AdmsIngestionService:
    """Processes ADMS wire handshakes, ATTLOG punches, BIODATA/OPERLOG, and ACKs."""

    def __init__(
        self,
        *,
        vault: CryptoVault,
        audit_service: AuditService,
        tx_logger: TransactionLogger,
        approver_manager: ApproverTicketManager,
        biometric_vault_service: BiometricVaultService,
        sync_orchestrator: AdmsSyncOrchestrator,
        live_event_bus: LiveEventBus | None = None,
        policy_service: PolicyGovernanceService | None = None,
    ) -> None:
        self._vault = vault
        self._audit_service = audit_service
        self._tx_logger = tx_logger
        self._approver_manager = approver_manager
        self._biometric_vault_service = biometric_vault_service
        self._sync_orchestrator = sync_orchestrator
        self._live_event_bus = live_event_bus
        self._policy_service = policy_service
        self._desk_tickets: dict[str, _CachedDeskTicket] = {}
        self._desk_lock = asyncio.Lock()

    async def get_latest_desk_approver_ticket(
        self,
        session: AsyncSession,
        serial_number: str,
    ) -> DeskLatestApproverTicketResponse:
        """Return the active (<60s) Pass Gate / Desk approver ticket if present."""
        norm_serial = serial_number.strip().upper()
        device = (
            await session.execute(
                select(DeviceRecord).where(DeviceRecord.serial_number == norm_serial).limit(1)
            )
        ).scalar_one_or_none()
        if device is None:
            raise AdmsDeviceNotFoundError(f"Device {norm_serial} not found")

        now_utc = datetime.now(UTC)
        async with self._desk_lock:
            cached = self._desk_tickets.get(norm_serial)
            if cached is None:
                return DeskLatestApproverTicketResponse(serial_number=norm_serial, available=False)
            if cached.expires_at_utc <= now_utc:
                del self._desk_tickets[norm_serial]
                return DeskLatestApproverTicketResponse(serial_number=norm_serial, available=False)
            ticket_still_active = await self._approver_manager.is_ticket_active(
                cached.ticket,
                now=now_utc,
            )
            if not ticket_still_active:
                del self._desk_tickets[norm_serial]
                return DeskLatestApproverTicketResponse(serial_number=norm_serial, available=False)
            remaining_sec = max(1, int((cached.expires_at_utc - now_utc).total_seconds()))
            return DeskLatestApproverTicketResponse(
                serial_number=norm_serial,
                available=True,
                ticket=cached.ticket,
                approver_stamp=cached.approver_stamp,
                expires_in_sec=remaining_sec,
            )

    async def _verify_and_update_device(
        self,
        session: AsyncSession,
        *,
        raw_sn: str | None,
        client_ip: str | None,
        reported_mac: str | None,
        now_utc: datetime,
    ) -> DeviceRecord:
        if not raw_sn or not raw_sn.strip():
            _logger.warning(
                "adms_unregistered_device",
                **scrub_value({"serial_number": raw_sn or "", "client_ip": client_ip}),
            )
            raise AdmsDeviceRejectedError("ERROR: UNREGISTERED DEVICE")

        norm_sn = raw_sn.strip().upper()
        arp_mac, _ = lookup_kernel_arp_mac(client_ip) if client_ip is not None else (None, None)
        effective_mac = reported_mac or arp_mac

        if effective_mac is not None:
            mac_owner = (
                await session.execute(
                    select(DeviceRecord)
                    .where(
                        DeviceRecord.mac_address == effective_mac,
                        DeviceRecord.serial_number != norm_sn,
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if mac_owner is not None:
                if mac_owner.serial_number.startswith("AUTO-MAC-"):
                    old_placeholder = mac_owner.serial_number
                    mac_owner.serial_number = norm_sn
                    mac_owner.updated_at = now_utc
                    await session.execute(
                        update(DeviceCommandQueue)
                        .where(DeviceCommandQueue.device_serial == old_placeholder)
                        .values(device_serial=norm_sn)
                    )
                    await session.execute(
                        delete(PendingAdmsDevice).where(PendingAdmsDevice.serial_number == norm_sn)
                    )
                    await self._audit_service.record_event(
                        session,
                        actor_id=None,
                        actor_service_no="ADMS_WIRE_GUARD",
                        actor_role="SYSTEM",
                        action_type="DEVICE_AUTO_BOUND_SERIAL_FROM_MAC",
                        target_type="devices",
                        target_id=norm_sn,
                        before_state={
                            "serial_number": old_placeholder,
                            "mac_address": effective_mac,
                        },
                        after_state={
                            "serial_number": norm_sn,
                            "mac_address": effective_mac,
                            "client_ip": client_ip,
                        },
                    )
                    await session.flush()
                else:
                    spoof_msg = (
                        f"MAC address {effective_mac} is already bound to "
                        f"{mac_owner.serial_number}; foreign SN {norm_sn} rejected"
                    )
                    _logger.warning(
                        "adms_mac_spoof_rejected",
                        **scrub_value(
                            {
                                "serial_number": norm_sn,
                                "claimed_mac": effective_mac,
                                "bound_serial": mac_owner.serial_number,
                                "client_ip": client_ip,
                            }
                        ),
                    )
                    await self._audit_service.record_event(
                        session,
                        actor_id=None,
                        actor_service_no="ADMS_WIRE_GUARD",
                        actor_role="SYSTEM",
                        action_type="HARDWARE_MAC_SPOOF_DETECTED",
                        target_type="devices",
                        target_id=norm_sn,
                        after_state={
                            "claimed_mac": effective_mac,
                            "bound_serial": mac_owner.serial_number,
                            "client_ip": client_ip,
                            "detail": str(HardwareSpoofAlertError(spoof_msg)),
                        },
                    )
                    await session.commit()
                    raise AdmsDeviceRejectedError("ERROR: HARDWARE MAC SPOOF DETECTED")

        device = (
            await session.execute(
                select(DeviceRecord).where(DeviceRecord.serial_number == norm_sn).limit(1)
            )
        ).scalar_one_or_none()
        if device is None:
            existing_pending = (
                await session.execute(
                    select(PendingAdmsDevice)
                    .where(PendingAdmsDevice.serial_number == norm_sn)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if existing_pending is None:
                session.add(
                    PendingAdmsDevice(
                        serial_number=norm_sn,
                        mac_address=effective_mac,
                        last_known_ip=client_ip,
                        first_seen_at=now_utc,
                        last_seen_at=now_utc,
                        seen_count=1,
                        rejected_reason="UNREGISTERED DEVICE",
                    )
                )
                await self._audit_service.record_event(
                    session,
                    actor_id=None,
                    actor_service_no="ADMS_WIRE_GUARD",
                    actor_role="SYSTEM",
                    action_type="DEVICE_DISCOVERED_PENDING",
                    target_type="pending_adms_devices",
                    target_id=norm_sn,
                    after_state={
                        "serial_number": norm_sn,
                        "mac_address": effective_mac,
                        "last_known_ip": client_ip,
                    },
                )
            else:
                existing_pending.last_seen_at = now_utc
                existing_pending.seen_count += 1
                if client_ip is not None:
                    existing_pending.last_known_ip = client_ip
                if effective_mac is not None:
                    existing_pending.mac_address = effective_mac
            await session.commit()
            _logger.warning(
                "adms_unregistered_device_quarantined",
                **scrub_value(
                    {
                        "serial_number": norm_sn,
                        "client_ip": client_ip,
                        "mac_address": effective_mac,
                    }
                ),
            )
            raise AdmsDeviceRejectedError("ERROR: UNREGISTERED DEVICE")

        if not device.is_enabled:
            _logger.warning(
                "adms_unregistered_or_disabled_device",
                **scrub_value({"serial_number": norm_sn, "client_ip": client_ip}),
            )
            raise AdmsDeviceRejectedError("ERROR: UNREGISTERED DEVICE")

        if (
            device.mac_address is not None
            and effective_mac is not None
            and effective_mac != device.mac_address
        ):
            _logger.warning(
                "adms_device_mac_mismatch",
                **scrub_value(
                    {
                        "serial_number": norm_sn,
                        "bound_mac": device.mac_address,
                        "claimed_mac": effective_mac,
                        "client_ip": client_ip,
                    }
                ),
            )
            await self._audit_service.record_event(
                session,
                actor_id=None,
                actor_service_no="ADMS_WIRE_GUARD",
                actor_role="SYSTEM",
                action_type="HARDWARE_MAC_SPOOF_DETECTED",
                target_type="devices",
                target_id=norm_sn,
                before_state={"bound_mac": device.mac_address},
                after_state={"claimed_mac": effective_mac, "client_ip": client_ip},
            )
            await session.commit()
            raise AdmsDeviceRejectedError("ERROR: HARDWARE MAC SPOOF DETECTED")

        if device.mac_address is None and effective_mac is not None:
            device.mac_address = effective_mac

        if client_ip is not None and client_ip != device.last_known_ip:
            previous_ip = device.last_known_ip
            device.last_known_ip = client_ip
            if (
                previous_ip is not None
                and device.dock_state is not DeviceDockState.GUMTI_DOCKED_SYNC
            ):
                device.dock_state = DeviceDockState.GUMTI_DOCKED_SYNC
            _logger.info(
                "adms_gumti_ip_transition",
                **scrub_value(
                    {
                        "serial_number": norm_sn,
                        "previous_ip": previous_ip,
                        "new_ip": client_ip,
                        "dock_state": device.dock_state.value,
                    }
                ),
            )

        device.last_seen_at = now_utc
        device.updated_at = now_utc
        await session.flush()
        return device

    async def touch_device_if_registered(
        self,
        session: AsyncSession,
        *,
        raw_sn: str | None,
        client_ip: str | None,
        reported_mac: str | None,
    ) -> None:
        """Update last_seen_at for known enabled devices on lightweight ping/fdata calls."""
        if not raw_sn or not raw_sn.strip():
            return
        now_utc = datetime.now(UTC)
        try:
            await self._verify_and_update_device(
                session,
                raw_sn=raw_sn,
                client_ip=client_ip,
                reported_mac=reported_mac,
                now_utc=now_utc,
            )
            await session.commit()
        except AdmsDeviceRejectedError:
            await session.rollback()

    async def handle_handshake(
        self,
        session: AsyncSession,
        *,
        raw_sn: str | None,
        client_ip: str | None,
        reported_mac: str | None,
    ) -> str:
        """Validate terminal, trigger connect/reconnect auto-sync, and emit Push v3.x options."""
        now_utc = datetime.now(UTC)
        norm_sn = (raw_sn or "").strip().upper()
        previous_last_seen_at: datetime | None = None
        if norm_sn:
            previous_last_seen_at = (
                await session.execute(
                    select(DeviceRecord.last_seen_at)
                    .where(DeviceRecord.serial_number == norm_sn)
                    .limit(1)
                )
            ).scalar_one_or_none()

        device = await self._verify_and_update_device(
            session,
            raw_sn=raw_sn,
            client_ip=client_ip,
            reported_mac=reported_mac,
            now_utc=now_utc,
        )
        if (
            device.is_enabled
            and device.operational_mode is not DeviceOperationalMode.DORMANT_STANDBY
        ):
            should_auto_sync = (
                device.sync_updated_at is None
                or previous_last_seen_at is None
                or (now_utc - _ensure_aware_utc(previous_last_seen_at)) >= timedelta(seconds=60)
            )
            if should_auto_sync:
                await self._sync_orchestrator.auto_sync_device_on_connect(
                    session,
                    device,
                    now_utc=now_utc,
                )
        active_policy = (
            await self._policy_service.get_active_policy(session)
            if self._policy_service is not None
            else None
        )
        effective_dup_sec = (
            active_policy.default_duplicate_cooldown_sec
            if active_policy is not None and device.duplicate_cooldown_sec == 60
            else device.duplicate_cooldown_sec
        )
        dup_interval_min = compute_device_duplicate_interval_minutes(effective_dup_sec)
        await session.commit()
        lines = (
            f"GET OPTION FROM: {device.serial_number}",
            f"ATTLOGStamp={device.attlog_stamp}",
            f"OPERLOGStamp={device.operlog_stamp}",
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
            f"DuplicatePunchInterval={dup_interval_min}",
        )
        return "\n".join(lines) + "\n"

    async def handle_getrequest(
        self,
        session: AsyncSession,
        *,
        raw_sn: str | None,
        client_ip: str | None,
        reported_mac: str | None,
    ) -> str:
        """Validate terminal, recover stale SENT commands, and serve <1.8MB command batch."""
        now_utc = datetime.now(UTC)
        device = await self._verify_and_update_device(
            session,
            raw_sn=raw_sn,
            client_ip=client_ip,
            reported_mac=reported_mac,
            now_utc=now_utc,
        )
        response_text = await self._sync_orchestrator.checkout_next_command_batch(
            session,
            device.serial_number,
            now_utc,
        )
        await session.commit()
        return response_text

    async def handle_devicecmd(
        self,
        session: AsyncSession,
        *,
        raw_sn: str | None,
        client_ip: str | None,
        reported_mac: str | None,
        raw_body: str,
    ) -> str:
        """Validate terminal and apply /iclock/devicecmd execution ACK transitions."""
        now_utc = datetime.now(UTC)
        device = await self._verify_and_update_device(
            session,
            raw_sn=raw_sn,
            client_ip=client_ip,
            reported_mac=reported_mac,
            now_utc=now_utc,
        )
        await self._sync_orchestrator.process_device_cmd_ack(
            session,
            device.serial_number,
            raw_body,
            now_utc,
        )
        await session.commit()
        return "OK"

    async def _queue_terminal_delete_pin(
        self,
        session: AsyncSession,
        *,
        device_serial: str,
        identity_id: UUID | None,
        pin: int,
    ) -> None:
        if pin < 1:
            return
        await self._sync_orchestrator.enqueue_command(
            session,
            device_serial=device_serial,
            identity_id=identity_id,
            command_verb=AdmsCommandVerb.USERINFO_DELETE,
            raw_body=f"DATA DELETE USERINFO\tPIN={pin}",
        )

    async def _build_identity_lineage_snapshot(
        self,
        identity: IdentityProfile,
    ) -> ApprovalLineageSummary:
        created_stamp = ApproverStampRecord.model_validate(identity.created_approver_stamp)
        renewal_stamp = (
            ApproverStampRecord.model_validate(identity.last_renewal_approver_stamp)
            if identity.last_renewal_approver_stamp is not None
            else None
        )
        return ApprovalLineageSummary(
            created_approval=created_stamp,
            last_renewal_approval=renewal_stamp,
        )

    async def _resolve_identity_alerts_on_exit(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
        now_utc: datetime,
    ) -> None:
        await session.execute(
            update(SecurityWatchdogAlert)
            .where(
                SecurityWatchdogAlert.subject_kind == ManualCheckoutSubjectKind.IDENTITY,
                SecurityWatchdogAlert.subject_id == identity_id,
                SecurityWatchdogAlert.status.in_([AlertStatus.OPEN, AlertStatus.ACKNOWLEDGED]),
            )
            .values(
                status=AlertStatus.RESOLVED,
                resolved_by_service_no="SYSTEM_GATE_EXIT",
                resolved_at=now_utc,
                resolution_note="AUTO_RESOLVED_ON_EXIT_PUNCH",
            )
        )

    async def _record_late_exit_attempt_alert(
        self,
        session: AsyncSession,
        *,
        identity: IdentityProfile,
        device: DeviceRecord,
        punch_time_utc: datetime,
    ) -> GateWallLiveEvent | None:
        dedup_key = (
            f"{WatchdogAlertKind.LATE_EXIT_ATTEMPT.value}:"
            f"{identity.id}:{punch_time_utc.isoformat()}"
        )
        existing = (
            await session.execute(
                select(SecurityWatchdogAlert.id)
                .where(SecurityWatchdogAlert.dedup_key == dedup_key)
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return None

        alert = SecurityWatchdogAlert(
            dedup_key=dedup_key,
            alert_kind=WatchdogAlertKind.LATE_EXIT_ATTEMPT,
            severity=AlertSeverity.WARNING,
            status=AlertStatus.OPEN,
            subject_kind=ManualCheckoutSubjectKind.IDENTITY,
            subject_id=identity.id,
            subject_code=identity.display_pass_code,
            subject_display_name=identity.full_name,
            gate_id=device.gate_id,
            triggered_at=punch_time_utc,
            detail_message=(
                f"Late exit attempt outside permitted window at {device.display_name} "
                f"({device.gate_id})"
            )[:320],
        )
        session.add(alert)
        await session.flush()
        alert_dto = WatchdogAlertResponse(
            id=alert.id,
            alert_kind=alert.alert_kind,
            severity=alert.severity,
            status=alert.status,
            subject_kind=alert.subject_kind,
            subject_id=alert.subject_id,
            subject_code=alert.subject_code,
            subject_display_name=alert.subject_display_name,
            gate_id=alert.gate_id,
            triggered_at=alert.triggered_at,
            detail_message=alert.detail_message,
            acknowledged_by=alert.acknowledged_by_service_no,
            resolved_at=alert.resolved_at,
        )
        return GateWallLiveEvent(
            event_id=uuid4(),
            event_kind=WallEventKind.WATCHDOG_ALERT,
            gate_id=device.gate_id,
            emitted_at=punch_time_utc,
            watchdog_alert=alert_dto,
        )

    async def _handle_operator_desk_scan(
        self,
        session: AsyncSession,
        *,
        device: DeviceRecord,
        operator: SystemOperator,
        pin: int,
        verify_method: VerificationMethod,
        punch_time_utc: datetime,
        now_utc: datetime,
        raw_line: str,
        pending_events: list[GateWallLiveEvent],
    ) -> None:
        if verify_method not in {VerificationMethod.FACE, VerificationMethod.FINGERPRINT}:
            await self._tx_logger.record_gate_transaction(
                session,
                event_time=punch_time_utc,
                device_serial=device.serial_number,
                device_display_name=device.display_name,
                gate_id=device.gate_id,
                device_pin=pin,
                verify_method=verify_method,
                decision=PunchDecision.DENIED_GATE_UNAUTHORIZED,
                resulting_presence=None,
                identity_id=None,
                service_no_snapshot=operator.service_no,
                full_name_snapshot=operator.full_name,
                category_snapshot=operator.role.value,
                raw_payload=raw_line,
            )
            pending_events.append(
                _build_personnel_wall_event(
                    device=device,
                    display_pass_code=operator.service_no,
                    full_name=operator.full_name,
                    rank_or_title=operator.rank,
                    category=operator.role.value,
                    unit_or_org=None,
                    decision=PunchDecision.DENIED_GATE_UNAUTHORIZED,
                    resulting_presence=None,
                    event_time=punch_time_utc,
                    emitted_at=now_utc,
                )
            )
            return

        ticket, stamp, expires_at_ist = await self._approver_manager.mint_ticket(
            approver_id=operator.id,
            approver_service_no=operator.service_no,
            approver_rank=operator.rank,
            approver_full_name=operator.full_name,
            role=operator.role,
            can_approve_passes=operator.can_approve_passes,
            verify_method=verify_method,
            device_serial=device.serial_number,
            device_display_name=device.display_name,
            device_mode=device.operational_mode,
            action=APPROVER_ACTION_PASS,
        )
        async with self._desk_lock:
            self._desk_tickets[device.serial_number] = _CachedDeskTicket(
                ticket=ticket,
                approver_stamp=stamp,
                expires_at_utc=expires_at_ist.astimezone(UTC),
            )

        await self._tx_logger.record_gate_transaction(
            session,
            event_time=punch_time_utc,
            device_serial=device.serial_number,
            device_display_name=device.display_name,
            gate_id=device.gate_id,
            device_pin=pin,
            verify_method=verify_method,
            decision=PunchDecision.APPROVER_BIOMETRIC_STAMP,
            resulting_presence=None,
            identity_id=None,
            service_no_snapshot=operator.service_no,
            full_name_snapshot=operator.full_name,
            category_snapshot=operator.role.value,
            approver_lineage=stamp,
            raw_payload=raw_line,
        )
        await self._audit_service.record_event(
            session,
            actor_id=operator.id,
            actor_service_no=operator.service_no,
            actor_role=operator.role.value,
            action_type="APPROVER_TICKET_MINTED_WIRE",
            target_type="devices",
            target_id=device.serial_number,
            after_state={
                "action": APPROVER_ACTION_PASS,
                "verify_method": verify_method.value,
                "device_pin": pin,
            },
            approver_stamp=stamp,
        )
        pending_events.append(
            _build_personnel_wall_event(
                device=device,
                display_pass_code=operator.service_no,
                full_name=operator.full_name,
                rank_or_title=operator.rank,
                category=operator.role.value,
                unit_or_org=None,
                decision=PunchDecision.APPROVER_BIOMETRIC_STAMP,
                resulting_presence=None,
                event_time=punch_time_utc,
                emitted_at=now_utc,
            )
        )

    async def _evaluate_out_of_order_historical_punch(
        self,
        session: AsyncSession,
        *,
        identity: IdentityProfile,
        punch_time_utc: datetime,
        last_punch_utc: datetime,
        cooldown_sec: int,
        operational_mode: DeviceOperationalMode = DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ) -> tuple[PunchDecision, PresenceState]:
        if (last_punch_utc - punch_time_utc).total_seconds() < cooldown_sec:
            return (PunchDecision.DUPLICATE_IGNORED, identity.presence_state)

        prior_tx = (
            await session.execute(
                select(GateTransaction)
                .where(
                    GateTransaction.identity_id == identity.id,
                    GateTransaction.event_time < punch_time_utc,
                    GateTransaction.decision.in_(
                        [PunchDecision.ACCEPTED_IN, PunchDecision.ACCEPTED_OUT]
                    ),
                )
                .order_by(GateTransaction.event_time.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        if prior_tx is None:
            return _evaluate_direction_for_mode(
                operational_mode,
                PresenceState.OUTSIDE,
                None,
                punch_time_utc,
                cooldown_sec,
            )

        prior_time_utc = _ensure_aware_utc(prior_tx.event_time)
        prior_presence = prior_tx.resulting_presence or PresenceState.OUTSIDE
        return _evaluate_direction_for_mode(
            operational_mode,
            prior_presence,
            prior_time_utc,
            punch_time_utc,
            cooldown_sec,
        )

    async def _check_gate_and_window_access(
        self,
        session: AsyncSession,
        *,
        identity: IdentityProfile,
        device: DeviceRecord,
        punch_ist: datetime,
        gate_profile: GateCapabilityProfileResponse | None = None,
        active_policy: StationPolicyPayload | None = None,
        allow_temporary_window_bypass: bool = False,
    ) -> PunchDecision | None:
        all_perm_rows = (
            (
                await session.execute(
                    select(IdentityGatePermission).where(
                        IdentityGatePermission.identity_id == identity.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        perms = [row for row in all_perm_rows if row.is_allowed]
        explicit_gate_deny = any(
            not row.is_allowed and row.gate_id == device.gate_id for row in all_perm_rows
        )
        window_codes = {perm.window_code for perm in perms if perm.window_code is not None}
        windows_by_code: dict[str, GateAccessWindow] = {}
        if window_codes:
            win_rows = (
                (
                    await session.execute(
                        select(GateAccessWindow).where(
                            GateAccessWindow.window_code.in_(window_codes)
                        )
                    )
                )
                .scalars()
                .all()
            )
            windows_by_code = {win.window_code: win for win in win_rows}

        bypass_time_window = allow_temporary_window_bypass or (
            gate_profile is not None
            and (
                not gate_profile.time_window_check_enabled
                or gate_profile.posture_level is GatePostureLevel.LEVEL_1_EMERGENCY_SCRAMBLE
            )
        )

        gate_perm = next((perm for perm in perms if perm.gate_id == device.gate_id), None)
        if gate_perm is None:
            is_scramble = (
                gate_profile is not None
                and gate_profile.posture_level is GatePostureLevel.LEVEL_1_EMERGENCY_SCRAMBLE
            )
            fast_track_gates = (
                {g.strip().upper() for g in active_policy.veteran_fast_track_gates}
                if active_policy is not None and active_policy.veteran_fast_track_enabled
                else set()
            )
            is_veteran_fast_track = (
                identity.category is StationCategory.EX_SERVICEMAN
                and device.gate_id in fast_track_gates
            )
            if not explicit_gate_deny and ((is_scramble and bool(perms)) or is_veteran_fast_track):
                return None
            await self._queue_terminal_delete_pin(
                session,
                device_serial=device.serial_number,
                identity_id=identity.id,
                pin=identity.device_pin or 0,
            )
            return PunchDecision.DENIED_GATE_UNAUTHORIZED

        if bypass_time_window:
            return None

        if gate_perm.window_code is not None:
            window = windows_by_code.get(gate_perm.window_code)
            if window is None or device.gate_id not in set(window.allowed_gate_ids):
                return PunchDecision.DENIED_TIME_WINDOW
            if not _window_permits_punch(window, punch_ist):
                return PunchDecision.DENIED_TIME_WINDOW
        return None

    async def _process_attlog_line(
        self,
        session: AsyncSession,
        *,
        device: DeviceRecord,
        raw_line: str,
        now_utc: datetime,
        pending_events: list[GateWallLiveEvent],
    ) -> bool:
        parts = raw_line.split("\t")
        if len(parts) < 4:
            return False
        pin = _parse_int_strict(parts[0])
        punch_time_utc = _parse_ist_punch_timestamp(parts[1])
        verify_code = _parse_int_strict(parts[3])
        if pin is None or punch_time_utc is None or verify_code is None:
            return False
        try:
            verify_method = parse_adms_verify_mode(verify_code)
        except ValueError:
            return False

        punch_ist = punch_time_utc.astimezone(_IST_TZ)

        if device.sync_pending_gate_purge:
            blocked_identity = (
                await session.execute(
                    select(IdentityProfile).where(IdentityProfile.device_pin == pin).limit(1)
                )
            ).scalar_one_or_none()
            blocked_lineage = (
                await self._build_identity_lineage_snapshot(blocked_identity)
                if blocked_identity is not None
                else None
            )
            await self._tx_logger.record_gate_transaction(
                session,
                event_time=punch_time_utc,
                device_serial=device.serial_number,
                device_display_name=device.display_name,
                gate_id=device.gate_id,
                device_pin=pin,
                verify_method=verify_method,
                decision=PunchDecision.DENIED_GATE_UNAUTHORIZED,
                resulting_presence=(
                    blocked_identity.presence_state if blocked_identity is not None else None
                ),
                identity_id=blocked_identity.id if blocked_identity is not None else None,
                service_no_snapshot=(
                    blocked_identity.display_pass_code if blocked_identity is not None else None
                ),
                full_name_snapshot=(
                    blocked_identity.full_name if blocked_identity is not None else None
                ),
                category_snapshot=(
                    blocked_identity.category.value if blocked_identity is not None else None
                ),
                approver_lineage=blocked_lineage,
                raw_payload=raw_line,
            )
            _logger.warning(
                "adms_punch_blocked_sync_pending",
                **scrub_value(
                    {
                        "serial_number": device.serial_number,
                        "gate_id": device.gate_id,
                        "pin": pin,
                    }
                ),
            )
            pending_events.append(
                _build_personnel_wall_event(
                    device=device,
                    display_pass_code=(
                        blocked_identity.display_pass_code
                        if blocked_identity is not None
                        else f"PIN-{pin}"
                    ),
                    full_name=(
                        blocked_identity.full_name
                        if blocked_identity is not None
                        else "SYNC PENDING - WAIT"
                    ),
                    rank_or_title=(
                        blocked_identity.rank_or_title if blocked_identity is not None else None
                    ),
                    category=(
                        blocked_identity.category
                        if blocked_identity is not None
                        else "UNREGISTERED"
                    ),
                    unit_or_org=(
                        blocked_identity.unit_or_org if blocked_identity is not None else None
                    ),
                    decision=PunchDecision.DENIED_GATE_UNAUTHORIZED,
                    resulting_presence=(
                        blocked_identity.presence_state if blocked_identity is not None else None
                    ),
                    event_time=punch_time_utc,
                    emitted_at=now_utc,
                )
            )
            return True

        # Rule A — Pass Gate / Desk Live Operator Biometric Scan
        if device.operational_mode in {
            DeviceOperationalMode.PASS_GATE_ENROLL_IN,
            DeviceOperationalMode.ENROLLMENT_DESK,
        }:
            operator = (
                await session.execute(
                    select(SystemOperator)
                    .where(
                        SystemOperator.device_pin == pin,
                        SystemOperator.is_active.is_(True),
                        or_(
                            SystemOperator.can_approve_passes.is_(True),
                            SystemOperator.is_device_super_admin.is_(True),
                        ),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if operator is not None:
                if operator.can_approve_passes:
                    await self._handle_operator_desk_scan(
                        session,
                        device=device,
                        operator=operator,
                        pin=pin,
                        verify_method=verify_method,
                        punch_time_utc=punch_time_utc,
                        now_utc=now_utc,
                        raw_line=raw_line,
                        pending_events=pending_events,
                    )
                return True

        # Rule B — Indoor Pass Section Counting (Pass Section sits INSIDE G2 Main Gate:
        # punching here counts active holders INSIDE and never flips OUTSIDE)
        if device.gate_id == "PASS_SECTION" or device.operational_mode in {
            DeviceOperationalMode.PASS_GATE_ENROLL_IN,
            DeviceOperationalMode.ENROLLMENT_DESK,
        }:
            pass_identity = (
                await session.execute(
                    select(IdentityProfile).where(IdentityProfile.device_pin == pin).limit(1)
                )
            ).scalar_one_or_none()
            if pass_identity is None:
                if await self._process_visitor_attlog_punch(
                    session,
                    device=device,
                    pin=pin,
                    verify_method=verify_method,
                    punch_time_utc=punch_time_utc,
                    now_utc=now_utc,
                    raw_line=raw_line,
                    gate_profile=None,
                    pending_events=pending_events,
                    is_pass_desk=True,
                ):
                    return True
                if await self._is_active_standby_operator_pin(session, pin, punch_ist.date()):
                    return True
                await self._queue_terminal_delete_pin(
                    session,
                    device_serial=device.serial_number,
                    identity_id=None,
                    pin=pin,
                )
                return True
            pass_lineage = await self._build_identity_lineage_snapshot(pass_identity)
            if pass_identity.status is IdentityStatus.EXPIRED or _is_outside_identity_validity(
                pass_identity, punch_ist
            ):
                pass_decision = PunchDecision.DENIED_EXPIRED
                resulting_state = pass_identity.presence_state
            elif pass_identity.status is not IdentityStatus.ACTIVE:
                pass_decision = PunchDecision.DENIED_SUSPENDED
                resulting_state = pass_identity.presence_state
            elif pass_identity.presence_state is PresenceState.OUTSIDE:
                pass_identity.presence_state = PresenceState.INSIDE
                pass_identity.last_accepted_punch_at = punch_time_utc
                pass_identity.last_gate_id = device.gate_id
                pass_identity.last_device_serial = device.serial_number
                pass_identity.updated_at = now_utc
                pass_decision = PunchDecision.ACCEPTED_IN
                resulting_state = PresenceState.INSIDE
                await session.flush()
            else:
                pass_decision = PunchDecision.DUPLICATE_IGNORED
                resulting_state = PresenceState.INSIDE

            if pass_decision is not PunchDecision.DUPLICATE_IGNORED:
                await self._tx_logger.record_gate_transaction(
                    session,
                    event_time=punch_time_utc,
                    device_serial=device.serial_number,
                    device_display_name=device.display_name,
                    gate_id=device.gate_id,
                    device_pin=pin,
                    verify_method=verify_method,
                    decision=pass_decision,
                    resulting_presence=resulting_state,
                    identity_id=pass_identity.id,
                    service_no_snapshot=pass_identity.display_pass_code,
                    full_name_snapshot=pass_identity.full_name,
                    category_snapshot=pass_identity.category.value,
                    approver_lineage=pass_lineage,
                    raw_payload=raw_line,
                )
            pending_events.append(
                _build_personnel_wall_event(
                    device=device,
                    display_pass_code=pass_identity.display_pass_code,
                    full_name=pass_identity.full_name,
                    rank_or_title=pass_identity.rank_or_title,
                    category=pass_identity.category,
                    unit_or_org=pass_identity.unit_or_org,
                    decision=pass_decision,
                    resulting_presence=resulting_state,
                    event_time=punch_time_utc,
                    emitted_at=now_utc,
                )
            )
            return True

        identity = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.device_pin == pin).limit(1)
            )
        ).scalar_one_or_none()

        gate_profile = (
            await self._policy_service.get_effective_gate_capability(
                session,
                device.gate_id,
                as_of_time=punch_time_utc,
            )
            if self._policy_service is not None
            else None
        )
        active_policy = (
            await self._policy_service.get_active_policy(session)
            if self._policy_service is not None
            else None
        )
        tv_broadcast_ok = gate_profile is None or gate_profile.tv_wall_broadcast_enabled

        # Rule C — DORMANT_STANDBY Gate (G7_TARANG when dormant)
        if device.operational_mode is DeviceOperationalMode.DORMANT_STANDBY:
            lineage = (
                await self._build_identity_lineage_snapshot(identity)
                if identity is not None
                else None
            )
            await self._tx_logger.record_gate_transaction(
                session,
                event_time=punch_time_utc,
                device_serial=device.serial_number,
                device_display_name=device.display_name,
                gate_id=device.gate_id,
                device_pin=pin,
                verify_method=verify_method,
                decision=PunchDecision.DENIED_GATE_UNAUTHORIZED,
                resulting_presence=identity.presence_state if identity is not None else None,
                identity_id=identity.id if identity is not None else None,
                service_no_snapshot=identity.display_pass_code if identity is not None else None,
                full_name_snapshot=identity.full_name if identity is not None else None,
                category_snapshot=identity.category.value if identity is not None else None,
                approver_lineage=lineage,
                raw_payload=raw_line,
            )
            if tv_broadcast_ok:
                pending_events.append(
                    _build_personnel_wall_event(
                        device=device,
                        display_pass_code=(
                            identity.display_pass_code if identity is not None else f"PIN-{pin}"
                        ),
                        full_name=(
                            identity.full_name if identity is not None else "UNREGISTERED PIN"
                        ),
                        rank_or_title=identity.rank_or_title if identity is not None else None,
                        category=identity.category if identity is not None else "UNREGISTERED",
                        unit_or_org=identity.unit_or_org if identity is not None else None,
                        decision=PunchDecision.DENIED_GATE_UNAUTHORIZED,
                        resulting_presence=identity.presence_state
                        if identity is not None
                        else None,
                        event_time=punch_time_utc,
                        emitted_at=now_utc,
                    )
                )
            return True

        # Rule D — Live Gate & Roaming Handheld Validation
        if identity is None:
            if await self._process_visitor_attlog_punch(
                session,
                device=device,
                pin=pin,
                verify_method=verify_method,
                punch_time_utc=punch_time_utc,
                now_utc=now_utc,
                raw_line=raw_line,
                gate_profile=gate_profile,
                pending_events=pending_events,
                is_pass_desk=False,
                tv_broadcast_ok=tv_broadcast_ok,
            ):
                return True
            if await self._is_active_standby_operator_pin(session, pin, punch_ist.date()):
                return True
            await self._queue_terminal_delete_pin(
                session,
                device_serial=device.serial_number,
                identity_id=None,
                pin=pin,
            )
            await self._tx_logger.record_gate_transaction(
                session,
                event_time=punch_time_utc,
                device_serial=device.serial_number,
                device_display_name=device.display_name,
                gate_id=device.gate_id,
                device_pin=pin,
                verify_method=verify_method,
                decision=PunchDecision.DENIED_GATE_UNAUTHORIZED,
                resulting_presence=None,
                identity_id=None,
                raw_payload=raw_line,
            )
            if tv_broadcast_ok:
                pending_events.append(
                    _build_personnel_wall_event(
                        device=device,
                        display_pass_code=f"PIN-{pin}",
                        full_name="UNREGISTERED PIN",
                        rank_or_title=None,
                        category="UNREGISTERED",
                        unit_or_org=None,
                        decision=PunchDecision.DENIED_GATE_UNAUTHORIZED,
                        resulting_presence=None,
                        event_time=punch_time_utc,
                        emitted_at=now_utc,
                    )
                )
            return True

        lineage = await self._build_identity_lineage_snapshot(identity)

        rule_eval: RuleEvaluationOutcome | None = (
            await self._policy_service.evaluate_custom_rules(
                session,
                target_scope=RuleTargetScope.PERSONNEL_PUNCH,
                event_time=punch_time_utc,
                gate_id=device.gate_id,
                category=identity.category,
                verify_method=verify_method,
                residency_type=identity.residency_type,
                pv_status=identity.pv_status,
                custom_metadata=identity.custom_metadata,
            )
            if self._policy_service is not None
            else None
        )

        denied_decision: PunchDecision | None = None
        late_exit_allow_with_alert = False
        if identity.status is IdentityStatus.EXPIRED or _is_outside_identity_validity(
            identity, punch_ist
        ):
            denied_decision = PunchDecision.DENIED_EXPIRED
            await self._queue_terminal_delete_pin(
                session,
                device_serial=device.serial_number,
                identity_id=identity.id,
                pin=pin,
            )
        elif identity.status is not IdentityStatus.ACTIVE:
            denied_decision = PunchDecision.DENIED_SUSPENDED
            await self._queue_terminal_delete_pin(
                session,
                device_serial=device.serial_number,
                identity_id=identity.id,
                pin=pin,
            )
        elif not _modality_allowed_at_gate(gate_profile, verify_method):
            denied_decision = PunchDecision.DENIED_GATE_UNAUTHORIZED
        elif rule_eval is not None and rule_eval.denied:
            denied_decision = PunchDecision.DENIED_GATE_UNAUTHORIZED
        else:
            denied_decision = await self._check_gate_and_window_access(
                session,
                identity=identity,
                device=device,
                punch_ist=punch_ist,
                gate_profile=gate_profile,
                active_policy=active_policy,
                allow_temporary_window_bypass=(
                    rule_eval is not None and rule_eval.allow_temporary_window_bypass
                ),
            )
            if (
                denied_decision is PunchDecision.DENIED_TIME_WINDOW
                and identity.presence_state is PresenceState.INSIDE
                and str(identity.residency_type) != ResidencyType.INSIDE_QUARTER.value
                and (
                    active_policy is None
                    or active_policy.late_exit_action_mode is LateExitActionMode.ALLOW_WITH_ALERT
                )
            ):
                denied_decision = None
                late_exit_allow_with_alert = True

        if denied_decision is not None:
            await self._tx_logger.record_gate_transaction(
                session,
                event_time=punch_time_utc,
                device_serial=device.serial_number,
                device_display_name=device.display_name,
                gate_id=device.gate_id,
                device_pin=pin,
                verify_method=verify_method,
                decision=denied_decision,
                resulting_presence=identity.presence_state,
                identity_id=identity.id,
                service_no_snapshot=identity.display_pass_code,
                full_name_snapshot=identity.full_name,
                category_snapshot=identity.category.value,
                approver_lineage=lineage,
                raw_payload=raw_line,
            )
            if tv_broadcast_ok:
                pending_events.append(
                    _build_personnel_wall_event(
                        device=device,
                        display_pass_code=identity.display_pass_code,
                        full_name=identity.full_name,
                        rank_or_title=identity.rank_or_title,
                        category=identity.category,
                        unit_or_org=identity.unit_or_org,
                        decision=denied_decision,
                        resulting_presence=identity.presence_state,
                        event_time=punch_time_utc,
                        emitted_at=now_utc,
                    )
                )
            if (
                denied_decision is PunchDecision.DENIED_TIME_WINDOW
                and identity.presence_state is PresenceState.INSIDE
                and str(identity.residency_type) != ResidencyType.INSIDE_QUARTER.value
            ):
                late_alert_event = await self._record_late_exit_attempt_alert(
                    session,
                    identity=identity,
                    device=device,
                    punch_time_utc=punch_time_utc,
                )
                if late_alert_event is not None and tv_broadcast_ok:
                    pending_events.append(late_alert_event)
            return True

        effective_cooldown = _resolve_effective_cooldown(
            device=device,
            identity=identity,
            active_policy=active_policy,
            rule_eval=rule_eval,
        )
        ba_prompt_required = False
        if gate_profile is not None and gate_profile.random_ba_check_pct > 0:
            sample = compute_deterministic_ba_sample(
                gate_id=device.gate_id,
                subject_key=identity.display_pass_code,
                event_time=punch_time_utc,
            )
            if sample < gate_profile.random_ba_check_pct:
                ba_prompt_required = True
        if rule_eval is not None and rule_eval.require_ba_check_prompt:
            ba_prompt_required = True

        last_punch_utc = _ensure_aware_utc_opt(identity.last_accepted_punch_at)
        if last_punch_utc is not None and punch_time_utc < last_punch_utc:
            hist_decision, hist_presence = await self._evaluate_out_of_order_historical_punch(
                session,
                identity=identity,
                punch_time_utc=punch_time_utc,
                last_punch_utc=last_punch_utc,
                cooldown_sec=effective_cooldown,
                operational_mode=device.operational_mode,
            )
            if hist_decision is not PunchDecision.DUPLICATE_IGNORED:
                await self._tx_logger.record_gate_transaction(
                    session,
                    event_time=punch_time_utc,
                    device_serial=device.serial_number,
                    device_display_name=device.display_name,
                    gate_id=device.gate_id,
                    device_pin=pin,
                    verify_method=verify_method,
                    decision=hist_decision,
                    resulting_presence=hist_presence,
                    identity_id=identity.id,
                    service_no_snapshot=identity.display_pass_code,
                    full_name_snapshot=identity.full_name,
                    category_snapshot=identity.category.value,
                    approver_lineage=lineage,
                    raw_payload=raw_line,
                )
            if tv_broadcast_ok:
                pending_events.append(
                    _build_personnel_wall_event(
                        device=device,
                        display_pass_code=identity.display_pass_code,
                        full_name=identity.full_name,
                        rank_or_title=identity.rank_or_title,
                        category=identity.category,
                        unit_or_org=identity.unit_or_org,
                        decision=hist_decision,
                        resulting_presence=hist_presence,
                        event_time=punch_time_utc,
                        emitted_at=now_utc,
                        ba_check_prompt_required=(
                            ba_prompt_required
                            and hist_decision
                            in {PunchDecision.ACCEPTED_IN, PunchDecision.ACCEPTED_OUT}
                        ),
                    )
                )
            return True

        decision, next_presence = _evaluate_direction_for_mode(
            device.operational_mode,
            identity.presence_state,
            last_punch_utc,
            punch_time_utc,
            effective_cooldown,
        )
        if decision in {PunchDecision.ACCEPTED_IN, PunchDecision.ACCEPTED_OUT}:
            identity.presence_state = next_presence
            identity.last_accepted_punch_at = punch_time_utc
            identity.last_gate_id = device.gate_id
            identity.last_device_serial = device.serial_number
            identity.updated_at = now_utc
            if decision is PunchDecision.ACCEPTED_OUT:
                await self._resolve_identity_alerts_on_exit(
                    session,
                    identity_id=identity.id,
                    now_utc=now_utc,
                )
                if late_exit_allow_with_alert:
                    late_alert_event = await self._record_late_exit_attempt_alert(
                        session,
                        identity=identity,
                        device=device,
                        punch_time_utc=punch_time_utc,
                    )
                    if late_alert_event is not None and tv_broadcast_ok:
                        pending_events.append(late_alert_event)
            await session.flush()

        if decision is not PunchDecision.DUPLICATE_IGNORED:
            await self._tx_logger.record_gate_transaction(
                session,
                event_time=punch_time_utc,
                device_serial=device.serial_number,
                device_display_name=device.display_name,
                gate_id=device.gate_id,
                device_pin=pin,
                verify_method=verify_method,
                decision=decision,
                resulting_presence=next_presence,
                identity_id=identity.id,
                service_no_snapshot=identity.display_pass_code,
                full_name_snapshot=identity.full_name,
                category_snapshot=identity.category.value,
                approver_lineage=lineage,
                raw_payload=raw_line,
            )
        if tv_broadcast_ok:
            pending_events.append(
                _build_personnel_wall_event(
                    device=device,
                    display_pass_code=identity.display_pass_code,
                    full_name=identity.full_name,
                    rank_or_title=identity.rank_or_title,
                    category=identity.category,
                    unit_or_org=identity.unit_or_org,
                    decision=decision,
                    resulting_presence=next_presence,
                    event_time=punch_time_utc,
                    emitted_at=now_utc,
                    ba_check_prompt_required=(
                        ba_prompt_required
                        and decision in {PunchDecision.ACCEPTED_IN, PunchDecision.ACCEPTED_OUT}
                    ),
                )
            )
        return True

    async def _is_active_standby_operator_pin(
        self,
        session: AsyncSession,
        pin: int,
        as_of_date: date,
    ) -> bool:
        op = (
            await session.execute(
                select(SystemOperator)
                .where(
                    SystemOperator.device_pin == pin,
                    SystemOperator.is_active.is_(True),
                    SystemOperator.is_device_super_admin.is_(True),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if op is None:
            return False
        return not (
            op.device_admin_valid_until is not None and op.device_admin_valid_until < as_of_date
        )

    async def _store_captured_credential(
        self,
        session: AsyncSession,
        *,
        device: DeviceRecord,
        pin: int,
        credential_kind: BiometricCredentialKind,
        slot_no: int,
        bio_type_code: int,
        major_ver: int,
        minor_ver: int,
        is_duress: bool,
        template_b64: str,
        now_utc: datetime,
    ) -> UUID | None:
        if device.operational_mode not in {
            DeviceOperationalMode.PASS_GATE_ENROLL_IN,
            DeviceOperationalMode.ENROLLMENT_DESK,
        }:
            return None

        identity = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.device_pin == pin).limit(1)
            )
        ).scalar_one_or_none()
        if identity is None:
            operator = (
                await session.execute(
                    select(SystemOperator)
                    .where(SystemOperator.device_pin == pin, SystemOperator.is_active.is_(True))
                    .limit(1)
                )
            ).scalar_one_or_none()
            if operator is None:
                visitor_pass = (
                    await session.execute(
                        select(VisitorPass).where(VisitorPass.device_pin == pin).limit(1)
                    )
                ).scalar_one_or_none()
                if visitor_pass is None or visitor_pass.status in {
                    VisitorPassStatus.CHECKED_OUT_CLOSED,
                    VisitorPassStatus.REVOKED,
                }:
                    return None
                try:
                    raw_bytes = base64.b64decode(template_b64.encode("ascii"), validate=True)
                    save_visitor_biometric_entry(
                        self._vault,
                        visitor_pass,
                        credential_kind=credential_kind,
                        slot_no=slot_no,
                        bio_type_code=bio_type_code,
                        major_ver=major_ver,
                        minor_ver=minor_ver,
                        is_duress=is_duress,
                        byte_size=len(raw_bytes),
                        template_b64=template_b64,
                        captured_by_device_serial=device.serial_number,
                        captured_at=now_utc,
                    )
                    if (
                        credential_kind
                        in {
                            BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO,
                            BiometricCredentialKind.USER_REFERENCE_PIC,
                        }
                        and len(raw_bytes) > 0
                        and visitor_pass.visitor_photo_encrypted is None
                    ):
                        visitor_pass.visitor_photo_encrypted = self._vault.encrypt_str(
                            template_b64,
                            aad_context=f"visitor_photo:{visitor_pass.id}",
                        )
                    if (
                        credential_kind
                        in {
                            BiometricCredentialKind.VISIBLE_FACE_BIODATA,
                            BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO,
                            BiometricCredentialKind.FINGERPRINT_TMP,
                        }
                        and visitor_pass.status
                        in {VisitorPassStatus.CHECKED_IN_ACTIVE, VisitorPassStatus.OVERSTAY_ALERT}
                        and not visitor_pass.biometric_verified_in
                    ):
                        visitor_pass.biometric_verified_in = True
                        visitor_pass.updated_at = now_utc
                        bio_verify_method = (
                            VerificationMethod.FACE
                            if credential_kind
                            in {
                                BiometricCredentialKind.VISIBLE_FACE_BIODATA,
                                BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO,
                            }
                            else VerificationMethod.FINGERPRINT
                        )
                        v_lineage = (
                            ApprovalLineageSummary(
                                created_approval=ApproverStampRecord.model_validate(
                                    visitor_pass.created_approver_stamp
                                )
                            )
                            if visitor_pass.created_approver_stamp
                            else None
                        )
                        await self._tx_logger.record_gate_transaction(
                            session,
                            event_time=now_utc,
                            device_serial=device.serial_number,
                            device_display_name=device.display_name,
                            gate_id=device.gate_id,
                            device_pin=pin,
                            verify_method=bio_verify_method,
                            decision=PunchDecision.ACCEPTED_IN,
                            resulting_presence=PresenceState.INSIDE,
                            identity_id=None,
                            service_no_snapshot=visitor_pass.pass_number,
                            full_name_snapshot=visitor_pass.visitor_full_name,
                            category_snapshot=f"VISITOR_{visitor_pass.assigned_zone.value}",
                            approver_lineage=v_lineage,
                            raw_payload=f"VISITOR_BIOMETRIC_CAPTURE:{credential_kind.value}",
                        )
                    else:
                        visitor_pass.updated_at = now_utc
                    await session.flush()
                except Exception as exc:
                    _logger.warning(
                        "adms_visitor_biometric_capture_skipped",
                        **scrub_value(
                            {
                                "serial_number": device.serial_number,
                                "device_pin": pin,
                                "credential_kind": credential_kind.value,
                                "reason": str(exc),
                            }
                        ),
                    )
                    return None
                return visitor_pass.id
            op_principal = OperatorPrincipal(
                id=operator.id,
                service_no=operator.service_no,
                rank=operator.rank,
                full_name=operator.full_name,
                role=operator.role,
                can_approve_passes=operator.can_approve_passes,
                jti=f"adms-op-capture-{device.serial_number}",
                issued_at=now_utc,
                expires_at=now_utc + timedelta(minutes=5),
            )
            try:
                op_payload = BiometricCredentialUpsertRequest(
                    credential_kind=credential_kind,
                    slot_no=slot_no,
                    bio_type_code=bio_type_code,
                    major_ver=major_ver,
                    minor_ver=minor_ver,
                    is_duress=is_duress,
                    template_b64=template_b64,
                    captured_by_device_serial=device.serial_number,
                    captured_at=now_utc,
                )
                await self._biometric_vault_service.upsert_operator_credential(
                    session,
                    operator_id=operator.id,
                    payload=op_payload,
                    principal=op_principal,
                )
                await self._sync_orchestrator.sync_operator_to_desk_devices(
                    session,
                    operator.id,
                    exclude_serial=device.serial_number,
                )
            except (IdentityConflictError, IdentityValidationError, ValueError) as exc:
                _logger.warning(
                    "adms_operator_biometric_capture_skipped",
                    **scrub_value(
                        {
                            "serial_number": device.serial_number,
                            "device_pin": pin,
                            "credential_kind": credential_kind.value,
                            "reason": str(exc),
                        }
                    ),
                )
            return None

        approver_stamp = ApproverStampRecord.model_validate(
            identity.last_renewal_approver_stamp or identity.created_approver_stamp
        )
        principal = OperatorPrincipal(
            id=approver_stamp.approver_identity_id,
            service_no=approver_stamp.approver_service_no,
            rank=approver_stamp.approver_rank,
            full_name=approver_stamp.approver_full_name,
            role=SystemRole.PASS_AUTHORIZER,
            can_approve_passes=True,
            jti=f"adms-capture-{device.serial_number}",
            issued_at=now_utc,
            expires_at=now_utc + timedelta(minutes=5),
        )
        try:
            payload = BiometricCredentialUpsertRequest(
                credential_kind=credential_kind,
                slot_no=slot_no,
                bio_type_code=bio_type_code,
                major_ver=major_ver,
                minor_ver=minor_ver,
                is_duress=is_duress,
                template_b64=template_b64,
                captured_by_device_serial=device.serial_number,
                captured_at=now_utc,
            )
            await self._biometric_vault_service.upsert_credential(
                session,
                identity_id=identity.id,
                payload=payload,
                principal=principal,
                approver_stamp=approver_stamp,
            )
            if (
                (
                    device.gate_id == "PASS_SECTION"
                    or device.operational_mode
                    in {
                        DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                        DeviceOperationalMode.ENROLLMENT_DESK,
                    }
                )
                and identity.status is IdentityStatus.ACTIVE
                and identity.presence_state is PresenceState.OUTSIDE
            ):
                identity.presence_state = PresenceState.INSIDE
                identity.last_accepted_punch_at = now_utc
                identity.last_gate_id = device.gate_id
                identity.last_device_serial = device.serial_number
                identity.updated_at = now_utc
                lineage = await self._build_identity_lineage_snapshot(identity)
                bio_verify_method = (
                    VerificationMethod.FACE
                    if credential_kind
                    in {
                        BiometricCredentialKind.VISIBLE_FACE_BIODATA,
                        BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO,
                        BiometricCredentialKind.USER_REFERENCE_PIC,
                    }
                    else VerificationMethod.FINGERPRINT
                )
                await self._tx_logger.record_gate_transaction(
                    session,
                    event_time=now_utc,
                    device_serial=device.serial_number,
                    device_display_name=device.display_name,
                    gate_id=device.gate_id,
                    device_pin=pin,
                    verify_method=bio_verify_method,
                    decision=PunchDecision.ACCEPTED_IN,
                    resulting_presence=PresenceState.INSIDE,
                    identity_id=identity.id,
                    service_no_snapshot=identity.display_pass_code,
                    full_name_snapshot=identity.full_name,
                    category_snapshot=identity.category.value,
                    approver_lineage=lineage,
                    raw_payload=f"BIOMETRIC_CAPTURE:{credential_kind.value}",
                )
        except (IdentityConflictError, IdentityValidationError, ValueError) as exc:
            _logger.warning(
                "adms_biometric_capture_skipped",
                **scrub_value(
                    {
                        "serial_number": device.serial_number,
                        "device_pin": pin,
                        "credential_kind": credential_kind.value,
                        "reason": str(exc),
                    }
                ),
            )
            return None
        return identity.id

    async def _process_biodata_lines(
        self,
        session: AsyncSession,
        *,
        device: DeviceRecord,
        lines: Sequence[str],
        now_utc: datetime,
    ) -> list[UUID]:
        captured_ids: list[UUID] = []
        for line in lines:
            fields = _parse_kv_segments(line, prefix="BIODATA")
            pin = _parse_int_strict(fields.get("Pin") or fields.get("PIN") or "")
            tmp_b64 = fields.get("Tmp") or fields.get("TMP") or ""
            if pin is None or not tmp_b64:
                continue
            bio_type = _parse_int_strict(fields.get("Type") or "9")
            if bio_type is None:
                continue
            no_val = _parse_int_strict(fields.get("No") or "0") or 0
            duress_val = bool(_parse_int_strict(fields.get("Duress") or "0") or 0)
            major_ver = max(1, _parse_int_strict(fields.get("MajorVer") or "37") or 37)
            minor_ver = max(0, _parse_int_strict(fields.get("MinorVer") or "1") or 1)

            if bio_type == 9:
                kind = BiometricCredentialKind.VISIBLE_FACE_BIODATA
                slot_no = 0
                is_duress = False
            elif bio_type == 1:
                kind = BiometricCredentialKind.FINGERPRINT_TMP
                slot_no = no_val
                is_duress = duress_val
            else:
                continue

            stored_id = await self._store_captured_credential(
                session,
                device=device,
                pin=pin,
                credential_kind=kind,
                slot_no=slot_no,
                bio_type_code=bio_type,
                major_ver=major_ver,
                minor_ver=minor_ver,
                is_duress=is_duress,
                template_b64=tmp_b64,
                now_utc=now_utc,
            )
            if stored_id is not None and stored_id not in captured_ids:
                captured_ids.append(stored_id)
        return captured_ids

    async def _process_operlog_lines(
        self,
        session: AsyncSession,
        *,
        device: DeviceRecord,
        table_key: str,
        lines: Sequence[str],
        now_utc: datetime,
    ) -> list[UUID]:
        captured_ids: list[UUID] = []
        biodata_lines: list[str] = []
        for line in lines:
            upper_line = line.upper()
            stored_id: UUID | None = None
            if upper_line.startswith("BIODATA ") or upper_line.startswith("BIODATA\t"):
                biodata_lines.append(line)
                continue
            if (
                upper_line.startswith("BIOPHOTO ")
                or upper_line.startswith("BIOPHOTO\t")
                or table_key == "BIOPHOTO"
            ):
                fields = _parse_kv_segments(line, prefix="BIOPHOTO")
                pin = _parse_int_strict(fields.get("PIN") or fields.get("Pin") or "")
                content_b64 = fields.get("Content") or ""
                if pin is None or not content_b64:
                    continue
                bio_type = _parse_int_strict(fields.get("Type") or "9") or 9
                stored_id = await self._store_captured_credential(
                    session,
                    device=device,
                    pin=pin,
                    credential_kind=BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO,
                    slot_no=0,
                    bio_type_code=bio_type,
                    major_ver=37,
                    minor_ver=1,
                    is_duress=False,
                    template_b64=content_b64,
                    now_utc=now_utc,
                )
            elif (
                upper_line.startswith("FINGERTMP ")
                or upper_line.startswith("FINGERTMP\t")
                or upper_line.startswith("FP ")
                or upper_line.startswith("FP\t")
                or table_key in {"FP", "FINGERTMP"}
            ):
                fp_prefix = (
                    "FINGERTMP"
                    if (
                        upper_line.startswith("FINGERTMP ")
                        or upper_line.startswith("FINGERTMP\t")
                        or table_key == "FINGERTMP"
                    )
                    else "FP"
                )
                fields = _parse_kv_segments(line, prefix=fp_prefix)
                pin = _parse_int_strict(fields.get("PIN") or fields.get("Pin") or "")
                tmp_b64 = fields.get("TMP") or fields.get("Tmp") or ""
                if pin is None or not tmp_b64:
                    continue
                fid = _parse_int_strict(fields.get("FID") or fields.get("No") or "0") or 0
                stored_id = await self._store_captured_credential(
                    session,
                    device=device,
                    pin=pin,
                    credential_kind=BiometricCredentialKind.FINGERPRINT_TMP,
                    slot_no=fid,
                    bio_type_code=1,
                    major_ver=10,
                    minor_ver=1,
                    is_duress=False,
                    template_b64=tmp_b64,
                    now_utc=now_utc,
                )
            elif (
                upper_line.startswith("USERPIC ")
                or upper_line.startswith("USERPIC\t")
                or table_key == "USERPIC"
            ):
                fields = _parse_kv_segments(line, prefix="USERPIC")
                pin = _parse_int_strict(fields.get("PIN") or fields.get("Pin") or "")
                content_b64 = fields.get("Content") or ""
                if pin is None or not content_b64:
                    continue
                stored_id = await self._store_captured_credential(
                    session,
                    device=device,
                    pin=pin,
                    credential_kind=BiometricCredentialKind.USER_REFERENCE_PIC,
                    slot_no=0,
                    bio_type_code=0,
                    major_ver=37,
                    minor_ver=1,
                    is_duress=False,
                    template_b64=content_b64,
                    now_utc=now_utc,
                )
            else:
                # Gracefully ignore OPLOG, USER, and other informational OPERLOG records.
                continue

            if stored_id is not None and stored_id not in captured_ids:
                captured_ids.append(stored_id)
        if biodata_lines:
            for cap_id in await self._process_biodata_lines(
                session,
                device=device,
                lines=biodata_lines,
                now_utc=now_utc,
            ):
                if cap_id not in captured_ids:
                    captured_ids.append(cap_id)
        return captured_ids

    async def handle_cdata_post(
        self,
        session: AsyncSession,
        *,
        raw_sn: str | None,
        table: str | None,
        stamp: str | None,
        client_ip: str | None,
        reported_mac: str | None,
        raw_body: str,
    ) -> str:
        """Process ATTLOG, BIODATA, OPERLOG, BIOPHOTO, FP, USERPIC, and options pushes."""
        now_utc = datetime.now(UTC)
        device = await self._verify_and_update_device(
            session,
            raw_sn=raw_sn,
            client_ip=client_ip,
            reported_mac=reported_mac,
            now_utc=now_utc,
        )
        table_key = (table or "").strip().upper()
        lines = [line for line in raw_body.splitlines() if line.strip()]

        if table_key == "OPTIONS":
            await session.commit()
            return "OK"

        if table_key == "ATTLOG":
            if stamp and stamp.strip():
                device.attlog_stamp = stamp.strip()[:64]
            processed = 0
            pending_events: list[GateWallLiveEvent] = []
            for line in lines:
                if await self._process_attlog_line(
                    session,
                    device=device,
                    raw_line=line,
                    now_utc=now_utc,
                    pending_events=pending_events,
                ):
                    processed += 1
            if processed > 0:
                existing_clear = (
                    await session.execute(
                        select(DeviceCommandQueue.cmd_id)
                        .where(
                            DeviceCommandQueue.device_serial == device.serial_number,
                            DeviceCommandQueue.command_verb == AdmsCommandVerb.RAW_ADMIN,
                            DeviceCommandQueue.status.in_(
                                [DeviceCommandStatus.PENDING, DeviceCommandStatus.SENT]
                            ),
                        )
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if existing_clear is None:
                    await self._sync_orchestrator.enqueue_command(
                        session,
                        device_serial=device.serial_number,
                        identity_id=None,
                        command_verb=AdmsCommandVerb.RAW_ADMIN,
                        raw_body="CLEAR LOG",
                        now_utc=now_utc,
                    )
            await session.commit()
            if self._live_event_bus is not None:
                for event in pending_events:
                    self._live_event_bus.publish_gate_event(event)
            return f"OK: {processed}"

        captured_ids: list[UUID] = []
        if table_key == "BIODATA":
            captured_ids = await self._process_biodata_lines(
                session,
                device=device,
                lines=lines,
                now_utc=now_utc,
            )
        elif table_key in {"OPERLOG", "BIOPHOTO", "FP", "FINGERTMP", "USERPIC"}:
            if table_key == "OPERLOG" and stamp and stamp.strip():
                device.operlog_stamp = stamp.strip()[:64]
            captured_ids = await self._process_operlog_lines(
                session,
                device=device,
                table_key=table_key,
                lines=lines,
                now_utc=now_utc,
            )

        for captured_id in captured_ids:
            enqueued_rows = await self._sync_orchestrator.sync_identity_to_authorized_devices(
                session,
                captured_id,
            )
            if not enqueued_rows:
                await self._sync_orchestrator.sync_visitor_to_authorized_devices(
                    session,
                    captured_id,
                )

        await session.commit()
        return f"OK: {len(lines)}"

    async def _process_visitor_attlog_punch(
        self,
        session: AsyncSession,
        *,
        device: DeviceRecord,
        pin: int,
        verify_method: VerificationMethod,
        punch_time_utc: datetime,
        now_utc: datetime,
        raw_line: str,
        gate_profile: GateCapabilityProfileResponse | None,
        pending_events: list[GateWallLiveEvent],
        is_pass_desk: bool,
        tv_broadcast_ok: bool = True,
    ) -> bool:
        """Handle Pass Desk / Perimeter Gate ATTLOG punches for VisitorPass PINs."""
        visitor_pass = (
            await session.execute(select(VisitorPass).where(VisitorPass.device_pin == pin).limit(1))
        ).scalar_one_or_none()
        if visitor_pass is None:
            return False

        valid_from_utc = _ensure_aware_utc(visitor_pass.valid_from)
        valid_until_utc = _ensure_aware_utc(visitor_pass.valid_until)
        resulting_state: PresenceState | None = (
            PresenceState.INSIDE
            if visitor_pass.biometric_verified_in and visitor_pass.checked_out_at is None
            else PresenceState.OUTSIDE
        )

        if visitor_pass.status is VisitorPassStatus.EXPIRED or punch_time_utc > valid_until_utc:
            decision = PunchDecision.DENIED_EXPIRED
            await self._sync_orchestrator.enqueue_delete_visitor_pin(
                session,
                device_pin=visitor_pass.device_pin,
                now_utc=now_utc,
            )
        elif visitor_pass.status in {
            VisitorPassStatus.REVOKED,
            VisitorPassStatus.CHECKED_OUT_CLOSED,
        }:
            decision = PunchDecision.DENIED_SUSPENDED
            resulting_state = PresenceState.OUTSIDE
            await self._sync_orchestrator.enqueue_delete_visitor_pin(
                session,
                device_pin=visitor_pass.device_pin,
                now_utc=now_utc,
            )
        elif punch_time_utc < valid_from_utc:
            decision = PunchDecision.DENIED_TIME_WINDOW
        else:
            allowed_gates = visitor_zone_allowed_gates(
                visitor_pass.assigned_zone,
                checked_in_gate_id=visitor_pass.checked_in_gate_id,
            )
            scramble_bypass = (
                device.gate_id == "G7_TARANG"
                and gate_profile is not None
                and gate_profile.posture_level is GatePostureLevel.LEVEL_1_EMERGENCY_SCRAMBLE
            )
            if not is_pass_desk and not scramble_bypass and device.gate_id not in allowed_gates:
                decision = PunchDecision.DENIED_GATE_UNAUTHORIZED
            else:
                recent_tx = (
                    await session.execute(
                        select(GateTransaction)
                        .where(
                            GateTransaction.service_no_snapshot == visitor_pass.pass_number,
                            GateTransaction.gate_id == device.gate_id,
                            GateTransaction.decision.in_(
                                [PunchDecision.ACCEPTED_IN, PunchDecision.ACCEPTED_OUT]
                            ),
                        )
                        .order_by(GateTransaction.event_time.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                cooldown_sec = max(0, int(device.duplicate_cooldown_sec or 0))
                is_dup = (
                    recent_tx is not None
                    and (punch_time_utc - _ensure_aware_utc(recent_tx.event_time)).total_seconds()
                    < cooldown_sec
                )
                if is_dup:
                    decision = PunchDecision.DUPLICATE_IGNORED
                elif (
                    is_pass_desk or device.operational_mode is DeviceOperationalMode.DEDICATED_ENTRY
                ):
                    if visitor_pass.biometric_verified_in and is_pass_desk:
                        decision = PunchDecision.DUPLICATE_IGNORED
                    else:
                        visitor_pass.biometric_verified_in = True
                        visitor_pass.updated_at = now_utc
                        decision = PunchDecision.ACCEPTED_IN
                        resulting_state = PresenceState.INSIDE
                elif device.operational_mode is not DeviceOperationalMode.DEDICATED_EXIT and (
                    not visitor_pass.biometric_verified_in or device.gate_id == "G5_TECH"
                ):
                    visitor_pass.biometric_verified_in = True
                    visitor_pass.updated_at = now_utc
                    decision = PunchDecision.ACCEPTED_IN
                    resulting_state = PresenceState.INSIDE
                else:
                    visitor_pass.status = VisitorPassStatus.CHECKED_OUT_CLOSED
                    visitor_pass.checked_out_at = punch_time_utc
                    visitor_pass.checked_out_gate_id = device.gate_id
                    visitor_pass.updated_at = now_utc
                    if visitor_pass.rfid_card_number is not None:
                        await session.execute(
                            update(RfidCardInventory)
                            .where(
                                RfidCardInventory.card_number == visitor_pass.rfid_card_number,
                                RfidCardInventory.status == RfidCardStatus.ISSUED,
                                RfidCardInventory.current_visitor_pass_id == visitor_pass.id,
                            )
                            .values(
                                status=RfidCardStatus.AVAILABLE,
                                current_visitor_pass_id=None,
                                updated_at=now_utc,
                            )
                        )
                    await self._sync_orchestrator.enqueue_delete_visitor_pin(
                        session,
                        device_pin=visitor_pass.device_pin,
                        now_utc=now_utc,
                    )
                    decision = PunchDecision.ACCEPTED_OUT
                    resulting_state = PresenceState.OUTSIDE

        await session.flush()
        v_lineage = (
            ApprovalLineageSummary(
                created_approval=ApproverStampRecord.model_validate(
                    visitor_pass.created_approver_stamp
                )
            )
            if visitor_pass.created_approver_stamp
            else None
        )
        if decision is not PunchDecision.DUPLICATE_IGNORED:
            await self._tx_logger.record_gate_transaction(
                session,
                event_time=punch_time_utc,
                device_serial=device.serial_number,
                device_display_name=device.display_name,
                gate_id=device.gate_id,
                device_pin=pin,
                verify_method=verify_method,
                decision=decision,
                resulting_presence=resulting_state,
                identity_id=None,
                service_no_snapshot=visitor_pass.pass_number,
                full_name_snapshot=visitor_pass.visitor_full_name,
                category_snapshot=f"VISITOR_{visitor_pass.assigned_zone.value}",
                approver_lineage=v_lineage,
                raw_payload=raw_line,
            )
        if tv_broadcast_ok:
            pending_events.append(
                _build_personnel_wall_event(
                    device=device,
                    display_pass_code=visitor_pass.pass_number,
                    full_name=visitor_pass.visitor_full_name,
                    rank_or_title="VISITOR",
                    category=f"VISITOR_{visitor_pass.assigned_zone.value}",
                    unit_or_org=visitor_pass.host_quarter_or_unit,
                    decision=decision,
                    resulting_presence=resulting_state,
                    event_time=punch_time_utc,
                    emitted_at=now_utc,
                )
            )
        return True

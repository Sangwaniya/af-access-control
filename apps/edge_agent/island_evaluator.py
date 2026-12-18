"""Zero-server-dependency gate evaluator and local 55-inch TV event engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import structlog

from core_server.logging_guard import scrub_sensitive_identifiers, scrub_value
from core_server.services.adms_ingestion_service import (
    AdmsDeviceRejectedError,
    extract_client_ip,
    extract_reported_mac,
)
from core_server.services.live_event_bus import LiveEventBus
from core_server.services.policy_governance_service import (
    RuleEvaluationOutcome,
    apply_gate_capability_auto_restore,
    compute_deterministic_ba_sample,
    evaluate_custom_rules_list,
)
from core_server.services.vehicle_service import (
    InvalidPlateFormatError,
    evaluate_vehicle_compliance,
    normalize_indian_and_military_plate,
)
from edge_agent.edge_store import EdgeStore
from shared_contracts.enums import (
    BreathalyzerResult,
    ComplianceAlertTier,
    DeviceOperationalMode,
    EdgeOutboxEventKind,
    GatePostureLevel,
    IdentityStatus,
    LaneType,
    LateExitActionMode,
    ManualCheckoutSubjectKind,
    PlateFormat,
    PresenceState,
    PunchDecision,
    ResidencyType,
    RuleTargetScope,
    StationCategory,
    VehicleCategory,
    VehicleStatus,
    VerificationMethod,
    VisitorPassStatus,
    WallEventKind,
    parse_adms_verify_mode,
)
from shared_contracts.schemas import (
    AnprGateDecisionResponse,
    AnprScanEventRequest,
    BreathalyzerCheckCreateRequest,
    BreathalyzerCheckResponse,
    DeviceResponse,
    EdgeOutboxEventItem,
    EdgePolicyBundlePayload,
    GateAccessWindowResponse,
    GateCapabilityProfileResponse,
    GateLedVehicleBannerPayload,
    GateWallLiveEvent,
    GateWallPersonnelBanner,
    IdentityEdgeCacheItem,
    ManualCheckoutRequest,
    ManualCheckoutResponse,
    OfflineAdmsPunchPayload,
    OfflineBaCheckPayload,
    OfflineManualCheckoutPayload,
    OfflineVehicleAnprPayload,
    OfflineVisitorCheckoutPayload,
    StationPolicyPayload,
    VehicleComplianceReport,
    VehicleEdgeCacheItem,
    VisitorPassCheckoutRequest,
    VisitorPassEdgeCacheItem,
    build_anpr_vehicle_details_summary,
    evaluate_anpr_direction,
    evaluate_bidirectional_direction,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_logger = structlog.get_logger(__name__)
_TRANS_FLAG_VALUE = (
    "TransData\tAttLog\tOpLog\tAttPhoto\tEnrollUser\tChgUser\t"
    "EnrollFP\tChgFP\tFPImag\tFACE\tUserPic\tBioPhoto"
)


class EdgeNotFoundError(LookupError):
    """Raised when a visitor pass, identity, or vehicle is absent from local NVMe cache."""


class EdgeConflictError(ValueError):
    """Raised when a local checkout conflicts with current cached state."""


class EdgeValidationError(ValueError):
    """Raised when an edge operation receives invalid plate or subject parameters."""


@dataclass(frozen=True, slots=True)
class _OwnerComplianceProxy:
    status: IdentityStatus
    valid_until: date


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _input_dt_to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_IST_TZ).astimezone(UTC)
    return dt.astimezone(UTC)


def _parse_int_strict(raw: str) -> int | None:
    stripped = raw.strip()
    if not stripped:
        return None
    digits = stripped[1:] if stripped.startswith(("+", "-")) else stripped
    if not digits.isdigit():
        return None
    return int(stripped)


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


def _window_permits_punch(window: GateAccessWindowResponse | None, punch_ist: datetime) -> bool:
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


def _alert_tier_for_punch(decision: PunchDecision) -> ComplianceAlertTier:
    if decision in {
        PunchDecision.ACCEPTED_IN,
        PunchDecision.ACCEPTED_OUT,
        PunchDecision.APPROVER_BIOMETRIC_STAMP,
    }:
        return ComplianceAlertTier.GREEN
    if decision is PunchDecision.DUPLICATE_IGNORED:
        return ComplianceAlertTier.YELLOW
    return ComplianceAlertTier.RED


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
    device: DeviceResponse,
    identity: IdentityEdgeCacheItem,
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


def _build_personnel_wall_event(
    *,
    device: DeviceResponse,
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
    alert_tier = _alert_tier_for_punch(decision)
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


def _lane_for_vehicle_category(category: VehicleCategory) -> LaneType:
    if category is VehicleCategory.TWO_WHEELER:
        return LaneType.TWO_WHEELER
    if category in {VehicleCategory.HEAVY_COMMERCIAL, VehicleCategory.SCHOOL_BUS}:
        return LaneType.HEAVY_VEHICLE
    return LaneType.FOUR_WHEELER


def _build_led_banner(
    *,
    gate_id: str,
    scanned_at: datetime,
    plate_display: str,
    plate_format: PlateFormat,
    report: VehicleComplianceReport,
    vehicle: VehicleEdgeCacheItem | None,
    owner: IdentityEdgeCacheItem | None,
    movement_decision: PunchDecision,
    resulting_presence: PresenceState | None,
    ba_check_prompt_required: bool = False,
) -> GateLedVehicleBannerPayload:
    if report.alert_tier is ComplianceAlertTier.GREEN and not report.sentry_halt_required:
        headline = f"GREEN ALLOW — {plate_display} ({movement_decision.value})"
    elif report.alert_tier is ComplianceAlertTier.YELLOW and not report.sentry_halt_required:
        headline = f"YELLOW EXPIRY WARNING — {plate_display} ({report.primary_reason})"
    elif report.sentry_halt_required:
        headline = f"RED HALT AT GATE — {plate_display} ({report.primary_reason})"
    else:
        headline = f"ADVISORY PASS — {plate_display} ({report.primary_reason})"

    if ba_check_prompt_required:
        headline = f"{headline} [BA CHECK REQUIRED]"

    owner_summary: str | None = None
    if owner is not None:
        rank_prefix = f"{owner.rank_or_title} " if owner.rank_or_title else ""
        owner_summary = f"{rank_prefix}{owner.full_name} ({owner.display_pass_code})"
    elif vehicle is not None:
        owner_summary = vehicle.owner_summary

    return GateLedVehicleBannerPayload(
        gate_id=gate_id,
        scanned_at=scanned_at,
        plate_display=plate_display,
        plate_format=plate_format,
        alert_tier=report.alert_tier,
        primary_reason=report.primary_reason,
        headline_banner=headline,
        owner_summary=owner_summary,
        vehicle_pass_code=vehicle.vehicle_pass_code if vehicle is not None else None,
        certificate_badges=list(report.certificate_statuses),
        movement_decision=movement_decision,
        resulting_presence=resulting_presence,
        sentry_halt_required=report.sentry_halt_required,
        ba_check_prompt_required=ba_check_prompt_required,
    )


class IslandEvaluator:
    """Autonomous Island-Mode engine evaluating punches, ANPR, BA checks, and TV bus locally."""

    def __init__(
        self,
        *,
        workstation_code: str,
        store: EdgeStore,
        live_event_bus: LiveEventBus,
    ) -> None:
        self._workstation_code = workstation_code.strip().upper()
        self._store = store
        self._live_event_bus = live_event_bus

    async def _verify_device(
        self,
        *,
        raw_sn: str | None,
        client_ip: str | None,
        reported_mac: str | None,
    ) -> DeviceResponse:
        if not raw_sn or not raw_sn.strip():
            raise AdmsDeviceRejectedError("ERROR: UNREGISTERED DEVICE")
        norm_sn = raw_sn.strip().upper()

        if reported_mac is not None:
            mac_owner = await self._store.get_device_by_mac_excluding_serial(
                reported_mac,
                norm_sn,
            )
            if mac_owner is not None:
                _logger.warning(
                    "edge_adms_mac_spoof_rejected",
                    **scrub_value(
                        {
                            "serial_number": norm_sn,
                            "claimed_mac": reported_mac,
                            "bound_serial": mac_owner.serial_number,
                            "client_ip": client_ip,
                        }
                    ),
                )
                raise AdmsDeviceRejectedError("ERROR: HARDWARE MAC SPOOF DETECTED")

        device = await self._store.get_device_by_serial(norm_sn)
        if device is None or not device.is_enabled:
            raise AdmsDeviceRejectedError("ERROR: UNREGISTERED DEVICE")

        if (
            device.mac_address is not None
            and reported_mac is not None
            and reported_mac != device.mac_address
        ):
            raise AdmsDeviceRejectedError("ERROR: HARDWARE MAC SPOOF DETECTED")

        await self._store.update_device_runtime(
            norm_sn,
            mac_address=reported_mac if device.mac_address is None else None,
            last_known_ip=client_ip,
            last_seen_at=datetime.now(UTC),
        )
        return device

    async def touch_device_if_registered(
        self,
        *,
        raw_sn: str | None,
        client_ip: str | None,
        reported_mac: str | None,
    ) -> None:
        """Update cached last_seen_at for known enabled devices on keepalive calls."""
        if not raw_sn or not raw_sn.strip():
            return
        try:
            await self._verify_device(
                raw_sn=raw_sn,
                client_ip=client_ip,
                reported_mac=reported_mac,
            )
        except AdmsDeviceRejectedError:
            return

    async def handle_adms_handshake(
        self,
        *,
        raw_sn: str | None,
        client_ip: str | None,
        reported_mac: str | None,
    ) -> str:
        """Serve Push v3.x options locked to IST when ML110 is unreachable."""
        device = await self._verify_device(
            raw_sn=raw_sn,
            client_ip=client_ip,
            reported_mac=reported_mac,
        )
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
            "DuplicatePunchInterval=1",
        )
        return "\n".join(lines) + "\n"

    async def handle_adms_getrequest(
        self,
        *,
        raw_sn: str | None,
        client_ip: str | None,
        reported_mac: str | None,
    ) -> str:
        """Validate terminal during Island Mode getrequest poll and return OK."""
        await self._verify_device(
            raw_sn=raw_sn,
            client_ip=client_ip,
            reported_mac=reported_mac,
        )
        return "OK"

    async def handle_adms_devicecmd(
        self,
        *,
        raw_sn: str | None,
        client_ip: str | None,
        reported_mac: str | None,
        raw_body: str,
    ) -> str:
        """Validate terminal during Island Mode devicecmd ACK and return OK."""
        del raw_body
        await self._verify_device(
            raw_sn=raw_sn,
            client_ip=client_ip,
            reported_mac=reported_mac,
        )
        return "OK"

    def _effective_gate_profile(
        self,
        bundle: EdgePolicyBundlePayload | None,
        gate_id: str,
        *,
        as_of_time: datetime,
    ) -> GateCapabilityProfileResponse | None:
        if bundle is None:
            return None
        norm_gate = gate_id.strip().upper()
        raw = next((g for g in bundle.gate_capabilities if g.gate_id == norm_gate), None)
        if raw is None:
            return None
        return apply_gate_capability_auto_restore(raw, as_of_time=as_of_time)

    def _check_gate_and_window(
        self,
        *,
        identity: IdentityEdgeCacheItem,
        device: DeviceResponse,
        punch_ist: datetime,
        bundle: EdgePolicyBundlePayload | None,
        gate_profile: GateCapabilityProfileResponse | None,
        active_policy: StationPolicyPayload | None,
        allow_temporary_window_bypass: bool,
    ) -> PunchDecision | None:
        perms = [p for p in identity.gate_permissions if p.is_allowed]
        explicit_gate_deny = any(
            not p.is_allowed and p.gate_id == device.gate_id for p in identity.gate_permissions
        )
        windows_by_code: dict[str, GateAccessWindowResponse] = (
            {w.window_code: w for w in bundle.access_windows} if bundle is not None else {}
        )
        bypass_time_window = allow_temporary_window_bypass or (
            gate_profile is not None
            and (
                not gate_profile.time_window_check_enabled
                or gate_profile.posture_level is GatePostureLevel.LEVEL_1_EMERGENCY_SCRAMBLE
            )
        )

        gate_perm = next((p for p in perms if p.gate_id == device.gate_id), None)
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
            return PunchDecision.DENIED_GATE_UNAUTHORIZED

        if bypass_time_window:
            return None

        if gate_perm.window_code is not None:
            win = windows_by_code.get(gate_perm.window_code)
            if win is None or device.gate_id not in set(win.allowed_gate_ids):
                return PunchDecision.DENIED_TIME_WINDOW
            if not _window_permits_punch(win, punch_ist):
                return PunchDecision.DENIED_TIME_WINDOW
        return None

    async def _process_attlog_line(
        self,
        *,
        device: DeviceResponse,
        raw_line: str,
        now_utc: datetime,
        bundle: EdgePolicyBundlePayload | None,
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
        punch_date = punch_ist.date()

        identity = await self._store.get_identity_by_pin(pin)
        scrubbed_line = str(
            scrub_sensitive_identifiers(None, "edge_attlog", {"line": raw_line}).get("line", "")
        )

        if device.gate_id == "PASS_SECTION" or device.operational_mode in {
            DeviceOperationalMode.PASS_GATE_ENROLL_IN,
            DeviceOperationalMode.ENROLLMENT_DESK,
        }:
            if identity is None:
                return True
            if (
                identity.status is IdentityStatus.EXPIRED
                or punch_date > identity.valid_until
                or punch_date < identity.valid_from
            ):
                pass_decision = PunchDecision.DENIED_EXPIRED
                next_state = identity.presence_state
            elif identity.status is not IdentityStatus.ACTIVE:
                pass_decision = PunchDecision.DENIED_SUSPENDED
                next_state = identity.presence_state
            elif identity.presence_state is PresenceState.OUTSIDE:
                pass_decision = PunchDecision.ACCEPTED_IN
                next_state = PresenceState.INSIDE
            else:
                pass_decision = PunchDecision.DUPLICATE_IGNORED
                next_state = PresenceState.INSIDE
            await self._queue_adms_punch(
                device=device,
                pin=pin,
                identity=identity,
                verify_method=verify_method,
                decision=pass_decision,
                resulting_presence=next_state,
                occurred_at=punch_time_utc,
                scrubbed_line=scrubbed_line,
            )
            return True

        active_policy = bundle.active_policy.policy_payload if bundle is not None else None
        gate_profile = self._effective_gate_profile(
            bundle,
            device.gate_id,
            as_of_time=punch_time_utc,
        )
        tv_broadcast_ok = gate_profile is None or gate_profile.tv_wall_broadcast_enabled

        if device.operational_mode is DeviceOperationalMode.DORMANT_STANDBY:
            decision = PunchDecision.DENIED_GATE_UNAUTHORIZED
            resulting_presence = identity.presence_state if identity is not None else None
            await self._queue_adms_punch(
                device=device,
                pin=pin,
                identity=identity,
                verify_method=verify_method,
                decision=decision,
                resulting_presence=resulting_presence,
                occurred_at=punch_time_utc,
                scrubbed_line=scrubbed_line,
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
                        decision=decision,
                        resulting_presence=resulting_presence,
                        event_time=punch_time_utc,
                        emitted_at=now_utc,
                    )
                )
            return True

        if identity is None:
            decision = PunchDecision.DENIED_GATE_UNAUTHORIZED
            await self._queue_adms_punch(
                device=device,
                pin=pin,
                identity=None,
                verify_method=verify_method,
                decision=decision,
                resulting_presence=None,
                occurred_at=punch_time_utc,
                scrubbed_line=scrubbed_line,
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
                        decision=decision,
                        resulting_presence=None,
                        event_time=punch_time_utc,
                        emitted_at=now_utc,
                    )
                )
            return True

        rule_eval: RuleEvaluationOutcome | None = (
            evaluate_custom_rules_list(
                bundle.custom_rules,
                target_scope=RuleTargetScope.PERSONNEL_PUNCH,
                event_time=punch_time_utc,
                gate_id=device.gate_id,
                category=identity.category,
                verify_method=verify_method,
                residency_type=identity.residency_type,
                pv_status=identity.pv_status,
                custom_metadata=identity.custom_metadata,
            )
            if bundle is not None
            else None
        )

        denied_decision: PunchDecision | None = None
        if (
            identity.status is IdentityStatus.EXPIRED
            or punch_date > identity.valid_until
            or punch_date < identity.valid_from
        ):
            denied_decision = PunchDecision.DENIED_EXPIRED
        elif identity.status is not IdentityStatus.ACTIVE:
            denied_decision = PunchDecision.DENIED_SUSPENDED
        elif not _modality_allowed_at_gate(gate_profile, verify_method):
            denied_decision = PunchDecision.DENIED_GATE_UNAUTHORIZED
        elif rule_eval is not None and rule_eval.denied:
            denied_decision = PunchDecision.DENIED_GATE_UNAUTHORIZED
        else:
            denied_decision = self._check_gate_and_window(
                identity=identity,
                device=device,
                punch_ist=punch_ist,
                bundle=bundle,
                gate_profile=gate_profile,
                active_policy=active_policy,
                allow_temporary_window_bypass=(
                    rule_eval is not None and rule_eval.allow_temporary_window_bypass
                ),
            )
            if (
                denied_decision is PunchDecision.DENIED_TIME_WINDOW
                and identity.presence_state is PresenceState.INSIDE
                and identity.residency_type != ResidencyType.INSIDE_QUARTER.value
                and (
                    active_policy is None
                    or active_policy.late_exit_action_mode is LateExitActionMode.ALLOW_WITH_ALERT
                )
            ):
                denied_decision = None

        if denied_decision is not None:
            await self._queue_adms_punch(
                device=device,
                pin=pin,
                identity=identity,
                verify_method=verify_method,
                decision=denied_decision,
                resulting_presence=identity.presence_state,
                occurred_at=punch_time_utc,
                scrubbed_line=scrubbed_line,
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

        decision, next_presence = evaluate_bidirectional_direction(
            identity.presence_state,
            identity.last_accepted_punch_at,
            punch_time_utc,
            effective_cooldown,
        )
        await self._queue_adms_punch(
            device=device,
            pin=pin,
            identity=identity,
            verify_method=verify_method,
            decision=decision,
            resulting_presence=next_presence,
            occurred_at=punch_time_utc,
            scrubbed_line=scrubbed_line,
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

    async def _queue_adms_punch(
        self,
        *,
        device: DeviceResponse,
        pin: int,
        identity: IdentityEdgeCacheItem | None,
        verify_method: VerificationMethod,
        decision: PunchDecision,
        resulting_presence: PresenceState | None,
        occurred_at: datetime,
        scrubbed_line: str,
    ) -> None:
        outbox_item = EdgeOutboxEventItem(
            outbox_event_id=uuid4(),
            event_kind=EdgeOutboxEventKind.OFFLINE_ADMS_PUNCH,
            occurred_at=occurred_at,
            gate_id=device.gate_id,
            payload=OfflineAdmsPunchPayload(
                device_serial=device.serial_number,
                device_display_name=device.display_name,
                device_pin=pin,
                identity_id=identity.id if identity is not None else None,
                verify_method=verify_method,
                decision=decision,
                resulting_presence=resulting_presence,
                raw_attlog_line=scrubbed_line,
            ),
        )
        await self._store.record_adms_punch_and_enqueue(
            identity_id=identity.id if identity is not None else None,
            decision=decision,
            resulting_presence=resulting_presence,
            gate_id=device.gate_id,
            occurred_at=occurred_at,
            outbox_item=outbox_item,
        )

    async def handle_adms_cdata_post(
        self,
        *,
        raw_sn: str | None,
        table: str | None,
        stamp: str | None,
        client_ip: str | None,
        reported_mac: str | None,
        raw_body: str,
    ) -> str:
        """Process ATTLOG punches locally in Island Mode and stream onto local TV bus."""
        now_utc = datetime.now(UTC)
        device = await self._verify_device(
            raw_sn=raw_sn,
            client_ip=client_ip,
            reported_mac=reported_mac,
        )
        table_key = (table or "").strip().upper()
        lines = [line for line in raw_body.splitlines() if line.strip()]

        if table_key == "OPTIONS":
            return "OK"

        if table_key == "ATTLOG":
            if stamp and stamp.strip():
                await self._store.update_device_runtime(
                    device.serial_number,
                    attlog_stamp=stamp.strip()[:64],
                )
            bundle = await self._store.get_policy_bundle()
            processed = 0
            pending_events: list[GateWallLiveEvent] = []
            for line in lines:
                if await self._process_attlog_line(
                    device=device,
                    raw_line=line,
                    now_utc=now_utc,
                    bundle=bundle,
                    pending_events=pending_events,
                ):
                    processed += 1
            for event in pending_events:
                self._live_event_bus.publish_gate_event(event)
            return f"OK: {processed}"

        if table_key == "OPERLOG" and stamp and stamp.strip():
            await self._store.update_device_runtime(
                device.serial_number,
                operlog_stamp=stamp.strip()[:64],
            )
        return f"OK: {len(lines)}"

    async def process_anpr_scan(
        self,
        *,
        payload: AnprScanEventRequest,
    ) -> AnprGateDecisionResponse:
        """Evaluate local GPU ANPR scan against NVMe cache, queue outbox, and publish TV bus."""
        decision, _ = await self.process_anpr_scan_with_outbox(payload=payload)
        return decision

    async def process_anpr_scan_with_outbox(
        self,
        *,
        payload: AnprScanEventRequest,
    ) -> tuple[AnprGateDecisionResponse, EdgeOutboxEventItem | None]:
        """Evaluate local GPU ANPR scan and return decision paired with optional outbox item."""
        scanned_utc = (
            _input_dt_to_utc(payload.scanned_at)
            if payload.scanned_at is not None
            else datetime.now(UTC)
        )
        as_of_date = scanned_utc.astimezone(_IST_TZ).date()

        vehicle: VehicleEdgeCacheItem | None = None
        try:
            plate_norm, plate_format = normalize_indian_and_military_plate(
                payload.raw_plate_text,
                allow_special_institutional=False,
            )
        except InvalidPlateFormatError:
            candidate_norm, candidate_fmt = normalize_indian_and_military_plate(
                payload.raw_plate_text,
                allow_special_institutional=True,
            )
            candidate_veh = await self._store.get_vehicle_by_plate(candidate_norm)
            if (
                candidate_veh is None
                or candidate_veh.plate_format is not PlateFormat.SPECIAL_INSTITUTIONAL
            ):
                raise
            vehicle = candidate_veh
            plate_norm = candidate_norm
            plate_format = candidate_fmt

        if vehicle is None:
            vehicle = await self._store.get_vehicle_by_plate(plate_norm)

        owner: IdentityEdgeCacheItem | None = None
        owner_subject: IdentityEdgeCacheItem | _OwnerComplianceProxy | None = None
        if vehicle is not None:
            owner = await self._store.get_identity_by_id(vehicle.owner_identity_id)
            if owner is not None:
                owner_subject = owner
            elif vehicle.owner_status is not None and vehicle.owner_valid_until is not None:
                owner_subject = _OwnerComplianceProxy(
                    status=vehicle.owner_status,
                    valid_until=vehicle.owner_valid_until,
                )

        bundle = await self._store.get_policy_bundle()
        active_policy = bundle.active_policy.policy_payload if bundle is not None else None
        yellow_days = active_policy.vehicle_yellow_warning_days if active_policy else 30
        include_month_end = (
            active_policy.vehicle_include_month_end_horizon if active_policy else True
        )

        report = evaluate_vehicle_compliance(
            vehicle,
            owner_subject,
            as_of_date,
            yellow_warning_days=yellow_days,
            include_current_month_end=include_month_end,
        )

        gate_profile = self._effective_gate_profile(
            bundle,
            payload.gate_id,
            as_of_time=scanned_utc,
        )
        rule_eval: RuleEvaluationOutcome | None = (
            evaluate_custom_rules_list(
                bundle.custom_rules,
                target_scope=RuleTargetScope.VEHICLE_ANPR,
                event_time=scanned_utc,
                gate_id=payload.gate_id,
                category=(
                    owner.category
                    if owner is not None
                    else (vehicle.owner_category if vehicle is not None else None)
                ),
                vehicle_category=vehicle.vehicle_category if vehicle is not None else None,
                residency_type=(
                    owner.residency_type
                    if owner is not None
                    else (vehicle.owner_residency_type if vehicle is not None else None)
                ),
                pv_status=(
                    owner.pv_status
                    if owner is not None
                    else (vehicle.owner_pv_status if vehicle is not None else None)
                ),
                custom_metadata=(
                    owner.custom_metadata
                    if owner is not None
                    else (vehicle.owner_custom_metadata if vehicle is not None else None)
                ),
            )
            if bundle is not None
            else None
        )

        ba_prompt_required = False
        if gate_profile is not None and gate_profile.random_ba_check_pct > 0:
            sample = compute_deterministic_ba_sample(
                gate_id=payload.gate_id,
                subject_key=plate_norm,
                event_time=scanned_utc,
            )
            if sample < gate_profile.random_ba_check_pct:
                ba_prompt_required = True
        if rule_eval is not None and rule_eval.require_ba_check_prompt:
            ba_prompt_required = True

        effective_cooldown = (
            rule_eval.cooldown_override_sec
            if rule_eval is not None and rule_eval.cooldown_override_sec is not None
            else payload.duplicate_cooldown_sec
        )
        anpr_bypassed = gate_profile is not None and not gate_profile.anpr_enforcement_enabled

        if anpr_bypassed:
            bypass_reason = f"DEGRADED_ANPR_BYPASS:{report.primary_reason}"[:120]
            report = report.model_copy(
                update={
                    "sentry_halt_required": False,
                    "primary_reason": bypass_reason,
                }
            )
            if vehicle is not None:
                movement_decision, resulting_presence = evaluate_anpr_direction(
                    payload.direction,
                    vehicle.presence_state,
                    vehicle.last_accepted_scan_at,
                    scanned_utc,
                    cooldown_sec=effective_cooldown,
                )
            else:
                movement_decision = (
                    PunchDecision.ACCEPTED_OUT
                    if payload.direction == "OUT"
                    else PunchDecision.ACCEPTED_IN
                )
                resulting_presence = None
        elif rule_eval is not None and rule_eval.denied:
            deny_reason = f"CUSTOM_RULE_DENY:{rule_eval.deny_reason}"[:120]
            report = report.model_copy(
                update={
                    "sentry_halt_required": True,
                    "primary_reason": deny_reason,
                }
            )
            movement_decision = PunchDecision.DENIED_GATE_UNAUTHORIZED
            resulting_presence = vehicle.presence_state if vehicle is not None else None
        elif vehicle is None:
            movement_decision = PunchDecision.DENIED_GATE_UNAUTHORIZED
            resulting_presence = None
        elif report.alert_tier is ComplianceAlertTier.RED:
            resulting_presence = vehicle.presence_state
            owner_status = (
                owner.status
                if owner is not None
                else (vehicle.owner_status if vehicle is not None else None)
            )
            if (
                vehicle.is_blacklisted
                or vehicle.status in {VehicleStatus.BLACKLISTED, VehicleStatus.SUSPENDED}
                or owner_status is None
                or owner_status
                in {
                    IdentityStatus.SUSPENDED,
                    IdentityStatus.POSTED_OUT,
                    IdentityStatus.SOFT_DELETED,
                }
            ):
                movement_decision = PunchDecision.DENIED_SUSPENDED
            else:
                movement_decision = PunchDecision.DENIED_EXPIRED
        elif (
            report.alert_tier is ComplianceAlertTier.YELLOW
            and gate_profile is not None
            and (
                gate_profile.posture_level is GatePostureLevel.LEVEL_4_HIGH_ALERT
                or gate_profile.block_yellow_vehicles
            )
        ):
            halt_reason = f"HIGH_ALERT_YELLOW_BLOCKED:{report.primary_reason}"[:120]
            report = report.model_copy(
                update={
                    "sentry_halt_required": True,
                    "primary_reason": halt_reason,
                }
            )
            movement_decision = PunchDecision.DENIED_EXPIRED
            resulting_presence = vehicle.presence_state
        else:
            movement_decision, resulting_presence = evaluate_anpr_direction(
                payload.direction,
                vehicle.presence_state,
                vehicle.last_accepted_scan_at,
                scanned_utc,
                cooldown_sec=effective_cooldown,
            )

        led_banner = _build_led_banner(
            gate_id=payload.gate_id,
            scanned_at=scanned_utc,
            plate_display=plate_norm,
            plate_format=plate_format,
            report=report,
            vehicle=vehicle,
            owner=owner,
            movement_decision=movement_decision,
            resulting_presence=resulting_presence,
            ba_check_prompt_required=ba_prompt_required,
        )
        vehicle_details = (
            build_anpr_vehicle_details_summary(vehicle, owner) if vehicle is not None else None
        )
        should_persist = not (payload.save_only_if_valid and vehicle is None)

        outbox_id: UUID | None = None
        outbox_item: EdgeOutboxEventItem | None = None
        if should_persist:
            outbox_id = uuid4()
            outbox_item = EdgeOutboxEventItem(
                outbox_event_id=outbox_id,
                event_kind=EdgeOutboxEventKind.OFFLINE_VEHICLE_ANPR,
                occurred_at=scanned_utc,
                gate_id=payload.gate_id,
                payload=OfflineVehicleAnprPayload(
                    raw_plate_text=payload.raw_plate_text,
                    plate_number_normalized=plate_norm,
                    plate_format=plate_format,
                    lane_type=payload.lane_type,
                    camera_id=payload.camera_id,
                    direction_requested=payload.direction,
                    ocr_confidence=payload.ocr_confidence,
                    source_mode=payload.source_mode,
                    vehicle_id=vehicle.id if vehicle is not None else None,
                    owner_identity_id=(vehicle.owner_identity_id if vehicle is not None else None),
                    alert_tier=report.alert_tier,
                    primary_reason=report.primary_reason,
                    movement_decision=movement_decision,
                    resulting_presence=resulting_presence,
                    led_banner_snapshot=led_banner,
                ),
            )
            await self._store.record_anpr_and_enqueue(
                vehicle_id=vehicle.id if vehicle is not None else None,
                movement_decision=movement_decision,
                resulting_presence=resulting_presence,
                gate_id=payload.gate_id,
                scanned_at=scanned_utc,
                outbox_item=outbox_item,
            )

        if gate_profile is None or gate_profile.tv_wall_broadcast_enabled:
            self._live_event_bus.publish_gate_event(
                GateWallLiveEvent(
                    event_id=uuid4(),
                    event_kind=WallEventKind.VEHICLE_ANPR_DECISION,
                    gate_id=payload.gate_id,
                    emitted_at=scanned_utc,
                    vehicle_banner=led_banner,
                )
            )

        decision = AnprGateDecisionResponse(
            log_id=outbox_id,
            scanned_at=scanned_utc,
            gate_id=payload.gate_id,
            lane_type=payload.lane_type,
            camera_id=payload.camera_id,
            direction_requested=payload.direction,
            source_mode=payload.source_mode,
            plate_number_normalized=plate_norm,
            plate_format=plate_format,
            ocr_confidence=payload.ocr_confidence,
            vehicle_id=vehicle.id if vehicle is not None else None,
            owner_identity_id=vehicle.owner_identity_id if vehicle is not None else None,
            persisted=should_persist,
            is_registered=vehicle is not None,
            alert_tier=report.alert_tier,
            primary_reason=report.primary_reason,
            movement_decision=movement_decision,
            resulting_presence=resulting_presence,
            sentry_halt_required=report.sentry_halt_required,
            ba_check_prompt_required=ba_prompt_required,
            compliance_report=report,
            led_banner=led_banner,
            vehicle_details=vehicle_details,
        )
        return (decision, outbox_item)

    async def checkout_visitor_pass(
        self,
        *,
        pass_id: UUID,
        payload: VisitorPassCheckoutRequest,
        actor_service_no: str,
    ) -> VisitorPassEdgeCacheItem:
        """Close an active visitor pass locally, free its RFID card, and queue outbox."""
        vp = await self._store.get_visitor_pass_by_id(pass_id)
        if vp is None:
            raise EdgeNotFoundError(f"Visitor pass {pass_id} not found in local edge cache")
        if vp.status not in {
            VisitorPassStatus.CHECKED_IN_ACTIVE,
            VisitorPassStatus.OVERSTAY_ALERT,
        }:
            raise EdgeConflictError(
                f"Visitor pass {vp.pass_number} is {vp.status.value} and cannot be checked out"
            )

        now_utc = datetime.now(UTC)
        gate_id = payload.checked_out_gate_id or vp.checked_in_gate_id
        outbox_item = EdgeOutboxEventItem(
            outbox_event_id=uuid4(),
            event_kind=EdgeOutboxEventKind.OFFLINE_VISITOR_CHECKOUT,
            occurred_at=now_utc,
            gate_id=gate_id,
            payload=OfflineVisitorCheckoutPayload(
                visitor_pass_id=vp.id,
                pass_number=vp.pass_number,
                device_serial=payload.device_serial,
                rfid_card_number=vp.rfid_card_number,
                actor_service_no=actor_service_no,
                notes=payload.notes,
            ),
        )
        return await self._store.checkout_visitor_and_enqueue(
            pass_id=vp.id,
            gate_id=gate_id,
            checked_out_at=now_utc,
            rfid_card_number=vp.rfid_card_number,
            outbox_item=outbox_item,
        )

    async def record_breathalyzer_check(
        self,
        *,
        payload: BreathalyzerCheckCreateRequest,
        actor_service_no: str,
    ) -> BreathalyzerCheckResponse:
        """Record an offline BA check, auto-suspend locally, and queue OFFLINE_BA_CHECK."""
        response, _ = await self.record_breathalyzer_check_with_outbox(
            payload=payload,
            actor_service_no=actor_service_no,
        )
        return response

    async def record_breathalyzer_check_with_outbox(
        self,
        *,
        payload: BreathalyzerCheckCreateRequest,
        actor_service_no: str,
    ) -> tuple[BreathalyzerCheckResponse, EdgeOutboxEventItem]:
        """Record a local BA check and return both response and outbox event item."""
        now_utc = datetime.now(UTC)
        checked_at = _input_dt_to_utc(payload.checked_at) if payload.checked_at else now_utc
        conducted_by = payload.conducted_by_service_no or actor_service_no

        if payload.subject_identity_id is not None:
            identity = await self._store.get_identity_by_id(payload.subject_identity_id)
            if identity is None:
                raise EdgeNotFoundError(
                    f"Subject identity {payload.subject_identity_id} not found in local cache"
                )
        elif payload.subject_visitor_pass_id is not None:
            vp = await self._store.get_visitor_pass_by_id(payload.subject_visitor_pass_id)
            if vp is None:
                raise EdgeNotFoundError(
                    f"Subject visitor pass {payload.subject_visitor_pass_id} "
                    "not found in local cache"
                )
        else:  # pragma: no cover - schema guarded
            raise EdgeValidationError("Subject identity or visitor pass is required")

        auto_suspend = payload.bac_mg_per_100ml > 0.0 or payload.result in {
            BreathalyzerResult.FAIL_POSITIVE_BAC,
            BreathalyzerResult.REFUSED_TEST,
        }
        check_id = uuid4()
        outbox_item = EdgeOutboxEventItem(
            outbox_event_id=check_id,
            event_kind=EdgeOutboxEventKind.OFFLINE_BA_CHECK,
            occurred_at=checked_at,
            gate_id=payload.gate_id,
            payload=OfflineBaCheckPayload(
                device_serial=payload.device_serial,
                analyzer_serial_no=payload.analyzer_serial_no,
                subject_identity_id=payload.subject_identity_id,
                subject_visitor_pass_id=payload.subject_visitor_pass_id,
                bac_mg_per_100ml=payload.bac_mg_per_100ml,
                result=payload.result,
                conducted_by_service_no=conducted_by,
                notes=payload.notes,
            ),
        )
        new_status, status_reason = await self._store.record_ba_check_and_enqueue(
            subject_identity_id=payload.subject_identity_id,
            subject_visitor_pass_id=payload.subject_visitor_pass_id,
            auto_suspend=auto_suspend,
            outbox_item=outbox_item,
        )

        response = BreathalyzerCheckResponse(
            id=check_id,
            checked_at=checked_at,
            gate_id=payload.gate_id,
            device_serial=payload.device_serial,
            analyzer_serial_no=payload.analyzer_serial_no,
            subject_identity_id=payload.subject_identity_id,
            subject_visitor_pass_id=payload.subject_visitor_pass_id,
            bac_mg_per_100ml=payload.bac_mg_per_100ml,
            result=payload.result,
            auto_suspended_access=auto_suspend,
            conducted_by_service_no=conducted_by,
            notes=payload.notes,
            subject_new_status=new_status,
            subject_status_reason=status_reason,
            edge_directives=[],
        )
        return (response, outbox_item)

    async def manual_workstation_checkout(
        self,
        *,
        payload: ManualCheckoutRequest,
        actor_service_no: str,
    ) -> ManualCheckoutResponse:
        """Execute an offline sentry manual checkout locally and queue outbox event."""
        now_utc = datetime.now(UTC)
        gate_id = payload.gate_id.strip().upper()
        outbox_id = uuid4()

        if payload.subject_kind is ManualCheckoutSubjectKind.IDENTITY:
            identity = await self._store.get_identity_by_id(payload.subject_id)
            if identity is None:
                raise EdgeNotFoundError(
                    f"Identity {payload.subject_id} not found in local edge cache"
                )
            if identity.presence_state is not PresenceState.INSIDE:
                raise EdgeConflictError(
                    f"Identity {identity.display_pass_code} is already "
                    f"{identity.presence_state.value}"
                )
            outbox_item = EdgeOutboxEventItem(
                outbox_event_id=outbox_id,
                event_kind=EdgeOutboxEventKind.OFFLINE_MANUAL_CHECKOUT,
                occurred_at=now_utc,
                gate_id=gate_id,
                payload=OfflineManualCheckoutPayload(
                    subject_kind=ManualCheckoutSubjectKind.IDENTITY,
                    subject_id=identity.id,
                    actor_service_no=actor_service_no,
                    reason_note=payload.reason_note,
                    device_serial=self._workstation_code,
                ),
            )
            await self._store.manual_checkout_identity_and_enqueue(
                identity_id=identity.id,
                gate_id=gate_id,
                checked_out_at=now_utc,
                outbox_item=outbox_item,
            )
            self._live_event_bus.publish_gate_event(
                GateWallLiveEvent(
                    event_id=uuid4(),
                    event_kind=WallEventKind.PERSONNEL_PUNCH,
                    gate_id=gate_id,
                    emitted_at=now_utc,
                    personnel_banner=GateWallPersonnelBanner(
                        gate_id=gate_id,
                        device_display_name=f"Edge Workstation ({gate_id})",
                        display_pass_code=identity.display_pass_code,
                        full_name=identity.full_name,
                        rank_or_title=identity.rank_or_title,
                        category=identity.category,
                        unit_or_org=identity.unit_or_org,
                        decision=PunchDecision.ACCEPTED_OUT,
                        resulting_presence=PresenceState.OUTSIDE,
                        alert_tier=ComplianceAlertTier.GREEN,
                        headline_text=(
                            f"GREEN MANUAL CHECKOUT — {identity.display_pass_code} "
                            f"({identity.full_name})"
                        ),
                        event_time=now_utc,
                    ),
                )
            )
            return ManualCheckoutResponse(
                subject_kind=ManualCheckoutSubjectKind.IDENTITY,
                subject_id=identity.id,
                identifier_code=identity.display_pass_code,
                previous_state=PresenceState.INSIDE.value,
                resulting_state=PresenceState.OUTSIDE.value,
                gate_id=gate_id,
                checked_out_at=now_utc,
                resolved_alert_ids=[],
                rfid_card_released=None,
                audit_id=outbox_id,
            )

        if payload.subject_kind is ManualCheckoutSubjectKind.VISITOR_PASS:
            vp = await self._store.get_visitor_pass_by_id(payload.subject_id)
            if vp is None:
                raise EdgeNotFoundError(
                    f"Visitor pass {payload.subject_id} not found in local edge cache"
                )
            previous_state = vp.status.value
            closed_vp = await self.checkout_visitor_pass(
                pass_id=vp.id,
                payload=VisitorPassCheckoutRequest(
                    checked_out_gate_id=gate_id,
                    notes=payload.reason_note,
                ),
                actor_service_no=actor_service_no,
            )
            return ManualCheckoutResponse(
                subject_kind=ManualCheckoutSubjectKind.VISITOR_PASS,
                subject_id=closed_vp.id,
                identifier_code=closed_vp.pass_number,
                previous_state=previous_state,
                resulting_state=closed_vp.status.value,
                gate_id=gate_id,
                checked_out_at=closed_vp.checked_out_at or now_utc,
                resolved_alert_ids=[],
                rfid_card_released=closed_vp.rfid_card_number,
                audit_id=outbox_id,
            )

        vehicle = await self._store.get_vehicle_by_id(payload.subject_id)
        if vehicle is None:
            raise EdgeNotFoundError(f"Vehicle {payload.subject_id} not found in local edge cache")
        if vehicle.presence_state is not PresenceState.INSIDE:
            raise EdgeConflictError(
                f"Vehicle {vehicle.plate_number_normalized} is already "
                f"{vehicle.presence_state.value}"
            )
        outbox_item = EdgeOutboxEventItem(
            outbox_event_id=outbox_id,
            event_kind=EdgeOutboxEventKind.OFFLINE_MANUAL_CHECKOUT,
            occurred_at=now_utc,
            gate_id=gate_id,
            payload=OfflineManualCheckoutPayload(
                subject_kind=ManualCheckoutSubjectKind.VEHICLE,
                subject_id=vehicle.id,
                actor_service_no=actor_service_no,
                reason_note=payload.reason_note,
                device_serial=self._workstation_code,
            ),
        )
        await self._store.manual_checkout_vehicle_and_enqueue(
            vehicle_id=vehicle.id,
            gate_id=gate_id,
            checked_out_at=now_utc,
            outbox_item=outbox_item,
        )
        owner = await self._store.get_identity_by_id(vehicle.owner_identity_id)
        owner_proxy: IdentityEdgeCacheItem | _OwnerComplianceProxy | None = owner
        if (
            owner_proxy is None
            and vehicle.owner_status is not None
            and vehicle.owner_valid_until is not None
        ):
            owner_proxy = _OwnerComplianceProxy(
                status=vehicle.owner_status,
                valid_until=vehicle.owner_valid_until,
            )
        report = evaluate_vehicle_compliance(
            vehicle,
            owner_proxy,
            now_utc.astimezone(_IST_TZ).date(),
        )
        led_banner = _build_led_banner(
            gate_id=gate_id,
            scanned_at=now_utc,
            plate_display=vehicle.plate_number_normalized,
            plate_format=vehicle.plate_format,
            report=report,
            vehicle=vehicle,
            owner=owner,
            movement_decision=PunchDecision.ACCEPTED_OUT,
            resulting_presence=PresenceState.OUTSIDE,
        )
        self._live_event_bus.publish_gate_event(
            GateWallLiveEvent(
                event_id=uuid4(),
                event_kind=WallEventKind.VEHICLE_ANPR_DECISION,
                gate_id=gate_id,
                emitted_at=now_utc,
                vehicle_banner=led_banner,
            )
        )
        return ManualCheckoutResponse(
            subject_kind=ManualCheckoutSubjectKind.VEHICLE,
            subject_id=vehicle.id,
            identifier_code=vehicle.plate_number_normalized,
            previous_state=PresenceState.INSIDE.value,
            resulting_state=PresenceState.OUTSIDE.value,
            gate_id=gate_id,
            checked_out_at=now_utc,
            resolved_alert_ids=[],
            rfid_card_released=None,
            audit_id=outbox_id,
        )


__all__ = [
    "AdmsDeviceRejectedError",
    "EdgeConflictError",
    "EdgeNotFoundError",
    "EdgeValidationError",
    "IslandEvaluator",
    "extract_client_ip",
    "extract_reported_mac",
]

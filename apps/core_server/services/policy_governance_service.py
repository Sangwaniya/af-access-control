"""T-10 Self-Service Policy Governance, Gate Capabilities, No-Code Rules & Tarang Shakti."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.models.device import DeviceRecord
from core_server.models.policy_governance import (
    CustomAccessRule,
    GateCapabilityProfile,
    RoleCapabilityGrant,
    StationPolicyVersion,
)
from shared_contracts.enums import (
    CustomFieldType,
    DeviceOperationalMode,
    EnrollmentModule,
    GatePostureLevel,
    PoliceVerificationStatus,
    RoleCapabilityKey,
    RuleEffectKind,
    RuleTargetScope,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VerificationMethod,
    WallEventKind,
)
from shared_contracts.schemas import (
    DEFAULT_MAX_VALIDITY_DAYS_BY_CATEGORY,
    ActiveGovernanceBootstrapResponse,
    ApproverStampRecord,
    CustomAccessRuleCreateRequest,
    CustomAccessRuleDeleteResponse,
    CustomAccessRuleResponse,
    CustomAccessRuleUpdateRequest,
    CustomFieldDefinition,
    GateCapabilityProfileResponse,
    GateCapabilityUpdateRequest,
    GateWallLiveEvent,
    PolicyRollbackRequest,
    RoleCapabilitiesResponse,
    RoleCapabilitiesUpdateRequest,
    RoleCapabilityGrantInput,
    RoleCapabilityGrantResponse,
    RuleConditionSpec,
    StationPolicyPayload,
    StationPolicyUpdateRequest,
    StationPolicyVersionResponse,
    TarangShaktiToggleRequest,
    TarangShaktiToggleResponse,
)

if TYPE_CHECKING:
    from core_server.security.auth_rbac import OperatorPrincipal
    from core_server.services.adms_sync_orchestrator import AdmsSyncOrchestrator
    from core_server.services.audit_service import AuditService
    from core_server.services.live_event_bus import LiveEventBus

_IST_ZONE = ZoneInfo("Asia/Kolkata")
_BOOTSTRAP_ACTOR = "SYSTEM_BOOTSTRAP"
_BOOTSTRAP_POLICY_ID = UUID("00000000-0000-4000-8000-000000000001")
_BOOTSTRAP_TIMESTAMP = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
_MAX_DEGRADED_RESTORE_HOURS = 72
_MAX_TEMP_BYPASS_DAYS = 30
_TARANG_GATE_ID = "G7_TARANG"

STATION_GATES: tuple[str, ...] = (
    "G1_TRICHY",
    "G2_MAIN",
    "G3_KADAMPADI",
    "G4_KV_SCHOOL",
    "G5_TECH",
    "G6_WELFARE",
    "G7_TARANG",
)

_DEFAULT_ROLE_ALLOWED: dict[SystemRole, frozenset[RoleCapabilityKey]] = {
    SystemRole.MASTER_ADMIN: frozenset(RoleCapabilityKey),
    SystemRole.PASS_AUTHORIZER: frozenset(RoleCapabilityKey),
    SystemRole.DATA_FEEDER: frozenset(
        {
            RoleCapabilityKey.ISSUE_VISITOR_PASS,
            RoleCapabilityKey.REGISTER_AND_UPDATE_VEHICLE,
        }
    ),
    SystemRole.GATE_SENTRY: frozenset(
        {
            RoleCapabilityKey.SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET,
            RoleCapabilityKey.RUN_WATCHDOG_AND_ACK_ALERTS,
        }
    ),
    SystemRole.COMMAND_VIEWER: frozenset(
        {
            RoleCapabilityKey.EXPORT_EVACUATION_AND_DAILY_REPORTS,
        }
    ),
}

_SENSITIVE_KEY_WORDS: tuple[str, ...] = (
    "aadhaar",
    "aadhar",
    "uidai",
    "biometric",
    "template",
    "fingerprint",
    "face_template",
    "iris",
)


class PolicyNotFoundError(LookupError):
    """Raised when a requested policy version, gate, rule, or target resource is missing."""


class PolicyConflictError(RuntimeError):
    """Raised on duplicate rule_code or conflicting governance mutation."""


class PolicyValidationError(ValueError):
    """Raised when governance guardrails, custom fields, or role rules are violated."""


class CapabilityDeniedError(PermissionError):
    """Raised when an operator lacks an enabled RoleCapabilityKey."""


@dataclass(frozen=True, slots=True)
class RuleEvaluationOutcome:
    """Deterministic result from evaluating zero-eval custom_access_rules."""

    matched_rule_codes: tuple[str, ...]
    denied: bool
    deny_reason: str | None
    allow_temporary_window_bypass: bool
    cooldown_override_sec: int | None
    require_ba_check_prompt: bool
    rule_messages: tuple[str, ...]


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _default_policy_version_response() -> StationPolicyVersionResponse:
    return StationPolicyVersionResponse(
        version_no=1,
        policy_id=_BOOTSTRAP_POLICY_ID,
        is_active=True,
        change_summary="Initial default station operational policy (v1)",
        policy_payload=StationPolicyPayload(),
        created_by_service_no=_BOOTSTRAP_ACTOR,
        approver_stamp=None,
        created_at=_BOOTSTRAP_TIMESTAMP,
    )


def _default_gate_profile_response(gate_id: str) -> GateCapabilityProfileResponse:
    return GateCapabilityProfileResponse(
        gate_id=gate_id,
        posture_level=GatePostureLevel.LEVEL_3_STANDARD,
        biometric_face_enabled=True,
        biometric_finger_enabled=True,
        rfid_card_enabled=True,
        anpr_enforcement_enabled=True,
        block_yellow_vehicles=False,
        tv_wall_broadcast_enabled=True,
        time_window_check_enabled=True,
        random_ba_check_pct=0,
        degraded_reason=None,
        auto_restore_at=None,
        is_auto_restored=False,
        updated_by_service_no=_BOOTSTRAP_ACTOR,
        approver_stamp=None,
        updated_at=_BOOTSTRAP_TIMESTAMP,
    )


def _default_role_grant_response(
    role: SystemRole,
    capability_key: RoleCapabilityKey,
) -> RoleCapabilityGrantResponse:
    is_allowed = capability_key in _DEFAULT_ROLE_ALLOWED[role]
    requires_ticket = (
        False
        if role is SystemRole.MASTER_ADMIN
        else (
            capability_key is RoleCapabilityKey.SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET
            and not is_allowed
        )
    )
    return RoleCapabilityGrantResponse(
        role=role,
        capability_key=capability_key,
        is_allowed=is_allowed,
        requires_approver_ticket=requires_ticket,
        updated_by_service_no=_BOOTSTRAP_ACTOR,
        updated_at=_BOOTSTRAP_TIMESTAMP,
    )


def capability_for_enrollment_module(module: EnrollmentModule) -> RoleCapabilityKey:
    """Return the RoleCapabilityKey gating creation/renewal for an enrollment module."""
    return {
        EnrollmentModule.MASTER_PERSONNEL: RoleCapabilityKey.ENROLL_MASTER_PERSONNEL,
        EnrollmentModule.DEPENDENT_FAMILY: RoleCapabilityKey.ENROLL_DEPENDENT_AND_DOMESTIC,
        EnrollmentModule.DOMESTIC_AND_GUEST: RoleCapabilityKey.ENROLL_DEPENDENT_AND_DOMESTIC,
        EnrollmentModule.CONTRACTOR_INSTITUTIONAL: RoleCapabilityKey.ENROLL_CONTRACTOR_AND_SCHOOL,
        EnrollmentModule.SCHOOL_AND_VETERAN: RoleCapabilityKey.ENROLL_CONTRACTOR_AND_SCHOOL,
    }[module]


def compute_deterministic_ba_sample(*, gate_id: str, subject_key: str, event_time: datetime) -> int:
    """Compute a stable 0..99 percentile bucket from SHA-256 without insecure PRNGs."""
    seed = f"{gate_id}|{subject_key}|{_ensure_utc(event_time).isoformat()}"
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % 100


def apply_gate_capability_auto_restore(
    profile: GateCapabilityProfileResponse,
    *,
    as_of_time: datetime | None,
) -> GateCapabilityProfileResponse:
    """Restore degraded gate capabilities to standard posture once auto_restore_at elapses."""
    if profile.auto_restore_at is None:
        return profile
    effective_now = _ensure_utc(as_of_time or _utcnow())
    if effective_now < _ensure_utc(profile.auto_restore_at):
        return profile
    return GateCapabilityProfileResponse(
        gate_id=profile.gate_id,
        posture_level=GatePostureLevel.LEVEL_3_STANDARD,
        biometric_face_enabled=True,
        biometric_finger_enabled=True,
        rfid_card_enabled=True,
        anpr_enforcement_enabled=True,
        block_yellow_vehicles=False,
        tv_wall_broadcast_enabled=True,
        time_window_check_enabled=True,
        random_ba_check_pct=0,
        degraded_reason=None,
        auto_restore_at=profile.auto_restore_at,
        is_auto_restored=True,
        updated_by_service_no=profile.updated_by_service_no,
        approver_stamp=profile.approver_stamp,
        updated_at=profile.updated_at,
    )


def _rule_matches_in_memory(
    *,
    rule: CustomAccessRuleResponse,
    event_utc: datetime,
    gate_id: str,
    category: StationCategory | None,
    verify_method: VerificationMethod | None,
    vehicle_category: VehicleCategory | None,
    residency_type: str | None,
    pv_status: PoliceVerificationStatus | None,
    custom_metadata: dict[str, Any] | None,
) -> bool:
    if rule.valid_from is not None and event_utc < _ensure_utc(rule.valid_from):
        return False
    if rule.valid_until is not None and event_utc > _ensure_utc(rule.valid_until):
        return False

    cond: RuleConditionSpec = rule.conditions
    event_ist = event_utc.astimezone(_IST_ZONE)
    if cond.weekdays and event_ist.weekday() not in cond.weekdays:
        return False

    if cond.start_time_ist is not None and cond.end_time_ist is not None:
        if not _time_in_ist_window(
            current_t=event_ist.time(),
            start_t=cond.start_time_ist,
            end_t=cond.end_time_ist,
        ):
            return False
    elif cond.start_time_ist is not None and event_ist.time() < cond.start_time_ist:
        return False
    elif cond.end_time_ist is not None and event_ist.time() > cond.end_time_ist:
        return False

    if cond.gate_ids and gate_id not in {g.strip().upper() for g in cond.gate_ids}:
        return False
    if cond.categories and (category is None or category not in cond.categories):
        return False
    if cond.verify_methods and (verify_method is None or verify_method not in cond.verify_methods):
        return False
    if cond.vehicle_categories and (
        vehicle_category is None or vehicle_category not in cond.vehicle_categories
    ):
        return False
    if cond.residency_types and (
        residency_type is None
        or str(residency_type) not in {str(item) for item in cond.residency_types}
    ):
        return False
    if cond.pv_statuses and (pv_status is None or pv_status not in cond.pv_statuses):
        return False
    if cond.custom_metadata_equals:
        meta = custom_metadata or {}
        for k, expected in cond.custom_metadata_equals.items():
            if meta.get(k) != expected:
                return False

    return True


def evaluate_custom_rules_list(
    rules: Sequence[CustomAccessRuleResponse],
    *,
    target_scope: RuleTargetScope,
    event_time: datetime,
    gate_id: str,
    category: StationCategory | None = None,
    verify_method: VerificationMethod | None = None,
    vehicle_category: VehicleCategory | None = None,
    residency_type: str | None = None,
    pv_status: PoliceVerificationStatus | None = None,
    custom_metadata: dict[str, Any] | None = None,
) -> RuleEvaluationOutcome:
    """Zero-eval structural evaluation over a pre-ordered sequence of CustomAccessRuleResponse."""
    event_utc = _ensure_utc(event_time)
    normalized_gate = gate_id.strip().upper()
    matched_codes: list[str] = []
    messages: list[str] = []
    deny_reason: str | None = None
    allow_bypass = False
    cooldown_override: int | None = None
    require_ba = False

    ordered = sorted(rules, key=lambda r: (r.priority, r.rule_code))
    for rule in ordered:
        if not rule.is_enabled or rule.target_scope is not target_scope:
            continue
        if not _rule_matches_in_memory(
            rule=rule,
            event_utc=event_utc,
            gate_id=normalized_gate,
            category=category,
            verify_method=verify_method,
            vehicle_category=vehicle_category,
            residency_type=residency_type,
            pv_status=pv_status,
            custom_metadata=custom_metadata,
        ):
            continue

        matched_codes.append(rule.rule_code)
        messages.append(rule.rule_message)
        if rule.effect_kind is RuleEffectKind.DENY_ACCESS and deny_reason is None:
            deny_reason = rule.rule_message
        elif rule.effect_kind is RuleEffectKind.ALLOW_TEMPORARY_WINDOW_BYPASS:
            allow_bypass = True
        elif rule.effect_kind is RuleEffectKind.OVERRIDE_COOLDOWN_SEC:
            if cooldown_override is None and rule.effect_value_int is not None:
                cooldown_override = rule.effect_value_int
        elif rule.effect_kind is RuleEffectKind.REQUIRE_BA_CHECK_PROMPT:
            require_ba = True

    denied = deny_reason is not None
    return RuleEvaluationOutcome(
        matched_rule_codes=tuple(matched_codes),
        denied=denied,
        deny_reason=deny_reason,
        allow_temporary_window_bypass=allow_bypass and not denied,
        cooldown_override_sec=cooldown_override,
        require_ba_check_prompt=require_ba,
        rule_messages=tuple(messages),
    )


class PolicyGovernanceService:
    """In-memory cached governance engine for policies, gate postures, rules & role caps."""

    def __init__(
        self,
        *,
        audit_service: AuditService,
        live_event_bus: LiveEventBus | None = None,
        adms_orchestrator: AdmsSyncOrchestrator | None = None,
    ) -> None:
        self._audit_service = audit_service
        self._live_event_bus = live_event_bus
        self._adms_orchestrator = adms_orchestrator
        self._lock = asyncio.Lock()
        self._cached_active_policy: StationPolicyVersionResponse | None = None
        self._cached_gates: dict[str, GateCapabilityProfileResponse] | None = None
        self._cached_rules: list[CustomAccessRuleResponse] | None = None
        self._cached_role_grants: (
            dict[tuple[SystemRole, RoleCapabilityKey], RoleCapabilityGrantResponse] | None
        ) = None
        self._policy_persisted = False
        self._gates_persisted = False
        self._roles_persisted = False

    def attach_orchestrator(self, orchestrator: AdmsSyncOrchestrator) -> None:
        """Bind ADMS orchestrator after construction when services wire circularly."""
        self._adms_orchestrator = orchestrator

    def invalidate_cache(self) -> None:
        """Clear in-memory caches so the next read reloads from persistent storage."""
        self._cached_active_policy = None
        self._cached_gates = None
        self._cached_rules = None
        self._cached_role_grants = None
        self._policy_persisted = False
        self._gates_persisted = False
        self._roles_persisted = False

    async def ensure_persisted_defaults(self, session: AsyncSession) -> None:
        """Seed v1 policy, default gate postures, and role grants in DB if absent."""
        now = _utcnow()
        async with self._lock:
            await self._ensure_policy_v1_locked(session, now=now)
            await self._ensure_gate_profiles_locked(session, now=now)
            await self._ensure_role_grants_locked(session, now=now)
            await session.flush()

    async def get_active_policy_version(
        self,
        session: AsyncSession,
    ) -> StationPolicyVersionResponse:
        """Return active versioned policy snapshot (cached; falls back to in-memory v1)."""
        async with self._lock:
            return await self._load_active_policy_locked(session)

    async def get_active_policy(self, session: AsyncSession) -> StationPolicyPayload:
        """Return only the active StationPolicyPayload for fast domain checks."""
        version = await self.get_active_policy_version(session)
        return version.policy_payload

    async def list_policy_versions(
        self,
        session: AsyncSession,
    ) -> list[StationPolicyVersionResponse]:
        """List all persisted station policy versions newest-first."""
        await self.ensure_persisted_defaults(session)
        stmt = select(StationPolicyVersion).order_by(StationPolicyVersion.version_no.desc())
        rows = (await session.scalars(stmt)).all()
        return [self._to_policy_version_response(row) for row in rows]

    async def update_active_policy(
        self,
        session: AsyncSession,
        *,
        payload: StationPolicyUpdateRequest,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
        now: datetime | None = None,
    ) -> StationPolicyVersionResponse:
        """Publish a new append-only StationPolicyVersion as active after MASTER_ADMIN check."""
        self._require_master_admin(actor, "update station policy")
        ts = _ensure_utc(now or _utcnow())
        async with self._lock:
            await self._ensure_policy_v1_locked(session, now=ts)
            current = await self._load_active_policy_row_locked(session)
            current_payload = StationPolicyPayload.model_validate(current.policy_payload)
            merged_dict = current_payload.model_dump(mode="python")

            for field_name in payload.model_fields_set:
                if field_name == "change_summary":
                    continue
                val = getattr(payload, field_name)
                if val is None:
                    continue
                if field_name == "max_validity_days_by_category" and isinstance(val, dict):
                    merged_caps = dict(DEFAULT_MAX_VALIDITY_DAYS_BY_CATEGORY)
                    merged_caps.update(current_payload.max_validity_days_by_category)
                    merged_caps.update(val)
                    merged_dict[field_name] = merged_caps
                else:
                    merged_dict[field_name] = val

            validated_payload = StationPolicyPayload.model_validate(merged_dict)
            next_version = await self._next_policy_version_no_locked(session)
            await session.execute(
                update(StationPolicyVersion)
                .where(StationPolicyVersion.is_active.is_(True))
                .values(is_active=False)
            )
            new_row = StationPolicyVersion(
                version_no=next_version,
                policy_id=uuid4(),
                is_active=True,
                change_summary=payload.change_summary,
                policy_payload=validated_payload.model_dump(mode="json"),
                created_by_service_no=actor.service_no,
                approver_stamp_json=approver_stamp.model_dump(mode="json"),
                created_at=ts,
            )
            session.add(new_row)
            await session.flush()

            await self._audit_service.record_event(
                session,
                actor_id=actor.id,
                actor_service_no=actor.service_no,
                actor_role=actor.role.value,
                action_type="POLICY_VERSION_PUBLISHED",
                target_type="STATION_POLICY_VERSION",
                target_id=f"v{next_version}",
                before_state={
                    "version_no": current.version_no,
                    "policy_payload": current.policy_payload,
                },
                after_state={
                    "version_no": next_version,
                    "change_summary": payload.change_summary,
                    "policy_payload": new_row.policy_payload,
                },
                approver_stamp=approver_stamp,
                recorded_at=ts,
            )
            await session.flush()
            response = self._to_policy_version_response(new_row)
            self._cached_active_policy = response
            return response

    async def rollback_to_version(
        self,
        session: AsyncSession,
        *,
        target_version_no: int,
        request: PolicyRollbackRequest,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
        now: datetime | None = None,
    ) -> StationPolicyVersionResponse:
        """Create an append-only new active version mirroring target_version_no."""
        self._require_master_admin(actor, "rollback station policy")
        ts = _ensure_utc(now or _utcnow())
        async with self._lock:
            await self._ensure_policy_v1_locked(session, now=ts)
            target_row = await session.scalar(
                select(StationPolicyVersion).where(
                    StationPolicyVersion.version_no == target_version_no
                )
            )
            if target_row is None:
                raise PolicyNotFoundError(
                    f"Station policy version {target_version_no} was not found."
                )

            current = await self._load_active_policy_row_locked(session)
            validated_payload = StationPolicyPayload.model_validate(target_row.policy_payload)
            next_version = await self._next_policy_version_no_locked(session)
            await session.execute(
                update(StationPolicyVersion)
                .where(StationPolicyVersion.is_active.is_(True))
                .values(is_active=False)
            )
            summary = (request.change_summary or f"Rollback to v{target_version_no}")[:240]
            new_row = StationPolicyVersion(
                version_no=next_version,
                policy_id=uuid4(),
                is_active=True,
                change_summary=summary,
                policy_payload=validated_payload.model_dump(mode="json"),
                created_by_service_no=actor.service_no,
                approver_stamp_json=approver_stamp.model_dump(mode="json"),
                created_at=ts,
            )
            session.add(new_row)
            await session.flush()

            await self._audit_service.record_event(
                session,
                actor_id=actor.id,
                actor_service_no=actor.service_no,
                actor_role=actor.role.value,
                action_type="POLICY_VERSION_ROLLED_BACK",
                target_type="STATION_POLICY_VERSION",
                target_id=f"v{next_version}",
                before_state={
                    "version_no": current.version_no,
                    "policy_payload": current.policy_payload,
                },
                after_state={
                    "version_no": next_version,
                    "rolled_back_to_version_no": target_version_no,
                    "change_summary": summary,
                    "policy_payload": new_row.policy_payload,
                },
                approver_stamp=approver_stamp,
                recorded_at=ts,
            )
            await session.flush()
            response = self._to_policy_version_response(new_row)
            self._cached_active_policy = response
            return response

    async def get_effective_gate_capability(
        self,
        session: AsyncSession,
        gate_id: str,
        *,
        as_of_time: datetime | None = None,
    ) -> GateCapabilityProfileResponse:
        """Return effective gate posture, automatically restoring expired degradations."""
        normalized_gate = gate_id.strip().upper()
        async with self._lock:
            profiles = await self._load_gates_locked(session)
            raw = profiles.get(normalized_gate) or _default_gate_profile_response(normalized_gate)
        return self._apply_auto_restore(raw, as_of_time=as_of_time)

    async def list_gate_capabilities(
        self,
        session: AsyncSession,
        *,
        as_of_time: datetime | None = None,
    ) -> list[GateCapabilityProfileResponse]:
        """List effective posture profiles across all station gates."""
        await self.ensure_persisted_defaults(session)
        async with self._lock:
            profiles = await self._load_gates_locked(session)
            ordered = sorted(profiles.values(), key=lambda p: p.gate_id)
        return [self._apply_auto_restore(p, as_of_time=as_of_time) for p in ordered]

    async def update_gate_capabilities(
        self,
        session: AsyncSession,
        *,
        gate_id: str,
        payload: GateCapabilityUpdateRequest,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
        now: datetime | None = None,
    ) -> GateCapabilityProfileResponse:
        """Self-upgrade or self-degrade a single gate's live posture with guardrails."""
        self._require_master_admin(actor, "update gate posture")
        ts = _ensure_utc(now or _utcnow())
        normalized_gate = gate_id.strip().upper()
        async with self._lock:
            await self._ensure_gate_profiles_locked(session, now=ts)
            row = await session.scalar(
                select(GateCapabilityProfile).where(
                    GateCapabilityProfile.gate_id == normalized_gate
                )
            )
            if row is None:
                device_gate = await session.scalar(
                    select(DeviceRecord.gate_id)
                    .where(DeviceRecord.gate_id == normalized_gate)
                    .limit(1)
                )
                if device_gate is None and normalized_gate not in STATION_GATES:
                    raise PolicyNotFoundError(f"Unknown station gate {normalized_gate!r}.")
                row = GateCapabilityProfile(
                    gate_id=normalized_gate,
                    posture_level=GatePostureLevel.LEVEL_3_STANDARD,
                    biometric_face_enabled=True,
                    biometric_finger_enabled=True,
                    rfid_card_enabled=True,
                    anpr_enforcement_enabled=True,
                    block_yellow_vehicles=False,
                    tv_wall_broadcast_enabled=True,
                    time_window_check_enabled=True,
                    random_ba_check_pct=0,
                    degraded_reason=None,
                    auto_restore_at=None,
                    updated_by_service_no=actor.service_no,
                    approver_stamp_json=None,
                    updated_at=ts,
                )
                session.add(row)
                await session.flush()

            before_snapshot = self._to_gate_profile_response(row).model_dump(mode="json")
            state = self._resolve_gate_update_fields(row=row, payload=payload, now=ts)
            self._validate_gate_guardrails(state=state, payload=payload, now=ts)

            row.posture_level = state["posture_level"]
            row.biometric_face_enabled = state["biometric_face_enabled"]
            row.biometric_finger_enabled = state["biometric_finger_enabled"]
            row.rfid_card_enabled = state["rfid_card_enabled"]
            row.anpr_enforcement_enabled = state["anpr_enforcement_enabled"]
            row.block_yellow_vehicles = state["block_yellow_vehicles"]
            row.tv_wall_broadcast_enabled = state["tv_wall_broadcast_enabled"]
            row.time_window_check_enabled = state["time_window_check_enabled"]
            row.random_ba_check_pct = state["random_ba_check_pct"]
            row.degraded_reason = state["degraded_reason"]
            row.auto_restore_at = state["auto_restore_at"]
            row.updated_by_service_no = actor.service_no
            row.approver_stamp_json = approver_stamp.model_dump(mode="json")
            row.updated_at = ts
            await session.flush()

            response = self._to_gate_profile_response(row)
            await self._audit_service.record_event(
                session,
                actor_id=actor.id,
                actor_service_no=actor.service_no,
                actor_role=actor.role.value,
                action_type="GATE_CAPABILITY_UPDATED",
                target_type="GATE_CAPABILITY_PROFILE",
                target_id=normalized_gate,
                before_state=before_snapshot,
                after_state=response.model_dump(mode="json"),
                approver_stamp=approver_stamp,
                recorded_at=ts,
            )
            await session.flush()
            if self._cached_gates is None:
                self._cached_gates = {}
            self._cached_gates[normalized_gate] = response
            return self._apply_auto_restore(response, as_of_time=ts)

    async def list_custom_rules(
        self,
        session: AsyncSession,
        *,
        enabled_only: bool = False,
    ) -> list[CustomAccessRuleResponse]:
        """Return configured no-code custom access rules ordered by priority."""
        async with self._lock:
            rules = await self._load_rules_locked(session)
        if enabled_only:
            return [r for r in rules if r.is_enabled]
        return list(rules)

    async def create_custom_rule(
        self,
        session: AsyncSession,
        *,
        payload: CustomAccessRuleCreateRequest,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
        now: datetime | None = None,
    ) -> CustomAccessRuleResponse:
        """Create a declarative IF-THEN custom rule after structural safety checks."""
        self._require_master_admin(actor, "create custom access rule")
        ts = _ensure_utc(now or _utcnow())
        self._validate_custom_rule_spec(
            effect_kind=payload.effect_kind,
            effect_value_int=payload.effect_value_int,
            valid_from=payload.valid_from,
            valid_until=payload.valid_until,
            now=ts,
        )
        async with self._lock:
            existing = await session.scalar(
                select(CustomAccessRule).where(CustomAccessRule.rule_code == payload.rule_code)
            )
            if existing is not None:
                raise PolicyConflictError(
                    f"Custom rule with rule_code {payload.rule_code!r} already exists."
                )
            row = CustomAccessRule(
                id=uuid4(),
                rule_code=payload.rule_code,
                display_name=payload.display_name,
                priority=payload.priority,
                is_enabled=payload.is_enabled,
                target_scope=payload.target_scope,
                conditions_json=payload.conditions.model_dump(mode="json"),
                effect_kind=payload.effect_kind,
                effect_value_int=payload.effect_value_int,
                rule_message=payload.rule_message,
                valid_from=_ensure_utc(payload.valid_from) if payload.valid_from else None,
                valid_until=_ensure_utc(payload.valid_until) if payload.valid_until else None,
                created_by_service_no=actor.service_no,
                approver_stamp_json=approver_stamp.model_dump(mode="json"),
                updated_at=ts,
            )
            session.add(row)
            await session.flush()
            response = self._to_custom_rule_response(row)
            await self._audit_service.record_event(
                session,
                actor_id=actor.id,
                actor_service_no=actor.service_no,
                actor_role=actor.role.value,
                action_type="CUSTOM_RULE_CREATED",
                target_type="CUSTOM_ACCESS_RULE",
                target_id=str(row.id),
                before_state=None,
                after_state=response.model_dump(mode="json"),
                approver_stamp=approver_stamp,
                recorded_at=ts,
            )
            await session.flush()
            self._cached_rules = None
            await self._load_rules_locked(session)
            return response

    async def update_custom_rule(
        self,
        session: AsyncSession,
        *,
        rule_id: UUID,
        payload: CustomAccessRuleUpdateRequest,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
        now: datetime | None = None,
    ) -> CustomAccessRuleResponse:
        """Update an existing custom access rule and refresh cached evaluation order."""
        self._require_master_admin(actor, "update custom access rule")
        ts = _ensure_utc(now or _utcnow())
        async with self._lock:
            row = await session.scalar(
                select(CustomAccessRule).where(CustomAccessRule.id == rule_id)
            )
            if row is None:
                raise PolicyNotFoundError(f"Custom access rule {rule_id} not found.")

            before_snapshot = self._to_custom_rule_response(row).model_dump(mode="json")
            next_effect = (
                payload.effect_kind
                if "effect_kind" in payload.model_fields_set and payload.effect_kind is not None
                else row.effect_kind
            )
            next_val_int = (
                payload.effect_value_int
                if "effect_value_int" in payload.model_fields_set
                else row.effect_value_int
            )
            next_from = (
                (_ensure_utc(payload.valid_from) if payload.valid_from else None)
                if "valid_from" in payload.model_fields_set
                else row.valid_from
            )
            next_until = (
                (_ensure_utc(payload.valid_until) if payload.valid_until else None)
                if "valid_until" in payload.model_fields_set
                else row.valid_until
            )
            self._validate_custom_rule_spec(
                effect_kind=next_effect,
                effect_value_int=next_val_int,
                valid_from=next_from,
                valid_until=next_until,
                now=ts,
            )
            if "display_name" in payload.model_fields_set and payload.display_name is not None:
                row.display_name = payload.display_name
            if "priority" in payload.model_fields_set and payload.priority is not None:
                row.priority = payload.priority
            if "is_enabled" in payload.model_fields_set and payload.is_enabled is not None:
                row.is_enabled = payload.is_enabled
            if "target_scope" in payload.model_fields_set and payload.target_scope is not None:
                row.target_scope = payload.target_scope
            if "conditions" in payload.model_fields_set and payload.conditions is not None:
                row.conditions_json = payload.conditions.model_dump(mode="json")
            if "rule_message" in payload.model_fields_set and payload.rule_message is not None:
                row.rule_message = payload.rule_message
            row.effect_kind = next_effect
            row.effect_value_int = next_val_int
            row.valid_from = next_from
            row.valid_until = next_until
            row.approver_stamp_json = approver_stamp.model_dump(mode="json")
            row.updated_at = ts
            await session.flush()

            response = self._to_custom_rule_response(row)
            await self._audit_service.record_event(
                session,
                actor_id=actor.id,
                actor_service_no=actor.service_no,
                actor_role=actor.role.value,
                action_type="CUSTOM_RULE_UPDATED",
                target_type="CUSTOM_ACCESS_RULE",
                target_id=str(row.id),
                before_state=before_snapshot,
                after_state=response.model_dump(mode="json"),
                approver_stamp=approver_stamp,
                recorded_at=ts,
            )
            await session.flush()
            self._cached_rules = None
            await self._load_rules_locked(session)
            return response

    async def delete_custom_rule(
        self,
        session: AsyncSession,
        *,
        rule_id: UUID,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
        now: datetime | None = None,
    ) -> CustomAccessRuleDeleteResponse:
        """Delete a custom access rule with full audit before-state retention."""
        self._require_master_admin(actor, "delete custom access rule")
        ts = _ensure_utc(now or _utcnow())
        async with self._lock:
            row = await session.scalar(
                select(CustomAccessRule).where(CustomAccessRule.id == rule_id)
            )
            if row is None:
                raise PolicyNotFoundError(f"Custom access rule {rule_id} not found.")
            before_snapshot = self._to_custom_rule_response(row).model_dump(mode="json")
            rule_code = row.rule_code
            await session.delete(row)
            await session.flush()
            await self._audit_service.record_event(
                session,
                actor_id=actor.id,
                actor_service_no=actor.service_no,
                actor_role=actor.role.value,
                action_type="CUSTOM_RULE_DELETED",
                target_type="CUSTOM_ACCESS_RULE",
                target_id=str(rule_id),
                before_state=before_snapshot,
                after_state={"deleted": True},
                approver_stamp=approver_stamp,
                recorded_at=ts,
            )
            await session.flush()
            self._cached_rules = None
            await self._load_rules_locked(session)
            return CustomAccessRuleDeleteResponse(
                deleted=True,
                rule_id=rule_id,
                rule_code=rule_code,
            )

    async def evaluate_custom_rules(
        self,
        session: AsyncSession,
        *,
        target_scope: RuleTargetScope,
        event_time: datetime,
        gate_id: str,
        category: StationCategory | None = None,
        verify_method: VerificationMethod | None = None,
        vehicle_category: VehicleCategory | None = None,
        residency_type: str | None = None,
        pv_status: PoliceVerificationStatus | None = None,
        custom_metadata: dict[str, Any] | None = None,
    ) -> RuleEvaluationOutcome:
        """Zero-eval structural rule evaluation ordered by (priority ASC, rule_code ASC)."""
        async with self._lock:
            rules = await self._load_rules_locked(session)

        return evaluate_custom_rules_list(
            rules,
            target_scope=target_scope,
            event_time=event_time,
            gate_id=gate_id,
            category=category,
            verify_method=verify_method,
            vehicle_category=vehicle_category,
            residency_type=residency_type,
            pv_status=pv_status,
            custom_metadata=custom_metadata,
        )

    async def validate_custom_metadata(
        self,
        session: AsyncSession,
        *,
        module: EnrollmentModule,
        custom_metadata: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Validate enrollment custom_metadata against active custom_field_definitions."""
        payload = dict(custom_metadata or {})
        self._assert_custom_metadata_dpdp_safe(payload)
        policy = await self.get_active_policy(session)
        active_defs: dict[str, CustomFieldDefinition] = {
            fdef.field_key: fdef
            for fdef in policy.custom_field_definitions
            if fdef.is_active and module in fdef.applies_to_modules
        }

        for field_key, fdef in active_defs.items():
            val = payload.get(field_key)
            if val is None:
                if fdef.required:
                    raise PolicyValidationError(
                        f"Missing required custom field {field_key!r} ({fdef.label})."
                    )
                continue
            self._validate_custom_field_value(fdef=fdef, value=val)

        return payload

    async def get_role_capability(
        self,
        session: AsyncSession,
        *,
        role: SystemRole,
        capability_key: RoleCapabilityKey,
    ) -> RoleCapabilityGrantResponse:
        """Resolve role grant; MASTER_ADMIN immutably retains every capability."""
        if role is SystemRole.MASTER_ADMIN:
            return _default_role_grant_response(role, capability_key)
        async with self._lock:
            grants = await self._load_role_grants_locked(session)
            return grants.get((role, capability_key)) or _default_role_grant_response(
                role, capability_key
            )

    async def assert_role_capability(
        self,
        session: AsyncSession,
        *,
        actor: OperatorPrincipal,
        capability_key: RoleCapabilityKey,
    ) -> RoleCapabilityGrantResponse:
        """Assert actor's role is permitted to perform capability_key (else 403)."""
        grant = await self.get_role_capability(
            session,
            role=actor.role,
            capability_key=capability_key,
        )
        if not grant.is_allowed:
            raise CapabilityDeniedError(
                f"Role {actor.role.value} is currently restricted from {capability_key.value}."
            )
        return grant

    async def assert_enrollment_allowed(
        self,
        session: AsyncSession,
        *,
        actor: OperatorPrincipal,
        module: EnrollmentModule,
        category: StationCategory,
        valid_from: date,
        valid_until: date,
    ) -> RoleCapabilityGrantResponse | None:
        """Enforce RBAC capabilities plus clerk-level 1-day ESM allowance."""
        if (
            actor.role is SystemRole.DATA_FEEDER
            and category is StationCategory.EX_SERVICEMAN
            and (valid_until - valid_from).days <= 1
        ):
            return None
        try:
            return await self.assert_role_capability(
                session,
                actor=actor,
                capability_key=capability_for_enrollment_module(module),
            )
        except CapabilityDeniedError as exc:
            if actor.role is SystemRole.DATA_FEEDER and category is StationCategory.EX_SERVICEMAN:
                raise CapabilityDeniedError(
                    "Temporary clerk (DATA_FEEDER) is restricted to "
                    "1-day Ex-Serviceman entries only."
                ) from exc
            raise

    async def update_role_capabilities(
        self,
        session: AsyncSession,
        *,
        role: SystemRole,
        payload: RoleCapabilitiesUpdateRequest,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
        now: datetime | None = None,
    ) -> RoleCapabilitiesResponse:
        """Update sub-capability grants for a non-MASTER_ADMIN role."""
        self._require_master_admin(actor, "modify role capability matrix")
        if role is SystemRole.MASTER_ADMIN:
            raise PolicyValidationError(
                "MASTER_ADMIN capabilities are immutable and cannot be restricted."
            )
        updates = self._extract_role_grant_updates(payload)
        ts = _ensure_utc(now or _utcnow())

        async with self._lock:
            await self._ensure_role_grants_locked(session, now=ts)
            rows = (
                await session.scalars(
                    select(RoleCapabilityGrant).where(RoleCapabilityGrant.role == role)
                )
            ).all()
            by_key = {row.capability_key: row for row in rows}
            before_state = {
                k.value: {
                    "is_allowed": r.is_allowed,
                    "requires_approver_ticket": r.requires_approver_ticket,
                }
                for k, r in sorted(by_key.items(), key=lambda item: item[0].value)
            }
            for item in updates:
                row = by_key[item.capability_key]
                row.is_allowed = item.is_allowed
                row.requires_approver_ticket = item.requires_approver_ticket
                row.updated_by_service_no = actor.service_no
                row.approver_stamp_json = approver_stamp.model_dump(mode="json")
                row.updated_at = ts

            await session.flush()
            after_state = {
                k.value: {
                    "is_allowed": r.is_allowed,
                    "requires_approver_ticket": r.requires_approver_ticket,
                }
                for k, r in sorted(by_key.items(), key=lambda item: item[0].value)
            }
            await self._audit_service.record_event(
                session,
                actor_id=actor.id,
                actor_service_no=actor.service_no,
                actor_role=actor.role.value,
                action_type="ROLE_CAPABILITIES_UPDATED",
                target_type="ROLE_CAPABILITY_GRANT",
                target_id=role.value,
                before_state=before_state,
                after_state=after_state,
                approver_stamp=approver_stamp,
                recorded_at=ts,
            )
            await session.flush()

            if self._cached_role_grants is None:
                self._cached_role_grants = {}
            responses: list[RoleCapabilityGrantResponse] = []
            for key in sorted(by_key.keys(), key=lambda item: item.value):
                resp = self._to_role_grant_response(by_key[key])
                self._cached_role_grants[(role, key)] = resp
                responses.append(resp)
            return RoleCapabilitiesResponse(role=role, grants=responses)

    async def toggle_tarang_shakti(
        self,
        session: AsyncSession,
        *,
        request: TarangShaktiToggleRequest,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
        now: datetime | None = None,
    ) -> TarangShaktiToggleResponse:
        """1-click activate/standby for G7_TARANG (Tarang Shakti / Emergency Scramble)."""
        self._require_master_admin(actor, "toggle Tarang Shakti mode")
        ts = _ensure_utc(now or _utcnow())
        async with self._lock:
            await self._ensure_gate_profiles_locked(session, now=ts)
            devices = (
                await session.scalars(
                    select(DeviceRecord)
                    .where(DeviceRecord.gate_id == _TARANG_GATE_ID)
                    .order_by(DeviceRecord.serial_number.asc())
                )
            ).all()
            if not devices:
                raise PolicyNotFoundError(
                    "No ADMS devices registered at G7_TARANG; cannot toggle Tarang Shakti mode."
                )

            profile_row = await session.scalar(
                select(GateCapabilityProfile).where(
                    GateCapabilityProfile.gate_id == _TARANG_GATE_ID
                )
            )
            if profile_row is None:
                profile_row = GateCapabilityProfile(
                    gate_id=_TARANG_GATE_ID,
                    posture_level=GatePostureLevel.LEVEL_3_STANDARD,
                    biometric_face_enabled=True,
                    biometric_finger_enabled=True,
                    rfid_card_enabled=True,
                    anpr_enforcement_enabled=True,
                    block_yellow_vehicles=False,
                    tv_wall_broadcast_enabled=True,
                    time_window_check_enabled=True,
                    random_ba_check_pct=0,
                    degraded_reason=None,
                    auto_restore_at=None,
                    updated_by_service_no=actor.service_no,
                    approver_stamp_json=None,
                    updated_at=ts,
                )
                session.add(profile_row)
                await session.flush()

            before_modes = {d.serial_number: d.operational_mode.value for d in devices}
            before_posture = profile_row.posture_level.value

            target_mode = DeviceOperationalMode.BIDIRECTIONAL_GATE
            target_posture = (
                GatePostureLevel.LEVEL_1_EMERGENCY_SCRAMBLE
                if request.activate
                else GatePostureLevel.LEVEL_3_STANDARD
            )
            for dev in devices:
                dev.operational_mode = target_mode
                dev.updated_at = ts

            profile_row.posture_level = target_posture
            profile_row.time_window_check_enabled = not request.activate
            profile_row.biometric_face_enabled = True
            profile_row.biometric_finger_enabled = True
            profile_row.rfid_card_enabled = True
            profile_row.anpr_enforcement_enabled = True
            profile_row.block_yellow_vehicles = False
            profile_row.tv_wall_broadcast_enabled = True
            profile_row.degraded_reason = (
                f"TARANG_SHAKTI: {request.reason}"[:240] if request.activate else None
            )
            profile_row.auto_restore_at = None
            profile_row.updated_by_service_no = actor.service_no
            profile_row.approver_stamp_json = approver_stamp.model_dump(mode="json")
            profile_row.updated_at = ts
            await session.flush()

            queued_commands = 0
            affected_serials = [d.serial_number for d in devices]
            if self._adms_orchestrator is not None:
                for dev in devices:
                    if request.activate:
                        queued_commands += await self._adms_orchestrator.resync_entire_device(
                            session,
                            serial_number=dev.serial_number,
                            actor=actor,
                            approver_stamp=approver_stamp,
                            include_all_active_station_users=True,
                        )
                    else:
                        queued_commands += (
                            await self._adms_orchestrator.purge_all_users_from_device(
                                session,
                                serial_number=dev.serial_number,
                                actor=actor,
                                approver_stamp=approver_stamp,
                            )
                        )
                        queued_commands += await self._adms_orchestrator.resync_entire_device(
                            session,
                            serial_number=dev.serial_number,
                            actor=actor,
                            approver_stamp=approver_stamp,
                            include_all_active_station_users=False,
                        )

            audit_entry = await self._audit_service.record_event(
                session,
                actor_id=actor.id,
                actor_service_no=actor.service_no,
                actor_role=actor.role.value,
                action_type=(
                    "TARANG_SHAKTI_ACTIVATED" if request.activate else "TARANG_SHAKTI_DEACTIVATED"
                ),
                target_type="GATE_CAPABILITY_PROFILE",
                target_id=_TARANG_GATE_ID,
                before_state={
                    "posture_level": before_posture,
                    "device_modes": before_modes,
                },
                after_state={
                    "activated": request.activate,
                    "posture_level": target_posture.value,
                    "operational_mode": target_mode.value,
                    "affected_device_serials": affected_serials,
                    "queued_commands": queued_commands,
                    "reason": request.reason,
                },
                approver_stamp=approver_stamp,
                recorded_at=ts,
            )
            await session.flush()

            if self._cached_gates is None:
                self._cached_gates = {}
            self._cached_gates[_TARANG_GATE_ID] = self._to_gate_profile_response(profile_row)

            if self._live_event_bus is not None:
                self._live_event_bus.publish_gate_event(
                    GateWallLiveEvent(
                        event_kind=WallEventKind.HEARTBEAT_STATE,
                        gate_id=_TARANG_GATE_ID,
                        emitted_at=ts,
                    )
                )

            return TarangShaktiToggleResponse(
                activated=request.activate,
                gate_id=_TARANG_GATE_ID,
                posture_level=target_posture,
                operational_mode=target_mode,
                affected_device_serials=affected_serials,
                queued_commands=queued_commands,
                reason=request.reason,
                toggled_at=ts,
                audit_id=audit_entry.audit_id,
            )

    async def get_bootstrap_payload(
        self,
        session: AsyncSession,
        *,
        as_of_time: datetime | None = None,
    ) -> ActiveGovernanceBootstrapResponse:
        """Assemble the complete active governance state for UI bootstrap & CLI checks."""
        await self.ensure_persisted_defaults(session)
        active_policy = await self.get_active_policy_version(session)
        gate_caps = await self.list_gate_capabilities(session, as_of_time=as_of_time)
        rules = await self.list_custom_rules(session)
        async with self._lock:
            grant_map = await self._load_role_grants_locked(session)

        grants_list = [
            grant_map[(role, key)]
            for role in sorted(SystemRole, key=lambda r: r.value)
            for key in sorted(RoleCapabilityKey, key=lambda k: k.value)
            if (role, key) in grant_map
        ]
        matrix: dict[str, dict[str, RoleCapabilityGrantResponse]] = {}
        for role in SystemRole:
            matrix[role.value] = {
                key.value: (
                    _default_role_grant_response(role, key)
                    if role is SystemRole.MASTER_ADMIN
                    else grant_map[(role, key)]
                )
                for key in RoleCapabilityKey
            }

        return ActiveGovernanceBootstrapResponse(
            active_policy=active_policy,
            gate_capabilities=gate_caps,
            custom_rules=rules,
            role_capability_grants=grants_list,
            role_capability_matrix=matrix,
        )

    @staticmethod
    def _require_master_admin(actor: OperatorPrincipal, action_label: str) -> None:
        if actor.role is not SystemRole.MASTER_ADMIN:
            raise CapabilityDeniedError(
                f"Only MASTER_ADMIN may {action_label}; got role {actor.role.value}."
            )

    @staticmethod
    def _extract_role_grant_updates(
        payload: RoleCapabilitiesUpdateRequest,
    ) -> list[RoleCapabilityGrantInput]:
        updates = list(payload.grants)
        if payload.capability_key is not None:
            if payload.is_allowed is None:
                raise PolicyValidationError(
                    "is_allowed is required when capability_key is provided directly."
                )
            updates.append(
                RoleCapabilityGrantInput(
                    capability_key=payload.capability_key,
                    is_allowed=payload.is_allowed,
                    requires_approver_ticket=payload.requires_approver_ticket,
                )
            )
        if not updates:
            raise PolicyValidationError("At least one role capability grant must be specified.")
        return updates

    @staticmethod
    def _resolve_gate_update_fields(
        *,
        row: GateCapabilityProfile,
        payload: GateCapabilityUpdateRequest,
        now: datetime,
    ) -> dict[str, Any]:
        fields_set = payload.model_fields_set
        target_posture = (
            payload.posture_level
            if "posture_level" in fields_set and payload.posture_level is not None
            else row.posture_level
        )
        # Apply posture baseline defaults so prior flags don't leak stale overrides.
        posture_changed = "posture_level" in fields_set and payload.posture_level is not None
        if posture_changed and target_posture is GatePostureLevel.LEVEL_4_HIGH_ALERT:
            defaults: dict[str, Any] = {
                "biometric_face_enabled": True,
                "biometric_finger_enabled": True,
                "rfid_card_enabled": False,
                "anpr_enforcement_enabled": True,
                "block_yellow_vehicles": True,
                "tv_wall_broadcast_enabled": True,
                "time_window_check_enabled": True,
                "degraded_reason": None,
                "auto_restore_at": None,
            }
        elif posture_changed and target_posture is GatePostureLevel.LEVEL_3_STANDARD:
            defaults = {
                "biometric_face_enabled": True,
                "biometric_finger_enabled": True,
                "rfid_card_enabled": True,
                "anpr_enforcement_enabled": True,
                "block_yellow_vehicles": False,
                "tv_wall_broadcast_enabled": True,
                "time_window_check_enabled": True,
                "degraded_reason": None,
                "auto_restore_at": None,
            }
        elif posture_changed and target_posture is GatePostureLevel.LEVEL_1_EMERGENCY_SCRAMBLE:
            defaults = {
                "biometric_face_enabled": True,
                "biometric_finger_enabled": True,
                "rfid_card_enabled": True,
                "anpr_enforcement_enabled": True,
                "block_yellow_vehicles": False,
                "tv_wall_broadcast_enabled": True,
                "time_window_check_enabled": False,
                "degraded_reason": row.degraded_reason,
                "auto_restore_at": row.auto_restore_at,
            }
        else:
            defaults = {
                "biometric_face_enabled": row.biometric_face_enabled,
                "biometric_finger_enabled": row.biometric_finger_enabled,
                "rfid_card_enabled": row.rfid_card_enabled,
                "anpr_enforcement_enabled": row.anpr_enforcement_enabled,
                "block_yellow_vehicles": row.block_yellow_vehicles,
                "tv_wall_broadcast_enabled": row.tv_wall_broadcast_enabled,
                "time_window_check_enabled": row.time_window_check_enabled,
                "degraded_reason": row.degraded_reason,
                "auto_restore_at": row.auto_restore_at,
            }

        state: dict[str, Any] = {
            "posture_level": target_posture,
            **defaults,
            "random_ba_check_pct": row.random_ba_check_pct,
        }
        for key in (
            "biometric_face_enabled",
            "biometric_finger_enabled",
            "rfid_card_enabled",
            "anpr_enforcement_enabled",
            "block_yellow_vehicles",
            "tv_wall_broadcast_enabled",
            "time_window_check_enabled",
            "random_ba_check_pct",
            "degraded_reason",
            "auto_restore_at",
        ):
            if key in fields_set:
                val = getattr(payload, key)
                if key == "auto_restore_at" and val is not None:
                    state[key] = _ensure_utc(val)
                elif key == "degraded_reason":
                    state[key] = val.strip() if isinstance(val, str) and val.strip() else None
                elif val is not None:
                    state[key] = val

        if target_posture is GatePostureLevel.LEVEL_4_HIGH_ALERT:
            if "rfid_card_enabled" in fields_set and payload.rfid_card_enabled is True:
                raise PolicyValidationError(
                    "LEVEL_4_HIGH_ALERT mandates rfid_card_enabled=False (strict biometric only)."
                )
            state["rfid_card_enabled"] = False
        _ = now
        return state

    @staticmethod
    def _validate_gate_guardrails(
        *,
        state: dict[str, Any],
        payload: GateCapabilityUpdateRequest,
        now: datetime,
    ) -> None:
        _ = payload
        posture: GatePostureLevel = state["posture_level"]
        requires_degrade_timer = (
            posture is GatePostureLevel.LEVEL_2_DEGRADED_HARDWARE
            or not state["anpr_enforcement_enabled"]
            or (
                posture is not GatePostureLevel.LEVEL_1_EMERGENCY_SCRAMBLE
                and not state["time_window_check_enabled"]
            )
        )
        if not requires_degrade_timer:
            return

        reason = state.get("degraded_reason")
        if not isinstance(reason, str) or not reason.strip():
            raise PolicyValidationError(
                "Degraded posture or bypassed ANPR/time-window enforcement "
                "requires a non-empty degraded_reason."
            )
        restore_at = state.get("auto_restore_at")
        if restore_at is None:
            raise PolicyValidationError(
                "Degraded posture or bypassed ANPR/time-window enforcement "
                "requires an auto_restore_at timestamp."
            )
        restore_utc = _ensure_utc(restore_at)
        delta_seconds = (restore_utc - now).total_seconds()
        if delta_seconds <= 0:
            raise PolicyValidationError("auto_restore_at must be strictly in the future.")
        if delta_seconds > _MAX_DEGRADED_RESTORE_HOURS * 3600:
            raise PolicyValidationError(
                f"auto_restore_at cannot exceed {_MAX_DEGRADED_RESTORE_HOURS} hours ahead."
            )

    @staticmethod
    def _validate_custom_rule_spec(
        *,
        effect_kind: RuleEffectKind,
        effect_value_int: int | None,
        valid_from: datetime | None,
        valid_until: datetime | None,
        now: datetime,
    ) -> None:
        from_utc = _ensure_utc(valid_from) if valid_from is not None else None
        until_utc = _ensure_utc(valid_until) if valid_until is not None else None
        if from_utc is not None and until_utc is not None and until_utc <= from_utc:
            raise PolicyValidationError("Custom rule valid_until must be after valid_from.")

        if effect_kind is RuleEffectKind.ALLOW_TEMPORARY_WINDOW_BYPASS:
            if until_utc is None:
                raise PolicyValidationError(
                    "ALLOW_TEMPORARY_WINDOW_BYPASS requires valid_until (max 30 days)."
                )
            anchor = from_utc or now
            span_sec = (until_utc - anchor).total_seconds()
            if span_sec <= 0:
                raise PolicyValidationError(
                    "ALLOW_TEMPORARY_WINDOW_BYPASS valid_until must be in the future."
                )
            if span_sec > _MAX_TEMP_BYPASS_DAYS * 86400:
                raise PolicyValidationError(
                    f"ALLOW_TEMPORARY_WINDOW_BYPASS duration cannot exceed "
                    f"{_MAX_TEMP_BYPASS_DAYS} days."
                )

        if effect_kind is RuleEffectKind.OVERRIDE_COOLDOWN_SEC and effect_value_int is None:
            raise PolicyValidationError(
                "OVERRIDE_COOLDOWN_SEC requires effect_value_int (10..3600 seconds)."
            )

    @staticmethod
    def _assert_custom_metadata_dpdp_safe(payload: dict[str, Any]) -> None:
        for key, value in payload.items():
            lowered_key = str(key).lower()
            if any(word in lowered_key for word in _SENSITIVE_KEY_WORDS):
                raise PolicyValidationError(
                    f"custom_metadata key {key!r} violates DPDP-23 data minimization."
                )
            if isinstance(value, str):
                stripped = "".join(ch for ch in value if ch.isdigit())
                if len(stripped) == 12 and "aadhaar" in value.lower():
                    raise PolicyValidationError("custom_metadata value contains forbidden PII.")

    @staticmethod
    def _validate_custom_field_value(*, fdef: CustomFieldDefinition, value: Any) -> None:
        if fdef.field_type is CustomFieldType.TEXT:
            if not isinstance(value, str) or not value.strip():
                raise PolicyValidationError(
                    f"Custom field {fdef.field_key!r} requires a non-empty text string."
                )
        elif fdef.field_type is CustomFieldType.INTEGER:
            if isinstance(value, bool) or not isinstance(value, int):
                raise PolicyValidationError(
                    f"Custom field {fdef.field_key!r} requires an integer value."
                )
        elif fdef.field_type is CustomFieldType.BOOLEAN:
            if not isinstance(value, bool):
                raise PolicyValidationError(
                    f"Custom field {fdef.field_key!r} requires a boolean value."
                )
        elif fdef.field_type is CustomFieldType.DATE_ISO:
            if not isinstance(value, str):
                raise PolicyValidationError(
                    f"Custom field {fdef.field_key!r} requires an ISO date string (YYYY-MM-DD)."
                )
            try:
                date.fromisoformat(value.strip())
            except ValueError as exc:
                raise PolicyValidationError(
                    f"Custom field {fdef.field_key!r} has invalid ISO date {value!r}."
                ) from exc
        elif fdef.field_type is CustomFieldType.SELECT_ENUM:
            if not isinstance(value, str) or value not in set(fdef.allowed_options):
                raise PolicyValidationError(
                    f"Custom field {fdef.field_key!r} must be one of {fdef.allowed_options}."
                )

    @staticmethod
    def _apply_auto_restore(
        profile: GateCapabilityProfileResponse,
        *,
        as_of_time: datetime | None,
    ) -> GateCapabilityProfileResponse:
        return apply_gate_capability_auto_restore(profile, as_of_time=as_of_time)

    async def _ensure_policy_v1_locked(self, session: AsyncSession, *, now: datetime) -> None:
        if self._policy_persisted:
            existing_check = await session.scalar(select(StationPolicyVersion.version_no).limit(1))
            if existing_check is not None:
                return
        existing_row = await session.scalar(
            select(StationPolicyVersion)
            .where(StationPolicyVersion.is_active.is_(True))
            .order_by(StationPolicyVersion.version_no.desc())
            .limit(1)
        )
        if existing_row is not None:
            self._policy_persisted = True
            self._cached_active_policy = self._to_policy_version_response(existing_row)
            return

        any_row = await session.scalar(
            select(StationPolicyVersion).order_by(StationPolicyVersion.version_no.desc()).limit(1)
        )
        if any_row is not None:
            any_row.is_active = True
            await session.flush()
            self._policy_persisted = True
            self._cached_active_policy = self._to_policy_version_response(any_row)
            return

        default_payload = StationPolicyPayload()
        v1 = StationPolicyVersion(
            version_no=1,
            policy_id=_BOOTSTRAP_POLICY_ID,
            is_active=True,
            change_summary="Initial default station operational policy (v1)",
            policy_payload=default_payload.model_dump(mode="json"),
            created_by_service_no=_BOOTSTRAP_ACTOR,
            approver_stamp_json={},
            created_at=now,
        )
        session.add(v1)
        await session.flush()
        self._policy_persisted = True
        self._cached_active_policy = self._to_policy_version_response(v1)

    async def _ensure_gate_profiles_locked(self, session: AsyncSession, *, now: datetime) -> None:
        existing_rows = (await session.scalars(select(GateCapabilityProfile))).all()
        existing_by_gate = {r.gate_id: r for r in existing_rows}
        device_gates = (await session.scalars(select(DeviceRecord.gate_id).distinct())).all()
        all_gate_ids = sorted({*STATION_GATES, *(g for g in device_gates if g)})

        created_any = False
        for gate_id in all_gate_ids:
            if gate_id in existing_by_gate:
                continue
            row = GateCapabilityProfile(
                gate_id=gate_id,
                posture_level=GatePostureLevel.LEVEL_3_STANDARD,
                biometric_face_enabled=True,
                biometric_finger_enabled=True,
                rfid_card_enabled=True,
                anpr_enforcement_enabled=True,
                block_yellow_vehicles=False,
                tv_wall_broadcast_enabled=True,
                time_window_check_enabled=True,
                random_ba_check_pct=0,
                degraded_reason=None,
                auto_restore_at=None,
                updated_by_service_no=_BOOTSTRAP_ACTOR,
                approver_stamp_json=None,
                updated_at=now,
            )
            session.add(row)
            existing_by_gate[gate_id] = row
            created_any = True
        if created_any:
            await session.flush()

        self._gates_persisted = True
        self._cached_gates = {
            gate_id: self._to_gate_profile_response(row)
            for gate_id, row in existing_by_gate.items()
        }

    async def _ensure_role_grants_locked(self, session: AsyncSession, *, now: datetime) -> None:
        existing_rows = (await session.scalars(select(RoleCapabilityGrant))).all()
        existing_map = {(r.role, r.capability_key): r for r in existing_rows}

        created_any = False
        for role in SystemRole:
            for key in RoleCapabilityKey:
                if (role, key) in existing_map:
                    continue
                default = _default_role_grant_response(role, key)
                row = RoleCapabilityGrant(
                    id=uuid4(),
                    role=role,
                    capability_key=key,
                    is_allowed=default.is_allowed,
                    requires_approver_ticket=default.requires_approver_ticket,
                    updated_by_service_no=_BOOTSTRAP_ACTOR,
                    approver_stamp_json=None,
                    updated_at=now,
                )
                session.add(row)
                existing_map[(role, key)] = row
                created_any = True
        if created_any:
            await session.flush()

        self._roles_persisted = True
        self._cached_role_grants = {
            pair: self._to_role_grant_response(row) for pair, row in existing_map.items()
        }

    async def _load_active_policy_locked(
        self,
        session: AsyncSession,
    ) -> StationPolicyVersionResponse:
        if self._cached_active_policy is not None:
            return self._cached_active_policy
        row = await session.scalar(
            select(StationPolicyVersion)
            .where(StationPolicyVersion.is_active.is_(True))
            .order_by(StationPolicyVersion.version_no.desc())
            .limit(1)
        )
        if row is not None:
            self._policy_persisted = True
            self._cached_active_policy = self._to_policy_version_response(row)
            return self._cached_active_policy
        default_resp = _default_policy_version_response()
        self._cached_active_policy = default_resp
        return default_resp

    async def _load_active_policy_row_locked(
        self,
        session: AsyncSession,
    ) -> StationPolicyVersion:
        row = await session.scalar(
            select(StationPolicyVersion)
            .where(StationPolicyVersion.is_active.is_(True))
            .order_by(StationPolicyVersion.version_no.desc())
            .limit(1)
        )
        if row is None:
            raise PolicyNotFoundError("Active station policy version row is missing.")
        return row

    async def _next_policy_version_no_locked(self, session: AsyncSession) -> int:
        max_ver = await session.scalar(select(func.max(StationPolicyVersion.version_no)))
        return int(max_ver or 0) + 1

    async def _load_gates_locked(
        self,
        session: AsyncSession,
    ) -> dict[str, GateCapabilityProfileResponse]:
        if self._cached_gates is not None:
            return self._cached_gates
        rows = (await session.scalars(select(GateCapabilityProfile))).all()
        profiles = {gid: _default_gate_profile_response(gid) for gid in STATION_GATES}
        for row in rows:
            profiles[row.gate_id] = self._to_gate_profile_response(row)
        self._gates_persisted = len(rows) > 0
        self._cached_gates = profiles
        return profiles

    async def _load_rules_locked(
        self,
        session: AsyncSession,
    ) -> list[CustomAccessRuleResponse]:
        if self._cached_rules is not None:
            return self._cached_rules
        stmt = select(CustomAccessRule).order_by(
            CustomAccessRule.priority.asc(),
            CustomAccessRule.rule_code.asc(),
        )
        rows = (await session.scalars(stmt)).all()
        responses = [self._to_custom_rule_response(r) for r in rows]
        self._cached_rules = responses
        return responses

    async def _load_role_grants_locked(
        self,
        session: AsyncSession,
    ) -> dict[tuple[SystemRole, RoleCapabilityKey], RoleCapabilityGrantResponse]:
        if self._cached_role_grants is not None:
            return self._cached_role_grants
        rows = (await session.scalars(select(RoleCapabilityGrant))).all()
        grants = {
            (role, key): _default_role_grant_response(role, key)
            for role in SystemRole
            for key in RoleCapabilityKey
        }
        for row in rows:
            grants[(row.role, row.capability_key)] = self._to_role_grant_response(row)
        self._roles_persisted = len(rows) > 0
        self._cached_role_grants = grants
        return grants

    @staticmethod
    def _to_policy_version_response(
        row: StationPolicyVersion,
    ) -> StationPolicyVersionResponse:
        stamp = (
            ApproverStampRecord.model_validate(row.approver_stamp_json)
            if row.approver_stamp_json
            else None
        )
        return StationPolicyVersionResponse(
            version_no=row.version_no,
            policy_id=row.policy_id,
            is_active=row.is_active,
            change_summary=row.change_summary,
            policy_payload=StationPolicyPayload.model_validate(row.policy_payload),
            created_by_service_no=row.created_by_service_no,
            approver_stamp=stamp,
            created_at=_ensure_utc(row.created_at),
        )

    @staticmethod
    def _to_gate_profile_response(
        row: GateCapabilityProfile,
    ) -> GateCapabilityProfileResponse:
        stamp = (
            ApproverStampRecord.model_validate(row.approver_stamp_json)
            if row.approver_stamp_json
            else None
        )
        return GateCapabilityProfileResponse(
            gate_id=row.gate_id,
            posture_level=row.posture_level,
            biometric_face_enabled=row.biometric_face_enabled,
            biometric_finger_enabled=row.biometric_finger_enabled,
            rfid_card_enabled=row.rfid_card_enabled,
            anpr_enforcement_enabled=row.anpr_enforcement_enabled,
            block_yellow_vehicles=row.block_yellow_vehicles,
            tv_wall_broadcast_enabled=row.tv_wall_broadcast_enabled,
            time_window_check_enabled=row.time_window_check_enabled,
            random_ba_check_pct=row.random_ba_check_pct,
            degraded_reason=row.degraded_reason,
            auto_restore_at=(
                _ensure_utc(row.auto_restore_at) if row.auto_restore_at is not None else None
            ),
            is_auto_restored=False,
            updated_by_service_no=row.updated_by_service_no,
            approver_stamp=stamp,
            updated_at=_ensure_utc(row.updated_at),
        )

    @staticmethod
    def _to_custom_rule_response(row: CustomAccessRule) -> CustomAccessRuleResponse:
        stamp = ApproverStampRecord.model_validate(row.approver_stamp_json)
        return CustomAccessRuleResponse(
            id=row.id,
            rule_code=row.rule_code,
            display_name=row.display_name,
            priority=row.priority,
            is_enabled=row.is_enabled,
            target_scope=row.target_scope,
            conditions=RuleConditionSpec.model_validate(row.conditions_json),
            effect_kind=row.effect_kind,
            effect_value_int=row.effect_value_int,
            rule_message=row.rule_message,
            valid_from=_ensure_utc(row.valid_from) if row.valid_from is not None else None,
            valid_until=_ensure_utc(row.valid_until) if row.valid_until is not None else None,
            created_by_service_no=row.created_by_service_no,
            approver_stamp=stamp,
            updated_at=_ensure_utc(row.updated_at),
        )

    @staticmethod
    def _to_role_grant_response(row: RoleCapabilityGrant) -> RoleCapabilityGrantResponse:
        return RoleCapabilityGrantResponse(
            role=row.role,
            capability_key=row.capability_key,
            is_allowed=row.is_allowed,
            requires_approver_ticket=row.requires_approver_ticket,
            updated_by_service_no=row.updated_by_service_no,
            updated_at=_ensure_utc(row.updated_at),
        )


def _time_in_ist_window(*, current_t: time, start_t: time, end_t: time) -> bool:
    if start_t <= end_t:
        return start_t <= current_t <= end_t
    return current_t >= start_t or current_t <= end_t

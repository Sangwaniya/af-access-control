"""Immutable domain contract models, API DTOs, and bidirectional gate physics helpers."""

import ipaddress
import re
from datetime import datetime, time
from typing import Any, ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from shared_contracts.enums import (
    DeviceDockState,
    DeviceOperationalMode,
    LaneType,
    PresenceState,
    PunchDecision,
    SystemRole,
    VerificationMethod,
)

_SERIAL_RE = re.compile(r"^[A-Z0-9]+(?:[-_][A-Z0-9]+)*$")
_MAC_RE = re.compile(
    r"^([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})[:-]"
    r"([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})$"
)
_ALLOWED_APPROVER_BIOMETRICS = frozenset({VerificationMethod.FACE, VerificationMethod.FINGERPRINT})

APPROVER_ACTION_PASS = "PASS_APPROVAL"  # noqa: S105
APPROVER_ACTION_DEVICE_MODE = "DEVICE_MODE_CHANGE"
APPROVER_ACTION_ACCESS_WINDOW = "ACCESS_WINDOW_MUTATION"


def _normalize_serial(value: str) -> str:
    """Normalize and validate an immutable terminal serial number."""
    normalized = value.strip().upper()
    if not normalized or not _SERIAL_RE.fullmatch(normalized):
        raise ValueError(
            "serial_number must be non-empty uppercase alphanumeric with optional '-' or '_'"
        )
    return normalized


def _normalize_required_text(value: str, field_label: str) -> str:
    """Strip whitespace and enforce non-empty text."""
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_label} must not be blank")
    return stripped


def _normalize_optional_text(value: str | None, field_label: str) -> str | None:
    """Normalize optional text fields while rejecting whitespace-only values."""
    if value is None:
        return None
    return _normalize_required_text(value, field_label)


def _normalize_mac_address(value: str | None) -> str | None:
    """Validate and normalize MAC addresses to uppercase colon-separated form."""
    if value is None:
        return None
    match = _MAC_RE.fullmatch(value.strip())
    if match is None:
        raise ValueError("mac_address must match AA:BB:CC:DD:EE:FF or AA-BB-CC-DD-EE-FF")
    return ":".join(part.upper() for part in match.groups())


def _normalize_ip_address(value: str | None) -> str | None:
    """Validate and normalize IPv4/IPv6 addresses."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        raise ValueError("last_known_ip must not be blank")
    return str(ipaddress.ip_address(stripped))


def _validate_weekday_set(value: frozenset[int]) -> frozenset[int]:
    """Validate weekday set entries are integers in 0..6 (Mon..Sun)."""
    if not value:
        raise ValueError("allowed_weekdays must contain at least one weekday (0..6)")
    if any(day < 0 or day > 6 for day in value):
        raise ValueError("allowed_weekdays entries must be integers in range 0..6")
    return value


def _validate_gate_id_set(value: frozenset[str]) -> frozenset[str]:
    """Validate and normalize non-empty gate identifier set."""
    normalized = frozenset(_normalize_required_text(gate, "gate_id") for gate in value)
    if not normalized:
        raise ValueError("allowed_gate_ids must contain at least one gate_id")
    return normalized


class _ImmutableContract(BaseModel):
    """Base contract model enforcing strict fields and immutability."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", frozen=True)


class _ResponseContract(BaseModel):
    """Base API response DTO supporting SQLAlchemy ORM attribute extraction."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid",
        frozen=True,
        from_attributes=True,
    )


class DeviceRegistrySpec(_ImmutableContract):
    """Canonical hardware terminal registration contract."""

    serial_number: str
    mac_address: str | None = None
    display_name: str
    gate_id: str
    lane_type: LaneType
    operational_mode: DeviceOperationalMode = DeviceOperationalMode.BIDIRECTIONAL_GATE
    duplicate_cooldown_sec: int = Field(default=60, ge=10, le=3600)

    @field_validator("serial_number")
    @classmethod
    def _validate_serial_number(cls, value: str) -> str:
        return _normalize_serial(value)

    @field_validator("mac_address")
    @classmethod
    def _validate_mac_address(cls, value: str | None) -> str | None:
        return _normalize_mac_address(value)

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str) -> str:
        return _normalize_required_text(value, "display_name")

    @field_validator("gate_id")
    @classmethod
    def _validate_gate_id(cls, value: str) -> str:
        return _normalize_required_text(value, "gate_id")


class ApproverStampRecord(_ImmutableContract):
    """Biometric approval record captured from a CAN_APPROVE_PASS authorizer."""

    approver_identity_id: UUID
    approver_service_no: str
    approver_rank: str
    approver_full_name: str
    verify_method: VerificationMethod
    device_serial: str
    device_display_name: str
    approved_at: datetime

    @field_validator("approver_service_no")
    @classmethod
    def _validate_service_no(cls, value: str) -> str:
        return _normalize_required_text(value, "approver_service_no")

    @field_validator("approver_rank")
    @classmethod
    def _validate_rank(cls, value: str) -> str:
        return _normalize_required_text(value, "approver_rank")

    @field_validator("approver_full_name")
    @classmethod
    def _validate_full_name(cls, value: str) -> str:
        return _normalize_required_text(value, "approver_full_name")

    @field_validator("verify_method")
    @classmethod
    def _validate_biometric_only(cls, value: VerificationMethod) -> VerificationMethod:
        if value not in _ALLOWED_APPROVER_BIOMETRICS:
            raise ValueError(
                "Approver stamp requires live biometric FACE or FINGERPRINT; "
                f"{value.value} is forbidden"
            )
        return value

    @field_validator("device_serial")
    @classmethod
    def _validate_device_serial(cls, value: str) -> str:
        return _normalize_serial(value)

    @field_validator("device_display_name")
    @classmethod
    def _validate_device_display_name(cls, value: str) -> str:
        return _normalize_required_text(value, "device_display_name")


class ApprovalLineageSummary(_ImmutableContract):
    """Complete approval and renewal provenance displayed on user detail views."""

    created_approval: ApproverStampRecord
    last_renewal_approval: ApproverStampRecord | None = None
    sponsor_service_no: str | None = None
    sponsor_full_name: str | None = None

    @field_validator("sponsor_service_no")
    @classmethod
    def _validate_sponsor_service_no(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, "sponsor_service_no")

    @field_validator("sponsor_full_name")
    @classmethod
    def _validate_sponsor_full_name(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, "sponsor_full_name")


class GateTimeWindowSpec(_ImmutableContract):
    """Access matrix rule mapping IST time windows and weekdays to authorized gates."""

    window_code: str
    display_name: str
    start_time_ist: time
    end_time_ist: time
    allowed_weekdays: frozenset[int]
    allowed_gate_ids: frozenset[str]

    @field_validator("window_code")
    @classmethod
    def _validate_window_code(cls, value: str) -> str:
        return _normalize_required_text(value, "window_code")

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str) -> str:
        return _normalize_required_text(value, "display_name")

    @field_validator("allowed_weekdays")
    @classmethod
    def _validate_weekdays(cls, value: frozenset[int]) -> frozenset[int]:
        return _validate_weekday_set(value)

    @field_validator("allowed_gate_ids")
    @classmethod
    def _validate_gate_ids(cls, value: frozenset[str]) -> frozenset[str]:
        return _validate_gate_id_set(value)


class OperatorLoginRequest(_ImmutableContract):
    """Credentials payload for operator login."""

    service_no: str
    password: str = Field(min_length=1)

    @field_validator("service_no")
    @classmethod
    def _validate_service_no(cls, value: str) -> str:
        return _normalize_required_text(value, "service_no")


class OperatorPublicView(_ResponseContract):
    """Sanitized operator identity exposed in auth responses."""

    id: UUID
    service_no: str
    rank: str
    full_name: str
    role: SystemRole
    can_approve_passes: bool
    is_active: bool


class OperatorLoginResponse(_ImmutableContract):
    """Bearer session token response returned after Argon2id login."""

    access_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_at: datetime
    operator: OperatorPublicView


class ApproverTicketRequest(_ImmutableContract):
    """Request to mint a 60-second single-use biometric approver stamp ticket."""

    device_serial: str
    verify_method: VerificationMethod
    action: str = APPROVER_ACTION_PASS
    approver_service_no: str | None = None

    @field_validator("device_serial")
    @classmethod
    def _validate_device_serial(cls, value: str) -> str:
        return _normalize_serial(value)

    @field_validator("action")
    @classmethod
    def _validate_action(cls, value: str) -> str:
        return _normalize_required_text(value, "action")

    @field_validator("approver_service_no")
    @classmethod
    def _validate_approver_service_no(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, "approver_service_no")


class ApproverTicketResponse(_ImmutableContract):
    """Minted single-use biometric approver ticket and stamp preview."""

    ticket: str
    expires_at: datetime
    ttl_sec: int
    action: str
    approver_stamp: ApproverStampRecord


class DeviceCreateRequest(DeviceRegistrySpec):
    """Device registration DTO supporting optional initial Gumti dock/IP metadata."""

    dock_state: DeviceDockState = DeviceDockState.OUTDOOR_MOUNTED
    last_known_ip: str | None = None

    @field_validator("last_known_ip")
    @classmethod
    def _validate_last_known_ip(cls, value: str | None) -> str | None:
        return _normalize_ip_address(value)


class DeviceUpdateRequest(_ImmutableContract):
    """Server-side device rename, mode change, or Gumti network update payload."""

    display_name: str | None = None
    gate_id: str | None = None
    lane_type: LaneType | None = None
    operational_mode: DeviceOperationalMode | None = None
    dock_state: DeviceDockState | None = None
    duplicate_cooldown_sec: int | None = Field(default=None, ge=10, le=3600)
    mac_address: str | None = None
    last_known_ip: str | None = None
    is_enabled: bool | None = None

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, "display_name")

    @field_validator("gate_id")
    @classmethod
    def _validate_gate_id(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, "gate_id")

    @field_validator("mac_address")
    @classmethod
    def _validate_mac_address(cls, value: str | None) -> str | None:
        return _normalize_mac_address(value)

    @field_validator("last_known_ip")
    @classmethod
    def _validate_last_known_ip(cls, value: str | None) -> str | None:
        return _normalize_ip_address(value)


class DeviceResponse(_ResponseContract):
    """Registered terminal representation returned by device endpoints."""

    id: UUID
    serial_number: str
    mac_address: str | None
    display_name: str
    gate_id: str
    lane_type: LaneType
    operational_mode: DeviceOperationalMode
    dock_state: DeviceDockState
    duplicate_cooldown_sec: int
    last_known_ip: str | None
    last_seen_at: datetime | None
    attlog_stamp: str
    operlog_stamp: str
    is_enabled: bool
    created_at: datetime
    updated_at: datetime


class GateAccessWindowCreateRequest(GateTimeWindowSpec):
    """Create payload for a Gate x Time-Window rule bound to an eSSL slot (1..50)."""

    adms_timezone_id: int = Field(ge=1, le=50)


class GateAccessWindowUpdateRequest(_ImmutableContract):
    """Partial update payload for an existing Gate x Time-Window rule."""

    adms_timezone_id: int | None = Field(default=None, ge=1, le=50)
    display_name: str | None = None
    start_time_ist: time | None = None
    end_time_ist: time | None = None
    allowed_weekdays: frozenset[int] | None = None
    allowed_gate_ids: frozenset[str] | None = None
    is_active: bool | None = None

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, "display_name")

    @field_validator("allowed_weekdays")
    @classmethod
    def _validate_weekdays(cls, value: frozenset[int] | None) -> frozenset[int] | None:
        if value is None:
            return None
        return _validate_weekday_set(value)

    @field_validator("allowed_gate_ids")
    @classmethod
    def _validate_gate_ids(cls, value: frozenset[str] | None) -> frozenset[str] | None:
        if value is None:
            return None
        return _validate_gate_id_set(value)


class GateAccessWindowResponse(_ResponseContract):
    """Persisted Gate x Time-Window rule with compiled ADMS timezone command preview."""

    id: UUID
    window_code: str
    adms_timezone_id: int
    display_name: str
    start_time_ist: time
    end_time_ist: time
    allowed_weekdays: list[int]
    allowed_gate_ids: list[str]
    is_active: bool
    updated_by_service_no: str
    updated_at: datetime
    adms_command_preview: str


class AuditChainVerifyResponse(_ImmutableContract):
    """Integrity verification result across the forensic_audit_ledger hash chain."""

    valid: bool
    checked_count: int
    corrupted_seq_no: int | None = None
    latest_entry_hash: str | None = None


class GateTransactionResponse(_ResponseContract):
    """Read-only projection of a partitioned gate transaction record."""

    id: UUID
    event_time: datetime
    event_uid: str
    device_serial: str
    device_display_name: str
    gate_id: str
    device_pin: int
    identity_id: UUID | None
    service_no_snapshot: str | None
    full_name_snapshot: str | None
    category_snapshot: str | None
    verify_method: VerificationMethod
    decision: PunchDecision
    resulting_presence: PresenceState | None
    approver_lineage_snapshot: dict[str, Any] | None


def evaluate_bidirectional_direction(
    current_state: PresenceState,
    last_accepted_at: datetime | None,
    event_time: datetime,
    cooldown_sec: int = 60,
) -> tuple[PunchDecision, PresenceState]:
    """Apply universal bidirectional gate cooldown and IN/OUT toggle physics.

    Scans within ``[0, cooldown_sec)`` of the last accepted punch return
    ``DUPLICATE_IGNORED`` while preserving ``current_state``. Scans outside that
    window toggle ``OUTSIDE <-> INSIDE``.
    """
    if cooldown_sec < 0:
        raise ValueError("cooldown_sec must be non-negative")

    if last_accepted_at is not None:
        if (last_accepted_at.tzinfo is None) != (event_time.tzinfo is None):
            raise ValueError("last_accepted_at and event_time must share timezone awareness")
        elapsed_sec = (event_time - last_accepted_at).total_seconds()
        if 0 <= elapsed_sec < cooldown_sec:
            return (PunchDecision.DUPLICATE_IGNORED, current_state)

    if current_state is PresenceState.OUTSIDE:
        return (PunchDecision.ACCEPTED_IN, PresenceState.INSIDE)
    return (PunchDecision.ACCEPTED_OUT, PresenceState.OUTSIDE)

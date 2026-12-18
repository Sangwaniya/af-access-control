"""Immutable domain contract models, API DTOs, and bidirectional gate physics helpers."""

import base64
import binascii
import ipaddress
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, ClassVar, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from shared_contracts.enums import (
    MODULE_ALLOWED_CATEGORIES,
    AlertSeverity,
    AlertStatus,
    BackupSnapshotStatus,
    BiometricCredentialKind,
    BreathalyzerResult,
    ComplianceAlertTier,
    CustomFieldType,
    DeviceDockState,
    DeviceOperationalMode,
    EdgeHardwareDeviceState,
    EdgeHardwareEventKind,
    EdgeOperatingMode,
    EdgeOutboxEventKind,
    EdgeSyncAction,
    EnrollmentModule,
    FormFieldInputType,
    FormFieldSource,
    FormTargetScope,
    GatePostureLevel,
    HaNodeRole,
    IdentityStatus,
    LaneType,
    LateExitActionMode,
    ManualCheckoutSubjectKind,
    PlateFormat,
    PoliceVerificationStatus,
    PresenceState,
    PunchDecision,
    ReleaseRolloutStatus,
    ResidencyType,
    RfidCardColorBatch,
    RfidCardStatus,
    RoleCapabilityKey,
    RuleEffectKind,
    RuleTargetScope,
    SecurityZone,
    SponsorType,
    StationCategory,
    SystemRole,
    UniversalSearchCategory,
    VehicleCategory,
    VehicleDocKind,
    VehicleStatus,
    VerificationMethod,
    VisitorPassStatus,
    WallEventKind,
    WatchdogAlertKind,
    WorkstationRole,
)

_SERIAL_RE = re.compile(r"^[A-Z0-9]+(?:[-_][A-Z0-9]+)*$")
_MAC_RE = re.compile(
    r"^([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})[:-]"
    r"([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})[:-]([0-9A-Fa-f]{2})$"
)
_ALLOWED_APPROVER_BIOMETRICS = frozenset({VerificationMethod.FACE, VerificationMethod.FINGERPRINT})
_MAX_VALIDITY_SPAN_DAYS = 1827
_MAX_BIOMETRIC_PAYLOAD_BYTES = 900_000
_ALLOWED_VISITOR_SUBZONES = frozenset({"COE", "COM", "V2M", "HT"})
_IST_ZONE = ZoneInfo("Asia/Kolkata")
_SENSITIVE_KEY_TOKENS = frozenset({"aadhaar", "aadhar", "uidai", "rrn", "mynumber"})
_SENSITIVE_KEY_SUBSTRINGS = ("aadhaar", "aadhar", "uidai", "mynumber")
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_KEY_SPLIT_RE = re.compile(r"[^a-z0-9]+")
_AADHAAR_DIGITS_RE = re.compile(
    r"(?<![A-Za-z0-9+\-])(?:\d{4}(?:[ -]\d{4}){2}|\d{12})(?![A-Za-z0-9-])"
)
_TAGGED_FORBIDDEN_ID_RE = re.compile(
    r"(?:aadhaar|aadhar|uidai|rrn|my[-_ ]?number)\s*[:=\-]?\s*\d{4,}",
    re.IGNORECASE,
)

APPROVER_ACTION_PASS = "PASS_APPROVAL"  # noqa: S105
APPROVER_ACTION_DEVICE_MODE = "DEVICE_MODE_CHANGE"
APPROVER_ACTION_ACCESS_WINDOW = "ACCESS_WINDOW_MUTATION"
APPROVER_ACTION_POLICY_GOVERNANCE = "POLICY_GOVERNANCE_MUTATION"
APPROVER_ACTION_SYSTEM_UPGRADE = "SYSTEM_UPGRADE"
_CUSTOM_FIELD_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_RULE_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,63}$")
_SPONSOR_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,63}$")
DEFAULT_INDIAN_MILITARY_PLATE_REGEX = (
    r"^(?:(?:↑|\^|BA)\d{2}[A-Z]\d{4,7}[A-Z]"
    r"|\d{2}BH\d{4}[A-Z]{1,2}|[A-Z]{2}\d{1,2}[A-Z]{0,3}\d{1,4})$"
)


def normalize_sponsor_code(value: Any) -> str:
    """Validate and normalize a Sponsor Classification code from DB catalog or enum."""
    raw = value.value if isinstance(value, SponsorType) else str(value)
    cleaned = re.sub(r"[^A-Z0-9_-]+", "_", raw.strip().upper()).strip("_-")
    if not cleaned or _SPONSOR_CODE_RE.fullmatch(cleaned) is None:
        raise ValueError("sponsor_type must be 2..64 uppercase A-Z, 0-9, '-', or '_' characters")
    return _assert_dpdp_safe_str(cleaned, "sponsor_type")


DEFAULT_MAX_VALIDITY_DAYS_BY_CATEGORY: dict[str, int] = {
    StationCategory.IAF_SERVING.value: 1827,
    StationCategory.DEFENCE_CIVILIAN.value: 1827,
    StationCategory.ALLIED_FORCE_DRDO.value: 1827,
    StationCategory.DSC_PERSONNEL.value: 1827,
    StationCategory.FAMILY_DEPENDENT.value: 1827,
    StationCategory.DOMESTIC_SERVANT.value: 730,
    StationCategory.DOMESTIC_SERVANT_FAMILY_GUEST.value: 730,
    StationCategory.QUARTER_GUEST.value: 730,
    StationCategory.MES_WORKER.value: 730,
    StationCategory.PARTNER_AGENCY.value: 730,
    StationCategory.COMMERCIAL_SHOP_MESS.value: 730,
    StationCategory.SERVICE_VISITOR.value: 1,
    StationCategory.SCHOOL_GUARDIAN_STUDENT.value: 730,
    StationCategory.EX_SERVICEMAN.value: 1827,
}


def _is_forbidden_dpdp_key(key: str) -> bool:
    snake = _CAMEL_BOUNDARY_RE.sub(r"\1_\2", key).lower()
    if any(sub in snake for sub in _SENSITIVE_KEY_SUBSTRINGS):
        return True
    tokens = [tok for tok in _KEY_SPLIT_RE.split(snake) if tok]
    if any(tok in _SENSITIVE_KEY_TOKENS for tok in tokens):
        return True
    return any(
        tokens[idx] == "my" and tokens[idx + 1] == "number" for idx in range(len(tokens) - 1)
    )


def _assert_dpdp_safe_str(value: str, field_label: str) -> str:
    if _AADHAAR_DIGITS_RE.search(value) or _TAGGED_FORBIDDEN_ID_RE.search(value):
        raise ValueError(f"{field_label} violates DPDP-23: national ID digits are forbidden")
    return value


def _assert_dpdp_safe_value(value: Any, field_label: str) -> Any:
    if isinstance(value, str):
        return _assert_dpdp_safe_str(value, field_label)
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_forbidden_dpdp_key(key_str):
                raise ValueError(
                    f"{field_label}.{key_str} violates DPDP-23: forbidden national ID key"
                )
            sanitized[key_str] = _assert_dpdp_safe_value(v, f"{field_label}.{key_str}")
        return sanitized
    if isinstance(value, list):
        return [
            _assert_dpdp_safe_value(item, f"{field_label}[{idx}]") for idx, item in enumerate(value)
        ]
    return value


def _validate_validity_dates(valid_from: date, valid_until: date, *, max_span_days: int) -> None:
    if valid_until < valid_from:
        raise ValueError("valid_until must be on or after valid_from")
    if (valid_until - valid_from).days > max_span_days:
        raise ValueError(f"Pass validity span cannot exceed {max_span_days} days (5 years)")


_TIME_24H_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$")


def normalize_time_24h(value: str | time | None, field_label: str) -> str | None:
    """Validate and normalize a strict 24-hour HH:MM string (00:00..23:59)."""
    if value is None:
        return None
    if isinstance(value, time):
        return f"{value.hour:02d}:{value.minute:02d}"
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        match = _TIME_24H_RE.fullmatch(cleaned)
        if match is None:
            raise ValueError(
                f"{field_label} must be in 24-hour HH:MM format (00:00 to 23:59), got {value!r}"
            )
        return f"{match.group(1)}:{match.group(2)}"
    raise ValueError(f"{field_label} must be a 24-hour time string")


def parse_time_24h_to_time(value: str | time | None, *, default: time) -> time:
    """Parse normalized 24H time string or time object into datetime.time."""
    if value is None:
        return default
    if isinstance(value, time):
        return time(value.hour, value.minute)
    norm = normalize_time_24h(value, "time")
    if norm is None:
        return default
    hour_str, min_str = norm.split(":", 1)
    return time(int(hour_str), int(min_str))


def _validate_validity_window_24h(
    valid_from: date,
    valid_until: date,
    *,
    valid_from_time: str = "00:00",
    valid_until_time: str = "23:59",
    max_span_days: int,
) -> None:
    _validate_validity_dates(valid_from, valid_until, max_span_days=max_span_days)
    if valid_from == valid_until and valid_until_time < valid_from_time:
        raise ValueError(
            "valid_until_time must be on or after valid_from_time when dates are equal"
        )


def resolve_default_vehicle_permit_until(
    *,
    permit_valid_from: date,
    rc_expiry: date | None,
    dl_expiry: date | None,
    insurance_expiry: date | None,
    puc_expiry: date | None,
    exempt_documents: Sequence[Any] | None = None,
) -> date:
    """Return earliest non-exempt certificate expiry date, or +365 days if none supplied."""
    exempt_set = {
        item.value if hasattr(item, "value") else str(item) for item in (exempt_documents or ())
    }
    candidates: list[date] = []
    if rc_expiry is not None:
        candidates.append(rc_expiry)
    if dl_expiry is not None:
        candidates.append(dl_expiry)
    if insurance_expiry is not None and VehicleDocKind.INSURANCE.value not in exempt_set:
        candidates.append(insurance_expiry)
    if puc_expiry is not None and VehicleDocKind.PUC.value not in exempt_set:
        candidates.append(puc_expiry)
    if candidates:
        return min(candidates)
    return permit_valid_from + timedelta(days=365)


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


_RESIDENCY_SLUG_RE = re.compile(r"[^A-Z0-9_]+")
_AADHAAR_TYPE_HINT_RE = re.compile(r"aadhaar|aadhar|uidai", re.IGNORECASE)


def normalize_residency_type(value: Any, *, field_label: str = "residency_type") -> str:
    """Normalize built-in ResidencyType enums or custom SUPER_ADMIN residency codes."""
    raw = value.value if hasattr(value, "value") else str(value)
    cleaned = _RESIDENCY_SLUG_RE.sub("_", raw.strip().upper()).strip("_")
    if len(cleaned) < 2 or len(cleaned) > 64:
        raise ValueError(f"{field_label} must be 2..64 characters of A-Z, 0-9, or '_'")
    return _assert_dpdp_safe_str(cleaned, field_label)


def mask_id_card_number(raw_value: str | None, *, gov_id_type: str | None = None) -> str | None:
    """Mask 12-digit / Aadhaar numbers to last-4 digits while preserving full non-Aadhaar IDs."""
    if raw_value is None:
        return None
    stripped = raw_value.strip()
    if not stripped:
        return None
    is_aadhaar_type = bool(gov_id_type and _AADHAAR_TYPE_HINT_RE.search(gov_id_type))
    digits_only = re.sub(r"\D", "", stripped)
    if _AADHAAR_DIGITS_RE.search(stripped) or len(digits_only) == 12 or is_aadhaar_type:
        if len(digits_only) >= 4:
            return f"XXXX-XXXX-{digits_only[-4:]}"
    if _TAGGED_FORBIDDEN_ID_RE.search(stripped):
        if len(digits_only) >= 4:
            return f"XXXX-XXXX-{digits_only[-4:]}"
    return _assert_dpdp_safe_str(stripped, "id_card_number_masked")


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
        normalized = _normalize_required_text(value, "gate_id").upper()
        if normalized == "QRT_HANDHELD":
            raise ValueError(
                "QRT Roaming Handhelds must be assigned to an actual station gate "
                "(e.g. G1_TRICHY..G7_TARANG), not QRT_HANDHELD"
            )
        return normalized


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


class SponsorSummaryView(_ImmutableContract):
    """Active or historical sponsor link view surfaced in identity detail responses."""

    link_id: UUID
    sponsor_identity_id: UUID
    sponsor_display_pass_code: str
    sponsor_service_or_emp_no: str | None = None
    sponsor_full_name: str
    sponsor_rank_or_title: str | None = None
    sponsor_type: str
    relationship_label: str
    quarter_no: str | None = None
    is_primary_sponsor: bool
    is_active: bool
    linked_at: datetime


class ApprovalLineageSummary(_ImmutableContract):
    """Complete approval and renewal provenance displayed on user detail views."""

    created_approval: ApproverStampRecord
    last_renewal_approval: ApproverStampRecord | None = None
    sponsor_service_no: str | None = None
    sponsor_full_name: str | None = None
    active_sponsors: list[SponsorSummaryView] = Field(default_factory=list)
    linked_dependents: list[SponsorSummaryView] = Field(default_factory=list)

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
    device_pin: int | None = None
    is_active: bool


class OperatorLoginResponse(_ImmutableContract):
    """Bearer session token response returned after Argon2id login."""

    access_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_at: datetime
    operator: OperatorPublicView


class OperatorMeResponse(_ImmutableContract):
    """Authenticated operator profile hydrated with live PolicyGovernance capabilities."""

    operator_id: UUID
    service_no: str
    rank: str
    full_name: str
    role: SystemRole
    can_approve_passes: bool
    effective_capabilities: list[RoleCapabilityKey]


class KioskDisplayTokenRequest(_ImmutableContract):
    """Issue a gate-locked read-only WALL_KIOSK display credential for a 55-inch TV."""

    gate_id: str
    ttl_days: int = Field(default=30, ge=1, le=365)
    workstation_label: str = Field(min_length=2, max_length=120)

    @field_validator("gate_id")
    @classmethod
    def _validate_gate_id(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "gate_id").upper()
        return _assert_dpdp_safe_str(normalized, "gate_id")

    @field_validator("workstation_label")
    @classmethod
    def _validate_workstation_label(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "workstation_label")
        if len(normalized) < 2:
            raise ValueError("workstation_label must be at least 2 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, "workstation_label")


class KioskDisplayTokenResponse(_ImmutableContract):
    """Scoped long-lived read-only WALL_KIOSK credential locked to a single gate."""

    kiosk_token: str
    token_kind: Literal["WALL_KIOSK"] = "WALL_KIOSK"  # noqa: S105
    gate_id: str
    workstation_label: str
    expires_at: datetime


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


class ApproverBiometricStatusResponse(_ImmutableContract):
    """Availability of enrolled Admin/Verifier biometrics vs bootstrap password fallback."""

    enrolled_officer_count: int = Field(ge=0)
    enrolled_service_nos: list[str]
    bootstrap_password_allowed: bool


class ApproverBootstrapPasswordRequest(_ImmutableContract):
    """Bootstrap Admin/Verifier ID+Password approval request before any FRT bio is enrolled."""

    service_no: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    action: str = APPROVER_ACTION_PASS

    @field_validator("service_no")
    @classmethod
    def _validate_service_no(cls, value: str) -> str:
        return _normalize_required_text(value, "service_no")

    @field_validator("action")
    @classmethod
    def _validate_action(cls, value: str) -> str:
        return _normalize_required_text(value, "action")


class DeviceCreateRequest(_ImmutableContract):
    """Device registration DTO supporting serial and/or IP/MAC auto-binding."""

    serial_number: str | None = None
    mac_address: str | None = None
    display_name: str
    gate_id: str
    lane_type: LaneType
    operational_mode: DeviceOperationalMode = DeviceOperationalMode.BIDIRECTIONAL_GATE
    duplicate_cooldown_sec: int = Field(default=60, ge=10, le=3600)
    dock_state: DeviceDockState = DeviceDockState.OUTDOOR_MOUNTED
    last_known_ip: str | None = None

    @field_validator("serial_number")
    @classmethod
    def _validate_serial_number(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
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
        normalized = _normalize_required_text(value, "gate_id").upper()
        if normalized == "QRT_HANDHELD":
            raise ValueError(
                "QRT Roaming Handhelds must be assigned to an actual station gate "
                "(e.g. G1_TRICHY..G7_TARANG), not QRT_HANDHELD"
            )
        return normalized

    @field_validator("last_known_ip")
    @classmethod
    def _validate_last_known_ip(cls, value: str | None) -> str | None:
        return _normalize_ip_address(value)

    @model_validator(mode="after")
    def _validate_serial_or_mac_ip(self) -> "DeviceCreateRequest":
        if self.serial_number is None and self.mac_address is None and self.last_known_ip is None:
            raise ValueError(
                "Provide Hardware Serial Number, MAC Address, or Terminal LAN IP to register"
            )
        return self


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
        normalized = _normalize_optional_text(value, "gate_id")
        if normalized is None:
            return None
        upper = normalized.upper()
        if upper == "QRT_HANDHELD":
            raise ValueError(
                "QRT Roaming Handhelds must be assigned to an actual station gate "
                "(e.g. G1_TRICHY..G7_TARANG), not QRT_HANDHELD"
            )
        return upper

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
    sync_pending_gate_purge: bool = False
    sync_updated_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PendingAdmsDeviceResponse(_ResponseContract):
    """Quarantined unapproved ADMS terminal awaiting MASTER_ADMIN approval."""

    id: UUID
    serial_number: str
    mac_address: str | None = None
    last_known_ip: str | None = None
    first_seen_at: datetime
    last_seen_at: datetime
    seen_count: int
    rejected_reason: str


class DeviceIpProbeRequest(_ImmutableContract):
    """Probe a LAN IPv4 address via server ARP/neighbor cache to bind hardware MAC."""

    ip_address: str

    @field_validator("ip_address")
    @classmethod
    def _validate_ip(cls, value: str) -> str:
        normalized = _normalize_ip_address(value)
        if normalized is None:
            raise ValueError("ip_address must not be blank")
        return normalized


class DeviceIpProbeResponse(_ImmutableContract):
    """Result of probing a LAN IP for ARP MAC resolution and pending/existing serial match."""

    ip_address: str
    mac_address: str | None = None
    reachable: bool = False
    interface: str | None = None
    serial_number: str | None = None
    pending_approval: bool = False
    already_registered: bool = False
    detail: str


class DeviceApproveRequest(_ImmutableContract):
    """Approve a pending discovered FRT terminal and assign its role, gate, and IP/MAC."""

    display_name: str
    gate_id: str
    lane_type: LaneType = LaneType.PEDESTRIAN
    operational_mode: DeviceOperationalMode = DeviceOperationalMode.BIDIRECTIONAL_GATE
    dock_state: DeviceDockState = DeviceDockState.OUTDOOR_MOUNTED
    duplicate_cooldown_sec: int = Field(default=60, ge=10, le=3600)
    last_known_ip: str | None = None
    mac_address: str | None = None

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "display_name"),
            "display_name",
        )

    @field_validator("gate_id")
    @classmethod
    def _validate_gate_id(cls, value: str) -> str:
        normalized = _assert_dpdp_safe_str(
            _normalize_required_text(value, "gate_id").upper(),
            "gate_id",
        )
        if normalized == "QRT_HANDHELD":
            raise ValueError(
                "QRT Roaming Handhelds must be assigned to an actual station gate "
                "(e.g. G1_TRICHY..G7_TARANG), not QRT_HANDHELD"
            )
        return normalized

    @field_validator("last_known_ip")
    @classmethod
    def _validate_last_known_ip(cls, value: str | None) -> str | None:
        return _normalize_ip_address(value)

    @field_validator("mac_address")
    @classmethod
    def _validate_mac_address(cls, value: str | None) -> str | None:
        return _normalize_mac_address(value)


class DeviceDeleteResponse(_ImmutableContract):
    """Outcome of removing a registered or pending FRT terminal."""

    serial_number: str
    removed: bool
    superseded_commands: int = 0
    detail: str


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
    manual_action_by: str | None = None


class AuditLedgerEntryResponse(_ImmutableContract):
    """Decrypted administrative and security event row from forensic_audit_ledger."""

    id: UUID
    seq_no: int
    created_at: datetime
    actor_type: str
    actor_id: str | None = None
    action_type: str
    target_type: str
    target_id: str
    before_state: dict[str, Any] | None = None
    after_state: dict[str, Any] | None = None
    approver_stamp: dict[str, Any] | None = None
    entry_hash: str


class AuditLedgerPageResponse(_ImmutableContract):
    """Filtered paginated audit ledger response for MASTER_ADMIN."""

    items: list[AuditLedgerEntryResponse]
    total_count: int
    limit: int
    offset: int


class SponsorAssignmentInput(_ImmutableContract):
    """Sponsor linkage descriptor used for dependents, servants, and guests."""

    sponsor_identity_id: UUID
    sponsor_type: str
    relationship_label: str
    quarter_no: str | None = None
    is_primary_sponsor: bool = False

    @field_validator("sponsor_type", mode="before")
    @classmethod
    def _validate_sponsor_type_code(cls, value: Any) -> str:
        return normalize_sponsor_code(value)

    @field_validator("relationship_label")
    @classmethod
    def _validate_relationship_label(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "relationship_label"),
            "relationship_label",
        )

    @field_validator("quarter_no")
    @classmethod
    def _validate_quarter_no(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "quarter_no")
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, "quarter_no")


class GatePermissionInput(_ImmutableContract):
    """Per-gate and optional time-window access grant for an identity."""

    gate_id: str
    window_code: str | None = None
    is_allowed: bool = True

    @field_validator("gate_id")
    @classmethod
    def _validate_gate_id(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "gate_id").upper()
        if normalized in {"PASS_SECTION", "G1_PASS"}:
            raise ValueError(
                "Pass Section is an indoor desk inside G2 Main Gate and cannot be assigned "
                "as an entry gate; select G2_MAIN instead"
            )
        if normalized == "QRT_HANDHELD":
            raise ValueError(
                "QRT_HANDHELD is not a separate perimeter gate; assign permission to a gate "
                "G1_TRICHY..G7_TARANG and QRT handhelds for that gate will sync automatically"
            )
        return normalized

    @field_validator("window_code")
    @classmethod
    def _validate_window_code(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, "window_code")


class GatePermissionsUpdateRequest(_ImmutableContract):
    """Replace-semantics Gate x Time-Window permission matrix update."""

    permissions: list[GatePermissionInput]

    @model_validator(mode="after")
    def _validate_unique_gates(self) -> "GatePermissionsUpdateRequest":
        seen: set[str] = set()
        for item in self.permissions:
            if item.gate_id in seen:
                raise ValueError(f"Duplicate gate_id in gate permissions: {item.gate_id}")
            seen.add(item.gate_id)
        return self


class AttachedVehicleEnrollInput(_ImmutableContract):
    """Vehicle enrollment spec (.C1/.C2) embeddable directly in pass enrollment or standalone."""

    plate_number: str = Field(min_length=4, max_length=32)
    plate_format: PlateFormat | None = None
    vehicle_category: VehicleCategory
    make_model: str | None = None
    color: str | None = None
    station_permit_no: str | None = None
    rfid_tag_uid: str | None = None
    rc_number: str | None = None
    rc_expiry: date | None = None
    dl_number: str | None = None
    dl_holder_name: str | None = None
    dl_expiry: date | None = None
    insurance_policy_no: str | None = None
    insurance_provider: str | None = None
    insurance_expiry: date | None = None
    puc_number: str | None = None
    puc_expiry: date | None = None
    exempt_documents: list[VehicleDocKind] | None = None
    permit_valid_from: date
    permit_valid_from_time: str = "00:00"
    permit_valid_until: date | None = None
    permit_valid_until_time: str = "23:59"
    form_template_key: str | None = None
    custom_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("permit_valid_from_time", mode="before")
    @classmethod
    def _validate_permit_from_time(cls, value: Any) -> str:
        return normalize_time_24h(value, "permit_valid_from_time") or "00:00"

    @field_validator("permit_valid_until_time", mode="before")
    @classmethod
    def _validate_permit_until_time(cls, value: Any) -> str:
        return normalize_time_24h(value, "permit_valid_until_time") or "23:59"

    @field_validator("plate_number")
    @classmethod
    def _validate_req_vehicle_text(cls, value: str, info: Any) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, str(info.field_name)),
            str(info.field_name),
        )

    @field_validator(
        "make_model",
        "color",
        "station_permit_no",
        "rfid_tag_uid",
        "rc_number",
        "dl_number",
        "dl_holder_name",
        "insurance_policy_no",
        "insurance_provider",
        "puc_number",
    )
    @classmethod
    def _validate_opt_vehicle_text(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @field_validator("custom_metadata")
    @classmethod
    def _validate_vehicle_custom_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        checked = _assert_dpdp_safe_value(value, "custom_metadata")
        if not isinstance(checked, dict):  # pragma: no cover
            raise ValueError("custom_metadata must be a mapping")
        return checked

    @model_validator(mode="after")
    def _validate_vehicle_enrollment(self) -> "AttachedVehicleEnrollInput":
        if self.vehicle_category is VehicleCategory.MILITARY_SERVICE_VEHICLE:
            if self.exempt_documents is None:
                object.__setattr__(
                    self,
                    "exempt_documents",
                    [VehicleDocKind.PUC, VehicleDocKind.INSURANCE],
                )
            else:
                deduped = list(dict.fromkeys(self.exempt_documents))
                object.__setattr__(self, "exempt_documents", deduped)
        else:
            if self.exempt_documents:
                raise ValueError(
                    "Only MILITARY_SERVICE_VEHICLE registrations may exempt certificates"
                )
            object.__setattr__(self, "exempt_documents", [])

        resolved_until = self.permit_valid_until
        if resolved_until is None:
            resolved_until = resolve_default_vehicle_permit_until(
                permit_valid_from=self.permit_valid_from,
                rc_expiry=self.rc_expiry,
                dl_expiry=self.dl_expiry,
                insurance_expiry=self.insurance_expiry,
                puc_expiry=self.puc_expiry,
                exempt_documents=self.exempt_documents,
            )
            object.__setattr__(self, "permit_valid_until", resolved_until)

        _validate_validity_window_24h(
            self.permit_valid_from,
            resolved_until,
            valid_from_time=self.permit_valid_from_time,
            valid_until_time=self.permit_valid_until_time,
            max_span_days=_MAX_VALIDITY_SPAN_DAYS,
        )
        return self


class _BaseIdentityEnrollRequest(_ImmutableContract):
    """Shared enrollment attributes, DPDP-23 guardrails, and validity bounds."""

    full_name: str
    rank_or_title: str | None = None
    unit_or_org: str | None = None
    trade_or_branch: str | None = None
    residency_type: str = ResidencyType.OUTSIDE_CIVIL.value
    quarter_or_address: str | None = None
    phone: str | None = None
    rfid_card_no: str | None = None
    gov_id_verified_offline: bool = False
    gov_id_type: str | None = None
    father_name: str | None = None
    gender: str | None = None
    id_card_number_masked: str | None = None
    date_of_birth: date | None = None
    height_cm: int | None = Field(default=None, ge=40, le=260)
    eye_color: str | None = None
    hair_color: str | None = None
    visible_identification_mark: str | None = None
    work_type: str | None = None
    work_place: str | None = None
    purpose_or_place: str | None = None
    valid_from: date
    valid_from_time: str = "00:00"
    valid_until: date
    valid_until_time: str = "23:59"
    gate_permissions: list[GatePermissionInput] = Field(default_factory=list)
    attached_vehicles: list[AttachedVehicleEnrollInput] = Field(
        default_factory=list,
        max_length=5,
    )
    form_template_key: str | None = None
    custom_metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _mask_aadhaar_id_before_validation(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("id_card_number_masked") is not None:
            raw_id = str(data.get("id_card_number_masked"))
            gov_type = data.get("gov_id_type")
            copied = dict(data)
            copied["id_card_number_masked"] = mask_id_card_number(
                raw_id,
                gov_id_type=str(gov_type) if gov_type is not None else None,
            )
            return copied
        return data

    @field_validator("residency_type", mode="before")
    @classmethod
    def _validate_residency_type(cls, value: Any) -> str:
        return normalize_residency_type(value)

    @field_validator("valid_from_time", mode="before")
    @classmethod
    def _validate_from_time(cls, value: Any) -> str:
        return normalize_time_24h(value, "valid_from_time") or "00:00"

    @field_validator("valid_until_time", mode="before")
    @classmethod
    def _validate_until_time(cls, value: Any) -> str:
        return normalize_time_24h(value, "valid_until_time") or "23:59"

    @field_validator("full_name")
    @classmethod
    def _validate_full_name(cls, value: str) -> str:
        return _assert_dpdp_safe_str(_normalize_required_text(value, "full_name"), "full_name")

    @field_validator(
        "rank_or_title",
        "unit_or_org",
        "trade_or_branch",
        "quarter_or_address",
        "father_name",
        "gender",
        "eye_color",
        "hair_color",
        "visible_identification_mark",
        "work_type",
        "work_place",
        "purpose_or_place",
    )
    @classmethod
    def _validate_optional_safe_text(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @field_validator("phone", "rfid_card_no", "gov_id_type", "id_card_number_masked")
    @classmethod
    def _validate_optional_cred_text(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @field_validator("custom_metadata")
    @classmethod
    def _validate_custom_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        checked = _assert_dpdp_safe_value(value, "custom_metadata")
        if not isinstance(checked, dict):  # pragma: no cover - guarded by field annotation
            raise ValueError("custom_metadata must be a mapping")
        return checked

    @model_validator(mode="after")
    def _validate_common_invariants(self) -> "_BaseIdentityEnrollRequest":
        _validate_validity_window_24h(
            self.valid_from,
            self.valid_until,
            valid_from_time=self.valid_from_time,
            valid_until_time=self.valid_until_time,
            max_span_days=_MAX_VALIDITY_SPAN_DAYS,
        )
        seen_gates: set[str] = set()
        for perm in self.gate_permissions:
            if perm.gate_id in seen_gates:
                raise ValueError(f"Duplicate gate_id in gate_permissions: {perm.gate_id}")
            seen_gates.add(perm.gate_id)
        return self


def _check_module_category(module: EnrollmentModule, category: StationCategory) -> None:
    allowed = MODULE_ALLOWED_CATEGORIES[module]
    if category not in allowed:
        allowed_labels = ", ".join(sorted(item.value for item in allowed))
        raise ValueError(
            f"category {category.value} is invalid for module {module.value}; "
            f"expected one of: {allowed_labels}"
        )


class MasterPersonnelEnrollRequest(_BaseIdentityEnrollRequest):
    """Module 1: IAF Serving, Defence Civilian, Allied/DRDO, and DSC personnel."""

    enrollment_module: Literal[EnrollmentModule.MASTER_PERSONNEL] = (
        EnrollmentModule.MASTER_PERSONNEL
    )
    category: StationCategory
    service_or_emp_no: str
    residency_type: str = ResidencyType.INSIDE_QUARTER.value

    @field_validator("service_or_emp_no")
    @classmethod
    def _validate_service_no(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "service_or_emp_no").upper()
        return _assert_dpdp_safe_str(normalized, "service_or_emp_no")

    @model_validator(mode="after")
    def _validate_module_category(self) -> "MasterPersonnelEnrollRequest":
        _check_module_category(self.enrollment_module, self.category)
        return self


class DependentFamilyEnrollRequest(_BaseIdentityEnrollRequest):
    """Module 2: Sponsored family dependents (.F1, .F2) including govt-employed spouses."""

    enrollment_module: Literal[EnrollmentModule.DEPENDENT_FAMILY] = (
        EnrollmentModule.DEPENDENT_FAMILY
    )
    category: StationCategory = StationCategory.FAMILY_DEPENDENT
    sponsor_identity_id: UUID
    sponsor_type: str = SponsorType.AF_PERSONNEL.value
    relationship_label: str
    quarter_no: str | None = None
    service_or_emp_no: str | None = None
    is_govt_employee: bool = False
    residency_type: str = ResidencyType.INSIDE_QUARTER.value

    @field_validator("sponsor_type", mode="before")
    @classmethod
    def _validate_dep_sponsor_type(cls, value: Any) -> str:
        return normalize_sponsor_code(value)

    @field_validator("relationship_label")
    @classmethod
    def _validate_rel(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "relationship_label"),
            "relationship_label",
        )

    @field_validator("quarter_no", "service_or_emp_no")
    @classmethod
    def _validate_opt(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @model_validator(mode="after")
    def _validate_module_category(self) -> "DependentFamilyEnrollRequest":
        _check_module_category(self.enrollment_module, self.category)
        return self


class DomesticGuestEnrollRequest(_BaseIdentityEnrollRequest):
    """Module 3: Domestic staff (.S1), their family/guests, and quarter guests (.G1)."""

    enrollment_module: Literal[EnrollmentModule.DOMESTIC_AND_GUEST] = (
        EnrollmentModule.DOMESTIC_AND_GUEST
    )
    category: StationCategory
    sponsors: list[SponsorAssignmentInput] = Field(min_length=1)
    service_or_emp_no: str | None = None
    pv_status: PoliceVerificationStatus = PoliceVerificationStatus.NOT_REQUIRED
    pv_reference_no: str | None = None
    pv_reference_date: date | None = None
    pv_valid_until: date | None = None

    @field_validator("service_or_emp_no", "pv_reference_no")
    @classmethod
    def _validate_opt(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @model_validator(mode="after")
    def _validate_domestic_guest(self) -> "DomesticGuestEnrollRequest":
        _check_module_category(self.enrollment_module, self.category)
        sponsor_ids = [item.sponsor_identity_id for item in self.sponsors]
        if len(set(sponsor_ids)) != len(sponsor_ids):
            raise ValueError("Duplicate sponsor_identity_id entries are forbidden")
        primary_count = sum(1 for item in self.sponsors if item.is_primary_sponsor)
        if primary_count > 1:
            raise ValueError("At most one sponsor may be marked is_primary_sponsor=True")
        if (
            self.category
            in {
                StationCategory.QUARTER_GUEST,
                StationCategory.DOMESTIC_SERVANT_FAMILY_GUEST,
            }
            and len(self.sponsors) != 1
        ):
            raise ValueError(f"{self.category.value} requires exactly one sponsoring identity")
        return self


class ContractorInstitutionalEnrollRequest(_BaseIdentityEnrollRequest):
    """Module 4: 2-tier contractors, MES, partner agencies, service visitors, and shops/mess."""

    enrollment_module: Literal[EnrollmentModule.CONTRACTOR_INSTITUTIONAL] = (
        EnrollmentModule.CONTRACTOR_INSTITUTIONAL
    )
    category: StationCategory
    org_prefix: str | None = None
    service_or_emp_no: str | None = None
    parent_contractor_id: UUID | None = None
    sponsor_type: str = SponsorType.LABOUR_SUPERVISOR.value
    relationship_label: str = "CONTRACT_WORKER"
    is_org_anchor_only: bool = False
    pv_status: PoliceVerificationStatus = PoliceVerificationStatus.NOT_REQUIRED
    pv_reference_no: str | None = None
    pv_reference_date: date | None = None
    pv_valid_until: date | None = None

    @field_validator("sponsor_type", mode="before")
    @classmethod
    def _validate_con_sponsor_type(cls, value: Any) -> str:
        return normalize_sponsor_code(value)

    @field_validator("org_prefix", "service_or_emp_no", "pv_reference_no")
    @classmethod
    def _validate_opt_upper(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @field_validator("relationship_label")
    @classmethod
    def _validate_rel(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "relationship_label"),
            "relationship_label",
        )

    @model_validator(mode="after")
    def _validate_contractor_tree(self) -> "ContractorInstitutionalEnrollRequest":
        _check_module_category(self.enrollment_module, self.category)
        if self.is_org_anchor_only and self.parent_contractor_id is not None:
            raise ValueError(
                "is_org_anchor_only cannot be set when linking a worker to a parent_contractor_id"
            )
        return self


class SchoolVeteranEnrollRequest(_BaseIdentityEnrollRequest):
    """Module 5: Ex-Servicemen (ESM) and school students/guardians."""

    enrollment_module: Literal[EnrollmentModule.SCHOOL_AND_VETERAN] = (
        EnrollmentModule.SCHOOL_AND_VETERAN
    )
    category: StationCategory
    echs_or_ppo_no: str | None = None
    service_or_emp_no: str | None = None
    school_code: str | None = None
    student_roll: str | None = None
    dormant_student: bool = False
    student_identity_id: UUID | None = None
    relation_to_student: str | None = None
    student_class_section: str | None = None

    @field_validator(
        "echs_or_ppo_no",
        "service_or_emp_no",
        "school_code",
        "student_roll",
        "relation_to_student",
        "student_class_section",
    )
    @classmethod
    def _validate_opt_fields(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @model_validator(mode="after")
    def _validate_school_or_esm(self) -> "SchoolVeteranEnrollRequest":
        _check_module_category(self.enrollment_module, self.category)
        if self.category is StationCategory.EX_SERVICEMAN:
            if self.dormant_student:
                raise ValueError("dormant_student is only valid for SCHOOL_GUARDIAN_STUDENT")
            return self
        if self.dormant_student:
            if not (self.school_code and self.student_roll):
                raise ValueError("Dormant student enrollment requires school_code and student_roll")
        elif self.student_identity_id is None and not (self.school_code and self.student_roll):
            raise ValueError(
                "SCHOOL_GUARDIAN_STUDENT guardian requires student_identity_id or "
                "(school_code and student_roll)"
            )
        return self


IdentityEnrollRequest = Annotated[
    MasterPersonnelEnrollRequest
    | DependentFamilyEnrollRequest
    | DomesticGuestEnrollRequest
    | ContractorInstitutionalEnrollRequest
    | SchoolVeteranEnrollRequest,
    Field(discriminator="enrollment_module"),
]


class IdentityRenewRequest(_ImmutableContract):
    """Extend pass validity (and optional valid_from / PV / 24H times) under fresh approval."""

    valid_from: date | None = None
    valid_from_time: str | None = None
    valid_until: date
    valid_until_time: str | None = None
    pv_status: PoliceVerificationStatus | None = None
    pv_reference_no: str | None = None
    pv_reference_date: date | None = None
    pv_valid_until: date | None = None

    @field_validator("valid_from_time", "valid_until_time", mode="before")
    @classmethod
    def _validate_renew_times(cls, value: Any, info: Any) -> str | None:
        return normalize_time_24h(value, str(info.field_name))

    @field_validator("pv_reference_no")
    @classmethod
    def _validate_pv_ref(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "pv_reference_no")
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, "pv_reference_no")


class AddSponsorRequest(_ImmutableContract):
    """Attach an additional active quarter sponsor to an existing domestic servant."""

    sponsor_identity_id: UUID
    sponsor_type: str
    relationship_label: str = "DOMESTIC_HELPER"
    quarter_no: str | None = None
    is_primary_sponsor: bool = False

    @field_validator("sponsor_type", mode="before")
    @classmethod
    def _validate_add_sponsor_type(cls, value: Any) -> str:
        return normalize_sponsor_code(value)

    @field_validator("relationship_label")
    @classmethod
    def _validate_rel(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "relationship_label"),
            "relationship_label",
        )

    @field_validator("quarter_no")
    @classmethod
    def _validate_quarter(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "quarter_no")
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, "quarter_no")


class IdentityUpdateRequest(_ImmutableContract):
    """Edit demographic, PV, or validity fields while keeping UUID/PIN/pass code immutable."""

    full_name: str | None = None
    rank_or_title: str | None = None
    unit_or_org: str | None = None
    trade_or_branch: str | None = None
    service_or_emp_no: str | None = None
    residency_type: str | None = None
    quarter_or_address: str | None = None
    phone: str | None = None
    rfid_card_no: str | None = None
    is_govt_employee: bool | None = None
    gov_id_verified_offline: bool | None = None
    gov_id_type: str | None = None
    father_name: str | None = None
    gender: str | None = None
    id_card_number_masked: str | None = None
    date_of_birth: date | None = None
    height_cm: int | None = Field(default=None, ge=40, le=260)
    eye_color: str | None = None
    hair_color: str | None = None
    visible_identification_mark: str | None = None
    work_type: str | None = None
    work_place: str | None = None
    purpose_or_place: str | None = None
    pv_status: PoliceVerificationStatus | None = None
    pv_reference_no: str | None = None
    pv_reference_date: date | None = None
    pv_valid_until: date | None = None
    valid_from: date | None = None
    valid_from_time: str | None = None
    valid_until: date | None = None
    valid_until_time: str | None = None
    custom_metadata: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def _mask_aadhaar_id_before_validation(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("id_card_number_masked") is not None:
            raw_id = str(data.get("id_card_number_masked"))
            gov_type = data.get("gov_id_type")
            copied = dict(data)
            copied["id_card_number_masked"] = mask_id_card_number(
                raw_id,
                gov_id_type=str(gov_type) if gov_type is not None else None,
            )
            return copied
        return data

    @field_validator("residency_type", mode="before")
    @classmethod
    def _validate_residency_type_opt(cls, value: Any) -> str | None:
        if value is None:
            return None
        return normalize_residency_type(value)

    @field_validator("valid_from_time", "valid_until_time", mode="before")
    @classmethod
    def _validate_update_times(cls, value: Any, info: Any) -> str | None:
        return normalize_time_24h(value, str(info.field_name))

    @field_validator(
        "full_name",
        "rank_or_title",
        "unit_or_org",
        "trade_or_branch",
        "service_or_emp_no",
        "quarter_or_address",
        "phone",
        "rfid_card_no",
        "gov_id_type",
        "father_name",
        "gender",
        "id_card_number_masked",
        "eye_color",
        "hair_color",
        "visible_identification_mark",
        "work_type",
        "work_place",
        "purpose_or_place",
        "pv_reference_no",
    )
    @classmethod
    def _validate_text_fields(cls, value: str | None, info: Any) -> str | None:
        if value is None:
            return None
        field_name = str(info.field_name)
        if field_name == "full_name":
            return _assert_dpdp_safe_str(_normalize_required_text(value, field_name), field_name)
        stripped = value.strip()
        if not stripped:
            return None
        return _assert_dpdp_safe_str(stripped, field_name)

    @field_validator("custom_metadata")
    @classmethod
    def _validate_custom_metadata(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        sanitized = _assert_dpdp_safe_value(value, "custom_metadata")
        if not isinstance(sanitized, dict):
            raise ValueError("custom_metadata must be a JSON object")
        return sanitized

    @model_validator(mode="after")
    def _validate_partial_dates(self) -> "IdentityUpdateRequest":
        if self.valid_from is not None and self.valid_until is not None:
            _validate_validity_window_24h(
                self.valid_from,
                self.valid_until,
                valid_from_time=self.valid_from_time or "00:00",
                valid_until_time=self.valid_until_time or "23:59",
                max_span_days=_MAX_VALIDITY_SPAN_DAYS,
            )
        return self


class LinkSpouseRequest(_ImmutableContract):
    """Create a symmetric bidirectional spouse link between two active station identities."""

    spouse_identity_id: UUID
    quarter_no: str | None = None
    relationship_label: str = "GOVERNMENT_SPOUSE"

    @field_validator("relationship_label")
    @classmethod
    def _validate_rel(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "relationship_label"),
            "relationship_label",
        )

    @field_validator("quarter_no")
    @classmethod
    def _validate_quarter(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "quarter_no")
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, "quarter_no")


class SchoolGuardianInput(_ImmutableContract):
    """Active school parent/guardian enrolled concurrently with a dormant student."""

    full_name: str
    relation_to_student: Literal["FATHER", "MOTHER", "GRANDFATHER", "GRANDMOTHER", "GUARDIAN"]
    phone: str | None = None
    residency_type: str = ResidencyType.OUTSIDE_CIVIL.value
    quarter_or_address: str | None = None

    @field_validator("residency_type", mode="before")
    @classmethod
    def _validate_guardian_residency(cls, value: Any) -> str:
        return normalize_residency_type(value)

    rfid_card_no: str | None = None
    gov_id_verified_offline: bool = False
    gov_id_type: str | None = None
    valid_from: date | None = None
    valid_until: date | None = None
    gate_permissions: list[GatePermissionInput] = Field(default_factory=list)

    @field_validator("full_name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _assert_dpdp_safe_str(_normalize_required_text(value, "full_name"), "full_name")

    @field_validator("phone", "quarter_or_address", "rfid_card_no", "gov_id_type")
    @classmethod
    def _validate_opt(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))


class SchoolEnrollRequest(_ImmutableContract):
    """Enroll a dormant school student plus one or more active biometric guardians."""

    school_name: Literal["AF_SCHOOL", "KV", "NIOH_ISL"]
    school_code: str | None = None
    student_roll: str
    student_full_name: str
    student_class_section: str
    residency_type: str = ResidencyType.OUTSIDE_CIVIL.value
    quarter_or_address: str | None = None

    @field_validator("residency_type", mode="before")
    @classmethod
    def _validate_school_residency(cls, value: Any) -> str:
        return normalize_residency_type(value)

    valid_from: date
    valid_until: date
    guardians: list[SchoolGuardianInput] = Field(min_length=1)
    student_biometric_verification_enabled: bool = False
    custom_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("student_roll", "student_full_name", "student_class_section")
    @classmethod
    def _validate_req(cls, value: str, info: Any) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, str(info.field_name)),
            str(info.field_name),
        )

    @field_validator("school_code", "quarter_or_address")
    @classmethod
    def _validate_opt(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @field_validator("custom_metadata")
    @classmethod
    def _validate_meta(cls, value: dict[str, Any]) -> dict[str, Any]:
        checked = _assert_dpdp_safe_value(value, "custom_metadata")
        if not isinstance(checked, dict):  # pragma: no cover - guarded by field annotation
            raise ValueError("custom_metadata must be a mapping")
        return checked

    @model_validator(mode="after")
    def _validate_dates(self) -> "SchoolEnrollRequest":
        _validate_validity_dates(
            self.valid_from,
            self.valid_until,
            max_span_days=_MAX_VALIDITY_SPAN_DAYS,
        )
        for guardian in self.guardians:
            g_from = guardian.valid_from or self.valid_from
            g_until = guardian.valid_until or self.valid_until
            _validate_validity_dates(g_from, g_until, max_span_days=_MAX_VALIDITY_SPAN_DAYS)
        return self


class ActivateStudentBiometricsRequest(_ImmutableContract):
    """Optional gate permissions applied when activating biometrics on a dormant student."""

    gate_permissions: list[GatePermissionInput] = Field(default_factory=list)


class GatePermissionView(_ResponseContract):
    """Persisted server-controlled Gate x Time-Window assignment."""

    id: UUID
    identity_id: UUID
    gate_id: str
    window_code: str | None
    is_allowed: bool
    updated_by_service_no: str
    updated_at: datetime


class SchoolStudentGuardianView(_ResponseContract):
    """Link metadata between a school student and guardian."""

    id: UUID
    student_identity_id: UUID
    guardian_identity_id: UUID
    school_name: str
    student_class_section: str
    relation_to_student: str
    student_biometric_verification_enabled: bool
    created_at: datetime


class GatePermissionsSyncPlanResponse(_ImmutableContract):
    """Updated gate permissions paired with per-gate ADMS USERINFO sync directives."""

    identity_id: UUID
    device_pin: int | None
    display_pass_code: str
    gate_permissions: list[GatePermissionView]
    gates_to_upsert_userinfo: list[str]
    gates_to_delete_userinfo: list[str]
    adms_commands_by_gate: dict[str, list[str]]


class IdentityDetailResponse(_ResponseContract):
    """Complete identity profile with mandatory ApprovalLineage, sponsors, and gate rules."""

    id: UUID
    device_pin: int | None
    display_pass_code: str
    enrollment_module: EnrollmentModule
    category: StationCategory
    status: IdentityStatus
    service_or_emp_no: str | None
    rank_or_title: str | None
    full_name: str
    unit_or_org: str | None
    trade_or_branch: str | None
    residency_type: str
    quarter_or_address: str | None
    phone: str | None
    rfid_card_no: str | None
    is_govt_employee: bool
    pv_status: PoliceVerificationStatus
    pv_reference_no: str | None
    pv_reference_date: date | None = None
    pv_valid_until: date | None
    gov_id_verified_offline: bool
    gov_id_type: str | None
    father_name: str | None = None
    gender: str | None = None
    id_card_number_masked: str | None = None
    date_of_birth: date | None = None
    height_cm: int | None = None
    eye_color: str | None = None
    hair_color: str | None = None
    visible_identification_mark: str | None = None
    work_type: str | None = None
    work_place: str | None = None
    purpose_or_place: str | None = None
    has_profile_photo: bool = False
    leave_ignored_from: datetime | None = None
    leave_ignored_until: datetime | None = None
    leave_reason: str | None = None
    valid_from: date
    valid_from_time: str = "00:00"
    valid_until: date
    valid_until_time: str = "23:59"
    presence_state: PresenceState

    @field_validator("valid_from_time", "valid_until_time", mode="before")
    @classmethod
    def _coerce_resp_times(cls, value: Any, info: Any) -> str:
        default_val = "00:00" if str(info.field_name) == "valid_from_time" else "23:59"
        return normalize_time_24h(value, str(info.field_name)) or default_val

    last_accepted_punch_at: datetime | None
    last_gate_id: str | None
    last_device_serial: str | None
    enrolled_at_device_serial: str
    enrolled_at_device_name: str
    form_template_key: str | None = None
    custom_metadata: dict[str, Any]
    approval_lineage: ApprovalLineageSummary
    gate_permissions: list[GatePermissionView]
    school_links: list[SchoolStudentGuardianView] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class SchoolEnrollResponse(_ImmutableContract):
    """Result of atomic school student + guardians enrollment."""

    student: IdentityDetailResponse
    guardians: list[IdentityDetailResponse]


class EdgeDeviceSyncDirective(_ImmutableContract):
    """Edge FRT ADMS USERINFO upsert or delete directive emitted by lifecycle events."""

    identity_id: UUID
    display_pass_code: str
    device_pin: int
    gate_id: str
    action: EdgeSyncAction
    adms_command_preview: str


class IdentityStatusChangeRequest(_ImmutableContract):
    """Privileged lifecycle status transition request with mandatory DPDP-safe reason."""

    new_status: Literal[
        IdentityStatus.SUSPENDED,
        IdentityStatus.POSTED_OUT,
        IdentityStatus.SOFT_DELETED,
        IdentityStatus.ACTIVE,
    ]
    reason_note: str = Field(min_length=3, max_length=240)

    @field_validator("reason_note")
    @classmethod
    def _validate_reason_note(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "reason_note")
        if len(normalized) < 3:
            raise ValueError("reason_note must be at least 3 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, "reason_note")


class CascadedChildSummary(_ImmutableContract):
    """Child identity state change triggered by sponsor revocation or reinstatement."""

    identity_id: UUID
    display_pass_code: str
    category: StationCategory
    previous_status: IdentityStatus
    new_status: IdentityStatus
    status_reason: str


class CascadingStatusChangeResponse(_ImmutableContract):
    """Result of cascading status transition or sponsor unlink with edge sync directives."""

    target_identity_id: UUID
    display_pass_code: str
    previous_status: IdentityStatus
    new_status: IdentityStatus
    cascaded_children: list[CascadedChildSummary]
    spared_multi_sponsor_servants: list[str]
    edge_directives: list[EdgeDeviceSyncDirective]


class ExpirySweepRequest(_ImmutableContract):
    """Optional effective date override (defaults to current IST date) for watchdog sweep."""

    as_of_date: date | None = None


class ExpirySweepResponse(_ImmutableContract):
    """Summary of passes soft-deleted on expiry or suspended for provisional PV grace expiry."""

    as_of_date: date
    soft_deleted_pass_codes: list[str]
    pv_expired_pass_codes: list[str]
    edge_directives: list[EdgeDeviceSyncDirective]


class QrStickySlipResponse(_ImmutableContract):
    """Signed offline QR sticky-slip token and metadata for card-back printing."""

    identity_id: UUID
    display_pass_code: str
    device_pin: int
    qr_slip_version: int
    valid_until: date
    qr_token: str


class QrStickySlipResolveRequest(_ImmutableContract):
    """Payload submitted by Pass Section 2D scanner to resolve a QR sticky-slip."""

    qr_token: str = Field(min_length=16, max_length=1024)

    @field_validator("qr_token")
    @classmethod
    def _validate_qr_token(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "qr_token")
        if len(normalized) < 16:
            raise ValueError("qr_token must be at least 16 characters")
        return normalized


class BatchQrRenewRequest(_ImmutableContract):
    """Renew 1..100 passes atomically under a single live biometric Approver Ticket."""

    qr_tokens: list[str] = Field(default_factory=list)
    identity_ids: list[UUID] = Field(default_factory=list)
    new_valid_until: date
    new_valid_until_time: str | None = None
    pv_status: PoliceVerificationStatus | None = None

    @field_validator("new_valid_until_time", mode="before")
    @classmethod
    def _validate_batch_time(cls, value: Any) -> str | None:
        return normalize_time_24h(value, "new_valid_until_time")

    pv_reference_no: str | None = None
    pv_valid_until: date | None = None

    @field_validator("qr_tokens")
    @classmethod
    def _validate_qr_tokens(cls, value: list[str]) -> list[str]:
        return [_normalize_required_text(token, "qr_tokens") for token in value]

    @field_validator("pv_reference_no")
    @classmethod
    def _validate_pv_ref(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "pv_reference_no")
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, "pv_reference_no")

    @model_validator(mode="after")
    def _validate_batch_bounds(self) -> "BatchQrRenewRequest":
        total = len(self.qr_tokens) + len(self.identity_ids)
        if total < 1 or total > 100:
            raise ValueError("Batch renewal requires between 1 and 100 total targets")
        return self


class BatchQrRenewResponse(_ImmutableContract):
    """Result of atomic batch renewal with approver lineage stamp and edge upsert directives."""

    renewed_count: int
    renewed_pass_codes: list[str]
    approver_stamp: ApproverStampRecord
    edge_directives: list[EdgeDeviceSyncDirective]


def _normalize_b64_payload(raw_value: str, field_label: str) -> str:
    compact = "".join(raw_value.split())
    if not compact:
        raise ValueError(f"{field_label} must not be empty")
    try:
        decoded = base64.b64decode(compact.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise ValueError(f"{field_label} must be valid ASCII base64") from exc
    if len(decoded) < 1 or len(decoded) > _MAX_BIOMETRIC_PAYLOAD_BYTES:
        raise ValueError(
            f"{field_label} decoded size must be between 1 and {_MAX_BIOMETRIC_PAYLOAD_BYTES} bytes"
        )
    return base64.b64encode(decoded).decode("ascii")


def _ensure_ist_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_IST_ZONE)
    return dt


class BiometricCredentialUpsertRequest(_ImmutableContract):
    """Enroll or replace an AES-256-GCM encrypted biometric template or reference photo."""

    credential_kind: BiometricCredentialKind
    slot_no: int = Field(default=0, ge=0, le=9)
    bio_type_code: int | None = Field(default=None, ge=0, le=99)
    major_ver: int = Field(default=37, ge=1, le=999)
    minor_ver: int = Field(default=1, ge=0, le=999)
    is_duress: bool = False
    template_b64: str = Field(min_length=1)
    captured_by_device_serial: str
    captured_at: datetime | None = None

    @field_validator("template_b64")
    @classmethod
    def _validate_template_b64(cls, value: str) -> str:
        return _normalize_b64_payload(value, "template_b64")

    @field_validator("captured_by_device_serial")
    @classmethod
    def _validate_device_serial(cls, value: str) -> str:
        return _normalize_serial(value)

    @model_validator(mode="after")
    def _validate_slot_and_duress(self) -> "BiometricCredentialUpsertRequest":
        if (
            self.credential_kind is not BiometricCredentialKind.FINGERPRINT_TMP
            and self.slot_no != 0
        ):
            raise ValueError(
                f"slot_no must be 0 for {self.credential_kind.value}; got {self.slot_no}"
            )
        if self.is_duress and self.credential_kind is not BiometricCredentialKind.FINGERPRINT_TMP:
            raise ValueError("is_duress is only valid for FINGERPRINT_TMP credentials")
        return self


class BiometricCredentialSummary(_ResponseContract):
    """Safe metadata summary of an encrypted biometric credential (never exposes templates)."""

    id: UUID
    identity_id: UUID
    credential_kind: BiometricCredentialKind
    slot_no: int
    bio_type_code: int
    major_ver: int
    minor_ver: int
    is_duress: bool
    payload_sha256: str
    byte_size: int
    captured_by_device_serial: str
    captured_at: datetime
    updated_at: datetime


class AdmsBiometricSyncBatchesResponse(_ImmutableContract):
    """Paginated <4MB ZAM70-NF70VA-3.4.13 ADMS biometric upload command batches."""

    identity_id: UUID
    display_pass_code: str
    device_pin: int
    starting_cmd_id: int
    max_batch_bytes: int
    total_commands: int
    batch_count: int
    batches: list[list[str]]


class OfflineQrParseRequest(_ImmutableContract):
    """Raw offline compressed/XML/JSON QR scanner string parsed strictly in RAM."""

    raw_qr_payload: str = Field(min_length=1, max_length=2_000_000)

    @field_validator("raw_qr_payload")
    @classmethod
    def _validate_raw_qr_payload(cls, value: str) -> str:
        return _normalize_required_text(value, "raw_qr_payload")


class ParsedOfflineVisitorDemographics(_ImmutableContract):
    """Benign RAM-only visitor demographics with zero national ID digits preserved."""

    full_name: str
    year_of_birth: int | None = None
    gender: str | None = None
    locality_city_state: str | None = None
    embedded_photo_b64: str | None = None
    id_redaction_marker: Literal["[Aadhaar Redacted]"] = "[Aadhaar Redacted]"
    verified_offline_qr: bool = True

    @field_validator("full_name")
    @classmethod
    def _validate_full_name(cls, value: str) -> str:
        return _assert_dpdp_safe_str(_normalize_required_text(value, "full_name"), "full_name")

    @field_validator("gender", "locality_city_state")
    @classmethod
    def _validate_optional_demographics(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))


class RfidCardResponse(_ResponseContract):
    """Physical serialized visitor RFID card state from the 001..200 pool."""

    card_number: int
    card_label: str
    hardware_rfid_uid: str
    color_batch: RfidCardColorBatch
    allowed_zone: SecurityZone
    status: RfidCardStatus
    current_visitor_pass_id: UUID | None
    updated_at: datetime


class RfidPoolSeedResponse(_ImmutableContract):
    """Result of idempotent seeding of the 200 color-coded station RFID cards."""

    total_cards: int
    newly_seeded_count: int
    already_existing_count: int


class RfidCardStatusUpdateRequest(_ImmutableContract):
    """Privileged status update for lost-blacklisting, retirement, or manual restoration."""

    new_status: Literal[
        RfidCardStatus.LOST_BLACKLISTED,
        RfidCardStatus.DAMAGED_RETIRED,
        RfidCardStatus.AVAILABLE,
    ]
    reason_note: str = Field(min_length=3, max_length=240)

    @field_validator("reason_note")
    @classmethod
    def _validate_reason_note(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "reason_note")
        if len(normalized) < 3:
            raise ValueError("reason_note must be at least 3 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, "reason_note")


class VisitorPassCreateRequest(_ImmutableContract):
    """Issue a short-term visitor pass with optional RAM-only QR scan and 001-200 RFID card."""

    offline_qr_payload: str | None = Field(default=None, max_length=2_000_000)
    visitor_full_name: str | None = None
    visitor_phone: str | None = None
    locality_summary: str | None = None
    visitor_gender: str | None = None
    permanent_address: str | None = None
    id_card_number_masked: str | None = None
    visit_kind: str = "PERSONAL"
    place_of_visit: str | None = None
    rc_dl_verified: str | None = None
    nationality: str = "INDIAN"
    remarks: str | None = None
    id_verification_source: Literal["OFFLINE_QR_SCAN", "MANUAL_GOVT_ID"] | None = None
    visitor_photo_b64: str | None = None
    assigned_zone: SecurityZone
    granular_subzones: list[str] = Field(default_factory=list)
    host_identity_id: UUID
    host_quarter_or_unit: str | None = None
    escort_identity_id: UUID | None = None
    rfid_card_number: int | None = Field(default=None, ge=1, le=200)
    purpose_of_visit: str | None = None
    checked_in_gate_id: str
    valid_from: datetime | None = None
    valid_from_time: str | None = None
    valid_until: datetime | None = None
    valid_until_time: str | None = None
    form_template_key: str | None = None
    custom_metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _mask_visitor_id_before_validation(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("id_card_number_masked") is not None:
            raw_id = str(data.get("id_card_number_masked"))
            src = data.get("id_verification_source")
            copied = dict(data)
            copied["id_card_number_masked"] = mask_id_card_number(
                raw_id,
                gov_id_type="AADHAAR" if src == "OFFLINE_QR_SCAN" else None,
            )
            return copied
        return data

    @field_validator("rc_dl_verified", mode="before")
    @classmethod
    def _coerce_rc_dl_verified(cls, value: Any) -> str | None:
        if value is None or value is False:
            return None
        if value is True:
            return "RC/DL Verified"
        normalized = _normalize_optional_text(str(value), "rc_dl_verified")
        return (
            _assert_dpdp_safe_str(normalized, "rc_dl_verified") if normalized is not None else None
        )

    @field_validator("visit_kind", mode="before")
    @classmethod
    def _coerce_visit_kind(cls, value: Any) -> str:
        if value is None:
            return "PERSONAL"
        normalized = _normalize_required_text(str(value), "visit_kind").upper()
        return _assert_dpdp_safe_str(normalized, "visit_kind")

    @field_validator("nationality", mode="before")
    @classmethod
    def _coerce_nationality(cls, value: Any) -> str:
        if value is None:
            return "INDIAN"
        normalized = _normalize_required_text(str(value), "nationality")
        return _assert_dpdp_safe_str(normalized, "nationality")

    @field_validator("valid_from_time", "valid_until_time", mode="before")
    @classmethod
    def _validate_visitor_times(cls, value: Any, info: Any) -> str | None:
        return normalize_time_24h(value, str(info.field_name))

    @field_validator("offline_qr_payload")
    @classmethod
    def _validate_qr_payload(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, "offline_qr_payload")

    @field_validator(
        "visitor_full_name",
        "visitor_phone",
        "locality_summary",
        "visitor_gender",
        "permanent_address",
        "id_card_number_masked",
        "visit_kind",
        "place_of_visit",
        "nationality",
        "remarks",
    )
    @classmethod
    def _validate_opt_visitor_text(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @field_validator("host_quarter_or_unit", "purpose_of_visit")
    @classmethod
    def _validate_opt_or_default_visitor_text(
        cls,
        value: str | None,
        info: Any,
    ) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @field_validator("checked_in_gate_id")
    @classmethod
    def _validate_req_visitor_text(cls, value: str, info: Any) -> str:
        normalized = _normalize_required_text(value, str(info.field_name)).upper()
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @field_validator("custom_metadata")
    @classmethod
    def _validate_visitor_custom_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        checked = _assert_dpdp_safe_value(value, "custom_metadata")
        if not isinstance(checked, dict):  # pragma: no cover
            raise ValueError("custom_metadata must be a mapping")
        return checked

    @field_validator("visitor_photo_b64")
    @classmethod
    def _validate_visitor_photo(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_b64_payload(value, "visitor_photo_b64")

    @field_validator("granular_subzones")
    @classmethod
    def _validate_subzones(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for item in value:
            code = _normalize_required_text(item, "granular_subzones").upper()
            if code not in _ALLOWED_VISITOR_SUBZONES:
                allowed = ", ".join(sorted(_ALLOWED_VISITOR_SUBZONES))
                raise ValueError(f"Unsupported granular_subzone {code!r}; allowed: {allowed}")
            if code not in seen:
                seen.add(code)
                normalized.append(code)
        return normalized

    @model_validator(mode="after")
    def _validate_visitor_rules(self) -> "VisitorPassCreateRequest":
        if self.offline_qr_payload is None and self.visitor_full_name is None:
            raise ValueError(
                "visitor_full_name is required when offline_qr_payload is not provided"
            )
        if self.valid_from is not None and self.valid_until is not None:
            start = _ensure_ist_aware(self.valid_from)
            end = _ensure_ist_aware(self.valid_until)
            if end <= start:
                raise ValueError("valid_until must be strictly after valid_from")
            if (end - start) > timedelta(hours=24):
                raise ValueError("Daily visitor pass validity cannot exceed 24 hours")
        return self


class VisitorPassCheckoutRequest(_ImmutableContract):
    """Optional checkout gate and remark details when closing a visitor pass."""

    checked_out_gate_id: str | None = None
    device_serial: str | None = None
    notes: str | None = None

    @field_validator("checked_out_gate_id")
    @classmethod
    def _validate_gate(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "checked_out_gate_id")
        return normalized.upper() if normalized is not None else None

    @field_validator("device_serial")
    @classmethod
    def _validate_serial(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_serial(value)

    @field_validator("notes")
    @classmethod
    def _validate_notes(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "notes")
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, "notes")


class VisitorPrintableSummary(_ImmutableContract):
    """Printable visitor pass slip summary with host, escort, RFID, and redaction stamp."""

    pass_number: str
    visitor_full_name: str
    visitor_gender: str | None = None
    visit_kind: str | None = None
    place_of_visit: str | None = None
    has_visitor_photo: bool = False
    device_pin: int | None = None
    biometric_verified_in: bool = False
    biometric_face_enrolled: bool = False
    biometric_finger_enrolled: bool = False
    assigned_zone: SecurityZone
    granular_subzones: list[str]
    host_summary: str
    escort_summary: str | None = None
    rfid_card_label: str | None = None
    valid_from_ist: str
    valid_until_ist: str
    id_redaction_status: str
    approved_by: str


class VisitorPassResponse(_ResponseContract):
    """Full visitor pass detail including ApprovalLineage, host, escort, and RFID badge."""

    id: UUID
    pass_number: str
    visitor_full_name: str
    visitor_phone: str | None
    locality_summary: str | None
    visitor_gender: str | None = None
    permanent_address: str | None = None
    id_card_number_masked: str | None = None
    visit_kind: str = "PERSONAL"
    place_of_visit: str | None = None
    rc_dl_verified: str | None = None
    nationality: str = "INDIAN"
    remarks: str | None = None
    id_verification_source: str
    id_redaction_status: str
    has_visitor_photo: bool
    assigned_zone: SecurityZone
    granular_subzones: list[str]
    host_identity_id: UUID
    host_display_pass_code: str
    host_service_or_emp_no: str | None
    host_full_name: str
    host_rank_or_title: str | None
    host_quarter_or_unit: str
    escort_identity_id: UUID | None
    escort_display_pass_code: str | None
    escort_service_or_emp_no: str | None
    escort_full_name: str | None
    escort_rank_or_title: str | None
    rfid_card_number: int | None
    rfid_card_label: str | None
    rfid_card_color_batch: RfidCardColorBatch | None
    purpose_of_visit: str
    checked_in_gate_id: str
    valid_from: datetime
    valid_from_time: str = "00:00"
    valid_until: datetime
    valid_until_time: str = "23:59"

    @field_validator("valid_from_time", "valid_until_time", mode="before")
    @classmethod
    def _coerce_visitor_resp_times(cls, value: Any, info: Any) -> str:
        default_val = "00:00" if str(info.field_name) == "valid_from_time" else "23:59"
        return normalize_time_24h(value, str(info.field_name)) or default_val

    checked_out_at: datetime | None
    checked_out_gate_id: str | None
    status: VisitorPassStatus
    device_pin: int | None = None
    biometric_verified_in: bool = False
    biometric_face_enrolled: bool = False
    biometric_finger_enrolled: bool = False
    is_still_not_out: bool = False
    approval_lineage: ApprovalLineageSummary
    printable_pass_summary: VisitorPrintableSummary
    form_template_key: str | None = None
    custom_metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class BreathalyzerCheckCreateRequest(_ImmutableContract):
    """Sentry Breathalyzer (BA Check) submission triggering auto-lock on positive/refused BAC."""

    gate_id: str
    device_serial: str | None = None
    analyzer_serial_no: str
    subject_identity_id: UUID | None = None
    subject_visitor_pass_id: UUID | None = None
    bac_mg_per_100ml: float = Field(ge=0.0, le=500.0)
    result: BreathalyzerResult
    conducted_by_service_no: str | None = None
    notes: str | None = None
    checked_at: datetime | None = None

    @field_validator("gate_id")
    @classmethod
    def _validate_gate_id(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "gate_id").upper()
        if normalized == "QRT_HANDHELD":
            raise ValueError(
                "QRT Roaming Handhelds must be assigned to an actual station gate "
                "(e.g. G1_TRICHY..G7_TARANG), not QRT_HANDHELD"
            )
        return normalized.upper()

    @field_validator("device_serial")
    @classmethod
    def _validate_device_serial(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_serial(value)

    @field_validator("analyzer_serial_no")
    @classmethod
    def _validate_analyzer_serial(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "analyzer_serial_no").upper(),
            "analyzer_serial_no",
        )

    @field_validator("conducted_by_service_no", "notes")
    @classmethod
    def _validate_opt_safe(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @model_validator(mode="after")
    def _validate_ba_rules(self) -> "BreathalyzerCheckCreateRequest":
        has_identity = self.subject_identity_id is not None
        has_visitor = self.subject_visitor_pass_id is not None
        if has_identity == has_visitor:
            raise ValueError(
                "Exactly one of subject_identity_id or subject_visitor_pass_id is required"
            )
        if self.result is BreathalyzerResult.PASS_ZERO_BAC and self.bac_mg_per_100ml != 0.0:
            raise ValueError("PASS_ZERO_BAC requires bac_mg_per_100ml == 0.0")
        if self.result is BreathalyzerResult.FAIL_POSITIVE_BAC and self.bac_mg_per_100ml <= 0.0:
            raise ValueError("FAIL_POSITIVE_BAC requires bac_mg_per_100ml > 0.0")
        return self


class BreathalyzerCheckResponse(_ResponseContract):
    """Persisted Breathalyzer check result with automatic gate suspension directives."""

    id: UUID
    checked_at: datetime
    gate_id: str
    device_serial: str | None
    analyzer_serial_no: str
    subject_identity_id: UUID | None
    subject_visitor_pass_id: UUID | None
    bac_mg_per_100ml: float
    result: BreathalyzerResult
    auto_suspended_access: bool
    conducted_by_service_no: str
    notes: str | None
    subject_new_status: str | None = None
    subject_status_reason: str | None = None
    edge_directives: list[EdgeDeviceSyncDirective] = Field(default_factory=list)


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


def evaluate_oneway_gate_direction(
    target_presence: PresenceState,
    current_state: PresenceState,
    last_accepted_at: datetime | None,
    event_time: datetime,
    cooldown_sec: int = 60,
) -> tuple[PunchDecision, PresenceState]:
    """Apply dedicated one-way Entry or Exit lane rules without flipping direction.

    Repeat punches on an Entry-only terminal stay INSIDE (never mark OUTSIDE);
    repeat punches on an Exit-only terminal stay OUTSIDE (never mark INSIDE).
    """
    if cooldown_sec < 0:
        raise ValueError("cooldown_sec must be non-negative")

    within_cooldown = False
    if last_accepted_at is not None:
        if (last_accepted_at.tzinfo is None) != (event_time.tzinfo is None):
            raise ValueError("last_accepted_at and event_time must share timezone awareness")
        elapsed_sec = (event_time - last_accepted_at).total_seconds()
        within_cooldown = 0 <= elapsed_sec < cooldown_sec

    if target_presence is PresenceState.INSIDE:
        if current_state is PresenceState.INSIDE and within_cooldown:
            return (PunchDecision.DUPLICATE_IGNORED, PresenceState.INSIDE)
        return (PunchDecision.ACCEPTED_IN, PresenceState.INSIDE)

    if current_state is PresenceState.OUTSIDE and within_cooldown:
        return (PunchDecision.DUPLICATE_IGNORED, PresenceState.OUTSIDE)
    return (PunchDecision.ACCEPTED_OUT, PresenceState.OUTSIDE)


def evaluate_anpr_direction(
    direction: Literal["IN", "OUT", "AUTO"],
    current_state: PresenceState,
    last_accepted_at: datetime | None,
    event_time: datetime,
    cooldown_sec: int = 60,
) -> tuple[PunchDecision, PresenceState]:
    """Evaluate ANPR gate movement direction honoring explicit camera IN/OUT or AUTO."""
    if direction == "IN":
        return evaluate_oneway_gate_direction(
            PresenceState.INSIDE,
            current_state,
            last_accepted_at,
            event_time,
            cooldown_sec=cooldown_sec,
        )
    if direction == "OUT":
        return evaluate_oneway_gate_direction(
            PresenceState.OUTSIDE,
            current_state,
            last_accepted_at,
            event_time,
            cooldown_sec=cooldown_sec,
        )
    return evaluate_bidirectional_direction(
        current_state,
        last_accepted_at,
        event_time,
        cooldown_sec=cooldown_sec,
    )


class CertificateComplianceItem(_ImmutableContract):
    """Per-certificate expiry evaluation badge for 22-inch Sentry UI and 55-inch TV."""

    doc_kind: VehicleDocKind
    document_number: str | None = None
    expiry_date: date | None = None
    days_remaining: int | None = None
    is_exempt: bool = False
    tier: ComplianceAlertTier


class VehicleComplianceReport(_ImmutableContract):
    """Deterministic 3-tier (GREEN / YELLOW / RED) vehicle compliance assessment."""

    as_of_date: date
    horizon_date: date
    alert_tier: ComplianceAlertTier
    primary_reason: str
    sentry_halt_required: bool
    certificate_statuses: list[CertificateComplianceItem] = Field(default_factory=list)


class GateLedVehicleBannerPayload(_ImmutableContract):
    """Single ready-to-render HDMI-2 55-inch Smart TV gate vehicle banner payload."""

    gate_id: str
    scanned_at: datetime
    plate_display: str
    plate_format: PlateFormat
    alert_tier: ComplianceAlertTier
    primary_reason: str
    headline_banner: str
    owner_summary: str | None = None
    vehicle_pass_code: str | None = None
    certificate_badges: list[CertificateComplianceItem] = Field(default_factory=list)
    movement_decision: PunchDecision
    resulting_presence: PresenceState | None = None
    sentry_halt_required: bool
    ba_check_prompt_required: bool = False


class VehicleEnrollRequest(AttachedVehicleEnrollInput):
    """Sponsor-linked vehicle enrollment (.C1/.C2) with mandatory certificate tracking."""

    owner_identity_id: UUID


class VehicleDocumentsUpdateRequest(_ImmutableContract):
    """Partial certificate or permit renewal payload preserving created_approver_stamp."""

    rc_number: str | None = None
    rc_expiry: date | None = None
    dl_number: str | None = None
    dl_holder_name: str | None = None
    dl_expiry: date | None = None
    insurance_policy_no: str | None = None
    insurance_provider: str | None = None
    insurance_expiry: date | None = None
    puc_number: str | None = None
    puc_expiry: date | None = None
    station_permit_no: str | None = None
    permit_valid_from: date | None = None
    permit_valid_from_time: str | None = None
    permit_valid_until: date | None = None
    permit_valid_until_time: str | None = None
    rfid_tag_uid: str | None = None
    exempt_documents: list[VehicleDocKind] | None = None

    @field_validator("permit_valid_from_time", "permit_valid_until_time", mode="before")
    @classmethod
    def _validate_veh_doc_times(cls, value: Any, info: Any) -> str | None:
        return normalize_time_24h(value, str(info.field_name))

    @field_validator(
        "rc_number",
        "dl_number",
        "dl_holder_name",
        "insurance_policy_no",
        "insurance_provider",
        "puc_number",
        "station_permit_no",
        "rfid_tag_uid",
    )
    @classmethod
    def _validate_opt_doc_text(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @model_validator(mode="after")
    def _validate_non_empty_and_dates(self) -> "VehicleDocumentsUpdateRequest":
        has_any = any(
            getattr(self, field_name) is not None for field_name in type(self).model_fields
        )
        if not has_any:
            raise ValueError("At least one vehicle document or permit field must be provided")
        if self.permit_valid_from is not None and self.permit_valid_until is not None:
            _validate_validity_window_24h(
                self.permit_valid_from,
                self.permit_valid_until,
                valid_from_time=self.permit_valid_from_time or "00:00",
                valid_until_time=self.permit_valid_until_time or "23:59",
                max_span_days=_MAX_VALIDITY_SPAN_DAYS,
            )
        if self.exempt_documents is not None:
            object.__setattr__(
                self,
                "exempt_documents",
                list(dict.fromkeys(self.exempt_documents)),
            )
        return self


class VehicleBlacklistRequest(_ImmutableContract):
    """Toggle vehicle blacklist or manual suspension status with mandatory DPDP-safe reason."""

    is_blacklisted: bool | None = None
    target_status: (
        Literal[
            VehicleStatus.BLACKLISTED,
            VehicleStatus.SUSPENDED,
            VehicleStatus.ACTIVE,
        ]
        | None
    ) = None
    reason: str = Field(min_length=3, max_length=240)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "reason")
        if len(normalized) < 3:
            raise ValueError("reason must be at least 3 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, "reason")

    @model_validator(mode="after")
    def _normalize_toggle_targets(self) -> "VehicleBlacklistRequest":
        if self.target_status is None and self.is_blacklisted is None:
            object.__setattr__(self, "is_blacklisted", True)
            object.__setattr__(self, "target_status", VehicleStatus.BLACKLISTED)
        elif self.target_status is None:
            resolved = VehicleStatus.BLACKLISTED if self.is_blacklisted else VehicleStatus.ACTIVE
            object.__setattr__(self, "target_status", resolved)
        elif self.is_blacklisted is None:
            object.__setattr__(
                self,
                "is_blacklisted",
                self.target_status is VehicleStatus.BLACKLISTED,
            )
        else:
            if self.target_status is VehicleStatus.BLACKLISTED and not self.is_blacklisted:
                raise ValueError("target_status BLACKLISTED requires is_blacklisted=True")
            if self.target_status is not VehicleStatus.BLACKLISTED and self.is_blacklisted:
                raise ValueError(
                    f"target_status {self.target_status.value} conflicts with is_blacklisted=True"
                )
        return self


class VehicleDetailResponse(_ResponseContract):
    """Complete vehicle record with ApprovalLineage, owner summary, and live compliance."""

    id: UUID
    vehicle_pass_code: str
    plate_number_normalized: str
    plate_format: PlateFormat
    owner_identity_id: UUID
    owner_display_pass_code: str
    owner_service_or_emp_no: str | None
    owner_full_name: str
    owner_rank_or_title: str | None
    owner_status: IdentityStatus
    vehicle_category: VehicleCategory
    make_model: str
    color: str
    station_permit_no: str | None
    rfid_tag_uid: str | None
    rc_number: str | None
    rc_expiry: date | None
    dl_number: str | None
    dl_holder_name: str | None
    dl_expiry: date | None
    insurance_policy_no: str | None
    insurance_provider: str | None
    insurance_expiry: date | None
    puc_number: str | None
    puc_expiry: date | None
    exempt_documents: list[str]
    permit_valid_from: date
    permit_valid_from_time: str = "00:00"
    permit_valid_until: date
    permit_valid_until_time: str = "23:59"
    status: VehicleStatus

    @field_validator("permit_valid_from_time", "permit_valid_until_time", mode="before")
    @classmethod
    def _coerce_veh_resp_times(cls, value: Any, info: Any) -> str:
        default_val = "00:00" if str(info.field_name) == "permit_valid_from_time" else "23:59"
        return normalize_time_24h(value, str(info.field_name)) or default_val

    status_reason: str | None
    is_blacklisted: bool
    blacklist_reason: str | None
    presence_state: PresenceState
    last_accepted_scan_at: datetime | None
    last_gate_id: str | None
    approval_lineage: ApprovalLineageSummary
    compliance_report: VehicleComplianceReport
    form_template_key: str | None = None
    custom_metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class AnprVehicleDetailsSummary(_ImmutableContract):
    """Full vehicle, permit, owner, and certificate metadata returned on ANPR scan."""

    vehicle_pass_code: str
    vehicle_category: VehicleCategory
    make_model: str
    color: str
    station_permit_no: str | None = None
    permit_valid_from: date
    permit_valid_until: date
    rc_number: str | None = None
    rc_expiry: date | None = None
    dl_number: str | None = None
    dl_holder_name: str | None = None
    dl_expiry: date | None = None
    insurance_policy_no: str | None = None
    insurance_provider: str | None = None
    insurance_expiry: date | None = None
    puc_number: str | None = None
    puc_expiry: date | None = None
    status: VehicleStatus
    status_reason: str | None = None
    is_blacklisted: bool = False
    blacklist_reason: str | None = None
    presence_state: PresenceState
    owner_display_pass_code: str | None = None
    owner_service_or_emp_no: str | None = None
    owner_full_name: str | None = None
    owner_rank_or_title: str | None = None
    owner_status: IdentityStatus | None = None


def build_anpr_vehicle_details_summary(
    vehicle: Any,
    owner: Any | None = None,
) -> AnprVehicleDetailsSummary:
    """Build full vehicle and owner summary from either ORM models or Edge cache items."""
    owner_status = (
        getattr(owner, "status", None)
        if owner is not None
        else getattr(vehicle, "owner_status", None)
    )
    owner_full_name = (
        getattr(owner, "full_name", None)
        if owner is not None
        else getattr(vehicle, "owner_summary", None)
    )
    return AnprVehicleDetailsSummary(
        vehicle_pass_code=vehicle.vehicle_pass_code,
        vehicle_category=vehicle.vehicle_category,
        make_model=vehicle.make_model,
        color=vehicle.color,
        station_permit_no=getattr(vehicle, "station_permit_no", None),
        permit_valid_from=vehicle.permit_valid_from,
        permit_valid_until=vehicle.permit_valid_until,
        rc_number=getattr(vehicle, "rc_number", None),
        rc_expiry=getattr(vehicle, "rc_expiry", None),
        dl_number=getattr(vehicle, "dl_number", None),
        dl_holder_name=getattr(vehicle, "dl_holder_name", None),
        dl_expiry=getattr(vehicle, "dl_expiry", None),
        insurance_policy_no=getattr(vehicle, "insurance_policy_no", None),
        insurance_provider=getattr(vehicle, "insurance_provider", None),
        insurance_expiry=getattr(vehicle, "insurance_expiry", None),
        puc_number=getattr(vehicle, "puc_number", None),
        puc_expiry=getattr(vehicle, "puc_expiry", None),
        status=vehicle.status,
        status_reason=getattr(vehicle, "status_reason", None),
        is_blacklisted=bool(getattr(vehicle, "is_blacklisted", False)),
        blacklist_reason=getattr(vehicle, "blacklist_reason", None),
        presence_state=vehicle.presence_state,
        owner_display_pass_code=(
            getattr(owner, "display_pass_code", None) if owner is not None else None
        ),
        owner_service_or_emp_no=(
            getattr(owner, "service_or_emp_no", None) if owner is not None else None
        ),
        owner_full_name=owner_full_name,
        owner_rank_or_title=getattr(owner, "rank_or_title", None) if owner is not None else None,
        owner_status=owner_status,
    )


class AnprScanEventRequest(_ImmutableContract):
    """RTX 3050 Edge ANPR / Sentry manual plate scan contract."""

    raw_plate_text: str = Field(min_length=1, max_length=64)
    gate_id: str
    lane_type: LaneType = LaneType.FOUR_WHEELER
    camera_id: str | None = None
    direction: Literal["IN", "OUT", "AUTO"] = "AUTO"
    ocr_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    scanned_at: datetime | None = None
    duplicate_cooldown_sec: int = Field(default=60, ge=0, le=3600)
    save_only_if_valid: bool = False
    source_mode: Literal["EDGE_ANPR_GPU", "SENTRY_MANUAL"] = "EDGE_ANPR_GPU"

    @field_validator("direction", mode="before")
    @classmethod
    def _normalize_anpr_direction(cls, value: Any) -> str:
        text = str(value or "AUTO").strip().upper()
        if text not in {"IN", "OUT", "AUTO"}:
            raise ValueError("direction must be one of IN, OUT, or AUTO")
        return text

    @field_validator("raw_plate_text")
    @classmethod
    def _validate_raw_plate(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "raw_plate_text"),
            "raw_plate_text",
        )

    @field_validator("gate_id")
    @classmethod
    def _validate_gate_id(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "gate_id").upper()
        if normalized == "QRT_HANDHELD":
            raise ValueError(
                "QRT Roaming Handhelds must be assigned to an actual station gate "
                "(e.g. G1_TRICHY..G7_TARANG), not QRT_HANDHELD"
            )
        return normalized.upper()

    @field_validator("camera_id")
    @classmethod
    def _validate_camera_id(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "camera_id")
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, "camera_id")


class AnprGateDecisionResponse(_ImmutableContract):
    """ANPR gate decision paired with 55-inch Smart TV HDMI-2 banner and full details."""

    log_id: UUID | None = None
    scanned_at: datetime
    gate_id: str
    lane_type: LaneType
    camera_id: str | None
    direction_requested: Literal["IN", "OUT", "AUTO"] = "AUTO"
    source_mode: str
    plate_number_normalized: str
    plate_format: PlateFormat
    ocr_confidence: float
    vehicle_id: UUID | None
    owner_identity_id: UUID | None
    persisted: bool = True
    is_registered: bool = True
    alert_tier: ComplianceAlertTier
    primary_reason: str
    movement_decision: PunchDecision
    resulting_presence: PresenceState | None
    sentry_halt_required: bool
    ba_check_prompt_required: bool = False
    compliance_report: VehicleComplianceReport
    led_banner: GateLedVehicleBannerPayload
    vehicle_details: AnprVehicleDetailsSummary | None = None


class TriggerRemoteEnrollRequest(_ImmutableContract):
    """Queue USERINFO + ENROLL_BIO remote camera/sensor capture on a Pass Gate or Desk FRT."""

    identity_id: UUID | None = None
    visitor_pass_id: UUID | None = None
    bio_type: Literal[1, 9] = 9
    slot_no: int = Field(default=0, ge=0, le=9)
    overwrite: bool = True

    @model_validator(mode="after")
    def _validate_target_subject(self) -> "TriggerRemoteEnrollRequest":
        if (self.identity_id is None) == (self.visitor_pass_id is None):
            raise ValueError("Provide exactly one of identity_id or visitor_pass_id")
        return self


class TriggerRemoteEnrollResponse(_ImmutableContract):
    """Confirmation of queued USERINFO + ENROLL_BIO remote capture commands."""

    serial_number: str
    identity_id: UUID
    visitor_pass_id: UUID | None = None
    device_pin: int
    bio_type: Literal[1, 9]
    slot_no: int
    queued_commands: int
    cmd_ids: list[int]


class DeviceQueueStatusResponse(_ResponseContract):
    """Live per-device ADMS command queue watermark depths and connectivity telemetry."""

    serial_number: str
    display_name: str
    gate_id: str
    operational_mode: DeviceOperationalMode
    dock_state: DeviceDockState
    last_seen_at: datetime | None
    pending_count: int
    sent_inflight_count: int
    acked_ok_count: int
    failed_count: int
    last_error_code: int | None = None
    last_error_verb: str | None = None
    last_error_detail: str | None = None
    last_error_at: datetime | None = None


class DeviceQueueLogEntryResponse(_ResponseContract):
    """Sanitized ADMS command queue row without decrypted biometric templates."""

    cmd_id: int
    device_serial: str
    command_verb: str
    status: str
    attempt_count: int
    max_attempts: int
    last_return_code: int | None = None
    error_detail: str | None = None
    queued_at: datetime
    sent_at: datetime | None = None
    acked_at: datetime | None = None


class DeviceQueueClearResponse(_ImmutableContract):
    """Confirmation of superseded failed ADMS queue commands for a terminal."""

    serial_number: str
    cleared_failed_commands: int


class DeskLatestApproverTicketResponse(_ImmutableContract):
    """Fresh (<60s) ApproverBiometricTicket minted by a Pass Gate or Desk live scan."""

    serial_number: str
    available: bool
    ticket: str | None = None
    approver_stamp: ApproverStampRecord | None = None
    expires_in_sec: int = 0


class DeviceResyncResponse(_ImmutableContract):
    """Result of full-device user and biometric queue repopulation (hot-swap spare FRT)."""

    serial_number: str
    gate_id: str
    queued_commands: int


class SentryCooldownOverrideRequest(_ImmutableContract):
    """Emergency auditable 60-second cooldown bypass backed by biometric Approver Ticket."""

    identity_id: UUID
    device_serial: str
    forced_direction: Literal[PresenceState.INSIDE, PresenceState.OUTSIDE]
    reason_note: str = Field(min_length=5, max_length=240)

    @field_validator("device_serial")
    @classmethod
    def _validate_device_serial(cls, value: str) -> str:
        return _normalize_serial(value)

    @field_validator("reason_note")
    @classmethod
    def _validate_reason_note(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "reason_note")
        if len(normalized) < 5:
            raise ValueError("reason_note must be at least 5 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, "reason_note")


class SentryCooldownOverrideResponse(_ImmutableContract):
    """Auditable outcome of a sentry cooldown override with transaction and lineage."""

    identity_id: UUID
    display_pass_code: str
    device_serial: str
    gate_id: str
    previous_presence: PresenceState
    resulting_presence: PresenceState
    decision: PunchDecision
    verify_method: VerificationMethod
    transaction_id: UUID
    approver_stamp: ApproverStampRecord


class ZoneOccupancyItem(_ImmutableContract):
    """Live station zone occupancy split across personnel, visitors, vehicles, and alerts."""

    zone_id: str
    label: str
    tone: str
    people_inside: int = 0
    visitors_inside: int = 0
    vehicles_inside: int = 0
    total_inside: int = 0
    overstays: int = 0


class GateLiveTelemetryItem(_ImmutableContract):
    """Per-gate / indoor Pass Section live movement and terminal telemetry."""

    gate_id: str
    entries_today: int = 0
    exits_today: int = 0
    inside_now: int = 0
    vehicles_today: int = 0
    active_frts: int = 0
    online_frts: int = 0


class LivePresenceSummaryResponse(_ImmutableContract):
    """Real-time base headcount split by category, residency, Living In, visitors, and vehicles."""

    as_of_utc: datetime
    total_identities_inside: int
    quarter_residents_inside: int
    outside_workers_inside: int
    living_in_total: int = 0
    living_in_inside: int = 0
    living_in_outside: int = 0
    living_in_book_out: int = 0
    tech_area_still_not_out_count: int = 0
    living_in_overdue_outside: int = 0
    living_in_on_leave_outside: int = 0
    living_in_cutoff_time_ist: str = "20:00"
    by_category_inside: dict[str, int]
    by_residency_inside: dict[str, int] = Field(default_factory=dict)
    by_residency_total: dict[str, int] = Field(default_factory=dict)
    active_visitors_inside: int
    visitors_by_zone: dict[str, int]
    vehicles_inside: int
    open_watchdog_alerts: int
    critical_watchdog_alerts: int
    zone_occupancy: dict[str, ZoneOccupancyItem] = Field(default_factory=dict)
    gate_occupancy: dict[str, GateLiveTelemetryItem] = Field(default_factory=dict)


class EnteredNotExitedItem(_ImmutableContract):
    """Single person, visitor pass, or vehicle currently on base awaiting exit."""

    subject_kind: ManualCheckoutSubjectKind
    subject_id: UUID
    identifier_code: str
    display_name: str
    category_or_zone: str
    unit_or_host: str | None = None
    residency_type: str | None = None
    phone: str | None = None
    quarter_or_address: str | None = None
    leave_ignored_from: datetime | None = None
    leave_ignored_until: datetime | None = None
    leave_reason: str | None = None
    entered_at: datetime
    gate_id: str
    duration_inside_minutes: int
    is_overstay: bool
    is_still_not_out: bool = False
    approved_by_summary: str


class WatchdogSweepRequest(_ImmutableContract):
    """Configurable thresholds for the automated overstay and late-exit watchdog sweep."""

    as_of_time: datetime | None = None
    shift_grace_minutes: int = Field(default=15, ge=0, le=240)
    max_outsider_hours: int = Field(default=14, ge=1, le=72)
    max_vehicle_hours: int = Field(default=16, ge=1, le=168)


class WatchdogAlertResponse(_ResponseContract):
    """Persisted security watchdog alert surfaced to command and gate UIs."""

    id: UUID
    alert_kind: WatchdogAlertKind
    severity: AlertSeverity
    status: AlertStatus
    subject_kind: ManualCheckoutSubjectKind
    subject_id: UUID
    subject_code: str
    subject_display_name: str
    gate_id: str
    triggered_at: datetime
    detail_message: str
    acknowledged_by: str | None = None
    resolved_at: datetime | None = None


class WatchdogAlertActionRequest(_ImmutableContract):
    """Optional note and resolution flag when acknowledging or resolving a watchdog alert."""

    resolve: bool = False
    note: str | None = Field(default=None, max_length=240)

    @field_validator("note")
    @classmethod
    def _validate_note(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "note")
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, "note")


class ManualCheckoutRequest(_ImmutableContract):
    """Authorized sentry/operator manual workstation checkout with mandatory DPDP-safe reason."""

    subject_kind: ManualCheckoutSubjectKind
    subject_id: UUID
    gate_id: str
    reason_note: str = Field(min_length=5, max_length=240)

    @field_validator("gate_id")
    @classmethod
    def _validate_gate_id(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "gate_id").upper()
        if normalized == "QRT_HANDHELD":
            raise ValueError(
                "QRT Roaming Handhelds must be assigned to an actual station gate "
                "(e.g. G1_TRICHY..G7_TARANG), not QRT_HANDHELD"
            )
        return normalized.upper()

    @field_validator("reason_note")
    @classmethod
    def _validate_reason_note(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "reason_note")
        if len(normalized) < 5:
            raise ValueError("reason_note must be at least 5 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, "reason_note")


class ManualCheckoutResponse(_ImmutableContract):
    """Forensic outcome of an audited manual workstation checkout."""

    subject_kind: ManualCheckoutSubjectKind
    subject_id: UUID
    identifier_code: str
    previous_state: str
    resulting_state: str
    gate_id: str
    checked_out_at: datetime
    resolved_alert_ids: list[UUID] = Field(default_factory=list)
    rfid_card_released: int | None = None
    audit_id: UUID


class GateWallPersonnelBanner(_ImmutableContract):
    """55-inch HDMI-2 Smart TV live personnel punch decision banner payload."""

    gate_id: str
    device_display_name: str
    display_pass_code: str
    full_name: str
    rank_or_title: str | None = None
    category: StationCategory | str
    unit_or_org: str | None = None
    decision: PunchDecision
    resulting_presence: PresenceState | None = None
    alert_tier: ComplianceAlertTier
    headline_text: str
    ba_check_prompt_required: bool = False
    event_time: datetime


class GateWallLiveEvent(_ImmutableContract):
    """Real-time event envelope streamed over WebSocket to 55-inch gate TVs and Command."""

    event_id: UUID = Field(default_factory=uuid4)
    event_kind: WallEventKind
    gate_id: str
    emitted_at: datetime
    personnel_banner: GateWallPersonnelBanner | None = None
    vehicle_banner: GateLedVehicleBannerPayload | None = None
    watchdog_alert: WatchdogAlertResponse | None = None


class GateWallStateSnapshotResponse(_ImmutableContract):
    """Sticky in-memory gate wall snapshot served immediately on TV boot or reconnect."""

    gate_id: str
    updated_at: datetime
    latest_vehicle_banner: GateLedVehicleBannerPayload | None = None
    latest_personnel_banner: GateWallPersonnelBanner | None = None
    recent_events: list[GateWallLiveEvent] = Field(default_factory=list)


class UnitAttendanceBucket(_ImmutableContract):
    """Per-unit daily IN/OUT/denied punch counts paired with live inside headcount."""

    unit_or_org: str
    accepted_in_count: int
    accepted_out_count: int
    denied_count: int
    currently_inside_count: int


class DailyInOutReportResponse(_ImmutableContract):
    """Station-wide daily attendance summary and unit-wise breakdown in IST."""

    report_date_ist: date
    total_accepted_in: int
    total_accepted_out: int
    total_duplicate_ignored: int
    total_denied: int
    unique_personnel_seen: int
    unit_breakdown: list[UnitAttendanceBucket]


class CommandLogSearchItem(_ImmutableContract):
    """Multi-parameter gate transaction search projection with unit and approver lineage."""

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
    unit_or_org: str | None = None
    residency_type: str | None = None
    verify_method: VerificationMethod
    decision: PunchDecision
    resulting_presence: PresenceState | None
    approver_lineage_snapshot: dict[str, Any] | None
    manual_action_by: str | None = None


class CustomFieldDefinition(_ImmutableContract):
    """No-code custom enrollment field schema validated on identity creation."""

    field_key: str
    label: str
    field_type: CustomFieldType
    applies_to_modules: list[EnrollmentModule] = Field(min_length=1)
    allowed_options: list[str] = Field(default_factory=list)
    required: bool = False
    is_active: bool = True

    @field_validator("field_key")
    @classmethod
    def _validate_field_key(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "field_key").lower()
        if _is_forbidden_dpdp_key(normalized):
            raise ValueError(f"field_key {normalized!r} violates DPDP-23")
        _assert_dpdp_safe_str(normalized, "field_key")
        if _CUSTOM_FIELD_KEY_RE.fullmatch(normalized) is None:
            raise ValueError("field_key must match ^[a-z][a-z0-9_]{1,63}$ (lowercase snake_case)")
        return normalized

    @field_validator("label")
    @classmethod
    def _validate_label(cls, value: str) -> str:
        return _assert_dpdp_safe_str(_normalize_required_text(value, "label"), "label")

    @field_validator("applies_to_modules")
    @classmethod
    def _dedupe_modules(cls, value: list[EnrollmentModule]) -> list[EnrollmentModule]:
        return list(dict.fromkeys(value))

    @field_validator("allowed_options")
    @classmethod
    def _validate_options(cls, value: list[str]) -> list[str]:
        deduped: list[str] = []
        seen: set[str] = set()
        for item in value:
            cleaned = _assert_dpdp_safe_str(
                _normalize_required_text(item, "allowed_options"),
                "allowed_options",
            )
            if cleaned not in seen:
                seen.add(cleaned)
                deduped.append(cleaned)
        return deduped

    @model_validator(mode="after")
    def _validate_enum_options(self) -> "CustomFieldDefinition":
        if self.field_type is CustomFieldType.SELECT_ENUM and not self.allowed_options:
            raise ValueError("SELECT_ENUM custom field requires non-empty allowed_options")
        return self


def _normalize_category_cooldown_map(raw: dict[str, int]) -> dict[str, int]:
    normalized: dict[str, int] = {}
    for raw_key, sec in raw.items():
        cat = StationCategory(str(raw_key).strip().upper())
        if sec < 10 or sec > 3600:
            raise ValueError(
                f"Cooldown override for {cat.value} must be between 10 and 3600 seconds"
            )
        normalized[cat.value] = int(sec)
    return normalized


def _normalize_category_validity_map(raw: dict[str, int]) -> dict[str, int]:
    merged = dict(DEFAULT_MAX_VALIDITY_DAYS_BY_CATEGORY)
    for raw_key, days in raw.items():
        cat = StationCategory(str(raw_key).strip().upper())
        if days < 1 or days > _MAX_VALIDITY_SPAN_DAYS:
            raise ValueError(
                f"Max validity days for {cat.value} must be between 1 and {_MAX_VALIDITY_SPAN_DAYS}"
            )
        merged[cat.value] = int(days)
    return merged


def _normalize_gate_list(raw: list[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for gate in raw:
        norm = _normalize_required_text(gate, "gate_id").upper()
        if norm not in seen:
            seen.add(norm)
            deduped.append(norm)
    return deduped


class StationPolicyPayload(_ImmutableContract):
    """Versioned station AOC policies, cooldowns, validity caps, and no-code custom fields."""

    school_student_biometric_required: bool = False
    visitor_escort_zones: list[SecurityZone] = Field(
        default_factory=lambda: [SecurityZone.TECHNICAL_RED]
    )
    provisional_pv_allowed: bool = True
    provisional_pv_grace_days: int = Field(default=30, ge=0, le=180)
    veteran_fast_track_enabled: bool = True
    veteran_fast_track_gates: list[str] = Field(default_factory=lambda: ["G6_WELFARE", "G2_MAIN"])
    default_duplicate_cooldown_sec: int = Field(default=60, ge=10, le=3600)
    category_cooldown_overrides: dict[str, int] = Field(default_factory=dict)
    max_validity_days_by_category: dict[str, int] = Field(
        default_factory=lambda: dict(DEFAULT_MAX_VALIDITY_DAYS_BY_CATEGORY)
    )
    vehicle_yellow_warning_days: int = Field(default=30, ge=1, le=90)
    vehicle_include_month_end_horizon: bool = True
    late_exit_action_mode: LateExitActionMode = LateExitActionMode.ALLOW_WITH_ALERT
    watchdog_shift_grace_minutes: int = Field(default=15, ge=0, le=240)
    watchdog_max_outsider_hours: int = Field(default=14, ge=1, le=72)
    watchdog_max_vehicle_hours: int = Field(default=16, ge=1, le=168)
    living_in_cutoff_time_ist: str = "20:00"
    custom_field_definitions: list[CustomFieldDefinition] = Field(default_factory=list)

    @field_validator("living_in_cutoff_time_ist", mode="before")
    @classmethod
    def _validate_living_in_cutoff(cls, value: Any) -> str:
        return normalize_time_24h(value, "living_in_cutoff_time_ist") or "20:00"

    @field_validator("visitor_escort_zones")
    @classmethod
    def _dedupe_zones(cls, value: list[SecurityZone]) -> list[SecurityZone]:
        return list(dict.fromkeys(value))

    @field_validator("veteran_fast_track_gates")
    @classmethod
    def _normalize_fast_track_gates(cls, value: list[str]) -> list[str]:
        return _normalize_gate_list(value)

    @field_validator("category_cooldown_overrides")
    @classmethod
    def _validate_cooldown_overrides(cls, value: dict[str, int]) -> dict[str, int]:
        return _normalize_category_cooldown_map(value)

    @field_validator("max_validity_days_by_category")
    @classmethod
    def _validate_validity_caps(cls, value: dict[str, int]) -> dict[str, int]:
        return _normalize_category_validity_map(value)

    @model_validator(mode="after")
    def _validate_unique_custom_field_keys(self) -> "StationPolicyPayload":
        seen: set[str] = set()
        for defn in self.custom_field_definitions:
            if defn.field_key in seen:
                raise ValueError(f"Duplicate custom field_key: {defn.field_key!r}")
            seen.add(defn.field_key)
        return self


class StationPolicyUpdateRequest(_ImmutableContract):
    """Partial or full station policy update producing an append-only policy version."""

    change_summary: str = Field(default="Updated station policy", min_length=3, max_length=240)
    school_student_biometric_required: bool | None = None
    visitor_escort_zones: list[SecurityZone] | None = None
    provisional_pv_allowed: bool | None = None
    provisional_pv_grace_days: int | None = Field(default=None, ge=0, le=180)
    veteran_fast_track_enabled: bool | None = None
    veteran_fast_track_gates: list[str] | None = None
    default_duplicate_cooldown_sec: int | None = Field(default=None, ge=10, le=3600)
    category_cooldown_overrides: dict[str, int] | None = None
    max_validity_days_by_category: dict[str, int] | None = None
    vehicle_yellow_warning_days: int | None = Field(default=None, ge=1, le=90)
    vehicle_include_month_end_horizon: bool | None = None
    late_exit_action_mode: LateExitActionMode | None = None
    watchdog_shift_grace_minutes: int | None = Field(default=None, ge=0, le=240)
    watchdog_max_outsider_hours: int | None = Field(default=None, ge=1, le=72)
    watchdog_max_vehicle_hours: int | None = Field(default=None, ge=1, le=168)
    living_in_cutoff_time_ist: str | None = None
    custom_field_definitions: list[CustomFieldDefinition] | None = None

    @field_validator("living_in_cutoff_time_ist", mode="before")
    @classmethod
    def _validate_living_in_cutoff_opt(cls, value: Any) -> str | None:
        return normalize_time_24h(value, "living_in_cutoff_time_ist")

    @field_validator("change_summary")
    @classmethod
    def _validate_summary(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "change_summary")
        if len(normalized) < 3:
            raise ValueError("change_summary must be at least 3 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, "change_summary")

    @field_validator("visitor_escort_zones")
    @classmethod
    def _dedupe_zones(cls, value: list[SecurityZone] | None) -> list[SecurityZone] | None:
        return list(dict.fromkeys(value)) if value is not None else None

    @field_validator("veteran_fast_track_gates")
    @classmethod
    def _normalize_gates(cls, value: list[str] | None) -> list[str] | None:
        return _normalize_gate_list(value) if value is not None else None

    @field_validator("category_cooldown_overrides")
    @classmethod
    def _validate_cooldowns(cls, value: dict[str, int] | None) -> dict[str, int] | None:
        return _normalize_category_cooldown_map(value) if value is not None else None

    @field_validator("max_validity_days_by_category")
    @classmethod
    def _validate_caps(cls, value: dict[str, int] | None) -> dict[str, int] | None:
        return _normalize_category_validity_map(value) if value is not None else None


class PolicyRollbackRequest(_ImmutableContract):
    """Optional audit note supplied during 1-click policy rollback."""

    change_summary: str | None = Field(default=None, min_length=3, max_length=240)

    @field_validator("change_summary")
    @classmethod
    def _validate_summary(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "change_summary")
        if normalized is None:
            return None
        if len(normalized) < 3:
            raise ValueError("change_summary must be at least 3 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, "change_summary")


class StationPolicyVersionResponse(_ResponseContract):
    """Versioned station policy snapshot returned by active and history endpoints."""

    version_no: int
    policy_id: UUID
    is_active: bool
    change_summary: str
    policy_payload: StationPolicyPayload
    created_by_service_no: str
    approver_stamp: ApproverStampRecord | None = None
    created_at: datetime


class GateCapabilityUpdateRequest(_ImmutableContract):
    """Self-upgrade or self-degrade posture & hardware capability update for a gate."""

    posture_level: GatePostureLevel | None = None
    biometric_face_enabled: bool | None = None
    biometric_finger_enabled: bool | None = None
    rfid_card_enabled: bool | None = None
    anpr_enforcement_enabled: bool | None = None
    block_yellow_vehicles: bool | None = None
    tv_wall_broadcast_enabled: bool | None = None
    time_window_check_enabled: bool | None = None
    random_ba_check_pct: int | None = Field(default=None, ge=0, le=100)
    degraded_reason: str | None = Field(default=None, max_length=240)
    auto_restore_at: datetime | None = None

    @field_validator("degraded_reason")
    @classmethod
    def _validate_degraded_reason(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "degraded_reason")
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, "degraded_reason")


class GateCapabilityProfileResponse(_ResponseContract):
    """Effective per-gate operational posture, modality flags, and auto-restore timer."""

    gate_id: str
    posture_level: GatePostureLevel
    biometric_face_enabled: bool
    biometric_finger_enabled: bool
    rfid_card_enabled: bool
    anpr_enforcement_enabled: bool
    block_yellow_vehicles: bool
    tv_wall_broadcast_enabled: bool
    time_window_check_enabled: bool
    random_ba_check_pct: int
    degraded_reason: str | None = None
    auto_restore_at: datetime | None = None
    is_auto_restored: bool = False
    updated_by_service_no: str
    approver_stamp: ApproverStampRecord | None = None
    updated_at: datetime


class RuleConditionSpec(_ImmutableContract):
    """Zero-eval structural predicate matcher for no-code CustomAccessRule evaluation."""

    categories: list[StationCategory] = Field(default_factory=list)
    gate_ids: list[str] = Field(default_factory=list)
    verify_methods: list[VerificationMethod] = Field(default_factory=list)
    vehicle_categories: list[VehicleCategory] = Field(default_factory=list)
    weekdays: list[int] = Field(default_factory=list)
    start_time_ist: time | None = None
    end_time_ist: time | None = None
    residency_types: list[str] = Field(default_factory=list)

    @field_validator("residency_types", mode="before")
    @classmethod
    def _validate_rule_residency_types(cls, value: Any) -> list[str]:
        if not value:
            return []
        return [normalize_residency_type(item, field_label="residency_types") for item in value]

    pv_statuses: list[PoliceVerificationStatus] = Field(default_factory=list)
    custom_metadata_equals: dict[str, Any] = Field(default_factory=dict)

    @field_validator("gate_ids")
    @classmethod
    def _normalize_gates(cls, value: list[str]) -> list[str]:
        return _normalize_gate_list(value)

    @field_validator("weekdays")
    @classmethod
    def _validate_weekdays(cls, value: list[int]) -> list[int]:
        deduped = list(dict.fromkeys(value))
        if any(day < 0 or day > 6 for day in deduped):
            raise ValueError("weekdays entries must be integers in range 0..6")
        return deduped

    @field_validator("custom_metadata_equals")
    @classmethod
    def _validate_metadata_equals(cls, value: dict[str, Any]) -> dict[str, Any]:
        checked = _assert_dpdp_safe_value(value, "custom_metadata_equals")
        if not isinstance(checked, dict):  # pragma: no cover
            raise ValueError("custom_metadata_equals must be a mapping")
        return checked

    @model_validator(mode="after")
    def _validate_time_pair(self) -> "RuleConditionSpec":
        if (self.start_time_ist is None) != (self.end_time_ist is None):
            raise ValueError("start_time_ist and end_time_ist must both be set or both omitted")
        return self


class CustomAccessRuleCreateRequest(_ImmutableContract):
    """Create a declarative no-code IF-THEN access or compliance rule."""

    rule_code: str
    display_name: str
    priority: int = Field(default=100, ge=1, le=10000)
    is_enabled: bool = True
    target_scope: RuleTargetScope
    conditions: RuleConditionSpec = Field(default_factory=RuleConditionSpec)
    effect_kind: RuleEffectKind
    effect_value_int: int | None = Field(default=None, ge=0, le=3600)
    rule_message: str = Field(min_length=3, max_length=240)
    valid_from: datetime | None = None
    valid_until: datetime | None = None

    @field_validator("rule_code")
    @classmethod
    def _validate_rule_code(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "rule_code").upper()
        _assert_dpdp_safe_str(normalized, "rule_code")
        if _RULE_CODE_RE.fullmatch(normalized) is None:
            raise ValueError("rule_code must match ^[A-Z0-9][A-Z0-9_-]{1,63}$")
        return normalized

    @field_validator("display_name", "rule_message")
    @classmethod
    def _validate_rule_texts(cls, value: str, info: Any) -> str:
        normalized = _normalize_required_text(value, str(info.field_name))
        if str(info.field_name) == "rule_message" and len(normalized) < 3:
            raise ValueError("rule_message must be at least 3 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, str(info.field_name))


class CustomAccessRuleUpdateRequest(_ImmutableContract):
    """Partial update payload for an existing no-code CustomAccessRule."""

    display_name: str | None = None
    priority: int | None = Field(default=None, ge=1, le=10000)
    is_enabled: bool | None = None
    target_scope: RuleTargetScope | None = None
    conditions: RuleConditionSpec | None = None
    effect_kind: RuleEffectKind | None = None
    effect_value_int: int | None = Field(default=None, ge=0, le=3600)
    rule_message: str | None = Field(default=None, min_length=3, max_length=240)
    valid_from: datetime | None = None
    valid_until: datetime | None = None

    @field_validator("display_name", "rule_message")
    @classmethod
    def _validate_opt_texts(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        if str(info.field_name) == "rule_message" and len(normalized) < 3:
            raise ValueError("rule_message must be at least 3 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, str(info.field_name))


class CustomAccessRuleResponse(_ResponseContract):
    """Persisted no-code access or compliance rule."""

    id: UUID
    rule_code: str
    display_name: str
    priority: int
    is_enabled: bool
    target_scope: RuleTargetScope
    conditions: RuleConditionSpec
    effect_kind: RuleEffectKind
    effect_value_int: int | None
    rule_message: str
    valid_from: datetime | None
    valid_until: datetime | None
    created_by_service_no: str
    approver_stamp: ApproverStampRecord | None = None
    updated_at: datetime


class CustomAccessRuleDeleteResponse(_ImmutableContract):
    """Confirmation of deleted CustomAccessRule."""

    deleted: bool = True
    rule_id: UUID
    rule_code: str


class RoleCapabilityGrantInput(_ImmutableContract):
    """Single role sub-capability toggle update."""

    capability_key: RoleCapabilityKey
    is_allowed: bool
    requires_approver_ticket: bool = False


class RoleCapabilitiesUpdateRequest(_ImmutableContract):
    """Update one or more sub-capability grants for a non-MASTER_ADMIN role."""

    grants: list[RoleCapabilityGrantInput] = Field(default_factory=list)
    capability_key: RoleCapabilityKey | None = None
    is_allowed: bool | None = None
    requires_approver_ticket: bool = False

    @model_validator(mode="after")
    def _normalize_grants(self) -> "RoleCapabilitiesUpdateRequest":
        resolved = list(self.grants)
        if not resolved and self.capability_key is not None and self.is_allowed is not None:
            resolved = [
                RoleCapabilityGrantInput(
                    capability_key=self.capability_key,
                    is_allowed=self.is_allowed,
                    requires_approver_ticket=self.requires_approver_ticket,
                )
            ]
        if not resolved:
            raise ValueError(
                "At least one grant entry (or capability_key + is_allowed) must be provided"
            )
        seen: set[RoleCapabilityKey] = set()
        for item in resolved:
            if item.capability_key in seen:
                raise ValueError(f"Duplicate capability_key in grants: {item.capability_key.value}")
            seen.add(item.capability_key)
        object.__setattr__(self, "grants", resolved)
        return self


class RoleCapabilityGrantResponse(_ResponseContract):
    """Persisted or effective role sub-capability permission toggle."""

    role: SystemRole
    capability_key: RoleCapabilityKey
    is_allowed: bool
    requires_approver_ticket: bool
    updated_by_service_no: str
    updated_at: datetime


class RoleCapabilitiesResponse(_ImmutableContract):
    """Full list of capability grants for one role."""

    role: SystemRole
    grants: list[RoleCapabilityGrantResponse]


class TarangShaktiToggleRequest(_ImmutableContract):
    """1-click Tarang Shakti emergency gate activation/deactivation payload."""

    activate: bool
    reason: str = Field(min_length=3, max_length=240)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "reason")
        if len(normalized) < 3:
            raise ValueError("reason must be at least 3 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, "reason")


class TarangShaktiToggleResponse(_ImmutableContract):
    """Outcome of 1-click Tarang Shakti emergency gate activation or standby return."""

    activated: bool
    gate_id: str
    posture_level: GatePostureLevel
    operational_mode: DeviceOperationalMode
    affected_device_serials: list[str]
    queued_commands: int
    reason: str
    toggled_at: datetime
    audit_id: UUID


class ActiveGovernanceBootstrapResponse(_ImmutableContract):
    """Single UI bootstrap snapshot of policy, gate postures, custom rules, and role matrix."""

    active_policy: StationPolicyVersionResponse
    gate_capabilities: list[GateCapabilityProfileResponse]
    custom_rules: list[CustomAccessRuleResponse]
    role_capability_grants: list[RoleCapabilityGrantResponse]
    role_capability_matrix: dict[str, dict[str, RoleCapabilityGrantResponse]]


_WORKSTATION_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,63}$")


def _normalize_workstation_code(value: str) -> str:
    normalized = _normalize_required_text(value, "workstation_code").upper()
    _assert_dpdp_safe_str(normalized, "workstation_code")
    if _WORKSTATION_CODE_RE.fullmatch(normalized) is None:
        raise ValueError("workstation_code must match ^[A-Z0-9][A-Z0-9_-]{1,63}$")
    return normalized


class WorkstationNodeRegisterRequest(_ImmutableContract):
    """Register or update a workstation running afs-edge-agent and issue its EDGE_NODE token."""

    workstation_code: str
    display_name: str = Field(min_length=2, max_length=160)
    assigned_gate_id: str
    lan_ip_address: str | None = None
    mac_address: str | None = None
    workstation_role: WorkstationRole = WorkstationRole.MAIN_GATE_WORKSTATION
    is_hot_standby: bool = False
    software_version: str = Field(default="0.8.5", min_length=1, max_length=48)
    ttl_days: int = Field(default=365, ge=1, le=1825)

    @field_validator("workstation_code")
    @classmethod
    def _validate_workstation_code(cls, value: str) -> str:
        return _normalize_workstation_code(value)

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "display_name")
        if len(normalized) < 2:
            raise ValueError("display_name must be at least 2 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, "display_name")

    @field_validator("assigned_gate_id")
    @classmethod
    def _validate_gate_id(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "assigned_gate_id").upper()
        return _assert_dpdp_safe_str(normalized, "assigned_gate_id")

    @field_validator("lan_ip_address")
    @classmethod
    def _validate_lan_ip(cls, value: str | None) -> str | None:
        return _normalize_ip_address(value)

    @field_validator("mac_address")
    @classmethod
    def _validate_mac_address(cls, value: str | None) -> str | None:
        return _normalize_mac_address(value)

    @field_validator("software_version")
    @classmethod
    def _validate_sw_ver(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "software_version"),
            "software_version",
        )


class WorkstationNodeUpdateRequest(_ImmutableContract):
    """Update workstation display name, gate location, IP/MAC binding, role, or enabled state."""

    display_name: str | None = Field(default=None, min_length=2, max_length=160)
    assigned_gate_id: str | None = None
    lan_ip_address: str | None = None
    mac_address: str | None = None
    workstation_role: WorkstationRole | None = None
    is_hot_standby: bool | None = None
    is_enabled: bool | None = None

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = _normalize_required_text(value, "display_name")
        if len(normalized) < 2:
            raise ValueError("display_name must be at least 2 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, "display_name")

    @field_validator("assigned_gate_id")
    @classmethod
    def _validate_gate_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "assigned_gate_id").upper(),
            "assigned_gate_id",
        )

    @field_validator("lan_ip_address")
    @classmethod
    def _validate_lan_ip(cls, value: str | None) -> str | None:
        return _normalize_ip_address(value)

    @field_validator("mac_address")
    @classmethod
    def _validate_mac_address(cls, value: str | None) -> str | None:
        return _normalize_mac_address(value)


class WorkstationNodeTokenResponse(_ImmutableContract):
    """Issued scoped EDGE_NODE credential returned upon workstation registration."""

    node_id: UUID
    workstation_code: str
    display_name: str
    assigned_gate_id: str
    workstation_role: WorkstationRole = WorkstationRole.MAIN_GATE_WORKSTATION
    mac_address: str | None = None
    is_hot_standby: bool
    token_kind: Literal["EDGE_NODE"] = Field(default="EDGE_NODE")
    edge_node_token: str
    expires_at: datetime


class WorkstationNodeDeleteResponse(_ImmutableContract):
    """Outcome of deleting or archiving a registered workstation node."""

    workstation_code: str
    removed: bool
    archived_for_history: bool = False
    detail: str


class WorkstationNodeResponse(_ResponseContract):
    """Live telemetry projection of a registered workstation node."""

    id: UUID
    workstation_code: str
    display_name: str
    assigned_gate_id: str
    lan_ip_address: str | None
    mac_address: str | None = None
    workstation_role: WorkstationRole | None = None
    is_hot_standby: bool
    operating_mode: EdgeOperatingMode
    software_version: str
    last_synced_watermark: datetime | None
    last_heartbeat_at: datetime | None
    outbox_pending_count: int
    ssd_free_gb: float | None
    hdd_free_gb: float | None
    replication_lag_ms: int | None = None
    last_mirrored_backup_id: UUID | None = None
    last_mirrored_at: datetime | None = None
    is_enabled: bool
    is_archived: bool = False
    registered_by_service_no: str
    created_at: datetime
    updated_at: datetime
    adb_ba_enabled: bool = False
    adb_ba_state: EdgeHardwareDeviceState | None = None
    adb_ba_serial: str | None = None
    adb_ba_model: str | None = None
    adb_ba_battery_level: int | None = None
    adb_ba_usb_powered: bool | None = None
    adb_ba_detail: str | None = None
    qr_reader_enabled: bool = False
    anpr_enabled: bool = False


class EdgeHeartbeatRequest(_ImmutableContract):
    """Periodic workstation telemetry heartbeat sent by afs-edge-agent to ML110."""

    operating_mode: EdgeOperatingMode
    last_synced_watermark: datetime | None = None
    outbox_pending_count: int = Field(default=0, ge=0)
    ssd_free_gb: float | None = Field(default=None, ge=0.0)
    hdd_free_gb: float | None = Field(default=None, ge=0.0)
    replication_lag_ms: int | None = Field(default=None, ge=0)
    last_mirrored_backup_id: UUID | None = None
    last_mirrored_at: datetime | None = None
    software_version: str = Field(default="0.8.5", min_length=1, max_length=48)
    lan_ip_address: str | None = None
    adb_ba_enabled: bool = False
    adb_ba_state: EdgeHardwareDeviceState | None = None
    adb_ba_serial: str | None = None
    adb_ba_model: str | None = None
    adb_ba_battery_level: int | None = Field(default=None, ge=0, le=100)
    adb_ba_usb_powered: bool | None = None
    adb_ba_detail: str | None = None
    qr_reader_enabled: bool = False
    anpr_enabled: bool = False

    @field_validator("last_mirrored_at")
    @classmethod
    def _validate_last_mirrored_at(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return _ensure_ist_aware(value).astimezone(UTC)

    @field_validator("software_version")
    @classmethod
    def _validate_sw_ver(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "software_version"),
            "software_version",
        )

    @field_validator("lan_ip_address")
    @classmethod
    def _validate_lan_ip(cls, value: str | None) -> str | None:
        return _normalize_ip_address(value)


class EdgeHeartbeatResponse(_ImmutableContract):
    """Core server acknowledgement returned to workstation edge heartbeat."""

    node_id: UUID
    workstation_code: str
    operating_mode: EdgeOperatingMode
    last_heartbeat_at: datetime
    last_synced_watermark: datetime | None
    outbox_pending_count: int
    replication_lag_ms: int | None = None
    last_mirrored_backup_id: UUID | None = None
    last_mirrored_at: datetime | None = None
    server_time_utc: datetime


class EdgePolicyBundlePayload(_ImmutableContract):
    """Complete governance, gate capability, rule, and access-window snapshot for Island Mode."""

    active_policy: StationPolicyVersionResponse
    gate_capabilities: list[GateCapabilityProfileResponse] = Field(default_factory=list)
    custom_rules: list[CustomAccessRuleResponse] = Field(default_factory=list)
    access_windows: list[GateAccessWindowResponse] = Field(default_factory=list)


class IdentityEdgeCacheItem(_ImmutableContract):
    """Compact identity replica item (zero biometric templates) for edge workstation NVMe."""

    id: UUID
    device_pin: int | None
    display_pass_code: str
    full_name: str
    rank_or_title: str | None = None
    category: StationCategory
    unit_or_org: str | None = None
    residency_type: str
    status: IdentityStatus
    pv_status: PoliceVerificationStatus = PoliceVerificationStatus.NOT_REQUIRED
    valid_from: date
    valid_until: date
    presence_state: PresenceState
    last_accepted_punch_at: datetime | None = None
    last_gate_id: str | None = None
    gate_permissions: list[GatePermissionInput] = Field(default_factory=list)
    form_template_key: str | None = None
    custom_metadata: dict[str, Any] = Field(default_factory=dict)
    created_approver_stamp: dict[str, Any] = Field(default_factory=dict)
    updated_at: datetime


class VehicleEdgeCacheItem(_ImmutableContract):
    """Compact vehicle compliance replica item for edge ANPR evaluation in Island Mode."""

    id: UUID
    vehicle_pass_code: str
    plate_number_normalized: str
    plate_format: PlateFormat
    owner_identity_id: UUID
    owner_summary: str | None = None
    owner_status: IdentityStatus | None = None
    owner_valid_until: date | None = None
    owner_category: StationCategory | None = None
    owner_residency_type: str | None = None
    owner_pv_status: PoliceVerificationStatus | None = None
    owner_custom_metadata: dict[str, Any] = Field(default_factory=dict)
    vehicle_category: VehicleCategory
    make_model: str
    color: str
    station_permit_no: str | None = None
    rfid_tag_uid: str | None = None
    rc_number: str | None = None
    rc_expiry: date | None = None
    dl_number: str | None = None
    dl_holder_name: str | None = None
    dl_expiry: date | None = None
    insurance_policy_no: str | None = None
    insurance_provider: str | None = None
    insurance_expiry: date | None = None
    puc_number: str | None = None
    puc_expiry: date | None = None
    permit_valid_from: date
    permit_valid_until: date
    exempt_documents: list[str] = Field(default_factory=list)
    status: VehicleStatus
    status_reason: str | None = None
    is_blacklisted: bool
    presence_state: PresenceState
    last_accepted_scan_at: datetime | None = None
    last_gate_id: str | None = None
    updated_at: datetime


class VisitorPassEdgeCacheItem(_ImmutableContract):
    """Compact visitor pass replica item (no raw QR or photos) for offline checkout/BA."""

    id: UUID
    pass_number: str
    visitor_full_name: str
    assigned_zone: SecurityZone
    granular_subzones: list[str] = Field(default_factory=list)
    host_identity_id: UUID
    host_quarter_or_unit: str
    escort_identity_id: UUID | None = None
    rfid_card_number: int | None = None
    purpose_of_visit: str
    checked_in_gate_id: str
    valid_from: datetime
    valid_until: datetime
    checked_out_at: datetime | None = None
    checked_out_gate_id: str | None = None
    status: VisitorPassStatus
    updated_at: datetime


class EdgeDeltaSnapshotResponse(_ImmutableContract):
    """Paginated watermark delta snapshot served from ML110 to edge workstations."""

    server_watermark_utc: datetime
    active_policy_bundle: EdgePolicyBundlePayload
    devices: list[DeviceResponse] = Field(default_factory=list)
    identities: list[IdentityEdgeCacheItem] = Field(default_factory=list)
    vehicles: list[VehicleEdgeCacheItem] = Field(default_factory=list)
    visitor_passes: list[VisitorPassEdgeCacheItem] = Field(default_factory=list)
    rfid_cards: list[RfidCardResponse] = Field(default_factory=list)
    next_since_utc: datetime | None = None
    next_cursor: str | None = None
    has_more: bool = False


class OfflineAdmsPunchPayload(_ImmutableContract):
    """Outbox payload for an ADMS FRT punch processed locally in Island Mode."""

    device_serial: str
    device_display_name: str
    device_pin: int = Field(ge=1, le=2_147_483_647)
    identity_id: UUID | None = None
    verify_method: VerificationMethod
    decision: PunchDecision
    resulting_presence: PresenceState | None = None
    raw_attlog_line: str = Field(min_length=1, max_length=1024)

    @field_validator("device_serial")
    @classmethod
    def _validate_serial(cls, value: str) -> str:
        return _normalize_serial(value)

    @field_validator("device_display_name")
    @classmethod
    def _validate_disp_name(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "device_display_name"),
            "device_display_name",
        )


class OfflineVehicleAnprPayload(_ImmutableContract):
    """Outbox payload for an ANPR vehicle scan processed locally in Island Mode."""

    raw_plate_text: str = Field(min_length=1, max_length=64)
    plate_number_normalized: str = Field(min_length=1, max_length=32)
    plate_format: PlateFormat
    lane_type: LaneType = LaneType.FOUR_WHEELER
    camera_id: str | None = None
    direction_requested: Literal["IN", "OUT", "AUTO"] = "AUTO"
    ocr_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source_mode: Literal["EDGE_ANPR_GPU", "SENTRY_MANUAL"] = "EDGE_ANPR_GPU"
    vehicle_id: UUID | None = None
    owner_identity_id: UUID | None = None
    alert_tier: ComplianceAlertTier
    primary_reason: str
    movement_decision: PunchDecision
    resulting_presence: PresenceState | None = None
    led_banner_snapshot: GateLedVehicleBannerPayload


class OfflineVisitorCheckoutPayload(_ImmutableContract):
    """Outbox payload for a visitor pass checkout executed locally in Island Mode."""

    visitor_pass_id: UUID
    pass_number: str | None = None
    device_serial: str | None = None
    rfid_card_number: int | None = Field(default=None, ge=1, le=200)
    actor_service_no: str
    notes: str | None = Field(default=None, max_length=240)

    @field_validator("device_serial")
    @classmethod
    def _validate_serial(cls, value: str | None) -> str | None:
        return _normalize_serial(value) if value is not None else None

    @field_validator("actor_service_no")
    @classmethod
    def _validate_actor(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "actor_service_no"),
            "actor_service_no",
        )

    @field_validator("notes")
    @classmethod
    def _validate_notes(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "notes")
        return _assert_dpdp_safe_str(normalized, "notes") if normalized is not None else None


class OfflineBaCheckPayload(_ImmutableContract):
    """Outbox payload for a gate Breathalyzer test conducted locally in Island Mode."""

    device_serial: str | None = None
    analyzer_serial_no: str
    subject_identity_id: UUID | None = None
    subject_visitor_pass_id: UUID | None = None
    bac_mg_per_100ml: float = Field(ge=0.0, le=500.0)
    result: BreathalyzerResult
    conducted_by_service_no: str
    notes: str | None = Field(default=None, max_length=240)

    @field_validator("device_serial")
    @classmethod
    def _validate_serial(cls, value: str | None) -> str | None:
        return _normalize_serial(value) if value is not None else None

    @field_validator("analyzer_serial_no")
    @classmethod
    def _validate_analyzer(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "analyzer_serial_no").upper(),
            "analyzer_serial_no",
        )

    @field_validator("conducted_by_service_no")
    @classmethod
    def _validate_actor(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "conducted_by_service_no"),
            "conducted_by_service_no",
        )

    @field_validator("notes")
    @classmethod
    def _validate_notes(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "notes")
        return _assert_dpdp_safe_str(normalized, "notes") if normalized is not None else None

    @model_validator(mode="after")
    def _validate_subject(self) -> "OfflineBaCheckPayload":
        if (self.subject_identity_id is not None) == (self.subject_visitor_pass_id is not None):
            raise ValueError(
                "Exactly one of subject_identity_id or subject_visitor_pass_id is required"
            )
        return self


class OfflineManualCheckoutPayload(_ImmutableContract):
    """Outbox payload for a manual sentry checkout executed locally in Island Mode."""

    subject_kind: ManualCheckoutSubjectKind
    subject_id: UUID
    actor_service_no: str
    reason_note: str = Field(min_length=5, max_length=240)
    device_serial: str | None = None

    @field_validator("device_serial")
    @classmethod
    def _validate_serial(cls, value: str | None) -> str | None:
        return _normalize_serial(value) if value is not None else None

    @field_validator("actor_service_no")
    @classmethod
    def _validate_actor(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "actor_service_no"),
            "actor_service_no",
        )

    @field_validator("reason_note")
    @classmethod
    def _validate_reason_note(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "reason_note")
        if len(normalized) < 5:
            raise ValueError("reason_note must be at least 5 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, "reason_note")


EdgeOutboxPayloadUnion = (
    OfflineAdmsPunchPayload
    | OfflineVehicleAnprPayload
    | OfflineVisitorCheckoutPayload
    | OfflineBaCheckPayload
    | OfflineManualCheckoutPayload
)

_OUTBOX_PAYLOAD_MAP: dict[EdgeOutboxEventKind, type[_ImmutableContract]] = {
    EdgeOutboxEventKind.OFFLINE_ADMS_PUNCH: OfflineAdmsPunchPayload,
    EdgeOutboxEventKind.OFFLINE_VEHICLE_ANPR: OfflineVehicleAnprPayload,
    EdgeOutboxEventKind.OFFLINE_VISITOR_CHECKOUT: OfflineVisitorCheckoutPayload,
    EdgeOutboxEventKind.OFFLINE_BA_CHECK: OfflineBaCheckPayload,
    EdgeOutboxEventKind.OFFLINE_MANUAL_CHECKOUT: OfflineManualCheckoutPayload,
}


class EdgeOutboxEventItem(_ImmutableContract):
    """Single deterministic AES-256-GCM outbox event queued on an edge workstation."""

    outbox_event_id: UUID
    event_kind: EdgeOutboxEventKind
    occurred_at: datetime
    gate_id: str
    payload: EdgeOutboxPayloadUnion

    @field_validator("gate_id")
    @classmethod
    def _validate_gate_id(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "gate_id").upper()
        if normalized == "QRT_HANDHELD":
            raise ValueError(
                "QRT Roaming Handhelds must be assigned to an actual station gate "
                "(e.g. G1_TRICHY..G7_TARANG), not QRT_HANDHELD"
            )
        return normalized.upper()

    @field_validator("occurred_at")
    @classmethod
    def _validate_occurred_at(cls, value: datetime) -> datetime:
        return _ensure_ist_aware(value).astimezone(UTC)

    @model_validator(mode="before")
    @classmethod
    def _coerce_typed_payload(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw_kind = data.get("event_kind")
        raw_payload = data.get("payload")
        if raw_kind is None or not isinstance(raw_payload, dict):
            return data
        try:
            kind = EdgeOutboxEventKind(str(raw_kind))
        except ValueError:
            return data
        model_cls = _OUTBOX_PAYLOAD_MAP[kind]
        copied = dict(data)
        copied["payload"] = model_cls.model_validate(raw_payload)
        return copied

    @model_validator(mode="after")
    def _verify_payload_kind_match(self) -> "EdgeOutboxEventItem":
        expected_cls = _OUTBOX_PAYLOAD_MAP[self.event_kind]
        if not isinstance(self.payload, expected_cls):
            raise ValueError(
                f"event_kind {self.event_kind.value} requires {expected_cls.__name__}, "
                f"got {type(self.payload).__name__}"
            )
        return self


class EdgeReconcileBatchRequest(_ImmutableContract):
    """Chronologically ordered batch of 1..200 offline edge outbox events for reconciliation."""

    events: list[EdgeOutboxEventItem] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _validate_chronological_order(self) -> "EdgeReconcileBatchRequest":
        for idx in range(1, len(self.events)):
            if self.events[idx].occurred_at < self.events[idx - 1].occurred_at:
                raise ValueError(
                    "EdgeReconcileBatchRequest.events must be ordered chronologically "
                    "by occurred_at ASC"
                )
        return self


class EdgeReconcileBatchResponse(_ImmutableContract):
    """Idempotent batch reconciliation acknowledgement returned to afs-edge-agent."""

    acked_outbox_ids: list[UUID]
    applied_count: int
    duplicate_skipped_count: int


class EdgeAgentStatusResponse(_ImmutableContract):
    """Zero-PII operational telemetry snapshot exposed by local afs-edge-agent."""

    workstation_code: str
    assigned_gate_id: str
    operating_mode: EdgeOperatingMode
    is_hot_standby: bool
    last_synced_watermark: datetime | None = None
    last_sync_attempt_at: datetime | None = None
    last_sync_success_at: datetime | None = None
    last_error: str | None = None
    outbox_pending_count: int = 0
    cached_identities_count: int = 0
    cached_vehicles_count: int = 0
    cached_visitors_count: int = 0
    cached_devices_count: int = 0
    last_mirrored_backup_id: UUID | None = None
    last_mirrored_at: datetime | None = None


class ColdBootReconcileSummary(_ImmutableContract):
    """Deterministic outcome summary produced on ML110 cold-boot auto-reconciliation."""

    reconciled_at_utc: datetime
    as_of_date_ist: date
    dialect_name: str
    verified_partitions: list[str]
    partitions_ddl_executed: bool
    soft_deleted_pass_codes: list[str]
    pv_expired_pass_codes: list[str]
    adms_delete_commands_queued: int
    recovered_sent_commands: int
    audit_chain_valid: bool
    audit_checked_count: int
    audit_seal_id: UUID
    audit_seal_hash: str


class BackupCreateRequest(_ImmutableContract):
    """Trigger metadata for creating an encrypted .afsbkp station snapshot."""

    trigger_reason: str = Field(
        default="MANUAL_ADMIN_BACKUP",
        min_length=3,
        max_length=160,
    )

    @field_validator("trigger_reason")
    @classmethod
    def _validate_trigger_reason(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "trigger_reason")
        if len(normalized) < 3:
            raise ValueError("trigger_reason must be at least 3 non-whitespace characters")
        return _assert_dpdp_safe_str(normalized, "trigger_reason")


class BackupSnapshotResponse(_ResponseContract):
    """Metadata projection for a persisted AES-256-GCM .afsbkp backup archive."""

    id: UUID
    snapshot_code: str
    created_at: datetime
    retain_until: datetime
    status: BackupSnapshotStatus
    archive_filename: str
    byte_size: int
    ciphertext_sha256: str
    row_counts_json: dict[str, int]
    audit_tip_seq_no: int
    audit_tip_hash: str
    last_drill_verified_at: datetime | None = None
    created_by_service_no: str


class BackupLatestMetaResponse(_ImmutableContract):
    """Latest downloadable backup descriptor returned to authenticated edge workstations."""

    available: bool
    snapshot: BackupSnapshotResponse | None = None


class BackupRestoreDrillResponse(_ImmutableContract):
    """Live in-memory restore-drill verification result for an encrypted .afsbkp archive."""

    backup_id: UUID
    snapshot_code: str
    valid: bool
    status: BackupSnapshotStatus
    verified_tables: dict[str, int] = Field(default_factory=dict)
    verified_audit_entries: int = 0
    audit_tip_hash: str | None = None
    drill_duration_ms: int = 0
    verified_at_utc: datetime
    failure_reason: str | None = None


class BackupPruneRequest(_ImmutableContract):
    """Optional effective clock override for retention-safe expired backup pruning."""

    as_of_utc: datetime | None = None

    @field_validator("as_of_utc")
    @classmethod
    def _validate_as_of_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return _ensure_ist_aware(value).astimezone(UTC)


class BackupPruneResponse(_ImmutableContract):
    """Result summary of retention-guarded .afsbkp backup pruning."""

    as_of_utc: datetime
    pruned_snapshot_codes: list[str]
    retained_count: int


class HaWorkstationMirrorStatus(_ImmutableContract):
    """Replication lag and 1TB HDD encrypted backup mirror status for one workstation."""

    node_id: UUID
    workstation_code: str
    display_name: str
    assigned_gate_id: str
    ha_role: HaNodeRole
    is_hot_standby: bool
    operating_mode: EdgeOperatingMode
    replication_lag_ms: int | None = None
    last_mirrored_backup_id: UUID | None = None
    last_mirrored_at: datetime | None = None
    ssd_free_gb: float | None = None
    hdd_free_gb: float | None = None
    last_heartbeat_at: datetime | None = None
    is_mirror_current: bool = False


class HaClusterStatusResponse(_ImmutableContract):
    """Unified ML110 Primary, NVMe Hot-Standby, and 5-workstation HDD mirror telemetry."""

    generated_at_utc: datetime
    station_code: str
    primary_role: HaNodeRole = HaNodeRole.PRIMARY_SERVER
    primary_postgres_connected: bool
    primary_valkey_connected: bool
    backup_retention_days: int
    six_month_retention_compliant: bool
    total_available_backups: int
    latest_backup: BackupSnapshotResponse | None = None
    latest_backup_age_hours: float | None = None
    hot_standby_nodes: list[HaWorkstationMirrorStatus]
    workstations: list[HaWorkstationMirrorStatus]
    mirrored_workstations_count: int
    total_workstations_count: int


class CancelRemoteEnrollRequest(_ImmutableContract):
    """Stop or close active remote biometric capture mode on an enrollment terminal."""

    identity_id: UUID | None = None
    operator_id: UUID | None = None
    visitor_pass_id: UUID | None = None
    reason: str = "OPERATOR_CANCELLED"

    @model_validator(mode="after")
    def _validate_target(self) -> "CancelRemoteEnrollRequest":
        provided = sum(
            item is not None for item in (self.identity_id, self.operator_id, self.visitor_pass_id)
        )
        if provided != 1:
            raise ValueError("Specify exactly one of identity_id, operator_id, or visitor_pass_id")
        return self


class CancelRemoteEnrollResponse(_ImmutableContract):
    """Confirmation that pending/active FRT capture mode was cancelled on server and reader."""

    serial_number: str
    cancelled_queue_rows: int
    cancel_cmd_id: int | None
    status: str


class RemoteEnrollStatusResponse(_ImmutableContract):
    """Live polling state for timed Face/Finger FRT capture popups."""

    serial_number: str
    subject_id: UUID
    subject_kind: Literal["IDENTITY", "OPERATOR", "VISITOR"]
    visitor_pass_id: UUID | None = None
    device_pin: int | None
    face_enrolled: bool
    fingerprint_enrolled: bool
    captured_since_start: bool
    captured_kinds: list[BiometricCredentialKind]
    queue_status: str | None
    last_error: str | None = None
    credentials: list[BiometricCredentialSummary] = Field(default_factory=list)


class BiometricClearResponse(_ImmutableContract):
    """Confirmation of deleted Face/Finger templates and queued terminal delete commands."""

    subject_id: UUID
    device_pin: int | None
    cleared_count: int
    cleared_kinds: list[BiometricCredentialKind]
    queued_delete_commands: int


class OperatorBiometricCredentialSummary(_ResponseContract):
    """Safe metadata summary of an encrypted verifying officer biometric credential."""

    id: UUID
    operator_id: UUID
    credential_kind: BiometricCredentialKind
    slot_no: int
    bio_type_code: int
    major_ver: int
    minor_ver: int
    is_duress: bool
    payload_sha256: str
    byte_size: int
    captured_by_device_serial: str
    captured_at: datetime
    updated_at: datetime


class OperatorDetailResponse(_ResponseContract):
    """Operator / Verifying Officer view hydrated with desk PIN and FRT biometric status."""

    id: UUID
    service_no: str
    rank: str
    full_name: str
    role: SystemRole
    can_approve_passes: bool
    device_pin: int | None = None
    is_active: bool
    is_device_super_admin: bool = False
    linked_identity_id: UUID | None = None
    device_admin_valid_until: date | None = None
    face_enrolled: bool = False
    fingerprint_enrolled: bool = False
    biometric_count: int = 0
    credentials: list[OperatorBiometricCredentialSummary] = Field(default_factory=list)
    form_template_key: str | None = None
    custom_metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class OperatorDeleteResponse(_ResponseContract):
    """Outcome of removing a Console Operator, Verifier, or Admin account."""

    id: UUID
    service_no: str
    removed: bool
    cleared_biometrics_count: int = 0
    queued_device_deletes: int = 0
    detail: str


class OperatorUpdateRequest(_ImmutableContract):
    """Admin payload to update an operator's rank, name, role, status, password, or FRT PIN."""

    rank: str | None = None
    full_name: str | None = None
    role: SystemRole | None = None
    can_approve_passes: bool | None = None
    is_active: bool | None = None
    new_password: str | None = Field(default=None, min_length=8, max_length=128)
    enroll_on_frt: bool | None = None
    is_device_super_admin: bool | None = None
    linked_identity_id: UUID | None = None
    device_admin_valid_until: date | None = None
    custom_metadata: dict[str, Any] | None = None

    @field_validator("custom_metadata")
    @classmethod
    def _validate_operator_update_custom_meta(
        cls,
        value: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if value is None:
            return None
        checked = _assert_dpdp_safe_value(value, "custom_metadata")
        if not isinstance(checked, dict):  # pragma: no cover
            raise ValueError("custom_metadata must be a mapping")
        return checked

    @field_validator("rank")
    @classmethod
    def _validate_rank(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "rank")
        return _assert_dpdp_safe_str(normalized, "rank") if normalized is not None else None

    @field_validator("full_name")
    @classmethod
    def _validate_full_name(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "full_name")
        return _assert_dpdp_safe_str(normalized, "full_name") if normalized is not None else None


class OperatorCreateRequest(_ImmutableContract):
    """Register a Verifying Officer / operator account with optional desk FRT PIN."""

    service_no: str = Field(min_length=2, max_length=64)
    rank: str | None = Field(default=None, min_length=1, max_length=64)
    full_name: str = Field(min_length=2, max_length=160)
    role: SystemRole = SystemRole.PASS_AUTHORIZER
    password: str = Field(min_length=8, max_length=128)
    can_approve_passes: bool = True
    enroll_on_frt: bool = True
    is_device_super_admin: bool = False
    linked_identity_id: UUID | None = None
    device_admin_valid_until: date | None = None
    form_template_key: str | None = None
    custom_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("service_no", "full_name")
    @classmethod
    def _validate_operator_text(cls, value: str, info: Any) -> str:
        normalized = _normalize_required_text(value, str(info.field_name))
        if str(info.field_name) == "service_no":
            normalized = normalized.upper()
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @field_validator("rank")
    @classmethod
    def _validate_operator_rank_opt(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "rank")
        return _assert_dpdp_safe_str(normalized, "rank") if normalized is not None else None

    @field_validator("custom_metadata")
    @classmethod
    def _validate_operator_custom_meta(cls, value: dict[str, Any]) -> dict[str, Any]:
        checked = _assert_dpdp_safe_value(value, "custom_metadata")
        if not isinstance(checked, dict):  # pragma: no cover
            raise ValueError("custom_metadata must be a mapping")
        return checked


class OperatorTriggerEnrollRequest(_ImmutableContract):
    """Trigger Face or Finger enrollment for a Verifying Officer on a Pass Desk FRT."""

    device_serial: str
    bio_type: Literal[1, 9] = 9
    slot_no: int = Field(default=0, ge=0, le=9)
    overwrite: bool = True

    @field_validator("device_serial")
    @classmethod
    def _validate_device_serial(cls, value: str) -> str:
        return _normalize_serial(value)


_ALLOWED_SUPPORTING_DOC_MIMES = frozenset(
    {"application/pdf", "image/png", "image/jpeg", "image/webp"}
)
_MAX_SUPPORTING_DOC_BYTES = 5_242_880


class IdentityDocumentUploadRequest(_ImmutableContract):
    """Upload a scanned/attached supporting document to encrypted CryptoVault storage."""

    doc_title: str = Field(min_length=2, max_length=160)
    doc_kind: str = Field(default="SUPPORTING_DOC", min_length=2, max_length=48)
    original_filename: str = Field(min_length=1, max_length=180)
    mime_type: str
    content_b64: str

    @field_validator("doc_title", "doc_kind", "original_filename")
    @classmethod
    def _validate_doc_text(cls, value: str, info: Any) -> str:
        normalized = _normalize_required_text(value, str(info.field_name))
        if str(info.field_name) == "doc_kind":
            normalized = normalized.upper()
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @field_validator("mime_type")
    @classmethod
    def _validate_mime(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "mime_type").lower()
        if cleaned not in _ALLOWED_SUPPORTING_DOC_MIMES:
            raise ValueError(
                f"Unsupported mime_type {cleaned!r}; allowed: "
                f"{', '.join(sorted(_ALLOWED_SUPPORTING_DOC_MIMES))}"
            )
        return cleaned

    @field_validator("content_b64")
    @classmethod
    def _validate_content_b64(cls, value: str) -> str:
        cleaned = value.strip()
        if "," in cleaned and cleaned.lower().startswith("data:"):
            cleaned = cleaned.split(",", 1)[1].strip()
        try:
            raw = base64.b64decode(cleaned.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
            raise ValueError("content_b64 must be valid base64") from exc
        if len(raw) < 1 or len(raw) > _MAX_SUPPORTING_DOC_BYTES:
            raise ValueError(
                f"Supporting document must be between 1 byte and {_MAX_SUPPORTING_DOC_BYTES} bytes"
            )
        return cleaned


class IdentityDocumentSummaryResponse(_ResponseContract):
    """Metadata summary for an encrypted supporting document bound to a pass holder."""

    id: UUID
    identity_id: UUID
    doc_title: str
    doc_kind: str
    original_filename: str
    mime_type: str
    byte_size: int
    payload_sha256: str
    uploaded_by_service_no: str
    uploaded_at: datetime


class EdgeAnprCameraHealth(_ImmutableContract):
    """Stream telemetry for a workstation-local ANPR camera lane."""

    camera_id: str
    status: Literal["IDLE", "ONLINE", "DEGRADED"] = "IDLE"
    last_seen_at: datetime | None = None
    events_seen: int = 0


class EdgeScannerDeviceItem(_ImmutableContract):
    """Connected USB/eSCL/SANE/WIA document scanner discovered on a workstation."""

    device_id: str = Field(min_length=1, max_length=256)
    display_name: str = Field(min_length=1, max_length=256)
    vendor: str | None = None
    model: str | None = None
    backend: Literal["SANE", "WIA", "ESCL", "MOCK"] = "SANE"
    is_ready: bool = True


class EdgePrinterDeviceItem(_ImmutableContract):
    """Connected USB/CUPS/IPP printer queue available on a workstation."""

    queue_name: str = Field(min_length=1, max_length=256)
    display_name: str = Field(min_length=1, max_length=256)
    port_or_uri: str | None = None
    is_default: bool = False
    state: Literal["IDLE", "PRINTING", "PAUSED", "UNKNOWN"] = "IDLE"


class EdgeDocumentScannerStatusResponse(_ImmutableContract):
    """Live workstation USB/eSCL document scanner readiness snapshot."""

    enabled: bool
    state: EdgeHardwareDeviceState
    devices: list[EdgeScannerDeviceItem] = Field(default_factory=list)
    default_device_id: str | None = None
    detail: str | None = None


class EdgePrinterStatusResponse(_ImmutableContract):
    """Live workstation USB/CUPS printer readiness snapshot."""

    enabled: bool
    state: EdgeHardwareDeviceState
    printers: list[EdgePrinterDeviceItem] = Field(default_factory=list)
    default_printer_name: str | None = None
    detail: str | None = None


class EdgeDocumentScanRequest(_ImmutableContract):
    """Trigger a local flatbed/ADF document or ID card scan on the workstation."""

    device_id: str | None = Field(default=None, max_length=256)
    dpi: int = Field(default=200, ge=75, le=1200)
    color_mode: Literal["COLOR", "GRAY"] = "COLOR"
    output_format: Literal["JPEG", "PNG", "PDF"] = "JPEG"


class EdgeDocumentScanResponse(_ImmutableContract):
    """Scanned document or ID card image returned from workstation memory."""

    device_id: str
    device_name: str
    mime_type: Literal["image/jpeg", "image/png", "application/pdf"]
    filename: str
    byte_size: int
    dpi: int
    content_b64: str
    scanned_at: datetime


class EdgeDocumentPrintRequest(_ImmutableContract):
    """Send a rendered pass slip, card, or permit directly to a local workstation printer."""

    printer_name: str | None = Field(default=None, max_length=256)
    job_title: str = Field(default="Trident Station Pass", min_length=1, max_length=128)
    mime_type: Literal["image/png", "image/jpeg", "application/pdf"] = "image/png"
    content_b64: str = Field(min_length=8, max_length=15_000_000)
    copies: int = Field(default=1, ge=1, le=20)
    page_size: Literal["A4", "LETTER", "CARD_CR80", "AUTO"] = "A4"


class EdgeDocumentPrintResponse(_ImmutableContract):
    """Confirmation from CUPS/Windows print spooler for a dispatched pass print job."""

    printer_name: str
    job_id: str
    job_title: str
    copies: int
    printed_at: datetime
    detail: str


class EdgeHardwareCapabilitiesResponse(_ImmutableContract):
    """Workstation-local peripheral capability & live readiness snapshot."""

    workstation_code: str
    assigned_gate_id: str
    ba_gate_id: str | None = None
    ba_punch_direction: Literal["IN", "OUT", "BOTH"] = "IN"
    ba_device_serials: list[str] = Field(default_factory=list)
    ba_disconnect_grace_sec: int = Field(default=300, ge=0, le=3600)
    ba_first_time_setup_required: bool = False
    operating_mode: EdgeOperatingMode
    qr_reader_enabled: bool
    qr_serial_device_path: str | None = None
    adb_ba_enabled: bool
    adb_ba_status: EdgeHardwareDeviceState
    adb_device_serial: str | None = None
    adb_device_model: str | None = None
    anpr_enabled: bool
    anpr_cameras: list[EdgeAnprCameraHealth] = Field(default_factory=list)
    document_scanner_enabled: bool = False
    document_scanner_status: EdgeHardwareDeviceState = (
        EdgeHardwareDeviceState.DISABLED_ON_THIS_WORKSTATION
    )
    document_scanner_devices: list[EdgeScannerDeviceItem] = Field(default_factory=list)
    printer_enabled: bool = False
    printer_status: EdgeHardwareDeviceState = EdgeHardwareDeviceState.DISABLED_ON_THIS_WORKSTATION
    printer_devices: list[EdgePrinterDeviceItem] = Field(default_factory=list)


class WorkstationBaConfigUpdateRequest(_ImmutableContract):
    """Update BA analyzer gate, punch filter, device filter, and disconnect hold settings."""

    gate_id: str = Field(min_length=2, max_length=64)
    punch_direction: Literal["IN", "OUT", "BOTH"] | None = None
    device_serials: list[str] | None = None
    disconnect_grace_sec: int | None = Field(default=None, ge=0, le=3600)
    acknowledge_device: bool = True

    @field_validator("gate_id")
    @classmethod
    def _validate_ba_gate_id(cls, value: str) -> str:
        normalized = _normalize_required_text(value, "gate_id").upper()
        if not re.fullmatch(r"^[A-Z0-9_-]{2,64}$", normalized):
            raise ValueError("gate_id must match ^[A-Z0-9_-]{2,64}$")
        return _assert_dpdp_safe_str(normalized, "gate_id")

    @field_validator("device_serials")
    @classmethod
    def _validate_ba_device_serials(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in value:
            tok = raw.strip()
            if not tok or tok.upper() == "ALL":
                continue
            if not re.fullmatch(r"^[A-Za-z0-9._:-]{1,64}$", tok):
                raise ValueError("device_serials items must match ^[A-Za-z0-9._:-]{1,64}$")
            if tok not in seen:
                seen.add(tok)
                cleaned.append(tok)
        return cleaned


class WorkstationBaConfigResponse(_ResponseContract):
    """Current workstation BA test configuration and armed session summary."""

    workstation_code: str
    assigned_gate_id: str
    ba_gate_id: str
    punch_direction: Literal["IN", "OUT", "BOTH"] = "IN"
    device_serials: list[str] = Field(default_factory=list)
    disconnect_grace_sec: int = 300
    ba_device_serial: str | None = None
    ba_first_time_setup_required: bool = False
    armed_active: bool = False
    armed_employee_name: str | None = None
    armed_pass_code: str | None = None
    armed_identity_id: str | None = None


class LocalQrDecodeRequest(_ImmutableContract):
    """Workstation-local QR decode request (processed strictly in workstation RAM)."""

    raw_qr_payload: str = Field(min_length=1, max_length=2_000_000)
    strict_mode: bool = False
    verify_sticky_slip: bool = True

    @field_validator("raw_qr_payload")
    @classmethod
    def _validate_raw_qr_payload(cls, value: str) -> str:
        return _normalize_required_text(value, "raw_qr_payload")


class LocalQrDecodeResponse(_ImmutableContract):
    """Zero-digit RAM-only local QR decode result for visitor IDs or AFS1 sticky-slips."""

    qr_kind: Literal["VISITOR_AADHAAR", "VISITOR_PAN", "VISITOR_GENERIC", "STATION_STICKY_SLIP"]
    demographics: ParsedOfflineVisitorDemographics | None = None
    sticky_slip_verified: bool = False
    sticky_slip_identity_id: UUID | None = None
    sticky_slip_device_pin: int | None = None
    sticky_slip_display_pass_code: str | None = None
    sticky_slip_version: int | None = None
    signature_verified: bool | None = None
    signature_algo: str | None = None
    id_redaction_marker: Literal["[Aadhaar Redacted]"] = "[Aadhaar Redacted]"
    decoded_at: datetime

    @field_validator("sticky_slip_display_pass_code", "signature_algo")
    @classmethod
    def _validate_dpdp_fields(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))


class AdbBreathalyzerStatusResponse(_ImmutableContract):
    """Live USB ADB Breathalyzer (ABA-2380A / SC806) readiness and telemetry."""

    enabled: bool
    state: EdgeHardwareDeviceState
    device_serial: str | None = None
    device_model: str | None = None
    battery_level: int | None = None
    usb_powered: bool | None = None
    ac_powered: bool | None = None
    clock_offset_sec: float | None = None
    last_reading_at: datetime | None = None
    detail: str | None = None


class AdbBreathalyzerCaptureRequest(_ImmutableContract):
    """Trigger & submit a Breathalyzer check directly from the USB-attached Android unit."""

    gate_id: str | None = None
    subject_identity_id: UUID | None = None
    subject_visitor_pass_id: UUID | None = None
    conducted_by_service_no: str | None = None
    analyzer_serial_no: str | None = None
    notes: str | None = None
    refused_test: bool = False

    @field_validator("gate_id")
    @classmethod
    def _validate_optional_gate_id(cls, value: str | None) -> str | None:
        normalized = _normalize_optional_text(value, "gate_id")
        return normalized.upper() if normalized is not None else None

    @field_validator("conducted_by_service_no", "analyzer_serial_no", "notes")
    @classmethod
    def _validate_optional_safe_text(cls, value: str | None, info: Any) -> str | None:
        normalized = _normalize_optional_text(value, str(info.field_name))
        if normalized is None:
            return None
        return _assert_dpdp_safe_str(normalized, str(info.field_name))

    @model_validator(mode="after")
    def _validate_subject_xor(self) -> "AdbBreathalyzerCaptureRequest":
        has_id = self.subject_identity_id is not None
        has_vp = self.subject_visitor_pass_id is not None
        if has_id == has_vp:
            raise ValueError(
                "Exactly one of subject_identity_id or subject_visitor_pass_id is required"
            )
        return self


class EdgeAnprIngestResponse(_ImmutableContract):
    """Workstation-local ANPR evaluation paired with upstream ML110 reconciliation status."""

    decision: AnprGateDecisionResponse
    deduplicated: bool = False
    upstream_synced: bool = False
    outbox_queued: bool = False
    operating_mode: EdgeOperatingMode


class EdgeHardwareLiveEvent(_ImmutableContract):
    """Real-time hardware event delivered over /ws/edge/hardware/events."""

    event_id: UUID
    event_kind: EdgeHardwareEventKind
    workstation_code: str
    gate_id: str
    emitted_at: datetime
    qr_decoded: LocalQrDecodeResponse | None = None
    adb_ba_status: AdbBreathalyzerStatusResponse | None = None
    ba_check_result: BreathalyzerCheckResponse | None = None
    anpr_decision: AnprGateDecisionResponse | None = None
    ba_gate_id: str | None = None
    ba_punch_direction: Literal["IN", "OUT", "BOTH"] | None = None
    ba_device_serials: list[str] | None = None
    ba_disconnect_grace_sec: int | None = None
    ba_first_time_setup_required: bool | None = None
    ba_armed_active: bool | None = None
    ba_armed_name: str | None = None
    ba_armed_pass_code: str | None = None
    ba_event_note: str | None = None


class RecentFrtPunchItem(_ResponseContract):
    """Recently punched FRT user summary pushed to BA screens and sentry UI."""

    tx_id: UUID
    event_time: datetime
    gate_id: str
    device_serial: str
    device_display_name: str
    device_pin: int
    identity_id: UUID | None = None
    display_pass_code: str
    full_name: str
    rank_or_title: str | None = None
    category: str | None = None
    decision: PunchDecision
    resulting_presence: PresenceState | None = None
    employee_id: str


class RecentFrtPunchesResponse(_ResponseContract):
    """Collection of recent FRT terminal punches deduplicated by person."""

    items: list[RecentFrtPunchItem]
    server_time_utc: datetime
    gate_id: str | None = None
    punch_direction: Literal["IN", "OUT", "BOTH"] = "IN"
    device_serials: list[str] = Field(default_factory=list)
    limit: int = 10
    offset: int = 0
    total_count: int = 0
    has_more: bool = False


_SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_AFSPKG_BYTES = 262_144_000


def _validate_semver(value: str, field_name: str) -> str:
    cleaned = _normalize_required_text(value, field_name)
    if not _SEMVER_RE.match(cleaned):
        raise ValueError(f"{field_name} must be a valid semantic version (e.g. 1.0.1)")
    return cleaned


def _default_release_target_nodes() -> list[Literal["CORE_SERVER", "EDGE_WORKSTATION"]]:
    return ["CORE_SERVER", "EDGE_WORKSTATION"]


class AfsReleaseManifest(_ImmutableContract):
    """Canonical manifest embedded inside an Ed25519-signed .afspkg bundle."""

    package_format: Literal["AFSPKG-V1"] = "AFSPKG-V1"
    version: str
    build_timestamp_utc: datetime
    min_compatible_version: str = "1.0.0"
    alembic_head_revision: str = Field(min_length=4, max_length=128)
    payload_tar_sha256: str
    payload_byte_size: int = Field(ge=1, le=_MAX_AFSPKG_BYTES)
    target_nodes: list[Literal["CORE_SERVER", "EDGE_WORKSTATION"]] = Field(
        default_factory=_default_release_target_nodes,
        min_length=1,
    )
    release_notes: str = Field(min_length=2, max_length=2000)
    signer_key_id: str = Field(default="afs-sulur-prod-ed25519-01", min_length=2, max_length=64)

    @field_validator("version", "min_compatible_version")
    @classmethod
    def _validate_versions(cls, value: str, info: Any) -> str:
        return _validate_semver(value, str(info.field_name))

    @field_validator("payload_tar_sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "payload_tar_sha256").lower()
        if not _SHA256_HEX_RE.match(cleaned):
            raise ValueError("payload_tar_sha256 must be a 64-character lowercase hex digest")
        return cleaned

    @field_validator("release_notes", "alembic_head_revision", "signer_key_id")
    @classmethod
    def _validate_manifest_text(cls, value: str, info: Any) -> str:
        cleaned = _normalize_required_text(value, str(info.field_name))
        return _assert_dpdp_safe_str(cleaned, str(info.field_name))


class SignedAfspkgEnvelope(_ImmutableContract):
    """Detached signature header pairing AfsReleaseManifest with its Ed25519 signature."""

    manifest: AfsReleaseManifest
    signature_b64: str = Field(min_length=32, max_length=256)
    signature_algo: Literal["Ed25519"] = "Ed25519"


class AfspkgInspectRequest(_ImmutableContract):
    """Upload a base64-encoded .afspkg bundle for dry-run Ed25519 inspection."""

    filename: str = Field(min_length=1, max_length=200)
    package_b64: str = Field(min_length=16)

    @field_validator("filename")
    @classmethod
    def _validate_filename(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "filename")
        return _assert_dpdp_safe_str(cleaned, "filename")


class AfspkgInspectionResponse(_ResponseContract):
    """Verification preview returned before executing transactional .afspkg rollout."""

    filename: str
    package_sha256: str
    package_byte_size: int
    signature_valid: bool
    signature_algo: Literal["Ed25519"] = "Ed25519"
    manifest: AfsReleaseManifest
    current_active_version: str
    downgrade_blocked: bool
    compatibility_ok: bool
    payload_entries_count: int
    payload_entries_preview: list[str]
    warnings: list[str] = Field(default_factory=list)


class ReleaseApplyRequest(_ImmutableContract):
    """Request to verify, snapshot, smoke-test, and activate a signed .afspkg release."""

    filename: str = Field(min_length=1, max_length=200)
    package_b64: str = Field(min_length=16)
    simulate_smoke_probe_fail: bool = False

    @field_validator("filename")
    @classmethod
    def _validate_filename(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "filename")
        return _assert_dpdp_safe_str(cleaned, "filename")


class SmokeGateCheckItem(_ImmutableContract):
    """Individual post-stage verification probe inside the atomic smoke gate."""

    check_name: str
    passed: bool
    detail: str


class SoftwareReleaseRecordResponse(_ResponseContract):
    """Persistent rollout ledger entry stored in software_releases."""

    id: UUID
    version: str
    min_compatible_version: str
    alembic_head_revision: str
    package_filename: str
    package_sha256: str
    payload_tar_sha256: str
    package_byte_size: int
    signer_key_id: str
    signature_algo: str
    status: ReleaseRolloutStatus
    release_notes: str
    pre_upgrade_backup_id: UUID | None = None
    pre_upgrade_backup_code: str | None = None
    smoke_checks_passed: bool = False
    rolled_back_from_version: str | None = None
    rollback_reason: str | None = None
    installed_by_service_no: str
    approver_service_no: str | None = None
    installed_at: datetime
    activated_at: datetime | None = None
    rolled_back_at: datetime | None = None


class ReleaseApplyResponse(_ResponseContract):
    """Outcome of transactional .afspkg apply (live activation or automatic rollback)."""

    applied: bool
    auto_rolled_back: bool = False
    active_version: str
    previous_version: str
    pre_upgrade_backup: BackupSnapshotResponse
    smoke_checks: list[SmokeGateCheckItem]
    release_record: SoftwareReleaseRecordResponse
    detail: str


class ReleaseRollbackRequest(_ImmutableContract):
    """Explicit operator-initiated rollback to the previous verified release."""

    reason: str = Field(min_length=4, max_length=500)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "reason")
        return _assert_dpdp_safe_str(cleaned, "reason")


class ActiveReleaseInfoResponse(_ResponseContract):
    """Currently active ML110 release version and pinned Ed25519 trust anchor."""

    active_version: str
    previous_version: str | None = None
    release_record: SoftwareReleaseRecordResponse | None = None
    pinned_pubkey_fingerprint_sha256: str
    can_rollback: bool


class EdgeTargetReleaseResponse(_ResponseContract):
    """Target software release advertised to authenticated EDGE_NODE workstations over LAN."""

    target_version: str
    update_available: bool
    package_sha256: str | None = None
    payload_tar_sha256: str | None = None
    package_byte_size: int | None = None
    alembic_head_revision: str | None = None
    download_path: str | None = None
    released_at: datetime | None = None


class SbomComponentItem(_ImmutableContract):
    """Single dependency or build artifact listed in the CycloneDX 1.5 SBOM."""

    type: Literal["library", "application", "framework"] = "library"
    name: str
    version: str
    ecosystem: Literal["pypi", "npm", "station-artifact"]
    purl: str | None = None
    sha256: str | None = None


class SbomSecurityPosture(_ImmutableContract):
    """Station security and cryptographic compliance posture summary."""

    air_gapped_mode: bool = True
    encryption_at_rest: str = "AES-256-GCM (NIST SP 800-38D)"
    release_signing_algo: str = "Ed25519 (RFC 8032)"
    audit_chain_algo: str = "SHA-256 Hash Chain"
    audit_chain_valid: bool
    audit_chain_entries_checked: int
    dpdp_23_redaction_enforced: bool = True
    pinned_pubkey_fingerprint_sha256: str
    external_cdn_count: int = 0


class CycloneDxSbomResponse(_ResponseContract):
    """Offline CycloneDX 1.5 Software Bill of Materials & compliance export."""

    bomFormat: Literal["CycloneDX"] = "CycloneDX"
    specVersion: Literal["1.5"] = "1.5"
    serialNumber: str
    version: int = 1
    generated_at: datetime
    station_code: str
    active_software_version: str
    components: list[SbomComponentItem]
    ui_bundle_digests: dict[str, str]
    security_posture: SbomSecurityPosture


# ---------------------------------------------------------------------------
# Dynamic Form Builder Studio, Attachments & Excel Bulk Import/Export Contracts
# ---------------------------------------------------------------------------

_FORM_TEMPLATE_KEY_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,63}$")
_FORM_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


class FormFieldOption(_ImmutableContract):
    """Selectable option for a DROPDOWN custom/built-in form field."""

    value: str = Field(min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=160)

    @field_validator("value", "label")
    @classmethod
    def _validate_option_text(cls, value: str, info: Any) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, str(info.field_name)),
            str(info.field_name),
        )


class FormSectionConfig(_ImmutableContract):
    """Editable step/section container inside a DynamicFormTemplate."""

    section_id: str
    title: str = Field(min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=240)
    order: int = Field(ge=0, le=1000)

    @field_validator("section_id")
    @classmethod
    def _validate_section_id(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "section_id").lower()
        if _FORM_SLUG_RE.fullmatch(cleaned) is None:
            raise ValueError("section_id must match ^[a-z][a-z0-9_]{1,63}$")
        return cleaned

    @field_validator("title")
    @classmethod
    def _validate_section_title(cls, value: str) -> str:
        return _assert_dpdp_safe_str(_normalize_required_text(value, "title"), "title")

    @field_validator("description")
    @classmethod
    def _validate_section_desc(cls, value: str | None) -> str | None:
        cleaned = _normalize_optional_text(value, "description")
        return _assert_dpdp_safe_str(cleaned, "description") if cleaned is not None else None


class FormFieldConfig(_ImmutableContract):
    """Field definition inside a section (built-in override or custom field)."""

    field_key: str
    source: FormFieldSource
    label: str = Field(min_length=1, max_length=140)
    field_type: FormFieldInputType
    section_id: str
    order: int = Field(ge=0, le=10000)
    is_required: bool = False
    is_visible: bool = True
    is_core_locked: bool = False
    placeholder: str | None = Field(default=None, max_length=180)
    help_text: str | None = Field(default=None, max_length=240)
    options: list[FormFieldOption] = Field(default_factory=list)
    min_value: float | None = None
    max_value: float | None = None
    max_length: int | None = Field(default=None, ge=1, le=2000)
    regex_pattern: str | None = Field(default=None, max_length=240)
    default_value: str | bool | float | int | None = None

    @field_validator("field_key")
    @classmethod
    def _validate_field_key(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "field_key").lower()
        if _is_forbidden_dpdp_key(cleaned):
            raise ValueError(f"field_key {cleaned!r} violates DPDP-23")
        _assert_dpdp_safe_str(cleaned, "field_key")
        if _FORM_SLUG_RE.fullmatch(cleaned) is None:
            raise ValueError("field_key must match ^[a-z][a-z0-9_]{1,63}$")
        return cleaned

    @field_validator("section_id")
    @classmethod
    def _validate_field_section_id(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "section_id").lower()
        if _FORM_SLUG_RE.fullmatch(cleaned) is None:
            raise ValueError("section_id must match ^[a-z][a-z0-9_]{1,63}$")
        return cleaned

    @field_validator("label")
    @classmethod
    def _validate_field_label(cls, value: str) -> str:
        return _assert_dpdp_safe_str(_normalize_required_text(value, "label"), "label")

    @field_validator("placeholder", "help_text")
    @classmethod
    def _validate_opt_field_meta(cls, value: str | None, info: Any) -> str | None:
        cleaned = _normalize_optional_text(value, str(info.field_name))
        if cleaned is None:
            return None
        return _assert_dpdp_safe_str(cleaned, str(info.field_name))

    @field_validator("regex_pattern")
    @classmethod
    def _validate_regex(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        try:
            re.compile(cleaned)
        except re.error as exc:
            raise ValueError(f"Invalid regex_pattern: {exc}") from exc
        return cleaned

    @model_validator(mode="after")
    def _validate_field_invariants(self) -> "FormFieldConfig":
        if self.is_core_locked and not self.is_visible:
            raise ValueError(f"Core DB/ADMS field {self.field_key!r} cannot be removed or hidden")
        if not self.is_visible and self.is_required:
            object.__setattr__(self, "is_required", False)
        if (
            self.source is FormFieldSource.CUSTOM
            and self.field_type is FormFieldInputType.DROPDOWN
            and not self.options
        ):
            raise ValueError(f"DROPDOWN field {self.field_key!r} requires at least one option")
        if (
            self.min_value is not None
            and self.max_value is not None
            and self.max_value < self.min_value
        ):
            raise ValueError(f"max_value must be >= min_value for field {self.field_key!r}")
        if self.default_value is not None and isinstance(self.default_value, str):
            _assert_dpdp_safe_str(self.default_value, "default_value")
        return self


class FormTemplateSchemaPayload(_ImmutableContract):
    """Complete ordered sections and field configurations for a form template."""

    sections: list[FormSectionConfig] = Field(min_length=1)
    fields: list[FormFieldConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_sections_and_fields(self) -> "FormTemplateSchemaPayload":
        section_ids: set[str] = set()
        for sec in self.sections:
            if sec.section_id in section_ids:
                raise ValueError(f"Duplicate section_id: {sec.section_id!r}")
            section_ids.add(sec.section_id)

        field_keys: set[str] = set()
        for fld in self.fields:
            if fld.field_key in field_keys:
                raise ValueError(f"Duplicate field_key: {fld.field_key!r}")
            if fld.section_id not in section_ids:
                raise ValueError(
                    f"Field {fld.field_key!r} references unknown section_id {fld.section_id!r}"
                )
            field_keys.add(fld.field_key)
        return self


class FormTemplateResponse(_ResponseContract):
    """Configured form template returned to the Form Builder and operational UI."""

    id: UUID
    template_key: str
    base_target: FormTargetScope
    is_builtin_default: bool
    title: str
    form_type_label: str
    description: str | None = None
    default_station_category: StationCategory | None = None
    is_active: bool
    version_no: int
    schema_payload: FormTemplateSchemaPayload
    updated_by_service_no: str
    created_at: datetime
    updated_at: datetime


class StationSponsorTypeCreateRequest(_ImmutableContract):
    """Create or upsert a Sponsor Classification option in Form Studio."""

    sponsor_code: str = Field(min_length=2, max_length=64)
    display_name: str = Field(min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=240)

    @field_validator("sponsor_code", mode="before")
    @classmethod
    def _validate_sponsor_code(cls, value: Any) -> str:
        return normalize_sponsor_code(value)

    @field_validator("display_name")
    @classmethod
    def _validate_sponsor_display(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "display_name"),
            "display_name",
        )

    @field_validator("description")
    @classmethod
    def _validate_sponsor_desc(cls, value: str | None) -> str | None:
        cleaned = _normalize_optional_text(value, "description")
        return _assert_dpdp_safe_str(cleaned, "description") if cleaned is not None else None


class StationSponsorTypeUpdateRequest(_ImmutableContract):
    """Rename, update description, or toggle activation of a Sponsor Classification."""

    display_name: str | None = Field(default=None, min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=240)
    is_active: bool | None = None

    @field_validator("display_name")
    @classmethod
    def _validate_upd_display(cls, value: str | None) -> str | None:
        cleaned = _normalize_optional_text(value, "display_name")
        return _assert_dpdp_safe_str(cleaned, "display_name") if cleaned is not None else None

    @field_validator("description")
    @classmethod
    def _validate_upd_desc(cls, value: str | None) -> str | None:
        cleaned = _normalize_optional_text(value, "description")
        return _assert_dpdp_safe_str(cleaned, "description") if cleaned is not None else None


class StationSponsorTypeResponse(_ResponseContract):
    """Persisted DB-backed Sponsor Classification catalog item."""

    id: UUID
    sponsor_code: str
    display_name: str
    description: str | None = None
    is_builtin_default: bool
    is_active: bool
    created_at: datetime
    updated_at: datetime


class DeviceBulkCooldownRequest(_ImmutableContract):
    """Push duplicate punch cooldown setting across all enabled ADMS terminals."""

    duplicate_cooldown_sec: int = Field(ge=10, le=3600)
    only_gate_terminals: bool = True


class DeviceBulkCooldownResponse(_ImmutableContract):
    """Summary of terminals updated and queued with ADMS duplicate interval commands."""

    updated_device_count: int
    queued_commands_count: int
    duplicate_cooldown_sec: int
    device_serials: list[str] = Field(default_factory=list)


class BreathalyzerRemarksUpdateRequest(_ImmutableContract):
    """Add or update Sentry/Admin post-test remarks on a recorded Breathalyzer check."""

    notes: str | None = Field(default=None, max_length=240)

    @field_validator("notes")
    @classmethod
    def _validate_notes(cls, value: str | None) -> str | None:
        cleaned = _normalize_optional_text(value, "notes")
        return _assert_dpdp_safe_str(cleaned, "notes") if cleaned is not None else None


class FormTemplateVersionResponse(_ResponseContract):
    """Append-only version history entry for a dynamic form template."""

    id: UUID
    template_key: str
    version_no: int
    title: str
    form_type_label: str
    description: str | None = None
    schema_payload: FormTemplateSchemaPayload
    change_summary: str
    created_by_service_no: str
    created_at: datetime


class FormTemplateCreateRequest(_ImmutableContract):
    """Create a new custom form/pass template mapped to a base form target."""

    template_key: str
    base_target: FormTargetScope
    title: str = Field(min_length=2, max_length=120)
    form_type_label: str = Field(min_length=2, max_length=64)
    description: str | None = Field(default=None, max_length=280)
    default_station_category: StationCategory | None = None
    is_active: bool = True
    schema_payload: FormTemplateSchemaPayload | None = None
    change_summary: str = Field(
        default="Created custom form template",
        min_length=3,
        max_length=240,
    )

    @field_validator("template_key")
    @classmethod
    def _validate_template_key(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "template_key").upper()
        _assert_dpdp_safe_str(cleaned, "template_key")
        if _FORM_TEMPLATE_KEY_RE.fullmatch(cleaned) is None:
            raise ValueError("template_key must match ^[A-Z0-9][A-Z0-9_-]{1,63}$")
        return cleaned

    @field_validator("title", "form_type_label", "change_summary")
    @classmethod
    def _validate_req_template_text(cls, value: str, info: Any) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, str(info.field_name)),
            str(info.field_name),
        )

    @field_validator("description")
    @classmethod
    def _validate_opt_template_desc(cls, value: str | None) -> str | None:
        cleaned = _normalize_optional_text(value, "description")
        return _assert_dpdp_safe_str(cleaned, "description") if cleaned is not None else None


class FormTemplateUpdateRequest(_ImmutableContract):
    """Update a form template's title, type, active state, sections, or fields."""

    title: str | None = Field(default=None, min_length=2, max_length=120)
    form_type_label: str | None = Field(default=None, min_length=2, max_length=64)
    description: str | None = Field(default=None, max_length=280)
    default_station_category: StationCategory | None = None
    is_active: bool | None = None
    schema_payload: FormTemplateSchemaPayload | None = None
    change_summary: str = Field(
        default="Updated form template structure",
        min_length=3,
        max_length=240,
    )

    @field_validator("title", "form_type_label", "description")
    @classmethod
    def _validate_opt_update_text(cls, value: str | None, info: Any) -> str | None:
        cleaned = _normalize_optional_text(value, str(info.field_name))
        if cleaned is None:
            return None
        return _assert_dpdp_safe_str(cleaned, str(info.field_name))

    @field_validator("change_summary")
    @classmethod
    def _validate_change_summary(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "change_summary"),
            "change_summary",
        )


class FormTemplateDeleteResponse(_ResponseContract):
    """Outcome of deleting a custom (non-builtin) form template."""

    template_key: str
    deleted: bool
    detail: str


class FormAttachmentUploadRequest(_ImmutableContract):
    """Upload a FILE_UPLOAD or CAMERA_CAPTURE custom field payload to CryptoVault."""

    target_scope: FormTargetScope
    entity_id: UUID | None = None
    field_key: str
    capture_source: Literal["FILE_UPLOAD", "CAMERA_CAPTURE"]
    original_filename: str = Field(min_length=1, max_length=180)
    mime_type: str
    content_b64: str

    @field_validator("field_key")
    @classmethod
    def _validate_att_field_key(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "field_key").lower()
        if _FORM_SLUG_RE.fullmatch(cleaned) is None:
            raise ValueError("field_key must match ^[a-z][a-z0-9_]{1,63}$")
        return cleaned

    @field_validator("original_filename")
    @classmethod
    def _validate_att_filename(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "original_filename"),
            "original_filename",
        )

    @field_validator("mime_type")
    @classmethod
    def _validate_att_mime(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "mime_type").lower()
        if cleaned not in _ALLOWED_SUPPORTING_DOC_MIMES:
            raise ValueError(
                f"Unsupported mime_type {cleaned!r}; allowed: "
                f"{', '.join(sorted(_ALLOWED_SUPPORTING_DOC_MIMES))}"
            )
        return cleaned

    @field_validator("content_b64")
    @classmethod
    def _validate_att_b64(cls, value: str) -> str:
        cleaned = value.strip()
        if "," in cleaned and cleaned.lower().startswith("data:"):
            cleaned = cleaned.split(",", 1)[1].strip()
        try:
            raw = base64.b64decode(cleaned.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
            raise ValueError("content_b64 must be valid base64") from exc
        if len(raw) < 1 or len(raw) > _MAX_SUPPORTING_DOC_BYTES:
            raise ValueError(
                f"Attachment size must be between 1 byte and {_MAX_SUPPORTING_DOC_BYTES} bytes"
            )
        return cleaned


class FormAttachmentSummaryResponse(_ResponseContract):
    """Non-sensitive metadata summary for an encrypted form field attachment."""

    id: UUID
    target_scope: FormTargetScope
    entity_id: UUID | None = None
    field_key: str
    capture_source: str
    original_filename: str
    mime_type: str
    byte_size: int
    payload_sha256: str
    uploaded_by_service_no: str
    uploaded_at: datetime


class ExcelImportRowResult(_ImmutableContract):
    """Per-row status reported when bulk importing a filled .xlsx template."""

    row_number: int
    status: Literal["CREATED", "ERROR"]
    identifier: str | None = None
    entity_id: UUID | None = None
    error_detail: str | None = None


class ExcelBulkImportResponse(_ImmutableContract):
    """Summary and per-row diagnostics for a bulk .xlsx import job."""

    template_key: str
    base_target: FormTargetScope
    total_rows: int
    created_count: int
    error_count: int
    rows: list[ExcelImportRowResult]


class ExcelImportUploadRequest(_ImmutableContract):
    """Base64-encoded .xlsx workbook upload payload for bulk row import."""

    filename: str = Field(min_length=1, max_length=180)
    content_b64: str

    @field_validator("filename")
    @classmethod
    def _validate_excel_filename(cls, value: str) -> str:
        return _assert_dpdp_safe_str(_normalize_required_text(value, "filename"), "filename")

    @field_validator("content_b64")
    @classmethod
    def _validate_excel_b64(cls, value: str) -> str:
        cleaned = value.strip()
        if "," in cleaned and cleaned.lower().startswith("data:"):
            cleaned = cleaned.split(",", 1)[1].strip()
        try:
            raw = base64.b64decode(cleaned.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
            raise ValueError("content_b64 must be valid base64") from exc
        if len(raw) < 1 or len(raw) > _MAX_SUPPORTING_DOC_BYTES:
            raise ValueError(
                f"Excel file must be between 1 byte and {_MAX_SUPPORTING_DOC_BYTES} bytes"
            )
        return cleaned


class BreathalyzerCheckLogItem(_ResponseContract):
    """Enriched Breathalyzer check row with subject metadata for the BA Register."""

    id: UUID
    checked_at: datetime
    gate_id: str
    device_serial: str | None
    analyzer_serial_no: str
    subject_kind: Literal["IDENTITY", "VISITOR_PASS"]
    subject_identity_id: UUID | None = None
    subject_visitor_pass_id: UUID | None = None
    subject_code: str
    subject_name: str
    subject_rank_or_title: str | None = None
    subject_category_or_zone: str
    subject_current_status: str | None = None
    bac_mg_per_100ml: float
    result: BreathalyzerResult
    auto_suspended_access: bool
    conducted_by_service_no: str
    notes: str | None = None


class BreathalyzerGateSummary(_ResponseContract):
    """Per-gate BA check totals and failure/refusal counters."""

    gate_id: str
    total_checks: int
    pass_count: int
    fail_positive_count: int
    refused_count: int


class BreathalyzerRegisterResponse(_ResponseContract):
    """Paginated Breathalyzer Register with live telemetry KPIs and per-gate tallies."""

    items: list[BreathalyzerCheckLogItem]
    total_count: int
    pass_count: int
    fail_positive_count: int
    refused_count: int
    auto_suspended_count: int
    highest_bac_observed: float
    known_analyzer_serials: list[str]
    by_gate: list[BreathalyzerGateSummary]


class UniversalSearchMatchHighlight(_ImmutableContract):
    """Indicates which built-in or dynamic form field satisfied a search hit."""

    field_key: str
    field_label: str
    matched_value: str
    source: Literal["BUILTIN", "CUSTOM_FORM_FIELD", "FORM_SCHEMA", "SYSTEM"] = "BUILTIN"


class UniversalSearchHit(_ResponseContract):
    """Unified ranked hit across identities, vehicles, visitors, forms, BA, devices & logs."""

    hit_id: str
    category: UniversalSearchCategory
    entity_id: str
    primary_code: str
    title: str
    subtitle: str
    status_label: str
    status_tone: Literal["green", "yellow", "red", "blue", "neutral"] = "neutral"
    form_template_key: str | None = None
    form_template_title: str | None = None
    timestamp_utc: datetime | None = None
    relevance_score: float = 1.0
    highlights: list[UniversalSearchMatchHighlight] = Field(default_factory=list)
    metadata_preview: dict[str, Any] = Field(default_factory=dict)


class UniversalSearchResponse(_ResponseContract):
    """Unified cross-station query results grouped by domain scope and matched form fields."""

    query: str
    template_key: str | None = None
    field_key: str | None = None
    field_value: str | None = None
    total_hits: int
    counts_by_category: dict[str, int]
    hits: list[UniversalSearchHit]


class FormConfigBundleItem(_ImmutableContract):
    """Serializable portable form template definition for local backup & restore."""

    template_key: str
    base_target: FormTargetScope
    is_builtin_default: bool = False
    title: str = Field(min_length=2, max_length=120)
    form_type_label: str = Field(min_length=2, max_length=64)
    description: str | None = Field(default=None, max_length=280)
    default_station_category: StationCategory | None = None
    is_active: bool = True
    version_no: int = Field(default=1, ge=1)
    schema_payload: FormTemplateSchemaPayload

    @field_validator("template_key")
    @classmethod
    def _validate_bundle_template_key(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "template_key").upper()
        _assert_dpdp_safe_str(cleaned, "template_key")
        if _FORM_TEMPLATE_KEY_RE.fullmatch(cleaned) is None:
            raise ValueError("template_key must match ^[A-Z0-9][A-Z0-9_-]{1,63}$")
        return cleaned

    @field_validator("title", "form_type_label")
    @classmethod
    def _validate_bundle_text(cls, value: str, info: Any) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, str(info.field_name)),
            str(info.field_name),
        )

    @field_validator("description")
    @classmethod
    def _validate_bundle_desc(cls, value: str | None) -> str | None:
        cleaned = _normalize_optional_text(value, "description")
        return _assert_dpdp_safe_str(cleaned, "description") if cleaned is not None else None


class FormConfigBundleExport(_ResponseContract):
    """Versioned JSON bundle of one or all station form templates for offline backup."""

    bundle_format: Literal["AFS_SULUR_FORM_CONFIG_V1"] = "AFS_SULUR_FORM_CONFIG_V1"
    exported_at_utc: datetime
    station_code: str
    templates: list[FormConfigBundleItem]


class FormConfigRestoreRequest(_ImmutableContract):
    """Local JSON backup upload payload restoring one or more form configurations."""

    bundle_format: Literal["AFS_SULUR_FORM_CONFIG_V1"] = "AFS_SULUR_FORM_CONFIG_V1"
    templates: list[FormConfigBundleItem] = Field(min_length=1, max_length=100)
    change_summary: str = Field(
        default="Restored form configuration from local backup",
        min_length=3,
        max_length=240,
    )

    @field_validator("change_summary")
    @classmethod
    def _validate_restore_summary(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "change_summary"),
            "change_summary",
        )


class FormConfigRestoreResponse(_ResponseContract):
    """Outcome summary after restoring form configurations locally."""

    restored_count: int
    created_count: int
    updated_count: int
    restored_keys: list[str]
    templates: list[FormTemplateResponse]


class LivingInPersonItem(_ImmutableContract):
    """Living-In (Cpl & Below) roster member with live location, overdue & holiday status."""

    identity_id: UUID
    display_pass_code: str
    service_or_emp_no: str | None = None
    rank_or_title: str | None = None
    full_name: str
    unit_or_org: str | None = None
    quarter_or_address: str | None = None
    phone: str | None = None
    presence_state: PresenceState
    last_accepted_punch_at: datetime | None = None
    last_gate_id: str | None = None
    minutes_outside: int | None = None
    is_overdue_outside: bool = False
    is_on_leave_ignored: bool = False
    leave_ignored_from: datetime | None = None
    leave_ignored_until: datetime | None = None
    leave_reason: str | None = None


class LivingInTrackerResponse(_ImmutableContract):
    """Summary and roster of Living-In (Cpl & Below) personnel."""

    as_of_utc: datetime
    cutoff_time_ist: str
    total_living_in: int
    inside_count: int
    outside_count: int
    book_out_count: int = 0
    overdue_outside_count: int
    on_leave_outside_count: int
    items: list[LivingInPersonItem] = Field(default_factory=list)


class LivingInLeaveRequest(_ImmutableContract):
    """Mark a Living-In personnel on leave/TD/holiday so absence outside cutoff does not alert."""

    leave_from: datetime
    leave_until: datetime
    reason: str = Field(min_length=2, max_length=240)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "reason")
        return _assert_dpdp_safe_str(cleaned, "reason")

    @model_validator(mode="after")
    def _validate_window(self) -> "LivingInLeaveRequest":
        start = _ensure_ist_aware(self.leave_from)
        end = _ensure_ist_aware(self.leave_until)
        if end <= start:
            raise ValueError("leave_until must be strictly after leave_from")
        return self


class LivingInManualPresenceRequest(_ImmutableContract):
    """Manual Duty Officer check-in or check-out for a Living-In personnel."""

    target_presence: PresenceState
    gate_id: str = "G2_MAIN"
    reason_note: str = Field(
        default="Duty Officer Living-In manual roll-call adjustment",
        min_length=3,
        max_length=240,
    )

    @field_validator("gate_id")
    @classmethod
    def _validate_gate(cls, value: str) -> str:
        return _normalize_required_text(value, "gate_id").upper()

    @field_validator("reason_note")
    @classmethod
    def _validate_note(cls, value: str) -> str:
        return _assert_dpdp_safe_str(_normalize_required_text(value, "reason_note"), "reason_note")


class LivingInCutoffUpdateRequest(_ImmutableContract):
    """Update the daily Living-In return cutoff time in IST (24-hour HH:MM)."""

    cutoff_time_ist: str
    change_summary: str = Field(
        default="Updated Living In daily return cutoff time",
        min_length=3,
        max_length=240,
    )

    @field_validator("cutoff_time_ist", mode="before")
    @classmethod
    def _validate_cutoff(cls, value: Any) -> str:
        norm = normalize_time_24h(value, "cutoff_time_ist")
        if norm is None:
            raise ValueError("cutoff_time_ist is required in HH:MM 24-hour format")
        return norm

    @field_validator("change_summary")
    @classmethod
    def _validate_summary(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "change_summary"),
            "change_summary",
        )


class CommandKpiDrilldownResponse(_ImmutableContract):
    """Popup drilldown payload triggered when clicking any main KPI card on Station Live Command."""

    box_key: str
    title: str
    total_count: int
    items: list[EnteredNotExitedItem] = Field(default_factory=list)
    living_in_items: list[LivingInPersonItem] = Field(default_factory=list)
    alerts: list[WatchdogAlertResponse] = Field(default_factory=list)


class StationUnitCreateRequest(_ImmutableContract):
    """Create or upsert an airfield unit/squadron entry for enrollment dropdowns."""

    unit_code: str = Field(min_length=2, max_length=64)
    display_name: str = Field(min_length=2, max_length=160)
    parent_group: str | None = Field(default=None, max_length=64)

    @field_validator("unit_code")
    @classmethod
    def _validate_code(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "unit_code").upper()
        cleaned = re.sub(r"[^A-Z0-9_-]+", "_", cleaned).strip("_")
        if len(cleaned) < 2 or len(cleaned) > 64:
            raise ValueError("unit_code must be 2..64 alphanumeric/dash/underscore characters")
        return _assert_dpdp_safe_str(cleaned, "unit_code")

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, "display_name"),
            "display_name",
        )

    @field_validator("parent_group")
    @classmethod
    def _validate_group(cls, value: str | None) -> str | None:
        cleaned = _normalize_optional_text(value, "parent_group")
        return _assert_dpdp_safe_str(cleaned, "parent_group") if cleaned is not None else None


class StationUnitResponse(_ResponseContract):
    """Persisted station unit/squadron catalog option."""

    id: UUID
    unit_code: str
    display_name: str
    parent_group: str | None = None
    is_active: bool
    created_at: datetime


class RfidDailyResetResponse(_ImmutableContract):
    """Outcome of unlinking expired/completed visitor pass RFID cards back to AVAILABLE."""

    released_count: int
    released_card_numbers: list[int] = Field(default_factory=list)
    expired_passes_closed: int = 0
    as_of_utc: datetime


class PassCardFieldPlacement(_ImmutableContract):
    """Single element position and typography inside Pass Card Builder Studio."""

    field_key: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=120)
    side: Literal["FRONT", "BACK"] = "FRONT"
    x_pct: float = Field(ge=0.0, le=100.0)
    y_pct: float = Field(ge=0.0, le=100.0)
    width_pct: float | None = Field(default=None, gt=0.0, le=100.0)
    height_pct: float | None = Field(default=None, gt=0.0, le=100.0)
    font_size_px: int = Field(default=12, ge=6, le=72)
    font_weight: Literal["400", "600", "700", "800"] = "600"
    color: str = Field(default="#0f172a", max_length=32)
    text_align: Literal["left", "center", "right"] = "left"
    show_label: bool = True
    is_visible: bool = True

    @field_validator("field_key", "label")
    @classmethod
    def _validate_text(cls, value: str, info: Any) -> str:
        return _assert_dpdp_safe_str(
            _normalize_required_text(value, str(info.field_name)),
            str(info.field_name),
        )


class PassCardLayoutConfig(_ImmutableContract):
    """Visual Pass Card front/back canvas layout, dimensions, backgrounds, and terms."""

    card_width_mm: float = Field(default=85.6, ge=40.0, le=220.0)
    card_height_mm: float = Field(default=54.0, ge=30.0, le=220.0)
    front_bg_color: str = Field(default="#ffffff", max_length=32)
    front_accent_color: str = Field(default="#1e3a8a", max_length=32)
    back_bg_color: str = Field(default="#f8fafc", max_length=32)
    back_accent_color: str = Field(default="#0f172a", max_length=32)
    front_bg_image_b64: str | None = Field(default=None, max_length=3_000_000)
    back_bg_image_b64: str | None = Field(default=None, max_length=3_000_000)
    header_title: str = Field(
        default="AIR FORCE STATION SULUR — SECURITY PASS",
        min_length=2,
        max_length=140,
    )
    header_subtitle: str = Field(default="AUTHORIZED ACCESS CREDENTIAL", max_length=140)
    back_terms: list[str] = Field(default_factory=list, max_length=12)
    fields: list[PassCardFieldPlacement] = Field(default_factory=list, max_length=60)


class PassCardTemplateCreateRequest(_ImmutableContract):
    """Create a custom visual pass card template in Pass Builder Studio."""

    template_key: str = Field(min_length=2, max_length=64)
    title: str = Field(min_length=2, max_length=120)
    target_category: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=280)
    layout_config: PassCardLayoutConfig

    @field_validator("template_key")
    @classmethod
    def _validate_tpl_key(cls, value: str) -> str:
        cleaned = _normalize_required_text(value, "template_key").upper()
        cleaned = re.sub(r"[^A-Z0-9_-]+", "_", cleaned).strip("_")
        if len(cleaned) < 2 or len(cleaned) > 64:
            raise ValueError("template_key must be 2..64 A-Z, 0-9, '-', or '_'")
        return _assert_dpdp_safe_str(cleaned, "template_key")

    @field_validator("title")
    @classmethod
    def _validate_tpl_title(cls, value: str) -> str:
        return _assert_dpdp_safe_str(_normalize_required_text(value, "title"), "title")

    @field_validator("target_category", "description")
    @classmethod
    def _validate_tpl_opt(cls, value: str | None, info: Any) -> str | None:
        cleaned = _normalize_optional_text(value, str(info.field_name))
        return _assert_dpdp_safe_str(cleaned, str(info.field_name)) if cleaned is not None else None


class PassCardTemplateUpdateRequest(_ImmutableContract):
    """Update layout, colors, backgrounds, or fields of an existing pass card template."""

    title: str | None = Field(default=None, min_length=2, max_length=120)
    target_category: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=280)
    is_active: bool | None = None
    layout_config: PassCardLayoutConfig | None = None

    @field_validator("title", "target_category", "description")
    @classmethod
    def _validate_upd_opt(cls, value: str | None, info: Any) -> str | None:
        cleaned = _normalize_optional_text(value, str(info.field_name))
        return _assert_dpdp_safe_str(cleaned, str(info.field_name)) if cleaned is not None else None


class PassCardTemplateResponse(_ResponseContract):
    """Persisted visual Pass Card template returned to Pass Builder Studio and Print Preview."""

    id: UUID
    template_key: str
    title: str
    target_category: str | None = None
    description: str | None = None
    is_builtin_default: bool
    is_active: bool
    version_no: int
    layout_config: PassCardLayoutConfig
    updated_by_service_no: str
    created_at: datetime
    updated_at: datetime

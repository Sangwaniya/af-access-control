"""Vehicle plate normalization, 3-tier compliance engine, 60s ANPR dedup, and registry."""

from __future__ import annotations

import calendar
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.logging_guard import scrub_value
from core_server.models.identity import IdentityProfile
from core_server.models.vehicle import VehicleGateLog, VehicleRecord
from core_server.models.watchdog_alert import SecurityWatchdogAlert
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.services.audit_service import AuditService
from core_server.services.dual_id_allocator import DualIdAllocator
from core_server.services.form_template_service import (
    FormTemplateService,
    FormTemplateValidationError,
)
from core_server.services.live_event_bus import LiveEventBus
from core_server.services.policy_governance_service import (
    PolicyGovernanceService,
    RuleEvaluationOutcome,
    compute_deterministic_ba_sample,
)
from shared_contracts.enums import (
    AlertStatus,
    ComplianceAlertTier,
    FormTargetScope,
    GatePostureLevel,
    IdentityStatus,
    ManualCheckoutSubjectKind,
    PlateFormat,
    PresenceState,
    PunchDecision,
    RoleCapabilityKey,
    RuleTargetScope,
    VehicleCategory,
    VehicleDocKind,
    VehicleStatus,
    WallEventKind,
)
from shared_contracts.schemas import (
    DEFAULT_INDIAN_MILITARY_PLATE_REGEX,
    AnprGateDecisionResponse,
    AnprScanEventRequest,
    ApprovalLineageSummary,
    ApproverStampRecord,
    CertificateComplianceItem,
    GateLedVehicleBannerPayload,
    GateWallLiveEvent,
    VehicleBlacklistRequest,
    VehicleComplianceReport,
    VehicleDetailResponse,
    VehicleDocumentsUpdateRequest,
    VehicleEnrollRequest,
    build_anpr_vehicle_details_summary,
    evaluate_anpr_direction,
    normalize_time_24h,
    parse_time_24h_to_time,
    resolve_default_vehicle_permit_until,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_MAX_PERMIT_SPAN_DAYS = 1827

_PLATE_NOISE_RE = re.compile(r"[\s\-\u2013\u2014.\u200b\u200c\u200d\u2060\ufeff]+")
_MILITARY_BROAD_ARROW_RE = re.compile(r"^(?:↑|\^|BA)(\d{2}[A-Z]\d{4,7}[A-Z])$")
_BHARAT_SERIES_RE = re.compile(r"^(\d{2}BH\d{4}[A-Z]{1,2})$")
_CIVILIAN_HSRP_RE = re.compile(r"^([A-Z]{2}\d{1,2}[A-Z]{0,3}\d{1,4})$")
_SPECIAL_INSTITUTIONAL_RE = re.compile(r"^[A-Z0-9]{4,16}$")


class VehicleNotFoundError(LookupError):
    """Raised when a requested vehicle record or owner identity does not exist."""


class VehicleConflictError(ValueError):
    """Raised on duplicate plates/permits/RFID tags or conflicting owner/vehicle state."""


class VehicleValidationError(ValueError):
    """Raised when plate format, permit dates, or certificate exemptions are invalid."""


class InvalidPlateFormatError(VehicleValidationError):
    """Raised when a raw plate string cannot be normalized into a supported format."""


def _strip_plate_noise(raw_plate: str) -> str:
    return _PLATE_NOISE_RE.sub("", raw_plate).upper()


def normalize_indian_and_military_plate(
    raw_plate: str,
    *,
    allow_special_institutional: bool = False,
) -> tuple[str, PlateFormat]:
    """Normalize civilian HSRP, Bharat Series, Military Broad Arrow, or plant plate codes."""
    cleaned = _strip_plate_noise(raw_plate)
    if not cleaned:
        raise InvalidPlateFormatError("Vehicle plate number must not be blank")

    mil_match = _MILITARY_BROAD_ARROW_RE.fullmatch(cleaned)
    if mil_match is not None:
        return (f"↑{mil_match.group(1)}", PlateFormat.MILITARY_BROAD_ARROW)

    bh_match = _BHARAT_SERIES_RE.fullmatch(cleaned)
    if bh_match is not None:
        return (bh_match.group(1), PlateFormat.BHARAT_SERIES)

    hsrp_match = _CIVILIAN_HSRP_RE.fullmatch(cleaned)
    if hsrp_match is not None:
        return (hsrp_match.group(1), PlateFormat.CIVILIAN_HSRP)

    if allow_special_institutional and _SPECIAL_INSTITUTIONAL_RE.fullmatch(cleaned):
        return (cleaned, PlateFormat.SPECIAL_INSTITUTIONAL)

    raise InvalidPlateFormatError(f"Invalid or corrupted vehicle plate format: {raw_plate!r}")


def _db_dt_to_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _db_dt_to_utc_opt(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return _db_dt_to_utc(dt)


def _input_dt_to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_IST_TZ).astimezone(UTC)
    return dt.astimezone(UTC)


def _last_day_of_month(target: date) -> date:
    days_in_month = calendar.monthrange(target.year, target.month)[1]
    return date(target.year, target.month, days_in_month)


class VehicleComplianceSubject(Protocol):
    """Structural protocol satisfied by VehicleRecord and VehicleEdgeCacheItem."""

    @property
    def vehicle_pass_code(self) -> str: ...
    @property
    def station_permit_no(self) -> str | None: ...
    @property
    def rc_number(self) -> str | None: ...
    @property
    def rc_expiry(self) -> date | None: ...
    @property
    def dl_number(self) -> str | None: ...
    @property
    def dl_expiry(self) -> date | None: ...
    @property
    def insurance_policy_no(self) -> str | None: ...
    @property
    def insurance_expiry(self) -> date | None: ...
    @property
    def puc_number(self) -> str | None: ...
    @property
    def puc_expiry(self) -> date | None: ...
    @property
    def exempt_documents(self) -> list[str]: ...
    @property
    def permit_valid_from(self) -> date: ...
    @property
    def permit_valid_until(self) -> date: ...
    @property
    def is_blacklisted(self) -> bool: ...
    @property
    def status(self) -> VehicleStatus: ...
    @property
    def status_reason(self) -> str | None: ...


class OwnerComplianceSubject(Protocol):
    """Structural protocol satisfied by IdentityProfile and edge owner cache records."""

    @property
    def status(self) -> IdentityStatus: ...
    @property
    def valid_until(self) -> date: ...


def _format_vehicle_time_24h(value: time | str | None, *, default: str) -> str:
    return normalize_time_24h(value, "permit_time") or default


def evaluate_vehicle_compliance(
    vehicle: VehicleComplianceSubject | None,
    owner: OwnerComplianceSubject | None,
    as_of_date: date,
    yellow_warning_days: int = 30,
    include_current_month_end: bool = True,
    as_of_time: time | None = None,
) -> VehicleComplianceReport:
    """Evaluate RC, DL, Insurance, PUC, and Station Permit into GREEN/YELLOW/RED matrix."""
    if yellow_warning_days < 0:
        raise VehicleValidationError("yellow_warning_days must be non-negative")

    offset_date = as_of_date + timedelta(days=yellow_warning_days)
    horizon_date = (
        max(_last_day_of_month(as_of_date), offset_date)
        if include_current_month_end
        else offset_date
    )

    if vehicle is None:
        return VehicleComplianceReport(
            as_of_date=as_of_date,
            horizon_date=horizon_date,
            alert_tier=ComplianceAlertTier.RED,
            primary_reason="UNREGISTERED_VEHICLE",
            sentry_halt_required=True,
            certificate_statuses=[],
        )

    exempt_set = {doc.strip().upper() for doc in (vehicle.exempt_documents or [])}
    doc_specs: tuple[tuple[VehicleDocKind, str | None, date | None], ...] = (
        (VehicleDocKind.RC, vehicle.rc_number, vehicle.rc_expiry),
        (VehicleDocKind.DL, vehicle.dl_number, vehicle.dl_expiry),
        (VehicleDocKind.INSURANCE, vehicle.insurance_policy_no, vehicle.insurance_expiry),
        (VehicleDocKind.PUC, vehicle.puc_number, vehicle.puc_expiry),
        (
            VehicleDocKind.STATION_PERMIT,
            vehicle.station_permit_no or vehicle.vehicle_pass_code,
            vehicle.permit_valid_until,
        ),
    )

    items: list[CertificateComplianceItem] = []
    permit_from_time = getattr(vehicle, "permit_valid_from_time", None) or time(0, 0)
    permit_until_time = getattr(vehicle, "permit_valid_until_time", None) or time(23, 59)
    for doc_kind, doc_no, expiry_date in doc_specs:
        is_exempt = doc_kind.value in exempt_set
        days_remaining = (expiry_date - as_of_date).days if expiry_date is not None else None
        permit_outside_window = False
        if doc_kind is VehicleDocKind.STATION_PERMIT:
            if as_of_date < vehicle.permit_valid_from or as_of_date > vehicle.permit_valid_until:
                permit_outside_window = True
            elif as_of_time is not None:
                if as_of_date == vehicle.permit_valid_from and as_of_time < permit_from_time:
                    permit_outside_window = True
                elif as_of_date == vehicle.permit_valid_until and as_of_time > permit_until_time:
                    permit_outside_window = True

        if is_exempt:
            tier = ComplianceAlertTier.GREEN
        elif expiry_date is None or expiry_date < as_of_date or permit_outside_window:
            tier = ComplianceAlertTier.RED
        elif expiry_date <= horizon_date:
            tier = ComplianceAlertTier.YELLOW
        else:
            tier = ComplianceAlertTier.GREEN

        items.append(
            CertificateComplianceItem(
                doc_kind=doc_kind,
                document_number=doc_no,
                expiry_date=expiry_date,
                days_remaining=days_remaining,
                is_exempt=is_exempt,
                tier=tier,
            )
        )

    red_reason = _resolve_red_reason(
        vehicle,
        owner,
        as_of_date,
        items,
        as_of_time=as_of_time,
    )
    if red_reason is not None:
        return VehicleComplianceReport(
            as_of_date=as_of_date,
            horizon_date=horizon_date,
            alert_tier=ComplianceAlertTier.RED,
            primary_reason=red_reason,
            sentry_halt_required=True,
            certificate_statuses=items,
        )

    yellow_reason = _resolve_yellow_reason(owner, as_of_date, horizon_date, items)
    if yellow_reason is not None:
        return VehicleComplianceReport(
            as_of_date=as_of_date,
            horizon_date=horizon_date,
            alert_tier=ComplianceAlertTier.YELLOW,
            primary_reason=yellow_reason,
            sentry_halt_required=False,
            certificate_statuses=items,
        )

    return VehicleComplianceReport(
        as_of_date=as_of_date,
        horizon_date=horizon_date,
        alert_tier=ComplianceAlertTier.GREEN,
        primary_reason="COMPLIANT",
        sentry_halt_required=False,
        certificate_statuses=items,
    )


def _resolve_red_reason(
    vehicle: VehicleComplianceSubject,
    owner: OwnerComplianceSubject | None,
    as_of_date: date,
    items: Sequence[CertificateComplianceItem],
    *,
    as_of_time: time | None = None,
) -> str | None:
    if vehicle.is_blacklisted or vehicle.status is VehicleStatus.BLACKLISTED:
        return "VEHICLE_BLACKLISTED"
    if vehicle.status is not VehicleStatus.ACTIVE:
        return vehicle.status_reason or f"VEHICLE_{vehicle.status.value}"
    if owner is None:
        return "OWNER_NOT_FOUND"
    if owner.status is not IdentityStatus.ACTIVE:
        return f"OWNER_{owner.status.value}"
    owner_until_time = getattr(owner, "valid_until_time", None) or time(23, 59)
    if owner.valid_until < as_of_date or (
        as_of_time is not None and owner.valid_until == as_of_date and as_of_time > owner_until_time
    ):
        return "OWNER_PASS_EXPIRED"
    permit_from_time = getattr(vehicle, "permit_valid_from_time", None) or time(0, 0)
    if as_of_date < vehicle.permit_valid_from or (
        as_of_time is not None
        and as_of_date == vehicle.permit_valid_from
        and as_of_time < permit_from_time
    ):
        return "PERMIT_NOT_YET_VALID"
    for item in items:
        if not item.is_exempt and item.tier is ComplianceAlertTier.RED:
            if (
                item.doc_kind is VehicleDocKind.STATION_PERMIT
                and item.expiry_date is not None
                and item.expiry_date == as_of_date
            ):
                return "STATION_PERMIT_EXPIRED"
            suffix = "MISSING" if item.expiry_date is None else "EXPIRED"
            return f"{item.doc_kind.value}_{suffix}"
    return None


def _resolve_yellow_reason(
    owner: OwnerComplianceSubject | None,
    as_of_date: date,
    horizon_date: date,
    items: Sequence[CertificateComplianceItem],
) -> str | None:
    for item in items:
        if not item.is_exempt and item.tier is ComplianceAlertTier.YELLOW:
            return f"{item.doc_kind.value}_EXPIRING_SOON"
    if owner is not None and as_of_date <= owner.valid_until <= horizon_date:
        return "OWNER_PASS_EXPIRING_SOON"
    return None


def _vehicle_snapshot(vehicle: VehicleRecord) -> dict[str, Any]:
    return {
        "vehicle_pass_code": vehicle.vehicle_pass_code,
        "plate_number_normalized": vehicle.plate_number_normalized,
        "plate_format": vehicle.plate_format.value,
        "owner_identity_id": str(vehicle.owner_identity_id),
        "vehicle_category": vehicle.vehicle_category.value,
        "station_permit_no": vehicle.station_permit_no,
        "rfid_tag_uid": vehicle.rfid_tag_uid,
        "rc_expiry": vehicle.rc_expiry.isoformat() if vehicle.rc_expiry else None,
        "dl_expiry": vehicle.dl_expiry.isoformat() if vehicle.dl_expiry else None,
        "insurance_expiry": (
            vehicle.insurance_expiry.isoformat() if vehicle.insurance_expiry else None
        ),
        "puc_expiry": vehicle.puc_expiry.isoformat() if vehicle.puc_expiry else None,
        "exempt_documents": list(vehicle.exempt_documents),
        "permit_valid_from": vehicle.permit_valid_from.isoformat(),
        "permit_valid_from_time": _format_vehicle_time_24h(
            getattr(vehicle, "permit_valid_from_time", None), default="00:00"
        ),
        "permit_valid_until": vehicle.permit_valid_until.isoformat(),
        "permit_valid_until_time": _format_vehicle_time_24h(
            getattr(vehicle, "permit_valid_until_time", None), default="23:59"
        ),
        "status": vehicle.status.value,
        "status_reason": vehicle.status_reason,
        "is_blacklisted": vehicle.is_blacklisted,
        "blacklist_reason": vehicle.blacklist_reason,
    }


def _format_owner_summary(owner: IdentityProfile) -> str:
    rank_prefix = f"{owner.rank_or_title} " if owner.rank_or_title else ""
    return f"{rank_prefix}{owner.full_name} ({owner.display_pass_code})"


def _build_led_banner(
    *,
    gate_id: str,
    scanned_at: datetime,
    plate_display: str,
    plate_format: PlateFormat,
    report: VehicleComplianceReport,
    vehicle: VehicleRecord | None,
    owner: IdentityProfile | None,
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

    return GateLedVehicleBannerPayload(
        gate_id=gate_id,
        scanned_at=scanned_at,
        plate_display=plate_display,
        plate_format=plate_format,
        alert_tier=report.alert_tier,
        primary_reason=report.primary_reason,
        headline_banner=headline,
        owner_summary=_format_owner_summary(owner) if owner is not None else None,
        vehicle_pass_code=vehicle.vehicle_pass_code if vehicle is not None else None,
        certificate_badges=list(report.certificate_statuses),
        movement_decision=movement_decision,
        resulting_presence=resulting_presence,
        sentry_halt_required=report.sentry_halt_required,
        ba_check_prompt_required=ba_check_prompt_required,
    )


async def cascade_owner_vehicles_in_session(
    session: AsyncSession,
    *,
    owner_identity_id: UUID,
    owner_display_pass_code: str,
    new_owner_status: IdentityStatus,
    now_utc: datetime | None = None,
) -> list[str]:
    """Cascade owner POSTED_OUT, SUSPENDED, or SOFT_DELETED to owned active vehicles."""
    if new_owner_status not in {
        IdentityStatus.POSTED_OUT,
        IdentityStatus.SUSPENDED,
        IdentityStatus.SOFT_DELETED,
    }:
        return []

    vehicles = (
        (
            await session.execute(
                select(VehicleRecord)
                .where(
                    VehicleRecord.owner_identity_id == owner_identity_id,
                    VehicleRecord.status == VehicleStatus.ACTIVE,
                    VehicleRecord.is_blacklisted.is_(False),
                )
                .order_by(VehicleRecord.vehicle_pass_code.asc())
            )
        )
        .scalars()
        .all()
    )
    if not vehicles:
        return []

    ts = now_utc or datetime.now(UTC)
    reason = f"OWNER_{new_owner_status.value}:{owner_display_pass_code}"
    cascaded_codes: list[str] = []
    for vehicle in vehicles:
        vehicle.status = VehicleStatus.SUSPENDED
        vehicle.status_reason = reason
        vehicle.updated_at = ts
        cascaded_codes.append(vehicle.vehicle_pass_code)
    await session.flush()
    return cascaded_codes


async def reinstate_owner_vehicles_in_session(
    session: AsyncSession,
    *,
    owner_identity_id: UUID,
    today_ist: date,
    now_utc: datetime | None = None,
) -> list[str]:
    """Restore owner-cascaded vehicles while never unblocking blacklisted/manual ones."""
    vehicles = (
        (
            await session.execute(
                select(VehicleRecord)
                .where(
                    VehicleRecord.owner_identity_id == owner_identity_id,
                    VehicleRecord.status == VehicleStatus.SUSPENDED,
                    VehicleRecord.is_blacklisted.is_(False),
                    VehicleRecord.permit_valid_until >= today_ist,
                )
                .order_by(VehicleRecord.vehicle_pass_code.asc())
            )
        )
        .scalars()
        .all()
    )
    if not vehicles:
        return []

    ts = now_utc or datetime.now(UTC)
    reinstated_codes: list[str] = []
    for vehicle in vehicles:
        if (
            vehicle.status_reason is None
            or not vehicle.status_reason.startswith("OWNER_")
            or vehicle.status_reason == "MANUAL_VEHICLE_SUSPENSION"
        ):
            continue
        vehicle.status = VehicleStatus.ACTIVE
        vehicle.status_reason = "OWNER_REINSTATED"
        vehicle.updated_at = ts
        reinstated_codes.append(vehicle.vehicle_pass_code)
    if reinstated_codes:
        await session.flush()
    return reinstated_codes


class VehicleService:
    """Manages sponsor-linked vehicles, compliance matrix, sponsor cascades, and ANPR scans."""

    def __init__(
        self,
        *,
        allocator: DualIdAllocator,
        audit_service: AuditService,
        live_event_bus: LiveEventBus | None = None,
        policy_service: PolicyGovernanceService | None = None,
        form_service: FormTemplateService | None = None,
    ) -> None:
        self._allocator = allocator
        self._audit_service = audit_service
        self._live_event_bus = live_event_bus
        self._policy_service = policy_service
        self._form_service = form_service

    async def _yellow_horizon_params(self, session: AsyncSession) -> tuple[int, bool]:
        if self._policy_service is None:
            return 30, True
        policy = await self._policy_service.get_active_policy(session)
        return policy.vehicle_yellow_warning_days, policy.vehicle_include_month_end_horizon

    async def _get_owner_or_404(
        self,
        session: AsyncSession,
        owner_id: UUID,
    ) -> IdentityProfile:
        owner = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == owner_id).limit(1)
            )
        ).scalar_one_or_none()
        if owner is None:
            raise VehicleNotFoundError(f"Owner identity {owner_id} not found")
        return owner

    async def _get_vehicle_by_id_or_404(
        self,
        session: AsyncSession,
        vehicle_id: UUID,
    ) -> VehicleRecord:
        vehicle = (
            await session.execute(
                select(VehicleRecord).where(VehicleRecord.id == vehicle_id).limit(1)
            )
        ).scalar_one_or_none()
        if vehicle is None:
            raise VehicleNotFoundError(f"Vehicle {vehicle_id} not found")
        return vehicle

    async def _assert_unique_identifiers(
        self,
        session: AsyncSession,
        *,
        plate_normalized: str | None = None,
        station_permit_no: str | None = None,
        rfid_tag_uid: str | None = None,
        exclude_vehicle_id: UUID | None = None,
    ) -> None:
        checks: list[tuple[Any, str, str]] = []
        if plate_normalized is not None:
            checks.append((VehicleRecord.plate_number_normalized, plate_normalized, "plate_number"))
        if station_permit_no is not None:
            checks.append((VehicleRecord.station_permit_no, station_permit_no, "station_permit_no"))
        if rfid_tag_uid is not None:
            checks.append((VehicleRecord.rfid_tag_uid, rfid_tag_uid, "rfid_tag_uid"))

        for col, value, label in checks:
            stmt = select(VehicleRecord.id).where(col == value)
            if exclude_vehicle_id is not None:
                stmt = stmt.where(VehicleRecord.id != exclude_vehicle_id)
            if (await session.execute(stmt.limit(1))).scalar_one_or_none() is not None:
                raise VehicleConflictError(f"Vehicle {label} {value!r} is already registered")

    def _build_detail_response(
        self,
        vehicle: VehicleRecord,
        owner: IdentityProfile,
        *,
        as_of_date: date | None = None,
        yellow_warning_days: int = 30,
        include_current_month_end: bool = True,
    ) -> VehicleDetailResponse:
        effective_date = as_of_date or datetime.now(_IST_TZ).date()
        report = evaluate_vehicle_compliance(
            vehicle,
            owner,
            effective_date,
            yellow_warning_days=yellow_warning_days,
            include_current_month_end=include_current_month_end,
        )

        created_stamp = ApproverStampRecord.model_validate(vehicle.created_approver_stamp)
        renewal_stamp = (
            ApproverStampRecord.model_validate(vehicle.last_renewal_approver_stamp)
            if vehicle.last_renewal_approver_stamp is not None
            else None
        )
        approval_lineage = ApprovalLineageSummary(
            created_approval=created_stamp,
            last_renewal_approval=renewal_stamp,
            sponsor_service_no=owner.service_or_emp_no or owner.display_pass_code,
            sponsor_full_name=owner.full_name,
            active_sponsors=[],
        )

        return VehicleDetailResponse(
            id=vehicle.id,
            vehicle_pass_code=vehicle.vehicle_pass_code,
            plate_number_normalized=vehicle.plate_number_normalized,
            plate_format=vehicle.plate_format,
            owner_identity_id=vehicle.owner_identity_id,
            owner_display_pass_code=owner.display_pass_code,
            owner_service_or_emp_no=owner.service_or_emp_no,
            owner_full_name=owner.full_name,
            owner_rank_or_title=owner.rank_or_title,
            owner_status=owner.status,
            vehicle_category=vehicle.vehicle_category,
            make_model=vehicle.make_model,
            color=vehicle.color,
            station_permit_no=vehicle.station_permit_no,
            rfid_tag_uid=vehicle.rfid_tag_uid,
            rc_number=vehicle.rc_number,
            rc_expiry=vehicle.rc_expiry,
            dl_number=vehicle.dl_number,
            dl_holder_name=vehicle.dl_holder_name,
            dl_expiry=vehicle.dl_expiry,
            insurance_policy_no=vehicle.insurance_policy_no,
            insurance_provider=vehicle.insurance_provider,
            insurance_expiry=vehicle.insurance_expiry,
            puc_number=vehicle.puc_number,
            puc_expiry=vehicle.puc_expiry,
            exempt_documents=list(vehicle.exempt_documents),
            permit_valid_from=vehicle.permit_valid_from,
            permit_valid_from_time=_format_vehicle_time_24h(
                getattr(vehicle, "permit_valid_from_time", None), default="00:00"
            ),
            permit_valid_until=vehicle.permit_valid_until,
            permit_valid_until_time=_format_vehicle_time_24h(
                getattr(vehicle, "permit_valid_until_time", None), default="23:59"
            ),
            status=vehicle.status,
            status_reason=vehicle.status_reason,
            is_blacklisted=vehicle.is_blacklisted,
            blacklist_reason=vehicle.blacklist_reason,
            presence_state=vehicle.presence_state,
            last_accepted_scan_at=_db_dt_to_utc_opt(vehicle.last_accepted_scan_at),
            last_gate_id=vehicle.last_gate_id,
            approval_lineage=approval_lineage,
            compliance_report=report,
            form_template_key=vehicle.form_template_key,
            custom_metadata=dict(vehicle.custom_metadata or {}),
            created_at=_db_dt_to_utc(vehicle.created_at),
            updated_at=_db_dt_to_utc(vehicle.updated_at),
        )

    async def enroll_vehicle(
        self,
        session: AsyncSession,
        *,
        payload: VehicleEnrollRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
        skip_binary_custom_fields: bool = False,
        commit: bool = True,
    ) -> VehicleDetailResponse:
        """Enroll a vehicle (.C1/.C2) under an ACTIVE owner with biometric ApprovalLineage."""
        if self._policy_service is not None:
            await self._policy_service.assert_role_capability(
                session,
                actor=principal,
                capability_key=RoleCapabilityKey.REGISTER_AND_UPDATE_VEHICLE,
            )
        now_ist = datetime.now(_IST_TZ)
        today_ist = now_ist.date()
        now_time_ist = now_ist.time().replace(second=0, microsecond=0)
        owner = await self._get_owner_or_404(session, payload.owner_identity_id)
        if owner.status is not IdentityStatus.ACTIVE:
            raise VehicleConflictError(
                f"Owner {owner.display_pass_code} is {owner.status.value}, not ACTIVE"
            )
        owner_until_time = getattr(owner, "valid_until_time", None) or time(23, 59)
        if owner.valid_until < today_ist or (
            owner.valid_until == today_ist and now_time_ist > owner_until_time
        ):
            raise VehicleConflictError(
                f"Owner {owner.display_pass_code} pass expired on {owner.valid_until.isoformat()} "
                f"{owner_until_time.strftime('%H:%M')}"
            )

        effective_permit_until: date = (
            payload.permit_valid_until
            if payload.permit_valid_until is not None
            else resolve_default_vehicle_permit_until(
                permit_valid_from=payload.permit_valid_from,
                rc_expiry=payload.rc_expiry,
                dl_expiry=payload.dl_expiry,
                insurance_expiry=payload.insurance_expiry,
                puc_expiry=payload.puc_expiry,
                exempt_documents=payload.exempt_documents,
            )
        )

        plate_field_regex: str | None = DEFAULT_INDIAN_MILITARY_PLATE_REGEX
        plate_rule_customized = False
        if self._form_service is not None:
            try:
                effective_tpl = await self._form_service.resolve_effective_template(
                    session,
                    base_target=FormTargetScope.VEHICLE_ENROLLMENT,
                    template_key=payload.form_template_key,
                )
            except FormTemplateValidationError as exc:
                raise VehicleValidationError(str(exc)) from exc
            plate_fld = next(
                (f for f in effective_tpl.schema_payload.fields if f.field_key == "plate_number"),
                None,
            )
            plate_rule_customized = (
                effective_tpl.version_no > 1 or not effective_tpl.is_builtin_default
            )
            if plate_fld is not None:
                plate_field_regex = plate_fld.regex_pattern

        allow_special = payload.plate_format is PlateFormat.SPECIAL_INSTITUTIONAL or (
            plate_rule_customized and not (plate_field_regex or "").strip()
        )
        try:
            plate_norm, detected_format = normalize_indian_and_military_plate(
                payload.plate_number,
                allow_special_institutional=allow_special,
            )
        except InvalidPlateFormatError:
            if (
                plate_rule_customized
                and plate_field_regex
                and plate_field_regex != DEFAULT_INDIAN_MILITARY_PLATE_REGEX
            ):
                cleaned_custom = _strip_plate_noise(payload.plate_number)
                if re.fullmatch(plate_field_regex, cleaned_custom) or re.fullmatch(
                    plate_field_regex, payload.plate_number.strip()
                ):
                    plate_norm = cleaned_custom or payload.plate_number.strip().upper()
                    detected_format = PlateFormat.SPECIAL_INSTITUTIONAL
                else:
                    raise
            elif plate_rule_customized and not (plate_field_regex or "").strip():
                cleaned_relaxed = _strip_plate_noise(payload.plate_number)
                if len(cleaned_relaxed) < 3 or len(cleaned_relaxed) > 24:
                    raise
                plate_norm = cleaned_relaxed
                detected_format = PlateFormat.SPECIAL_INSTITUTIONAL
            else:
                raise
        if (
            payload.plate_format is not None
            and payload.plate_format is not detected_format
            and not (plate_rule_customized and detected_format is PlateFormat.SPECIAL_INSTITUTIONAL)
        ):
            raise InvalidPlateFormatError(
                f"Plate {plate_norm!r} matched {detected_format.value}, "
                f"not requested {payload.plate_format.value}"
            )

        await self._assert_unique_identifiers(
            session,
            plate_normalized=plate_norm,
            station_permit_no=payload.station_permit_no,
            rfid_tag_uid=payload.rfid_tag_uid,
        )

        vehicle_pass_code = await self._allocator.allocate_vehicle_pass_code(
            session,
            owner_code=owner.display_pass_code,
        )
        form_template_key: str | None = payload.form_template_key
        validated_meta = dict(payload.custom_metadata or {})
        attachment_ids_to_bind: list[UUID] = []
        if self._form_service is not None:
            exempt_list = [doc.value for doc in (payload.exempt_documents or [])]
            builtin_values: dict[str, Any] = {
                "owner_identity_id": str(owner.id),
                "plate_number": plate_norm,
                "plate_format": (
                    payload.plate_format.value
                    if payload.plate_format is not None
                    else detected_format.value
                ),
                "vehicle_category": payload.vehicle_category.value,
                "make_model": payload.make_model,
                "color": payload.color,
                "rfid_tag_uid": payload.rfid_tag_uid,
                "rc_number": payload.rc_number,
                "rc_expiry": payload.rc_expiry.isoformat() if payload.rc_expiry else None,
                "dl_number": payload.dl_number,
                "dl_holder_name": payload.dl_holder_name,
                "dl_expiry": payload.dl_expiry.isoformat() if payload.dl_expiry else None,
                "insurance_policy_no": payload.insurance_policy_no,
                "insurance_provider": payload.insurance_provider,
                "insurance_expiry": (
                    payload.insurance_expiry.isoformat() if payload.insurance_expiry else None
                ),
                "puc_number": payload.puc_number,
                "puc_expiry": payload.puc_expiry.isoformat() if payload.puc_expiry else None,
                "exempt_puc": VehicleDocKind.PUC.value in exempt_list,
                "exempt_insurance": VehicleDocKind.INSURANCE.value in exempt_list,
                "permit_valid_from": payload.permit_valid_from.isoformat(),
                "permit_valid_from_time": payload.permit_valid_from_time,
                "permit_valid_until": effective_permit_until.isoformat(),
                "permit_valid_until_time": payload.permit_valid_until_time,
            }
            skip_plate_regex = (
                detected_format is PlateFormat.SPECIAL_INSTITUTIONAL
                and plate_field_regex == DEFAULT_INDIAN_MILITARY_PLATE_REGEX
            )
            try:
                (
                    tpl,
                    validated_meta,
                    attachment_ids_to_bind,
                ) = await self._form_service.validate_submission(
                    session,
                    base_target=FormTargetScope.VEHICLE_ENROLLMENT,
                    template_key=payload.form_template_key,
                    builtin_values=builtin_values,
                    custom_metadata=validated_meta,
                    skip_builtin_keys=(["plate_number"] if skip_plate_regex else ()),
                    skip_binary_custom_fields=skip_binary_custom_fields,
                )
            except FormTemplateValidationError as exc:
                raise VehicleValidationError(str(exc)) from exc
            form_template_key = tpl.template_key

        now_utc = datetime.now(UTC)
        stamp_dict = scrub_value(approver_stamp.model_dump(mode="json"))

        vehicle = VehicleRecord(
            vehicle_pass_code=vehicle_pass_code,
            plate_number_normalized=plate_norm,
            plate_format=detected_format,
            owner_identity_id=owner.id,
            vehicle_category=payload.vehicle_category,
            make_model=payload.make_model or "Unspecified",
            color=payload.color or "Unspecified",
            station_permit_no=payload.station_permit_no,
            rfid_tag_uid=payload.rfid_tag_uid,
            rc_number=payload.rc_number,
            rc_expiry=payload.rc_expiry,
            dl_number=payload.dl_number,
            dl_holder_name=payload.dl_holder_name,
            dl_expiry=payload.dl_expiry,
            insurance_policy_no=payload.insurance_policy_no,
            insurance_provider=payload.insurance_provider,
            insurance_expiry=payload.insurance_expiry,
            puc_number=payload.puc_number,
            puc_expiry=payload.puc_expiry,
            exempt_documents=[doc.value for doc in (payload.exempt_documents or [])],
            permit_valid_from=payload.permit_valid_from,
            permit_valid_from_time=parse_time_24h_to_time(
                payload.permit_valid_from_time, default=time(0, 0)
            ),
            permit_valid_until=effective_permit_until,
            permit_valid_until_time=parse_time_24h_to_time(
                payload.permit_valid_until_time, default=time(23, 59)
            ),
            status=VehicleStatus.ACTIVE,
            presence_state=PresenceState.OUTSIDE,
            created_approver_stamp=stamp_dict,
            form_template_key=form_template_key,
            custom_metadata=scrub_value(validated_meta),
            created_at=now_utc,
            updated_at=now_utc,
        )
        session.add(vehicle)
        await session.flush()

        if self._form_service is not None and attachment_ids_to_bind:
            await self._form_service.bind_attachments_to_entity(
                session,
                attachment_ids=attachment_ids_to_bind,
                target_scope=FormTargetScope.VEHICLE_ENROLLMENT,
                entity_id=vehicle.id,
            )

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="VEHICLE_ENROLLED",
            target_type="vehicles",
            target_id=vehicle.vehicle_pass_code,
            after_state=_vehicle_snapshot(vehicle),
            approver_stamp=approver_stamp,
        )
        if commit:
            await session.commit()
        else:
            await session.flush()
        yellow_days, include_month_end = await self._yellow_horizon_params(session)
        return self._build_detail_response(
            vehicle,
            owner,
            as_of_date=today_ist,
            yellow_warning_days=yellow_days,
            include_current_month_end=include_month_end,
        )

    async def get_vehicle(
        self,
        session: AsyncSession,
        vehicle_id_or_plate: str,
        *,
        as_of_date: date | None = None,
    ) -> VehicleDetailResponse:
        """Retrieve a vehicle by UUID, normalized plate number, or .C pass code."""
        raw = vehicle_id_or_plate.strip()
        vehicle: VehicleRecord | None = None
        try:
            vehicle_uuid = UUID(raw)
        except ValueError:
            vehicle_uuid = None

        if vehicle_uuid is not None:
            vehicle = (
                await session.execute(
                    select(VehicleRecord).where(VehicleRecord.id == vehicle_uuid).limit(1)
                )
            ).scalar_one_or_none()
        else:
            upper_raw = raw.upper()
            try:
                plate_norm, _ = normalize_indian_and_military_plate(
                    raw,
                    allow_special_institutional=True,
                )
            except InvalidPlateFormatError:
                plate_norm = _strip_plate_noise(raw)

            stmt = (
                select(VehicleRecord)
                .where(
                    or_(
                        VehicleRecord.plate_number_normalized == plate_norm,
                        func.upper(VehicleRecord.vehicle_pass_code) == upper_raw,
                    )
                )
                .limit(1)
            )
            vehicle = (await session.execute(stmt)).scalar_one_or_none()

        if vehicle is None:
            raise VehicleNotFoundError(f"Vehicle {vehicle_id_or_plate!r} not found")
        owner = await self._get_owner_or_404(session, vehicle.owner_identity_id)
        yellow_days, include_month_end = await self._yellow_horizon_params(session)
        return self._build_detail_response(
            vehicle,
            owner,
            as_of_date=as_of_date,
            yellow_warning_days=yellow_days,
            include_current_month_end=include_month_end,
        )

    async def search_vehicles(
        self,
        session: AsyncSession,
        *,
        plate_number: str | None = None,
        vehicle_pass_code: str | None = None,
        owner_identity_id: UUID | None = None,
        alert_tier: ComplianceAlertTier | None = None,
        status: VehicleStatus | None = None,
        as_of_date: date | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[VehicleDetailResponse]:
        """Search vehicles by auto-normalized plate, pass code, owner, status, or alert tier."""
        stmt = select(VehicleRecord)
        if plate_number is not None and plate_number.strip():
            try:
                norm_plate, _ = normalize_indian_and_military_plate(
                    plate_number,
                    allow_special_institutional=True,
                )
            except InvalidPlateFormatError:
                norm_plate = _strip_plate_noise(plate_number)
            stmt = stmt.where(VehicleRecord.plate_number_normalized == norm_plate)

        if vehicle_pass_code is not None and vehicle_pass_code.strip():
            stmt = stmt.where(
                func.upper(VehicleRecord.vehicle_pass_code) == vehicle_pass_code.strip().upper()
            )
        if owner_identity_id is not None:
            stmt = stmt.where(VehicleRecord.owner_identity_id == owner_identity_id)
        if status is not None:
            stmt = stmt.where(VehicleRecord.status == status)

        stmt = stmt.order_by(VehicleRecord.created_at.desc(), VehicleRecord.vehicle_pass_code.asc())
        if alert_tier is None:
            stmt = stmt.limit(limit).offset(offset)

        rows = (await session.execute(stmt)).scalars().all()
        if not rows:
            return []

        owner_ids = list({row.owner_identity_id for row in rows})
        owner_rows = (
            (
                await session.execute(
                    select(IdentityProfile).where(IdentityProfile.id.in_(owner_ids))
                )
            )
            .scalars()
            .all()
        )
        owners_by_id = {row.id: row for row in owner_rows}

        effective_date = as_of_date or datetime.now(_IST_TZ).date()
        yellow_days, include_month_end = await self._yellow_horizon_params(session)
        results: list[VehicleDetailResponse] = []
        for row in rows:
            owner = owners_by_id[row.owner_identity_id]
            detail = self._build_detail_response(
                row,
                owner,
                as_of_date=effective_date,
                yellow_warning_days=yellow_days,
                include_current_month_end=include_month_end,
            )
            if alert_tier is not None and detail.compliance_report.alert_tier is not alert_tier:
                continue
            results.append(detail)

        if alert_tier is not None:
            return results[offset : offset + limit]
        return results

    async def update_documents(
        self,
        session: AsyncSession,
        *,
        vehicle_id: UUID,
        payload: VehicleDocumentsUpdateRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> VehicleDetailResponse:
        """Renew RC/DL/Insurance/PUC/Permit dates while keeping created_approver_stamp."""
        if self._policy_service is not None:
            await self._policy_service.assert_role_capability(
                session,
                actor=principal,
                capability_key=RoleCapabilityKey.REGISTER_AND_UPDATE_VEHICLE,
            )
        vehicle = await self._get_vehicle_by_id_or_404(session, vehicle_id)
        owner = await self._get_owner_or_404(session, vehicle.owner_identity_id)
        before_state = _vehicle_snapshot(vehicle)

        new_valid_from = payload.permit_valid_from or vehicle.permit_valid_from
        new_valid_until = payload.permit_valid_until or vehicle.permit_valid_until
        new_from_time = parse_time_24h_to_time(
            payload.permit_valid_from_time,
            default=getattr(vehicle, "permit_valid_from_time", None) or time(0, 0),
        )
        new_until_time = parse_time_24h_to_time(
            payload.permit_valid_until_time,
            default=getattr(vehicle, "permit_valid_until_time", None) or time(23, 59),
        )
        if new_valid_until < new_valid_from:
            raise VehicleValidationError("permit_valid_until must be on or after permit_valid_from")
        if new_valid_from == new_valid_until and new_until_time < new_from_time:
            raise VehicleValidationError(
                "permit_valid_until_time must be on or after permit_valid_from_time"
            )
        if (new_valid_until - new_valid_from).days > _MAX_PERMIT_SPAN_DAYS:
            raise VehicleValidationError(
                f"Permit validity span cannot exceed {_MAX_PERMIT_SPAN_DAYS} days (5 years)"
            )

        if (
            payload.exempt_documents
            and vehicle.vehicle_category is not VehicleCategory.MILITARY_SERVICE_VEHICLE
        ):
            raise VehicleValidationError(
                "Only MILITARY_SERVICE_VEHICLE records may have exempt_documents"
            )

        await self._assert_unique_identifiers(
            session,
            station_permit_no=payload.station_permit_no,
            rfid_tag_uid=payload.rfid_tag_uid,
            exclude_vehicle_id=vehicle.id,
        )

        direct_fields = (
            "rc_number",
            "rc_expiry",
            "dl_number",
            "dl_holder_name",
            "dl_expiry",
            "insurance_policy_no",
            "insurance_provider",
            "insurance_expiry",
            "puc_number",
            "puc_expiry",
            "station_permit_no",
            "permit_valid_from",
            "permit_valid_until",
            "rfid_tag_uid",
        )
        for field_name in direct_fields:
            new_val = getattr(payload, field_name)
            if new_val is not None:
                setattr(vehicle, field_name, new_val)

        if payload.exempt_documents is not None:
            vehicle.exempt_documents = [doc.value for doc in payload.exempt_documents]
        vehicle.permit_valid_from_time = new_from_time
        vehicle.permit_valid_until_time = new_until_time

        now_ist = datetime.now(_IST_TZ)
        today_ist = now_ist.date()
        now_time_ist = now_ist.time().replace(second=0, microsecond=0)
        if (
            vehicle.status is VehicleStatus.EXPIRED
            and not vehicle.is_blacklisted
            and (
                vehicle.permit_valid_until > today_ist
                or (
                    vehicle.permit_valid_until == today_ist
                    and now_time_ist <= vehicle.permit_valid_until_time
                )
            )
        ):
            vehicle.status = VehicleStatus.ACTIVE
            vehicle.status_reason = "DOCUMENTS_RENEWED"

        vehicle.last_renewal_approver_stamp = scrub_value(approver_stamp.model_dump(mode="json"))
        vehicle.updated_at = datetime.now(UTC)

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="VEHICLE_DOCUMENTS_UPDATED",
            target_type="vehicles",
            target_id=vehicle.vehicle_pass_code,
            before_state=before_state,
            after_state=_vehicle_snapshot(vehicle),
            approver_stamp=approver_stamp,
        )
        await session.commit()
        yellow_days, include_month_end = await self._yellow_horizon_params(session)
        return self._build_detail_response(
            vehicle,
            owner,
            as_of_date=today_ist,
            yellow_warning_days=yellow_days,
            include_current_month_end=include_month_end,
        )

    async def update_blacklist_status(
        self,
        session: AsyncSession,
        *,
        vehicle_id: UUID,
        payload: VehicleBlacklistRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> VehicleDetailResponse:
        """Blacklist, manually suspend, or reinstate a vehicle with audit trail."""
        vehicle = await self._get_vehicle_by_id_or_404(session, vehicle_id)
        owner = await self._get_owner_or_404(session, vehicle.owner_identity_id)
        today_ist = datetime.now(_IST_TZ).date()
        before_state = _vehicle_snapshot(vehicle)

        if payload.target_status is VehicleStatus.BLACKLISTED:
            vehicle.is_blacklisted = True
            vehicle.blacklist_reason = payload.reason
            vehicle.status = VehicleStatus.BLACKLISTED
            vehicle.status_reason = payload.reason
            action_type = "VEHICLE_BLACKLISTED"
        elif payload.target_status is VehicleStatus.SUSPENDED:
            vehicle.is_blacklisted = False
            vehicle.blacklist_reason = payload.reason
            vehicle.status = VehicleStatus.SUSPENDED
            vehicle.status_reason = "MANUAL_VEHICLE_SUSPENSION"
            action_type = "VEHICLE_MANUALLY_SUSPENDED"
        else:
            now_ist = datetime.now(_IST_TZ)
            today_check = now_ist.date()
            time_check = now_ist.time().replace(second=0, microsecond=0)
            until_time = getattr(vehicle, "permit_valid_until_time", None) or time(23, 59)
            if vehicle.permit_valid_until < today_check or (
                vehicle.permit_valid_until == today_check and time_check > until_time
            ):
                raise VehicleConflictError(
                    f"Cannot activate vehicle {vehicle.vehicle_pass_code}: permit expired on "
                    f"{vehicle.permit_valid_until.isoformat()} {until_time.strftime('%H:%M')}"
                )
            vehicle.is_blacklisted = False
            vehicle.blacklist_reason = None
            vehicle.status = VehicleStatus.ACTIVE
            vehicle.status_reason = "MANUAL_VEHICLE_REINSTATED"
            action_type = "VEHICLE_BLACKLIST_CLEARED"

        vehicle.updated_at = datetime.now(UTC)

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type=action_type,
            target_type="vehicles",
            target_id=vehicle.vehicle_pass_code,
            before_state=before_state,
            after_state={**_vehicle_snapshot(vehicle), "operator_reason": payload.reason},
            approver_stamp=approver_stamp,
        )
        await session.commit()
        return self._build_detail_response(vehicle, owner, as_of_date=today_ist)

    async def process_anpr_scan(
        self,
        session: AsyncSession,
        *,
        payload: AnprScanEventRequest,
    ) -> AnprGateDecisionResponse:
        """Process RTX 3050 Edge ANPR / Sentry event with 60s front+rear dedup and TV banner."""
        scanned_utc = (
            _input_dt_to_utc(payload.scanned_at)
            if payload.scanned_at is not None
            else datetime.now(UTC)
        )
        scanned_ist = scanned_utc.astimezone(_IST_TZ)
        as_of_date = scanned_ist.date()
        as_of_time = scanned_ist.time().replace(second=0, microsecond=0)

        vehicle: VehicleRecord | None = None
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
            vehicle = (
                await session.execute(
                    select(VehicleRecord)
                    .where(
                        VehicleRecord.plate_number_normalized == candidate_norm,
                        VehicleRecord.plate_format == PlateFormat.SPECIAL_INSTITUTIONAL,
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if vehicle is None:
                raise
            plate_norm = candidate_norm
            plate_format = candidate_fmt

        if vehicle is None:
            vehicle = (
                await session.execute(
                    select(VehicleRecord)
                    .where(VehicleRecord.plate_number_normalized == plate_norm)
                    .limit(1)
                )
            ).scalar_one_or_none()

        owner: IdentityProfile | None = None
        if vehicle is not None:
            owner = (
                await session.execute(
                    select(IdentityProfile)
                    .where(IdentityProfile.id == vehicle.owner_identity_id)
                    .limit(1)
                )
            ).scalar_one_or_none()

        yellow_days, include_month_end = await self._yellow_horizon_params(session)
        report = evaluate_vehicle_compliance(
            vehicle,
            owner,
            as_of_date,
            yellow_warning_days=yellow_days,
            include_current_month_end=include_month_end,
            as_of_time=as_of_time,
        )

        gate_profile = (
            await self._policy_service.get_effective_gate_capability(
                session,
                payload.gate_id,
                as_of_time=scanned_utc,
            )
            if self._policy_service is not None
            else None
        )
        rule_eval: RuleEvaluationOutcome | None = (
            await self._policy_service.evaluate_custom_rules(
                session,
                target_scope=RuleTargetScope.VEHICLE_ANPR,
                event_time=scanned_utc,
                gate_id=payload.gate_id,
                category=owner.category if owner is not None else None,
                vehicle_category=vehicle.vehicle_category if vehicle is not None else None,
                residency_type=owner.residency_type if owner is not None else None,
                pv_status=owner.pv_status if owner is not None else None,
                custom_metadata=owner.custom_metadata if owner is not None else None,
            )
            if self._policy_service is not None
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
                movement_decision, next_presence = evaluate_anpr_direction(
                    payload.direction,
                    vehicle.presence_state,
                    _db_dt_to_utc_opt(vehicle.last_accepted_scan_at),
                    scanned_utc,
                    cooldown_sec=effective_cooldown,
                )
                resulting_presence = next_presence
                if movement_decision in {PunchDecision.ACCEPTED_IN, PunchDecision.ACCEPTED_OUT}:
                    vehicle.presence_state = next_presence
                    vehicle.last_accepted_scan_at = scanned_utc
                    vehicle.last_gate_id = payload.gate_id
                    vehicle.updated_at = datetime.now(UTC)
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
            if (
                vehicle.is_blacklisted
                or vehicle.status in {VehicleStatus.BLACKLISTED, VehicleStatus.SUSPENDED}
                or owner is None
                or owner.status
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
            movement_decision, next_presence = evaluate_anpr_direction(
                payload.direction,
                vehicle.presence_state,
                _db_dt_to_utc_opt(vehicle.last_accepted_scan_at),
                scanned_utc,
                cooldown_sec=effective_cooldown,
            )
            resulting_presence = next_presence
            if movement_decision in {PunchDecision.ACCEPTED_IN, PunchDecision.ACCEPTED_OUT}:
                vehicle.presence_state = next_presence
                vehicle.last_accepted_scan_at = scanned_utc
                vehicle.last_gate_id = payload.gate_id
                vehicle.updated_at = datetime.now(UTC)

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

        log_id: UUID | None = None
        if should_persist:
            gate_log = VehicleGateLog(
                scanned_at=scanned_utc,
                gate_id=payload.gate_id,
                lane_type=payload.lane_type,
                camera_id=payload.camera_id,
                source_mode=payload.source_mode,
                plate_number_normalized=plate_norm,
                raw_ocr_text=payload.raw_plate_text[:64],
                ocr_confidence=payload.ocr_confidence,
                vehicle_id=vehicle.id if vehicle is not None else None,
                owner_identity_id=owner.id if owner is not None else None,
                alert_tier=report.alert_tier,
                primary_reason=report.primary_reason,
                movement_decision=movement_decision,
                resulting_presence=resulting_presence,
                led_banner_snapshot=scrub_value(led_banner.model_dump(mode="json")),
            )
            session.add(gate_log)
            if (
                vehicle is not None
                and movement_decision is PunchDecision.ACCEPTED_OUT
                and resulting_presence is PresenceState.OUTSIDE
            ):
                await session.execute(
                    update(SecurityWatchdogAlert)
                    .where(
                        SecurityWatchdogAlert.subject_kind == ManualCheckoutSubjectKind.VEHICLE,
                        SecurityWatchdogAlert.subject_id == vehicle.id,
                        SecurityWatchdogAlert.status.in_(
                            [AlertStatus.OPEN, AlertStatus.ACKNOWLEDGED]
                        ),
                    )
                    .values(
                        status=AlertStatus.RESOLVED,
                        resolved_by_service_no="SYSTEM_ANPR_EXIT",
                        resolved_at=scanned_utc,
                        resolution_note="AUTO_RESOLVED_ON_EXIT_SCAN",
                    )
                )
            await session.commit()
            log_id = gate_log.id

        if self._live_event_bus is not None and (
            gate_profile is None or gate_profile.tv_wall_broadcast_enabled
        ):
            self._live_event_bus.publish_gate_event(
                GateWallLiveEvent(
                    event_id=uuid4(),
                    event_kind=WallEventKind.VEHICLE_ANPR_DECISION,
                    gate_id=payload.gate_id,
                    emitted_at=scanned_utc,
                    vehicle_banner=led_banner,
                )
            )

        return AnprGateDecisionResponse(
            log_id=log_id,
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
            owner_identity_id=owner.id if owner is not None else None,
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

    async def cascade_owner_status_change(
        self,
        session: AsyncSession,
        *,
        owner_identity_id: UUID,
        owner_display_pass_code: str,
        new_owner_status: IdentityStatus,
        now_utc: datetime | None = None,
    ) -> list[str]:
        """Suspend active non-blacklisted vehicles when owner becomes POSTED_OUT/SUSPENDED."""
        return await cascade_owner_vehicles_in_session(
            session,
            owner_identity_id=owner_identity_id,
            owner_display_pass_code=owner_display_pass_code,
            new_owner_status=new_owner_status,
            now_utc=now_utc,
        )

    async def reinstate_owner_vehicles(
        self,
        session: AsyncSession,
        *,
        owner_identity_id: UUID,
        today_ist: date,
        now_utc: datetime | None = None,
    ) -> list[str]:
        """Restore owner-cascaded vehicles while preserving blacklisted/manual holds."""
        return await reinstate_owner_vehicles_in_session(
            session,
            owner_identity_id=owner_identity_id,
            today_ist=today_ist,
            now_utc=now_utc,
        )

    async def sweep_expired_vehicles(
        self,
        session: AsyncSession,
        *,
        effective_date: date,
        now_utc: datetime | None = None,
    ) -> list[str]:
        """Mark ACTIVE non-blacklisted vehicles with expired station permits as EXPIRED."""
        expired = (
            (
                await session.execute(
                    select(VehicleRecord)
                    .where(
                        VehicleRecord.status == VehicleStatus.ACTIVE,
                        VehicleRecord.is_blacklisted.is_(False),
                        VehicleRecord.permit_valid_until < effective_date,
                    )
                    .order_by(VehicleRecord.vehicle_pass_code.asc())
                )
            )
            .scalars()
            .all()
        )
        if not expired:
            return []
        ts = now_utc or datetime.now(UTC)
        codes: list[str] = []
        for vehicle in expired:
            vehicle.status = VehicleStatus.EXPIRED
            vehicle.status_reason = "PERMIT_EXPIRED"
            vehicle.updated_at = ts
            codes.append(vehicle.vehicle_pass_code)
        await session.flush()
        return codes

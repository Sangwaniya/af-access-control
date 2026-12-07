"""360-degree identity enrollment, Pass-Gate auto-IN, lineage, and gate-access service."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.logging_guard import scrub_value
from core_server.models.device import DeviceRecord, GateAccessWindow
from core_server.models.identity import (
    IdentityGatePermission,
    IdentityProfile,
    IdentitySponsorLink,
    SchoolStudentGuardianLink,
)
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.services.audit_service import AuditService
from core_server.services.dual_id_allocator import DualIdAllocator
from core_server.services.policy_governance_service import (
    PolicyGovernanceService,
    PolicyValidationError,
    capability_for_enrollment_module,
)
from core_server.services.transaction_logger import TransactionLogger
from core_server.services.vehicle_service import reinstate_owner_vehicles_in_session
from shared_contracts.enums import (
    DeviceOperationalMode,
    EnrollmentModule,
    IdentityStatus,
    PoliceVerificationStatus,
    PresenceState,
    PunchDecision,
    RoleCapabilityKey,
    SponsorType,
    StationCategory,
)
from shared_contracts.schemas import (
    ActivateStudentBiometricsRequest,
    AddSponsorRequest,
    ApprovalLineageSummary,
    ApproverStampRecord,
    ContractorInstitutionalEnrollRequest,
    DependentFamilyEnrollRequest,
    DomesticGuestEnrollRequest,
    GatePermissionInput,
    GatePermissionsSyncPlanResponse,
    GatePermissionsUpdateRequest,
    GatePermissionView,
    IdentityDetailResponse,
    IdentityEnrollRequest,
    IdentityRenewRequest,
    MasterPersonnelEnrollRequest,
    SchoolEnrollRequest,
    SchoolEnrollResponse,
    SchoolStudentGuardianView,
    SchoolVeteranEnrollRequest,
    SponsorSummaryView,
    StationPolicyPayload,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_MAX_RENEWAL_SPAN_DAYS = 1827


class IdentityNotFoundError(LookupError):
    """Raised when a requested identity or sponsor profile does not exist."""


class IdentityConflictError(ValueError):
    """Raised when display_pass_code or sponsor link conflicts with an existing record."""


class IdentityValidationError(ValueError):
    """Raised when enrollment, sponsorship, or gate-window business rules are violated."""


@dataclass(frozen=True, slots=True)
class _SponsorLinkDraft:
    sponsor: IdentityProfile
    sponsor_type: SponsorType
    relationship_label: str
    quarter_no: str | None
    is_primary_sponsor: bool


@dataclass(frozen=True, slots=True)
class _EnrollmentResolution:
    display_pass_code: str
    service_or_emp_no: str | None
    is_govt_employee: bool
    pv_status: PoliceVerificationStatus
    pv_reference_no: str | None
    pv_valid_until: date | None
    dormant_student: bool
    sponsor_drafts: list[_SponsorLinkDraft]
    school_link_target: tuple[IdentityProfile, str, str, str] | None


def _ensure_aware_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _identity_snapshot(identity: IdentityProfile) -> dict[str, Any]:
    return {
        "device_pin": identity.device_pin,
        "display_pass_code": identity.display_pass_code,
        "enrollment_module": identity.enrollment_module.value,
        "category": identity.category.value,
        "status": identity.status.value,
        "full_name": identity.full_name,
        "valid_from": identity.valid_from.isoformat(),
        "valid_until": identity.valid_until.isoformat(),
        "presence_state": identity.presence_state.value,
        "pv_status": identity.pv_status.value,
    }


class IdentityService:
    """Orchestrates dual-ID enrollment, Pass Gate auto-IN, renewals, and gate permissions."""

    def __init__(
        self,
        *,
        allocator: DualIdAllocator,
        audit_service: AuditService,
        tx_logger: TransactionLogger,
        policy_service: PolicyGovernanceService | None = None,
    ) -> None:
        self._allocator = allocator
        self._audit_service = audit_service
        self._tx_logger = tx_logger
        self._policy_service = policy_service

    async def _enforce_policy_on_enrollment(
        self,
        session: AsyncSession,
        *,
        module: EnrollmentModule,
        category: StationCategory,
        valid_from: date,
        valid_until: date,
        pv_status: PoliceVerificationStatus,
        pv_valid_until: date | None,
        custom_metadata: dict[str, Any] | None,
        principal: OperatorPrincipal,
        check_custom_fields: bool = True,
        for_renewal: bool = False,
    ) -> tuple[date | None, dict[str, Any], StationPolicyPayload | None]:
        if self._policy_service is None:
            return pv_valid_until, dict(custom_metadata or {}), None

        await self._policy_service.assert_role_capability(
            session,
            actor=principal,
            capability_key=capability_for_enrollment_module(module),
        )
        policy = await self._policy_service.get_active_policy(session)
        today_ist = datetime.now(_IST_TZ).date()
        anchor_date = max(valid_from, today_ist) if for_renewal else valid_from
        span_days = (valid_until - anchor_date).days
        max_days = policy.max_validity_days_by_category.get(category.value)
        if max_days is not None and span_days > max_days:
            raise IdentityValidationError(
                f"Validity span ({span_days} days) exceeds policy max limit of {max_days} days "
                f"for {category.value}"
            )

        effective_pv_valid_until = pv_valid_until
        if pv_status is PoliceVerificationStatus.PROVISIONAL_ONLINE:
            if not policy.provisional_pv_allowed:
                raise IdentityValidationError(
                    "Provisional online police verification is disabled by active station policy"
                )
            max_pv_date = today_ist + timedelta(days=policy.provisional_pv_grace_days)
            if effective_pv_valid_until is None:
                effective_pv_valid_until = max_pv_date
            elif effective_pv_valid_until > max_pv_date:
                raise IdentityValidationError(
                    f"Provisional pv_valid_until cannot exceed {policy.provisional_pv_grace_days} "
                    f"grace days ({max_pv_date.isoformat()}) under active policy"
                )

        validated_meta = dict(custom_metadata or {})
        if check_custom_fields:
            try:
                validated_meta = await self._policy_service.validate_custom_metadata(
                    session,
                    module=module,
                    custom_metadata=validated_meta,
                )
            except PolicyValidationError as exc:
                raise IdentityValidationError(str(exc)) from exc

        return effective_pv_valid_until, validated_meta, policy

    async def _get_identity_or_404(
        self,
        session: AsyncSession,
        identity_id: UUID,
    ) -> IdentityProfile:
        stmt = select(IdentityProfile).where(IdentityProfile.id == identity_id).limit(1)
        identity = (await session.execute(stmt)).scalar_one_or_none()
        if identity is None:
            raise IdentityNotFoundError(f"Identity {identity_id} not found")
        return identity

    async def _resolve_enrollment_device(
        self,
        session: AsyncSession,
        approver_stamp: ApproverStampRecord,
    ) -> DeviceRecord:
        stmt = (
            select(DeviceRecord)
            .where(DeviceRecord.serial_number == approver_stamp.device_serial)
            .limit(1)
        )
        device = (await session.execute(stmt)).scalar_one_or_none()
        if device is None:
            raise IdentityValidationError(
                f"Approver terminal {approver_stamp.device_serial} is not registered"
            )
        if not device.is_enabled:
            raise IdentityValidationError(
                f"Approver terminal {approver_stamp.device_serial} is currently disabled"
            )
        return device

    async def _resolve_active_sponsors(
        self,
        session: AsyncSession,
        sponsor_ids: list[UUID],
    ) -> dict[UUID, IdentityProfile]:
        if not sponsor_ids:
            return {}
        unique_ids = list(dict.fromkeys(sponsor_ids))
        stmt = select(IdentityProfile).where(IdentityProfile.id.in_(unique_ids))
        rows = (await session.execute(stmt)).scalars().all()
        by_id = {row.id: row for row in rows}
        for sponsor_id in unique_ids:
            sponsor = by_id.get(sponsor_id)
            if sponsor is None:
                raise IdentityNotFoundError(f"Sponsor identity {sponsor_id} not found")
            if sponsor.status is not IdentityStatus.ACTIVE:
                raise IdentityValidationError(
                    f"Sponsor {sponsor.display_pass_code} is {sponsor.status.value}, not ACTIVE"
                )
        return by_id

    async def _ensure_unique_pass_code(
        self,
        session: AsyncSession,
        display_pass_code: str,
    ) -> None:
        stmt = (
            select(IdentityProfile.id)
            .where(IdentityProfile.display_pass_code == display_pass_code)
            .limit(1)
        )
        if (await session.execute(stmt)).scalar_one_or_none() is not None:
            raise IdentityConflictError(
                f"Identity with display_pass_code {display_pass_code!r} already exists"
            )

    async def _resolve_module_enrollment(
        self,
        session: AsyncSession,
        payload: IdentityEnrollRequest,
    ) -> _EnrollmentResolution:
        if isinstance(payload, MasterPersonnelEnrollRequest):
            code = self._allocator.build_master_pass_code(payload.service_or_emp_no)
            return _EnrollmentResolution(
                display_pass_code=code,
                service_or_emp_no=code,
                is_govt_employee=True,
                pv_status=PoliceVerificationStatus.NOT_REQUIRED,
                pv_reference_no=None,
                pv_valid_until=None,
                dormant_student=False,
                sponsor_drafts=[],
                school_link_target=None,
            )

        if isinstance(payload, DependentFamilyEnrollRequest):
            sponsors = await self._resolve_active_sponsors(session, [payload.sponsor_identity_id])
            sponsor = sponsors[payload.sponsor_identity_id]
            code = await self._allocator.allocate_child_pass_code(
                session,
                parent_code=sponsor.display_pass_code,
                suffix_letter="F",
            )
            return _EnrollmentResolution(
                display_pass_code=code,
                service_or_emp_no=payload.service_or_emp_no,
                is_govt_employee=payload.is_govt_employee,
                pv_status=PoliceVerificationStatus.NOT_REQUIRED,
                pv_reference_no=None,
                pv_valid_until=None,
                dormant_student=False,
                sponsor_drafts=[
                    _SponsorLinkDraft(
                        sponsor=sponsor,
                        sponsor_type=payload.sponsor_type,
                        relationship_label=payload.relationship_label,
                        quarter_no=payload.quarter_no,
                        is_primary_sponsor=True,
                    )
                ],
                school_link_target=None,
            )

        if isinstance(payload, DomesticGuestEnrollRequest):
            sponsors_by_id = await self._resolve_active_sponsors(
                session,
                [item.sponsor_identity_id for item in payload.sponsors],
            )
            primary_item = next(
                (item for item in payload.sponsors if item.is_primary_sponsor),
                payload.sponsors[0],
            )
            primary_sponsor = sponsors_by_id[primary_item.sponsor_identity_id]
            suffix = "S" if payload.category is StationCategory.DOMESTIC_SERVANT else "G"
            code = await self._allocator.allocate_child_pass_code(
                session,
                parent_code=primary_sponsor.display_pass_code,
                suffix_letter=suffix,
            )
            drafts = [
                _SponsorLinkDraft(
                    sponsor=sponsors_by_id[item.sponsor_identity_id],
                    sponsor_type=item.sponsor_type,
                    relationship_label=item.relationship_label,
                    quarter_no=item.quarter_no,
                    is_primary_sponsor=(item is primary_item),
                )
                for item in payload.sponsors
            ]
            return _EnrollmentResolution(
                display_pass_code=code,
                service_or_emp_no=payload.service_or_emp_no,
                is_govt_employee=False,
                pv_status=payload.pv_status,
                pv_reference_no=payload.pv_reference_no,
                pv_valid_until=payload.pv_valid_until,
                dormant_student=False,
                sponsor_drafts=drafts,
                school_link_target=None,
            )

        if isinstance(payload, ContractorInstitutionalEnrollRequest):
            if payload.parent_contractor_id is not None:
                parents = await self._resolve_active_sponsors(
                    session,
                    [payload.parent_contractor_id],
                )
                parent = parents[payload.parent_contractor_id]
                if parent.enrollment_module is not EnrollmentModule.CONTRACTOR_INSTITUTIONAL:
                    raise IdentityValidationError(
                        "parent_contractor_id must reference a CONTRACTOR_INSTITUTIONAL identity"
                    )
                code = await self._allocator.allocate_child_pass_code(
                    session,
                    parent_code=parent.display_pass_code,
                    suffix_letter="W",
                )
                drafts = [
                    _SponsorLinkDraft(
                        sponsor=parent,
                        sponsor_type=payload.sponsor_type,
                        relationship_label=payload.relationship_label,
                        quarter_no=None,
                        is_primary_sponsor=True,
                    )
                ]
                service_no = payload.service_or_emp_no
            else:
                if payload.service_or_emp_no is None:  # pragma: no cover - schema guarded
                    raise IdentityValidationError("Top-level contractor requires service_or_emp_no")
                code = self._allocator.build_contractor_top_pass_code(
                    org_prefix=payload.org_prefix,
                    code=payload.service_or_emp_no,
                )
                drafts = []
                service_no = code

            return _EnrollmentResolution(
                display_pass_code=code,
                service_or_emp_no=service_no,
                is_govt_employee=False,
                pv_status=payload.pv_status,
                pv_reference_no=payload.pv_reference_no,
                pv_valid_until=payload.pv_valid_until,
                dormant_student=False,
                sponsor_drafts=drafts,
                school_link_target=None,
            )

        if not isinstance(payload, SchoolVeteranEnrollRequest):  # pragma: no cover
            raise TypeError(f"Unsupported enrollment payload type: {type(payload)!r}")
        if payload.category is StationCategory.EX_SERVICEMAN:
            raw_esm = payload.echs_or_ppo_no or payload.service_or_emp_no
            if raw_esm is None:  # pragma: no cover - schema guarded
                raise IdentityValidationError("EX_SERVICEMAN requires echs_or_ppo_no")
            code = self._allocator.build_esm_pass_code(raw_esm)
            return _EnrollmentResolution(
                display_pass_code=code,
                service_or_emp_no=code,
                is_govt_employee=False,
                pv_status=PoliceVerificationStatus.NOT_REQUIRED,
                pv_reference_no=None,
                pv_valid_until=None,
                dormant_student=False,
                sponsor_drafts=[],
                school_link_target=None,
            )

        if payload.dormant_student:
            if not (payload.school_code and payload.student_roll):  # pragma: no cover
                raise IdentityValidationError(
                    "Dormant student requires school_code and student_roll"
                )
            code = self._allocator.build_school_student_pass_code(
                payload.school_code,
                payload.student_roll,
            )
            return _EnrollmentResolution(
                display_pass_code=code,
                service_or_emp_no=payload.student_roll.upper(),
                is_govt_employee=False,
                pv_status=PoliceVerificationStatus.NOT_REQUIRED,
                pv_reference_no=None,
                pv_valid_until=None,
                dormant_student=True,
                sponsor_drafts=[],
                school_link_target=None,
            )

        if payload.student_identity_id is not None:
            student = await self._get_identity_or_404(session, payload.student_identity_id)
        else:
            if not (payload.school_code and payload.student_roll):  # pragma: no cover
                raise IdentityValidationError("Guardian requires student reference")
            student_code = self._allocator.build_school_student_pass_code(
                payload.school_code,
                payload.student_roll,
            )
            student_stmt = (
                select(IdentityProfile)
                .where(IdentityProfile.display_pass_code == student_code)
                .limit(1)
            )
            found_student = (await session.execute(student_stmt)).scalar_one_or_none()
            if found_student is None:
                raise IdentityNotFoundError(f"Dormant student {student_code!r} not found")
            student = found_student

        if student.category is not StationCategory.SCHOOL_GUARDIAN_STUDENT:
            raise IdentityValidationError(
                "Target student_identity_id must have category SCHOOL_GUARDIAN_STUDENT"
            )
        code = await self._allocator.allocate_child_pass_code(
            session,
            parent_code=student.display_pass_code,
            suffix_letter="P",
        )
        school_name = payload.school_code or "KV"
        class_sec = payload.student_class_section or "GENERAL"
        relation = (payload.relation_to_student or "GUARDIAN").upper()
        return _EnrollmentResolution(
            display_pass_code=code,
            service_or_emp_no=payload.service_or_emp_no,
            is_govt_employee=False,
            pv_status=PoliceVerificationStatus.NOT_REQUIRED,
            pv_reference_no=None,
            pv_valid_until=None,
            dormant_student=False,
            sponsor_drafts=[],
            school_link_target=(student, school_name, class_sec, relation),
        )

    async def _validate_and_apply_gate_permissions(
        self,
        session: AsyncSession,
        *,
        identity: IdentityProfile,
        permissions: list[GatePermissionInput],
        actor_service_no: str,
    ) -> tuple[list[IdentityGatePermission], list[str], list[str], dict[str, list[str]]]:
        existing_rows = list(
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
        prev_allowed_gates = {row.gate_id for row in existing_rows if row.is_allowed}

        window_codes = {item.window_code for item in permissions if item.window_code is not None}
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

        for item in permissions:
            if item.gate_id in {"PASS_SECTION", "G1_PASS"}:
                raise IdentityValidationError(
                    "Pass Section is an indoor desk inside G2 Main Gate and cannot be assigned "
                    "as an entry gate; select G2_MAIN instead"
                )
            if item.window_code is None:
                continue
            window = windows_by_code.get(item.window_code)
            if window is None or not window.is_active:
                raise IdentityValidationError(
                    f"Gate access window {item.window_code!r} does not exist or is inactive"
                )
            if item.is_allowed and item.gate_id not in set(window.allowed_gate_ids):
                raise IdentityValidationError(
                    f"Gate {item.gate_id!r} is not permitted under window {item.window_code!r}"
                )

        await session.execute(
            delete(IdentityGatePermission).where(IdentityGatePermission.identity_id == identity.id)
        )
        await session.flush()

        now_utc = datetime.now(UTC)
        new_rows: list[IdentityGatePermission] = []
        for item in permissions:
            row = IdentityGatePermission(
                identity_id=identity.id,
                gate_id=item.gate_id,
                window_code=item.window_code,
                is_allowed=item.is_allowed,
                updated_by_service_no=actor_service_no,
                updated_at=now_utc,
            )
            session.add(row)
            new_rows.append(row)
        await session.flush()

        new_allowed_gates = {item.gate_id for item in permissions if item.is_allowed}
        explicit_revoked = {item.gate_id for item in permissions if not item.is_allowed}
        gates_to_upsert = sorted(new_allowed_gates)
        gates_to_delete = sorted((prev_allowed_gates - new_allowed_gates) | explicit_revoked)

        adms_commands_by_gate: dict[str, list[str]] = {}
        if identity.device_pin is not None:
            cmd_seq = 1
            if identity.status is IdentityStatus.ACTIVE:
                for gate_id in gates_to_upsert:
                    adms_commands_by_gate[gate_id] = [identity.to_adms_userinfo_command(cmd_seq)]
                    cmd_seq += 1
            for gate_id in gates_to_delete:
                adms_commands_by_gate[gate_id] = [identity.to_adms_delete_userinfo_command(cmd_seq)]
                cmd_seq += 1

        return (new_rows, gates_to_upsert, gates_to_delete, adms_commands_by_gate)

    async def _build_detail_response(
        self,
        session: AsyncSession,
        identity: IdentityProfile,
    ) -> IdentityDetailResponse:
        sponsor_stmt = (
            select(IdentitySponsorLink, IdentityProfile)
            .join(IdentityProfile, IdentityProfile.id == IdentitySponsorLink.sponsor_identity_id)
            .where(IdentitySponsorLink.child_identity_id == identity.id)
            .order_by(
                IdentitySponsorLink.is_primary_sponsor.desc(),
                IdentitySponsorLink.linked_at.asc(),
            )
        )
        sponsor_pairs = (await session.execute(sponsor_stmt)).all()

        active_sponsors: list[SponsorSummaryView] = []
        primary_sponsor_service: str | None = None
        primary_sponsor_name: str | None = None
        for link, sponsor_profile in sponsor_pairs:
            if not link.is_active:
                continue
            linked_at = _ensure_aware_utc(link.linked_at) or datetime.now(UTC)
            view = SponsorSummaryView(
                link_id=link.id,
                sponsor_identity_id=sponsor_profile.id,
                sponsor_display_pass_code=sponsor_profile.display_pass_code,
                sponsor_service_or_emp_no=sponsor_profile.service_or_emp_no,
                sponsor_full_name=sponsor_profile.full_name,
                sponsor_rank_or_title=sponsor_profile.rank_or_title,
                sponsor_type=link.sponsor_type,
                relationship_label=link.relationship_label,
                quarter_no=link.quarter_no,
                is_primary_sponsor=link.is_primary_sponsor,
                is_active=link.is_active,
                linked_at=linked_at,
            )
            active_sponsors.append(view)
            if link.is_primary_sponsor or primary_sponsor_name is None:
                primary_sponsor_service = (
                    sponsor_profile.service_or_emp_no or sponsor_profile.display_pass_code
                )
                primary_sponsor_name = sponsor_profile.full_name

        created_stamp = ApproverStampRecord.model_validate(identity.created_approver_stamp)
        renewal_stamp = (
            ApproverStampRecord.model_validate(identity.last_renewal_approver_stamp)
            if identity.last_renewal_approver_stamp is not None
            else None
        )
        approval_lineage = ApprovalLineageSummary(
            created_approval=created_stamp,
            last_renewal_approval=renewal_stamp,
            sponsor_service_no=primary_sponsor_service,
            sponsor_full_name=primary_sponsor_name,
            active_sponsors=active_sponsors,
        )

        gate_rows = (
            (
                await session.execute(
                    select(IdentityGatePermission)
                    .where(IdentityGatePermission.identity_id == identity.id)
                    .order_by(IdentityGatePermission.gate_id.asc())
                )
            )
            .scalars()
            .all()
        )
        gate_views = [
            GatePermissionView(
                id=row.id,
                identity_id=row.identity_id,
                gate_id=row.gate_id,
                window_code=row.window_code,
                is_allowed=row.is_allowed,
                updated_by_service_no=row.updated_by_service_no,
                updated_at=_ensure_aware_utc(row.updated_at) or datetime.now(UTC),
            )
            for row in gate_rows
        ]

        school_rows = (
            (
                await session.execute(
                    select(SchoolStudentGuardianLink)
                    .where(
                        or_(
                            SchoolStudentGuardianLink.student_identity_id == identity.id,
                            SchoolStudentGuardianLink.guardian_identity_id == identity.id,
                        )
                    )
                    .order_by(SchoolStudentGuardianLink.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        school_views = [
            SchoolStudentGuardianView(
                id=row.id,
                student_identity_id=row.student_identity_id,
                guardian_identity_id=row.guardian_identity_id,
                school_name=row.school_name,
                student_class_section=row.student_class_section,
                relation_to_student=row.relation_to_student,
                student_biometric_verification_enabled=row.student_biometric_verification_enabled,
                created_at=_ensure_aware_utc(row.created_at) or datetime.now(UTC),
            )
            for row in school_rows
        ]

        safe_metadata = scrub_value(dict(identity.custom_metadata))
        return IdentityDetailResponse(
            id=identity.id,
            device_pin=identity.device_pin,
            display_pass_code=identity.display_pass_code,
            enrollment_module=identity.enrollment_module,
            category=identity.category,
            status=identity.status,
            service_or_emp_no=identity.service_or_emp_no,
            rank_or_title=identity.rank_or_title,
            full_name=identity.full_name,
            unit_or_org=identity.unit_or_org,
            trade_or_branch=identity.trade_or_branch,
            residency_type=identity.residency_type,
            quarter_or_address=identity.quarter_or_address,
            phone=identity.phone,
            rfid_card_no=identity.rfid_card_no,
            is_govt_employee=identity.is_govt_employee,
            pv_status=identity.pv_status,
            pv_reference_no=identity.pv_reference_no,
            pv_valid_until=identity.pv_valid_until,
            gov_id_verified_offline=identity.gov_id_verified_offline,
            gov_id_type=identity.gov_id_type,
            valid_from=identity.valid_from,
            valid_until=identity.valid_until,
            presence_state=identity.presence_state,
            last_accepted_punch_at=_ensure_aware_utc(identity.last_accepted_punch_at),
            last_gate_id=identity.last_gate_id,
            last_device_serial=identity.last_device_serial,
            enrolled_at_device_serial=identity.enrolled_at_device_serial,
            enrolled_at_device_name=identity.enrolled_at_device_name,
            custom_metadata=safe_metadata if isinstance(safe_metadata, dict) else {},
            approval_lineage=approval_lineage,
            gate_permissions=gate_views,
            school_links=school_views,
            created_at=_ensure_aware_utc(identity.created_at) or datetime.now(UTC),
            updated_at=_ensure_aware_utc(identity.updated_at) or datetime.now(UTC),
        )

    async def _apply_pass_gate_auto_in_if_applicable(
        self,
        session: AsyncSession,
        *,
        identity: IdentityProfile,
        device: DeviceRecord,
        approver_stamp: ApproverStampRecord,
    ) -> None:
        is_pass_section = device.gate_id == "PASS_SECTION" or device.operational_mode in {
            DeviceOperationalMode.PASS_GATE_ENROLL_IN,
            DeviceOperationalMode.ENROLLMENT_DESK,
        }
        if identity.device_pin is None or not is_pass_section:
            return

        approved_utc = approver_stamp.approved_at.astimezone(UTC)
        identity.presence_state = PresenceState.INSIDE
        identity.last_accepted_punch_at = approved_utc
        identity.last_gate_id = device.gate_id
        identity.last_device_serial = device.serial_number

        detail_snapshot = await self._build_detail_response(session, identity)
        await self._tx_logger.record_gate_transaction(
            session,
            event_time=approved_utc,
            device_serial=device.serial_number,
            device_display_name=device.display_name,
            gate_id=device.gate_id,
            device_pin=identity.device_pin,
            verify_method=approver_stamp.verify_method,
            decision=PunchDecision.ACCEPTED_IN,
            resulting_presence=PresenceState.INSIDE,
            identity_id=identity.id,
            service_no_snapshot=identity.display_pass_code,
            full_name_snapshot=identity.full_name,
            category_snapshot=identity.category.value,
            approver_lineage=detail_snapshot.approval_lineage,
        )

    async def enroll_identity(
        self,
        session: AsyncSession,
        *,
        payload: IdentityEnrollRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> IdentityDetailResponse:
        """Enroll an identity across any of the 5 modules with optional Pass Gate auto-IN."""
        resolved = await self._resolve_module_enrollment(session, payload)
        effective_pv_valid_until, validated_meta, policy = await self._enforce_policy_on_enrollment(
            session,
            module=payload.enrollment_module,
            category=payload.category,
            valid_from=payload.valid_from,
            valid_until=payload.valid_until,
            pv_status=resolved.pv_status,
            pv_valid_until=resolved.pv_valid_until,
            custom_metadata=payload.custom_metadata,
            principal=principal,
            check_custom_fields=True,
            for_renewal=False,
        )
        device = await self._resolve_enrollment_device(session, approver_stamp)
        await self._ensure_unique_pass_code(session, resolved.display_pass_code)

        require_student_bio = bool(
            policy is not None
            and policy.school_student_biometric_required
            and resolved.dormant_student
        )
        dormant_flag = resolved.dormant_student and not require_student_bio
        allocated_pin = (
            None if dormant_flag else await self._allocator.allocate_next_device_pin(session)
        )

        now_utc = datetime.now(UTC)
        stamp_dict = scrub_value(approver_stamp.model_dump(mode="json"))
        identity = IdentityProfile(
            device_pin=allocated_pin,
            display_pass_code=resolved.display_pass_code,
            enrollment_module=payload.enrollment_module,
            category=payload.category,
            status=IdentityStatus.ACTIVE,
            service_or_emp_no=resolved.service_or_emp_no,
            rank_or_title=payload.rank_or_title,
            full_name=payload.full_name,
            unit_or_org=payload.unit_or_org,
            trade_or_branch=payload.trade_or_branch,
            residency_type=payload.residency_type,
            quarter_or_address=payload.quarter_or_address,
            phone=payload.phone,
            rfid_card_no=payload.rfid_card_no,
            is_govt_employee=resolved.is_govt_employee,
            pv_status=resolved.pv_status,
            pv_reference_no=resolved.pv_reference_no,
            pv_valid_until=effective_pv_valid_until,
            gov_id_verified_offline=payload.gov_id_verified_offline,
            gov_id_type=payload.gov_id_type,
            valid_from=payload.valid_from,
            valid_until=payload.valid_until,
            presence_state=PresenceState.OUTSIDE,
            created_approver_stamp=stamp_dict,
            enrolled_at_device_serial=device.serial_number,
            enrolled_at_device_name=device.display_name,
            custom_metadata=scrub_value(validated_meta),
            created_at=now_utc,
            updated_at=now_utc,
        )
        session.add(identity)
        await session.flush()

        for draft in resolved.sponsor_drafts:
            session.add(
                IdentitySponsorLink(
                    child_identity_id=identity.id,
                    sponsor_identity_id=draft.sponsor.id,
                    sponsor_type=draft.sponsor_type,
                    relationship_label=draft.relationship_label,
                    quarter_no=draft.quarter_no,
                    is_primary_sponsor=draft.is_primary_sponsor,
                    is_active=True,
                    linked_at=now_utc,
                )
            )

        if resolved.school_link_target is not None:
            student_profile, school_name, class_section, relation = resolved.school_link_target
            session.add(
                SchoolStudentGuardianLink(
                    student_identity_id=student_profile.id,
                    guardian_identity_id=identity.id,
                    school_name=school_name,
                    student_class_section=class_section,
                    relation_to_student=relation,
                    student_biometric_verification_enabled=(student_profile.device_pin is not None),
                    created_at=now_utc,
                )
            )
        await session.flush()

        effective_gate_permissions: list[GatePermissionInput] = list(payload.gate_permissions)
        if not effective_gate_permissions:
            if require_student_bio:
                effective_gate_permissions = [
                    GatePermissionInput(gate_id="G4_KV_SCHOOL", window_code=None, is_allowed=True)
                ]
            elif (
                payload.category is StationCategory.EX_SERVICEMAN
                and policy is not None
                and policy.veteran_fast_track_enabled
                and policy.veteran_fast_track_gates
            ):
                effective_gate_permissions = [
                    GatePermissionInput(gate_id=gate_id, window_code=None, is_allowed=True)
                    for gate_id in policy.veteran_fast_track_gates
                    if gate_id not in {"PASS_SECTION", "G1_PASS"}
                ]

        if effective_gate_permissions:
            await self._validate_and_apply_gate_permissions(
                session,
                identity=identity,
                permissions=effective_gate_permissions,
                actor_service_no=principal.service_no,
            )

        await self._apply_pass_gate_auto_in_if_applicable(
            session,
            identity=identity,
            device=device,
            approver_stamp=approver_stamp,
        )

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="IDENTITY_ENROLLED",
            target_type="identities",
            target_id=identity.display_pass_code,
            after_state=_identity_snapshot(identity),
            approver_stamp=approver_stamp,
        )
        await session.commit()
        return await self._build_detail_response(session, identity)

    async def enroll_school_batch(
        self,
        session: AsyncSession,
        *,
        payload: SchoolEnrollRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> SchoolEnrollResponse:
        """Enroll a dormant school student paired with 1+ biometric parent/guardian passes."""
        _, validated_meta, policy = await self._enforce_policy_on_enrollment(
            session,
            module=EnrollmentModule.SCHOOL_AND_VETERAN,
            category=StationCategory.SCHOOL_GUARDIAN_STUDENT,
            valid_from=payload.valid_from,
            valid_until=payload.valid_until,
            pv_status=PoliceVerificationStatus.NOT_REQUIRED,
            pv_valid_until=None,
            custom_metadata=payload.custom_metadata,
            principal=principal,
            check_custom_fields=True,
            for_renewal=False,
        )
        device = await self._resolve_enrollment_device(session, approver_stamp)
        school_code = payload.school_code or payload.school_name
        student_code = self._allocator.build_school_student_pass_code(
            school_code,
            payload.student_roll,
        )
        await self._ensure_unique_pass_code(session, student_code)

        student_bio_enabled = payload.student_biometric_verification_enabled or bool(
            policy is not None and policy.school_student_biometric_required
        )
        student_pin = (
            await self._allocator.allocate_next_device_pin(session) if student_bio_enabled else None
        )
        now_utc = datetime.now(UTC)
        stamp_dict = scrub_value(approver_stamp.model_dump(mode="json"))

        student = IdentityProfile(
            device_pin=student_pin,
            display_pass_code=student_code,
            enrollment_module=EnrollmentModule.SCHOOL_AND_VETERAN,
            category=StationCategory.SCHOOL_GUARDIAN_STUDENT,
            status=IdentityStatus.ACTIVE,
            service_or_emp_no=payload.student_roll.upper(),
            full_name=payload.student_full_name,
            unit_or_org=payload.school_name,
            trade_or_branch=payload.student_class_section,
            residency_type=payload.residency_type,
            quarter_or_address=payload.quarter_or_address,
            valid_from=payload.valid_from,
            valid_until=payload.valid_until,
            presence_state=PresenceState.OUTSIDE,
            created_approver_stamp=stamp_dict,
            enrolled_at_device_serial=device.serial_number,
            enrolled_at_device_name=device.display_name,
            custom_metadata={
                **scrub_value(validated_meta),
                "school_role": "STUDENT",
                "school_name": payload.school_name,
                "class_section": payload.student_class_section,
            },
            created_at=now_utc,
            updated_at=now_utc,
        )
        session.add(student)
        await session.flush()

        if student_bio_enabled:
            await self._validate_and_apply_gate_permissions(
                session,
                identity=student,
                permissions=[
                    GatePermissionInput(gate_id="G4_KV_SCHOOL", window_code=None, is_allowed=True)
                ],
                actor_service_no=principal.service_no,
            )

        await self._apply_pass_gate_auto_in_if_applicable(
            session,
            identity=student,
            device=device,
            approver_stamp=approver_stamp,
        )

        guardians: list[IdentityProfile] = []
        max_school_days = (
            policy.max_validity_days_by_category.get(StationCategory.SCHOOL_GUARDIAN_STUDENT.value)
            if policy is not None
            else None
        )
        for g_input in payload.guardians:
            g_from = g_input.valid_from or payload.valid_from
            g_until = g_input.valid_until or payload.valid_until
            if max_school_days is not None and (g_until - g_from).days > max_school_days:
                raise IdentityValidationError(
                    f"Guardian validity span exceeds policy max limit of {max_school_days} days"
                )
            guardian_code = await self._allocator.allocate_child_pass_code(
                session,
                parent_code=student.display_pass_code,
                suffix_letter="P",
            )
            guardian_pin = await self._allocator.allocate_next_device_pin(session)
            guardian = IdentityProfile(
                device_pin=guardian_pin,
                display_pass_code=guardian_code,
                enrollment_module=EnrollmentModule.SCHOOL_AND_VETERAN,
                category=StationCategory.SCHOOL_GUARDIAN_STUDENT,
                status=IdentityStatus.ACTIVE,
                full_name=g_input.full_name,
                unit_or_org=payload.school_name,
                trade_or_branch=g_input.relation_to_student,
                residency_type=g_input.residency_type,
                quarter_or_address=g_input.quarter_or_address,
                phone=g_input.phone,
                rfid_card_no=g_input.rfid_card_no,
                gov_id_verified_offline=g_input.gov_id_verified_offline,
                gov_id_type=g_input.gov_id_type,
                valid_from=g_from,
                valid_until=g_until,
                presence_state=PresenceState.OUTSIDE,
                created_approver_stamp=stamp_dict,
                enrolled_at_device_serial=device.serial_number,
                enrolled_at_device_name=device.display_name,
                custom_metadata={
                    "school_role": "GUARDIAN",
                    "school_name": payload.school_name,
                    "student_pass_code": student.display_pass_code,
                },
                created_at=now_utc,
                updated_at=now_utc,
            )
            session.add(guardian)
            await session.flush()

            session.add(
                SchoolStudentGuardianLink(
                    student_identity_id=student.id,
                    guardian_identity_id=guardian.id,
                    school_name=payload.school_name,
                    student_class_section=payload.student_class_section,
                    relation_to_student=g_input.relation_to_student,
                    student_biometric_verification_enabled=student_bio_enabled,
                    created_at=now_utc,
                )
            )
            await session.flush()

            perms = g_input.gate_permissions or [
                GatePermissionInput(gate_id="G4_KV_SCHOOL", window_code=None, is_allowed=True)
            ]
            await self._validate_and_apply_gate_permissions(
                session,
                identity=guardian,
                permissions=perms,
                actor_service_no=principal.service_no,
            )
            await self._apply_pass_gate_auto_in_if_applicable(
                session,
                identity=guardian,
                device=device,
                approver_stamp=approver_stamp,
            )
            guardians.append(guardian)

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="SCHOOL_BATCH_ENROLLED",
            target_type="identities",
            target_id=student.display_pass_code,
            after_state={
                "student": _identity_snapshot(student),
                "guardian_codes": [g.display_pass_code for g in guardians],
            },
            approver_stamp=approver_stamp,
        )
        await session.commit()

        student_detail = await self._build_detail_response(session, student)
        guardian_details = [await self._build_detail_response(session, g) for g in guardians]
        return SchoolEnrollResponse(student=student_detail, guardians=guardian_details)

    async def activate_student_biometrics(
        self,
        session: AsyncSession,
        *,
        student_id: UUID,
        payload: ActivateStudentBiometricsRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> IdentityDetailResponse:
        """Allocate a device_pin and activate biometric verification for a dormant student."""
        if self._policy_service is not None:
            await self._policy_service.assert_role_capability(
                session,
                actor=principal,
                capability_key=RoleCapabilityKey.ENROLL_CONTRACTOR_AND_SCHOOL,
            )
        student = await self._get_identity_or_404(session, student_id)
        if student.category is not StationCategory.SCHOOL_GUARDIAN_STUDENT:
            raise IdentityValidationError(
                "Target identity is not in category SCHOOL_GUARDIAN_STUDENT"
            )
        links = list(
            (
                await session.execute(
                    select(SchoolStudentGuardianLink).where(
                        SchoolStudentGuardianLink.student_identity_id == student.id
                    )
                )
            )
            .scalars()
            .all()
        )
        if not links and student.custom_metadata.get("school_role") != "STUDENT":
            raise IdentityValidationError("Target identity is not a registered student record")
        if student.device_pin is not None:
            raise IdentityConflictError(
                f"Student {student.display_pass_code} already has allocated device_pin "
                f"{student.device_pin}"
            )

        before_state = _identity_snapshot(student)
        student.device_pin = await self._allocator.allocate_next_device_pin(session)
        student.updated_at = datetime.now(UTC)
        for link in links:
            link.student_biometric_verification_enabled = True

        if payload.gate_permissions:
            await self._validate_and_apply_gate_permissions(
                session,
                identity=student,
                permissions=payload.gate_permissions,
                actor_service_no=principal.service_no,
            )
        else:
            existing_perms = (
                await session.execute(
                    select(IdentityGatePermission.id)
                    .where(IdentityGatePermission.identity_id == student.id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if existing_perms is None:
                await self._validate_and_apply_gate_permissions(
                    session,
                    identity=student,
                    permissions=[
                        GatePermissionInput(
                            gate_id="G4_KV_SCHOOL",
                            window_code=None,
                            is_allowed=True,
                        )
                    ],
                    actor_service_no=principal.service_no,
                )

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="STUDENT_BIOMETRICS_ACTIVATED",
            target_type="identities",
            target_id=student.display_pass_code,
            before_state=before_state,
            after_state=_identity_snapshot(student),
            approver_stamp=approver_stamp,
        )
        await session.commit()
        return await self._build_detail_response(session, student)

    async def renew_identity(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
        payload: IdentityRenewRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> IdentityDetailResponse:
        """Extend pass validity while preserving created_approver_stamp forever."""
        identity = await self._get_identity_or_404(session, identity_id)
        today_ist = datetime.now(_IST_TZ).date()
        anchor_date = max(identity.valid_from, today_ist)
        if payload.valid_until < identity.valid_from:
            raise IdentityValidationError("valid_until must be on or after valid_from")
        if (payload.valid_until - anchor_date).days > _MAX_RENEWAL_SPAN_DAYS:
            raise IdentityValidationError(
                f"Renewal valid_until cannot exceed {_MAX_RENEWAL_SPAN_DAYS} days (5 years)"
            )

        effective_pv_status = payload.pv_status or identity.pv_status
        requested_pv_until = (
            payload.pv_valid_until
            if payload.pv_valid_until is not None
            else (
                None
                if payload.pv_status is PoliceVerificationStatus.PROVISIONAL_ONLINE
                else identity.pv_valid_until
            )
        )
        effective_pv_valid_until, _, _ = await self._enforce_policy_on_enrollment(
            session,
            module=identity.enrollment_module,
            category=identity.category,
            valid_from=identity.valid_from,
            valid_until=payload.valid_until,
            pv_status=effective_pv_status,
            pv_valid_until=requested_pv_until,
            custom_metadata=None,
            principal=principal,
            check_custom_fields=False,
            for_renewal=True,
        )

        before_state = _identity_snapshot(identity)
        identity.valid_until = payload.valid_until
        if identity.status in {
            IdentityStatus.EXPIRED,
            IdentityStatus.SOFT_DELETED,
            IdentityStatus.PENDING_APPROVAL,
        }:
            identity.status = IdentityStatus.ACTIVE
        if payload.pv_status is not None:
            identity.pv_status = payload.pv_status
        if payload.pv_reference_no is not None:
            identity.pv_reference_no = payload.pv_reference_no
        if (
            payload.pv_valid_until is not None
            or payload.pv_status is PoliceVerificationStatus.PROVISIONAL_ONLINE
        ):
            identity.pv_valid_until = effective_pv_valid_until

        identity.last_renewal_approver_stamp = scrub_value(approver_stamp.model_dump(mode="json"))
        now_utc = datetime.now(UTC)
        identity.updated_at = now_utc
        if identity.status is IdentityStatus.ACTIVE and identity.valid_until >= today_ist:
            await reinstate_owner_vehicles_in_session(
                session,
                owner_identity_id=identity.id,
                today_ist=today_ist,
                now_utc=now_utc,
            )

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="IDENTITY_RENEWED",
            target_type="identities",
            target_id=identity.display_pass_code,
            before_state=before_state,
            after_state=_identity_snapshot(identity),
            approver_stamp=approver_stamp,
        )
        await session.commit()
        return await self._build_detail_response(session, identity)

    async def add_servant_sponsor(
        self,
        session: AsyncSession,
        *,
        servant_id: UUID,
        payload: AddSponsorRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> IdentityDetailResponse:
        """Link an additional active quarter sponsor to an existing domestic servant."""
        if self._policy_service is not None:
            await self._policy_service.assert_role_capability(
                session,
                actor=principal,
                capability_key=RoleCapabilityKey.ENROLL_DEPENDENT_AND_DOMESTIC,
            )
        servant = await self._get_identity_or_404(session, servant_id)
        if servant.category is not StationCategory.DOMESTIC_SERVANT:
            raise IdentityValidationError(
                "Additional employers can only be linked to DOMESTIC_SERVANT identities"
            )
        if servant.status not in {IdentityStatus.ACTIVE, IdentityStatus.PENDING_APPROVAL}:
            raise IdentityValidationError(
                f"Cannot link sponsor to servant with status {servant.status.value}"
            )
        if servant.id == payload.sponsor_identity_id:
            raise IdentityValidationError("Identity cannot sponsor itself")

        sponsors = await self._resolve_active_sponsors(session, [payload.sponsor_identity_id])
        sponsor = sponsors[payload.sponsor_identity_id]

        existing_link = (
            await session.execute(
                select(IdentitySponsorLink)
                .where(
                    IdentitySponsorLink.child_identity_id == servant.id,
                    IdentitySponsorLink.sponsor_identity_id == sponsor.id,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing_link is not None:
            raise IdentityConflictError(
                f"Servant {servant.display_pass_code} is already linked to sponsor "
                f"{sponsor.display_pass_code}"
            )

        if payload.is_primary_sponsor:
            prior_links = (
                (
                    await session.execute(
                        select(IdentitySponsorLink).where(
                            IdentitySponsorLink.child_identity_id == servant.id,
                            IdentitySponsorLink.is_primary_sponsor.is_(True),
                        )
                    )
                )
                .scalars()
                .all()
            )
            for prior in prior_links:
                prior.is_primary_sponsor = False

        now_utc = datetime.now(UTC)
        session.add(
            IdentitySponsorLink(
                child_identity_id=servant.id,
                sponsor_identity_id=sponsor.id,
                sponsor_type=payload.sponsor_type,
                relationship_label=payload.relationship_label,
                quarter_no=payload.quarter_no,
                is_primary_sponsor=payload.is_primary_sponsor,
                is_active=True,
                linked_at=now_utc,
            )
        )
        servant.updated_at = now_utc

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="SERVANT_SPONSOR_LINKED",
            target_type="identities",
            target_id=servant.display_pass_code,
            after_state={
                "servant_pass_code": servant.display_pass_code,
                "device_pin": servant.device_pin,
                "sponsor_pass_code": sponsor.display_pass_code,
                "quarter_no": payload.quarter_no,
            },
            approver_stamp=approver_stamp,
        )
        await session.commit()
        return await self._build_detail_response(session, servant)

    async def update_gate_permissions(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
        payload: GatePermissionsUpdateRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> GatePermissionsSyncPlanResponse:
        """Replace server-controlled Gate x Time-Window rules and return ADMS sync plan."""
        identity = await self._get_identity_or_404(session, identity_id)
        prev_rows = (
            (
                await session.execute(
                    select(IdentityGatePermission)
                    .where(IdentityGatePermission.identity_id == identity.id)
                    .order_by(IdentityGatePermission.gate_id.asc())
                )
            )
            .scalars()
            .all()
        )
        before_state = {
            "permissions": [
                {
                    "gate_id": row.gate_id,
                    "window_code": row.window_code,
                    "is_allowed": row.is_allowed,
                }
                for row in prev_rows
            ]
        }

        (
            new_rows,
            gates_to_upsert,
            gates_to_delete,
            adms_commands_by_gate,
        ) = await self._validate_and_apply_gate_permissions(
            session,
            identity=identity,
            permissions=payload.permissions,
            actor_service_no=principal.service_no,
        )
        identity.updated_at = datetime.now(UTC)

        after_state = {
            "permissions": [
                {
                    "gate_id": row.gate_id,
                    "window_code": row.window_code,
                    "is_allowed": row.is_allowed,
                }
                for row in new_rows
            ],
            "gates_to_upsert_userinfo": gates_to_upsert,
            "gates_to_delete_userinfo": gates_to_delete,
        }
        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="IDENTITY_GATE_PERMISSIONS_UPDATED",
            target_type="identities",
            target_id=identity.display_pass_code,
            before_state=before_state,
            after_state=after_state,
            approver_stamp=approver_stamp,
        )
        await session.commit()

        perm_views = [
            GatePermissionView(
                id=row.id,
                identity_id=row.identity_id,
                gate_id=row.gate_id,
                window_code=row.window_code,
                is_allowed=row.is_allowed,
                updated_by_service_no=row.updated_by_service_no,
                updated_at=_ensure_aware_utc(row.updated_at) or datetime.now(UTC),
            )
            for row in sorted(new_rows, key=lambda item: item.gate_id)
        ]
        return GatePermissionsSyncPlanResponse(
            identity_id=identity.id,
            device_pin=identity.device_pin,
            display_pass_code=identity.display_pass_code,
            gate_permissions=perm_views,
            gates_to_upsert_userinfo=gates_to_upsert,
            gates_to_delete_userinfo=gates_to_delete,
            adms_commands_by_gate=adms_commands_by_gate,
        )

    async def get_identity(
        self,
        session: AsyncSession,
        identity_id: UUID,
    ) -> IdentityDetailResponse:
        """Retrieve a single identity with permanent ApprovalLineage and gate permissions."""
        identity = await self._get_identity_or_404(session, identity_id)
        return await self._build_detail_response(session, identity)

    async def search_identities(
        self,
        session: AsyncSession,
        *,
        display_pass_code: str | None = None,
        service_or_emp_no: str | None = None,
        full_name: str | None = None,
        unit_or_org: str | None = None,
        category: StationCategory | None = None,
        status: IdentityStatus | None = None,
        presence_state: PresenceState | None = None,
        enrollment_module: EnrollmentModule | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[IdentityDetailResponse]:
        """Search enrolled identities by pass code, service no, name, unit, category, or state."""
        stmt = select(IdentityProfile)
        if display_pass_code is not None and display_pass_code.strip():
            stmt = stmt.where(
                func.upper(IdentityProfile.display_pass_code) == display_pass_code.strip().upper()
            )
        if service_or_emp_no is not None and service_or_emp_no.strip():
            stmt = stmt.where(
                func.upper(IdentityProfile.service_or_emp_no) == service_or_emp_no.strip().upper()
            )
        if full_name is not None and full_name.strip():
            stmt = stmt.where(IdentityProfile.full_name.ilike(f"%{full_name.strip()}%"))
        if unit_or_org is not None and unit_or_org.strip():
            stmt = stmt.where(IdentityProfile.unit_or_org.ilike(f"%{unit_or_org.strip()}%"))
        if category is not None:
            stmt = stmt.where(IdentityProfile.category == category)
        if status is not None:
            stmt = stmt.where(IdentityProfile.status == status)
        if presence_state is not None:
            stmt = stmt.where(IdentityProfile.presence_state == presence_state)
        if enrollment_module is not None:
            stmt = stmt.where(IdentityProfile.enrollment_module == enrollment_module)

        stmt = (
            stmt.order_by(IdentityProfile.created_at.desc(), IdentityProfile.display_pass_code)
            .limit(limit)
            .offset(offset)
        )
        rows = (await session.execute(stmt)).scalars().all()
        return [await self._build_detail_response(session, row) for row in rows]

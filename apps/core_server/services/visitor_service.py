"""Visitor pass lifecycle, serialized 001-200 RFID pool, and Breathalyzer engine."""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.logging_guard import REDACTED_MARKER, scrub_value
from core_server.models.identity import IdentityGatePermission, IdentityProfile
from core_server.models.visitor_rfid import (
    BreathalyzerCheck,
    RfidCardInventory,
    VisitorPass,
)
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.security.crypto_vault import CryptoVault
from core_server.services.adms_sync_orchestrator import AdmsSyncOrchestrator
from core_server.services.audit_service import AuditService
from core_server.services.biometric_vault_service import summarize_visitor_biometrics
from core_server.services.dual_id_allocator import DualIdAllocator
from core_server.services.form_template_service import (
    FormTemplateService,
    FormTemplateValidationError,
)
from core_server.services.offline_qr_parser import OfflineQrParseError, parse_offline_visitor_qr
from core_server.services.policy_governance_service import PolicyGovernanceService
from core_server.services.transaction_logger import TransactionLogger
from core_server.services.vehicle_service import cascade_owner_vehicles_in_session
from shared_contracts.enums import (
    BreathalyzerResult,
    EdgeSyncAction,
    FormTargetScope,
    IdentityStatus,
    PresenceState,
    PunchDecision,
    RfidCardColorBatch,
    RfidCardStatus,
    RoleCapabilityKey,
    SecurityZone,
    StationCategory,
    StatusTransitionReason,
    VerificationMethod,
    VisitorPassStatus,
)
from shared_contracts.schemas import (
    ApprovalLineageSummary,
    ApproverStampRecord,
    BreathalyzerCheckCreateRequest,
    BreathalyzerCheckLogItem,
    BreathalyzerCheckResponse,
    BreathalyzerGateSummary,
    BreathalyzerRegisterResponse,
    BreathalyzerRemarksUpdateRequest,
    EdgeDeviceSyncDirective,
    RfidCardResponse,
    RfidCardStatusUpdateRequest,
    RfidDailyResetResponse,
    RfidPoolSeedResponse,
    VisitorPassCheckoutRequest,
    VisitorPassCreateRequest,
    VisitorPassResponse,
    VisitorPrintableSummary,
    parse_time_24h_to_time,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_TOTAL_STATION_RFID_CARDS = 200
_ZONE_RANK: dict[SecurityZone, int] = {
    SecurityZone.DOMESTIC_GREEN: 1,
    SecurityZone.SCHOOL_AMBER: 2,
    SecurityZone.TECHNICAL_RED: 3,
}


class VisitorNotFoundError(LookupError):
    """Raised when a visitor pass, RFID card, host, escort, or BA subject does not exist."""


class VisitorConflictError(ValueError):
    """Raised when an RFID card is unavailable or pass/host/escort state conflicts."""


class VisitorValidationError(ValueError):
    """Raised when zone escort, RFID zone match, or pass validity rules are violated."""


def _ensure_aware_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_IST_TZ).astimezone(UTC)
    return dt.astimezone(UTC)


def _ensure_aware_utc_opt(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return _ensure_aware_utc(dt)


def _rfid_batch_and_zone_for_number(card_number: int) -> tuple[RfidCardColorBatch, SecurityZone]:
    if 1 <= card_number <= 120:
        return (RfidCardColorBatch.PINK_DOMESTIC, SecurityZone.DOMESTIC_GREEN)
    if 121 <= card_number <= 160:
        return (RfidCardColorBatch.AMBER_SCHOOL, SecurityZone.SCHOOL_AMBER)
    return (RfidCardColorBatch.RED_TECHNICAL, SecurityZone.TECHNICAL_RED)


def _card_covers_zone(card: RfidCardInventory, assigned_zone: SecurityZone) -> bool:
    if card.color_batch is RfidCardColorBatch.BLUE_SPECIAL:
        return True
    return _ZONE_RANK[card.allowed_zone] >= _ZONE_RANK[assigned_zone]


def _visitor_audit_snapshot(visitor_pass: VisitorPass) -> dict[str, Any]:
    return {
        "pass_number": visitor_pass.pass_number,
        "visitor_full_name": visitor_pass.visitor_full_name,
        "id_verification_source": visitor_pass.id_verification_source,
        "id_redaction_status": visitor_pass.id_redaction_status,
        "assigned_zone": visitor_pass.assigned_zone.value,
        "granular_subzones": list(visitor_pass.granular_subzones),
        "host_identity_id": str(visitor_pass.host_identity_id),
        "escort_identity_id": (
            str(visitor_pass.escort_identity_id)
            if visitor_pass.escort_identity_id is not None
            else None
        ),
        "rfid_card_number": visitor_pass.rfid_card_number,
        "status": visitor_pass.status.value,
    }


async def unlink_expired_visitor_rfid_cards_in_session(
    session: AsyncSession,
    *,
    as_of_time: datetime | None = None,
    audit_service: AuditService | None = None,
    actor: OperatorPrincipal | None = None,
    adms_orchestrator: AdmsSyncOrchestrator | None = None,
    commit: bool = False,
) -> RfidDailyResetResponse:
    """Return expired or completed visitor RFID cards to AVAILABLE while keeping pass history."""
    now_utc = _ensure_aware_utc(as_of_time) if as_of_time is not None else datetime.now(UTC)
    expired_closed = 0
    expired_pins: list[int] = []
    active_expired_rows = (
        (
            await session.execute(
                select(VisitorPass).where(
                    VisitorPass.status.in_(
                        [VisitorPassStatus.CHECKED_IN_ACTIVE, VisitorPassStatus.OVERSTAY_ALERT]
                    ),
                    VisitorPass.valid_until <= now_utc,
                )
            )
        )
        .scalars()
        .all()
    )
    for vp in active_expired_rows:
        vp.status = VisitorPassStatus.EXPIRED
        vp.updated_at = now_utc
        expired_closed += 1
        if vp.device_pin is not None:
            expired_pins.append(vp.device_pin)

    if adms_orchestrator is not None:
        for exp_pin in expired_pins:
            await adms_orchestrator.enqueue_delete_visitor_pin(
                session,
                device_pin=exp_pin,
                now_utc=now_utc,
            )

    issued_cards = (
        (
            await session.execute(
                select(RfidCardInventory).where(
                    RfidCardInventory.status == RfidCardStatus.ISSUED,
                )
            )
        )
        .scalars()
        .all()
    )
    linked_ids = [c.current_visitor_pass_id for c in issued_cards if c.current_visitor_pass_id]
    linked_passes: dict[UUID, VisitorPass] = {}
    if linked_ids:
        p_rows = (
            (await session.execute(select(VisitorPass).where(VisitorPass.id.in_(linked_ids))))
            .scalars()
            .all()
        )
        linked_passes = {p.id: p for p in p_rows}

    released_nums: list[int] = []
    for card in issued_cards:
        linked = (
            linked_passes.get(card.current_visitor_pass_id)
            if card.current_visitor_pass_id
            else None
        )
        should_release = (
            linked is None
            or linked.status
            not in {VisitorPassStatus.CHECKED_IN_ACTIVE, VisitorPassStatus.OVERSTAY_ALERT}
            or _ensure_aware_utc(linked.valid_until) <= now_utc
        )
        if should_release:
            card.status = RfidCardStatus.AVAILABLE
            card.current_visitor_pass_id = None
            card.updated_at = now_utc
            released_nums.append(card.card_number)

    if (released_nums or expired_closed) and actor is not None and audit_service is not None:
        await audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="VISITOR_RFID_DAILY_UNLINK",
            target_type="rfid_card_inventory",
            target_id="POOL-001-200",
            after_state={
                "released_count": len(released_nums),
                "released_card_numbers": released_nums,
                "expired_passes_closed": expired_closed,
            },
        )
    if commit and (released_nums or expired_closed):
        await session.commit()
    elif released_nums or expired_closed:
        await session.flush()

    return RfidDailyResetResponse(
        released_count=len(released_nums),
        released_card_numbers=sorted(released_nums),
        expired_passes_closed=expired_closed,
        as_of_utc=now_utc,
    )


class VisitorService:
    """Manages visitor passes, 001-200 color-coded RFID cards, and gate Breathalyzer checks."""

    def __init__(
        self,
        *,
        vault: CryptoVault,
        audit_service: AuditService,
        tx_logger: TransactionLogger,
        policy_service: PolicyGovernanceService | None = None,
        form_service: FormTemplateService | None = None,
        dual_id_allocator: DualIdAllocator | None = None,
        adms_orchestrator: AdmsSyncOrchestrator | None = None,
    ) -> None:
        self._vault = vault
        self._audit_service = audit_service
        self._tx_logger = tx_logger
        self._policy_service = policy_service
        self._form_service = form_service
        self._dual_id_allocator = dual_id_allocator or DualIdAllocator()
        self._adms_orchestrator = adms_orchestrator

    async def _get_identity_or_404(
        self,
        session: AsyncSession,
        identity_id: UUID,
        label: str,
    ) -> IdentityProfile:
        stmt = select(IdentityProfile).where(IdentityProfile.id == identity_id).limit(1)
        profile = (await session.execute(stmt)).scalar_one_or_none()
        if profile is None:
            raise VisitorNotFoundError(f"{label} identity {identity_id} not found")
        return profile

    def _assert_identity_active(
        self,
        profile: IdentityProfile,
        *,
        label: str,
        today_ist: datetime,
    ) -> None:
        if profile.status is not IdentityStatus.ACTIVE:
            raise VisitorConflictError(
                f"{label} {profile.display_pass_code} is {profile.status.value}, not ACTIVE"
            )
        if profile.category is StationCategory.SERVICE_VISITOR:
            raise VisitorConflictError(
                f"{label} {profile.display_pass_code} is a temporary visitor and cannot host "
                "or escort station passes"
            )
        if profile.valid_until < today_ist.date():
            raise VisitorConflictError(
                f"{label} {profile.display_pass_code} expired on {profile.valid_until.isoformat()}"
            )

    async def _allocate_pass_number(
        self,
        session: AsyncSession,
        now_ist: datetime,
    ) -> str:
        prefix = f"VIS-{now_ist:%Y%m%d}-"
        stmt = select(VisitorPass.pass_number).where(VisitorPass.pass_number.like(f"{prefix}%"))
        existing_numbers = (await session.execute(stmt)).scalars().all()
        max_seq = 0
        for code in existing_numbers:
            suffix = code.removeprefix(prefix)
            if suffix.isdigit():
                max_seq = max(max_seq, int(suffix))
        return f"{prefix}{max_seq + 1:04d}"

    async def _build_delete_directives_for_identity(
        self,
        session: AsyncSession,
        identity: IdentityProfile,
    ) -> list[EdgeDeviceSyncDirective]:
        if identity.device_pin is None:
            return []
        stmt = (
            select(IdentityGatePermission)
            .where(
                IdentityGatePermission.identity_id == identity.id,
                IdentityGatePermission.is_allowed.is_(True),
            )
            .order_by(IdentityGatePermission.gate_id.asc())
        )
        perms = (await session.execute(stmt)).scalars().all()
        return [
            EdgeDeviceSyncDirective(
                identity_id=identity.id,
                display_pass_code=identity.display_pass_code,
                device_pin=identity.device_pin,
                gate_id=perm.gate_id,
                action=EdgeSyncAction.DELETE_USERINFO,
                adms_command_preview=identity.to_adms_delete_userinfo_command(1),
            )
            for perm in perms
        ]

    async def _build_visitor_response(
        self,
        session: AsyncSession,
        visitor_pass: VisitorPass,
        *,
        host: IdentityProfile | None = None,
        escort: IdentityProfile | None = None,
        card: RfidCardInventory | None = None,
    ) -> VisitorPassResponse:
        resolved_host = host or await self._get_identity_or_404(
            session,
            visitor_pass.host_identity_id,
            "Host",
        )
        resolved_escort = escort
        if resolved_escort is None and visitor_pass.escort_identity_id is not None:
            resolved_escort = await self._get_identity_or_404(
                session,
                visitor_pass.escort_identity_id,
                "Escort",
            )
        resolved_card = card
        if resolved_card is None and visitor_pass.rfid_card_number is not None:
            resolved_card = (
                await session.execute(
                    select(RfidCardInventory)
                    .where(RfidCardInventory.card_number == visitor_pass.rfid_card_number)
                    .limit(1)
                )
            ).scalar_one_or_none()

        created_stamp = ApproverStampRecord.model_validate(visitor_pass.created_approver_stamp)
        approval_lineage = ApprovalLineageSummary(
            created_approval=created_stamp,
            last_renewal_approval=None,
            sponsor_service_no=resolved_host.service_or_emp_no or resolved_host.display_pass_code,
            sponsor_full_name=resolved_host.full_name,
            active_sponsors=[],
        )

        valid_from_utc = _ensure_aware_utc(visitor_pass.valid_from)
        valid_until_utc = _ensure_aware_utc(visitor_pass.valid_until)
        now_utc = datetime.now(UTC)
        face_enrolled, finger_enrolled, _ = summarize_visitor_biometrics(self._vault, visitor_pass)
        is_still_not_out = (
            visitor_pass.checked_out_at is None
            and visitor_pass.status
            not in {VisitorPassStatus.CHECKED_OUT_CLOSED, VisitorPassStatus.REVOKED}
            and (
                valid_until_utc < now_utc
                or visitor_pass.status
                in {VisitorPassStatus.EXPIRED, VisitorPassStatus.OVERSTAY_ALERT}
            )
        )
        host_summary = (
            f"{resolved_host.rank_or_title + ' ' if resolved_host.rank_or_title else ''}"
            f"{resolved_host.full_name} ({resolved_host.display_pass_code})"
        )
        escort_summary = (
            f"{resolved_escort.rank_or_title + ' ' if resolved_escort.rank_or_title else ''}"
            f"{resolved_escort.full_name} ({resolved_escort.display_pass_code})"
            if resolved_escort is not None
            else None
        )
        card_label = resolved_card.card_label if resolved_card is not None else None
        printable_summary = VisitorPrintableSummary(
            pass_number=visitor_pass.pass_number,
            visitor_full_name=visitor_pass.visitor_full_name,
            visitor_gender=visitor_pass.visitor_gender,
            visit_kind=visitor_pass.visit_kind,
            place_of_visit=visitor_pass.place_of_visit,
            has_visitor_photo=(visitor_pass.visitor_photo_encrypted is not None),
            device_pin=visitor_pass.device_pin,
            biometric_verified_in=bool(visitor_pass.biometric_verified_in),
            biometric_face_enrolled=face_enrolled,
            biometric_finger_enrolled=finger_enrolled,
            assigned_zone=visitor_pass.assigned_zone,
            granular_subzones=list(visitor_pass.granular_subzones),
            host_summary=host_summary,
            escort_summary=escort_summary,
            rfid_card_label=card_label,
            valid_from_ist=valid_from_utc.astimezone(_IST_TZ).isoformat(),
            valid_until_ist=valid_until_utc.astimezone(_IST_TZ).isoformat(),
            id_redaction_status=visitor_pass.id_redaction_status,
            approved_by=(
                f"{created_stamp.approver_rank} {created_stamp.approver_full_name} "
                f"({created_stamp.approver_service_no})"
            ),
        )

        return VisitorPassResponse(
            id=visitor_pass.id,
            pass_number=visitor_pass.pass_number,
            visitor_full_name=visitor_pass.visitor_full_name,
            visitor_phone=visitor_pass.visitor_phone,
            locality_summary=visitor_pass.locality_summary,
            visitor_gender=visitor_pass.visitor_gender,
            permanent_address=visitor_pass.permanent_address,
            id_card_number_masked=visitor_pass.id_card_number_masked,
            visit_kind=visitor_pass.visit_kind,
            place_of_visit=visitor_pass.place_of_visit,
            rc_dl_verified=visitor_pass.rc_dl_verified,
            nationality=visitor_pass.nationality,
            remarks=visitor_pass.remarks,
            id_verification_source=visitor_pass.id_verification_source,
            id_redaction_status=visitor_pass.id_redaction_status,
            has_visitor_photo=(visitor_pass.visitor_photo_encrypted is not None),
            assigned_zone=visitor_pass.assigned_zone,
            granular_subzones=list(visitor_pass.granular_subzones),
            host_identity_id=resolved_host.id,
            host_display_pass_code=resolved_host.display_pass_code,
            host_service_or_emp_no=resolved_host.service_or_emp_no,
            host_full_name=resolved_host.full_name,
            host_rank_or_title=resolved_host.rank_or_title,
            host_quarter_or_unit=visitor_pass.host_quarter_or_unit,
            escort_identity_id=resolved_escort.id if resolved_escort is not None else None,
            escort_display_pass_code=(
                resolved_escort.display_pass_code if resolved_escort is not None else None
            ),
            escort_service_or_emp_no=(
                resolved_escort.service_or_emp_no if resolved_escort is not None else None
            ),
            escort_full_name=resolved_escort.full_name if resolved_escort is not None else None,
            escort_rank_or_title=(
                resolved_escort.rank_or_title if resolved_escort is not None else None
            ),
            rfid_card_number=visitor_pass.rfid_card_number,
            rfid_card_label=card_label,
            rfid_card_color_batch=(
                resolved_card.color_batch if resolved_card is not None else None
            ),
            purpose_of_visit=visitor_pass.purpose_of_visit,
            checked_in_gate_id=visitor_pass.checked_in_gate_id,
            valid_from=valid_from_utc,
            valid_from_time=(
                visitor_pass.valid_from_time.strftime("%H:%M")
                if getattr(visitor_pass, "valid_from_time", None) is not None
                else "00:00"
            ),
            valid_until=valid_until_utc,
            valid_until_time=(
                visitor_pass.valid_until_time.strftime("%H:%M")
                if getattr(visitor_pass, "valid_until_time", None) is not None
                else "23:59"
            ),
            checked_out_at=_ensure_aware_utc_opt(visitor_pass.checked_out_at),
            checked_out_gate_id=visitor_pass.checked_out_gate_id,
            status=visitor_pass.status,
            device_pin=visitor_pass.device_pin,
            biometric_verified_in=bool(visitor_pass.biometric_verified_in),
            biometric_face_enrolled=face_enrolled,
            biometric_finger_enrolled=finger_enrolled,
            is_still_not_out=is_still_not_out,
            approval_lineage=approval_lineage,
            printable_pass_summary=printable_summary,
            form_template_key=visitor_pass.form_template_key,
            custom_metadata=dict(visitor_pass.custom_metadata or {}),
            created_at=_ensure_aware_utc(visitor_pass.created_at),
            updated_at=_ensure_aware_utc(visitor_pass.updated_at),
        )

    async def seed_200_station_rfid_cards(
        self,
        session: AsyncSession,
        *,
        principal: OperatorPrincipal,
    ) -> RfidPoolSeedResponse:
        """Idempotently seed serialized 001..200 color-coded station RFID cards."""
        existing_nums = set(
            (await session.execute(select(RfidCardInventory.card_number))).scalars().all()
        )
        now_utc = datetime.now(UTC)
        newly_seeded = 0

        for num in range(1, _TOTAL_STATION_RFID_CARDS + 1):
            if num in existing_nums:
                continue
            color_batch, allowed_zone = _rfid_batch_and_zone_for_number(num)
            session.add(
                RfidCardInventory(
                    card_number=num,
                    card_label=f"RFID-{num:03d}",
                    hardware_rfid_uid=f"A5F0{num:04X}",
                    color_batch=color_batch,
                    allowed_zone=allowed_zone,
                    status=RfidCardStatus.AVAILABLE,
                    current_visitor_pass_id=None,
                    updated_at=now_utc,
                )
            )
            newly_seeded += 1

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="RFID_CARD_POOL_SEEDED",
            target_type="rfid_cards_inventory",
            target_id="POOL-001-200",
            after_state={
                "total_cards": _TOTAL_STATION_RFID_CARDS,
                "newly_seeded_count": newly_seeded,
                "already_existing_count": len(existing_nums),
            },
        )
        await session.commit()
        return RfidPoolSeedResponse(
            total_cards=_TOTAL_STATION_RFID_CARDS,
            newly_seeded_count=newly_seeded,
            already_existing_count=len(existing_nums),
        )

    async def unlink_expired_visitor_rfid_cards(
        self,
        session: AsyncSession,
        *,
        as_of_time: datetime | None = None,
        actor: OperatorPrincipal | None = None,
        commit: bool = True,
    ) -> RfidDailyResetResponse:
        """Return expired/completed visitor RFID cards to AVAILABLE, keeping pass history."""
        return await unlink_expired_visitor_rfid_cards_in_session(
            session,
            as_of_time=as_of_time,
            audit_service=self._audit_service,
            actor=actor,
            adms_orchestrator=self._adms_orchestrator,
            commit=commit,
        )

    async def list_rfid_cards(
        self,
        session: AsyncSession,
        *,
        status: RfidCardStatus | None = None,
        color_batch: RfidCardColorBatch | None = None,
        allowed_zone: SecurityZone | None = None,
    ) -> list[RfidCardResponse]:
        """List physical visitor RFID cards after auto-unlinking any expired pass cards."""
        await self.unlink_expired_visitor_rfid_cards(session, commit=True)
        stmt = select(RfidCardInventory)
        if status is not None:
            stmt = stmt.where(RfidCardInventory.status == status)
        if color_batch is not None:
            stmt = stmt.where(RfidCardInventory.color_batch == color_batch)
        if allowed_zone is not None:
            stmt = stmt.where(RfidCardInventory.allowed_zone == allowed_zone)
        stmt = stmt.order_by(RfidCardInventory.card_number.asc())
        rows = (await session.execute(stmt)).scalars().all()
        return [RfidCardResponse.model_validate(row) for row in rows]

    async def update_rfid_card_status(
        self,
        session: AsyncSession,
        *,
        card_number: int,
        payload: RfidCardStatusUpdateRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> RfidCardResponse:
        """Mark a serialized RFID card LOST_BLACKLISTED, DAMAGED_RETIRED, or AVAILABLE."""
        if card_number < 1 or card_number > _TOTAL_STATION_RFID_CARDS:
            raise VisitorValidationError("card_number must be between 1 and 200")
        card = (
            await session.execute(
                select(RfidCardInventory)
                .where(RfidCardInventory.card_number == card_number)
                .limit(1)
            )
        ).scalar_one_or_none()
        if card is None:
            raise VisitorNotFoundError(f"RFID card #{card_number:03d} is not seeded")

        if payload.new_status is RfidCardStatus.AVAILABLE and card.status is RfidCardStatus.ISSUED:
            raise VisitorConflictError(
                f"RFID card {card.card_label} is currently ISSUED to an active visitor pass; "
                "use pass checkout to return it"
            )

        before_state = {
            "card_label": card.card_label,
            "status": card.status.value,
            "current_visitor_pass_id": (
                str(card.current_visitor_pass_id) if card.current_visitor_pass_id else None
            ),
        }
        card.status = payload.new_status
        card.current_visitor_pass_id = None
        card.updated_at = datetime.now(UTC)

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="RFID_CARD_STATUS_CHANGED",
            target_type="rfid_cards_inventory",
            target_id=card.card_label,
            before_state=before_state,
            after_state={
                "card_label": card.card_label,
                "status": card.status.value,
                "reason_note": payload.reason_note,
            },
            approver_stamp=approver_stamp,
        )
        await session.commit()
        return RfidCardResponse.model_validate(card)

    async def issue_visitor_pass(
        self,
        session: AsyncSession,
        *,
        payload: VisitorPassCreateRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
        skip_binary_custom_fields: bool = False,
    ) -> VisitorPassResponse:
        """Issue a short-term visitor pass enforcing RAM-only QR redaction, escort, and RFID."""
        if self._policy_service is not None:
            await self._policy_service.assert_role_capability(
                session,
                actor=principal,
                capability_key=RoleCapabilityKey.ISSUE_VISITOR_PASS,
            )
            active_policy = await self._policy_service.get_active_policy(session)
            escort_required_zones = set(active_policy.visitor_escort_zones)
        else:
            escort_required_zones = {SecurityZone.TECHNICAL_RED}

        now_utc = datetime.now(UTC)
        now_ist = now_utc.astimezone(_IST_TZ)

        if (
            payload.checked_in_gate_id == "G4_KV_SCHOOL"
            and payload.assigned_zone is not SecurityZone.SCHOOL_AMBER
        ):
            raise VisitorValidationError(
                "KV School gate (G4_KV_SCHOOL) is strictly scoped to SCHOOL_AMBER visitor passes"
            )

        await self.unlink_expired_visitor_rfid_cards(session, as_of_time=now_utc, commit=False)

        visitor_full_name = payload.visitor_full_name
        locality_summary = payload.locality_summary
        photo_b64 = payload.visitor_photo_b64
        verification_source = payload.id_verification_source or "MANUAL_GOVT_ID"

        if payload.offline_qr_payload is not None:
            try:
                parsed = parse_offline_visitor_qr(payload.offline_qr_payload)
            except OfflineQrParseError as exc:
                raise VisitorValidationError(str(exc)) from exc
            visitor_full_name = visitor_full_name or parsed.full_name
            locality_summary = locality_summary or parsed.locality_city_state
            photo_b64 = photo_b64 or parsed.embedded_photo_b64
            verification_source = "OFFLINE_QR_SCAN"

        if not visitor_full_name:
            raise VisitorValidationError("visitor_full_name is required")

        valid_from_utc = (
            _ensure_aware_utc(payload.valid_from) if payload.valid_from is not None else now_utc
        )
        valid_until_utc = (
            _ensure_aware_utc(payload.valid_until)
            if payload.valid_until is not None
            else valid_from_utc + timedelta(hours=12)
        )
        if valid_until_utc <= valid_from_utc:
            raise VisitorValidationError("valid_until must be strictly after valid_from")
        if (valid_until_utc - valid_from_utc) > timedelta(hours=24):
            raise VisitorValidationError("Daily visitor pass validity cannot exceed 24 hours")

        host = await self._get_identity_or_404(session, payload.host_identity_id, "Host")
        self._assert_identity_active(host, label="Host", today_ist=now_ist)

        escort: IdentityProfile | None = None
        if payload.assigned_zone in escort_required_zones and payload.escort_identity_id is None:
            raise VisitorValidationError(
                f"{payload.assigned_zone.value} visitor passes require an active escort_identity_id"
            )
        if payload.escort_identity_id is not None:
            escort = await self._get_identity_or_404(
                session,
                payload.escort_identity_id,
                "Escort",
            )
            self._assert_identity_active(escort, label="Escort", today_ist=now_ist)

        pass_id = uuid4()
        assigned_card: RfidCardInventory | None = None
        if payload.rfid_card_number is not None:
            card = (
                await session.execute(
                    select(RfidCardInventory)
                    .where(RfidCardInventory.card_number == payload.rfid_card_number)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if card is None:
                raise VisitorNotFoundError(
                    f"RFID card #{payload.rfid_card_number:03d} is not seeded"
                )
            if card.status is not RfidCardStatus.AVAILABLE:
                raise VisitorConflictError(
                    f"RFID card {card.card_label} is {card.status.value} and cannot be issued"
                )
            if not _card_covers_zone(card, payload.assigned_zone):
                raise VisitorValidationError(
                    f"RFID card {card.card_label} ({card.allowed_zone.value}) is not authorized "
                    f"for zone {payload.assigned_zone.value}"
                )
            claim_stmt = (
                update(RfidCardInventory)
                .where(
                    RfidCardInventory.card_number == card.card_number,
                    RfidCardInventory.status == RfidCardStatus.AVAILABLE,
                )
                .values(
                    status=RfidCardStatus.ISSUED,
                    current_visitor_pass_id=pass_id,
                    updated_at=now_utc,
                )
                .returning(RfidCardInventory.card_number)
            )
            claimed_card_num = (await session.execute(claim_stmt)).scalar_one_or_none()
            if claimed_card_num is None:
                raise VisitorConflictError(f"RFID card {card.card_label} was claimed concurrently")
            await session.refresh(card)
            assigned_card = card

        resolved_host_quarter = (
            payload.host_quarter_or_unit
            or host.quarter_or_address
            or host.unit_or_org
            or "Station Quarters"
        )
        resolved_purpose = payload.purpose_of_visit or "Official / Station Visit"

        form_template_key: str | None = payload.form_template_key
        validated_meta = dict(payload.custom_metadata or {})
        attachment_ids_to_bind: list[UUID] = []
        if self._form_service is not None:
            builtin_values: dict[str, Any] = {
                "visitor_full_name": visitor_full_name,
                "visitor_phone": payload.visitor_phone,
                "locality_summary": locality_summary,
                "visitor_gender": payload.visitor_gender,
                "permanent_address": payload.permanent_address,
                "id_card_number_masked": payload.id_card_number_masked,
                "visit_kind": payload.visit_kind,
                "place_of_visit": payload.place_of_visit,
                "rc_dl_verified": payload.rc_dl_verified,
                "nationality": payload.nationality,
                "remarks": payload.remarks,
                "assigned_zone": payload.assigned_zone.value,
                "granular_subzones": ",".join(payload.granular_subzones),
                "host_identity_id": str(host.id),
                "host_quarter_or_unit": payload.host_quarter_or_unit,
                "escort_identity_id": (
                    str(payload.escort_identity_id)
                    if payload.escort_identity_id is not None
                    else None
                ),
                "purpose_of_visit": payload.purpose_of_visit,
                "checked_in_gate_id": payload.checked_in_gate_id,
                "rfid_card_number": payload.rfid_card_number,
                "valid_from_time": payload.valid_from_time,
                "valid_until_time": payload.valid_until_time,
            }
            try:
                (
                    tpl,
                    validated_meta,
                    attachment_ids_to_bind,
                ) = await self._form_service.validate_submission(
                    session,
                    base_target=FormTargetScope.VISITOR_PASS,
                    template_key=payload.form_template_key,
                    builtin_values=builtin_values,
                    custom_metadata=validated_meta,
                    skip_binary_custom_fields=skip_binary_custom_fields,
                )
            except FormTemplateValidationError as exc:
                raise VisitorValidationError(str(exc)) from exc
            form_template_key = tpl.template_key

        visitor_photo_encrypted = (
            self._vault.encrypt_str(photo_b64, aad_context=f"visitor_photo:{pass_id}")
            if photo_b64 is not None
            else None
        )
        device_pin = await self._dual_id_allocator.allocate_next_device_pin(session)
        pass_number = await self._allocate_pass_number(session, now_ist)
        stamp_dict = scrub_value(approver_stamp.model_dump(mode="json"))

        visitor_pass = VisitorPass(
            id=pass_id,
            pass_number=pass_number,
            device_pin=device_pin,
            biometric_verified_in=False,
            visitor_full_name=visitor_full_name,
            visitor_phone=payload.visitor_phone,
            locality_summary=locality_summary,
            visitor_gender=payload.visitor_gender,
            permanent_address=payload.permanent_address,
            id_card_number_masked=payload.id_card_number_masked,
            visit_kind=payload.visit_kind,
            place_of_visit=payload.place_of_visit,
            rc_dl_verified=payload.rc_dl_verified,
            nationality=payload.nationality,
            remarks=payload.remarks,
            id_verification_source=verification_source,
            id_redaction_status=REDACTED_MARKER,
            visitor_photo_encrypted=visitor_photo_encrypted,
            assigned_zone=payload.assigned_zone,
            granular_subzones=list(payload.granular_subzones),
            host_identity_id=host.id,
            host_quarter_or_unit=resolved_host_quarter,
            escort_identity_id=escort.id if escort is not None else None,
            rfid_card_number=assigned_card.card_number if assigned_card is not None else None,
            purpose_of_visit=resolved_purpose,
            checked_in_gate_id=payload.checked_in_gate_id,
            valid_from=valid_from_utc,
            valid_from_time=parse_time_24h_to_time(
                payload.valid_from_time,
                default=valid_from_utc.astimezone(_IST_TZ).time().replace(second=0, microsecond=0),
            ),
            valid_until=valid_until_utc,
            valid_until_time=parse_time_24h_to_time(
                payload.valid_until_time,
                default=valid_until_utc.astimezone(_IST_TZ).time().replace(second=0, microsecond=0),
            ),
            status=VisitorPassStatus.CHECKED_IN_ACTIVE,
            created_approver_stamp=stamp_dict,
            form_template_key=form_template_key,
            custom_metadata=scrub_value(validated_meta),
            created_at=now_utc,
            updated_at=now_utc,
        )
        session.add(visitor_pass)
        await session.flush()

        if self._form_service is not None and attachment_ids_to_bind:
            await self._form_service.bind_attachments_to_entity(
                session,
                attachment_ids=attachment_ids_to_bind,
                target_scope=FormTargetScope.VISITOR_PASS,
                entity_id=visitor_pass.id,
            )

        lineage = ApprovalLineageSummary(
            created_approval=approver_stamp,
            sponsor_service_no=host.service_or_emp_no or host.display_pass_code,
            sponsor_full_name=host.full_name,
        )
        visitor_verified_entry = assigned_card is not None
        await self._tx_logger.record_gate_transaction(
            session,
            event_time=now_utc,
            device_serial=approver_stamp.device_serial,
            device_display_name=approver_stamp.device_display_name,
            gate_id=payload.checked_in_gate_id,
            device_pin=visitor_pass.device_pin or 0,
            verify_method=(
                VerificationMethod.RFID_CARD
                if visitor_verified_entry
                else approver_stamp.verify_method
            ),
            decision=(
                PunchDecision.ACCEPTED_IN
                if visitor_verified_entry
                else PunchDecision.APPROVER_BIOMETRIC_STAMP
            ),
            resulting_presence=PresenceState.INSIDE if visitor_verified_entry else None,
            identity_id=None,
            service_no_snapshot=visitor_pass.pass_number,
            full_name_snapshot=visitor_pass.visitor_full_name,
            category_snapshot=f"VISITOR_{visitor_pass.assigned_zone.value}",
            approver_lineage=lineage,
        )
        if self._adms_orchestrator is not None:
            await self._adms_orchestrator.sync_visitor_to_authorized_devices(
                session,
                visitor_pass.id,
            )

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="VISITOR_PASS_ISSUED",
            target_type="visitor_passes",
            target_id=visitor_pass.pass_number,
            after_state=_visitor_audit_snapshot(visitor_pass),
            approver_stamp=approver_stamp,
        )
        await session.commit()
        return await self._build_visitor_response(
            session,
            visitor_pass,
            host=host,
            escort=escort,
            card=assigned_card,
        )

    async def list_visitor_passes(
        self,
        session: AsyncSession,
        *,
        status: VisitorPassStatus | None = None,
        assigned_zone: SecurityZone | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[VisitorPassResponse]:
        """List visitor passes with ApprovalLineage, host, escort, and RFID details."""
        stmt = select(VisitorPass)
        if status is not None:
            stmt = stmt.where(VisitorPass.status == status)
        if assigned_zone is not None:
            stmt = stmt.where(VisitorPass.assigned_zone == assigned_zone)
        stmt = (
            stmt.order_by(VisitorPass.created_at.desc(), VisitorPass.pass_number.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = (await session.execute(stmt)).scalars().all()
        return [await self._build_visitor_response(session, row) for row in rows]

    async def get_visitor_photo_bytes(
        self,
        session: AsyncSession,
        pass_id: UUID,
    ) -> tuple[bytes, str]:
        """Decrypt stored visitor photo bytes for visitor slip display."""
        visitor_pass = (
            await session.execute(select(VisitorPass).where(VisitorPass.id == pass_id).limit(1))
        ).scalar_one_or_none()
        if visitor_pass is None or visitor_pass.visitor_photo_encrypted is None:
            raise VisitorNotFoundError(f"No photo stored for visitor pass {pass_id}")
        b64_payload = self._vault.decrypt_str(
            visitor_pass.visitor_photo_encrypted,
            aad_context=f"visitor_photo:{visitor_pass.id}",
        )
        cleaned = (
            b64_payload.split(",", 1)[1].strip() if "," in b64_payload else b64_payload.strip()
        )
        raw_bytes = base64.b64decode(cleaned.encode("ascii"), validate=False)
        mime = "image/png" if raw_bytes.startswith(b"\x89PNG") else "image/jpeg"
        return raw_bytes, mime

    async def get_visitor_pass(
        self,
        session: AsyncSession,
        pass_id: UUID,
    ) -> VisitorPassResponse:
        """Fetch a single visitor pass with ApprovalLineage, host, escort, and print summary."""
        visitor_pass = (
            await session.execute(select(VisitorPass).where(VisitorPass.id == pass_id).limit(1))
        ).scalar_one_or_none()
        if visitor_pass is None:
            raise VisitorNotFoundError(f"Visitor pass {pass_id} not found")
        return await self._build_visitor_response(session, visitor_pass)

    async def checkout_visitor_pass(
        self,
        session: AsyncSession,
        *,
        pass_id: UUID,
        payload: VisitorPassCheckoutRequest,
        principal: OperatorPrincipal,
    ) -> VisitorPassResponse:
        """Close an active visitor pass, log ACCEPTED_OUT, and atomically return RFID card."""
        visitor_pass = (
            await session.execute(select(VisitorPass).where(VisitorPass.id == pass_id).limit(1))
        ).scalar_one_or_none()
        if visitor_pass is None:
            raise VisitorNotFoundError(f"Visitor pass {pass_id} not found")
        if visitor_pass.checked_out_at is not None or visitor_pass.status in {
            VisitorPassStatus.CHECKED_OUT_CLOSED,
            VisitorPassStatus.REVOKED,
        }:
            raise VisitorConflictError(
                f"Visitor pass {visitor_pass.pass_number} is {visitor_pass.status.value} "
                "and cannot be checked out"
            )

        now_utc = datetime.now(UTC)
        before_state = _visitor_audit_snapshot(visitor_pass)
        checkout_gate = payload.checked_out_gate_id or visitor_pass.checked_in_gate_id
        device_serial = payload.device_serial or "GATE-SENTRY-DESK"

        visitor_pass.status = VisitorPassStatus.CHECKED_OUT_CLOSED
        visitor_pass.checked_out_at = now_utc
        visitor_pass.checked_out_gate_id = checkout_gate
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
        if self._adms_orchestrator is not None:
            await self._adms_orchestrator.enqueue_delete_visitor_pin(
                session,
                device_pin=visitor_pass.device_pin,
                now_utc=now_utc,
            )

        manual_rank_part = f"{principal.rank.strip()} " if principal.rank else ""
        manual_label = f"Manual by {manual_rank_part}{principal.full_name} ({principal.service_no})"
        await self._tx_logger.record_gate_transaction(
            session,
            event_time=now_utc,
            device_serial=device_serial,
            device_display_name=f"Sentry Checkout ({checkout_gate})",
            gate_id=checkout_gate,
            device_pin=visitor_pass.device_pin or visitor_pass.rfid_card_number or 0,
            verify_method=(
                VerificationMethod.RFID_CARD
                if visitor_pass.rfid_card_number is not None
                else VerificationMethod.SENTRY_OVERRIDE_BIO
            ),
            decision=PunchDecision.ACCEPTED_OUT,
            resulting_presence=PresenceState.OUTSIDE,
            identity_id=None,
            service_no_snapshot=visitor_pass.pass_number,
            full_name_snapshot=visitor_pass.visitor_full_name,
            category_snapshot=f"VISITOR_{visitor_pass.assigned_zone.value}",
            approver_lineage={
                "manual_checkout_by": principal.service_no,
                "actor_rank": principal.rank,
                "actor_full_name": principal.full_name,
                "manual_action_by": manual_label,
                "reason_note": payload.notes,
            },
            raw_payload={
                "manual_checkout_by": principal.service_no,
                "manual_action_by": manual_label,
                "notes": payload.notes,
            },
        )

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="VISITOR_PASS_CHECKED_OUT",
            target_type="visitor_passes",
            target_id=visitor_pass.pass_number,
            before_state=before_state,
            after_state={
                **_visitor_audit_snapshot(visitor_pass),
                "checked_out_gate_id": checkout_gate,
                "notes": payload.notes,
            },
        )
        await session.commit()
        return await self._build_visitor_response(session, visitor_pass)

    async def record_breathalyzer_check(
        self,
        session: AsyncSession,
        *,
        payload: BreathalyzerCheckCreateRequest,
        principal: OperatorPrincipal,
    ) -> BreathalyzerCheckResponse:
        """Record a Breathalyzer test and auto-suspend gate clearance on fail/refusal."""
        now_utc = datetime.now(UTC)
        now_ist = now_utc.astimezone(_IST_TZ)
        checked_at = _ensure_aware_utc(payload.checked_at) if payload.checked_at else now_utc
        conducted_by = payload.conducted_by_service_no or principal.service_no

        identity: IdentityProfile | None = None
        visitor_pass: VisitorPass | None = None
        if payload.subject_identity_id is not None:
            identity = await self._get_identity_or_404(
                session,
                payload.subject_identity_id,
                "Subject",
            )
            subject_code = identity.display_pass_code
            target_type = "identities"
        elif payload.subject_visitor_pass_id is not None:
            visitor_pass = (
                await session.execute(
                    select(VisitorPass)
                    .where(VisitorPass.id == payload.subject_visitor_pass_id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if visitor_pass is None:
                raise VisitorNotFoundError(
                    f"Subject visitor pass {payload.subject_visitor_pass_id} not found"
                )
            subject_code = visitor_pass.pass_number
            target_type = "visitor_passes"
        else:  # pragma: no cover - schema guarded
            raise VisitorValidationError("Subject identity or visitor pass is required")

        auto_suspend = payload.bac_mg_per_100ml > 0.0 or payload.result in {
            BreathalyzerResult.FAIL_POSITIVE_BAC,
            BreathalyzerResult.REFUSED_TEST,
        }

        edge_directives: list[EdgeDeviceSyncDirective] = []
        subject_new_status: str | None = None
        subject_status_reason: str | None = None
        before_state: dict[str, Any] = {}

        if identity is not None:
            before_state = {
                "subject_code": identity.display_pass_code,
                "status": identity.status.value,
                "status_reason": identity.status_reason,
            }
            if auto_suspend:
                if identity.status is IdentityStatus.ACTIVE:
                    identity.status = IdentityStatus.SUSPENDED
                    identity.status_reason = StatusTransitionReason.FAILED_BA_CHECK.value
                    identity.status_changed_at = now_ist
                    identity.updated_at = now_utc
                    await cascade_owner_vehicles_in_session(
                        session,
                        owner_identity_id=identity.id,
                        owner_display_pass_code=identity.display_pass_code,
                        new_owner_status=IdentityStatus.SUSPENDED,
                        now_utc=now_utc,
                    )
                    edge_directives = await self._build_delete_directives_for_identity(
                        session,
                        identity,
                    )
                subject_new_status = identity.status.value
                subject_status_reason = identity.status_reason
            else:
                subject_new_status = identity.status.value
                subject_status_reason = identity.status_reason
        elif visitor_pass is not None:
            before_state = {
                "subject_code": visitor_pass.pass_number,
                "status": visitor_pass.status.value,
                "rfid_card_number": visitor_pass.rfid_card_number,
            }
            if auto_suspend:
                if visitor_pass.status in {
                    VisitorPassStatus.CHECKED_IN_ACTIVE,
                    VisitorPassStatus.OVERSTAY_ALERT,
                }:
                    visitor_pass.status = VisitorPassStatus.REVOKED
                    visitor_pass.updated_at = now_utc
                    if self._adms_orchestrator is not None:
                        await self._adms_orchestrator.enqueue_delete_visitor_pin(
                            session,
                            device_pin=visitor_pass.device_pin,
                            now_utc=now_utc,
                        )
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
                subject_new_status = visitor_pass.status.value
                subject_status_reason = StatusTransitionReason.FAILED_BA_CHECK.value
            else:
                subject_new_status = visitor_pass.status.value

        check = BreathalyzerCheck(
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
        )
        session.add(check)
        await session.flush()

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type=(
                "BREATHALYZER_FAILED_AUTO_SUSPEND" if auto_suspend else "BREATHALYZER_PASS_RECORDED"
            ),
            target_type=target_type,
            target_id=subject_code,
            before_state=before_state,
            after_state={
                "check_id": str(check.id),
                "gate_id": check.gate_id,
                "analyzer_serial_no": check.analyzer_serial_no,
                "bac_mg_per_100ml": check.bac_mg_per_100ml,
                "result": check.result.value,
                "auto_suspended_access": check.auto_suspended_access,
                "subject_new_status": subject_new_status,
                "subject_status_reason": subject_status_reason,
                "edge_directive_count": len(edge_directives),
            },
        )
        await session.commit()

        return BreathalyzerCheckResponse(
            id=check.id,
            checked_at=_ensure_aware_utc(check.checked_at),
            gate_id=check.gate_id,
            device_serial=check.device_serial,
            analyzer_serial_no=check.analyzer_serial_no,
            subject_identity_id=check.subject_identity_id,
            subject_visitor_pass_id=check.subject_visitor_pass_id,
            bac_mg_per_100ml=check.bac_mg_per_100ml,
            result=check.result,
            auto_suspended_access=check.auto_suspended_access,
            conducted_by_service_no=check.conducted_by_service_no,
            notes=check.notes,
            subject_new_status=subject_new_status,
            subject_status_reason=subject_status_reason,
            edge_directives=edge_directives,
        )

    async def list_breathalyzer_checks(
        self,
        session: AsyncSession,
        *,
        gate_id: str | None = None,
        result: BreathalyzerResult | None = None,
        analyzer_serial_no: str | None = None,
        auto_suspended_only: bool = False,
        search: str | None = None,
        checked_from: datetime | None = None,
        checked_to: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> BreathalyzerRegisterResponse:
        """List Breathalyzer register rows enriched with subject metadata and KPI totals."""
        stmt = select(BreathalyzerCheck).order_by(BreathalyzerCheck.checked_at.desc())
        if gate_id and gate_id.strip():
            stmt = stmt.where(BreathalyzerCheck.gate_id == gate_id.strip().upper())
        if result is not None:
            stmt = stmt.where(BreathalyzerCheck.result == result)
        if analyzer_serial_no and analyzer_serial_no.strip():
            stmt = stmt.where(
                BreathalyzerCheck.analyzer_serial_no == analyzer_serial_no.strip().upper()
            )
        if auto_suspended_only:
            stmt = stmt.where(BreathalyzerCheck.auto_suspended_access.is_(True))
        if checked_from is not None:
            stmt = stmt.where(BreathalyzerCheck.checked_at >= _ensure_aware_utc(checked_from))
        if checked_to is not None:
            stmt = stmt.where(BreathalyzerCheck.checked_at <= _ensure_aware_utc(checked_to))

        rows = list((await session.execute(stmt)).scalars().all())

        identity_ids = {
            row.subject_identity_id for row in rows if row.subject_identity_id is not None
        }
        visitor_ids = {
            row.subject_visitor_pass_id for row in rows if row.subject_visitor_pass_id is not None
        }

        identities_by_id: dict[UUID, IdentityProfile] = {}
        if identity_ids:
            id_rows = (
                (
                    await session.execute(
                        select(IdentityProfile).where(IdentityProfile.id.in_(identity_ids))
                    )
                )
                .scalars()
                .all()
            )
            identities_by_id = {rec.id: rec for rec in id_rows}

        visitors_by_id: dict[UUID, VisitorPass] = {}
        if visitor_ids:
            vp_rows = (
                (await session.execute(select(VisitorPass).where(VisitorPass.id.in_(visitor_ids))))
                .scalars()
                .all()
            )
            visitors_by_id = {rec.id: rec for rec in vp_rows}

        search_norm = search.strip().lower() if search and search.strip() else None
        enriched_all: list[BreathalyzerCheckLogItem] = []

        for row in rows:
            identity = (
                identities_by_id.get(row.subject_identity_id)
                if row.subject_identity_id is not None
                else None
            )
            visitor = (
                visitors_by_id.get(row.subject_visitor_pass_id)
                if row.subject_visitor_pass_id is not None
                else None
            )

            if identity is not None:
                subject_kind: Any = "IDENTITY"
                subject_code = identity.display_pass_code
                subject_name = identity.full_name
                subject_rank = identity.rank_or_title
                subject_cat = identity.category.value
                subject_status = identity.status.value
            elif visitor is not None:
                subject_kind = "VISITOR_PASS"
                subject_code = visitor.pass_number
                subject_name = visitor.visitor_full_name
                subject_rank = None
                subject_cat = visitor.assigned_zone.value
                subject_status = visitor.status.value
            else:
                subject_kind = "IDENTITY" if row.subject_identity_id else "VISITOR_PASS"
                subject_code = str(row.subject_identity_id or row.subject_visitor_pass_id or row.id)
                subject_name = "Unknown Subject"
                subject_rank = None
                subject_cat = "UNKNOWN"
                subject_status = None

            if search_norm is not None:
                haystack = " ".join(
                    [
                        subject_code,
                        subject_name,
                        subject_rank or "",
                        subject_cat,
                        row.analyzer_serial_no,
                        row.gate_id,
                        row.device_serial or "",
                        row.conducted_by_service_no,
                        row.notes or "",
                        row.result.value,
                    ]
                ).lower()
                if search_norm not in haystack:
                    continue

            enriched_all.append(
                BreathalyzerCheckLogItem(
                    id=row.id,
                    checked_at=_ensure_aware_utc(row.checked_at),
                    gate_id=row.gate_id,
                    device_serial=row.device_serial,
                    analyzer_serial_no=row.analyzer_serial_no,
                    subject_kind=subject_kind,
                    subject_identity_id=row.subject_identity_id,
                    subject_visitor_pass_id=row.subject_visitor_pass_id,
                    subject_code=subject_code,
                    subject_name=subject_name,
                    subject_rank_or_title=subject_rank,
                    subject_category_or_zone=subject_cat,
                    subject_current_status=subject_status,
                    bac_mg_per_100ml=row.bac_mg_per_100ml,
                    result=row.result,
                    auto_suspended_access=row.auto_suspended_access,
                    conducted_by_service_no=row.conducted_by_service_no,
                    notes=row.notes,
                )
            )

        pass_count = 0
        fail_positive_count = 0
        refused_count = 0
        auto_suspended_count = 0
        highest_bac = 0.0
        analyzers: set[str] = set()
        gate_buckets: dict[str, dict[str, int]] = {}

        for item in enriched_all:
            analyzers.add(item.analyzer_serial_no)
            if item.bac_mg_per_100ml > highest_bac:
                highest_bac = item.bac_mg_per_100ml
            if item.auto_suspended_access:
                auto_suspended_count += 1
            bucket = gate_buckets.setdefault(
                item.gate_id,
                {"total": 0, "pass": 0, "fail": 0, "refused": 0},
            )
            bucket["total"] += 1
            if item.result is BreathalyzerResult.PASS_ZERO_BAC:
                pass_count += 1
                bucket["pass"] += 1
            elif item.result is BreathalyzerResult.FAIL_POSITIVE_BAC:
                fail_positive_count += 1
                bucket["fail"] += 1
            elif item.result is BreathalyzerResult.REFUSED_TEST:
                refused_count += 1
                bucket["refused"] += 1

        by_gate = [
            BreathalyzerGateSummary(
                gate_id=g_id,
                total_checks=counts["total"],
                pass_count=counts["pass"],
                fail_positive_count=counts["fail"],
                refused_count=counts["refused"],
            )
            for g_id, counts in sorted(gate_buckets.items())
        ]

        return BreathalyzerRegisterResponse(
            items=enriched_all[offset : offset + limit],
            total_count=len(enriched_all),
            pass_count=pass_count,
            fail_positive_count=fail_positive_count,
            refused_count=refused_count,
            auto_suspended_count=auto_suspended_count,
            highest_bac_observed=round(highest_bac, 3),
            known_analyzer_serials=sorted(analyzers),
            by_gate=by_gate,
        )

    async def update_ba_check_notes(
        self,
        session: AsyncSession,
        *,
        ba_check_id: UUID,
        payload: BreathalyzerRemarksUpdateRequest,
        actor: OperatorPrincipal,
    ) -> BreathalyzerCheckResponse:
        """Allow GATE_SENTRY, PASS_AUTHORIZER, or MASTER_ADMIN to add/edit BA check remarks."""
        check = (
            await session.execute(
                select(BreathalyzerCheck).where(BreathalyzerCheck.id == ba_check_id).limit(1)
            )
        ).scalar_one_or_none()
        if check is None:
            raise VisitorNotFoundError(f"Breathalyzer check {ba_check_id} not found")
        before_notes = check.notes
        check.notes = payload.notes
        await session.flush()
        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="BA_CHECK_REMARKS_UPDATED",
            target_type="breathalyzer_checks",
            target_id=str(check.id),
            before_state=scrub_value({"notes": before_notes}),
            after_state=scrub_value({"notes": check.notes}),
        )
        await session.commit()
        return BreathalyzerCheckResponse(
            id=check.id,
            checked_at=_ensure_aware_utc(check.checked_at),
            gate_id=check.gate_id,
            device_serial=check.device_serial,
            analyzer_serial_no=check.analyzer_serial_no,
            subject_identity_id=check.subject_identity_id,
            subject_visitor_pass_id=check.subject_visitor_pass_id,
            bac_mg_per_100ml=check.bac_mg_per_100ml,
            result=check.result,
            auto_suspended_access=check.auto_suspended_access,
            conducted_by_service_no=check.conducted_by_service_no,
            notes=check.notes,
        )

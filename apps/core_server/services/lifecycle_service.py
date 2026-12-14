"""Identity lifecycle, cascading revocation, expiry/PV sweep, and QR batch renewal service."""

from __future__ import annotations

from collections import deque
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.logging_guard import scrub_value
from core_server.models.identity import (
    IdentityGatePermission,
    IdentityProfile,
    IdentitySponsorLink,
)
from core_server.models.operator import SystemOperator
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.security.qr_slip_signer import InvalidQrSlipError, QrSlipClaims, QrSlipSigner
from core_server.services.adms_sync_orchestrator import AdmsSyncOrchestrator
from core_server.services.audit_service import AuditService
from core_server.services.identity_service import (
    IdentityConflictError,
    IdentityNotFoundError,
    IdentityService,
    IdentityValidationError,
)
from core_server.services.policy_governance_service import PolicyGovernanceService
from core_server.services.vehicle_service import (
    VehicleService,
    cascade_owner_vehicles_in_session,
    reinstate_owner_vehicles_in_session,
)
from core_server.services.visitor_service import unlink_expired_visitor_rfid_cards_in_session
from shared_contracts.enums import (
    EdgeSyncAction,
    IdentityStatus,
    PoliceVerificationStatus,
    StationCategory,
    StatusTransitionReason,
)
from shared_contracts.schemas import (
    ApproverStampRecord,
    BatchQrRenewRequest,
    BatchQrRenewResponse,
    CascadedChildSummary,
    CascadingStatusChangeResponse,
    EdgeDeviceSyncDirective,
    ExpirySweepResponse,
    IdentityDetailResponse,
    IdentityStatusChangeRequest,
    QrStickySlipResponse,
    parse_time_24h_to_time,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_MAX_RENEWAL_SPAN_DAYS = 1827


def _is_pv_expired(profile: IdentityProfile, as_of_date: date) -> bool:
    if profile.pv_status is PoliceVerificationStatus.EXPIRED:
        return True
    return (
        profile.pv_status is PoliceVerificationStatus.PROVISIONAL_ONLINE
        and profile.pv_valid_until is not None
        and profile.pv_valid_until < as_of_date
    )


def _lifecycle_snapshot(profile: IdentityProfile) -> dict[str, Any]:
    return {
        "display_pass_code": profile.display_pass_code,
        "device_pin": profile.device_pin,
        "status": profile.status.value,
        "status_reason": profile.status_reason,
        "valid_until": profile.valid_until.isoformat(),
        "pv_status": profile.pv_status.value,
        "pv_valid_until": profile.pv_valid_until.isoformat() if profile.pv_valid_until else None,
        "qr_slip_version": profile.qr_slip_version,
    }


class LifecycleService:
    """Orchestrates cascading revocation, watchdog sweeps, QR sticky-slips, and batch renewal."""

    def __init__(
        self,
        *,
        audit_service: AuditService,
        identity_service: IdentityService,
        qr_signer: QrSlipSigner,
        vehicle_service: VehicleService | None = None,
        policy_service: PolicyGovernanceService | None = None,
        sync_orchestrator: AdmsSyncOrchestrator | None = None,
    ) -> None:
        self._audit_service = audit_service
        self._identity_service = identity_service
        self._qr_signer = qr_signer
        self._vehicle_service = vehicle_service
        self._policy_service = policy_service
        self._sync_orchestrator = sync_orchestrator

    async def _revoke_linked_standby_super_admins(
        self,
        session: AsyncSession,
        *,
        linked_identity_ids: set[UUID],
        now_utc: datetime,
    ) -> list[str]:
        if not linked_identity_ids:
            return []
        ops = (
            (
                await session.execute(
                    select(SystemOperator).where(
                        SystemOperator.is_device_super_admin.is_(True),
                        SystemOperator.linked_identity_id.in_(linked_identity_ids),
                    )
                )
            )
            .scalars()
            .all()
        )
        revoked: list[str] = []
        for op in ops:
            op.is_device_super_admin = False
            if self._sync_orchestrator is not None and op.device_pin is not None:
                await self._sync_orchestrator.revoke_operator_from_devices(
                    session,
                    operator=op,
                    keep_on_desks=bool(op.is_active and op.can_approve_passes),
                    now_utc=now_utc,
                )
            revoked.append(op.service_no)
        return revoked

    async def _cascade_owner_vehicles(
        self,
        session: AsyncSession,
        *,
        owner_identity_id: UUID,
        owner_display_pass_code: str,
        new_owner_status: IdentityStatus,
        now_utc: datetime,
    ) -> list[str]:
        if self._vehicle_service is not None:
            return await self._vehicle_service.cascade_owner_status_change(
                session,
                owner_identity_id=owner_identity_id,
                owner_display_pass_code=owner_display_pass_code,
                new_owner_status=new_owner_status,
                now_utc=now_utc,
            )
        return await cascade_owner_vehicles_in_session(
            session,
            owner_identity_id=owner_identity_id,
            owner_display_pass_code=owner_display_pass_code,
            new_owner_status=new_owner_status,
            now_utc=now_utc,
        )

    async def _reinstate_owner_vehicles(
        self,
        session: AsyncSession,
        *,
        owner_identity_id: UUID,
        today_ist: date,
        now_utc: datetime,
    ) -> list[str]:
        if self._vehicle_service is not None:
            return await self._vehicle_service.reinstate_owner_vehicles(
                session,
                owner_identity_id=owner_identity_id,
                today_ist=today_ist,
                now_utc=now_utc,
            )
        return await reinstate_owner_vehicles_in_session(
            session,
            owner_identity_id=owner_identity_id,
            today_ist=today_ist,
            now_utc=now_utc,
        )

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

    async def _build_edge_directives_for_identity(
        self,
        session: AsyncSession,
        profile: IdentityProfile,
        action: EdgeSyncAction,
    ) -> list[EdgeDeviceSyncDirective]:
        if profile.device_pin is None:
            return []
        stmt = (
            select(IdentityGatePermission)
            .where(
                IdentityGatePermission.identity_id == profile.id,
                IdentityGatePermission.is_allowed.is_(True),
            )
            .order_by(IdentityGatePermission.gate_id.asc())
        )
        allowed_rows = (await session.execute(stmt)).scalars().all()
        directives: list[EdgeDeviceSyncDirective] = []
        for perm in allowed_rows:
            preview = (
                profile.to_adms_userinfo_command(1)
                if action is EdgeSyncAction.UPSERT_USERINFO
                else profile.to_adms_delete_userinfo_command(1)
            )
            directives.append(
                EdgeDeviceSyncDirective(
                    identity_id=profile.id,
                    display_pass_code=profile.display_pass_code,
                    device_pin=profile.device_pin,
                    gate_id=perm.gate_id,
                    action=action,
                    adms_command_preview=preview,
                )
            )
        return directives

    async def _has_active_valid_sponsor(
        self,
        session: AsyncSession,
        *,
        child_id: UUID,
        excluded_sponsor_id: UUID | None,
        today_ist: date,
    ) -> bool:
        stmt = (
            select(IdentitySponsorLink.id)
            .join(IdentityProfile, IdentityProfile.id == IdentitySponsorLink.sponsor_identity_id)
            .where(
                IdentitySponsorLink.child_identity_id == child_id,
                IdentitySponsorLink.is_active.is_(True),
                IdentityProfile.status == IdentityStatus.ACTIVE,
                IdentityProfile.valid_until >= today_ist,
            )
        )
        if excluded_sponsor_id is not None:
            stmt = stmt.where(IdentitySponsorLink.sponsor_identity_id != excluded_sponsor_id)
        return (await session.execute(stmt.limit(1))).scalar_one_or_none() is not None

    async def _reinstate_identity_and_children(
        self,
        session: AsyncSession,
        *,
        target: IdentityProfile,
        payload: IdentityStatusChangeRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
        today_ist: date,
        now_ist: datetime,
        now_utc: datetime,
    ) -> CascadingStatusChangeResponse:
        if target.status in {
            IdentityStatus.POSTED_OUT,
            IdentityStatus.SOFT_DELETED,
            IdentityStatus.EXPIRED,
        }:
            raise IdentityConflictError(
                f"Identity {target.display_pass_code} is {target.status.value} and cannot be "
                "directly reinstated; explicit renewal or re-enrollment is required"
            )
        if target.valid_until < today_ist:
            raise IdentityConflictError(
                f"Identity {target.display_pass_code} expired on {target.valid_until.isoformat()} "
                "and cannot be reinstated without pass renewal"
            )
        if _is_pv_expired(target, today_ist):
            raise IdentityConflictError(
                f"Identity {target.display_pass_code} has expired Police Verification and "
                "cannot be reinstated"
            )

        previous_status = target.status
        before_state = _lifecycle_snapshot(target)

        target.status = IdentityStatus.ACTIVE
        target.status_reason = StatusTransitionReason.MANUAL_REINSTATEMENT.value
        target.status_changed_at = now_ist
        target.updated_at = now_utc

        edge_directives = await self._build_edge_directives_for_identity(
            session,
            target,
            EdgeSyncAction.UPSERT_USERINFO,
        )
        reinstated_vehicles = await self._reinstate_owner_vehicles(
            session,
            owner_identity_id=target.id,
            today_ist=today_ist,
            now_utc=now_utc,
        )
        cascaded_children: list[CascadedChildSummary] = []

        expected_cascade_reason = (
            f"{StatusTransitionReason.SPONSOR_SUSPENDED.value}:{target.display_pass_code}"
        )
        child_stmt = (
            select(IdentityProfile)
            .join(IdentitySponsorLink, IdentitySponsorLink.child_identity_id == IdentityProfile.id)
            .where(
                IdentitySponsorLink.sponsor_identity_id == target.id,
                IdentitySponsorLink.is_active.is_(True),
            )
            .order_by(IdentityProfile.display_pass_code.asc())
        )
        children = (await session.execute(child_stmt)).scalars().all()
        for child in children:
            if (
                child.status is not IdentityStatus.SUSPENDED
                or child.status_reason != expected_cascade_reason
                or child.valid_until < today_ist
                or _is_pv_expired(child, today_ist)
            ):
                continue
            prev_child_status = child.status
            child.status = IdentityStatus.ACTIVE
            child.status_reason = StatusTransitionReason.SPONSOR_REINSTATED.value
            child.status_changed_at = now_ist
            child.updated_at = now_utc
            reinstated_vehicles.extend(
                await self._reinstate_owner_vehicles(
                    session,
                    owner_identity_id=child.id,
                    today_ist=today_ist,
                    now_utc=now_utc,
                )
            )
            cascaded_children.append(
                CascadedChildSummary(
                    identity_id=child.id,
                    display_pass_code=child.display_pass_code,
                    category=child.category,
                    previous_status=prev_child_status,
                    new_status=IdentityStatus.ACTIVE,
                    status_reason=StatusTransitionReason.SPONSOR_REINSTATED.value,
                )
            )
            edge_directives.extend(
                await self._build_edge_directives_for_identity(
                    session,
                    child,
                    EdgeSyncAction.UPSERT_USERINFO,
                )
            )

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="IDENTITY_STATUS_REINSTATED",
            target_type="identities",
            target_id=target.display_pass_code,
            before_state=before_state,
            after_state={
                **_lifecycle_snapshot(target),
                "reason_note": payload.reason_note,
                "reinstated_children": [c.display_pass_code for c in cascaded_children],
                "reinstated_vehicles": reinstated_vehicles,
            },
            approver_stamp=approver_stamp,
        )
        await session.commit()
        return CascadingStatusChangeResponse(
            target_identity_id=target.id,
            display_pass_code=target.display_pass_code,
            previous_status=previous_status,
            new_status=target.status,
            cascaded_children=cascaded_children,
            spared_multi_sponsor_servants=[],
            edge_directives=edge_directives,
        )

    async def change_identity_status(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
        payload: IdentityStatusChangeRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> CascadingStatusChangeResponse:
        """Transition identity status with multi-house servant guard and edge sync directives."""
        target = await self._get_identity_or_404(session, identity_id)
        today_ist = datetime.now(_IST_TZ).date()
        now_ist = datetime.now(_IST_TZ)
        now_utc = datetime.now(UTC)

        if payload.new_status is IdentityStatus.ACTIVE:
            return await self._reinstate_identity_and_children(
                session,
                target=target,
                payload=payload,
                principal=principal,
                approver_stamp=approver_stamp,
                today_ist=today_ist,
                now_ist=now_ist,
                now_utc=now_utc,
            )

        previous_status = target.status
        before_state = _lifecycle_snapshot(target)

        reason_by_status = {
            IdentityStatus.SUSPENDED: StatusTransitionReason.MANUAL_SUSPENSION.value,
            IdentityStatus.POSTED_OUT: StatusTransitionReason.SPONSOR_POSTED_OUT.value,
            IdentityStatus.SOFT_DELETED: StatusTransitionReason.MANUAL_REVOCATION.value,
        }
        target.status = payload.new_status
        target.status_reason = reason_by_status[payload.new_status]
        target.status_changed_at = now_ist
        target.updated_at = now_utc

        edge_directives = await self._build_edge_directives_for_identity(
            session,
            target,
            EdgeSyncAction.DELETE_USERINFO,
        )
        cascaded_vehicles = await self._cascade_owner_vehicles(
            session,
            owner_identity_id=target.id,
            owner_display_pass_code=target.display_pass_code,
            new_owner_status=payload.new_status,
            now_utc=now_utc,
        )

        if payload.new_status is IdentityStatus.POSTED_OUT:
            target_links = (
                (
                    await session.execute(
                        select(IdentitySponsorLink).where(
                            IdentitySponsorLink.sponsor_identity_id == target.id,
                            IdentitySponsorLink.is_active.is_(True),
                        )
                    )
                )
                .scalars()
                .all()
            )
            for link in target_links:
                link.is_active = False
            await session.flush()

        cascaded_children: list[CascadedChildSummary] = []
        spared_servants: list[str] = []
        spared_seen: set[str] = set()
        visited_sponsors: set[UUID] = {target.id}
        queue: deque[tuple[IdentityProfile, IdentityStatus, bool]] = deque(
            [(target, payload.new_status, payload.new_status is IdentityStatus.POSTED_OUT)]
        )

        while queue:
            sponsor_profile, trigger_status, include_inactive_from_posted = queue.popleft()
            child_stmt = (
                select(IdentityProfile)
                .join(
                    IdentitySponsorLink,
                    IdentitySponsorLink.child_identity_id == IdentityProfile.id,
                )
                .where(IdentitySponsorLink.sponsor_identity_id == sponsor_profile.id)
                .order_by(IdentityProfile.display_pass_code.asc())
            )
            if not include_inactive_from_posted:
                child_stmt = child_stmt.where(IdentitySponsorLink.is_active.is_(True))

            children = (await session.execute(child_stmt)).scalars().all()
            for child in children:
                if child.status is not IdentityStatus.ACTIVE:
                    continue
                has_other_sponsor = await self._has_active_valid_sponsor(
                    session,
                    child_id=child.id,
                    excluded_sponsor_id=sponsor_profile.id,
                    today_ist=today_ist,
                )
                if child.category is StationCategory.DOMESTIC_SERVANT and has_other_sponsor:
                    if child.display_pass_code not in spared_seen:
                        spared_seen.add(child.display_pass_code)
                        spared_servants.append(child.display_pass_code)
                    continue
                if has_other_sponsor:
                    continue

                prev_child_status = child.status
                cascade_reason = (
                    f"SPONSOR_{trigger_status.value}:{sponsor_profile.display_pass_code}"
                )
                child.status = IdentityStatus.SUSPENDED
                child.status_reason = cascade_reason
                child.status_changed_at = now_ist
                child.updated_at = now_utc
                cascaded_vehicles.extend(
                    await self._cascade_owner_vehicles(
                        session,
                        owner_identity_id=child.id,
                        owner_display_pass_code=child.display_pass_code,
                        new_owner_status=IdentityStatus.SUSPENDED,
                        now_utc=now_utc,
                    )
                )

                cascaded_children.append(
                    CascadedChildSummary(
                        identity_id=child.id,
                        display_pass_code=child.display_pass_code,
                        category=child.category,
                        previous_status=prev_child_status,
                        new_status=IdentityStatus.SUSPENDED,
                        status_reason=cascade_reason,
                    )
                )
                edge_directives.extend(
                    await self._build_edge_directives_for_identity(
                        session,
                        child,
                        EdgeSyncAction.DELETE_USERINFO,
                    )
                )
                if child.id not in visited_sponsors:
                    visited_sponsors.add(child.id)
                    queue.append((child, IdentityStatus.SUSPENDED, False))

        revoked_standby_admins = await self._revoke_linked_standby_super_admins(
            session,
            linked_identity_ids={target.id, *(c.identity_id for c in cascaded_children)},
            now_utc=now_utc,
        )

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type=f"IDENTITY_STATUS_{payload.new_status.value}",
            target_type="identities",
            target_id=target.display_pass_code,
            before_state=before_state,
            after_state={
                **_lifecycle_snapshot(target),
                "reason_note": payload.reason_note,
                "cascaded_children": [c.display_pass_code for c in cascaded_children],
                "cascaded_vehicles": cascaded_vehicles,
                "spared_multi_sponsor_servants": spared_servants,
                "revoked_standby_super_admins": revoked_standby_admins,
            },
            approver_stamp=approver_stamp,
        )
        await session.commit()
        return CascadingStatusChangeResponse(
            target_identity_id=target.id,
            display_pass_code=target.display_pass_code,
            previous_status=previous_status,
            new_status=target.status,
            cascaded_children=cascaded_children,
            spared_multi_sponsor_servants=spared_servants,
            edge_directives=edge_directives,
        )

    async def remove_servant_sponsor_link(
        self,
        session: AsyncSession,
        *,
        servant_id: UUID,
        sponsor_id: UUID,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> CascadingStatusChangeResponse:
        """Unlink one sponsor from a domestic servant and suspend only if 0 active sponsors stay."""
        servant = await self._get_identity_or_404(session, servant_id)
        if servant.category is not StationCategory.DOMESTIC_SERVANT:
            raise IdentityValidationError(
                "Sponsor unlinking is supported only for DOMESTIC_SERVANT identities"
            )

        link = (
            await session.execute(
                select(IdentitySponsorLink)
                .where(
                    IdentitySponsorLink.child_identity_id == servant_id,
                    IdentitySponsorLink.sponsor_identity_id == sponsor_id,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if link is None:
            raise IdentityNotFoundError(
                f"Sponsor link between servant {servant_id} and sponsor {sponsor_id} not found"
            )
        if not link.is_active:
            raise IdentityConflictError(
                f"Sponsor link between servant {servant.display_pass_code} and {sponsor_id} "
                "is already inactive"
            )

        today_ist = datetime.now(_IST_TZ).date()
        now_ist = datetime.now(_IST_TZ)
        now_utc = datetime.now(UTC)
        previous_status = servant.status
        before_state = {**_lifecycle_snapshot(servant), "unlinked_sponsor_id": str(sponsor_id)}

        link.is_active = False
        await session.flush()

        has_remaining = await self._has_active_valid_sponsor(
            session,
            child_id=servant.id,
            excluded_sponsor_id=None,
            today_ist=today_ist,
        )

        edge_directives: list[EdgeDeviceSyncDirective] = []
        spared_servants: list[str] = []
        if not has_remaining and servant.status is IdentityStatus.ACTIVE:
            servant.status = IdentityStatus.SUSPENDED
            servant.status_reason = StatusTransitionReason.SPONSOR_UNLINKED_LAST.value
            servant.status_changed_at = now_ist
            servant.updated_at = now_utc
            edge_directives = await self._build_edge_directives_for_identity(
                session,
                servant,
                EdgeSyncAction.DELETE_USERINFO,
            )
        elif servant.status is IdentityStatus.ACTIVE:
            spared_servants.append(servant.display_pass_code)

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="SERVANT_SPONSOR_UNLINKED",
            target_type="identities",
            target_id=servant.display_pass_code,
            before_state=before_state,
            after_state={
                **_lifecycle_snapshot(servant),
                "remaining_active_sponsor": has_remaining,
            },
            approver_stamp=approver_stamp,
        )
        await session.commit()
        return CascadingStatusChangeResponse(
            target_identity_id=servant.id,
            display_pass_code=servant.display_pass_code,
            previous_status=previous_status,
            new_status=servant.status,
            cascaded_children=[],
            spared_multi_sponsor_servants=spared_servants,
            edge_directives=edge_directives,
        )

    async def run_expiry_and_pv_sweep(
        self,
        session: AsyncSession,
        *,
        as_of_date: date | None = None,
        actor_service_no: str = "SYSTEM_WATCHDOG",
        actor_role: str = "SYSTEM",
        actor_id: UUID | None = None,
        approver_stamp: ApproverStampRecord | None = None,
    ) -> ExpirySweepResponse:
        """Soft-delete expired passes and suspend expired provisional Police Verifications."""
        effective_date = as_of_date or datetime.now(_IST_TZ).date()
        now_ist = datetime.now(_IST_TZ)
        now_utc = datetime.now(UTC)

        expired_stmt = (
            select(IdentityProfile)
            .where(
                IdentityProfile.status.in_([IdentityStatus.ACTIVE, IdentityStatus.SUSPENDED]),
                IdentityProfile.valid_until < effective_date,
            )
            .order_by(IdentityProfile.display_pass_code.asc())
        )
        expired_profiles = (await session.execute(expired_stmt)).scalars().all()

        soft_deleted_codes: list[str] = []
        cascaded_vehicles: list[str] = []
        edge_directives: list[EdgeDeviceSyncDirective] = []
        for profile in expired_profiles:
            profile.status = IdentityStatus.SOFT_DELETED
            profile.status_reason = StatusTransitionReason.VALIDITY_EXPIRED_SOFT_DELETE.value
            profile.status_changed_at = now_ist
            profile.updated_at = now_utc
            soft_deleted_codes.append(profile.display_pass_code)
            cascaded_vehicles.extend(
                await self._cascade_owner_vehicles(
                    session,
                    owner_identity_id=profile.id,
                    owner_display_pass_code=profile.display_pass_code,
                    new_owner_status=IdentityStatus.SOFT_DELETED,
                    now_utc=now_utc,
                )
            )
            edge_directives.extend(
                await self._build_edge_directives_for_identity(
                    session,
                    profile,
                    EdgeSyncAction.DELETE_USERINFO,
                )
            )
        await session.flush()

        pv_stmt = (
            select(IdentityProfile)
            .where(
                IdentityProfile.status == IdentityStatus.ACTIVE,
                IdentityProfile.pv_status == PoliceVerificationStatus.PROVISIONAL_ONLINE,
                IdentityProfile.pv_valid_until.is_not(None),
                IdentityProfile.pv_valid_until < effective_date,
            )
            .order_by(IdentityProfile.display_pass_code.asc())
        )
        pv_expired_profiles = (await session.execute(pv_stmt)).scalars().all()

        pv_expired_codes: list[str] = []
        for profile in pv_expired_profiles:
            profile.status = IdentityStatus.SUSPENDED
            profile.status_reason = StatusTransitionReason.PV_GRACE_EXPIRED.value
            profile.status_changed_at = now_ist
            profile.updated_at = now_utc
            pv_expired_codes.append(profile.display_pass_code)
            cascaded_vehicles.extend(
                await self._cascade_owner_vehicles(
                    session,
                    owner_identity_id=profile.id,
                    owner_display_pass_code=profile.display_pass_code,
                    new_owner_status=IdentityStatus.SUSPENDED,
                    now_utc=now_utc,
                )
            )
            edge_directives.extend(
                await self._build_edge_directives_for_identity(
                    session,
                    profile,
                    EdgeSyncAction.DELETE_USERINFO,
                )
            )

        expired_vehicles: list[str] = []
        if self._vehicle_service is not None:
            expired_vehicles = await self._vehicle_service.sweep_expired_vehicles(
                session,
                effective_date=effective_date,
                now_utc=now_utc,
            )

        # Auto-revoke expired standby Device Super Admins or linked identities that expired
        expired_id_set = {p.id for p in expired_profiles}
        standby_candidates = (
            (
                await session.execute(
                    select(SystemOperator).where(
                        SystemOperator.is_device_super_admin.is_(True),
                        or_(
                            SystemOperator.device_admin_valid_until < effective_date,
                            SystemOperator.linked_identity_id.in_(expired_id_set)
                            if expired_id_set
                            else SystemOperator.device_admin_valid_until < effective_date,
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        revoked_standby_admins: list[str] = []
        for op in standby_candidates:
            op.is_device_super_admin = False
            if self._sync_orchestrator is not None and op.device_pin is not None:
                await self._sync_orchestrator.revoke_operator_from_devices(
                    session,
                    operator=op,
                    keep_on_desks=bool(op.is_active and op.can_approve_passes),
                    now_utc=now_utc,
                )
            revoked_standby_admins.append(op.service_no)

        rfid_sweep = await unlink_expired_visitor_rfid_cards_in_session(
            session,
            as_of_time=(
                datetime.combine(effective_date, time(0, 0), tzinfo=_IST_TZ).astimezone(UTC)
                if as_of_date is not None and effective_date != now_ist.date()
                else now_utc
            ),
            commit=False,
        )

        await self._audit_service.record_event(
            session,
            actor_id=actor_id,
            actor_service_no=actor_service_no,
            actor_role=actor_role,
            action_type="LIFECYCLE_EXPIRY_PV_SWEEP",
            target_type="identities",
            target_id=f"SWEEP:{effective_date.isoformat()}",
            after_state={
                "as_of_date": effective_date.isoformat(),
                "soft_deleted_pass_codes": soft_deleted_codes,
                "pv_expired_pass_codes": pv_expired_codes,
                "cascaded_vehicles": cascaded_vehicles,
                "expired_vehicles": expired_vehicles,
                "revoked_standby_super_admins": revoked_standby_admins,
                "visitor_rfid_cards_released": rfid_sweep.released_count,
                "visitor_passes_expired": rfid_sweep.expired_passes_closed,
                "edge_directive_count": len(edge_directives),
            },
            approver_stamp=approver_stamp,
        )
        await session.commit()
        return ExpirySweepResponse(
            as_of_date=effective_date,
            soft_deleted_pass_codes=soft_deleted_codes,
            pv_expired_pass_codes=pv_expired_codes,
            edge_directives=edge_directives,
        )

    async def issue_qr_slip(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
    ) -> QrStickySlipResponse:
        """Issue an offline HMAC-signed QR sticky-slip token for a biometric pass holder."""
        identity = await self._get_identity_or_404(session, identity_id)
        if identity.device_pin is None:
            raise IdentityValidationError(
                f"Identity {identity.display_pass_code} has no allocated hardware device_pin"
            )
        token = self._qr_signer.sign_slip(
            identity_id=identity.id,
            device_pin=identity.device_pin,
            display_pass_code=identity.display_pass_code,
            qr_slip_version=identity.qr_slip_version,
        )
        return QrStickySlipResponse(
            identity_id=identity.id,
            display_pass_code=identity.display_pass_code,
            device_pin=identity.device_pin,
            qr_slip_version=identity.qr_slip_version,
            valid_until=identity.valid_until,
            qr_token=token,
        )

    async def rotate_qr_slip(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> QrStickySlipResponse:
        """Increment qr_slip_version to invalidate lost physical stickers and issue a new slip."""
        identity = await self._get_identity_or_404(session, identity_id)
        if identity.device_pin is None:
            raise IdentityValidationError(
                f"Identity {identity.display_pass_code} has no allocated hardware device_pin"
            )
        before_state = {
            "display_pass_code": identity.display_pass_code,
            "qr_slip_version": identity.qr_slip_version,
        }
        identity.qr_slip_version += 1
        identity.updated_at = datetime.now(UTC)

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="QR_SLIP_ROTATED",
            target_type="identities",
            target_id=identity.display_pass_code,
            before_state=before_state,
            after_state={
                "display_pass_code": identity.display_pass_code,
                "qr_slip_version": identity.qr_slip_version,
            },
            approver_stamp=approver_stamp,
        )
        await session.commit()

        token = self._qr_signer.sign_slip(
            identity_id=identity.id,
            device_pin=identity.device_pin,
            display_pass_code=identity.display_pass_code,
            qr_slip_version=identity.qr_slip_version,
        )
        return QrStickySlipResponse(
            identity_id=identity.id,
            display_pass_code=identity.display_pass_code,
            device_pin=identity.device_pin,
            qr_slip_version=identity.qr_slip_version,
            valid_until=identity.valid_until,
            qr_token=token,
        )

    def _assert_claims_match_profile(
        self,
        claims: QrSlipClaims,
        profile: IdentityProfile,
    ) -> None:
        if claims.qr_slip_version != profile.qr_slip_version:
            raise InvalidQrSlipError(
                f"QR sticky-slip version {claims.qr_slip_version} has been rotated "
                f"(live v{profile.qr_slip_version})"
            )
        if (
            profile.device_pin is None
            or claims.device_pin != profile.device_pin
            or claims.display_pass_code != profile.display_pass_code
        ):
            raise InvalidQrSlipError("QR sticky-slip claims do not match live identity record")

    async def resolve_qr_slip(
        self,
        session: AsyncSession,
        *,
        qr_token: str,
    ) -> IdentityDetailResponse:
        """Verify QR sticky-slip HMAC and version, returning full IdentityDetailResponse."""
        claims = self._qr_signer.verify_token(qr_token)
        stmt = select(IdentityProfile).where(IdentityProfile.id == claims.identity_id).limit(1)
        profile = (await session.execute(stmt)).scalar_one_or_none()
        if profile is None:
            raise InvalidQrSlipError("QR sticky-slip references unknown identity")
        self._assert_claims_match_profile(claims, profile)
        return await self._identity_service.get_identity(session, profile.id)

    async def batch_renew_passes(
        self,
        session: AsyncSession,
        *,
        payload: BatchQrRenewRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> BatchQrRenewResponse:
        """Atomically renew up to 100 passes under one live biometric Approver Ticket."""
        parsed_claims: list[QrSlipClaims] = [
            self._qr_signer.verify_token(token) for token in payload.qr_tokens
        ]

        ordered_ids: list[UUID] = []
        seen_ids: set[UUID] = set()
        for claim in parsed_claims:
            if claim.identity_id not in seen_ids:
                seen_ids.add(claim.identity_id)
                ordered_ids.append(claim.identity_id)
        for uid in payload.identity_ids:
            if uid not in seen_ids:
                seen_ids.add(uid)
                ordered_ids.append(uid)

        rows = (
            (
                await session.execute(
                    select(IdentityProfile).where(IdentityProfile.id.in_(ordered_ids))
                )
            )
            .scalars()
            .all()
        )
        profiles_by_id = {row.id: row for row in rows}

        for claim in parsed_claims:
            profile = profiles_by_id.get(claim.identity_id)
            if profile is None:
                raise InvalidQrSlipError("QR sticky-slip references unknown identity")
            self._assert_claims_match_profile(claim, profile)

        ordered_profiles: list[IdentityProfile] = []
        for uid in ordered_ids:
            profile = profiles_by_id.get(uid)
            if profile is None:
                raise IdentityNotFoundError(f"Identity {uid} not found")
            ordered_profiles.append(profile)

        today_ist = datetime.now(_IST_TZ).date()
        now_ist = datetime.now(_IST_TZ)
        now_utc = datetime.now(UTC)
        active_policy = (
            await self._policy_service.get_active_policy(session)
            if self._policy_service is not None
            else None
        )

        # Validate the entire batch atomically before mutating any row.
        for profile in ordered_profiles:
            if payload.new_valid_until < profile.valid_from:
                raise IdentityValidationError(
                    f"new_valid_until {payload.new_valid_until.isoformat()} is earlier than "
                    f"{profile.display_pass_code} valid_from {profile.valid_from.isoformat()}"
                )
            if payload.new_valid_until < today_ist:
                raise IdentityValidationError(
                    f"new_valid_until {payload.new_valid_until.isoformat()} cannot be in the past"
                )
            anchor_date = max(profile.valid_from, today_ist)
            span_days = (payload.new_valid_until - anchor_date).days
            if span_days > _MAX_RENEWAL_SPAN_DAYS:
                raise IdentityValidationError(
                    f"Renewal span for {profile.display_pass_code} exceeds "
                    f"{_MAX_RENEWAL_SPAN_DAYS} days (5 years)"
                )
            if active_policy is not None:
                cat_max = active_policy.max_validity_days_by_category.get(profile.category.value)
                if cat_max is not None and span_days > cat_max:
                    raise IdentityValidationError(
                        f"Renewal span ({span_days} days) for {profile.display_pass_code} "
                        f"exceeds policy max {cat_max} days for {profile.category.value}"
                    )
            if profile.status is IdentityStatus.POSTED_OUT:
                raise IdentityConflictError(
                    f"Cannot renew {profile.display_pass_code}: identity is POSTED_OUT"
                )
            if (
                profile.status is IdentityStatus.SUSPENDED
                and profile.status_reason == StatusTransitionReason.MANUAL_SUSPENSION.value
            ):
                raise IdentityConflictError(
                    f"Cannot batch-renew {profile.display_pass_code}: identity is under "
                    "MANUAL_SUSPENSION"
                )

            sponsor_rows = (
                await session.execute(
                    select(IdentitySponsorLink, IdentityProfile)
                    .join(
                        IdentityProfile,
                        IdentityProfile.id == IdentitySponsorLink.sponsor_identity_id,
                    )
                    .where(IdentitySponsorLink.child_identity_id == profile.id)
                )
            ).all()
            if sponsor_rows:
                has_active_sponsor = any(
                    link.is_active
                    and sponsor.status is IdentityStatus.ACTIVE
                    and sponsor.valid_until >= today_ist
                    for link, sponsor in sponsor_rows
                )
                if not has_active_sponsor:
                    raise IdentityConflictError(
                        f"Cannot renew {profile.display_pass_code}: sponsor is POSTED_OUT, "
                        "SUSPENDED, or expired"
                    )

            eff_pv_status = (
                payload.pv_status if payload.pv_status is not None else profile.pv_status
            )
            eff_pv_until = (
                payload.pv_valid_until
                if payload.pv_valid_until is not None
                else profile.pv_valid_until
            )
            if (
                active_policy is not None
                and eff_pv_status is PoliceVerificationStatus.PROVISIONAL_ONLINE
            ):
                if not active_policy.provisional_pv_allowed:
                    raise IdentityValidationError(
                        "Provisional online police verification is disabled by active policy"
                    )
                max_pv_date = today_ist + timedelta(days=active_policy.provisional_pv_grace_days)
                if eff_pv_until is not None and eff_pv_until > max_pv_date:
                    raise IdentityValidationError(
                        f"Provisional pv_valid_until cannot exceed "
                        f"{active_policy.provisional_pv_grace_days} grace days"
                    )
            if (
                profile.status is IdentityStatus.SUSPENDED
                and profile.status_reason == StatusTransitionReason.PV_GRACE_EXPIRED.value
                and (
                    (payload.pv_status is None and payload.pv_valid_until is None)
                    or eff_pv_status is PoliceVerificationStatus.EXPIRED
                    or (
                        eff_pv_status is PoliceVerificationStatus.PROVISIONAL_ONLINE
                        and (eff_pv_until is None or eff_pv_until < today_ist)
                    )
                )
            ):
                raise IdentityValidationError(
                    f"Cannot renew PV_GRACE_EXPIRED pass {profile.display_pass_code} "
                    "without updated Police Verification"
                )

        stamp_dict = scrub_value(approver_stamp.model_dump(mode="json"))
        renewed_codes: list[str] = []
        edge_directives: list[EdgeDeviceSyncDirective] = []
        before_summary: dict[str, Any] = {}
        after_summary: dict[str, Any] = {}

        for profile in ordered_profiles:
            before_summary[profile.display_pass_code] = _lifecycle_snapshot(profile)
            profile.valid_until = payload.new_valid_until
            if payload.new_valid_until_time is not None:
                profile.valid_until_time = parse_time_24h_to_time(
                    payload.new_valid_until_time,
                    default=getattr(profile, "valid_until_time", None) or time(23, 59),
                )
            if payload.pv_status is not None:
                profile.pv_status = payload.pv_status
            if payload.pv_reference_no is not None:
                profile.pv_reference_no = payload.pv_reference_no
            if payload.pv_valid_until is not None:
                profile.pv_valid_until = payload.pv_valid_until

            profile.status = IdentityStatus.ACTIVE
            profile.status_reason = StatusTransitionReason.PASS_RENEWED.value
            profile.status_changed_at = now_ist

            # Stamp only last_renewal_approver_stamp; created_approver_stamp stays immutable.
            profile.last_renewal_approver_stamp = stamp_dict
            profile.updated_at = now_utc
            await self._reinstate_owner_vehicles(
                session,
                owner_identity_id=profile.id,
                today_ist=today_ist,
                now_utc=now_utc,
            )

            renewed_codes.append(profile.display_pass_code)
            after_summary[profile.display_pass_code] = _lifecycle_snapshot(profile)
            edge_directives.extend(
                await self._build_edge_directives_for_identity(
                    session,
                    profile,
                    EdgeSyncAction.UPSERT_USERINFO,
                )
            )

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="BATCH_QR_PASS_RENEWED",
            target_type="identities",
            target_id=f"BATCH:{len(renewed_codes)}",
            before_state=before_summary,
            after_state=after_summary,
            approver_stamp=approver_stamp,
        )
        await session.commit()

        return BatchQrRenewResponse(
            renewed_count=len(renewed_codes),
            renewed_pass_codes=renewed_codes,
            approver_stamp=approver_stamp,
            edge_directives=edge_directives,
        )

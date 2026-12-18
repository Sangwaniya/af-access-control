"""Live base presence matrix, overstay watchdog, manual checkout, and command reports."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.logging_guard import scrub_value
from core_server.models.device import DeviceRecord, GateAccessWindow
from core_server.models.identity import IdentityGatePermission, IdentityProfile
from core_server.models.policy_governance import StationPolicyVersion
from core_server.models.transaction import GateTransaction
from core_server.models.vehicle import VehicleGateLog, VehicleRecord
from core_server.models.visitor_rfid import VisitorPass
from core_server.models.watchdog_alert import SecurityWatchdogAlert
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.services.audit_service import AuditService
from core_server.services.export_service import (
    build_tabular_docx_bytes,
    build_tabular_pdf_bytes,
    build_tabular_xlsx_bytes,
)
from core_server.services.live_event_bus import LiveEventBus
from core_server.services.policy_governance_service import (
    CapabilityDeniedError,
    PolicyGovernanceService,
)
from core_server.services.transaction_logger import TransactionLogger
from core_server.services.vehicle_service import evaluate_vehicle_compliance
from core_server.services.visitor_service import (
    VisitorConflictError,
    VisitorNotFoundError,
    VisitorService,
    VisitorValidationError,
)
from shared_contracts.enums import (
    AlertSeverity,
    AlertStatus,
    ComplianceAlertTier,
    IdentityStatus,
    LaneType,
    ManualCheckoutSubjectKind,
    PresenceState,
    PunchDecision,
    ResidencyType,
    RoleCapabilityKey,
    SecurityZone,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VerificationMethod,
    VisitorPassStatus,
    WallEventKind,
    WatchdogAlertKind,
)
from shared_contracts.schemas import (
    ApproverStampRecord,
    CommandKpiDrilldownResponse,
    CommandLogSearchItem,
    DailyInOutReportResponse,
    EnteredNotExitedItem,
    GateLedVehicleBannerPayload,
    GateLiveTelemetryItem,
    GateWallLiveEvent,
    GateWallPersonnelBanner,
    LivePresenceSummaryResponse,
    LivingInCutoffUpdateRequest,
    LivingInLeaveRequest,
    LivingInManualPresenceRequest,
    LivingInPersonItem,
    LivingInTrackerResponse,
    ManualCheckoutRequest,
    ManualCheckoutResponse,
    StationPolicyPayload,
    UnitAttendanceBucket,
    VisitorPassCheckoutRequest,
    WatchdogAlertResponse,
    WatchdogSweepRequest,
    ZoneOccupancyItem,
    parse_time_24h_to_time,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_DENIED_DECISIONS = frozenset(
    {
        PunchDecision.DENIED_TIME_WINDOW,
        PunchDecision.DENIED_GATE_UNAUTHORIZED,
        PunchDecision.DENIED_EXPIRED,
        PunchDecision.DENIED_SUSPENDED,
    }
)


def format_manual_actor_label(actor: OperatorPrincipal) -> str:
    """Build clean rank + full name + service number attribution for manual actions."""
    rank_part = f"{actor.rank.strip()} " if actor.rank and actor.rank.strip() else ""
    return f"Manual by {rank_part}{actor.full_name.strip()} ({actor.service_no})"


def format_manual_action_by(
    snapshot: dict[str, Any] | None,
    *,
    verify_method: VerificationMethod,
) -> str | None:
    """Extract normalized 'Manual by ...' attribution from a transaction lineage snapshot."""
    if snapshot:
        explicit = snapshot.get("manual_action_by")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        manual_svc = snapshot.get("manual_checkout_by") or snapshot.get("manual_rollcall_by")
        if isinstance(manual_svc, str) and manual_svc.strip():
            rank = str(snapshot.get("actor_rank") or "").strip()
            name = str(snapshot.get("actor_full_name") or "").strip()
            rank_prefix = f"{rank} " if rank else ""
            name_prefix = f"{name} " if name else ""
            return f"Manual by {rank_prefix}{name_prefix}({manual_svc.strip()})".strip()
    if verify_method is VerificationMethod.SENTRY_OVERRIDE_BIO:
        return "Manual Sentry Action"
    return None


class CommandNotFoundError(LookupError):
    """Raised when a watchdog alert or manual checkout subject does not exist."""


class CommandConflictError(ValueError):
    """Raised when manual checkout or alert transition conflicts with current state."""


class CommandValidationError(ValueError):
    """Raised on invalid command query or manual checkout parameters."""


def _ensure_aware_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _ensure_aware_utc_opt(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return _ensure_aware_utc(dt)


def _input_dt_to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_IST_TZ).astimezone(UTC)
    return dt.astimezone(UTC)


def _format_approver_summary(stamp_json: dict[str, Any] | None) -> str:
    if not stamp_json:
        return "SYSTEM RECORD"
    stamp = ApproverStampRecord.model_validate(stamp_json)
    return f"{stamp.approver_rank} {stamp.approver_full_name} ({stamp.approver_service_no})"


def _lane_for_vehicle_category(category: VehicleCategory) -> LaneType:
    if category is VehicleCategory.TWO_WHEELER:
        return LaneType.TWO_WHEELER
    if category in {VehicleCategory.HEAVY_COMMERCIAL, VehicleCategory.SCHOOL_BUS}:
        return LaneType.HEAVY_VEHICLE
    return LaneType.FOUR_WHEELER


def _is_living_in_on_leave(person: IdentityProfile, *, now_utc: datetime) -> bool:
    if person.leave_ignored_from is None or person.leave_ignored_until is None:
        return False
    start = _ensure_aware_utc(person.leave_ignored_from)
    end = _ensure_aware_utc(person.leave_ignored_until)
    return start <= now_utc <= end


def _is_living_in_overdue(
    person: IdentityProfile,
    *,
    now_utc: datetime,
    cutoff_time_ist: str,
) -> bool:
    if str(person.residency_type).upper() != ResidencyType.LIVING_IN_CPL_BELOW.value:
        return False
    if person.presence_state is not PresenceState.OUTSIDE:
        return False
    if _is_living_in_on_leave(person, now_utc=now_utc):
        return False
    cutoff_t = parse_time_24h_to_time(cutoff_time_ist, default=time(20, 0))
    now_ist = now_utc.astimezone(_IST_TZ)
    today_cutoff_ist = datetime.combine(now_ist.date(), cutoff_t, tzinfo=_IST_TZ)
    if now_ist >= today_cutoff_ist:
        return True
    last_punch = _ensure_aware_utc_opt(person.last_accepted_punch_at)
    if last_punch is not None:
        return last_punch.astimezone(_IST_TZ) < (today_cutoff_ist - timedelta(days=1))
    return False


class CommandWatchdogService:
    """Computes live base presence, automated overstay sweeps, manual checkout, and reports."""

    def __init__(
        self,
        *,
        audit_service: AuditService,
        tx_logger: TransactionLogger,
        visitor_service: VisitorService,
        live_event_bus: LiveEventBus,
        policy_service: PolicyGovernanceService | None = None,
    ) -> None:
        self._audit_service = audit_service
        self._tx_logger = tx_logger
        self._visitor_service = visitor_service
        self._live_event_bus = live_event_bus
        self._policy_service = policy_service

    def _to_alert_response(self, row: SecurityWatchdogAlert) -> WatchdogAlertResponse:
        return WatchdogAlertResponse(
            id=row.id,
            alert_kind=row.alert_kind,
            severity=row.severity,
            status=row.status,
            subject_kind=row.subject_kind,
            subject_id=row.subject_id,
            subject_code=row.subject_code,
            subject_display_name=row.subject_display_name,
            gate_id=row.gate_id,
            triggered_at=_ensure_aware_utc(row.triggered_at),
            detail_message=row.detail_message,
            acknowledged_by=row.acknowledged_by_service_no,
            resolved_at=_ensure_aware_utc_opt(row.resolved_at),
        )

    async def get_live_presence_summary(
        self,
        session: AsyncSession,
    ) -> LivePresenceSummaryResponse:
        """Aggregate real-time on-base presence across identities, visitors, vehicles, alerts."""
        now_utc = datetime.now(UTC)
        cutoff_time_ist = "20:00"
        if self._policy_service is not None:
            policy = await self._policy_service.get_active_policy(session)
            cutoff_time_ist = policy.living_in_cutoff_time_ist

        active_identities = (
            (
                await session.execute(
                    select(IdentityProfile).where(
                        IdentityProfile.status == IdentityStatus.ACTIVE,
                    )
                )
            )
            .scalars()
            .all()
        )
        inside_identities = [
            row for row in active_identities if row.presence_state == PresenceState.INSIDE
        ]
        by_category: dict[str, int] = {cat.value: 0 for cat in StationCategory}
        by_residency_inside: dict[str, int] = {res.value: 0 for res in ResidencyType}
        by_residency_total: dict[str, int] = {res.value: 0 for res in ResidencyType}
        quarter_residents = 0
        outside_workers = 0
        living_in_total = 0
        living_in_inside = 0
        living_in_outside = 0
        living_in_book_out = 0
        living_in_overdue_outside = 0
        living_in_on_leave_outside = 0

        for row in active_identities:
            res_key = str(row.residency_type).upper()
            by_residency_total[res_key] = by_residency_total.get(res_key, 0) + 1
            if res_key == ResidencyType.LIVING_IN_CPL_BELOW.value:
                living_in_total += 1
                if row.presence_state is PresenceState.INSIDE:
                    living_in_inside += 1
                else:
                    living_in_outside += 1
                    if _is_living_in_on_leave(row, now_utc=now_utc):
                        living_in_on_leave_outside += 1
                    else:
                        living_in_book_out += 1
                        if _is_living_in_overdue(
                            row, now_utc=now_utc, cutoff_time_ist=cutoff_time_ist
                        ):
                            living_in_overdue_outside += 1
            if row.presence_state is PresenceState.INSIDE:
                by_category[row.category.value] = by_category.get(row.category.value, 0) + 1
                by_residency_inside[res_key] = by_residency_inside.get(res_key, 0) + 1
                if res_key == ResidencyType.INSIDE_QUARTER.value:
                    quarter_residents += 1
                else:
                    outside_workers += 1

        active_visitors = (
            (
                await session.execute(
                    select(VisitorPass).where(
                        VisitorPass.status.in_(
                            [VisitorPassStatus.CHECKED_IN_ACTIVE, VisitorPassStatus.OVERSTAY_ALERT]
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        visitors_by_zone: dict[str, int] = {zone.value: 0 for zone in SecurityZone}
        for vp in active_visitors:
            visitors_by_zone[vp.assigned_zone.value] = (
                visitors_by_zone.get(vp.assigned_zone.value, 0) + 1
            )

        inside_vehicles = (
            (
                await session.execute(
                    select(VehicleRecord).where(
                        VehicleRecord.presence_state == PresenceState.INSIDE
                    )
                )
            )
            .scalars()
            .all()
        )
        vehicles_inside_count = len(inside_vehicles)

        open_alerts = (
            (
                await session.execute(
                    select(SecurityWatchdogAlert).where(
                        SecurityWatchdogAlert.status.in_(
                            [AlertStatus.OPEN, AlertStatus.ACKNOWLEDGED]
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        open_alerts_count = sum(1 for a in open_alerts if a.status == AlertStatus.OPEN)
        critical_alerts_count = sum(1 for a in open_alerts if a.severity == AlertSeverity.CRITICAL)

        def _zone_for_gate(gid: str | None) -> str:
            norm = (gid or "PASS_SECTION").strip().upper()
            if norm in {"G5_TECH", "G6_WELFARE", "G7_TARANG"}:
                return "ZONE_BC_TECHNICAL"
            if norm == "G4_KV_SCHOOL":
                return "SCHOOL_AMBER"
            return "ZONE_A_DOMESTIC"

        zone_defs = (
            ("ZONE_A_DOMESTIC", "Zone A · Domestic & Pass Section", "success"),
            ("SCHOOL_AMBER", "School Enclave · G4 KV / AF School", "warning"),
            ("ZONE_BC_TECHNICAL", "Zone B / C · Technical Area", "danger"),
        )
        zone_acc: dict[str, dict[str, int]] = {
            zid: {"people": 0, "visitors": 0, "vehicles": 0, "overstays": 0}
            for zid, _, _ in zone_defs
        }
        gate_order = (
            "G1_TRICHY",
            "G2_MAIN",
            "G3_KADAMPADI",
            "G4_KV_SCHOOL",
            "G5_TECH",
            "G6_WELFARE",
            "G7_TARANG",
            "PASS_SECTION",
        )
        gate_acc: dict[str, dict[str, int]] = {
            gid: {
                "entries": 0,
                "exits": 0,
                "inside": 0,
                "vehicles": 0,
                "active_frts": 0,
                "online_frts": 0,
            }
            for gid in gate_order
        }

        for row in inside_identities:
            gid = row.last_gate_id or "PASS_SECTION"
            zid = _zone_for_gate(gid)
            zone_acc[zid]["people"] += 1
            if gid in gate_acc:
                gate_acc[gid]["inside"] += 1

        for vp in active_visitors:
            zid = (
                "ZONE_BC_TECHNICAL"
                if vp.assigned_zone is SecurityZone.TECHNICAL_RED
                else "SCHOOL_AMBER"
                if vp.assigned_zone is SecurityZone.SCHOOL_AMBER
                else "ZONE_A_DOMESTIC"
            )
            zone_acc[zid]["visitors"] += 1
            if vp.checked_in_gate_id in gate_acc:
                gate_acc[vp.checked_in_gate_id]["inside"] += 1

        for veh in inside_vehicles:
            gid = veh.last_gate_id or "G2_MAIN"
            zid = _zone_for_gate(gid)
            zone_acc[zid]["vehicles"] += 1
            if gid in gate_acc:
                gate_acc[gid]["vehicles"] += 1

        for alert in open_alerts:
            zid = _zone_for_gate(alert.gate_id)
            zone_acc[zid]["overstays"] += 1

        devices = (await session.execute(select(DeviceRecord))).scalars().all()
        online_cutoff = now_utc - timedelta(minutes=3)
        for dev in devices:
            if dev.gate_id not in gate_acc:
                continue
            if dev.is_enabled:
                gate_acc[dev.gate_id]["active_frts"] += 1
                seen = _ensure_aware_utc_opt(dev.last_seen_at)
                if seen is not None and seen >= online_cutoff:
                    gate_acc[dev.gate_id]["online_frts"] += 1

        today_ist = now_utc.astimezone(_IST_TZ).date()
        start_today_utc = datetime.combine(
            today_ist,
            datetime.min.time(),
            tzinfo=_IST_TZ,
        ).astimezone(UTC)
        tx_rows = (
            await session.execute(
                select(GateTransaction.gate_id, GateTransaction.decision).where(
                    GateTransaction.event_time >= start_today_utc,
                    GateTransaction.decision.in_(
                        [PunchDecision.ACCEPTED_IN, PunchDecision.ACCEPTED_OUT]
                    ),
                )
            )
        ).all()
        for t_gate, t_dec in tx_rows:
            if t_gate not in gate_acc:
                continue
            if t_dec is PunchDecision.ACCEPTED_IN:
                gate_acc[t_gate]["entries"] += 1
            elif t_dec is PunchDecision.ACCEPTED_OUT:
                gate_acc[t_gate]["exits"] += 1

        zone_occupancy = {
            zid: ZoneOccupancyItem(
                zone_id=zid,
                label=zlabel,
                tone=ztone,
                people_inside=zone_acc[zid]["people"],
                visitors_inside=zone_acc[zid]["visitors"],
                vehicles_inside=zone_acc[zid]["vehicles"],
                total_inside=zone_acc[zid]["people"] + zone_acc[zid]["visitors"],
                overstays=zone_acc[zid]["overstays"],
            )
            for zid, zlabel, ztone in zone_defs
        }
        gate_occupancy = {
            gid: GateLiveTelemetryItem(
                gate_id=gid,
                entries_today=vals["entries"],
                exits_today=vals["exits"],
                inside_now=vals["inside"],
                vehicles_today=vals["vehicles"],
                active_frts=vals["active_frts"],
                online_frts=vals["online_frts"],
            )
            for gid, vals in gate_acc.items()
        }

        tech_still_not_out = await self._collect_tech_area_still_not_out(
            session,
            now_utc=now_utc,
        )

        return LivePresenceSummaryResponse(
            as_of_utc=now_utc,
            total_identities_inside=len(inside_identities),
            quarter_residents_inside=quarter_residents,
            outside_workers_inside=outside_workers,
            living_in_total=living_in_total,
            living_in_inside=living_in_inside,
            living_in_outside=living_in_outside,
            living_in_book_out=living_in_book_out,
            living_in_overdue_outside=living_in_overdue_outside,
            living_in_on_leave_outside=living_in_on_leave_outside,
            living_in_cutoff_time_ist=cutoff_time_ist,
            by_category_inside=by_category,
            by_residency_inside=by_residency_inside,
            by_residency_total=by_residency_total,
            active_visitors_inside=len(active_visitors),
            visitors_by_zone=visitors_by_zone,
            vehicles_inside=int(vehicles_inside_count),
            open_watchdog_alerts=int(open_alerts_count),
            critical_watchdog_alerts=int(critical_alerts_count),
            tech_area_still_not_out_count=len(tech_still_not_out),
            zone_occupancy=zone_occupancy,
            gate_occupancy=gate_occupancy,
        )

    async def _collect_tech_area_still_not_out(
        self,
        session: AsyncSession,
        *,
        now_utc: datetime,
        residency_type: str | None = None,
        unit_or_org: str | None = None,
    ) -> list[EnteredNotExitedItem]:
        """List expired-shift/pass Technical Area outsiders (excludes active 24h passes)."""
        now_ist = now_utc.astimezone(_IST_TZ)
        today_ist = now_ist.date()
        now_hm = now_ist.time().replace(second=0, microsecond=0)
        unit_filter = unit_or_org.strip().lower() if unit_or_org and unit_or_org.strip() else None
        res_filter = (
            residency_type.strip().upper() if residency_type and residency_type.strip() else None
        )

        def _is_24h(t_start: time | None, t_end: time | None) -> bool:
            s = t_start or time(0, 0)
            e = t_end or time(23, 59)
            return s <= time(0, 5) and e >= time(23, 55)

        out: list[EnteredNotExitedItem] = []

        id_stmt = select(IdentityProfile).where(
            IdentityProfile.presence_state == PresenceState.INSIDE,
            IdentityProfile.status != IdentityStatus.SOFT_DELETED,
            IdentityProfile.last_gate_id.in_(["G5_TECH", "G7_TARANG"]),
            IdentityProfile.residency_type != ResidencyType.INSIDE_QUARTER.value,
        )
        tech_identities = (await session.execute(id_stmt)).scalars().all()
        if tech_identities:
            id_list = [p.id for p in tech_identities]
            perms = (
                (
                    await session.execute(
                        select(IdentityGatePermission).where(
                            IdentityGatePermission.identity_id.in_(id_list),
                            IdentityGatePermission.gate_id.in_(["G5_TECH", "G7_TARANG"]),
                            IdentityGatePermission.is_allowed.is_(True),
                        )
                    )
                )
                .scalars()
                .all()
            )
            win_codes = [p.window_code for p in perms if p.window_code]
            win_map: dict[str, GateAccessWindow] = {}
            if win_codes:
                w_rows = (
                    (
                        await session.execute(
                            select(GateAccessWindow).where(
                                GateAccessWindow.window_code.in_(win_codes)
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                win_map = {w.window_code: w for w in w_rows}
            perm_by_pair: dict[tuple[UUID, str], GateAccessWindow | None] = {}
            for p in perms:
                win = win_map.get(p.window_code) if p.window_code else None
                perm_by_pair[(p.identity_id, p.gate_id)] = win

            for person in tech_identities:
                if res_filter and str(person.residency_type).upper() != res_filter:
                    continue
                if unit_filter and unit_filter not in (person.unit_or_org or "").lower():
                    continue
                p_from = getattr(person, "valid_from_time", None) or time(0, 0)
                p_until = getattr(person, "valid_until_time", None) or time(23, 59)
                gate_id = person.last_gate_id or "G5_TECH"
                win = perm_by_pair.get((person.id, gate_id))

                is_24h_pass = _is_24h(p_from, p_until) and (
                    win is None or _is_24h(win.start_time_ist, win.end_time_ist)
                )
                if (
                    person.status is IdentityStatus.ACTIVE
                    and person.valid_until >= today_ist
                    and is_24h_pass
                ):
                    continue

                date_expired = (
                    person.status is IdentityStatus.EXPIRED
                    or person.valid_until < today_ist
                    or (person.valid_until == today_ist and now_hm > p_until)
                )
                daily_time_expired = (not _is_24h(p_from, p_until)) and now_hm > p_until
                window_expired = False
                if win is not None and not _is_24h(win.start_time_ist, win.end_time_ist):
                    allowed_days = win.allowed_weekdays or []
                    window_expired = (today_ist.weekday() not in allowed_days) or (
                        now_hm > win.end_time_ist
                    )
                if not (date_expired or daily_time_expired or window_expired):
                    continue

                entered_at = _ensure_aware_utc_opt(person.last_accepted_punch_at) or now_utc
                duration_min = max(0, int((now_utc - entered_at).total_seconds() // 60))
                out.append(
                    EnteredNotExitedItem(
                        subject_kind=ManualCheckoutSubjectKind.IDENTITY,
                        subject_id=person.id,
                        identifier_code=person.display_pass_code,
                        display_name=person.full_name,
                        category_or_zone=person.category.value,
                        unit_or_host=person.unit_or_org,
                        residency_type=str(person.residency_type),
                        phone=person.phone,
                        quarter_or_address=person.quarter_or_address,
                        entered_at=entered_at,
                        gate_id=gate_id,
                        duration_inside_minutes=duration_min,
                        is_overstay=True,
                        is_still_not_out=True,
                        approved_by_summary=_format_approver_summary(person.created_approver_stamp),
                    )
                )

        if res_filter is None:
            vp_stmt = select(VisitorPass).where(
                VisitorPass.checked_out_at.is_(None),
                VisitorPass.status.in_(
                    [
                        VisitorPassStatus.CHECKED_IN_ACTIVE,
                        VisitorPassStatus.OVERSTAY_ALERT,
                        VisitorPassStatus.EXPIRED,
                    ]
                ),
            )
            for vp in (await session.execute(vp_stmt)).scalars().all():
                if (
                    vp.assigned_zone is not SecurityZone.TECHNICAL_RED
                    and vp.checked_in_gate_id not in {"G5_TECH", "G7_TARANG"}
                ):
                    continue
                if unit_filter and unit_filter not in vp.host_quarter_or_unit.lower():
                    continue
                vp_from = getattr(vp, "valid_from_time", None) or time(0, 0)
                vp_until = getattr(vp, "valid_until_time", None) or time(23, 59)
                vp_until_utc = _ensure_aware_utc(vp.valid_until)
                if _is_24h(vp_from, vp_until) and vp_until_utc >= now_utc:
                    continue
                expired_now = (
                    vp.status in {VisitorPassStatus.EXPIRED, VisitorPassStatus.OVERSTAY_ALERT}
                    or vp_until_utc < now_utc
                    or ((not _is_24h(vp_from, vp_until)) and now_hm > vp_until)
                )
                if not expired_now:
                    continue
                entered_at = _ensure_aware_utc(vp.valid_from)
                duration_min = max(0, int((now_utc - entered_at).total_seconds() // 60))
                out.append(
                    EnteredNotExitedItem(
                        subject_kind=ManualCheckoutSubjectKind.VISITOR_PASS,
                        subject_id=vp.id,
                        identifier_code=vp.pass_number,
                        display_name=vp.visitor_full_name,
                        category_or_zone=vp.assigned_zone.value,
                        unit_or_host=vp.host_quarter_or_unit,
                        residency_type=None,
                        phone=vp.visitor_phone,
                        quarter_or_address=vp.place_of_visit or vp.locality_summary,
                        entered_at=entered_at,
                        gate_id=vp.checked_in_gate_id,
                        duration_inside_minutes=duration_min,
                        is_overstay=True,
                        is_still_not_out=True,
                        approved_by_summary=_format_approver_summary(vp.created_approver_stamp),
                    )
                )

        out.sort(key=lambda item: (-item.duration_inside_minutes, item.display_name))
        return out

    async def list_entered_not_exited(
        self,
        session: AsyncSession,
        *,
        exclude_quarter_residents: bool = True,
        overstay_only: bool = False,
        category: StationCategory | None = None,
        residency_type: str | None = None,
        unit_or_org: str | None = None,
        gate_id: str | None = None,
        as_of_time: datetime | None = None,
    ) -> list[EnteredNotExitedItem]:
        """List all personnel, visitors, and vehicles inside base awaiting exit."""
        now_utc = _input_dt_to_utc(as_of_time) if as_of_time is not None else datetime.now(UTC)
        unit_filter = unit_or_org.strip().lower() if unit_or_org and unit_or_org.strip() else None
        gate_filter = gate_id.strip().upper() if gate_id and gate_id.strip() else None
        res_filter = (
            residency_type.strip().upper() if residency_type and residency_type.strip() else None
        )

        active_alert_pairs = set(
            (
                await session.execute(
                    select(
                        SecurityWatchdogAlert.subject_kind,
                        SecurityWatchdogAlert.subject_id,
                    ).where(
                        SecurityWatchdogAlert.status.in_(
                            [AlertStatus.OPEN, AlertStatus.ACKNOWLEDGED]
                        )
                    )
                )
            ).all()
        )
        alert_subjects = {(kind, sid) for kind, sid in active_alert_pairs}

        items: list[EnteredNotExitedItem] = []

        id_stmt = select(IdentityProfile).where(
            IdentityProfile.presence_state == PresenceState.INSIDE
        )
        if exclude_quarter_residents and res_filter != ResidencyType.INSIDE_QUARTER.value:
            id_stmt = id_stmt.where(
                IdentityProfile.residency_type != ResidencyType.INSIDE_QUARTER.value
            )
        if res_filter is not None:
            id_stmt = id_stmt.where(func.upper(IdentityProfile.residency_type) == res_filter)
        if category is not None:
            id_stmt = id_stmt.where(IdentityProfile.category == category)
        if gate_filter is not None:
            id_stmt = id_stmt.where(IdentityProfile.last_gate_id == gate_filter)
        identities = (await session.execute(id_stmt)).scalars().all()

        for person in identities:
            if unit_filter is not None:
                unit_haystack = (person.unit_or_org or "").lower()
                if unit_filter not in unit_haystack:
                    continue
            entered_at = _ensure_aware_utc(person.last_accepted_punch_at or person.created_at)
            duration_min = max(0, int((now_utc - entered_at).total_seconds() // 60))
            is_overstay = (ManualCheckoutSubjectKind.IDENTITY, person.id) in alert_subjects
            items.append(
                EnteredNotExitedItem(
                    subject_kind=ManualCheckoutSubjectKind.IDENTITY,
                    subject_id=person.id,
                    identifier_code=person.display_pass_code,
                    display_name=person.full_name,
                    category_or_zone=person.category.value,
                    unit_or_host=person.unit_or_org,
                    residency_type=str(person.residency_type),
                    phone=person.phone,
                    quarter_or_address=person.quarter_or_address,
                    leave_ignored_from=_ensure_aware_utc_opt(person.leave_ignored_from),
                    leave_ignored_until=_ensure_aware_utc_opt(person.leave_ignored_until),
                    leave_reason=person.leave_reason,
                    entered_at=entered_at,
                    gate_id=person.last_gate_id or "PASS_SECTION",
                    duration_inside_minutes=duration_min,
                    is_overstay=is_overstay,
                    approved_by_summary=_format_approver_summary(person.created_approver_stamp),
                )
            )

        if category is None and res_filter is None:
            vp_stmt = select(VisitorPass).where(
                VisitorPass.checked_out_at.is_(None),
                VisitorPass.status.in_(
                    [
                        VisitorPassStatus.CHECKED_IN_ACTIVE,
                        VisitorPassStatus.OVERSTAY_ALERT,
                        VisitorPassStatus.EXPIRED,
                    ]
                ),
            )
            if gate_filter is not None:
                vp_stmt = vp_stmt.where(VisitorPass.checked_in_gate_id == gate_filter)
            visitors = (await session.execute(vp_stmt)).scalars().all()
            for vp in visitors:
                if unit_filter is not None and unit_filter not in vp.host_quarter_or_unit.lower():
                    continue
                entered_at = _ensure_aware_utc(vp.valid_from)
                duration_min = max(0, int((now_utc - entered_at).total_seconds() // 60))
                still_not_out = (
                    vp.status in {VisitorPassStatus.OVERSTAY_ALERT, VisitorPassStatus.EXPIRED}
                    or _ensure_aware_utc(vp.valid_until) < now_utc
                )
                is_overstay = (
                    still_not_out
                    or (ManualCheckoutSubjectKind.VISITOR_PASS, vp.id) in alert_subjects
                )
                items.append(
                    EnteredNotExitedItem(
                        subject_kind=ManualCheckoutSubjectKind.VISITOR_PASS,
                        subject_id=vp.id,
                        identifier_code=vp.pass_number,
                        display_name=vp.visitor_full_name,
                        category_or_zone=vp.assigned_zone.value,
                        unit_or_host=vp.host_quarter_or_unit,
                        residency_type=None,
                        phone=vp.visitor_phone,
                        quarter_or_address=vp.place_of_visit or vp.locality_summary,
                        entered_at=entered_at,
                        gate_id=vp.checked_in_gate_id,
                        duration_inside_minutes=duration_min,
                        is_overstay=is_overstay,
                        is_still_not_out=still_not_out,
                        approved_by_summary=_format_approver_summary(vp.created_approver_stamp),
                    )
                )

            veh_stmt = select(VehicleRecord).where(
                VehicleRecord.presence_state == PresenceState.INSIDE
            )
            if gate_filter is not None:
                veh_stmt = veh_stmt.where(VehicleRecord.last_gate_id == gate_filter)
            vehicles = (await session.execute(veh_stmt)).scalars().all()
            owner_ids = list({veh.owner_identity_id for veh in vehicles})
            owners_by_id: dict[UUID, IdentityProfile] = {}
            if owner_ids:
                owner_rows = (
                    (
                        await session.execute(
                            select(IdentityProfile).where(IdentityProfile.id.in_(owner_ids))
                        )
                    )
                    .scalars()
                    .all()
                )
                owners_by_id = {owner.id: owner for owner in owner_rows}

            for veh in vehicles:
                owner = owners_by_id.get(veh.owner_identity_id)
                unit_host = (
                    (owner.unit_or_org or owner.display_pass_code) if owner is not None else None
                )
                if unit_filter is not None and unit_filter not in (unit_host or "").lower():
                    continue
                entered_at = _ensure_aware_utc(veh.last_accepted_scan_at or veh.created_at)
                duration_min = max(0, int((now_utc - entered_at).total_seconds() // 60))
                is_overstay = (ManualCheckoutSubjectKind.VEHICLE, veh.id) in alert_subjects
                items.append(
                    EnteredNotExitedItem(
                        subject_kind=ManualCheckoutSubjectKind.VEHICLE,
                        subject_id=veh.id,
                        identifier_code=veh.plate_number_normalized,
                        display_name=f"{veh.make_model} ({veh.color})",
                        category_or_zone=veh.vehicle_category.value,
                        unit_or_host=unit_host,
                        residency_type=str(owner.residency_type) if owner is not None else None,
                        phone=owner.phone if owner is not None else None,
                        quarter_or_address=owner.quarter_or_address if owner is not None else None,
                        entered_at=entered_at,
                        gate_id=veh.last_gate_id or "G2_MAIN",
                        duration_inside_minutes=duration_min,
                        is_overstay=is_overstay,
                        approved_by_summary=_format_approver_summary(veh.created_approver_stamp),
                    )
                )

        if overstay_only:
            items = [item for item in items if item.is_overstay]

        items.sort(key=lambda item: (not item.is_overstay, item.entered_at, item.identifier_code))
        return items

    def _select_applicable_window(
        self,
        *,
        perms: list[IdentityGatePermission],
        last_gate_id: str | None,
        windows_by_code: dict[str, GateAccessWindow],
    ) -> GateAccessWindow | None:
        if last_gate_id:
            for perm in perms:
                if (
                    perm.gate_id == last_gate_id
                    and perm.window_code
                    and perm.window_code in windows_by_code
                ):
                    return windows_by_code[perm.window_code]
        for perm in perms:
            if perm.window_code and perm.window_code in windows_by_code:
                return windows_by_code[perm.window_code]
        return None

    async def run_overstay_watchdog_sweep(
        self,
        session: AsyncSession,
        request: WatchdogSweepRequest,
        *,
        actor: OperatorPrincipal | None = None,
    ) -> list[WatchdogAlertResponse]:
        """Detect shift/max-hour, visitor, and vehicle overstays idempotently."""
        shift_grace_minutes = request.shift_grace_minutes
        max_outsider_hours = request.max_outsider_hours
        max_vehicle_hours = request.max_vehicle_hours
        if self._policy_service is not None:
            if actor is not None:
                await self._policy_service.assert_role_capability(
                    session,
                    actor=actor,
                    capability_key=RoleCapabilityKey.RUN_WATCHDOG_AND_ACK_ALERTS,
                )
            policy = await self._policy_service.get_active_policy(session)
            if "shift_grace_minutes" not in request.model_fields_set:
                shift_grace_minutes = policy.watchdog_shift_grace_minutes
            if "max_outsider_hours" not in request.model_fields_set:
                max_outsider_hours = policy.watchdog_max_outsider_hours
            if "max_vehicle_hours" not in request.model_fields_set:
                max_vehicle_hours = policy.watchdog_max_vehicle_hours

        as_of_utc = (
            _input_dt_to_utc(request.as_of_time)
            if request.as_of_time is not None
            else datetime.now(UTC)
        )
        as_of_ist = as_of_utc.astimezone(_IST_TZ)

        candidates: list[SecurityWatchdogAlert] = []

        # Rules 1 & 2: Exempt on-base quarter & Living-In personnel from inside overstay.
        outsider_identities = (
            (
                await session.execute(
                    select(IdentityProfile).where(
                        IdentityProfile.presence_state == PresenceState.INSIDE,
                        IdentityProfile.residency_type.notin_(
                            [
                                ResidencyType.INSIDE_QUARTER.value,
                                ResidencyType.LIVING_IN_CPL_BELOW.value,
                            ]
                        ),
                        IdentityProfile.status != IdentityStatus.SOFT_DELETED,
                    )
                )
            )
            .scalars()
            .all()
        )
        if outsider_identities:
            outsider_ids = [row.id for row in outsider_identities]
            perm_rows = (
                (
                    await session.execute(
                        select(IdentityGatePermission).where(
                            IdentityGatePermission.identity_id.in_(outsider_ids),
                            IdentityGatePermission.is_allowed.is_(True),
                        )
                    )
                )
                .scalars()
                .all()
            )
            perms_by_identity: dict[UUID, list[IdentityGatePermission]] = defaultdict(list)
            window_codes: set[str] = set()
            for perm in perm_rows:
                perms_by_identity[perm.identity_id].append(perm)
                if perm.window_code:
                    window_codes.add(perm.window_code)

            windows_by_code: dict[str, GateAccessWindow] = {}
            if window_codes:
                win_rows = (
                    (
                        await session.execute(
                            select(GateAccessWindow).where(
                                GateAccessWindow.window_code.in_(window_codes),
                                GateAccessWindow.is_active.is_(True),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                windows_by_code = {win.window_code: win for win in win_rows}

            for person in outsider_identities:
                entry_utc = _ensure_aware_utc(person.last_accepted_punch_at or person.created_at)
                entry_ist = entry_utc.astimezone(_IST_TZ)
                gate_id = person.last_gate_id or "PASS_SECTION"
                window = self._select_applicable_window(
                    perms=perms_by_identity.get(person.id, []),
                    last_gate_id=person.last_gate_id,
                    windows_by_code=windows_by_code,
                )
                if window is not None:
                    if window.start_time_ist <= window.end_time_ist:
                        shift_end_ist = datetime.combine(
                            entry_ist.date(),
                            window.end_time_ist,
                            tzinfo=_IST_TZ,
                        )
                    else:
                        end_day = (
                            entry_ist.date() + timedelta(days=1)
                            if entry_ist.time() >= window.start_time_ist
                            else entry_ist.date()
                        )
                        shift_end_ist = datetime.combine(
                            end_day,
                            window.end_time_ist,
                            tzinfo=_IST_TZ,
                        )
                    grace_deadline = shift_end_ist + timedelta(minutes=shift_grace_minutes)
                    outside_weekday = as_of_ist.weekday() not in set(window.allowed_weekdays)
                    if as_of_ist > grace_deadline or (outside_weekday and as_of_ist > entry_ist):
                        overrun = max(timedelta(0), as_of_ist - shift_end_ist)
                        severity = (
                            AlertSeverity.CRITICAL
                            if overrun > timedelta(hours=2)
                            else AlertSeverity.WARNING
                        )
                        alert_kind = WatchdogAlertKind.PERSONNEL_SHIFT_OVERSTAY
                        candidates.append(
                            SecurityWatchdogAlert(
                                dedup_key=f"{alert_kind.value}:{person.id}:{entry_utc.isoformat()}",
                                alert_kind=alert_kind,
                                severity=severity,
                                status=AlertStatus.OPEN,
                                subject_kind=ManualCheckoutSubjectKind.IDENTITY,
                                subject_id=person.id,
                                subject_code=person.display_pass_code,
                                subject_display_name=person.full_name,
                                gate_id=gate_id,
                                triggered_at=as_of_utc,
                                detail_message=(
                                    f"{person.display_pass_code} ({person.full_name}) still "
                                    f"INSIDE past {window.window_code} shift end "
                                    f"{window.end_time_ist:%H:%M} IST"
                                )[:320],
                            )
                        )
                elif (as_of_utc - entry_utc) > timedelta(hours=max_outsider_hours):
                    alert_kind = WatchdogAlertKind.PERSONNEL_MAX_HOURS_OVERSTAY
                    hours_inside = int((as_of_utc - entry_utc).total_seconds() // 3600)
                    candidates.append(
                        SecurityWatchdogAlert(
                            dedup_key=f"{alert_kind.value}:{person.id}:{entry_utc.isoformat()}",
                            alert_kind=alert_kind,
                            severity=AlertSeverity.WARNING,
                            status=AlertStatus.OPEN,
                            subject_kind=ManualCheckoutSubjectKind.IDENTITY,
                            subject_id=person.id,
                            subject_code=person.display_pass_code,
                            subject_display_name=person.full_name,
                            gate_id=gate_id,
                            triggered_at=as_of_utc,
                            detail_message=(
                                f"{person.display_pass_code} ({person.full_name}) inside for "
                                f"{hours_inside}h exceeding {request.max_outsider_hours}h limit"
                            )[:320],
                        )
                    )

        # Rule 3: Visitor pass expiration sweep
        expired_visitors = (
            (
                await session.execute(
                    select(VisitorPass).where(
                        VisitorPass.status.in_(
                            [VisitorPassStatus.CHECKED_IN_ACTIVE, VisitorPassStatus.OVERSTAY_ALERT]
                        ),
                        VisitorPass.valid_until < as_of_utc,
                    )
                )
            )
            .scalars()
            .all()
        )
        for vp in expired_visitors:
            if vp.status is VisitorPassStatus.CHECKED_IN_ACTIVE:
                vp.status = VisitorPassStatus.OVERSTAY_ALERT
                vp.updated_at = as_of_utc
            vp_entry_utc = _ensure_aware_utc(vp.valid_from)
            severity = (
                AlertSeverity.CRITICAL
                if vp.assigned_zone is SecurityZone.TECHNICAL_RED
                else AlertSeverity.WARNING
            )
            alert_kind = WatchdogAlertKind.VISITOR_PASS_OVERSTAY
            candidates.append(
                SecurityWatchdogAlert(
                    dedup_key=f"{alert_kind.value}:{vp.id}:{vp_entry_utc.isoformat()}",
                    alert_kind=alert_kind,
                    severity=severity,
                    status=AlertStatus.OPEN,
                    subject_kind=ManualCheckoutSubjectKind.VISITOR_PASS,
                    subject_id=vp.id,
                    subject_code=vp.pass_number,
                    subject_display_name=vp.visitor_full_name,
                    gate_id=vp.checked_in_gate_id,
                    triggered_at=as_of_utc,
                    detail_message=(
                        f"Visitor pass {vp.pass_number} ({vp.visitor_full_name}, "
                        f"{vp.assigned_zone.value}) expired at "
                        f"{_ensure_aware_utc(vp.valid_until).astimezone(_IST_TZ):%H:%M IST}"
                    )[:320],
                )
            )

        # Rule 4: Non-quarter-resident vehicle overstay
        inside_vehicles = (
            (
                await session.execute(
                    select(VehicleRecord).where(
                        VehicleRecord.presence_state == PresenceState.INSIDE
                    )
                )
            )
            .scalars()
            .all()
        )
        if inside_vehicles:
            veh_owner_ids = list({veh.owner_identity_id for veh in inside_vehicles})
            veh_owners = (
                (
                    await session.execute(
                        select(IdentityProfile).where(IdentityProfile.id.in_(veh_owner_ids))
                    )
                )
                .scalars()
                .all()
            )
            veh_owners_by_id = {owner.id: owner for owner in veh_owners}
            for veh in inside_vehicles:
                owner = veh_owners_by_id.get(veh.owner_identity_id)
                if (
                    owner is not None
                    and str(owner.residency_type) == ResidencyType.INSIDE_QUARTER.value
                ):
                    continue
                veh_entry_utc = _ensure_aware_utc(veh.last_accepted_scan_at or veh.created_at)
                if (as_of_utc - veh_entry_utc) > timedelta(hours=max_vehicle_hours):
                    alert_kind = WatchdogAlertKind.VEHICLE_OVERSTAY
                    hours_inside = int((as_of_utc - veh_entry_utc).total_seconds() // 3600)
                    candidates.append(
                        SecurityWatchdogAlert(
                            dedup_key=f"{alert_kind.value}:{veh.id}:{veh_entry_utc.isoformat()}",
                            alert_kind=alert_kind,
                            severity=AlertSeverity.WARNING,
                            status=AlertStatus.OPEN,
                            subject_kind=ManualCheckoutSubjectKind.VEHICLE,
                            subject_id=veh.id,
                            subject_code=veh.plate_number_normalized,
                            subject_display_name=f"{veh.make_model} ({veh.color})",
                            gate_id=veh.last_gate_id or "G2_MAIN",
                            triggered_at=as_of_utc,
                            detail_message=(
                                f"Vehicle {veh.plate_number_normalized} inside for {hours_inside}h "
                                f"exceeding {max_vehicle_hours}h limit"
                            )[:320],
                        )
                    )

        created_alerts: list[SecurityWatchdogAlert] = []
        if candidates:
            candidate_keys = [item.dedup_key for item in candidates]
            existing_keys = set(
                (
                    await session.execute(
                        select(SecurityWatchdogAlert.dedup_key).where(
                            SecurityWatchdogAlert.dedup_key.in_(candidate_keys)
                        )
                    )
                )
                .scalars()
                .all()
            )
            seen_batch_keys: set[str] = set()
            for candidate in candidates:
                if candidate.dedup_key in existing_keys or candidate.dedup_key in seen_batch_keys:
                    continue
                seen_batch_keys.add(candidate.dedup_key)
                session.add(candidate)
                created_alerts.append(candidate)

        if created_alerts or expired_visitors:
            await session.flush()
            await self._audit_service.record_event(
                session,
                actor_id=actor.id if actor is not None else None,
                actor_service_no=actor.service_no if actor is not None else "SYSTEM_WATCHDOG",
                actor_role=actor.role.value if actor is not None else "SYSTEM",
                action_type="WATCHDOG_OVERSTAY_SWEEP",
                target_type="security_watchdog_alerts",
                target_id=f"SWEEP:{as_of_utc.isoformat()}",
                after_state={
                    "as_of_utc": as_of_utc.isoformat(),
                    "alerts_created_count": len(created_alerts),
                    "alert_codes": [a.subject_code for a in created_alerts],
                },
            )

        await session.commit()

        responses = [self._to_alert_response(alert) for alert in created_alerts]
        for alert_dto in responses:
            self._live_event_bus.publish_gate_event(
                GateWallLiveEvent(
                    event_id=uuid4(),
                    event_kind=WallEventKind.WATCHDOG_ALERT,
                    gate_id=alert_dto.gate_id,
                    emitted_at=as_of_utc,
                    watchdog_alert=alert_dto,
                )
            )
        return responses

    async def list_watchdog_alerts(
        self,
        session: AsyncSession,
        *,
        status: AlertStatus | None = None,
        severity: AlertSeverity | None = None,
        alert_kind: WatchdogAlertKind | None = None,
        gate_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[WatchdogAlertResponse]:
        """List security watchdog alerts filtered by status, severity, kind, and gate."""
        stmt = select(SecurityWatchdogAlert)
        if status is not None:
            stmt = stmt.where(SecurityWatchdogAlert.status == status)
        if severity is not None:
            stmt = stmt.where(SecurityWatchdogAlert.severity == severity)
        if alert_kind is not None:
            stmt = stmt.where(SecurityWatchdogAlert.alert_kind == alert_kind)
        if gate_id is not None and gate_id.strip():
            stmt = stmt.where(SecurityWatchdogAlert.gate_id == gate_id.strip().upper())

        stmt = stmt.order_by(SecurityWatchdogAlert.triggered_at.desc()).limit(limit).offset(offset)
        rows = (await session.execute(stmt)).scalars().all()
        return [self._to_alert_response(row) for row in rows]

    async def acknowledge_or_resolve_alert(
        self,
        session: AsyncSession,
        *,
        alert_id: UUID,
        actor: OperatorPrincipal,
        resolve: bool = False,
        note: str | None = None,
    ) -> WatchdogAlertResponse:
        """Acknowledge an OPEN alert or resolve an OPEN/ACKNOWLEDGED alert with audit trail."""
        if self._policy_service is not None:
            await self._policy_service.assert_role_capability(
                session,
                actor=actor,
                capability_key=RoleCapabilityKey.RUN_WATCHDOG_AND_ACK_ALERTS,
            )
        alert = (
            await session.execute(
                select(SecurityWatchdogAlert).where(SecurityWatchdogAlert.id == alert_id).limit(1)
            )
        ).scalar_one_or_none()
        if alert is None:
            raise CommandNotFoundError(f"Watchdog alert {alert_id} not found")
        if alert.status is AlertStatus.RESOLVED:
            raise CommandConflictError(f"Watchdog alert {alert_id} is already RESOLVED")

        now_utc = datetime.now(UTC)
        before_state = {
            "status": alert.status.value,
            "acknowledged_by": alert.acknowledged_by_service_no,
            "resolved_by": alert.resolved_by_service_no,
        }

        if alert.acknowledged_at is None:
            alert.acknowledged_by_service_no = actor.service_no
            alert.acknowledged_at = now_utc

        if resolve:
            alert.status = AlertStatus.RESOLVED
            alert.resolved_by_service_no = actor.service_no
            alert.resolved_at = now_utc
            alert.resolution_note = note or "MANUALLY_RESOLVED"
            action_type = "WATCHDOG_ALERT_RESOLVED"
        else:
            alert.status = AlertStatus.ACKNOWLEDGED
            action_type = "WATCHDOG_ALERT_ACKNOWLEDGED"

        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type=action_type,
            target_type="security_watchdog_alerts",
            target_id=str(alert.id),
            before_state=before_state,
            after_state={
                "status": alert.status.value,
                "acknowledged_by": alert.acknowledged_by_service_no,
                "resolved_by": alert.resolved_by_service_no,
                "resolution_note": alert.resolution_note,
                "note": note,
            },
        )
        await session.commit()
        return self._to_alert_response(alert)

    async def _resolve_subject_alerts(
        self,
        session: AsyncSession,
        *,
        subject_kind: ManualCheckoutSubjectKind,
        subject_id: UUID,
        actor_service_no: str,
        resolved_at: datetime,
        resolution_note: str,
    ) -> list[UUID]:
        open_alerts = (
            (
                await session.execute(
                    select(SecurityWatchdogAlert).where(
                        SecurityWatchdogAlert.subject_kind == subject_kind,
                        SecurityWatchdogAlert.subject_id == subject_id,
                        SecurityWatchdogAlert.status.in_(
                            [AlertStatus.OPEN, AlertStatus.ACKNOWLEDGED]
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        resolved_ids: list[UUID] = []
        for alert in open_alerts:
            if alert.acknowledged_at is None:
                alert.acknowledged_by_service_no = actor_service_no
                alert.acknowledged_at = resolved_at
            alert.status = AlertStatus.RESOLVED
            alert.resolved_by_service_no = actor_service_no
            alert.resolved_at = resolved_at
            alert.resolution_note = resolution_note[:240]
            resolved_ids.append(alert.id)
        return resolved_ids

    async def manual_workstation_checkout(
        self,
        session: AsyncSession,
        request: ManualCheckoutRequest,
        *,
        actor: OperatorPrincipal,
        approver_stamp: ApproverStampRecord | None = None,
    ) -> ManualCheckoutResponse:
        """Manually check out an identity, visitor pass, or vehicle with forensic audit."""
        if self._policy_service is not None:
            grant = await self._policy_service.assert_role_capability(
                session,
                actor=actor,
                capability_key=RoleCapabilityKey.SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET,
            )
            if (
                actor.role is not SystemRole.MASTER_ADMIN
                and grant.requires_approver_ticket
                and approver_stamp is None
            ):
                raise CapabilityDeniedError(
                    "Manual workstation checkout requires X-Approver-Biometric-Ticket "
                    "under current role policy."
                )

        now_utc = datetime.now(UTC)
        gate_id = request.gate_id.strip().upper()
        resolution_note = f"MANUAL_CHECKOUT: {request.reason_note}"[:240]

        if request.subject_kind is ManualCheckoutSubjectKind.IDENTITY:
            identity = (
                await session.execute(
                    select(IdentityProfile).where(IdentityProfile.id == request.subject_id).limit(1)
                )
            ).scalar_one_or_none()
            if identity is None:
                raise CommandNotFoundError(f"Identity {request.subject_id} not found")
            if identity.presence_state is not PresenceState.INSIDE:
                raise CommandConflictError(
                    f"Identity {identity.display_pass_code} is already "
                    f"{identity.presence_state.value}"
                )

            previous_state = identity.presence_state.value
            device_serial = (
                approver_stamp.device_serial if approver_stamp is not None else "SENTRY-WORKSTATION"
            )
            device_display_name = (
                approver_stamp.device_display_name
                if approver_stamp is not None
                else f"Sentry Workstation ({gate_id})"
            )

            identity.presence_state = PresenceState.OUTSIDE
            identity.last_accepted_punch_at = now_utc
            identity.last_gate_id = gate_id
            identity.last_device_serial = device_serial
            identity.updated_at = now_utc

            manual_label = format_manual_actor_label(actor)
            lineage_payload: dict[str, Any] = (
                {
                    **approver_stamp.model_dump(mode="json"),
                    "manual_action_by": manual_label,
                    "manual_checkout_by": actor.service_no,
                    "actor_rank": actor.rank,
                    "actor_full_name": actor.full_name,
                    "reason_note": request.reason_note,
                }
                if approver_stamp is not None
                else {
                    "manual_action_by": manual_label,
                    "manual_checkout_by": actor.service_no,
                    "actor_rank": actor.rank,
                    "actor_full_name": actor.full_name,
                    "reason_note": request.reason_note,
                }
            )
            await self._tx_logger.record_gate_transaction(
                session,
                event_time=now_utc,
                device_serial=device_serial,
                device_display_name=device_display_name,
                gate_id=gate_id,
                device_pin=identity.device_pin or 0,
                verify_method=VerificationMethod.SENTRY_OVERRIDE_BIO,
                decision=PunchDecision.ACCEPTED_OUT,
                resulting_presence=PresenceState.OUTSIDE,
                identity_id=identity.id,
                service_no_snapshot=identity.display_pass_code,
                full_name_snapshot=identity.full_name,
                category_snapshot=identity.category.value,
                approver_lineage=lineage_payload,
                raw_payload={
                    "manual_action_by": manual_label,
                    "manual_checkout_by": actor.service_no,
                    "reason_note": request.reason_note,
                },
            )
            resolved_ids = await self._resolve_subject_alerts(
                session,
                subject_kind=ManualCheckoutSubjectKind.IDENTITY,
                subject_id=identity.id,
                actor_service_no=actor.service_no,
                resolved_at=now_utc,
                resolution_note=resolution_note,
            )
            audit_entry = await self._audit_service.record_event(
                session,
                actor_id=actor.id,
                actor_service_no=actor.service_no,
                actor_role=actor.role.value,
                action_type="MANUAL_WORKSTATION_CHECKOUT",
                target_type="identities",
                target_id=identity.display_pass_code,
                before_state={"presence_state": previous_state},
                after_state={
                    "presence_state": PresenceState.OUTSIDE.value,
                    "gate_id": gate_id,
                    "reason_note": request.reason_note,
                    "resolved_alert_ids": [str(aid) for aid in resolved_ids],
                },
                approver_stamp=approver_stamp,
            )
            await session.commit()

            self._live_event_bus.publish_gate_event(
                GateWallLiveEvent(
                    event_id=uuid4(),
                    event_kind=WallEventKind.PERSONNEL_PUNCH,
                    gate_id=gate_id,
                    emitted_at=now_utc,
                    personnel_banner=GateWallPersonnelBanner(
                        gate_id=gate_id,
                        device_display_name=device_display_name,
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
                previous_state=previous_state,
                resulting_state=PresenceState.OUTSIDE.value,
                gate_id=gate_id,
                checked_out_at=now_utc,
                resolved_alert_ids=resolved_ids,
                rfid_card_released=None,
                audit_id=audit_entry.audit_id,
            )

        if request.subject_kind is ManualCheckoutSubjectKind.VISITOR_PASS:
            existing_vp = (
                await session.execute(
                    select(VisitorPass).where(VisitorPass.id == request.subject_id).limit(1)
                )
            ).scalar_one_or_none()
            if existing_vp is None:
                raise CommandNotFoundError(f"Visitor pass {request.subject_id} not found")
            previous_state = existing_vp.status.value
            try:
                vp_resp = await self._visitor_service.checkout_visitor_pass(
                    session,
                    pass_id=request.subject_id,
                    payload=VisitorPassCheckoutRequest(
                        checked_out_gate_id=gate_id,
                        device_serial=(
                            approver_stamp.device_serial
                            if approver_stamp is not None
                            else "SENTRY-WORKSTATION"
                        ),
                        notes=request.reason_note,
                    ),
                    principal=actor,
                )
            except VisitorNotFoundError as exc:  # pragma: no cover - prechecked above
                raise CommandNotFoundError(str(exc)) from exc
            except (VisitorConflictError, VisitorValidationError) as exc:
                raise CommandConflictError(str(exc)) from exc

            resolved_ids = await self._resolve_subject_alerts(
                session,
                subject_kind=ManualCheckoutSubjectKind.VISITOR_PASS,
                subject_id=vp_resp.id,
                actor_service_no=actor.service_no,
                resolved_at=now_utc,
                resolution_note=resolution_note,
            )
            audit_entry = await self._audit_service.record_event(
                session,
                actor_id=actor.id,
                actor_service_no=actor.service_no,
                actor_role=actor.role.value,
                action_type="MANUAL_WORKSTATION_CHECKOUT",
                target_type="visitor_passes",
                target_id=vp_resp.pass_number,
                before_state={"status": previous_state},
                after_state={
                    "status": vp_resp.status.value,
                    "gate_id": gate_id,
                    "rfid_card_released": vp_resp.rfid_card_number,
                    "reason_note": request.reason_note,
                    "resolved_alert_ids": [str(aid) for aid in resolved_ids],
                },
                approver_stamp=approver_stamp,
            )
            await session.commit()
            return ManualCheckoutResponse(
                subject_kind=ManualCheckoutSubjectKind.VISITOR_PASS,
                subject_id=vp_resp.id,
                identifier_code=vp_resp.pass_number,
                previous_state=previous_state,
                resulting_state=vp_resp.status.value,
                gate_id=gate_id,
                checked_out_at=vp_resp.checked_out_at or now_utc,
                resolved_alert_ids=resolved_ids,
                rfid_card_released=vp_resp.rfid_card_number,
                audit_id=audit_entry.audit_id,
            )

        # ManualCheckoutSubjectKind.VEHICLE
        vehicle = (
            await session.execute(
                select(VehicleRecord).where(VehicleRecord.id == request.subject_id).limit(1)
            )
        ).scalar_one_or_none()
        if vehicle is None:
            raise CommandNotFoundError(f"Vehicle {request.subject_id} not found")
        if vehicle.presence_state is not PresenceState.INSIDE:
            raise CommandConflictError(
                f"Vehicle {vehicle.plate_number_normalized} is already "
                f"{vehicle.presence_state.value}"
            )

        owner = (
            await session.execute(
                select(IdentityProfile)
                .where(IdentityProfile.id == vehicle.owner_identity_id)
                .limit(1)
            )
        ).scalar_one_or_none()
        previous_state = vehicle.presence_state.value
        vehicle.presence_state = PresenceState.OUTSIDE
        vehicle.last_accepted_scan_at = now_utc
        vehicle.last_gate_id = gate_id
        vehicle.updated_at = now_utc

        as_of_date = now_utc.astimezone(_IST_TZ).date()
        report = evaluate_vehicle_compliance(vehicle, owner, as_of_date)
        owner_summary = (
            f"{owner.rank_or_title + ' ' if owner.rank_or_title else ''}"
            f"{owner.full_name} ({owner.display_pass_code})"
            if owner is not None
            else None
        )
        led_banner = GateLedVehicleBannerPayload(
            gate_id=gate_id,
            scanned_at=now_utc,
            plate_display=vehicle.plate_number_normalized,
            plate_format=vehicle.plate_format,
            alert_tier=report.alert_tier,
            primary_reason=report.primary_reason,
            headline_banner=(f"MANUAL CHECKOUT — {vehicle.plate_number_normalized} (ACCEPTED_OUT)"),
            owner_summary=owner_summary,
            vehicle_pass_code=vehicle.vehicle_pass_code,
            certificate_badges=list(report.certificate_statuses),
            movement_decision=PunchDecision.ACCEPTED_OUT,
            resulting_presence=PresenceState.OUTSIDE,
            sentry_halt_required=False,
        )
        session.add(
            VehicleGateLog(
                scanned_at=now_utc,
                gate_id=gate_id,
                lane_type=_lane_for_vehicle_category(vehicle.vehicle_category),
                camera_id="SENTRY-WORKSTATION",
                source_mode="SENTRY_MANUAL",
                plate_number_normalized=vehicle.plate_number_normalized,
                raw_ocr_text=vehicle.plate_number_normalized,
                ocr_confidence=1.0,
                vehicle_id=vehicle.id,
                owner_identity_id=vehicle.owner_identity_id,
                alert_tier=report.alert_tier,
                primary_reason=report.primary_reason,
                movement_decision=PunchDecision.ACCEPTED_OUT,
                resulting_presence=PresenceState.OUTSIDE,
                led_banner_snapshot=scrub_value(led_banner.model_dump(mode="json")),
            )
        )
        resolved_ids = await self._resolve_subject_alerts(
            session,
            subject_kind=ManualCheckoutSubjectKind.VEHICLE,
            subject_id=vehicle.id,
            actor_service_no=actor.service_no,
            resolved_at=now_utc,
            resolution_note=resolution_note,
        )
        audit_entry = await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="MANUAL_WORKSTATION_CHECKOUT",
            target_type="vehicles",
            target_id=vehicle.vehicle_pass_code,
            before_state={"presence_state": previous_state},
            after_state={
                "presence_state": PresenceState.OUTSIDE.value,
                "gate_id": gate_id,
                "plate_number_normalized": vehicle.plate_number_normalized,
                "reason_note": request.reason_note,
                "resolved_alert_ids": [str(aid) for aid in resolved_ids],
            },
            approver_stamp=approver_stamp,
        )
        await session.commit()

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
            previous_state=previous_state,
            resulting_state=PresenceState.OUTSIDE.value,
            gate_id=gate_id,
            checked_out_at=now_utc,
            resolved_alert_ids=resolved_ids,
            rfid_card_released=None,
            audit_id=audit_entry.audit_id,
        )

    async def generate_daily_in_out_report(
        self,
        session: AsyncSession,
        *,
        report_date: date | None = None,
        actor: OperatorPrincipal | None = None,
    ) -> DailyInOutReportResponse:
        """Compute daily IST IN/OUT/denied totals and unit-wise breakdown."""
        if actor is not None and self._policy_service is not None:
            await self._policy_service.assert_role_capability(
                session,
                actor=actor,
                capability_key=RoleCapabilityKey.EXPORT_EVACUATION_AND_DAILY_REPORTS,
            )
        target_date = report_date or datetime.now(_IST_TZ).date()
        ist_start = datetime(
            target_date.year,
            target_date.month,
            target_date.day,
            0,
            0,
            0,
            tzinfo=_IST_TZ,
        )
        utc_start = ist_start.astimezone(UTC)
        utc_end = (ist_start + timedelta(days=1)).astimezone(UTC)

        tx_rows = (
            (
                await session.execute(
                    select(GateTransaction).where(
                        GateTransaction.event_time >= utc_start,
                        GateTransaction.event_time < utc_end,
                    )
                )
            )
            .scalars()
            .all()
        )

        tx_identity_ids = {tx.identity_id for tx in tx_rows if tx.identity_id is not None}
        inside_rows = (
            (
                await session.execute(
                    select(IdentityProfile).where(
                        IdentityProfile.status == IdentityStatus.ACTIVE,
                        IdentityProfile.presence_state == PresenceState.INSIDE,
                    )
                )
            )
            .scalars()
            .all()
        )
        missing_ids = [uid for uid in tx_identity_ids if uid not in {r.id for r in inside_rows}]
        extra_identities: list[IdentityProfile] = []
        if missing_ids:
            extra_identities = list(
                (
                    await session.execute(
                        select(IdentityProfile).where(IdentityProfile.id.in_(missing_ids))
                    )
                )
                .scalars()
                .all()
            )
        identities_by_id = {row.id: row for row in [*inside_rows, *extra_identities]}

        unit_buckets: dict[str, dict[str, int]] = {}

        def _ensure_bucket(unit_name: str) -> dict[str, int]:
            return unit_buckets.setdefault(
                unit_name,
                {
                    "accepted_in": 0,
                    "accepted_out": 0,
                    "denied": 0,
                    "currently_inside": 0,
                },
            )

        for inside_person in inside_rows:
            unit_label = inside_person.unit_or_org or "UNASSIGNED"
            _ensure_bucket(unit_label)["currently_inside"] += 1

        total_in = 0
        total_out = 0
        total_dup = 0
        total_denied = 0

        for tx in tx_rows:
            person = identities_by_id.get(tx.identity_id) if tx.identity_id is not None else None
            unit_label = (
                (person.unit_or_org or "UNASSIGNED")
                if person is not None
                else (tx.category_snapshot or "UNASSIGNED")
            )
            bucket = _ensure_bucket(unit_label)

            if tx.decision is PunchDecision.ACCEPTED_IN:
                total_in += 1
                bucket["accepted_in"] += 1
            elif tx.decision is PunchDecision.ACCEPTED_OUT:
                total_out += 1
                bucket["accepted_out"] += 1
            elif tx.decision is PunchDecision.DUPLICATE_IGNORED:
                total_dup += 1
            elif tx.decision in _DENIED_DECISIONS:
                total_denied += 1
                bucket["denied"] += 1

        breakdown = [
            UnitAttendanceBucket(
                unit_or_org=unit_name,
                accepted_in_count=counts["accepted_in"],
                accepted_out_count=counts["accepted_out"],
                denied_count=counts["denied"],
                currently_inside_count=counts["currently_inside"],
            )
            for unit_name, counts in sorted(unit_buckets.items(), key=lambda item: item[0])
        ]

        return DailyInOutReportResponse(
            report_date_ist=target_date,
            total_accepted_in=total_in,
            total_accepted_out=total_out,
            total_duplicate_ignored=total_dup,
            total_denied=total_denied,
            unique_personnel_seen=len(tx_identity_ids),
            unit_breakdown=breakdown,
        )

    async def search_gate_logs(
        self,
        session: AsyncSession,
        *,
        name: str | None = None,
        identity_id: UUID | None = None,
        service_no: str | None = None,
        search: str | None = None,
        category: StationCategory | None = None,
        gate_id: str | None = None,
        unit_or_org: str | None = None,
        residency_type: str | None = None,
        decision: PunchDecision | None = None,
        from_time: datetime | None = None,
        to_time: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[CommandLogSearchItem]:
        """Search gate transactions by person, pass no, gate, unit, residency, & decision."""
        stmt = select(
            GateTransaction,
            IdentityProfile.unit_or_org,
            IdentityProfile.residency_type,
        ).outerjoin(
            IdentityProfile,
            IdentityProfile.id == GateTransaction.identity_id,
        )

        if identity_id is not None:
            stmt = stmt.where(GateTransaction.identity_id == identity_id)
        if service_no is not None and service_no.strip():
            stmt = stmt.where(
                GateTransaction.service_no_snapshot.is_not(None),
                GateTransaction.service_no_snapshot.ilike(f"%{service_no.strip()}%"),
            )
        if category is not None:
            stmt = stmt.where(GateTransaction.category_snapshot == category.value)
        if search is not None and search.strip():
            q = search.strip()
            stmt = stmt.where(
                or_(
                    GateTransaction.full_name_snapshot.ilike(f"%{q}%"),
                    GateTransaction.service_no_snapshot.ilike(f"%{q}%"),
                    GateTransaction.gate_id.ilike(f"%{q}%"),
                    IdentityProfile.unit_or_org.ilike(f"%{q}%"),
                )
            )
        if name is not None and name.strip():
            stmt = stmt.where(
                GateTransaction.full_name_snapshot.is_not(None),
                func.lower(GateTransaction.full_name_snapshot).contains(name.strip().lower()),
            )
        if gate_id is not None and gate_id.strip():
            stmt = stmt.where(GateTransaction.gate_id == gate_id.strip().upper())
        if unit_or_org is not None and unit_or_org.strip():
            stmt = stmt.where(
                IdentityProfile.unit_or_org.is_not(None),
                func.lower(IdentityProfile.unit_or_org).contains(unit_or_org.strip().lower()),
            )
        if residency_type is not None and residency_type.strip():
            stmt = stmt.where(
                IdentityProfile.residency_type.is_not(None),
                func.upper(IdentityProfile.residency_type) == residency_type.strip().upper(),
            )
        if decision is not None:
            stmt = stmt.where(GateTransaction.decision == decision)
        if from_time is not None:
            stmt = stmt.where(GateTransaction.event_time >= _input_dt_to_utc(from_time))
        if to_time is not None:
            stmt = stmt.where(GateTransaction.event_time <= _input_dt_to_utc(to_time))

        stmt = stmt.order_by(GateTransaction.event_time.desc()).limit(limit).offset(offset)
        rows = (await session.execute(stmt)).all()
        return [
            CommandLogSearchItem(
                id=tx.id,
                event_time=_ensure_aware_utc(tx.event_time),
                event_uid=tx.event_uid,
                device_serial=tx.device_serial,
                device_display_name=tx.device_display_name,
                gate_id=tx.gate_id,
                device_pin=tx.device_pin,
                identity_id=tx.identity_id,
                service_no_snapshot=tx.service_no_snapshot,
                full_name_snapshot=tx.full_name_snapshot,
                category_snapshot=tx.category_snapshot,
                unit_or_org=unit_val,
                residency_type=str(res_val) if res_val is not None else None,
                verify_method=tx.verify_method,
                decision=tx.decision,
                resulting_presence=tx.resulting_presence,
                approver_lineage_snapshot=tx.approver_lineage_snapshot,
                manual_action_by=format_manual_action_by(
                    tx.approver_lineage_snapshot,
                    verify_method=tx.verify_method,
                ),
            )
            for tx, unit_val, res_val in rows
        ]

    async def get_living_in_tracker(
        self,
        session: AsyncSession,
        *,
        presence_filter: PresenceState | None = None,
        overdue_only: bool = False,
        unit_or_org: str | None = None,
        as_of_time: datetime | None = None,
    ) -> LivingInTrackerResponse:
        """Return Living-In (Cpl & Below) outside/inside headcount, contacts & holiday flags."""
        now_utc = _input_dt_to_utc(as_of_time) if as_of_time is not None else datetime.now(UTC)
        cutoff_time_ist = "20:00"
        if self._policy_service is not None:
            policy = await self._policy_service.get_active_policy(session)
            cutoff_time_ist = policy.living_in_cutoff_time_ist

        unit_filter = unit_or_org.strip().lower() if unit_or_org and unit_or_org.strip() else None
        rows = (
            (
                await session.execute(
                    select(IdentityProfile)
                    .where(
                        IdentityProfile.status == IdentityStatus.ACTIVE,
                        func.upper(IdentityProfile.residency_type)
                        == ResidencyType.LIVING_IN_CPL_BELOW.value,
                    )
                    .order_by(IdentityProfile.full_name.asc())
                )
            )
            .scalars()
            .all()
        )
        inside_count = 0
        outside_count = 0
        book_out_count = 0
        overdue_count = 0
        on_leave_count = 0
        items: list[LivingInPersonItem] = []

        for person in rows:
            if unit_filter and unit_filter not in (person.unit_or_org or "").lower():
                continue
            on_leave = _is_living_in_on_leave(person, now_utc=now_utc)
            overdue = _is_living_in_overdue(
                person, now_utc=now_utc, cutoff_time_ist=cutoff_time_ist
            )
            if person.presence_state is PresenceState.INSIDE:
                inside_count += 1
            else:
                outside_count += 1
                if on_leave:
                    on_leave_count += 1
                else:
                    book_out_count += 1
                    if overdue:
                        overdue_count += 1
            if presence_filter is not None and person.presence_state is not presence_filter:
                continue
            if overdue_only and not overdue:
                continue
            last_punch = _ensure_aware_utc_opt(person.last_accepted_punch_at)
            mins_out = (
                max(0, int((now_utc - last_punch).total_seconds() // 60))
                if person.presence_state is PresenceState.OUTSIDE and last_punch is not None
                else None
            )
            items.append(
                LivingInPersonItem(
                    identity_id=person.id,
                    display_pass_code=person.display_pass_code,
                    service_or_emp_no=person.service_or_emp_no,
                    rank_or_title=person.rank_or_title,
                    full_name=person.full_name,
                    unit_or_org=person.unit_or_org,
                    quarter_or_address=person.quarter_or_address,
                    phone=person.phone,
                    presence_state=person.presence_state,
                    last_accepted_punch_at=last_punch,
                    last_gate_id=person.last_gate_id,
                    minutes_outside=mins_out,
                    is_overdue_outside=overdue,
                    is_on_leave_ignored=on_leave,
                    leave_ignored_from=_ensure_aware_utc_opt(person.leave_ignored_from),
                    leave_ignored_until=_ensure_aware_utc_opt(person.leave_ignored_until),
                    leave_reason=person.leave_reason,
                )
            )
        items.sort(
            key=lambda x: (
                not x.is_overdue_outside,
                x.presence_state is PresenceState.INSIDE,
                x.full_name,
            )
        )
        return LivingInTrackerResponse(
            as_of_utc=now_utc,
            cutoff_time_ist=cutoff_time_ist,
            total_living_in=inside_count + outside_count,
            inside_count=inside_count,
            outside_count=outside_count,
            book_out_count=book_out_count,
            overdue_outside_count=overdue_count,
            on_leave_outside_count=on_leave_count,
            items=items,
        )

    async def set_living_in_leave(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
        payload: LivingInLeaveRequest | None,
        actor: OperatorPrincipal,
    ) -> LivingInPersonItem:
        """Set or clear a Living-In leave/holiday period in DB so curfew does not alert."""
        person = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == identity_id).limit(1)
            )
        ).scalar_one_or_none()
        if person is None:
            raise CommandNotFoundError(f"Identity {identity_id} not found")
        now_utc = datetime.now(UTC)
        before_leave = {
            "leave_ignored_from": (
                person.leave_ignored_from.isoformat() if person.leave_ignored_from else None
            ),
            "leave_ignored_until": (
                person.leave_ignored_until.isoformat() if person.leave_ignored_until else None
            ),
            "leave_reason": person.leave_reason,
        }
        if payload is None:
            person.leave_ignored_from = None
            person.leave_ignored_until = None
            person.leave_reason = None
            action_name = "LIVING_IN_LEAVE_CLEARED"
        else:
            person.leave_ignored_from = _input_dt_to_utc(payload.leave_from)
            person.leave_ignored_until = _input_dt_to_utc(payload.leave_until)
            person.leave_reason = payload.reason
            action_name = "LIVING_IN_LEAVE_SET"
        person.updated_at = now_utc

        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type=action_name,
            target_type="identities",
            target_id=person.display_pass_code,
            before_state=before_leave,
            after_state={
                "leave_ignored_from": (
                    person.leave_ignored_from.isoformat() if person.leave_ignored_from else None
                ),
                "leave_ignored_until": (
                    person.leave_ignored_until.isoformat() if person.leave_ignored_until else None
                ),
                "leave_reason": person.leave_reason,
            },
        )
        await session.commit()
        cutoff_time_ist = "20:00"
        if self._policy_service is not None:
            cutoff_time_ist = (
                await self._policy_service.get_active_policy(session)
            ).living_in_cutoff_time_ist
        return LivingInPersonItem(
            identity_id=person.id,
            display_pass_code=person.display_pass_code,
            service_or_emp_no=person.service_or_emp_no,
            rank_or_title=person.rank_or_title,
            full_name=person.full_name,
            unit_or_org=person.unit_or_org,
            quarter_or_address=person.quarter_or_address,
            phone=person.phone,
            presence_state=person.presence_state,
            last_accepted_punch_at=_ensure_aware_utc_opt(person.last_accepted_punch_at),
            last_gate_id=person.last_gate_id,
            minutes_outside=None,
            is_overdue_outside=_is_living_in_overdue(
                person, now_utc=now_utc, cutoff_time_ist=cutoff_time_ist
            ),
            is_on_leave_ignored=_is_living_in_on_leave(person, now_utc=now_utc),
            leave_ignored_from=_ensure_aware_utc_opt(person.leave_ignored_from),
            leave_ignored_until=_ensure_aware_utc_opt(person.leave_ignored_until),
            leave_reason=person.leave_reason,
        )

    async def manual_living_in_presence(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
        payload: LivingInManualPresenceRequest,
        actor: OperatorPrincipal,
    ) -> ManualCheckoutResponse:
        """Manually mark a Living-In personnel returned INSIDE or exited OUTSIDE with audit."""
        person = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == identity_id).limit(1)
            )
        ).scalar_one_or_none()
        if person is None:
            raise CommandNotFoundError(f"Identity {identity_id} not found")

        now_utc = datetime.now(UTC)
        previous_state = person.presence_state.value
        decision = (
            PunchDecision.ACCEPTED_IN
            if payload.target_presence is PresenceState.INSIDE
            else PunchDecision.ACCEPTED_OUT
        )
        person.presence_state = payload.target_presence
        person.last_accepted_punch_at = now_utc
        person.last_gate_id = payload.gate_id
        person.last_device_serial = "COMMAND-WORKSTATION"
        person.updated_at = now_utc

        await self._tx_logger.record_gate_transaction(
            session,
            event_time=now_utc,
            device_serial="COMMAND-WORKSTATION",
            device_display_name=f"Living-In Roll Call ({payload.gate_id})",
            gate_id=payload.gate_id,
            device_pin=person.device_pin or 0,
            verify_method=VerificationMethod.SENTRY_OVERRIDE_BIO,
            decision=decision,
            resulting_presence=payload.target_presence,
            identity_id=person.id,
            service_no_snapshot=person.display_pass_code,
            full_name_snapshot=person.full_name,
            category_snapshot=person.category.value,
            approver_lineage={
                "manual_action_by": format_manual_actor_label(actor),
                "manual_rollcall_by": actor.service_no,
                "actor_rank": actor.rank,
                "actor_full_name": actor.full_name,
                "reason_note": payload.reason_note,
            },
        )
        resolved_ids = await self._resolve_subject_alerts(
            session,
            subject_kind=ManualCheckoutSubjectKind.IDENTITY,
            subject_id=person.id,
            actor_service_no=actor.service_no,
            resolved_at=now_utc,
            resolution_note=f"LIVING_IN_MANUAL: {payload.reason_note}"[:240],
        )
        audit_entry = await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="LIVING_IN_MANUAL_PRESENCE",
            target_type="identities",
            target_id=person.display_pass_code,
            before_state={"presence_state": previous_state},
            after_state={
                "presence_state": payload.target_presence.value,
                "gate_id": payload.gate_id,
                "reason_note": payload.reason_note,
            },
        )
        await session.commit()
        return ManualCheckoutResponse(
            subject_kind=ManualCheckoutSubjectKind.IDENTITY,
            subject_id=person.id,
            identifier_code=person.display_pass_code,
            previous_state=previous_state,
            resulting_state=payload.target_presence.value,
            gate_id=payload.gate_id,
            checked_out_at=now_utc,
            resolved_alert_ids=resolved_ids,
            rfid_card_released=None,
            audit_id=audit_entry.audit_id,
        )

    async def update_living_in_cutoff(
        self,
        session: AsyncSession,
        *,
        payload: LivingInCutoffUpdateRequest,
        actor: OperatorPrincipal,
    ) -> str:
        """Persist updated Living-In daily cutoff time in append-only active station policy."""
        now_utc = datetime.now(UTC)
        if self._policy_service is not None:
            await self._policy_service.ensure_persisted_defaults(session)
        current_row = (
            await session.execute(
                select(StationPolicyVersion)
                .where(StationPolicyVersion.is_active.is_(True))
                .limit(1)
            )
        ).scalar_one_or_none()
        base_payload = (
            StationPolicyPayload.model_validate(current_row.policy_payload)
            if current_row is not None
            else StationPolicyPayload()
        )
        next_payload = StationPolicyPayload.model_validate(
            {
                **base_payload.model_dump(mode="python"),
                "living_in_cutoff_time_ist": payload.cutoff_time_ist,
            }
        )
        max_ver = (
            await session.execute(select(func.max(StationPolicyVersion.version_no)))
        ).scalar_one_or_none() or 0
        if current_row is not None:
            current_row.is_active = False
        new_row = StationPolicyVersion(
            version_no=int(max_ver) + 1,
            policy_id=uuid4(),
            is_active=True,
            change_summary=payload.change_summary,
            policy_payload=next_payload.model_dump(mode="json"),
            created_by_service_no=actor.service_no,
            approver_stamp_json=None,
            created_at=now_utc,
        )
        session.add(new_row)
        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="LIVING_IN_CUTOFF_UPDATED",
            target_type="STATION_POLICY_VERSION",
            target_id=f"v{new_row.version_no}",
            before_state={"living_in_cutoff_time_ist": base_payload.living_in_cutoff_time_ist},
            after_state={"living_in_cutoff_time_ist": payload.cutoff_time_ist},
        )
        await session.commit()
        if self._policy_service is not None:
            self._policy_service.invalidate_cache()
        return payload.cutoff_time_ist

    @staticmethod
    def _filter_drilldown_response(
        response: CommandKpiDrilldownResponse,
        *,
        gate_id: str | None = None,
        residency_type: str | None = None,
        category: StationCategory | None = None,
        search: str | None = None,
    ) -> CommandKpiDrilldownResponse:
        gate_q = gate_id.strip().upper() if gate_id and gate_id.strip() else None
        res_q = (
            residency_type.strip().upper() if residency_type and residency_type.strip() else None
        )
        cat_q = category.value if category is not None else None
        search_q = search.strip().lower() if search and search.strip() else None

        if not any((gate_q, res_q, cat_q, search_q)):
            return response

        filtered_items = [
            item
            for item in response.items
            if (not gate_q or item.gate_id.upper() == gate_q)
            and (not res_q or (item.residency_type or "").upper() == res_q)
            and (not cat_q or item.category_or_zone.upper() == cat_q)
            and (
                not search_q
                or any(
                    search_q in hay.lower()
                    for hay in (
                        item.display_name,
                        item.identifier_code,
                        item.unit_or_host or "",
                        item.phone or "",
                        item.gate_id,
                    )
                )
            )
        ]
        filtered_living = [
            item
            for item in response.living_in_items
            if (not gate_q or (item.last_gate_id or "").upper() == gate_q)
            and (
                not search_q
                or any(
                    search_q in hay.lower()
                    for hay in (
                        item.full_name,
                        item.display_pass_code,
                        item.service_or_emp_no or "",
                        item.unit_or_org or "",
                        item.phone or "",
                        item.quarter_or_address or "",
                    )
                )
            )
        ]
        filtered_alerts = [
            al
            for al in response.alerts
            if (not gate_q or al.gate_id.upper() == gate_q)
            and (
                not search_q
                or any(
                    search_q in hay.lower()
                    for hay in (
                        al.alert_kind.value,
                        al.subject_display_name,
                        al.detail_message,
                        al.subject_code,
                    )
                )
            )
        ]
        if response.living_in_items:
            count = len(filtered_living)
        elif response.alerts:
            count = len(filtered_alerts)
        else:
            count = len(filtered_items)
        return CommandKpiDrilldownResponse(
            box_key=response.box_key,
            title=response.title,
            total_count=count,
            items=filtered_items,
            living_in_items=filtered_living,
            alerts=filtered_alerts,
        )

    async def get_kpi_drilldown(
        self,
        session: AsyncSession,
        *,
        box_key: str,
        unit_or_org: str | None = None,
        residency_type: str | None = None,
        gate_id: str | None = None,
        category: StationCategory | None = None,
        search: str | None = None,
    ) -> CommandKpiDrilldownResponse:
        """Return contactable roster popup items for any Station Live Command KPI card."""
        normalized_box = box_key.strip().upper()
        result: CommandKpiDrilldownResponse
        if normalized_box in {
            "LIVING_IN",
            "LIVING_IN_OUTSIDE",
            "LIVING_IN_BOOK_OUT",
            "LIVING_IN_OVERDUE",
        }:
            presence_f = (
                PresenceState.OUTSIDE
                if normalized_box
                in {"LIVING_IN_OUTSIDE", "LIVING_IN_BOOK_OUT", "LIVING_IN_OVERDUE"}
                else None
            )
            tracker = await self.get_living_in_tracker(
                session,
                presence_filter=presence_f,
                overdue_only=(normalized_box == "LIVING_IN_OVERDUE"),
                unit_or_org=unit_or_org,
            )
            filtered_living_items = (
                [item for item in tracker.items if not item.is_on_leave_ignored]
                if normalized_box == "LIVING_IN_BOOK_OUT"
                else tracker.items
            )
            title = (
                f"Living In Book Out (Excl. Leave) — Cutoff {tracker.cutoff_time_ist} IST"
                if normalized_box == "LIVING_IN_BOOK_OUT"
                else f"Living In (Cpl & Below) — Cutoff {tracker.cutoff_time_ist} IST"
            )
            result = CommandKpiDrilldownResponse(
                box_key=normalized_box,
                title=title,
                total_count=len(filtered_living_items),
                living_in_items=filtered_living_items,
            )
        elif normalized_box == "TECH_AREA_STILL_NOT_OUT":
            tech_items = await self._collect_tech_area_still_not_out(
                session,
                now_utc=datetime.now(UTC),
                residency_type=residency_type,
                unit_or_org=unit_or_org,
            )
            result = CommandKpiDrilldownResponse(
                box_key=normalized_box,
                title="Technical Area — Still Not Out (Shift / Pass Expired)",
                total_count=len(tech_items),
                items=tech_items,
            )
        elif normalized_box == "OPEN_ALERTS":
            alerts = await self.list_watchdog_alerts(session, limit=200)
            open_only = [
                a for a in alerts if a.status in {AlertStatus.OPEN, AlertStatus.ACKNOWLEDGED}
            ]
            result = CommandKpiDrilldownResponse(
                box_key=normalized_box,
                title="Open Watchdog & Security Alerts",
                total_count=len(open_only),
                alerts=open_only,
            )
        elif normalized_box == "TOTAL_INSIDE":
            rows = await self.list_entered_not_exited(
                session,
                exclude_quarter_residents=False,
                residency_type=residency_type,
                unit_or_org=unit_or_org,
            )
            only_people = [r for r in rows if r.subject_kind is ManualCheckoutSubjectKind.IDENTITY]
            result = CommandKpiDrilldownResponse(
                box_key=normalized_box,
                title="All Personnel Currently Inside Base",
                total_count=len(only_people),
                items=only_people,
            )
        elif normalized_box == "QUARTER_RESIDENTS":
            rows = await self.list_entered_not_exited(
                session,
                exclude_quarter_residents=False,
                residency_type=ResidencyType.INSIDE_QUARTER.value,
                unit_or_org=unit_or_org,
            )
            only_people = [r for r in rows if r.subject_kind is ManualCheckoutSubjectKind.IDENTITY]
            result = CommandKpiDrilldownResponse(
                box_key=normalized_box,
                title="Station Quarter Residents Inside",
                total_count=len(only_people),
                items=only_people,
            )
        elif normalized_box == "OUTSIDE_WORKERS":
            rows = await self.list_entered_not_exited(
                session,
                exclude_quarter_residents=True,
                residency_type=residency_type,
                unit_or_org=unit_or_org,
            )
            only_people = [r for r in rows if r.subject_kind is ManualCheckoutSubjectKind.IDENTITY]
            result = CommandKpiDrilldownResponse(
                box_key=normalized_box,
                title="External Workers & Contractors Inside",
                total_count=len(only_people),
                items=only_people,
            )
        elif normalized_box == "ACTIVE_VISITORS":
            rows = await self.list_entered_not_exited(
                session,
                exclude_quarter_residents=False,
                unit_or_org=unit_or_org,
            )
            visitors = [r for r in rows if r.subject_kind is ManualCheckoutSubjectKind.VISITOR_PASS]
            result = CommandKpiDrilldownResponse(
                box_key=normalized_box,
                title="Active Checked-In Visitors Inside",
                total_count=len(visitors),
                items=visitors,
            )
        elif normalized_box == "VEHICLES_INSIDE":
            rows = await self.list_entered_not_exited(
                session,
                exclude_quarter_residents=False,
                unit_or_org=unit_or_org,
            )
            vehicles = [r for r in rows if r.subject_kind is ManualCheckoutSubjectKind.VEHICLE]
            result = CommandKpiDrilldownResponse(
                box_key=normalized_box,
                title="Vehicles Inside Base",
                total_count=len(vehicles),
                items=vehicles,
            )
        else:
            all_rows = await self.list_entered_not_exited(
                session,
                exclude_quarter_residents=False,
                residency_type=residency_type,
                unit_or_org=unit_or_org,
            )
            result = CommandKpiDrilldownResponse(
                box_key=normalized_box,
                title="Station Presence Roster",
                total_count=len(all_rows),
                items=all_rows,
            )
        return self._filter_drilldown_response(
            result,
            gate_id=gate_id,
            residency_type=residency_type,
            category=category,
            search=search,
        )

    async def export_command_report(
        self,
        session: AsyncSession,
        *,
        kind: str,
        export_format: str,
        exclude_quarter_residents: bool = False,
        residency_type: str | None = None,
        unit_or_org: str | None = None,
        gate_id: str | None = None,
        name: str | None = None,
        identity_id: UUID | None = None,
        service_no: str | None = None,
        search: str | None = None,
        category: StationCategory | None = None,
        box_key: str | None = None,
        decision: PunchDecision | None = None,
        from_time: datetime | None = None,
        to_time: datetime | None = None,
        actor: OperatorPrincipal | None = None,
    ) -> tuple[bytes, str, str]:
        """Export command evacuation, Living-In, KPI drilldown, or transaction logs."""
        if actor is not None and self._policy_service is not None:
            await self._policy_service.assert_role_capability(
                session,
                actor=actor,
                capability_key=RoleCapabilityKey.EXPORT_EVACUATION_AND_DAILY_REPORTS,
            )
        norm_kind = kind.strip().lower()
        norm_fmt = export_format.strip().lower()
        stamp = datetime.now(UTC).astimezone(_IST_TZ).strftime("%Y%m%d_%H%M")

        if norm_kind == "kpi_drilldown" and box_key:
            drill = await self.get_kpi_drilldown(
                session,
                box_key=box_key,
                unit_or_org=unit_or_org,
                residency_type=residency_type,
                gate_id=gate_id,
                category=category,
                search=search,
            )
            title = f"AFS Sulur — {drill.title}"
            subtitle = f"Filtered Records: {drill.total_count} | Generated: {stamp} IST"
            if drill.living_in_items:
                headers = [
                    "Pass Number",
                    "Service No",
                    "Rank",
                    "Full Name",
                    "Unit",
                    "Phone",
                    "Presence",
                    "Status",
                ]
                rows = [
                    [
                        r.display_pass_code,
                        r.service_or_emp_no or "",
                        r.rank_or_title or "",
                        r.full_name,
                        r.unit_or_org or "",
                        r.phone or "",
                        r.presence_state.value,
                        "ON HOLIDAY/LEAVE"
                        if r.is_on_leave_ignored
                        else ("OVERDUE OUTSIDE" if r.is_overdue_outside else "NORMAL"),
                    ]
                    for r in drill.living_in_items
                ]
            elif drill.alerts:
                headers = [
                    "Triggered (IST)",
                    "Severity",
                    "Status",
                    "Gate",
                    "Alert Kind",
                    "Subject",
                    "Identifier",
                    "Detail",
                ]
                rows = [
                    [
                        a.triggered_at.astimezone(_IST_TZ).strftime("%Y-%m-%d %H:%M"),
                        a.severity.value,
                        a.status.value,
                        a.gate_id,
                        a.alert_kind.value,
                        a.subject_display_name,
                        a.subject_code,
                        a.detail_message,
                    ]
                    for a in drill.alerts
                ]
            else:
                headers = [
                    "Type",
                    "Identifier",
                    "Name / Vehicle",
                    "Category",
                    "Residency",
                    "Unit / Host",
                    "Phone",
                    "Gate",
                    "Entered (IST)",
                    "Duration (min)",
                ]
                rows = [
                    [
                        r.subject_kind.value,
                        r.identifier_code,
                        r.display_name,
                        r.category_or_zone,
                        r.residency_type or "",
                        r.unit_or_host or "",
                        r.phone or "",
                        r.gate_id,
                        r.entered_at.astimezone(_IST_TZ).strftime("%Y-%m-%d %H:%M"),
                        str(r.duration_inside_minutes),
                    ]
                    for r in drill.items
                ]
            file_stem = f"afs_sulur_{drill.box_key.lower()}_{stamp}"
        elif norm_kind == "living_in":
            tracker = await self.get_living_in_tracker(session, unit_or_org=unit_or_org)
            title = "AFS Sulur — Living-In (Cpl & Below) Roster"
            subtitle = (
                f"Daily Return Cutoff: {tracker.cutoff_time_ist} IST | "
                f"Total: {tracker.total_living_in} | "
                f"Outside: {tracker.outside_count} | "
                f"Overdue: {tracker.overdue_outside_count}"
            )
            headers = [
                "Pass Number",
                "Service No",
                "Rank",
                "Full Name",
                "Unit",
                "Quarter / Billet",
                "Phone",
                "Presence",
                "Status",
                "Leave Window",
            ]
            rows = [
                [
                    r.display_pass_code,
                    r.service_or_emp_no or "",
                    r.rank_or_title or "",
                    r.full_name,
                    r.unit_or_org or "",
                    r.quarter_or_address or "",
                    r.phone or "",
                    r.presence_state.value,
                    "ON HOLIDAY/LEAVE"
                    if r.is_on_leave_ignored
                    else ("OVERDUE OUTSIDE" if r.is_overdue_outside else "NORMAL"),
                    (
                        f"{r.leave_ignored_from.astimezone(_IST_TZ).strftime('%d-%b %H:%M')} -> "
                        f"{r.leave_ignored_until.astimezone(_IST_TZ).strftime('%d-%b %H:%M')}"
                    )
                    if r.leave_ignored_from and r.leave_ignored_until
                    else "",
                ]
                for r in tracker.items
            ]
            file_stem = f"afs_sulur_living_in_{stamp}"
        elif norm_kind == "logs":
            log_rows = await self.search_gate_logs(
                session,
                name=name,
                identity_id=identity_id,
                service_no=service_no,
                search=search,
                category=category,
                gate_id=gate_id,
                unit_or_org=unit_or_org,
                residency_type=residency_type,
                decision=decision,
                from_time=from_time,
                to_time=to_time,
                limit=500,
            )
            title = "AFS Sulur — Gate Transaction Logs"
            subtitle = f"Exported {len(log_rows)} transactions at {stamp} IST"
            headers = [
                "Time (IST)",
                "Pass Number",
                "Name",
                "Category",
                "Residency",
                "Unit",
                "Gate",
                "Method",
                "Decision",
                "Presence",
                "Attribution",
            ]
            rows = [
                [
                    tx.event_time.astimezone(_IST_TZ).strftime("%Y-%m-%d %H:%M:%S"),
                    tx.service_no_snapshot or str(tx.device_pin),
                    tx.full_name_snapshot or "",
                    tx.category_snapshot or "",
                    tx.residency_type or "",
                    tx.unit_or_org or "",
                    tx.gate_id,
                    tx.verify_method.value,
                    tx.decision.value,
                    tx.resulting_presence.value if tx.resulting_presence else "",
                    tx.manual_action_by or "",
                ]
                for tx in log_rows
            ]
            file_stem = f"afs_sulur_gate_logs_{stamp}"
        else:
            muster = await self.list_entered_not_exited(
                session,
                exclude_quarter_residents=exclude_quarter_residents,
                residency_type=residency_type,
                unit_or_org=unit_or_org,
                gate_id=gate_id,
            )
            title = "AFS Sulur — Station Emergency Evacuation & Presence Muster"
            subtitle = f"Total Inside: {len(muster)} | Generated: {stamp} IST"
            headers = [
                "Type",
                "Identifier",
                "Name / Vehicle",
                "Category / Zone",
                "Residency",
                "Unit / Host",
                "Phone",
                "Gate",
                "Entered (IST)",
                "Duration (min)",
                "Overstay",
            ]
            rows = [
                [
                    item.subject_kind.value,
                    item.identifier_code,
                    item.display_name,
                    item.category_or_zone,
                    item.residency_type or "",
                    item.unit_or_host or "",
                    item.phone or "",
                    item.gate_id,
                    item.entered_at.astimezone(_IST_TZ).strftime("%Y-%m-%d %H:%M"),
                    str(item.duration_inside_minutes),
                    "YES" if item.is_overstay else "NO",
                ]
                for item in muster
            ]
            file_stem = f"afs_sulur_evacuation_roll_{stamp}"

        if norm_fmt == "pdf":
            return (
                build_tabular_pdf_bytes(title=title, subtitle=subtitle, headers=headers, rows=rows),
                "application/pdf",
                f"{file_stem}.pdf",
            )
        if norm_fmt == "docx":
            return (
                build_tabular_docx_bytes(
                    title=title, subtitle=subtitle, headers=headers, rows=rows
                ),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                f"{file_stem}.docx",
            )
        if norm_fmt == "xlsx":
            return (
                build_tabular_xlsx_bytes(
                    sheet_name=norm_kind or "Report", headers=headers, rows=rows
                ),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                f"{file_stem}.xlsx",
            )
        buf = io.StringIO(newline="")
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow(headers)
        for row in rows:
            writer.writerow(["" if v is None else str(v) for v in row])
        return buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8", f"{file_stem}.csv"

    async def export_evacuation_roll_csv(
        self,
        session: AsyncSession,
        *,
        exclude_quarter_residents: bool = False,
        actor: OperatorPrincipal | None = None,
    ) -> str:
        """Generate RFC-4180 emergency evacuation muster CSV for everyone currently on base."""
        if actor is not None and self._policy_service is not None:
            await self._policy_service.assert_role_capability(
                session,
                actor=actor,
                capability_key=RoleCapabilityKey.EXPORT_EVACUATION_AND_DAILY_REPORTS,
            )
        items = await self.list_entered_not_exited(
            session,
            exclude_quarter_residents=exclude_quarter_residents,
        )
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer, lineterminator="\r\n")
        writer.writerow(
            [
                "subject_kind",
                "subject_id",
                "identifier_code",
                "display_name",
                "category_or_zone",
                "unit_or_host",
                "residency_type",
                "gate_id",
                "entered_at_ist",
                "duration_inside_minutes",
                "is_overstay",
                "approved_by_summary",
            ]
        )
        for item in items:
            entered_ist = item.entered_at.astimezone(_IST_TZ).isoformat()
            writer.writerow(
                [
                    item.subject_kind.value,
                    str(item.subject_id),
                    item.identifier_code,
                    item.display_name,
                    item.category_or_zone,
                    item.unit_or_host or "",
                    str(item.residency_type) if item.residency_type is not None else "",
                    item.gate_id,
                    entered_ist,
                    str(item.duration_inside_minutes),
                    "YES" if item.is_overstay else "NO",
                    item.approved_by_summary,
                ]
            )
        return buffer.getvalue()

"""Unified station-wide search engine across identities, vehicles, visitors, forms, BA & devices."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.models.audit_ledger import ForensicAuditLedger
from core_server.models.device import DeviceRecord
from core_server.models.identity import IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.vehicle import VehicleRecord
from core_server.models.visitor_rfid import BreathalyzerCheck, VisitorPass
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.services.form_template_service import FormTemplateService
from shared_contracts.enums import (
    BreathalyzerResult,
    FormTargetScope,
    IdentityStatus,
    PresenceState,
    SystemRole,
    UniversalSearchCategory,
    VehicleStatus,
    VisitorPassStatus,
)
from shared_contracts.schemas import (
    FormTemplateResponse,
    UniversalSearchHit,
    UniversalSearchMatchHighlight,
    UniversalSearchResponse,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_MAX_SCAN_PER_TABLE = 1200


def _ensure_aware_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_IST_TZ).astimezone(UTC)
    return dt.astimezone(UTC)


def _norm(value: str | None) -> str:
    return value.strip().lower() if value else ""


def _stringify_val(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "YES" if value else "NO"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value if v is not None)
    if isinstance(value, dict):
        return " ".join(f"{k}: {v}" for k, v in value.items() if v is not None)
    return str(value)


def _identity_tone(status: IdentityStatus) -> Literal["green", "yellow", "red", "blue", "neutral"]:
    if status is IdentityStatus.ACTIVE:
        return "green"
    if status is IdentityStatus.PENDING_APPROVAL:
        return "yellow"
    return "red"


def _vehicle_tone(
    status: VehicleStatus,
    *,
    is_blacklisted: bool,
) -> Literal["green", "yellow", "red", "blue", "neutral"]:
    if is_blacklisted or status is VehicleStatus.BLACKLISTED:
        return "red"
    if status is VehicleStatus.ACTIVE:
        return "green"
    return "yellow"


def _visitor_tone(
    status: VisitorPassStatus,
) -> Literal["green", "yellow", "red", "blue", "neutral"]:
    if status is VisitorPassStatus.CHECKED_IN_ACTIVE:
        return "green"
    if status is VisitorPassStatus.OVERSTAY_ALERT:
        return "yellow"
    if status is VisitorPassStatus.REVOKED:
        return "red"
    return "neutral"


def _ba_tone(
    result: BreathalyzerResult,
) -> Literal["green", "yellow", "red", "blue", "neutral"]:
    if result is BreathalyzerResult.PASS_ZERO_BAC:
        return "green"
    if result is BreathalyzerResult.FAIL_POSITIVE_BAC:
        return "red"
    return "yellow"


def _evaluate_field_matches(
    *,
    builtin_fields: list[tuple[str, str, Any]],
    custom_metadata: dict[str, Any] | None,
    field_labels: dict[str, str],
    query_tokens: list[str],
    target_field_key: str | None,
    target_field_value: str | None,
) -> tuple[bool, float, list[UniversalSearchMatchHighlight], dict[str, str]]:
    """Match free-text tokens + structured field_key/field_value filters against a record."""
    custom = custom_metadata or {}
    custom_preview: dict[str, str] = {}
    all_entries: list[
        tuple[str, str, str, Literal["BUILTIN", "CUSTOM_FORM_FIELD", "FORM_SCHEMA", "SYSTEM"]]
    ] = []

    for fkey, flabel, raw in builtin_fields:
        txt = _stringify_val(raw).strip()
        if txt:
            all_entries.append((fkey, field_labels.get(fkey, flabel), txt, "BUILTIN"))

    for ckey, raw in custom.items():
        if ckey.startswith("excel_import_"):
            continue
        txt = _stringify_val(raw).strip()
        label = field_labels.get(ckey, ckey.replace("_", " ").title())
        if txt:
            custom_preview[label] = txt[:140]
            all_entries.append((ckey, label, txt, "CUSTOM_FORM_FIELD"))

    if target_field_key:
        tf_norm = _norm(target_field_key)
        matching_target_entries = [
            e
            for e in all_entries
            if _norm(e[0]) == tf_norm or tf_norm in _norm(e[0]) or tf_norm in _norm(e[1])
        ]
        if not matching_target_entries:
            return False, 0.0, [], custom_preview
        if target_field_value:
            val_norm = _norm(target_field_value)
            matched_val_entries = [e for e in matching_target_entries if val_norm in _norm(e[2])]
            if not matched_val_entries:
                return False, 0.0, [], custom_preview
            matching_target_entries = matched_val_entries
    else:
        matching_target_entries = []
        if target_field_value:
            val_norm = _norm(target_field_value)
            matching_target_entries = [
                e for e in all_entries if val_norm in _norm(e[2]) or val_norm in _norm(e[1])
            ]
            if not matching_target_entries:
                return False, 0.0, [], custom_preview

    highlights: list[UniversalSearchMatchHighlight] = []
    seen_hl: set[tuple[str, str]] = set()

    for fkey, flabel, txt, src in matching_target_entries[:4]:
        hl_key = (fkey, txt)
        if hl_key not in seen_hl:
            seen_hl.add(hl_key)
            highlights.append(
                UniversalSearchMatchHighlight(
                    field_key=fkey,
                    field_label=flabel,
                    matched_value=txt[:160],
                    source=src,
                )
            )

    if not query_tokens:
        score = 8.0 if target_field_key else 1.0
        return True, score, highlights[:4], custom_preview

    score = 0.0
    matched_tokens = 0
    for token in query_tokens:
        token_hit = False
        for fkey, flabel, txt, src in all_entries:
            low_val = txt.lower()
            low_label = flabel.lower()
            low_key = fkey.lower()
            if low_val == token or low_key == token:
                score += 12.0
                token_hit = True
            elif low_val.startswith(token) or low_key.startswith(token):
                score += 7.0
                token_hit = True
            elif token in low_val or token in low_label or token in low_key:
                score += 4.0
                token_hit = True
            else:
                continue

            hl_key = (fkey, txt)
            if hl_key not in seen_hl and len(highlights) < 5:
                seen_hl.add(hl_key)
                highlights.append(
                    UniversalSearchMatchHighlight(
                        field_key=fkey,
                        field_label=flabel,
                        matched_value=txt[:160],
                        source=src,
                    )
                )
        if token_hit:
            matched_tokens += 1

    if matched_tokens < len(query_tokens):
        return False, 0.0, [], custom_preview

    return True, score, highlights, custom_preview


class SearchService:
    """Universal cross-entity & custom-form-field search engine for AFS Sulur."""

    def __init__(self, *, form_service: FormTemplateService) -> None:
        self._form_service = form_service

    async def universal_search(
        self,
        session: AsyncSession,
        *,
        principal: OperatorPrincipal,
        query: str = "",
        category: UniversalSearchCategory | None = None,
        template_key: str | None = None,
        field_key: str | None = None,
        field_value: str | None = None,
        unit_or_org: str | None = None,
        residency_type: str | None = None,
        presence_state: PresenceState | None = None,
        limit: int = 80,
    ) -> UniversalSearchResponse:
        """Search across passes, vehicles, visitors, forms/fields, BA, devices & admin logs."""
        cleaned_query = query.strip()
        cleaned_tpl = (
            template_key.strip().upper() if template_key and template_key.strip() else None
        )
        cleaned_field = field_key.strip() if field_key and field_key.strip() else None
        cleaned_fval = field_value.strip() if field_value and field_value.strip() else None
        cleaned_unit = unit_or_org.strip().lower() if unit_or_org and unit_or_org.strip() else None
        cleaned_residency = (
            residency_type.strip().upper() if residency_type and residency_type.strip() else None
        )
        has_roster_filters = bool(cleaned_unit or cleaned_residency or presence_state is not None)
        tokens = [tok for tok in cleaned_query.lower().split() if tok]

        templates = await self._form_service.list_templates(session, active_only=False)
        templates_by_key: dict[str, FormTemplateResponse] = {
            tpl.template_key: tpl for tpl in templates
        }
        global_field_labels: dict[str, str] = {}
        per_tpl_field_labels: dict[str, dict[str, str]] = {}
        for tpl in templates:
            t_labels: dict[str, str] = {}
            for fld in tpl.schema_payload.fields:
                t_labels[fld.field_key] = fld.label
                global_field_labels.setdefault(fld.field_key, fld.label)
            per_tpl_field_labels[tpl.template_key] = t_labels

        def labels_for_tpl(tpl_key: str | None, fallback_scope: FormTargetScope) -> dict[str, str]:
            if tpl_key and tpl_key in per_tpl_field_labels:
                return per_tpl_field_labels[tpl_key]
            if fallback_scope.value in per_tpl_field_labels:
                return per_tpl_field_labels[fallback_scope.value]
            return global_field_labels

        hits_all: list[UniversalSearchHit] = []

        # 1. Dynamic Form Templates & Individual Form Fields
        if not has_roster_filters:
            tpl_hits, field_hits = self._search_forms_and_fields(
                templates=templates,
                tokens=tokens,
                template_key=cleaned_tpl,
                field_key=cleaned_field,
                field_value=cleaned_fval,
            )
            hits_all.extend(tpl_hits)
            hits_all.extend(field_hits)

        # 2. Personnel & Passes
        id_stmt = (
            select(IdentityProfile)
            .order_by(IdentityProfile.updated_at.desc())
            .limit(_MAX_SCAN_PER_TABLE)
        )
        if cleaned_tpl and (
            cleaned_tpl not in templates_by_key
            or not templates_by_key[cleaned_tpl].is_builtin_default
        ):
            id_stmt = id_stmt.where(IdentityProfile.form_template_key == cleaned_tpl)
        id_rows = list((await session.execute(id_stmt)).scalars().all())
        identities_by_id: dict[UUID, IdentityProfile] = {r.id: r for r in id_rows}

        for row in id_rows:
            if cleaned_tpl and not self._matches_template_scope(
                record_tpl_key=row.form_template_key,
                default_scope=f"PASS_{row.enrollment_module.value}",
                requested_tpl=cleaned_tpl,
                templates_by_key=templates_by_key,
            ):
                continue
            if cleaned_unit and cleaned_unit not in _norm(row.unit_or_org):
                continue
            if cleaned_residency and str(row.residency_type).upper() != cleaned_residency:
                continue
            if presence_state is not None and row.presence_state is not presence_state:
                continue
            labels = labels_for_tpl(
                row.form_template_key, FormTargetScope(f"PASS_{row.enrollment_module.value}")
            )
            matched, score, highlights, custom_preview = _evaluate_field_matches(
                builtin_fields=[
                    ("display_pass_code", "Pass Number", row.display_pass_code),
                    ("full_name", "Full Legal Name", row.full_name),
                    ("rank_or_title", "Rank / Title", row.rank_or_title),
                    ("service_or_emp_no", "Service / Emp No", row.service_or_emp_no),
                    ("category", "Station Category", row.category.value),
                    ("residency_type", "Residency", str(row.residency_type)),
                    ("status", "Pass Status", row.status.value),
                    ("unit_or_org", "Unit / Organization", row.unit_or_org),
                    ("trade_or_branch", "Trade / Branch", row.trade_or_branch),
                    ("quarter_or_address", "Quarter / Address", row.quarter_or_address),
                    ("phone", "Phone", row.phone),
                    ("father_name", "Father's Name", row.father_name),
                    ("id_card_number_masked", "ID Ref", row.id_card_number_masked),
                    (
                        "visible_identification_mark",
                        "Identification Mark",
                        row.visible_identification_mark,
                    ),
                    ("work_type", "Work Type", row.work_type),
                    ("work_place", "Work Place", row.work_place),
                    ("purpose_or_place", "ESM Purpose/Place", row.purpose_or_place),
                    ("rfid_card_no", "RFID Card No", row.rfid_card_no),
                    ("gov_id_type", "ID Proof Label", row.gov_id_type),
                    ("last_gate_id", "Last Gate", row.last_gate_id),
                    ("form_template_key", "Form Template", row.form_template_key),
                ],
                custom_metadata=row.custom_metadata,
                field_labels=labels,
                query_tokens=tokens,
                target_field_key=cleaned_field,
                target_field_value=cleaned_fval,
            )
            if not matched:
                continue
            tpl_meta = templates_by_key.get(row.form_template_key or "")
            name_prefix = f"{row.rank_or_title} " if row.rank_or_title else ""
            enriched_preview = {
                "Residency": str(row.residency_type),
                "Presence": row.presence_state.value,
                **({"Unit": row.unit_or_org} if row.unit_or_org else {}),
                **custom_preview,
            }
            hits_all.append(
                UniversalSearchHit(
                    hit_id=f"identity:{row.id}",
                    category=UniversalSearchCategory.IDENTITY,
                    entity_id=str(row.id),
                    primary_code=row.display_pass_code,
                    title=f"{name_prefix}{row.full_name}",
                    subtitle=(
                        f"{row.category.value} · {row.residency_type!s} "
                        f"· {row.presence_state.value}"
                        + (f" · {row.unit_or_org}" if row.unit_or_org else "")
                    ),
                    status_label=row.status.value,
                    status_tone=_identity_tone(row.status),
                    form_template_key=row.form_template_key
                    or f"PASS_{row.enrollment_module.value}",
                    form_template_title=tpl_meta.title if tpl_meta else None,
                    timestamp_utc=_ensure_aware_utc(row.updated_at),
                    relevance_score=score,
                    highlights=highlights,
                    metadata_preview=enriched_preview,
                )
            )

        # 3. Vehicles & ANPR Permits
        veh_rows = list(
            (
                await session.execute(
                    select(VehicleRecord)
                    .order_by(VehicleRecord.updated_at.desc())
                    .limit(_MAX_SCAN_PER_TABLE)
                )
            )
            .scalars()
            .all()
        )
        missing_owner_ids = {
            v.owner_identity_id for v in veh_rows if v.owner_identity_id not in identities_by_id
        }
        if missing_owner_ids:
            extra_owners = (
                (
                    await session.execute(
                        select(IdentityProfile).where(IdentityProfile.id.in_(missing_owner_ids))
                    )
                )
                .scalars()
                .all()
            )
            for owner_rec in extra_owners:
                identities_by_id[owner_rec.id] = owner_rec
        for v in veh_rows:
            if cleaned_tpl and not self._matches_template_scope(
                record_tpl_key=v.form_template_key,
                default_scope=FormTargetScope.VEHICLE_ENROLLMENT.value,
                requested_tpl=cleaned_tpl,
                templates_by_key=templates_by_key,
            ):
                continue
            owner = identities_by_id.get(v.owner_identity_id)
            if cleaned_unit and (not owner or cleaned_unit not in _norm(owner.unit_or_org)):
                continue
            if cleaned_residency and (
                not owner or str(owner.residency_type).upper() != cleaned_residency
            ):
                continue
            if presence_state is not None and v.presence_state is not presence_state:
                continue
            labels = labels_for_tpl(v.form_template_key, FormTargetScope.VEHICLE_ENROLLMENT)
            matched, score, highlights, custom_preview = _evaluate_field_matches(
                builtin_fields=[
                    ("plate_number_normalized", "Vehicle Plate Number", v.plate_number_normalized),
                    ("vehicle_pass_code", "Vehicle Pass Code", v.vehicle_pass_code),
                    ("vehicle_category", "Vehicle Category", v.vehicle_category.value),
                    ("make_model", "Make & Model", v.make_model),
                    ("color", "Vehicle Color", v.color),
                    ("station_permit_no", "Station Permit No", v.station_permit_no),
                    ("rfid_tag_uid", "UHF / FASTag EPC", v.rfid_tag_uid),
                    ("rc_number", "RC Number", v.rc_number),
                    ("dl_number", "DL Number", v.dl_number),
                    ("dl_holder_name", "DL Holder", v.dl_holder_name),
                    ("insurance_policy_no", "Insurance Policy", v.insurance_policy_no),
                    ("puc_number", "PUC Number", v.puc_number),
                    ("owner_name", "Owner Name", owner.full_name if owner else None),
                    (
                        "owner_pass_code",
                        "Owner Pass Code",
                        owner.display_pass_code if owner else None,
                    ),
                    ("status", "Vehicle Status", v.status.value),
                ],
                custom_metadata=v.custom_metadata,
                field_labels=labels,
                query_tokens=tokens,
                target_field_key=cleaned_field,
                target_field_value=cleaned_fval,
            )
            if not matched:
                continue
            tpl_meta = templates_by_key.get(v.form_template_key or "")
            hits_all.append(
                UniversalSearchHit(
                    hit_id=f"vehicle:{v.id}",
                    category=UniversalSearchCategory.VEHICLE,
                    entity_id=str(v.id),
                    primary_code=v.plate_number_normalized,
                    title=f"{v.plate_number_normalized} — {v.make_model} ({v.color})",
                    subtitle=(
                        f"{v.vehicle_pass_code}"
                        + (
                            f" · Owner: {owner.full_name} ({owner.display_pass_code})"
                            if owner
                            else ""
                        )
                    ),
                    status_label="BLACKLISTED" if v.is_blacklisted else v.status.value,
                    status_tone=_vehicle_tone(v.status, is_blacklisted=v.is_blacklisted),
                    form_template_key=v.form_template_key
                    or FormTargetScope.VEHICLE_ENROLLMENT.value,
                    form_template_title=tpl_meta.title if tpl_meta else None,
                    timestamp_utc=_ensure_aware_utc(v.updated_at),
                    relevance_score=score,
                    highlights=highlights,
                    metadata_preview=custom_preview,
                )
            )

        # 4. Visitor Passes & Serialized RFID
        vp_rows = list(
            (
                await session.execute(
                    select(VisitorPass)
                    .order_by(VisitorPass.updated_at.desc())
                    .limit(_MAX_SCAN_PER_TABLE)
                )
            )
            .scalars()
            .all()
        )
        visitors_by_id: dict[UUID, VisitorPass] = {r.id: r for r in vp_rows}
        for vp in vp_rows:
            if cleaned_tpl and not self._matches_template_scope(
                record_tpl_key=vp.form_template_key,
                default_scope=FormTargetScope.VISITOR_PASS.value,
                requested_tpl=cleaned_tpl,
                templates_by_key=templates_by_key,
            ):
                continue
            if cleaned_residency:
                continue
            if cleaned_unit and cleaned_unit not in (
                _norm(vp.host_quarter_or_unit) + " " + _norm(vp.place_of_visit)
            ):
                continue
            if presence_state is not None:
                is_inside_visitor = vp.status in {
                    VisitorPassStatus.CHECKED_IN_ACTIVE,
                    VisitorPassStatus.OVERSTAY_ALERT,
                }
                if presence_state is PresenceState.INSIDE and not is_inside_visitor:
                    continue
                if presence_state is PresenceState.OUTSIDE and is_inside_visitor:
                    continue
            labels = labels_for_tpl(vp.form_template_key, FormTargetScope.VISITOR_PASS)
            matched, score, highlights, custom_preview = _evaluate_field_matches(
                builtin_fields=[
                    ("pass_number", "Visitor Pass Number", vp.pass_number),
                    ("visitor_full_name", "Visitor Full Name", vp.visitor_full_name),
                    ("visitor_phone", "Visitor Phone", vp.visitor_phone),
                    ("locality_summary", "Locality / Origin", vp.locality_summary),
                    ("assigned_zone", "Assigned Zone", vp.assigned_zone.value),
                    ("host_quarter_or_unit", "Host Quarter / Unit", vp.host_quarter_or_unit),
                    (
                        "rfid_card_number",
                        "RFID Card No",
                        f"{vp.rfid_card_number:03d}" if vp.rfid_card_number is not None else None,
                    ),
                    ("purpose_of_visit", "Purpose of Visit", vp.purpose_of_visit),
                    ("checked_in_gate_id", "Checked-In Gate", vp.checked_in_gate_id),
                    ("status", "Pass Status", vp.status.value),
                ],
                custom_metadata=vp.custom_metadata,
                field_labels=labels,
                query_tokens=tokens,
                target_field_key=cleaned_field,
                target_field_value=cleaned_fval,
            )
            if not matched:
                continue
            tpl_meta = templates_by_key.get(vp.form_template_key or "")
            hits_all.append(
                UniversalSearchHit(
                    hit_id=f"visitor:{vp.id}",
                    category=UniversalSearchCategory.VISITOR_PASS,
                    entity_id=str(vp.id),
                    primary_code=vp.pass_number,
                    title=vp.visitor_full_name,
                    subtitle=(
                        f"{vp.assigned_zone.value} · {vp.purpose_of_visit}"
                        + (
                            f" · RFID #{vp.rfid_card_number:03d}"
                            if vp.rfid_card_number is not None
                            else ""
                        )
                    ),
                    status_label=vp.status.value,
                    status_tone=_visitor_tone(vp.status),
                    form_template_key=vp.form_template_key or FormTargetScope.VISITOR_PASS.value,
                    form_template_title=tpl_meta.title if tpl_meta else None,
                    timestamp_utc=_ensure_aware_utc(vp.updated_at),
                    relevance_score=score,
                    highlights=highlights,
                    metadata_preview=custom_preview,
                )
            )

        # 5. Breathalyzer checks (omitted when narrowing to a form template or roster filter)
        if not cleaned_tpl and not has_roster_filters:
            ba_rows = list(
                (
                    await session.execute(
                        select(BreathalyzerCheck)
                        .order_by(BreathalyzerCheck.checked_at.desc())
                        .limit(500)
                    )
                )
                .scalars()
                .all()
            )
            for ba in ba_rows:
                subj_id = (
                    identities_by_id.get(ba.subject_identity_id) if ba.subject_identity_id else None
                )
                subj_vp = (
                    visitors_by_id.get(ba.subject_visitor_pass_id)
                    if ba.subject_visitor_pass_id
                    else None
                )
                subj_name = (
                    subj_id.full_name
                    if subj_id
                    else (subj_vp.visitor_full_name if subj_vp else "Unknown Subject")
                )
                subj_code = (
                    subj_id.display_pass_code
                    if subj_id
                    else (subj_vp.pass_number if subj_vp else str(ba.id))
                )
                matched, score, highlights, _ = _evaluate_field_matches(
                    builtin_fields=[
                        ("analyzer_serial_no", "Alcometer Serial", ba.analyzer_serial_no),
                        ("gate_id", "BA Gate", ba.gate_id),
                        ("subject_code", "Subject Pass Code", subj_code),
                        ("subject_name", "Subject Name", subj_name),
                        (
                            "bac_mg_per_100ml",
                            "BAC Reading (mg/100mL)",
                            f"{ba.bac_mg_per_100ml:.2f}",
                        ),
                        ("result", "BA Test Result", ba.result.value),
                        (
                            "conducted_by_service_no",
                            "Sentry Service No",
                            ba.conducted_by_service_no,
                        ),
                        ("notes", "Sentry Remarks", ba.notes),
                    ],
                    custom_metadata=None,
                    field_labels=global_field_labels,
                    query_tokens=tokens,
                    target_field_key=cleaned_field,
                    target_field_value=cleaned_fval,
                )
                if not matched:
                    continue
                hits_all.append(
                    UniversalSearchHit(
                        hit_id=f"ba:{ba.id}",
                        category=UniversalSearchCategory.BA_CHECK,
                        entity_id=str(
                            ba.subject_identity_id or ba.subject_visitor_pass_id or ba.id
                        ),
                        primary_code=subj_code,
                        title=f"BA {ba.bac_mg_per_100ml:.2f} mg/100mL — {subj_name}",
                        subtitle=(
                            f"Gate {ba.gate_id} · Analyzer {ba.analyzer_serial_no} · "
                            f"By {ba.conducted_by_service_no}"
                        ),
                        status_label="SUSPENDED" if ba.auto_suspended_access else ba.result.value,
                        status_tone=_ba_tone(ba.result),
                        timestamp_utc=_ensure_aware_utc(ba.checked_at),
                        relevance_score=score,
                        highlights=highlights,
                        metadata_preview={
                            "Subject Kind": "IDENTITY"
                            if ba.subject_identity_id
                            else "VISITOR_PASS",
                            "Auto-Suspended": "YES" if ba.auto_suspended_access else "NO",
                        },
                    )
                )

            # 6. Devices & Terminals
            dev_rows = list(
                (
                    await session.execute(
                        select(DeviceRecord).order_by(DeviceRecord.serial_number.asc())
                    )
                )
                .scalars()
                .all()
            )
            for dev in dev_rows:
                matched, score, highlights, _ = _evaluate_field_matches(
                    builtin_fields=[
                        ("serial_number", "Device Serial", dev.serial_number),
                        ("mac_address", "MAC Address", dev.mac_address),
                        ("display_name", "Display Name", dev.display_name),
                        ("gate_id", "Assigned Gate", dev.gate_id),
                        ("lane_type", "Lane Type", dev.lane_type.value),
                        ("operational_mode", "Operational Mode", dev.operational_mode.value),
                        ("last_known_ip", "Last IP Address", dev.last_known_ip),
                    ],
                    custom_metadata=None,
                    field_labels=global_field_labels,
                    query_tokens=tokens,
                    target_field_key=cleaned_field,
                    target_field_value=cleaned_fval,
                )
                if not matched:
                    continue
                hits_all.append(
                    UniversalSearchHit(
                        hit_id=f"device:{dev.serial_number}",
                        category=UniversalSearchCategory.DEVICE,
                        entity_id=dev.serial_number,
                        primary_code=dev.serial_number,
                        title=f"{dev.display_name} ({dev.serial_number})",
                        subtitle=(
                            f"{dev.gate_id} · {dev.operational_mode.value}"
                            + (f" · MAC {dev.mac_address}" if dev.mac_address else "")
                        ),
                        status_label="SYNC HOLD"
                        if dev.sync_pending_gate_purge
                        else ("ONLINE" if dev.is_enabled else "DISABLED"),
                        status_tone="red"
                        if dev.sync_pending_gate_purge
                        else ("green" if dev.is_enabled else "neutral"),
                        timestamp_utc=_ensure_aware_utc(dev.last_seen_at or dev.updated_at),
                        relevance_score=score,
                        highlights=highlights,
                    )
                )

        # 7. Operators & Audit Ledger (strictly MASTER_ADMIN only)
        if principal.role is SystemRole.MASTER_ADMIN and not has_roster_filters:
            op_rows = list(
                (
                    await session.execute(
                        select(SystemOperator).order_by(SystemOperator.service_no.asc())
                    )
                )
                .scalars()
                .all()
            )
            for op in op_rows:
                if cleaned_tpl and not self._matches_template_scope(
                    record_tpl_key=op.form_template_key,
                    default_scope=FormTargetScope.OPERATOR_REGISTRATION.value,
                    requested_tpl=cleaned_tpl,
                    templates_by_key=templates_by_key,
                ):
                    continue
                labels = labels_for_tpl(op.form_template_key, FormTargetScope.OPERATOR_REGISTRATION)
                matched, score, highlights, custom_preview = _evaluate_field_matches(
                    builtin_fields=[
                        ("service_no", "Operator Service No", op.service_no),
                        ("rank", "Rank / Title", op.rank),
                        ("full_name", "Full Name", op.full_name),
                        ("role", "Console Role", op.role.value),
                    ],
                    custom_metadata=op.custom_metadata,
                    field_labels=labels,
                    query_tokens=tokens,
                    target_field_key=cleaned_field,
                    target_field_value=cleaned_fval,
                )
                if not matched:
                    continue
                hits_all.append(
                    UniversalSearchHit(
                        hit_id=f"operator:{op.id}",
                        category=UniversalSearchCategory.OPERATOR,
                        entity_id=str(op.id),
                        primary_code=op.service_no,
                        title=f"{op.rank} {op.full_name} ({op.service_no})",
                        subtitle=f"Role: {op.role.value}"
                        + (" · Pass Approver" if op.can_approve_passes else ""),
                        status_label="ACTIVE" if op.is_active else "DISABLED",
                        status_tone="green" if op.is_active else "red",
                        form_template_key=op.form_template_key
                        or FormTargetScope.OPERATOR_REGISTRATION.value,
                        timestamp_utc=_ensure_aware_utc(op.created_at),
                        relevance_score=score,
                        highlights=highlights,
                        metadata_preview=custom_preview,
                    )
                )

            if not cleaned_tpl and (tokens or cleaned_field or cleaned_fval):
                audit_rows = list(
                    (
                        await session.execute(
                            select(ForensicAuditLedger)
                            .order_by(ForensicAuditLedger.seq_no.desc())
                            .limit(300)
                        )
                    )
                    .scalars()
                    .all()
                )
                for entry in audit_rows:
                    matched, score, highlights, _ = _evaluate_field_matches(
                        builtin_fields=[
                            ("action_type", "Action Type", entry.action_type),
                            ("actor_service_no", "Actor Service No", entry.actor_service_no),
                            ("actor_role", "Actor Role", entry.actor_role),
                            ("target_type", "Target Scope", entry.target_type),
                            ("target_id", "Target Reference", entry.target_id),
                        ],
                        custom_metadata=None,
                        field_labels=global_field_labels,
                        query_tokens=tokens,
                        target_field_key=cleaned_field,
                        target_field_value=cleaned_fval,
                    )
                    if not matched:
                        continue
                    hits_all.append(
                        UniversalSearchHit(
                            hit_id=f"audit:{entry.seq_no}",
                            category=UniversalSearchCategory.AUDIT_EVENT,
                            entity_id=str(entry.audit_id),
                            primary_code=f"#{entry.seq_no}",
                            title=entry.action_type,
                            subtitle=(
                                f"By {entry.actor_service_no} ({entry.actor_role}) -> "
                                f"{entry.target_type}:{entry.target_id}"
                            ),
                            status_label=entry.target_type,
                            status_tone="blue",
                            timestamp_utc=_ensure_aware_utc(entry.recorded_at),
                            relevance_score=score * 0.75,
                            highlights=highlights,
                        )
                    )

        counts_by_category: dict[str, int] = {cat.value: 0 for cat in UniversalSearchCategory}
        for h in hits_all:
            counts_by_category[h.category.value] = counts_by_category.get(h.category.value, 0) + 1

        filtered = (
            [h for h in hits_all if h.category is category]
            if category is not None
            else list(hits_all)
        )
        filtered.sort(
            key=lambda h: (
                -h.relevance_score,
                -(h.timestamp_utc.timestamp() if h.timestamp_utc is not None else 0.0),
                h.primary_code,
            )
        )

        return UniversalSearchResponse(
            query=cleaned_query,
            template_key=cleaned_tpl,
            field_key=cleaned_field,
            field_value=cleaned_fval,
            total_hits=len(filtered),
            counts_by_category=counts_by_category,
            hits=filtered[:limit],
        )

    @staticmethod
    def _matches_template_scope(
        *,
        record_tpl_key: str | None,
        default_scope: str,
        requested_tpl: str,
        templates_by_key: dict[str, FormTemplateResponse],
    ) -> bool:
        if record_tpl_key == requested_tpl:
            return True
        tpl = templates_by_key.get(requested_tpl)
        if tpl is not None and tpl.is_builtin_default and not record_tpl_key:
            return default_scope == tpl.base_target.value
        return False

    @staticmethod
    def _search_forms_and_fields(
        *,
        templates: list[FormTemplateResponse],
        tokens: list[str],
        template_key: str | None,
        field_key: str | None,
        field_value: str | None,
    ) -> tuple[list[UniversalSearchHit], list[UniversalSearchHit]]:
        tpl_hits: list[UniversalSearchHit] = []
        field_hits: list[UniversalSearchHit] = []

        for tpl in templates:
            if template_key and tpl.template_key != template_key:
                continue

            sec_titles = {s.section_id: s.title for s in tpl.schema_payload.sections}
            if not field_key and not field_value:
                matched_tpl, score_tpl, hl_tpl, _ = _evaluate_field_matches(
                    builtin_fields=[
                        ("template_key", "Template Key", tpl.template_key),
                        ("title", "Form Title", tpl.title),
                        ("form_type_label", "Form Type Label", tpl.form_type_label),
                        ("base_target", "Base Target Scope", tpl.base_target.value),
                        ("description", "Description", tpl.description),
                        ("sections", "Sections", ", ".join(sec_titles.values())),
                    ],
                    custom_metadata=None,
                    field_labels={},
                    query_tokens=tokens,
                    target_field_key=None,
                    target_field_value=None,
                )
                if matched_tpl:
                    tpl_hits.append(
                        UniversalSearchHit(
                            hit_id=f"form_tpl:{tpl.template_key}",
                            category=UniversalSearchCategory.FORM_TEMPLATE,
                            entity_id=tpl.template_key,
                            primary_code=tpl.template_key,
                            title=tpl.title,
                            subtitle=(
                                f"{tpl.form_type_label} · v{tpl.version_no} · "
                                f"{len(tpl.schema_payload.fields)} fields"
                            ),
                            status_label="ACTIVE" if tpl.is_active else "ARCHIVED",
                            status_tone="green" if tpl.is_active else "neutral",
                            form_template_key=tpl.template_key,
                            form_template_title=tpl.title,
                            timestamp_utc=_ensure_aware_utc(tpl.updated_at),
                            relevance_score=score_tpl + 1.0,
                            highlights=hl_tpl,
                        )
                    )

            for fld in tpl.schema_payload.fields:
                if (
                    field_key
                    and _norm(field_key) not in _norm(fld.field_key)
                    and _norm(field_key) not in _norm(fld.label)
                ):
                    continue
                opts_text = ", ".join(f"{o.label} ({o.value})" for o in fld.options)
                sec_name = sec_titles.get(fld.section_id, fld.section_id)
                matched_fld, score_fld, hl_fld, _ = _evaluate_field_matches(
                    builtin_fields=[
                        ("field_key", "Field Key", fld.field_key),
                        ("label", "Field Label", fld.label),
                        ("field_type", "Input Type", fld.field_type.value),
                        ("source", "Field Origin", fld.source.value),
                        ("section", "Form Section", sec_name),
                        ("placeholder", "Placeholder", fld.placeholder),
                        ("help_text", "Help Guidance", fld.help_text),
                        ("options", "Dropdown Options", opts_text),
                    ],
                    custom_metadata=None,
                    field_labels={},
                    query_tokens=tokens,
                    target_field_key=None,
                    target_field_value=field_value,
                )
                if not matched_fld:
                    continue
                field_hits.append(
                    UniversalSearchHit(
                        hit_id=f"form_field:{tpl.template_key}:{fld.field_key}",
                        category=UniversalSearchCategory.FORM_FIELD,
                        entity_id=f"{tpl.template_key}:{fld.field_key}",
                        primary_code=fld.field_key,
                        title=f"{fld.label} ({fld.field_type.value})",
                        subtitle=f"Form: {tpl.title} · Section: {sec_name}",
                        status_label="REQUIRED"
                        if fld.is_required
                        else ("VISIBLE" if fld.is_visible else "HIDDEN"),
                        status_tone="blue"
                        if fld.is_required
                        else ("green" if fld.is_visible else "neutral"),
                        form_template_key=tpl.template_key,
                        form_template_title=tpl.title,
                        timestamp_utc=_ensure_aware_utc(tpl.updated_at),
                        relevance_score=score_fld,
                        highlights=hl_fld,
                        metadata_preview={
                            "Field Source": fld.source.value,
                            "Core Locked": "YES" if fld.is_core_locked else "NO",
                        },
                    )
                )

        return tpl_hits, field_hits

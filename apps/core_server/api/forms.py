"""Dynamic Form Builder Studio APIs: templates, versions, attachments & Excel (.xlsx) I/O."""

from __future__ import annotations

import base64
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.api.operators import persist_new_operator
from core_server.db import get_db_session
from core_server.models.identity import IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.operator_biometric import OperatorBiometricCredential
from core_server.security.auth_rbac import (
    OperatorPrincipal,
    get_current_principal,
    require_roles,
)
from core_server.services.adms_sync_orchestrator import AdmsSyncOrchestrator
from core_server.services.audit_service import AuditService
from core_server.services.dual_id_allocator import DualIdAllocator
from core_server.services.excel_service import (
    ExcelFormatError,
    build_excel_template_bytes,
    build_records_export_bytes,
    coerce_excel_cell_value,
    get_excel_filename_prefix,
    parse_excel_rows_for_template,
)
from core_server.services.form_template_service import (
    FormTemplateConflictError,
    FormTemplateNotFoundError,
    FormTemplateService,
    FormTemplateValidationError,
    module_for_target_scope,
)
from core_server.services.identity_service import (
    IdentityConflictError,
    IdentityNotFoundError,
    IdentityService,
    IdentityValidationError,
)
from core_server.services.vehicle_service import (
    InvalidPlateFormatError,
    VehicleConflictError,
    VehicleNotFoundError,
    VehicleService,
    VehicleValidationError,
)
from core_server.services.visitor_service import (
    VisitorConflictError,
    VisitorNotFoundError,
    VisitorService,
    VisitorValidationError,
)
from shared_contracts.enums import (
    EnrollmentModule,
    FormFieldSource,
    FormTargetScope,
    PoliceVerificationStatus,
    ResidencyType,
    SecurityZone,
    SponsorType,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VehicleDocKind,
    VerificationMethod,
)
from shared_contracts.schemas import (
    ApproverStampRecord,
    ContractorInstitutionalEnrollRequest,
    DependentFamilyEnrollRequest,
    DomesticGuestEnrollRequest,
    ExcelBulkImportResponse,
    ExcelImportRowResult,
    ExcelImportUploadRequest,
    FormAttachmentSummaryResponse,
    FormAttachmentUploadRequest,
    FormConfigBundleExport,
    FormConfigRestoreRequest,
    FormConfigRestoreResponse,
    FormFieldConfig,
    FormTemplateCreateRequest,
    FormTemplateDeleteResponse,
    FormTemplateResponse,
    FormTemplateUpdateRequest,
    FormTemplateVersionResponse,
    GatePermissionInput,
    IdentityDetailResponse,
    IdentityEnrollRequest,
    MasterPersonnelEnrollRequest,
    OperatorCreateRequest,
    OperatorDetailResponse,
    SchoolVeteranEnrollRequest,
    SponsorAssignmentInput,
    StationSponsorTypeCreateRequest,
    StationSponsorTypeResponse,
    StationSponsorTypeUpdateRequest,
    StationUnitCreateRequest,
    StationUnitResponse,
    VehicleDetailResponse,
    VehicleEnrollRequest,
    VisitorPassCreateRequest,
    VisitorPassResponse,
    normalize_residency_type,
    normalize_sponsor_code,
    normalize_time_24h,
    resolve_default_vehicle_permit_until,
)

router = APIRouter(prefix="/api/v1/forms", tags=["forms"])

_IST_TZ = ZoneInfo("Asia/Kolkata")
_XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_IDENTITY_ENROLL_ADAPTER = TypeAdapter(IdentityEnrollRequest)


def _get_form_service(request: Request) -> FormTemplateService:
    return cast(FormTemplateService, request.app.state.form_template_service)


def _get_identity_service(request: Request) -> IdentityService:
    return cast(IdentityService, request.app.state.identity_service)


def _get_vehicle_service(request: Request) -> VehicleService:
    return cast(VehicleService, request.app.state.vehicle_service)


def _get_visitor_service(request: Request) -> VisitorService:
    return cast(VisitorService, request.app.state.visitor_service)


def _get_adms_orchestrator(request: Request) -> AdmsSyncOrchestrator:
    return cast(AdmsSyncOrchestrator, request.app.state.adms_sync_orchestrator)


def _get_allocator(request: Request) -> DualIdAllocator:
    return cast(DualIdAllocator, request.app.state.dual_id_allocator)


def _get_audit_service(request: Request) -> AuditService:
    return cast(AuditService, request.app.state.audit_service)


def _translate_form_error(exc: Exception) -> HTTPException:
    if isinstance(exc, FormTemplateNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, FormTemplateConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, (FormTemplateValidationError, ExcelFormatError)):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


@router.get("/units", response_model=list[StationUnitResponse])
async def list_station_units(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
    active_only: bool = True,
) -> list[StationUnitResponse]:
    """List Station Unit / Squadron dropdown catalog entries."""
    del principal
    units = await form_service.list_units(session, active_only=active_only)
    await session.commit()
    return units


@router.post("/units", response_model=StationUnitResponse, status_code=status.HTTP_201_CREATED)
async def add_station_unit(
    payload: StationUnitCreateRequest,
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.DATA_FEEDER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> StationUnitResponse:
    """Create or reactivate a Station Unit / Squadron dropdown entry."""
    unit = await form_service.add_unit(session, payload=payload, actor=principal)
    await session.commit()
    return unit


@router.get("/sponsor-types", response_model=list[StationSponsorTypeResponse])
async def list_sponsor_types(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
    active_only: bool = True,
) -> list[StationSponsorTypeResponse]:
    """List DB-backed Sponsor Classifications available across enrollment forms."""
    del principal
    items = await form_service.list_sponsor_types(session, active_only=active_only)
    await session.commit()
    return items


@router.post(
    "/sponsor-types",
    response_model=StationSponsorTypeResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upsert_sponsor_type(
    payload: StationSponsorTypeCreateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> StationSponsorTypeResponse:
    """Create or reactivate a Sponsor Classification directly from Form Studio."""
    item = await form_service.upsert_sponsor_type(session, payload=payload, actor=principal)
    await session.commit()
    return item


@router.patch("/sponsor-types/{sponsor_code}", response_model=StationSponsorTypeResponse)
async def update_sponsor_type(
    sponsor_code: str,
    payload: StationSponsorTypeUpdateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> StationSponsorTypeResponse:
    """Rename or update an existing Sponsor Classification (MASTER_ADMIN only)."""
    try:
        item = await form_service.update_sponsor_type(
            session,
            sponsor_code=sponsor_code,
            payload=payload,
            actor=principal,
        )
    except FormTemplateNotFoundError as exc:
        raise _translate_form_error(exc) from exc
    await session.commit()
    return item


@router.delete("/sponsor-types/{sponsor_code}", response_model=StationSponsorTypeResponse)
async def delete_sponsor_type(
    sponsor_code: str,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> StationSponsorTypeResponse:
    """Remove a Sponsor Classification from Form Studio without migrations."""
    try:
        item = await form_service.delete_sponsor_type(
            session,
            sponsor_code=sponsor_code,
            actor=principal,
        )
    except (FormTemplateNotFoundError, FormTemplateConflictError) as exc:
        raise _translate_form_error(exc) from exc
    await session.commit()
    return item


@router.get("/templates", response_model=list[FormTemplateResponse])
async def list_form_templates(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
    base_target: FormTargetScope | None = None,
    active_only: bool = False,
) -> list[FormTemplateResponse]:
    """List customizable form templates (auto-seeding built-in defaults on first access)."""
    del principal
    templates = await form_service.list_templates(
        session,
        base_target=base_target,
        active_only=active_only,
    )
    await session.commit()
    return templates


@router.get("/templates/{template_key}", response_model=FormTemplateResponse)
async def get_form_template(
    template_key: str,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> FormTemplateResponse:
    """Fetch a single form template configuration by key."""
    del principal
    try:
        tpl = await form_service.get_template(session, template_key)
    except FormTemplateNotFoundError as exc:
        raise _translate_form_error(exc) from exc
    await session.commit()
    return tpl


@router.get(
    "/templates/{template_key}/versions",
    response_model=list[FormTemplateVersionResponse],
)
async def list_form_template_versions(
    template_key: str,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> list[FormTemplateVersionResponse]:
    """Return version history for a dynamic form template (MASTER_ADMIN only)."""
    del principal
    try:
        versions = await form_service.list_template_versions(session, template_key=template_key)
    except FormTemplateNotFoundError as exc:
        raise _translate_form_error(exc) from exc
    await session.commit()
    return versions


@router.post(
    "/templates",
    response_model=FormTemplateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_custom_form_template(
    payload: FormTemplateCreateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> FormTemplateResponse:
    """Create a new custom form/pass template mapped to a base target (MASTER_ADMIN only)."""
    try:
        created = await form_service.create_custom_template(
            session,
            payload=payload,
            actor=principal,
        )
    except (
        FormTemplateConflictError,
        FormTemplateValidationError,
        FormTemplateNotFoundError,
    ) as exc:
        raise _translate_form_error(exc) from exc
    await session.commit()
    return created


@router.put("/templates/{template_key}", response_model=FormTemplateResponse)
async def update_form_template(
    template_key: str,
    payload: FormTemplateUpdateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> FormTemplateResponse:
    """Update a form template's title, sections, fields, order, and mandatory rules."""
    try:
        updated = await form_service.update_template(
            session,
            template_key=template_key,
            payload=payload,
            actor=principal,
        )
    except (FormTemplateNotFoundError, FormTemplateValidationError) as exc:
        raise _translate_form_error(exc) from exc
    await session.commit()
    return updated


@router.post("/templates/{template_key}/reset", response_model=FormTemplateResponse)
async def reset_form_template(
    template_key: str,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> FormTemplateResponse:
    """Reset a template back to its base target's default sections and fields."""
    try:
        reset = await form_service.reset_to_default(
            session,
            template_key=template_key,
            actor=principal,
        )
    except (FormTemplateNotFoundError, FormTemplateValidationError) as exc:
        raise _translate_form_error(exc) from exc
    await session.commit()
    return reset


@router.delete("/templates/{template_key}", response_model=FormTemplateDeleteResponse)
async def delete_custom_form_template(
    template_key: str,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> FormTemplateDeleteResponse:
    """Delete a custom non-default form template (MASTER_ADMIN only)."""
    try:
        deleted = await form_service.delete_custom_template(
            session,
            template_key=template_key,
            actor=principal,
        )
    except (FormTemplateNotFoundError, FormTemplateConflictError) as exc:
        raise _translate_form_error(exc) from exc
    await session.commit()
    return deleted


@router.get("/config-export", response_model=FormConfigBundleExport)
async def export_form_configs(
    request: Request,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
    template_key: str | None = None,
) -> Response:
    """Download one or all form configurations as a portable local JSON bundle."""
    del principal
    station_code = getattr(
        getattr(request.app.state, "settings", None),
        "STATION_CODE",
        "AFS-SULUR-43WG",
    )
    try:
        bundle = await form_service.export_config_bundle(
            session,
            template_key=template_key,
            station_code=str(station_code),
        )
    except FormTemplateNotFoundError as exc:
        raise _translate_form_error(exc) from exc
    await session.commit()
    slug = template_key.strip().lower() if template_key else "all_templates"
    safe_slug = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in slug)
    return Response(
        content=bundle.model_dump_json(indent=2),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="afs_sulur_form_config_{safe_slug}.json"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/config-restore", response_model=FormConfigRestoreResponse)
async def restore_form_configs(
    payload: FormConfigRestoreRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> FormConfigRestoreResponse:
    """Restore one or more form configurations from a local JSON backup bundle."""
    try:
        result = await form_service.restore_config_bundle(
            session,
            payload=payload,
            actor=principal,
        )
    except (
        FormTemplateConflictError,
        FormTemplateValidationError,
        FormTemplateNotFoundError,
    ) as exc:
        raise _translate_form_error(exc) from exc
    await session.commit()
    return result


@router.post(
    "/attachments",
    response_model=FormAttachmentSummaryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_form_attachment(
    payload: FormAttachmentUploadRequest,
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.DATA_FEEDER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> FormAttachmentSummaryResponse:
    """Encrypt and store a FILE_UPLOAD or CAMERA_CAPTURE custom field payload."""
    try:
        summary = await form_service.upload_attachment(
            session,
            payload=payload,
            actor=principal,
        )
    except FormTemplateValidationError as exc:
        raise _translate_form_error(exc) from exc
    await session.commit()
    return summary


@router.get("/attachments/entity/{entity_id}", response_model=list[FormAttachmentSummaryResponse])
async def list_entity_form_attachments(
    entity_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> list[FormAttachmentSummaryResponse]:
    """List encrypted form attachments associated with a pass, vehicle, visitor, or operator."""
    del principal
    return await form_service.list_entity_attachments(session, entity_id=entity_id)


@router.get("/attachments/{attachment_id}/content")
async def download_form_attachment_content(
    attachment_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> Response:
    """Decrypt and return a stored custom field file or camera capture image."""
    del principal
    try:
        row, raw_bytes = await form_service.get_attachment_content(
            session,
            attachment_id=attachment_id,
        )
    except (FormTemplateNotFoundError, FormTemplateValidationError) as exc:
        raise _translate_form_error(exc) from exc

    safe_filename = row.original_filename.replace('"', "").replace("\n", "").replace("\r", "")
    return Response(
        content=raw_bytes,
        media_type=row.mime_type,
        headers={
            "Content-Disposition": f'inline; filename="{safe_filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/templates/{template_key}/excel-template")
async def download_excel_template(
    template_key: str,
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
) -> Response:
    """Download a structured .xlsx data-entry template matching the form configuration."""
    del principal
    try:
        tpl = await form_service.get_template(session, template_key)
    except FormTemplateNotFoundError as exc:
        raise _translate_form_error(exc) from exc
    await session.commit()

    xlsx_bytes = build_excel_template_bytes(tpl)
    prefix = get_excel_filename_prefix(tpl.base_target, tpl.template_key)
    return Response(
        content=xlsx_bytes,
        media_type=_XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{prefix}_template_v{tpl.version_no}.xlsx"'
            ),
            "Cache-Control": "no-store",
        },
    )


@router.get("/templates/{template_key}/export.xlsx")
async def export_records_excel(
    template_key: str,
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.DATA_FEEDER,
                SystemRole.COMMAND_VIEWER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
    identity_service: Annotated[IdentityService, Depends(_get_identity_service)],
    vehicle_service: Annotated[VehicleService, Depends(_get_vehicle_service)],
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
    limit: Annotated[int, Query(ge=1, le=500)] = 500,
) -> Response:
    """Export station records formatted using the template's active fields & custom columns."""
    try:
        tpl = await form_service.get_template(session, template_key)
    except FormTemplateNotFoundError as exc:
        raise _translate_form_error(exc) from exc

    if (
        tpl.base_target is FormTargetScope.OPERATOR_REGISTRATION
        and principal.role is not SystemRole.MASTER_ADMIN
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only MASTER_ADMIN may export operator registration records",
        )

    records: list[
        IdentityDetailResponse
        | VehicleDetailResponse
        | VisitorPassResponse
        | OperatorDetailResponse
    ] = []
    module = module_for_target_scope(tpl.base_target)
    if module is not None:
        id_rows = await identity_service.search_identities(
            session,
            enrollment_module=module,
            limit=limit,
        )
        if not tpl.is_builtin_default:
            filtered = [r for r in id_rows if r.form_template_key == tpl.template_key]
            records.extend(filtered if filtered else id_rows)
        else:
            records.extend(id_rows)
    elif tpl.base_target is FormTargetScope.VEHICLE_ENROLLMENT:
        veh_rows = await vehicle_service.search_vehicles(session, limit=limit)
        if not tpl.is_builtin_default:
            filtered_v = [r for r in veh_rows if r.form_template_key == tpl.template_key]
            records.extend(filtered_v if filtered_v else veh_rows)
        else:
            records.extend(veh_rows)
    elif tpl.base_target is FormTargetScope.VISITOR_PASS:
        vis_rows = await visitor_service.list_visitor_passes(session, limit=limit)
        if not tpl.is_builtin_default:
            filtered_vis = [r for r in vis_rows if r.form_template_key == tpl.template_key]
            records.extend(filtered_vis if filtered_vis else vis_rows)
        else:
            records.extend(vis_rows)
    else:
        ops = (
            (
                await session.execute(
                    select(SystemOperator).order_by(SystemOperator.service_no.asc())
                )
            )
            .scalars()
            .all()
        )
        for op in ops:
            creds = (
                (
                    await session.execute(
                        select(OperatorBiometricCredential).where(
                            OperatorBiometricCredential.operator_id == op.id
                        )
                    )
                )
                .scalars()
                .all()
            )
            kinds = {c.credential_kind for c in creds}
            records.append(
                OperatorDetailResponse(
                    id=op.id,
                    service_no=op.service_no,
                    rank=op.rank,
                    full_name=op.full_name,
                    role=op.role,
                    can_approve_passes=op.can_approve_passes,
                    device_pin=op.device_pin,
                    is_active=op.is_active,
                    face_enrolled=False,
                    fingerprint_enrolled=bool(kinds),
                    biometric_count=len(creds),
                    credentials=[],
                    form_template_key=op.form_template_key,
                    custom_metadata=dict(op.custom_metadata or {}),
                    created_at=op.created_at,
                )
            )

    await session.commit()
    xlsx_bytes = build_records_export_bytes(tpl, records)
    prefix = get_excel_filename_prefix(tpl.base_target, tpl.template_key)
    stamp = datetime.now(UTC).astimezone(_IST_TZ).strftime("%Y%m%d_%H%M")
    return Response(
        content=xlsx_bytes,
        media_type=_XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": f'attachment; filename="{prefix}_export_{stamp}.xlsx"',
            "Cache-Control": "no-store",
        },
    )


async def _resolve_identity_ref(session: AsyncSession, raw_ref: str, label: str) -> UUID:
    clean = raw_ref.strip()
    if not clean:
        raise ValueError(f"{label} reference is required")
    try:
        uid = UUID(clean)
        row = (
            await session.execute(
                select(IdentityProfile.id).where(IdentityProfile.id == uid).limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise ValueError(f"{label} UUID {clean!r} not found")
        return row
    except ValueError as uuid_exc:
        if "not found" in str(uuid_exc):
            raise
    upper_ref = clean.upper()
    row_id = (
        await session.execute(
            select(IdentityProfile.id)
            .where(
                or_(
                    func.upper(IdentityProfile.display_pass_code) == upper_ref,
                    func.upper(IdentityProfile.service_or_emp_no) == upper_ref,
                )
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if row_id is None:
        raise ValueError(f"{label} {clean!r} did not match any active Service No or Pass Code")
    return row_id


def _parse_bool_cell(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    lower = str(val).strip().lower()
    if lower in {"true", "yes", "1", "y"}:
        return True
    if lower in {"false", "no", "0", "n"}:
        return False
    raise ValueError(f"Invalid boolean value {val!r}; expected TRUE or FALSE")


def _parse_date_cell(val: Any, *, field_label: str) -> date:
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    raw = str(val or "").strip()
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{field_label} expects ISO date YYYY-MM-DD, got {val!r}") from exc


def _build_custom_meta_from_row(
    fields: list[FormFieldConfig],
    row_cells: dict[str, str],
) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    for fld in fields:
        if fld.source is not FormFieldSource.CUSTOM or not fld.is_visible:
            continue
        raw = row_cells.get(fld.field_key)
        if raw is not None and raw.strip() != "":
            meta[fld.field_key] = coerce_excel_cell_value(fld, raw)
    return meta


def _default_pass_gates_for_module(module: EnrollmentModule) -> list[GatePermissionInput]:
    gates = (
        ["G2_MAIN", "G3_KADAMPADI", "G5_TECH"]
        if module is EnrollmentModule.MASTER_PERSONNEL
        else (
            ["G2_MAIN", "G4_KV_SCHOOL", "G6_WELFARE"]
            if module is EnrollmentModule.SCHOOL_AND_VETERAN
            else ["G2_MAIN", "G3_KADAMPADI"]
        )
    )
    return [GatePermissionInput(gate_id=g, window_code=None, is_allowed=True) for g in gates]


async def _import_single_pass_row(
    session: AsyncSession,
    *,
    template: FormTemplateResponse,
    module: EnrollmentModule,
    row_cells: dict[str, str],
    custom_meta: dict[str, Any],
    identity_service: IdentityService,
    adms_orchestrator: AdmsSyncOrchestrator,
    principal: OperatorPrincipal,
    import_stamp: ApproverStampRecord,
) -> tuple[str, UUID]:
    today_ist = datetime.now(_IST_TZ).date()
    default_cat = template.default_station_category or StationCategory.IAF_SERVING
    raw_cat = row_cells.get("category")
    category = StationCategory(raw_cat.strip().upper()) if raw_cat else default_cat

    valid_from = (
        _parse_date_cell(row_cells["valid_from"], field_label="valid_from")
        if "valid_from" in row_cells
        else today_ist
    )
    valid_until = (
        _parse_date_cell(row_cells["valid_until"], field_label="valid_until")
        if "valid_until" in row_cells
        else valid_from + timedelta(days=365)
    )
    default_res = (
        ResidencyType.INSIDE_QUARTER.value
        if module in {EnrollmentModule.MASTER_PERSONNEL, EnrollmentModule.DEPENDENT_FAMILY}
        else ResidencyType.OUTSIDE_CIVIL.value
    )
    residency_type = (
        normalize_residency_type(row_cells["residency_type"])
        if "residency_type" in row_cells
        else default_res
    )

    valid_from_time = (
        normalize_time_24h(row_cells.get("valid_from_time"), "valid_from_time") or "00:00"
    )
    valid_until_time = (
        normalize_time_24h(row_cells.get("valid_until_time"), "valid_until_time") or "23:59"
    )
    dob_val = (
        _parse_date_cell(row_cells["date_of_birth"], field_label="date_of_birth")
        if "date_of_birth" in row_cells
        else None
    )
    height_val: int | None = None
    if "height_cm" in row_cells:
        try:
            height_val = int(float(row_cells["height_cm"]))
        except ValueError as exc:
            raise ValueError("height_cm must be numeric in centimetres") from exc

    common: dict[str, Any] = {
        "enrollment_module": module,
        "category": category,
        "full_name": row_cells.get("full_name", ""),
        "rank_or_title": row_cells.get("rank_or_title"),
        "unit_or_org": row_cells.get("unit_or_org"),
        "trade_or_branch": row_cells.get("trade_or_branch"),
        "residency_type": residency_type,
        "quarter_or_address": row_cells.get("quarter_or_address"),
        "phone": row_cells.get("phone"),
        "rfid_card_no": row_cells.get("rfid_card_no"),
        "gov_id_verified_offline": _parse_bool_cell(
            row_cells.get("gov_id_verified_offline"), default=False
        ),
        "gov_id_type": row_cells.get("gov_id_type"),
        "father_name": row_cells.get("father_name"),
        "gender": row_cells.get("gender"),
        "id_card_number_masked": row_cells.get("id_card_number_masked"),
        "date_of_birth": dob_val,
        "height_cm": height_val,
        "eye_color": row_cells.get("eye_color"),
        "hair_color": row_cells.get("hair_color"),
        "visible_identification_mark": row_cells.get("visible_identification_mark"),
        "work_type": row_cells.get("work_type"),
        "work_place": row_cells.get("work_place"),
        "purpose_or_place": row_cells.get("purpose_or_place"),
        "valid_from": valid_from,
        "valid_from_time": valid_from_time,
        "valid_until": valid_until,
        "valid_until_time": valid_until_time,
        "gate_permissions": _default_pass_gates_for_module(module),
        "form_template_key": template.template_key,
        "custom_metadata": {
            **custom_meta,
            "deferred_enrollment_frt": True,
            "excel_bulk_imported": True,
            "excel_import_form_key": template.template_key,
        },
    }

    enroll_req: IdentityEnrollRequest
    if module is EnrollmentModule.MASTER_PERSONNEL:
        enroll_req = MasterPersonnelEnrollRequest(
            **common,
            service_or_emp_no=row_cells.get("service_or_emp_no", ""),
        )
    elif module is EnrollmentModule.DEPENDENT_FAMILY:
        sponsor_uuid = await _resolve_identity_ref(
            session,
            row_cells.get("sponsor_identity_id", ""),
            "Sponsor Employee",
        )
        enroll_req = DependentFamilyEnrollRequest(
            **common,
            sponsor_identity_id=sponsor_uuid,
            sponsor_type=SponsorType.AF_PERSONNEL.value,
            relationship_label=row_cells.get("relationship_label", "SPOUSE"),
            quarter_no=row_cells.get("quarter_no"),
            is_govt_employee=_parse_bool_cell(row_cells.get("is_govt_employee"), default=False),
            service_or_emp_no=row_cells.get("service_or_emp_no"),
        )
    elif module is EnrollmentModule.DOMESTIC_AND_GUEST:
        sponsor_uuid = await _resolve_identity_ref(
            session,
            row_cells.get("sponsor_identity_id", ""),
            "Primary Sponsor",
        )
        sponsor_type = (
            normalize_sponsor_code(row_cells["sponsor_type"])
            if "sponsor_type" in row_cells
            else SponsorType.AF_PERSONNEL.value
        )
        pv_status = (
            PoliceVerificationStatus(row_cells["pv_status"].strip().upper())
            if "pv_status" in row_cells
            else PoliceVerificationStatus.VERIFIED
        )
        pv_valid_until = (
            _parse_date_cell(row_cells["pv_valid_until"], field_label="pv_valid_until")
            if "pv_valid_until" in row_cells
            else None
        )
        pv_reference_date = (
            _parse_date_cell(row_cells["pv_reference_date"], field_label="pv_reference_date")
            if "pv_reference_date" in row_cells
            else None
        )
        enroll_req = DomesticGuestEnrollRequest(
            **common,
            service_or_emp_no=row_cells.get("service_or_emp_no"),
            pv_status=pv_status,
            pv_reference_no=row_cells.get("pv_reference_no"),
            pv_reference_date=pv_reference_date,
            pv_valid_until=pv_valid_until,
            sponsors=[
                SponsorAssignmentInput(
                    sponsor_identity_id=sponsor_uuid,
                    sponsor_type=sponsor_type,
                    relationship_label=row_cells.get("relationship_label", "DOMESTIC_HELPER"),
                    quarter_no=row_cells.get("quarter_no"),
                    is_primary_sponsor=True,
                )
            ],
        )
    elif module is EnrollmentModule.CONTRACTOR_INSTITUTIONAL:
        parent_id: UUID | None = None
        if "parent_contractor_id" in row_cells:
            parent_id = await _resolve_identity_ref(
                session,
                row_cells["parent_contractor_id"],
                "Contractor Master",
            )
        pv_status = (
            PoliceVerificationStatus(row_cells["pv_status"].strip().upper())
            if "pv_status" in row_cells
            else PoliceVerificationStatus.PROVISIONAL_ONLINE
        )
        pv_valid_until = (
            _parse_date_cell(row_cells["pv_valid_until"], field_label="pv_valid_until")
            if "pv_valid_until" in row_cells
            else None
        )
        pv_reference_date = (
            _parse_date_cell(row_cells["pv_reference_date"], field_label="pv_reference_date")
            if "pv_reference_date" in row_cells
            else None
        )
        enroll_req = ContractorInstitutionalEnrollRequest(
            **common,
            org_prefix=row_cells.get("org_prefix"),
            parent_contractor_id=parent_id,
            is_org_anchor_only=_parse_bool_cell(row_cells.get("is_org_anchor_only"), default=False),
            relationship_label=row_cells.get("relationship_label", "CONTRACT_WORKER"),
            pv_status=pv_status,
            pv_reference_no=row_cells.get("pv_reference_no"),
            pv_reference_date=pv_reference_date,
            pv_valid_until=pv_valid_until,
        )
    else:
        enroll_req = SchoolVeteranEnrollRequest(
            **common,
            service_or_emp_no=row_cells.get("service_or_emp_no"),
            school_code=row_cells.get("school_code"),
            student_roll=row_cells.get("student_roll"),
            student_class_section=row_cells.get("student_class_section"),
            dormant_student=_parse_bool_cell(row_cells.get("dormant_student"), default=False),
            echs_or_ppo_no=row_cells.get("echs_or_ppo_no"),
        )

    validated_req = _IDENTITY_ENROLL_ADAPTER.validate_python(enroll_req)
    created = await identity_service.enroll_identity(
        session,
        payload=validated_req,
        principal=principal,
        approver_stamp=import_stamp,
        skip_binary_custom_fields=True,
    )
    if created.device_pin is not None:
        await adms_orchestrator.sync_identity_to_authorized_devices(session, created.id)
        await session.commit()
    return created.display_pass_code, created.id


async def _import_single_vehicle_row(
    session: AsyncSession,
    *,
    template: FormTemplateResponse,
    row_cells: dict[str, str],
    custom_meta: dict[str, Any],
    vehicle_service: VehicleService,
    principal: OperatorPrincipal,
    import_stamp: ApproverStampRecord,
) -> tuple[str, UUID]:
    today_ist = datetime.now(_IST_TZ).date()
    owner_uuid = await _resolve_identity_ref(
        session,
        row_cells.get("owner_identity_id", ""),
        "Vehicle Owner",
    )
    vehicle_cat = (
        VehicleCategory(row_cells["vehicle_category"].strip().upper())
        if "vehicle_category" in row_cells
        else VehicleCategory.FOUR_WHEELER
    )
    exempt_docs: list[VehicleDocKind] | None = None
    if vehicle_cat is VehicleCategory.MILITARY_SERVICE_VEHICLE:
        docs: list[VehicleDocKind] = []
        if _parse_bool_cell(row_cells.get("exempt_puc"), default=True):
            docs.append(VehicleDocKind.PUC)
        if _parse_bool_cell(row_cells.get("exempt_insurance"), default=True):
            docs.append(VehicleDocKind.INSURANCE)
        exempt_docs = docs

    rc_expiry = (
        _parse_date_cell(row_cells["rc_expiry"], field_label="rc_expiry")
        if "rc_expiry" in row_cells
        else None
    )
    dl_expiry = (
        _parse_date_cell(row_cells["dl_expiry"], field_label="dl_expiry")
        if "dl_expiry" in row_cells
        else None
    )
    insurance_expiry = (
        _parse_date_cell(row_cells["insurance_expiry"], field_label="insurance_expiry")
        if "insurance_expiry" in row_cells
        else None
    )
    puc_expiry = (
        _parse_date_cell(row_cells["puc_expiry"], field_label="puc_expiry")
        if "puc_expiry" in row_cells
        else None
    )

    permit_from = (
        _parse_date_cell(row_cells["permit_valid_from"], field_label="permit_valid_from")
        if "permit_valid_from" in row_cells
        else today_ist
    )
    permit_from_time = (
        normalize_time_24h(row_cells.get("permit_valid_from_time"), "permit_valid_from_time")
        or "00:00"
    )
    permit_until = (
        _parse_date_cell(row_cells["permit_valid_until"], field_label="permit_valid_until")
        if "permit_valid_until" in row_cells
        else resolve_default_vehicle_permit_until(
            permit_valid_from=permit_from,
            rc_expiry=rc_expiry,
            dl_expiry=dl_expiry,
            insurance_expiry=insurance_expiry,
            puc_expiry=puc_expiry,
            exempt_documents=exempt_docs,
        )
    )
    permit_until_time = (
        normalize_time_24h(row_cells.get("permit_valid_until_time"), "permit_valid_until_time")
        or "23:59"
    )
    req = VehicleEnrollRequest(
        owner_identity_id=owner_uuid,
        plate_number=row_cells.get("plate_number", ""),
        vehicle_category=vehicle_cat,
        make_model=row_cells.get("make_model"),
        color=row_cells.get("color"),
        rfid_tag_uid=row_cells.get("rfid_tag_uid"),
        rc_number=row_cells.get("rc_number"),
        rc_expiry=rc_expiry,
        dl_number=row_cells.get("dl_number"),
        dl_holder_name=row_cells.get("dl_holder_name"),
        dl_expiry=dl_expiry,
        insurance_policy_no=row_cells.get("insurance_policy_no"),
        insurance_provider=row_cells.get("insurance_provider"),
        insurance_expiry=insurance_expiry,
        puc_number=row_cells.get("puc_number"),
        puc_expiry=puc_expiry,
        exempt_documents=exempt_docs,
        permit_valid_from=permit_from,
        permit_valid_from_time=permit_from_time,
        permit_valid_until=permit_until,
        permit_valid_until_time=permit_until_time,
        form_template_key=template.template_key,
        custom_metadata=custom_meta,
    )
    created = await vehicle_service.enroll_vehicle(
        session,
        payload=req,
        principal=principal,
        approver_stamp=import_stamp,
        skip_binary_custom_fields=True,
    )
    return created.plate_number_normalized, created.id


async def _import_single_visitor_row(
    session: AsyncSession,
    *,
    template: FormTemplateResponse,
    row_cells: dict[str, str],
    custom_meta: dict[str, Any],
    visitor_service: VisitorService,
    principal: OperatorPrincipal,
    import_stamp: ApproverStampRecord,
) -> tuple[str, UUID]:
    host_uuid = await _resolve_identity_ref(
        session,
        row_cells.get("host_identity_id", ""),
        "Host",
    )
    escort_uuid: UUID | None = None
    if "escort_identity_id" in row_cells:
        escort_uuid = await _resolve_identity_ref(
            session,
            row_cells["escort_identity_id"],
            "Escort",
        )
    subzones = [
        s.strip().upper() for s in row_cells.get("granular_subzones", "").split(",") if s.strip()
    ]
    rfid_num: int | None = None
    if "rfid_card_number" in row_cells:
        rfid_num = int(float(row_cells["rfid_card_number"]))
    zone = (
        SecurityZone(row_cells["assigned_zone"].strip().upper())
        if "assigned_zone" in row_cells
        else SecurityZone.DOMESTIC_GREEN
    )
    req = VisitorPassCreateRequest(
        visitor_full_name=row_cells.get("visitor_full_name"),
        visitor_phone=row_cells.get("visitor_phone"),
        locality_summary=row_cells.get("locality_summary"),
        visitor_gender=row_cells.get("visitor_gender"),
        permanent_address=row_cells.get("permanent_address"),
        id_card_number_masked=row_cells.get("id_card_number_masked"),
        visit_kind=row_cells.get("visit_kind") or "PERSONAL",
        place_of_visit=row_cells.get("place_of_visit"),
        rc_dl_verified=row_cells.get("rc_dl_verified"),
        nationality=row_cells.get("nationality") or "INDIAN",
        remarks=row_cells.get("remarks"),
        assigned_zone=zone,
        granular_subzones=subzones,
        host_identity_id=host_uuid,
        host_quarter_or_unit=row_cells.get("host_quarter_or_unit"),
        escort_identity_id=escort_uuid,
        rfid_card_number=rfid_num,
        purpose_of_visit=row_cells.get("purpose_of_visit"),
        checked_in_gate_id=row_cells.get("checked_in_gate_id", "G2_MAIN"),
        valid_from_time=row_cells.get("valid_from_time"),
        valid_until_time=row_cells.get("valid_until_time"),
        form_template_key=template.template_key,
        custom_metadata=custom_meta,
    )
    created = await visitor_service.issue_visitor_pass(
        session,
        payload=req,
        principal=principal,
        approver_stamp=import_stamp,
        skip_binary_custom_fields=True,
    )
    return created.pass_number, created.id


@router.post("/templates/{template_key}/excel-import", response_model=ExcelBulkImportResponse)
async def bulk_import_excel(
    template_key: str,
    request: Request,
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.DATA_FEEDER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    form_service: Annotated[FormTemplateService, Depends(_get_form_service)],
    identity_service: Annotated[IdentityService, Depends(_get_identity_service)],
    vehicle_service: Annotated[VehicleService, Depends(_get_vehicle_service)],
    visitor_service: Annotated[VisitorService, Depends(_get_visitor_service)],
    adms_orchestrator: Annotated[AdmsSyncOrchestrator, Depends(_get_adms_orchestrator)],
    allocator: Annotated[DualIdAllocator, Depends(_get_allocator)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
) -> ExcelBulkImportResponse:
    """Bulk import rows from a filled .xlsx workbook with per-row error isolation."""
    try:
        tpl = await form_service.get_template(session, template_key)
    except FormTemplateNotFoundError as exc:
        raise _translate_form_error(exc) from exc

    if (
        tpl.base_target is FormTargetScope.OPERATOR_REGISTRATION
        and principal.role is not SystemRole.MASTER_ADMIN
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only MASTER_ADMIN may bulk import operator accounts",
        )

    content_type = request.headers.get("content-type", "").lower()
    raw_body = await request.body()
    if "application/json" in content_type or raw_body.lstrip().startswith(b"{"):
        try:
            upload_req = ExcelImportUploadRequest.model_validate_json(raw_body)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        raw_xlsx = base64.b64decode(upload_req.content_b64.encode("ascii"))
    else:
        raw_xlsx = raw_body

    try:
        parsed_rows = parse_excel_rows_for_template(raw_xlsx, template=tpl)
    except ExcelFormatError as exc:
        raise _translate_form_error(exc) from exc

    import_stamp = ApproverStampRecord(
        approver_identity_id=principal.id,
        approver_service_no=principal.service_no,
        approver_rank=principal.rank,
        approver_full_name=principal.full_name,
        verify_method=VerificationMethod.FACE,
        device_serial="EXCEL-BULK-IMPORT",
        device_display_name="Excel Bulk Import Studio",
        approved_at=datetime.now(UTC),
    )

    row_results: list[ExcelImportRowResult] = []
    created_count = 0
    error_count = 0
    module = module_for_target_scope(tpl.base_target)

    for row_num, row_cells in parsed_rows:
        try:
            custom_meta = _build_custom_meta_from_row(tpl.schema_payload.fields, row_cells)
            if module is not None:
                ident, ent_id = await _import_single_pass_row(
                    session,
                    template=tpl,
                    module=module,
                    row_cells=row_cells,
                    custom_meta=custom_meta,
                    identity_service=identity_service,
                    adms_orchestrator=adms_orchestrator,
                    principal=principal,
                    import_stamp=import_stamp,
                )
            elif tpl.base_target is FormTargetScope.VEHICLE_ENROLLMENT:
                ident, ent_id = await _import_single_vehicle_row(
                    session,
                    template=tpl,
                    row_cells=row_cells,
                    custom_meta=custom_meta,
                    vehicle_service=vehicle_service,
                    principal=principal,
                    import_stamp=import_stamp,
                )
            elif tpl.base_target is FormTargetScope.VISITOR_PASS:
                ident, ent_id = await _import_single_visitor_row(
                    session,
                    template=tpl,
                    row_cells=row_cells,
                    custom_meta=custom_meta,
                    visitor_service=visitor_service,
                    principal=principal,
                    import_stamp=import_stamp,
                )
            else:
                op_req = OperatorCreateRequest(
                    service_no=row_cells.get("service_no", ""),
                    rank=row_cells.get("rank"),
                    full_name=row_cells.get("full_name", ""),
                    role=(
                        SystemRole(row_cells["role"].strip().upper())
                        if "role" in row_cells
                        else SystemRole.PASS_AUTHORIZER
                    ),
                    password=row_cells.get("password", ""),
                    can_approve_passes=_parse_bool_cell(
                        row_cells.get("can_approve_passes"), default=True
                    ),
                    enroll_on_frt=_parse_bool_cell(row_cells.get("enroll_on_frt"), default=True),
                    form_template_key=tpl.template_key,
                    custom_metadata=custom_meta,
                )
                created_op = await persist_new_operator(
                    session,
                    payload=op_req,
                    principal=principal,
                    allocator=allocator,
                    audit_service=audit_service,
                    orchestrator=adms_orchestrator,
                    form_service=form_service,
                    skip_binary_custom_fields=True,
                )
                ident, ent_id = created_op.service_no, created_op.id

            created_count += 1
            row_results.append(
                ExcelImportRowResult(
                    row_number=row_num,
                    status="CREATED",
                    identifier=ident,
                    entity_id=ent_id,
                )
            )
        except (
            ValidationError,
            ValueError,
            LookupError,
            HTTPException,
            IdentityConflictError,
            IdentityNotFoundError,
            IdentityValidationError,
            VehicleConflictError,
            VehicleNotFoundError,
            VehicleValidationError,
            InvalidPlateFormatError,
            VisitorConflictError,
            VisitorNotFoundError,
            VisitorValidationError,
            FormTemplateValidationError,
        ) as exc:
            await session.rollback()
            error_count += 1
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            row_results.append(
                ExcelImportRowResult(
                    row_number=row_num,
                    status="ERROR",
                    error_detail=str(detail),
                )
            )

    await audit_service.record_event(
        session,
        actor_id=principal.id,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        action_type="FORM_EXCEL_BULK_IMPORT",
        target_type="dynamic_form_templates",
        target_id=tpl.template_key,
        after_state={
            "total_rows": len(parsed_rows),
            "created_count": created_count,
            "error_count": error_count,
        },
    )
    await session.commit()

    return ExcelBulkImportResponse(
        template_key=tpl.template_key,
        base_target=tpl.base_target,
        total_rows=len(parsed_rows),
        created_count=created_count,
        error_count=error_count,
        rows=row_results,
    )

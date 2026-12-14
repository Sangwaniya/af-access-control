"""Universal search API endpoint covering passes, vehicles, visitors, form fields, BA & devices."""

from datetime import UTC, datetime
from typing import Annotated, cast
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.security.auth_rbac import OperatorPrincipal, get_current_principal
from core_server.services.export_service import (
    build_tabular_docx_bytes,
    build_tabular_pdf_bytes,
    build_tabular_xlsx_bytes,
)
from core_server.services.search_service import SearchService
from shared_contracts.enums import PresenceState, UniversalSearchCategory
from shared_contracts.schemas import UniversalSearchResponse

_IST_TZ = ZoneInfo("Asia/Kolkata")
router = APIRouter(prefix="/api/v1/search", tags=["search"])


def _get_search_service(request: Request) -> SearchService:
    return cast(SearchService, request.app.state.search_service)


@router.get("", response_model=UniversalSearchResponse)
async def universal_station_search(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    search_service: Annotated[SearchService, Depends(_get_search_service)],
    q: Annotated[str, Query(max_length=160)] = "",
    category: UniversalSearchCategory | None = None,
    template_key: Annotated[str | None, Query(max_length=64)] = None,
    field_key: Annotated[str | None, Query(max_length=64)] = None,
    field_value: Annotated[str | None, Query(max_length=160)] = None,
    unit_or_org: Annotated[str | None, Query(max_length=128)] = None,
    residency_type: Annotated[str | None, Query(max_length=64)] = None,
    presence_state: PresenceState | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 80,
) -> UniversalSearchResponse:
    """Search across records, custom form fields, unit, residency, presence, devices & logs."""
    return await search_service.universal_search(
        session,
        principal=principal,
        query=q,
        category=category,
        template_key=template_key,
        field_key=field_key,
        field_value=field_value,
        unit_or_org=unit_or_org,
        residency_type=residency_type,
        presence_state=presence_state,
        limit=limit,
    )


@router.get("/export")
async def export_universal_search(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    search_service: Annotated[SearchService, Depends(_get_search_service)],
    export_format: str = "pdf",
    q: Annotated[str, Query(max_length=160)] = "",
    category: UniversalSearchCategory | None = None,
    template_key: Annotated[str | None, Query(max_length=64)] = None,
    field_key: Annotated[str | None, Query(max_length=64)] = None,
    field_value: Annotated[str | None, Query(max_length=160)] = None,
    unit_or_org: Annotated[str | None, Query(max_length=128)] = None,
    residency_type: Annotated[str | None, Query(max_length=64)] = None,
    presence_state: PresenceState | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> Response:
    """Export Universal Search hits directly as PDF, DOCX, or XLSX."""
    res = await search_service.universal_search(
        session,
        principal=principal,
        query=q,
        category=category,
        template_key=template_key,
        field_key=field_key,
        field_value=field_value,
        unit_or_org=unit_or_org,
        residency_type=residency_type,
        presence_state=presence_state,
        limit=limit,
    )
    stamp = datetime.now(UTC).astimezone(_IST_TZ).strftime("%Y%m%d_%H%M")
    title = "AFS Sulur — Station Directory & Universal Search Export"
    subtitle = (
        f"Hits: {len(res.hits)} of {res.total_hits} | "
        f"Unit: {unit_or_org or 'All'} | "
        f"Residency: {residency_type or 'All'} | "
        f"Presence: {presence_state.value if presence_state else 'All'}"
    )
    headers = [
        "Category",
        "Code",
        "Title",
        "Details / Summary",
        "Status",
        "Form Template",
        "Updated (IST)",
    ]
    rows = [
        [
            h.category.value,
            h.primary_code,
            h.title,
            h.subtitle,
            h.status_label,
            h.form_template_key or "",
            h.timestamp_utc.astimezone(_IST_TZ).strftime("%Y-%m-%d %H:%M")
            if h.timestamp_utc
            else "",
        ]
        for h in res.hits
    ]
    fmt = export_format.strip().lower()
    if fmt == "docx":
        content = build_tabular_docx_bytes(
            title=title, subtitle=subtitle, headers=headers, rows=rows
        )
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ext = "docx"
    elif fmt == "xlsx":
        content = build_tabular_xlsx_bytes(sheet_name="Search_Export", headers=headers, rows=rows)
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ext = "xlsx"
    else:
        content = build_tabular_pdf_bytes(
            title=title, subtitle=subtitle, headers=headers, rows=rows
        )
        mime = "application/pdf"
        ext = "pdf"
    return Response(
        content=content,
        media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="afs_sulur_search_{stamp}.{ext}"'},
    )

"""Universal search API endpoint covering passes, vehicles, visitors, form fields, BA & devices."""

from typing import Annotated, cast

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.security.auth_rbac import OperatorPrincipal, get_current_principal
from core_server.services.search_service import SearchService
from shared_contracts.enums import UniversalSearchCategory
from shared_contracts.schemas import UniversalSearchResponse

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
    limit: Annotated[int, Query(ge=1, le=200)] = 80,
) -> UniversalSearchResponse:
    """Search across all records, dynamic custom form fields, schemas, BA tests, devices & logs."""
    return await search_service.universal_search(
        session,
        principal=principal,
        query=q,
        category=category,
        template_key=template_key,
        field_key=field_key,
        field_value=field_value,
        limit=limit,
    )

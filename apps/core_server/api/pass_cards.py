"""Pass Card Builder Studio endpoints (templates, visual layout edits, and resets)."""

from __future__ import annotations

from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.security.auth_rbac import OperatorPrincipal, require_roles
from core_server.services.pass_card_service import (
    PassCardConflictError,
    PassCardNotFoundError,
    PassCardService,
)
from shared_contracts.enums import SystemRole
from shared_contracts.schemas import (
    PassCardTemplateCreateRequest,
    PassCardTemplateResponse,
    PassCardTemplateUpdateRequest,
)

router = APIRouter(prefix="/api/v1/pass-cards", tags=["pass-cards"])


def _get_pass_card_service(request: Request) -> PassCardService:
    return cast(PassCardService, request.app.state.pass_card_service)


@router.get("/templates", response_model=list[PassCardTemplateResponse])
async def list_pass_card_templates(
    _principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.DATA_FEEDER,
                SystemRole.GATE_SENTRY,
                SystemRole.COMMAND_VIEWER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    service: Annotated[PassCardService, Depends(_get_pass_card_service)],
    include_inactive: bool = Query(default=False),
) -> list[PassCardTemplateResponse]:
    """List Pass Card Studio layouts for Pass Printing & Studio configuration."""
    return await service.list_templates(session, include_inactive=include_inactive)


@router.get("/templates/{template_key}", response_model=PassCardTemplateResponse)
async def get_pass_card_template(
    template_key: str,
    _principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.DATA_FEEDER,
                SystemRole.GATE_SENTRY,
                SystemRole.COMMAND_VIEWER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    service: Annotated[PassCardService, Depends(_get_pass_card_service)],
) -> PassCardTemplateResponse:
    """Fetch a single Pass Card Studio layout by template_key."""
    try:
        return await service.get_template(session, template_key)
    except PassCardNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/templates",
    response_model=PassCardTemplateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_pass_card_template(
    payload: PassCardTemplateCreateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    service: Annotated[PassCardService, Depends(_get_pass_card_service)],
) -> PassCardTemplateResponse:
    """Create a custom Pass Card layout in Pass Builder Studio (MASTER_ADMIN only)."""
    try:
        return await service.create_template(session, payload=payload, principal=principal)
    except PassCardConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.put("/templates/{template_key}", response_model=PassCardTemplateResponse)
async def update_pass_card_template(
    template_key: str,
    payload: PassCardTemplateUpdateRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    service: Annotated[PassCardService, Depends(_get_pass_card_service)],
) -> PassCardTemplateResponse:
    """Update coordinates, colors, images, or dimensions of a Pass Card template."""
    try:
        return await service.update_template(
            session,
            template_key=template_key,
            payload=payload,
            principal=principal,
        )
    except PassCardNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/templates/{template_key}/reset", response_model=PassCardTemplateResponse)
async def reset_pass_card_template(
    template_key: str,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    service: Annotated[PassCardService, Depends(_get_pass_card_service)],
) -> PassCardTemplateResponse:
    """Reset a built-in Pass Card Studio layout back to station defaults."""
    try:
        return await service.reset_builtin_template(
            session,
            template_key=template_key,
            principal=principal,
        )
    except PassCardNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete("/templates/{template_key}")
async def delete_pass_card_template(
    template_key: str,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    service: Annotated[PassCardService, Depends(_get_pass_card_service)],
) -> dict[str, Any]:
    """Delete a custom Pass Card Studio layout (built-in templates cannot be deleted)."""
    try:
        return await service.delete_template(
            session,
            template_key=template_key,
            principal=principal,
        )
    except PassCardNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PassCardConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

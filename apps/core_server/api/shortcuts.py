"""API endpoints for admin-editable local-only navigation shortcuts (/biometric, etc.)."""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.security.auth_rbac import (
    OperatorPrincipal,
    get_current_principal,
    require_roles,
)
from core_server.services.shortcut_service import (
    ShortcutConflictError,
    ShortcutNotFoundError,
    ShortcutService,
)
from shared_contracts.enums import SystemRole
from shared_contracts.schemas import (
    NavigationShortcutResponse,
    NavigationShortcutUpsertRequest,
    PublicShortcutSummary,
)

router = APIRouter(prefix="/api/v1/shortcuts", tags=["shortcuts"])


def _get_shortcut_service(request: Request) -> ShortcutService:
    return cast(ShortcutService, request.app.state.shortcut_service)


@router.get("/public", response_model=list[PublicShortcutSummary])
async def list_public_shortcuts(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    shortcut_service: Annotated[ShortcutService, Depends(_get_shortcut_service)],
) -> list[PublicShortcutSummary]:
    """List active non-sensitive shortcut directories for /home launch cards."""
    return await shortcut_service.list_public_summaries(session)


@router.get("", response_model=list[NavigationShortcutResponse])
async def list_shortcuts(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    shortcut_service: Annotated[ShortcutService, Depends(_get_shortcut_service)],
) -> list[NavigationShortcutResponse]:
    """List all configured local shortcuts for authenticated station operators."""
    del principal
    return await shortcut_service.list_shortcuts(session, active_only=False)


@router.put("", response_model=NavigationShortcutResponse)
@router.post("", response_model=NavigationShortcutResponse)
async def upsert_shortcut(
    payload: NavigationShortcutUpsertRequest,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    shortcut_service: Annotated[ShortcutService, Depends(_get_shortcut_service)],
) -> NavigationShortcutResponse:
    """Create or update an editable local-only shortcut target (MASTER_ADMIN only)."""
    return await shortcut_service.upsert_shortcut(
        session,
        payload=payload,
        actor=principal,
    )


@router.delete("/{slug}")
async def delete_shortcut(
    slug: str,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    shortcut_service: Annotated[ShortcutService, Depends(_get_shortcut_service)],
) -> dict[str, object]:
    """Delete a custom local shortcut (system default /biometric remains editable)."""
    try:
        return await shortcut_service.delete_shortcut(
            session,
            raw_slug=slug,
            actor=principal,
        )
    except ShortcutNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ShortcutConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

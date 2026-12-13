"""System health endpoint reporting IST time and dependency probes."""

from datetime import datetime
from typing import Annotated, cast
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from core_server.config import Settings
from core_server.db import InfraManager

router = APIRouter(prefix="/api/v1/system", tags=["system"])


class SystemHealthResponse(BaseModel):
    """Structured health report for AFS Sulur Core Server."""

    station_code: str
    version: str
    air_gapped_mode: bool
    timezone: str
    postgres_connected: bool
    valkey_connected: bool
    server_time_ist: datetime


def get_settings_dep(request: Request) -> Settings:
    """Resolve Settings bound to FastAPI application state."""
    return cast(Settings, request.app.state.settings)


def get_infra_dep(request: Request) -> InfraManager:
    """Resolve InfraManager bound to FastAPI application state."""
    return cast(InfraManager, request.app.state.infra)


@router.get("/health", response_model=SystemHealthResponse)
async def system_health(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings_dep)],
    infra: Annotated[InfraManager, Depends(get_infra_dep)],
) -> SystemHealthResponse:
    """Return server identity, IST clock, and PostgreSQL/Valkey readiness."""
    status = await infra.check_health()
    usb_update_service = getattr(request.app.state, "usb_update_service", None)
    active_version = (
        str(getattr(usb_update_service, "current_version", settings.APP_VERSION))
        if usb_update_service is not None
        else settings.APP_VERSION
    )
    return SystemHealthResponse(
        station_code=settings.STATION_CODE,
        version=active_version,
        air_gapped_mode=True,
        timezone=settings.TIMEZONE,
        postgres_connected=status.postgres_connected,
        valkey_connected=status.valkey_connected,
        server_time_ist=datetime.now(ZoneInfo(settings.TIMEZONE)),
    )

"""FastAPI application factory with offline security headers and lifecycle hooks."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response

from core_server.api.health import router as health_router
from core_server.config import Settings, get_settings
from core_server.db import InfraManager
from core_server.logging_guard import configure_logging


def create_app(
    settings: Settings | None = None,
    infra: InfraManager | None = None,
) -> FastAPI:
    """Create and configure the AFS Sulur FastAPI application."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings)

    owns_infra = infra is None
    resolved_infra = infra or InfraManager(resolved_settings)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        application.state.settings = resolved_settings
        application.state.infra = resolved_infra
        try:
            yield
        finally:
            if owns_infra:
                await resolved_infra.close()

    application = FastAPI(
        title="AFS Sulur — Trident Access Management Core Server",
        version=resolved_settings.APP_VERSION,
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    application.state.infra = resolved_infra

    @application.middleware("http")
    async def enforce_offline_security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "default-src 'self'"
        return response

    application.include_router(health_router)
    return application


app = create_app()

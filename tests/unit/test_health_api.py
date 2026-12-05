"""Tests for /api/v1/system/health, security headers, config, and async DB/Valkey probes."""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from core_server.config import Settings, get_settings
from core_server.db import InfraHealthStatus, InfraManager
from core_server.main import create_app


class _StubInfraManager:
    """Minimal InfraManager double returning controlled health states."""

    def __init__(self, postgres_ok: bool, valkey_ok: bool) -> None:
        self._postgres_ok = postgres_ok
        self._valkey_ok = valkey_ok
        self.closed = False

    async def check_health(self, timeout_sec: float = 1.5) -> InfraHealthStatus:
        del timeout_sec
        return InfraHealthStatus(
            postgres_connected=self._postgres_ok,
            valkey_connected=self._valkey_ok,
        )

    async def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize(
    ("pg_ok", "valkey_ok"),
    [
        (True, True),
        (False, False),
        (True, False),
    ],
)
async def test_health_endpoint_states_and_security_headers(
    test_settings: Settings,
    pg_ok: bool,
    valkey_ok: bool,
) -> None:
    """Verify healthy and degraded health responses and strict offline security headers."""
    stub_infra = _StubInfraManager(postgres_ok=pg_ok, valkey_ok=valkey_ok)
    app = create_app(settings=test_settings, infra=stub_infra)  # type: ignore[arg-type]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/api/v1/system/health")

    assert response.status_code == 200
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Content-Security-Policy"] == "default-src 'self'"

    body = response.json()
    assert body["station_code"] == "AFS-SULUR-43WG"
    assert body["version"] == "0.1.0"
    assert body["air_gapped_mode"] is True
    assert body["timezone"] == "Asia/Kolkata"
    assert body["postgres_connected"] is pg_ok
    assert body["valkey_connected"] is valkey_ok

    parsed_time = datetime.fromisoformat(body["server_time_ist"])
    offset = parsed_time.utcoffset()
    assert offset is not None
    assert offset.total_seconds() == 330 * 60


async def test_infra_manager_probes_and_graceful_degradation(test_settings: Settings) -> None:
    """Verify InfraManager handles both live mocks and connection exceptions cleanly."""
    manager = InfraManager(test_settings)

    mock_conn = AsyncMock()
    mock_conn.execute = AsyncMock(return_value=None)
    mock_connect_ctx = MagicMock()
    mock_connect_ctx.__aenter__ = AsyncMock(return_value=mock_conn)
    mock_connect_ctx.__aexit__ = AsyncMock(return_value=False)

    manager.engine = MagicMock()
    manager.engine.connect = MagicMock(return_value=mock_connect_ctx)
    manager.engine.dispose = AsyncMock(return_value=None)

    manager.valkey = MagicMock()
    manager.valkey.ping = AsyncMock(return_value=True)
    manager.valkey.aclose = AsyncMock(return_value=None)

    healthy = await manager.check_health()
    assert healthy == InfraHealthStatus(postgres_connected=True, valkey_connected=True)

    manager.engine.connect = MagicMock(side_effect=SQLAlchemyError("db offline"))
    manager.valkey.ping = AsyncMock(side_effect=RedisError("valkey offline"))

    degraded = await manager.check_health()
    assert degraded == InfraHealthStatus(postgres_connected=False, valkey_connected=False)

    mock_session = AsyncMock()
    session_ctx = MagicMock()
    session_ctx.__aenter__ = AsyncMock(return_value=mock_session)
    session_ctx.__aexit__ = AsyncMock(return_value=False)
    manager.session_factory = MagicMock(return_value=session_ctx)

    yielded = [s async for s in manager.session()]
    assert yielded == [mock_session]

    await manager.close()
    manager.engine.dispose.assert_awaited_once()
    manager.valkey.aclose.assert_awaited_once()


async def test_app_lifespan_closes_owned_infra(test_settings: Settings) -> None:
    """App lifespan disposes InfraManager when constructed by create_app."""
    app = create_app(settings=test_settings)
    app.state.infra.close = AsyncMock(return_value=None)

    async with app.router.lifespan_context(app):
        assert app.state.settings.STATION_CODE == "AFS-SULUR-43WG"

    app.state.infra.close.assert_awaited_once()


def test_settings_timezone_validation_and_cache() -> None:
    """Invalid IANA timezones raise ValidationError; valid cached settings work."""
    with pytest.raises(ValidationError, match="Unknown IANA timezone"):
        Settings(TIMEZONE="Mars/Olympus_Mons")

    get_settings.cache_clear()
    cached = get_settings()
    assert cached.TIMEZONE == "Asia/Kolkata"
    assert cached.TIMEZONE_OFFSET_MIN == 330

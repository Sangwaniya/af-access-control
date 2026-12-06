"""Async PostgreSQL 16 and Valkey connection management and health probes."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import cast

import redis.asyncio as aioredis
from fastapi import Request
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core_server.config import Settings
from core_server.models.base import Base

__all__ = ["Base", "InfraHealthStatus", "InfraManager", "get_db_session"]


@dataclass(frozen=True, slots=True)
class InfraHealthStatus:
    """Structured connectivity status returned by database and cache health probes."""

    postgres_connected: bool
    valkey_connected: bool


class InfraManager:
    """Manages async PostgreSQL and Valkey client lifecycles cleanly."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.engine: AsyncEngine = create_async_engine(
            settings.DATABASE_URL,
            pool_pre_ping=True,
        )
        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            bind=self.engine,
            expire_on_commit=False,
            autoflush=False,
        )
        self.valkey: aioredis.Redis[str] = aioredis.from_url(
            settings.VALKEY_URL,
            decode_responses=True,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
        )

    async def ping_postgres(self, timeout_sec: float = 1.5) -> bool:
        """Probe PostgreSQL with SELECT 1; return False if unreachable."""
        try:
            async with asyncio.timeout(timeout_sec):
                async with self.engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
            return True
        except (OSError, TimeoutError, SQLAlchemyError):
            return False

    async def ping_valkey(self, timeout_sec: float = 1.5) -> bool:
        """Probe Valkey with PING; return False if unreachable."""
        try:
            async with asyncio.timeout(timeout_sec):
                result = await self.valkey.ping()
            return bool(result)
        except (OSError, TimeoutError, RedisError):
            return False

    async def check_health(self, timeout_sec: float = 1.5) -> InfraHealthStatus:
        """Concurrently check PostgreSQL and Valkey availability."""
        pg_ok, valkey_ok = await asyncio.gather(
            self.ping_postgres(timeout_sec=timeout_sec),
            self.ping_valkey(timeout_sec=timeout_sec),
        )
        return InfraHealthStatus(
            postgres_connected=pg_ok,
            valkey_connected=valkey_ok,
        )

    async def session(self) -> AsyncIterator[AsyncSession]:
        """Yield an async SQLAlchemy session for request handlers."""
        async with self.session_factory() as db_session:
            yield db_session

    async def close(self) -> None:
        """Gracefully dispose database engine pools and close Valkey connections."""
        await self.engine.dispose()
        # types-redis 4.6 stubs omit aclose(), which replaced deprecated close() in redis>=5.0.1.
        await self.valkey.aclose()  # type: ignore[attr-defined]


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding an async SQLAlchemy session from app state."""
    infra = cast(InfraManager, request.app.state.infra)
    async with infra.session_factory() as db_session:
        yield db_session

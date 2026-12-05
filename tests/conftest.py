"""Shared pytest fixtures for afs-sulur unit tests."""

from zoneinfo import ZoneInfo

import pytest

from core_server.config import Settings


@pytest.fixture
def ist_zone() -> ZoneInfo:
    """Return the Asia/Kolkata timezone instance."""
    return ZoneInfo("Asia/Kolkata")


@pytest.fixture
def test_settings() -> Settings:
    """Return deterministic air-gapped test settings without external services."""
    return Settings(
        APP_ENV="test",
        STATION_CODE="AFS-SULUR-43WG",
        TIMEZONE="Asia/Kolkata",
        TIMEZONE_OFFSET_MIN=330,
        DATABASE_URL="postgresql+asyncpg://afs_test:afs_test@127.0.0.1:5432/afs_sulur_test",
        VALKEY_URL="redis://127.0.0.1:6379/15",
        LOG_LEVEL="INFO",
        LOG_JSON=True,
    )

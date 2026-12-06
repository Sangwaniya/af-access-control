"""Shared pytest fixtures for afs-sulur unit tests."""

from collections.abc import Callable
from functools import lru_cache
from zoneinfo import ZoneInfo

import pytest
from argon2 import PasswordHasher

from core_server.config import Settings

_TEST_FAST_PASSWORD_HASHER = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)


@lru_cache(maxsize=64)
def fast_test_password_hash(password: str) -> str:
    """Compute and cache a test-only low-cost Argon2id PHC hash for fast test fixtures.

    Production PasswordHasher() defaults in ``auth_rbac.py`` remain untouched;
    ``verify_password()`` verifies this PHC hash directly using its embedded parameters.
    """
    return _TEST_FAST_PASSWORD_HASHER.hash(password)


@pytest.fixture(scope="session")
def fast_password_hasher() -> Callable[[str], str]:
    """Session-scoped helper returning cached test-only Argon2id password hashes."""
    return fast_test_password_hash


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

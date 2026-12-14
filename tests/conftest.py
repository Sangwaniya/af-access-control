"""Shared pytest fixtures for afs-sulur unit tests."""

from collections.abc import Callable
from functools import lru_cache
from zoneinfo import ZoneInfo

import pytest
from argon2 import PasswordHasher

from core_server.config import Settings

_TEST_FAST_PASSWORD_HASHER = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)


class _MemoizedFastPasswordHasher:
    """Test-only PasswordHasher delegating to cached low-cost Argon2id hashes."""

    def hash(self, password: str) -> str:
        return fast_test_password_hash(password)

    def verify(self, password_hash: str, password: str) -> bool:
        return _TEST_FAST_PASSWORD_HASHER.verify(password_hash, password)


_MEMOIZED_FAST_HASHER = _MemoizedFastPasswordHasher()


@lru_cache(maxsize=64)
def fast_test_password_hash(password: str) -> str:
    """Compute and cache a test-only low-cost Argon2id PHC hash for fast test fixtures.

    Production PasswordHasher() defaults in ``auth_rbac.py`` remain untouched;
    ``verify_password()`` verifies this PHC hash directly using its embedded parameters.
    """
    return _TEST_FAST_PASSWORD_HASHER.hash(password)


@pytest.fixture(autouse=True)
def _use_fast_test_argon2_hasher(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Speed up fixture operator seeding/logins except in dedicated crypto tests."""
    if "test_crypto_and_rbac" in request.node.nodeid:
        return
    from core_server.security import auth_rbac

    monkeypatch.setattr(auth_rbac, "_PASSWORD_HASHER", _MEMOIZED_FAST_HASHER)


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

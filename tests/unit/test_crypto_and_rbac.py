"""Tests for CryptoVault AES-256-GCM rotation, Argon2id auth, and RBAC enforcement."""

import base64
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.operator import SystemOperator
from core_server.security.auth_rbac import (
    AuthenticationError,
    TokenService,
    hash_password,
    verify_password,
)
from core_server.security.crypto_vault import (
    CryptoVault,
    VaultConfigurationError,
    VaultIntegrityError,
)
from shared_contracts.enums import SystemRole


def _b64_key(seed: bytes) -> str:
    assert len(seed) == 32
    return base64.b64encode(seed).decode("ascii")


def test_crypto_vault_roundtrip_aad_binding_and_key_rotation() -> None:
    """Verify AES-256-GCM AAD binding, tamper rejection, and retired-key decryption."""
    key_v1 = _b64_key(b"1" * 32)
    key_v2 = _b64_key(b"2" * 32)

    vault_v1 = CryptoVault(active_key_id="k1", active_key_b64=key_v1)
    envelope_v1 = vault_v1.encrypt_str("biometric-template-blob", "identity:100001")
    assert envelope_v1.startswith("v1:k1:")
    assert vault_v1.decrypt_str(envelope_v1, "identity:100001") == "biometric-template-blob"

    with pytest.raises(VaultIntegrityError, match="AAD mismatch"):
        vault_v1.decrypt_str(envelope_v1, "identity:100002")

    with pytest.raises(VaultIntegrityError, match="aad_context"):
        vault_v1.encrypt_str("secret", "   ")

    parts = envelope_v1.split(":")
    tampered_ct = f"{parts[0]}:{parts[1]}:{parts[2]}:AAAA{parts[3][4:]}"
    with pytest.raises(VaultIntegrityError):
        vault_v1.decrypt_str(tampered_ct, "identity:100001")

    with pytest.raises(VaultIntegrityError, match="Malformed"):
        vault_v1.decrypt_str("bad:envelope", "identity:100001")

    with pytest.raises(VaultIntegrityError, match="Unknown vault encryption key_id"):
        vault_v1.decrypt_str(f"v1:k99:{parts[2]}:{parts[3]}", "identity:100001")

    vault_v2 = CryptoVault(
        active_key_id="k2",
        active_key_b64=key_v2,
        retired_keys_b64={"k1": key_v1},
    )
    assert vault_v2.active_key_id == "k2"
    assert vault_v2.decrypt_str(envelope_v1, "identity:100001") == "biometric-template-blob"
    envelope_v2 = vault_v2.encrypt_str("rotated-payload", "audit:devices:SN01")
    assert envelope_v2.startswith("v1:k2:")
    assert vault_v2.decrypt_str(envelope_v2, "audit:devices:SN01") == "rotated-payload"


def test_crypto_vault_and_settings_key_validation() -> None:
    """Reject malformed, short, or colliding vault keys and invalid settings."""
    valid_key = _b64_key(b"A" * 32)
    with pytest.raises(VaultConfigurationError, match="key_id"):
        CryptoVault(active_key_id="bad:id", active_key_b64=valid_key)

    with pytest.raises(VaultConfigurationError, match="32 bytes"):
        CryptoVault(active_key_id="k1", active_key_b64=base64.b64encode(b"short").decode("ascii"))

    with pytest.raises(VaultConfigurationError, match="base64"):
        CryptoVault(active_key_id="k1", active_key_b64="!!!not-base64!!!")

    with pytest.raises(VaultConfigurationError, match="collides"):
        CryptoVault(
            active_key_id="k1",
            active_key_b64=valid_key,
            retired_keys_b64={"k1": valid_key},
        )

    with pytest.raises(ValidationError):
        Settings(ACTIVE_KEY_ID="bad:key")

    with pytest.raises(ValidationError):
        Settings(MASTER_ENCRYPTION_KEY_B64=base64.b64encode(b"too-short").decode("ascii"))

    with pytest.raises(ValidationError):
        Settings(RETIRED_ENCRYPTION_KEYS={"k0": "bad-b64"})


def test_argon2_password_and_hmac_token_validation() -> None:
    """Verify Argon2id hashing and token signature/expiry rejection."""
    pw_hash = hash_password("SulurGate#2026")
    assert verify_password("SulurGate#2026", pw_hash) is True
    assert verify_password("WrongPassword", pw_hash) is False
    assert verify_password("", pw_hash) is False
    assert verify_password("SulurGate#2026", "corrupted-hash") is False

    with pytest.raises(ValueError, match="empty"):
        hash_password("")

    token_svc = TokenService(secret_key="s" * 40, default_ttl_min=60)
    t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
    token, expires_at = token_svc.issue_operator_token(
        operator_id=uuid4(),
        service_no="28491-F",
        rank="Wg Cdr",
        full_name="Arjun Menon",
        role=SystemRole.MASTER_ADMIN,
        can_approve_passes=True,
        now=t0,
    )
    assert expires_at == t0 + timedelta(minutes=60)

    principal = token_svc.verify_operator_token(token, now=t0 + timedelta(minutes=10))
    assert principal.service_no == "28491-F"
    assert principal.role is SystemRole.MASTER_ADMIN

    parts = token.split(".")
    tampered_sig = f"{parts[0]}.{parts[1]}.{'A' * len(parts[2])}"
    with pytest.raises(AuthenticationError, match="signature"):
        token_svc.verify_operator_token(tampered_sig, now=t0)

    with pytest.raises(AuthenticationError, match="Malformed"):
        token_svc.verify_operator_token("invalid-token", now=t0)

    with pytest.raises(AuthenticationError, match="expired"):
        token_svc.verify_operator_token(token, now=t0 + timedelta(minutes=61))


@pytest.fixture
async def auth_app(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    """Create FastAPI app backed by temporary SQLite DB with seeded operators."""
    db_path = tmp_path / "auth_rbac.db"
    settings = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        LOG_JSON=True,
    )
    infra = InfraManager(settings)
    async with infra.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with infra.session_factory() as session:
        session.add_all(
            [
                SystemOperator(
                    service_no="ADMIN-01",
                    rank="Gp Capt",
                    full_name="Vikram Rao",
                    role=SystemRole.MASTER_ADMIN,
                    password_hash=hash_password("AdminPass!123"),
                    can_approve_passes=True,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="SENTRY-01",
                    rank="Sgt",
                    full_name="Manoj Kumar",
                    role=SystemRole.GATE_SENTRY,
                    password_hash=hash_password("SentryPass!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="INACTIVE-01",
                    rank="Cpl",
                    full_name="Inactive User",
                    role=SystemRole.COMMAND_VIEWER,
                    password_hash=hash_password("LockedPass!123"),
                    can_approve_passes=False,
                    is_active=False,
                ),
            ]
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client
    finally:
        await infra.close()


async def test_login_and_rbac_enforcement(auth_app: httpx.AsyncClient) -> None:
    """Verify login responses, 401 on missing/bad credentials, and 403 RBAC checks."""
    unauth = await auth_app.get("/api/v1/devices")
    assert unauth.status_code == 401

    bad_pw = await auth_app.post(
        "/api/v1/auth/login",
        json={"service_no": "ADMIN-01", "password": "WrongPassword"},
    )
    assert bad_pw.status_code == 401

    inactive = await auth_app.post(
        "/api/v1/auth/login",
        json={"service_no": "INACTIVE-01", "password": "LockedPass!123"},
    )
    assert inactive.status_code == 401

    sentry_login = await auth_app.post(
        "/api/v1/auth/login",
        json={"service_no": "SENTRY-01", "password": "SentryPass!123"},
    )
    assert sentry_login.status_code == 200
    sentry_token = sentry_login.json()["access_token"]

    forbidden_register = await auth_app.post(
        "/api/v1/devices",
        headers={"Authorization": f"Bearer {sentry_token}"},
        json={
            "serial_number": "ESSL001",
            "display_name": "Main Gate Lane 1",
            "gate_id": "G2_MAIN",
            "lane_type": "FOUR_WHEELER",
        },
    )
    assert forbidden_register.status_code == 403

    forbidden_verify = await auth_app.get(
        "/api/v1/audit/verify-chain",
        headers={"Authorization": f"Bearer {sentry_token}"},
    )
    assert forbidden_verify.status_code == 403

    admin_login = await auth_app.post(
        "/api/v1/auth/login",
        json={"service_no": "ADMIN-01", "password": "AdminPass!123"},
    )
    assert admin_login.status_code == 200
    admin_data = admin_login.json()
    assert admin_data["token_type"] in ("bearer",)
    assert admin_data["operator"]["service_no"] == "ADMIN-01"
    assert admin_data["operator"]["role"] == "MASTER_ADMIN"

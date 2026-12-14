"""Configuration settings loaded from environment or local .env file."""

import base64
import binascii
from functools import lru_cache
from typing import ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_dev_aes_key_b64() -> str:
    """Return a deterministic 32-byte AES-256-GCM key for local dev and unit tests."""
    return base64.b64encode(b"afs-sulur-dev-master-key-32bytes").decode("ascii")


def _default_dev_hmac_secret() -> str:
    """Return a deterministic 48-byte HMAC-SHA256 signing value for local dev and tests."""
    return "afs-sulur-local-dev-hmac-signing-material-000001"


def _validate_aes256_b64_key(value: str, label: str) -> str:
    """Validate that a base64 string decodes cleanly to exactly 32 bytes."""
    try:
        raw = base64.b64decode(value.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise ValueError(f"{label} must be valid base64") from exc
    if len(raw) != 32:
        raise ValueError(f"{label} must decode to exactly 32 bytes (AES-256)")
    return value


class Settings(BaseSettings):
    """Runtime configuration for the air-gapped AFS Sulur Core Server."""

    model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_ENV: str = "development"
    APP_VERSION: str = "1.0.0"
    STATION_CODE: str = "AFS-SULUR-43WG"
    TIMEZONE: str = "Asia/Kolkata"
    TIMEZONE_OFFSET_MIN: int = 330
    DATABASE_URL: str = (
        "postgresql+asyncpg://afs_admin:afs_local_dev_password_change_me@127.0.0.1:5432/afs_sulur"
    )
    VALKEY_URL: str = "redis://127.0.0.1:6379/0"
    DEFAULT_DUPLICATE_COOLDOWN_SEC: int = Field(default=60, ge=10, le=3600)
    LOG_LEVEL: str = "INFO"
    LOG_JSON: bool = True

    ACTIVE_KEY_ID: str = "k1"
    MASTER_ENCRYPTION_KEY_B64: str = Field(default_factory=_default_dev_aes_key_b64)
    RETIRED_ENCRYPTION_KEYS: dict[str, str] = Field(default_factory=dict)
    AUTH_TOKEN_SECRET: str = Field(default_factory=_default_dev_hmac_secret, min_length=32)
    OPERATOR_TOKEN_TTL_MIN: int = Field(default=480, ge=5, le=1440)
    APPROVER_TICKET_TTL_SEC: int = Field(default=60, ge=10, le=300)

    BACKUP_VAULT_DIR: str = "/var/lib/afs-sulur/backup-vault"
    BACKUP_RETENTION_DAYS: int = Field(default=200, ge=185, le=3650)
    AUTO_BOOT_RECONCILE: bool = False
    RELEASE_STAGING_DIR: str = "/var/lib/afs-sulur/release-staging"
    RELEASE_ED25519_PUBKEY_B64: str | None = None
    MDNS_HOSTNAMES: list[str] = Field(
        default_factory=lambda: ["trident.local", "biometric.local", "afs-sulur.local"]
    )
    LAN_DISCOVERY_ENABLED: bool = True
    LAN_DISCOVERY_PORT: int = Field(default=43430, ge=1024, le=65535)
    CORE_HTTP_PORT: int = Field(default=8000, ge=1, le=65535)
    CORE_HTTPS_PORT: int = Field(default=443, ge=1, le=65535)
    LOCAL_CA_CERT_PATH: str | None = None

    @field_validator("TIMEZONE")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown IANA timezone: {value}") from exc
        return value

    @field_validator("ACTIVE_KEY_ID")
    @classmethod
    def _validate_active_key_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or ":" in cleaned:
            raise ValueError("ACTIVE_KEY_ID must be non-empty and must not contain ':'")
        return cleaned

    @field_validator("MASTER_ENCRYPTION_KEY_B64")
    @classmethod
    def _validate_master_key(cls, value: str) -> str:
        return _validate_aes256_b64_key(value, "MASTER_ENCRYPTION_KEY_B64")

    @field_validator("RETIRED_ENCRYPTION_KEYS")
    @classmethod
    def _validate_retired_keys(cls, value: dict[str, str]) -> dict[str, str]:
        for key_id, key_b64 in value.items():
            if not key_id.strip() or ":" in key_id:
                raise ValueError(f"Invalid retired key_id: {key_id!r}")
            _validate_aes256_b64_key(key_b64, f"RETIRED_ENCRYPTION_KEYS[{key_id!r}]")
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings instance."""
    return Settings()

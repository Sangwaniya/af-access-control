"""Configuration settings for the autonomous workstation afs-edge-agent daemon."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from core_server.config import (
    _default_dev_aes_key_b64,
    _default_dev_hmac_secret,
    _validate_aes256_b64_key,
)


class EdgeSettings(BaseSettings):
    """Runtime settings for workstation Island-Mode cache, outbox vault, and ML110 sync."""

    model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(
        env_prefix="AFS_EDGE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_ENV: str = "production"
    APP_VERSION: str = "1.0.0"
    SOFTWARE_VERSION: str = "1.0.0"
    WORKSTATION_CODE: str = "WKS-G2-MAIN"
    ASSIGNED_GATE_ID: str = "G2_MAIN"
    IS_HOT_STANDBY: bool = False
    LOCAL_DB_PATH: str = "/var/lib/afs-edge/edge_cache.sqlite3"
    STORAGE_SSD_PATH: str | None = None
    STORAGE_HDD_PATH: str | None = None
    HDD_BACKUP_MIRROR_DIR: str | None = None
    EDGE_RELEASE_STAGING_DIR: str = "/var/lib/afs-edge/release-staging"
    RELEASE_ED25519_PUBKEY_B64: str | None = None
    BACKUP_RETENTION_DAYS: int = Field(default=200, ge=185, le=3650)
    CORE_SERVER_URL: str = "http://127.0.0.1:8000"
    EDGE_NODE_TOKEN: str = ""
    WORKSTATION_MAC_ADDRESS: str | None = None
    TIMEZONE: str = "Asia/Kolkata"
    TIMEZONE_OFFSET_MIN: int = 330
    SYNC_INTERVAL_SEC: float = Field(default=5.0, ge=0.05, le=3600.0)
    HTTP_TIMEOUT_SEC: float = Field(default=5.0, ge=0.5, le=60.0)
    DELTA_PAGE_LIMIT: int = Field(default=500, ge=1, le=2000)
    ENABLE_BACKGROUND_SYNC_LOOP: bool = False
    START_BACKGROUND_SYNC: bool = False
    LOG_LEVEL: str = "INFO"
    LOG_JSON: bool = True

    ENABLE_LOCAL_QR_READER: bool = True
    QR_SERIAL_DEVICE_PATH: str | None = None
    ENABLE_LOCAL_ADB_BA: bool = False
    ADB_BINARY_PATH: str = "adb"
    ADB_DEVICE_SERIAL: str | None = None
    ADB_TARGET_SERIAL: str | None = None
    ADB_COMMAND_TIMEOUT_SEC: float = Field(default=8.0, ge=1.0, le=30.0)
    ENABLE_LOCAL_ANPR: bool = False
    ANPR_CAMERA_STREAMS: list[str] = Field(default_factory=list)
    ANPR_CAMERA_IDS: list[str] = Field(default_factory=list)
    ANPR_DEDUP_WINDOW_SEC: float = Field(default=3.0, ge=0.0, le=30.0)
    ENABLE_LOCAL_SCANNER: bool = True
    SCANIMAGE_BINARY_PATH: str = "scanimage"
    DEFAULT_SCANNER_DEVICE_ID: str | None = None
    SCANNER_COMMAND_TIMEOUT_SEC: float = Field(default=45.0, ge=5.0, le=180.0)
    ENABLE_LOCAL_PRINTER: bool = True
    LPSTAT_BINARY_PATH: str = "lpstat"
    LP_BINARY_PATH: str = "lp"
    DEFAULT_PRINTER_NAME: str | None = None
    PRINTER_COMMAND_TIMEOUT_SEC: float = Field(default=30.0, ge=3.0, le=120.0)
    ALLOWED_CORS_ORIGINS: list[str] = Field(default_factory=list)

    ACTIVE_KEY_ID: str = "k1"
    MASTER_ENCRYPTION_KEY_B64: str = Field(default_factory=_default_dev_aes_key_b64)
    RETIRED_ENCRYPTION_KEYS: dict[str, str] = Field(default_factory=dict)
    AUTH_TOKEN_SECRET: str = Field(default_factory=_default_dev_hmac_secret, min_length=32)
    OPERATOR_TOKEN_TTL_MIN: int = Field(default=480, ge=5, le=1440)

    @field_validator("WORKSTATION_CODE", "ASSIGNED_GATE_ID")
    @classmethod
    def _normalize_upper_code(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned:
            raise ValueError("workstation_code and assigned_gate_id must not be blank")
        return cleaned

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

    @field_validator("ADB_DEVICE_SERIAL", "ADB_TARGET_SERIAL")
    @classmethod
    def _validate_adb_serial(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not re.fullmatch(r"^[A-Za-z0-9._:-]{3,64}$", cleaned):
            raise ValueError(
                "ADB serial must match ^[A-Za-z0-9._:-]{3,64}$ to prevent command injection"
            )
        return cleaned

    @property
    def resolved_adb_serial(self) -> str | None:
        """Return pinned ADB device serial from ADB_TARGET_SERIAL or ADB_DEVICE_SERIAL."""
        return self.ADB_TARGET_SERIAL or self.ADB_DEVICE_SERIAL

    @property
    def resolved_anpr_cameras(self) -> list[str]:
        """Return deduplicated configured ANPR camera IDs/streams."""
        seen: set[str] = set()
        cameras: list[str] = []
        for raw in [*self.ANPR_CAMERA_IDS, *self.ANPR_CAMERA_STREAMS]:
            cleaned = raw.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                cameras.append(cleaned)
        return cameras


@lru_cache(maxsize=1)
def get_edge_settings() -> EdgeSettings:
    """Return cached runtime settings for the workstation edge agent."""
    return EdgeSettings()

"""Configuration settings loaded from environment or local .env file."""

from functools import lru_cache
from typing import ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for the air-gapped AFS Sulur Core Server."""

    model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_ENV: str = "development"
    APP_VERSION: str = "0.1.0"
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

    @field_validator("TIMEZONE")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown IANA timezone: {value}") from exc
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings instance."""
    return Settings()

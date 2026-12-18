"""SQLAlchemy 2.0 ORM models for Pass Card Builder Studio layouts and station units."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, Float, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base, PortableJSON


class PassCardTemplate(Base):
    """Customizable visual front/back Pass Card layout template for A4 studio printing."""

    __tablename__ = "pass_card_templates"
    __table_args__ = (
        CheckConstraint(
            "card_width_mm >= 30.0 AND card_width_mm <= 210.0",
            name="ck_pass_card_width_mm_bounds",
        ),
        CheckConstraint(
            "card_height_mm >= 20.0 AND card_height_mm <= 297.0",
            name="ck_pass_card_height_mm_bounds",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    template_key: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    target_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    description: Mapped[str | None] = mapped_column(String(280), nullable=True)
    card_width_mm: Mapped[float] = mapped_column(Float, default=85.6, nullable=False)
    card_height_mm: Mapped[float] = mapped_column(Float, default=54.0, nullable=False)
    accent_color: Mapped[str] = mapped_column(String(24), default="#0f172a", nullable=False)
    background_color: Mapped[str] = mapped_column(String(24), default="#ffffff", nullable=False)
    front_bg_b64: Mapped[str | None] = mapped_column(Text, nullable=True)
    back_bg_b64: Mapped[str | None] = mapped_column(Text, nullable=True)
    layout_json: Mapped[dict[str, Any]] = mapped_column(PortableJSON, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True, nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    updated_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )


class StationSponsorTypeEntry(Base):
    """Admin-managed Sponsor Classification catalog backing Dependent/Domestic/Worker passes."""

    __tablename__ = "station_sponsor_type_catalog"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    sponsor_code: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(String(240), nullable=True)
    is_builtin_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True, nullable=False)
    created_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )


class StationUnitEntry(Base):
    """Admin-extensible Station Unit / Squadron / Organization lookup catalog."""

    __tablename__ = "station_unit_catalog"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    unit_code: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    parent_group: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True, nullable=False)
    created_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

"""SQLAlchemy 2.0 ORM models for dynamic form templates, versions, and encrypted attachments."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base, PortableJSON
from shared_contracts.enums import FormTargetScope, StationCategory


class DynamicFormTemplate(Base):
    """Active customizable form template for passes, vehicles, visitors, and operators."""

    __tablename__ = "dynamic_form_templates"
    __table_args__ = (
        CheckConstraint("version_no >= 1", name="ck_dynamic_form_template_version_positive"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    template_key: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    base_target: Mapped[FormTargetScope] = mapped_column(
        Enum(FormTargetScope, native_enum=False, length=48),
        index=True,
        nullable=False,
    )
    is_builtin_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    form_type_label: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(String(280), nullable=True)
    default_station_category: Mapped[StationCategory | None] = mapped_column(
        Enum(StationCategory, native_enum=False, length=32),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True, nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    schema_json: Mapped[dict[str, Any]] = mapped_column(PortableJSON, nullable=False)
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


class DynamicFormTemplateVersion(Base):
    """Append-only version history snapshots for dynamic form templates."""

    __tablename__ = "dynamic_form_template_versions"
    __table_args__ = (
        UniqueConstraint(
            "template_key",
            "version_no",
            name="uq_dynamic_form_template_version",
        ),
        CheckConstraint("version_no >= 1", name="ck_dynamic_form_version_positive"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    template_key: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    form_type_label: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(String(280), nullable=True)
    schema_json: Mapped[dict[str, Any]] = mapped_column(PortableJSON, nullable=False)
    change_summary: Mapped[str] = mapped_column(String(240), nullable=False)
    created_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )


class FormFieldAttachment(Base):
    """AES-256-GCM encrypted file upload or camera capture for dynamic form fields."""

    __tablename__ = "form_field_attachments"
    __table_args__ = (
        CheckConstraint(
            "byte_size >= 1 AND byte_size <= 5242880",
            name="ck_form_attachment_byte_size_bounds",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    target_scope: Mapped[FormTargetScope] = mapped_column(
        Enum(FormTargetScope, native_enum=False, length=48),
        index=True,
        nullable=False,
    )
    entity_id: Mapped[UUID | None] = mapped_column(Uuid, index=True, nullable=True)
    field_key: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    capture_source: Mapped[str] = mapped_column(String(32), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(180), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(80), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    content_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    uploaded_by_service_no: Mapped[str] = mapped_column(String(64), nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

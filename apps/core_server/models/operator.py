"""System operator identity and RBAC credentials ORM model."""

from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Boolean, Date, DateTime, Enum, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base, PortableJSON
from shared_contracts.enums import SystemRole


class SystemOperator(Base):
    """Authorized operator account with Argon2id password hash and optional terminal PIN."""

    __tablename__ = "system_operators"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    service_no: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    rank: Mapped[str] = mapped_column(String(64), nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    role: Mapped[SystemRole] = mapped_column(
        Enum(SystemRole, native_enum=False, length=32),
        nullable=False,
    )
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    can_approve_passes: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    device_pin: Mapped[int | None] = mapped_column(Integer, unique=True, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_device_super_admin: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        nullable=False,
    )
    linked_identity_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identities.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    device_admin_valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    form_template_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    custom_metadata: Mapped[dict[str, Any]] = mapped_column(
        PortableJSON,
        default=dict,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

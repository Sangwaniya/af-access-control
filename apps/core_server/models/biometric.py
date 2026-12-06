"""AES-256-GCM encrypted biometric credential vault SQLAlchemy 2.0 model."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from core_server.models.base import Base
from shared_contracts.enums import BiometricCredentialKind


class BiometricCredential(Base):
    """Encrypted face, photo, or fingerprint credential bound to an IdentityProfile."""

    __tablename__ = "biometric_credentials"
    __table_args__ = (
        UniqueConstraint(
            "identity_id",
            "credential_kind",
            "slot_no",
            name="uq_biometric_identity_kind_slot",
        ),
        CheckConstraint("slot_no >= 0 AND slot_no <= 9", name="ck_biometric_slot_bounds"),
        CheckConstraint(
            "byte_size >= 1 AND byte_size <= 900000",
            name="ck_biometric_byte_size_bounds",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    identity_id: Mapped[UUID] = mapped_column(
        ForeignKey("identities.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    credential_kind: Mapped[BiometricCredentialKind] = mapped_column(
        Enum(BiometricCredentialKind, native_enum=False, length=32),
        nullable=False,
    )
    slot_no: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bio_type_code: Mapped[int] = mapped_column(Integer, nullable=False)
    major_ver: Mapped[int] = mapped_column(Integer, default=37, nullable=False)
    minor_ver: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_duress: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    template_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    captured_by_device_serial: Mapped[str] = mapped_column(String(64), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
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

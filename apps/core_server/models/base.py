"""SQLAlchemy 2.0 DeclarativeBase and cross-dialect JSONB column helper."""

from sqlalchemy import JSON
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase

PortableJSON = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    """Declarative base shared across all afs-sulur SQLAlchemy models."""

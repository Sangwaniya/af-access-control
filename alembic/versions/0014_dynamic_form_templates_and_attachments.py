"""Expand-and-Contract migration for dynamic form templates, versions, and attachments."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0014_dynamic_form_templates_and_attachments"
down_revision: str | tuple[str, ...] | None = "0013_device_mac_onboarding_and_workstation_roles"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def _portable_json() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    """Create dynamic_form_templates, versions, attachments, and additive metadata columns."""
    op.create_table(
        "dynamic_form_templates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("template_key", sa.String(length=64), nullable=False),
        sa.Column("base_target", sa.String(length=48), nullable=False),
        sa.Column("is_builtin_default", sa.Boolean(), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("form_type_label", sa.String(length=64), nullable=False),
        sa.Column("description", sa.String(length=280), nullable=True),
        sa.Column("default_station_category", sa.String(length=32), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("schema_json", _portable_json(), nullable=False),
        sa.Column("updated_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "version_no >= 1",
            name="ck_dynamic_form_template_version_positive",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_dynamic_form_templates"),
        sa.UniqueConstraint("template_key", name="uq_dynamic_form_templates_template_key"),
    )
    op.create_index(
        "ix_dynamic_form_templates_template_key",
        "dynamic_form_templates",
        ["template_key"],
        unique=True,
    )
    op.create_index(
        "ix_dynamic_form_templates_base_target",
        "dynamic_form_templates",
        ["base_target"],
        unique=False,
    )
    op.create_index(
        "ix_dynamic_form_templates_is_active",
        "dynamic_form_templates",
        ["is_active"],
        unique=False,
    )

    op.create_table(
        "dynamic_form_template_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("template_key", sa.String(length=64), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("form_type_label", sa.String(length=64), nullable=False),
        sa.Column("description", sa.String(length=280), nullable=True),
        sa.Column("schema_json", _portable_json(), nullable=False),
        sa.Column("change_summary", sa.String(length=240), nullable=False),
        sa.Column("created_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("version_no >= 1", name="ck_dynamic_form_version_positive"),
        sa.PrimaryKeyConstraint("id", name="pk_dynamic_form_template_versions"),
        sa.UniqueConstraint(
            "template_key",
            "version_no",
            name="uq_dynamic_form_template_version",
        ),
    )
    op.create_index(
        "ix_dynamic_form_template_versions_template_key",
        "dynamic_form_template_versions",
        ["template_key"],
        unique=False,
    )

    op.create_table(
        "form_field_attachments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("target_scope", sa.String(length=48), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=True),
        sa.Column("field_key", sa.String(length=64), nullable=False),
        sa.Column("capture_source", sa.String(length=32), nullable=False),
        sa.Column("original_filename", sa.String(length=180), nullable=False),
        sa.Column("mime_type", sa.String(length=80), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("content_encrypted", sa.Text(), nullable=False),
        sa.Column("uploaded_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "byte_size >= 1 AND byte_size <= 5242880",
            name="ck_form_attachment_byte_size_bounds",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_form_field_attachments"),
    )
    op.create_index(
        "ix_form_field_attachments_target_scope",
        "form_field_attachments",
        ["target_scope"],
        unique=False,
    )
    op.create_index(
        "ix_form_field_attachments_entity_id",
        "form_field_attachments",
        ["entity_id"],
        unique=False,
    )
    op.create_index(
        "ix_form_field_attachments_field_key",
        "form_field_attachments",
        ["field_key"],
        unique=False,
    )

    op.add_column("identities", sa.Column("form_template_key", sa.String(length=64), nullable=True))
    op.add_column("vehicles", sa.Column("form_template_key", sa.String(length=64), nullable=True))
    op.add_column(
        "vehicles",
        sa.Column(
            "custom_metadata",
            _portable_json(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )
    op.add_column(
        "visitor_passes",
        sa.Column("form_template_key", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "visitor_passes",
        sa.Column(
            "custom_metadata",
            _portable_json(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )
    op.add_column(
        "system_operators",
        sa.Column("form_template_key", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "system_operators",
        sa.Column(
            "custom_metadata",
            _portable_json(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )


def downgrade() -> None:
    """Rollback additive form template tables and entity metadata columns."""
    op.drop_column("system_operators", "custom_metadata")
    op.drop_column("system_operators", "form_template_key")
    op.drop_column("visitor_passes", "custom_metadata")
    op.drop_column("visitor_passes", "form_template_key")
    op.drop_column("vehicles", "custom_metadata")
    op.drop_column("vehicles", "form_template_key")
    op.drop_column("identities", "form_template_key")

    op.drop_index("ix_form_field_attachments_field_key", table_name="form_field_attachments")
    op.drop_index("ix_form_field_attachments_entity_id", table_name="form_field_attachments")
    op.drop_index("ix_form_field_attachments_target_scope", table_name="form_field_attachments")
    op.drop_table("form_field_attachments")

    op.drop_index(
        "ix_dynamic_form_template_versions_template_key",
        table_name="dynamic_form_template_versions",
    )
    op.drop_table("dynamic_form_template_versions")

    op.drop_index("ix_dynamic_form_templates_is_active", table_name="dynamic_form_templates")
    op.drop_index("ix_dynamic_form_templates_base_target", table_name="dynamic_form_templates")
    op.drop_index("ix_dynamic_form_templates_template_key", table_name="dynamic_form_templates")
    op.drop_table("dynamic_form_templates")

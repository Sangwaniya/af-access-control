"""Additive migration for station walkthrough features, Living-In tracker, and Pass Card Studio."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0016_walkthrough_features_and_pass_studio"
down_revision: str | tuple[str, ...] | None = "0015_validity_24h_times"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Add new demographic/leave/visitor/operator columns and studio/unit tables."""
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        op.alter_column(
            "identities",
            "residency_type",
            existing_type=sa.String(length=32),
            type_=sa.String(length=64),
            existing_nullable=False,
        )

    for name, col_type in (
        ("father_name", sa.String(length=160)),
        ("gender", sa.String(length=32)),
        ("id_card_number_masked", sa.String(length=64)),
        ("date_of_birth", sa.Date()),
        ("height_cm", sa.Integer()),
        ("eye_color", sa.String(length=64)),
        ("hair_color", sa.String(length=64)),
        ("visible_identification_mark", sa.String(length=255)),
        ("work_type", sa.String(length=128)),
        ("work_place", sa.String(length=160)),
        ("purpose_or_place", sa.String(length=160)),
        ("pv_reference_date", sa.Date()),
        ("leave_ignored_from", sa.DateTime(timezone=True)),
        ("leave_ignored_until", sa.DateTime(timezone=True)),
        ("leave_reason", sa.String(length=255)),
    ):
        op.add_column("identities", sa.Column(name, col_type, nullable=True))

    op.add_column("visitor_passes", sa.Column("visitor_gender", sa.String(length=32), nullable=True))
    op.add_column(
        "visitor_passes",
        sa.Column("permanent_address", sa.String(length=300), nullable=True),
    )
    op.add_column(
        "visitor_passes",
        sa.Column("id_card_number_masked", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "visitor_passes",
        sa.Column("visit_kind", sa.String(length=32), nullable=False, server_default="PERSONAL"),
    )
    op.add_column("visitor_passes", sa.Column("place_of_visit", sa.String(length=160), nullable=True))
    op.add_column("visitor_passes", sa.Column("rc_dl_verified", sa.String(length=128), nullable=True))
    op.add_column(
        "visitor_passes",
        sa.Column("nationality", sa.String(length=64), nullable=False, server_default="INDIAN"),
    )
    op.add_column("visitor_passes", sa.Column("remarks", sa.String(length=255), nullable=True))
    op.add_column(
        "visitor_passes",
        sa.Column("valid_from_time", sa.Time(), nullable=False, server_default="00:00:00"),
    )
    op.add_column(
        "visitor_passes",
        sa.Column("valid_until_time", sa.Time(), nullable=False, server_default="23:59:00"),
    )

    op.add_column(
        "system_operators",
        sa.Column("is_device_super_admin", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "system_operators",
        sa.Column("linked_identity_id", sa.Uuid(), nullable=True),
    )
    op.create_index(
        "ix_system_operators_linked_identity_id",
        "system_operators",
        ["linked_identity_id"],
        unique=False,
    )
    op.add_column(
        "system_operators",
        sa.Column("device_admin_valid_until", sa.Date(), nullable=True),
    )

    op.create_table(
        "pass_card_templates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("template_key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("target_category", sa.String(length=64), nullable=True),
        sa.Column("description", sa.String(length=280), nullable=True),
        sa.Column("card_width_mm", sa.Float(), nullable=False, server_default="85.6"),
        sa.Column("card_height_mm", sa.Float(), nullable=False, server_default="54.0"),
        sa.Column("accent_color", sa.String(length=24), nullable=False, server_default="#0f172a"),
        sa.Column("background_color", sa.String(length=24), nullable=False, server_default="#ffffff"),
        sa.Column("front_bg_b64", sa.Text(), nullable=True),
        sa.Column("back_bg_b64", sa.Text(), nullable=True),
        sa.Column(
            "layout_json",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("version_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("updated_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "card_width_mm >= 30.0 AND card_width_mm <= 210.0",
            name="ck_pass_card_width_mm_bounds",
        ),
        sa.CheckConstraint(
            "card_height_mm >= 20.0 AND card_height_mm <= 297.0",
            name="ck_pass_card_height_mm_bounds",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("template_key"),
    )
    op.create_index("ix_pass_card_templates_template_key", "pass_card_templates", ["template_key"])
    op.create_index("ix_pass_card_templates_is_active", "pass_card_templates", ["is_active"])

    op.create_table(
        "station_unit_catalog",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("unit_code", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("parent_group", sa.String(length=64), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("unit_code"),
    )
    op.create_index("ix_station_unit_catalog_unit_code", "station_unit_catalog", ["unit_code"])
    op.create_index("ix_station_unit_catalog_is_active", "station_unit_catalog", ["is_active"])


def downgrade() -> None:
    """Drop studio/unit tables and additive columns."""
    op.drop_index("ix_station_unit_catalog_is_active", table_name="station_unit_catalog")
    op.drop_index("ix_station_unit_catalog_unit_code", table_name="station_unit_catalog")
    op.drop_table("station_unit_catalog")
    op.drop_index("ix_pass_card_templates_is_active", table_name="pass_card_templates")
    op.drop_index("ix_pass_card_templates_template_key", table_name="pass_card_templates")
    op.drop_table("pass_card_templates")

    op.drop_index("ix_system_operators_linked_identity_id", table_name="system_operators")
    for col in ("device_admin_valid_until", "linked_identity_id", "is_device_super_admin"):
        op.drop_column("system_operators", col)

    for col in (
        "valid_until_time",
        "valid_from_time",
        "remarks",
        "nationality",
        "rc_dl_verified",
        "place_of_visit",
        "visit_kind",
        "id_card_number_masked",
        "permanent_address",
        "visitor_gender",
    ):
        op.drop_column("visitor_passes", col)

    for col in (
        "leave_reason",
        "leave_ignored_until",
        "leave_ignored_from",
        "pv_reference_date",
        "purpose_or_place",
        "work_place",
        "work_type",
        "visible_identification_mark",
        "hair_color",
        "eye_color",
        "height_cm",
        "date_of_birth",
        "id_card_number_masked",
        "gender",
        "father_name",
    ):
        op.drop_column("identities", col)

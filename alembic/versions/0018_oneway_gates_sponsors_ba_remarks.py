"""Add DEDICATED_ENTRY/DEDICATED_EXIT modes and DB sponsor_type catalog."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0018_oneway_gates_sponsors_ba_remarks"
down_revision: str | tuple[str, ...] | None = "0017_visitor_biometrics_and_tarang"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None

_OLD_MODES = (
    "BIDIRECTIONAL_GATE",
    "PASS_GATE_ENROLL_IN",
    "ENROLLMENT_DESK",
    "HANDHELD_ROAMING",
    "DORMANT_STANDBY",
)
_NEW_MODES = (
    "BIDIRECTIONAL_GATE",
    "DEDICATED_ENTRY",
    "DEDICATED_EXIT",
    "PASS_GATE_ENROLL_IN",
    "ENROLLMENT_DESK",
    "HANDHELD_ROAMING",
    "DORMANT_STANDBY",
)
_OLD_SPONSOR_TYPES = (
    "AF_PERSONNEL",
    "ALLIED_DRDO",
    "DSC_MES",
    "SHOPKEEPER",
    "DHABA_OWNER",
    "LABOUR_SUPERVISOR",
    "MESS_ADMIN",
    "PARTNER_ORG",
    "SCHOOL_ADMIN",
)


def upgrade() -> None:
    """Extend device operational modes and relax sponsor_type to a DB catalog."""
    with op.batch_alter_table("devices") as batch_op:
        batch_op.alter_column(
            "operational_mode",
            existing_type=sa.Enum(
                *_OLD_MODES,
                name="deviceoperationalmode",
                native_enum=False,
                length=32,
            ),
            type_=sa.Enum(
                *_NEW_MODES,
                name="deviceoperationalmode",
                native_enum=False,
                length=32,
            ),
            existing_nullable=False,
        )

    with op.batch_alter_table("identity_sponsor_links") as batch_op:
        batch_op.alter_column(
            "sponsor_type",
            existing_type=sa.Enum(
                *_OLD_SPONSOR_TYPES,
                name="sponsortype",
                native_enum=False,
                length=32,
            ),
            type_=sa.String(length=64),
            existing_nullable=False,
        )

    op.create_table(
        "station_sponsor_type_catalog",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sponsor_code", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.String(length=240), nullable=True),
        sa.Column("is_builtin_default", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sponsor_code"),
    )
    op.create_index(
        "ix_station_sponsor_type_catalog_sponsor_code",
        "station_sponsor_type_catalog",
        ["sponsor_code"],
    )
    op.create_index(
        "ix_station_sponsor_type_catalog_is_active",
        "station_sponsor_type_catalog",
        ["is_active"],
    )


def downgrade() -> None:
    """Revert DB sponsor_type catalog and DEDICATED_ENTRY/EXIT operational modes."""
    op.drop_index(
        "ix_station_sponsor_type_catalog_is_active",
        table_name="station_sponsor_type_catalog",
    )
    op.drop_index(
        "ix_station_sponsor_type_catalog_sponsor_code",
        table_name="station_sponsor_type_catalog",
    )
    op.drop_table("station_sponsor_type_catalog")

    op.execute(
        sa.text(
            "UPDATE identity_sponsor_links "
            "SET sponsor_type = 'AF_PERSONNEL' "
            "WHERE sponsor_type NOT IN ("
            "'AF_PERSONNEL','ALLIED_DRDO','DSC_MES','SHOPKEEPER','DHABA_OWNER',"
            "'LABOUR_SUPERVISOR','MESS_ADMIN','PARTNER_ORG','SCHOOL_ADMIN')"
        )
    )
    with op.batch_alter_table("identity_sponsor_links") as batch_op:
        batch_op.alter_column(
            "sponsor_type",
            existing_type=sa.String(length=64),
            type_=sa.Enum(
                *_OLD_SPONSOR_TYPES,
                name="sponsortype",
                native_enum=False,
                length=32,
            ),
            existing_nullable=False,
        )

    op.execute(
        sa.text(
            "UPDATE devices "
            "SET operational_mode = 'BIDIRECTIONAL_GATE' "
            "WHERE operational_mode IN ('DEDICATED_ENTRY', 'DEDICATED_EXIT')"
        )
    )
    with op.batch_alter_table("devices") as batch_op:
        batch_op.alter_column(
            "operational_mode",
            existing_type=sa.Enum(
                *_NEW_MODES,
                name="deviceoperationalmode",
                native_enum=False,
                length=32,
            ),
            type_=sa.Enum(
                *_OLD_MODES,
                name="deviceoperationalmode",
                native_enum=False,
                length=32,
            ),
            existing_nullable=False,
        )

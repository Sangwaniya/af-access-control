"""Add identity hierarchy, dual-ID allocator, sponsors, gate permissions, and school links.

Revision ID: 0002_identities_hierarchy_and_permissions
Revises: 0001_vault_devices_logs_audit
Create Date: 2026-12-06 12:30:00+05:30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0002_identities_hierarchy_and_permissions"
down_revision: str | None = "0001_vault_devices_logs_audit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _portable_json() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _enum_str(values: tuple[str, ...], name: str, length: int = 32) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, length=length)


def upgrade() -> None:
    """Create additive T-04 identity, sponsor, gate permission, and school tables."""
    pin_allocator_table = op.create_table(
        "device_pin_allocator",
        sa.Column("singleton_id", sa.Integer(), nullable=False),
        sa.Column("last_allocated_pin", sa.Integer(), nullable=False),
        sa.CheckConstraint("singleton_id = 1", name="ck_device_pin_allocator_singleton"),
        sa.CheckConstraint(
            "last_allocated_pin >= 100000 AND last_allocated_pin <= 2147483647",
            name="ck_device_pin_allocator_bounds",
        ),
        sa.PrimaryKeyConstraint("singleton_id"),
    )
    op.bulk_insert(
        pin_allocator_table,
        [{"singleton_id": 1, "last_allocated_pin": 100000}],
    )

    op.create_table(
        "identities",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("device_pin", sa.Integer(), nullable=True),
        sa.Column("display_pass_code", sa.String(length=96), nullable=False),
        sa.Column(
            "enrollment_module",
            _enum_str(
                (
                    "MASTER_PERSONNEL",
                    "DEPENDENT_FAMILY",
                    "DOMESTIC_AND_GUEST",
                    "CONTRACTOR_INSTITUTIONAL",
                    "SCHOOL_AND_VETERAN",
                ),
                "enrollmentmodule",
            ),
            nullable=False,
        ),
        sa.Column(
            "category",
            _enum_str(
                (
                    "IAF_SERVING",
                    "DEFENCE_CIVILIAN",
                    "ALLIED_FORCE_DRDO",
                    "DSC_PERSONNEL",
                    "FAMILY_DEPENDENT",
                    "DOMESTIC_SERVANT",
                    "QUARTER_GUEST",
                    "MES_WORKER",
                    "PARTNER_AGENCY",
                    "COMMERCIAL_SHOP_MESS",
                    "SCHOOL_GUARDIAN_STUDENT",
                    "EX_SERVICEMAN",
                ),
                "stationcategory",
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            _enum_str(
                (
                    "ACTIVE",
                    "PENDING_APPROVAL",
                    "SUSPENDED",
                    "POSTED_OUT",
                    "EXPIRED",
                    "SOFT_DELETED",
                ),
                "identitystatus",
            ),
            nullable=False,
        ),
        sa.Column("service_or_emp_no", sa.String(length=64), nullable=True),
        sa.Column("rank_or_title", sa.String(length=64), nullable=True),
        sa.Column("full_name", sa.String(length=160), nullable=False),
        sa.Column("unit_or_org", sa.String(length=128), nullable=True),
        sa.Column("trade_or_branch", sa.String(length=128), nullable=True),
        sa.Column(
            "residency_type",
            _enum_str(
                ("INSIDE_QUARTER", "OUTSIDE_CIVIL", "INSTITUTIONAL_ENCLAVE"),
                "residencytype",
            ),
            nullable=False,
        ),
        sa.Column("quarter_or_address", sa.String(length=255), nullable=True),
        sa.Column("phone", sa.String(length=32), nullable=True),
        sa.Column("rfid_card_no", sa.String(length=64), nullable=True),
        sa.Column("is_govt_employee", sa.Boolean(), nullable=False),
        sa.Column(
            "pv_status",
            _enum_str(
                ("NOT_REQUIRED", "VERIFIED", "PROVISIONAL_ONLINE", "EXPIRED"),
                "policeverificationstatus",
            ),
            nullable=False,
        ),
        sa.Column("pv_reference_no", sa.String(length=64), nullable=True),
        sa.Column("pv_valid_until", sa.Date(), nullable=True),
        sa.Column("gov_id_verified_offline", sa.Boolean(), nullable=False),
        sa.Column("gov_id_type", sa.String(length=64), nullable=True),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_until", sa.Date(), nullable=False),
        sa.Column(
            "presence_state",
            _enum_str(("INSIDE", "OUTSIDE"), "presencestate", length=16),
            nullable=False,
        ),
        sa.Column("last_accepted_punch_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_gate_id", sa.String(length=64), nullable=True),
        sa.Column("last_device_serial", sa.String(length=64), nullable=True),
        sa.Column("created_approver_stamp", _portable_json(), nullable=False),
        sa.Column("last_renewal_approver_stamp", _portable_json(), nullable=True),
        sa.Column("enrolled_at_device_serial", sa.String(length=64), nullable=False),
        sa.Column("enrolled_at_device_name", sa.String(length=160), nullable=False),
        sa.Column("custom_metadata", _portable_json(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("valid_until >= valid_from", name="ck_identities_valid_date_order"),
        sa.CheckConstraint(
            "device_pin IS NULL OR (device_pin >= 100001 AND device_pin <= 2147483647)",
            name="ck_identities_device_pin_bounds",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_pin"),
        sa.UniqueConstraint("display_pass_code"),
    )
    op.create_index("ix_identities_category", "identities", ["category"])
    op.create_index("ix_identities_device_pin", "identities", ["device_pin"])
    op.create_index("ix_identities_display_pass_code", "identities", ["display_pass_code"])
    op.create_index("ix_identities_full_name", "identities", ["full_name"])
    op.create_index("ix_identities_presence_state", "identities", ["presence_state"])
    op.create_index("ix_identities_rfid_card_no", "identities", ["rfid_card_no"])
    op.create_index("ix_identities_service_or_emp_no", "identities", ["service_or_emp_no"])
    op.create_index("ix_identities_status", "identities", ["status"])
    op.create_index("ix_identities_unit_or_org", "identities", ["unit_or_org"])
    op.create_index("ix_identities_valid_until", "identities", ["valid_until"])

    op.create_table(
        "identity_sponsor_links",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("child_identity_id", sa.Uuid(), nullable=False),
        sa.Column("sponsor_identity_id", sa.Uuid(), nullable=False),
        sa.Column(
            "sponsor_type",
            _enum_str(
                (
                    "AF_PERSONNEL",
                    "ALLIED_DRDO",
                    "DSC_MES",
                    "SHOPKEEPER",
                    "DHABA_OWNER",
                    "LABOUR_SUPERVISOR",
                    "MESS_ADMIN",
                    "PARTNER_ORG",
                    "SCHOOL_ADMIN",
                ),
                "sponsortype",
            ),
            nullable=False,
        ),
        sa.Column("relationship_label", sa.String(length=64), nullable=False),
        sa.Column("quarter_no", sa.String(length=64), nullable=True),
        sa.Column("is_primary_sponsor", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("linked_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "child_identity_id <> sponsor_identity_id",
            name="ck_identity_sponsor_no_self_link",
        ),
        sa.ForeignKeyConstraint(["child_identity_id"], ["identities.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["sponsor_identity_id"], ["identities.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("child_identity_id", "sponsor_identity_id", name="uq_identity_sponsor_pair"),
    )
    op.create_index(
        "ix_identity_sponsor_links_child_identity_id",
        "identity_sponsor_links",
        ["child_identity_id"],
    )
    op.create_index(
        "ix_identity_sponsor_links_sponsor_identity_id",
        "identity_sponsor_links",
        ["sponsor_identity_id"],
    )

    op.create_table(
        "identity_gate_permissions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("identity_id", sa.Uuid(), nullable=False),
        sa.Column("gate_id", sa.String(length=64), nullable=False),
        sa.Column("window_code", sa.String(length=64), nullable=True),
        sa.Column("is_allowed", sa.Boolean(), nullable=False),
        sa.Column("updated_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["identity_id"], ["identities.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["window_code"],
            ["gate_access_windows.window_code"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("identity_id", "gate_id", name="uq_identity_gate_perm_pair"),
    )
    op.create_index(
        "ix_identity_gate_permissions_gate_id",
        "identity_gate_permissions",
        ["gate_id"],
    )
    op.create_index(
        "ix_identity_gate_permissions_identity_id",
        "identity_gate_permissions",
        ["identity_id"],
    )

    op.create_table(
        "school_student_guardian_links",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("student_identity_id", sa.Uuid(), nullable=False),
        sa.Column("guardian_identity_id", sa.Uuid(), nullable=False),
        sa.Column("school_name", sa.String(length=64), nullable=False),
        sa.Column("student_class_section", sa.String(length=64), nullable=False),
        sa.Column("relation_to_student", sa.String(length=32), nullable=False),
        sa.Column("student_biometric_verification_enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["guardian_identity_id"], ["identities.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["student_identity_id"], ["identities.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "student_identity_id",
            "guardian_identity_id",
            name="uq_school_student_guardian_pair",
        ),
    )
    op.create_index(
        "ix_school_student_guardian_links_guardian_identity_id",
        "school_student_guardian_links",
        ["guardian_identity_id"],
    )
    op.create_index(
        "ix_school_student_guardian_links_student_identity_id",
        "school_student_guardian_links",
        ["student_identity_id"],
    )


def downgrade() -> None:
    """Drop T-04 tables in reverse dependency order."""
    op.drop_index(
        "ix_school_student_guardian_links_student_identity_id",
        table_name="school_student_guardian_links",
    )
    op.drop_index(
        "ix_school_student_guardian_links_guardian_identity_id",
        table_name="school_student_guardian_links",
    )
    op.drop_table("school_student_guardian_links")

    op.drop_index(
        "ix_identity_gate_permissions_identity_id",
        table_name="identity_gate_permissions",
    )
    op.drop_index(
        "ix_identity_gate_permissions_gate_id",
        table_name="identity_gate_permissions",
    )
    op.drop_table("identity_gate_permissions")

    op.drop_index(
        "ix_identity_sponsor_links_sponsor_identity_id",
        table_name="identity_sponsor_links",
    )
    op.drop_index(
        "ix_identity_sponsor_links_child_identity_id",
        table_name="identity_sponsor_links",
    )
    op.drop_table("identity_sponsor_links")

    op.drop_index("ix_identities_valid_until", table_name="identities")
    op.drop_index("ix_identities_unit_or_org", table_name="identities")
    op.drop_index("ix_identities_status", table_name="identities")
    op.drop_index("ix_identities_service_or_emp_no", table_name="identities")
    op.drop_index("ix_identities_rfid_card_no", table_name="identities")
    op.drop_index("ix_identities_presence_state", table_name="identities")
    op.drop_index("ix_identities_full_name", table_name="identities")
    op.drop_index("ix_identities_display_pass_code", table_name="identities")
    op.drop_index("ix_identities_device_pin", table_name="identities")
    op.drop_index("ix_identities_category", table_name="identities")
    op.drop_table("identities")

    op.drop_table("device_pin_allocator")

"""Add biometric_credentials, rfid_cards_inventory, visitor_passes, and breathalyzer_checks.

Revision ID: 0004_biometrics_visitors_rfid_ba
Revises: 0003_lifecycle_reasons_and_qr_version
Create Date: 2026-12-06 13:45:00+05:30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0004_biometrics_visitors_rfid_ba"
down_revision: str | None = "0003_lifecycle_reasons_and_qr_version"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _portable_json() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _enum_str(values: tuple[str, ...], name: str, length: int = 32) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, length=length)


def upgrade() -> None:
    """Create additive T-06 biometric vault, 001-200 RFID pool, visitor, and BA tables."""
    op.create_table(
        "biometric_credentials",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("identity_id", sa.Uuid(), nullable=False),
        sa.Column(
            "credential_kind",
            _enum_str(
                (
                    "VISIBLE_FACE_BIODATA",
                    "VISIBLE_FACE_BIOPHOTO",
                    "FINGERPRINT_TMP",
                    "USER_REFERENCE_PIC",
                ),
                "biometriccredentialkind",
            ),
            nullable=False,
        ),
        sa.Column("slot_no", sa.Integer(), nullable=False),
        sa.Column("bio_type_code", sa.Integer(), nullable=False),
        sa.Column("major_ver", sa.Integer(), nullable=False),
        sa.Column("minor_ver", sa.Integer(), nullable=False),
        sa.Column("is_duress", sa.Boolean(), nullable=False),
        sa.Column("template_encrypted", sa.Text(), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("captured_by_device_serial", sa.String(length=64), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("slot_no >= 0 AND slot_no <= 9", name="ck_biometric_slot_bounds"),
        sa.CheckConstraint(
            "byte_size >= 1 AND byte_size <= 900000",
            name="ck_biometric_byte_size_bounds",
        ),
        sa.ForeignKeyConstraint(["identity_id"], ["identities.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "identity_id",
            "credential_kind",
            "slot_no",
            name="uq_biometric_identity_kind_slot",
        ),
    )
    op.create_index(
        "ix_biometric_credentials_identity_id",
        "biometric_credentials",
        ["identity_id"],
    )

    op.create_table(
        "rfid_cards_inventory",
        sa.Column("card_number", sa.Integer(), nullable=False),
        sa.Column("card_label", sa.String(length=32), nullable=False),
        sa.Column("hardware_rfid_uid", sa.String(length=64), nullable=False),
        sa.Column(
            "color_batch",
            _enum_str(
                ("PINK_DOMESTIC", "AMBER_SCHOOL", "RED_TECHNICAL", "BLUE_SPECIAL"),
                "rfidcardcolorbatch",
            ),
            nullable=False,
        ),
        sa.Column(
            "allowed_zone",
            _enum_str(
                ("DOMESTIC_GREEN", "SCHOOL_AMBER", "TECHNICAL_RED"),
                "securityzone",
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            _enum_str(
                ("AVAILABLE", "ISSUED", "LOST_BLACKLISTED", "DAMAGED_RETIRED"),
                "rfidcardstatus",
            ),
            nullable=False,
        ),
        sa.Column("current_visitor_pass_id", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "card_number >= 1 AND card_number <= 200",
            name="ck_rfid_card_number_bounds",
        ),
        sa.PrimaryKeyConstraint("card_number"),
        sa.UniqueConstraint("card_label"),
        sa.UniqueConstraint("hardware_rfid_uid"),
    )
    op.create_index(
        "ix_rfid_cards_inventory_current_visitor_pass_id",
        "rfid_cards_inventory",
        ["current_visitor_pass_id"],
    )
    op.create_index("ix_rfid_cards_inventory_status", "rfid_cards_inventory", ["status"])

    op.create_table(
        "visitor_passes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("pass_number", sa.String(length=48), nullable=False),
        sa.Column("visitor_full_name", sa.String(length=160), nullable=False),
        sa.Column("visitor_phone", sa.String(length=32), nullable=True),
        sa.Column("locality_summary", sa.String(length=255), nullable=True),
        sa.Column("id_verification_source", sa.String(length=32), nullable=False),
        sa.Column("id_redaction_status", sa.String(length=32), nullable=False),
        sa.Column("visitor_photo_encrypted", sa.Text(), nullable=True),
        sa.Column(
            "assigned_zone",
            _enum_str(
                ("DOMESTIC_GREEN", "SCHOOL_AMBER", "TECHNICAL_RED"),
                "securityzone",
            ),
            nullable=False,
        ),
        sa.Column("granular_subzones", _portable_json(), nullable=False),
        sa.Column("host_identity_id", sa.Uuid(), nullable=False),
        sa.Column("host_quarter_or_unit", sa.String(length=128), nullable=False),
        sa.Column("escort_identity_id", sa.Uuid(), nullable=True),
        sa.Column("rfid_card_number", sa.Integer(), nullable=True),
        sa.Column("purpose_of_visit", sa.String(length=240), nullable=False),
        sa.Column("checked_in_gate_id", sa.String(length=64), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("checked_out_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("checked_out_gate_id", sa.String(length=64), nullable=True),
        sa.Column(
            "status",
            _enum_str(
                ("CHECKED_IN_ACTIVE", "CHECKED_OUT_CLOSED", "OVERSTAY_ALERT", "REVOKED"),
                "visitorpassstatus",
            ),
            nullable=False,
        ),
        sa.Column("created_approver_stamp", _portable_json(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("valid_until > valid_from", name="ck_visitor_passes_valid_window"),
        sa.ForeignKeyConstraint(["escort_identity_id"], ["identities.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["host_identity_id"], ["identities.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["rfid_card_number"],
            ["rfid_cards_inventory.card_number"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("pass_number"),
    )
    op.create_index("ix_visitor_passes_assigned_zone", "visitor_passes", ["assigned_zone"])
    op.create_index("ix_visitor_passes_escort_identity_id", "visitor_passes", ["escort_identity_id"])
    op.create_index("ix_visitor_passes_host_identity_id", "visitor_passes", ["host_identity_id"])
    op.create_index("ix_visitor_passes_pass_number", "visitor_passes", ["pass_number"])
    op.create_index("ix_visitor_passes_rfid_card_number", "visitor_passes", ["rfid_card_number"])
    op.create_index("ix_visitor_passes_status", "visitor_passes", ["status"])
    op.create_index("ix_visitor_passes_valid_until", "visitor_passes", ["valid_until"])
    op.create_index("ix_visitor_passes_visitor_full_name", "visitor_passes", ["visitor_full_name"])

    op.create_table(
        "breathalyzer_checks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("gate_id", sa.String(length=64), nullable=False),
        sa.Column("device_serial", sa.String(length=64), nullable=True),
        sa.Column("analyzer_serial_no", sa.String(length=64), nullable=False),
        sa.Column("subject_identity_id", sa.Uuid(), nullable=True),
        sa.Column("subject_visitor_pass_id", sa.Uuid(), nullable=True),
        sa.Column("bac_mg_per_100ml", sa.Float(), nullable=False),
        sa.Column(
            "result",
            _enum_str(
                ("PASS_ZERO_BAC", "FAIL_POSITIVE_BAC", "REFUSED_TEST"),
                "breathalyzerresult",
            ),
            nullable=False,
        ),
        sa.Column("auto_suspended_access", sa.Boolean(), nullable=False),
        sa.Column("conducted_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("notes", sa.String(length=240), nullable=True),
        sa.CheckConstraint(
            "bac_mg_per_100ml >= 0.0 AND bac_mg_per_100ml <= 500.0",
            name="ck_breathalyzer_bac_bounds",
        ),
        sa.ForeignKeyConstraint(["subject_identity_id"], ["identities.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["subject_visitor_pass_id"],
            ["visitor_passes.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_breathalyzer_checks_checked_at", "breathalyzer_checks", ["checked_at"])
    op.create_index("ix_breathalyzer_checks_gate_id", "breathalyzer_checks", ["gate_id"])
    op.create_index(
        "ix_breathalyzer_checks_subject_identity_id",
        "breathalyzer_checks",
        ["subject_identity_id"],
    )
    op.create_index(
        "ix_breathalyzer_checks_subject_visitor_pass_id",
        "breathalyzer_checks",
        ["subject_visitor_pass_id"],
    )


def downgrade() -> None:
    """Drop T-06 tables in reverse dependency order."""
    op.drop_index(
        "ix_breathalyzer_checks_subject_visitor_pass_id",
        table_name="breathalyzer_checks",
    )
    op.drop_index("ix_breathalyzer_checks_subject_identity_id", table_name="breathalyzer_checks")
    op.drop_index("ix_breathalyzer_checks_gate_id", table_name="breathalyzer_checks")
    op.drop_index("ix_breathalyzer_checks_checked_at", table_name="breathalyzer_checks")
    op.drop_table("breathalyzer_checks")

    op.drop_index("ix_visitor_passes_visitor_full_name", table_name="visitor_passes")
    op.drop_index("ix_visitor_passes_valid_until", table_name="visitor_passes")
    op.drop_index("ix_visitor_passes_status", table_name="visitor_passes")
    op.drop_index("ix_visitor_passes_rfid_card_number", table_name="visitor_passes")
    op.drop_index("ix_visitor_passes_pass_number", table_name="visitor_passes")
    op.drop_index("ix_visitor_passes_host_identity_id", table_name="visitor_passes")
    op.drop_index("ix_visitor_passes_escort_identity_id", table_name="visitor_passes")
    op.drop_index("ix_visitor_passes_assigned_zone", table_name="visitor_passes")
    op.drop_table("visitor_passes")

    op.drop_index("ix_rfid_cards_inventory_status", table_name="rfid_cards_inventory")
    op.drop_index(
        "ix_rfid_cards_inventory_current_visitor_pass_id",
        table_name="rfid_cards_inventory",
    )
    op.drop_table("rfid_cards_inventory")

    op.drop_index("ix_biometric_credentials_identity_id", table_name="biometric_credentials")
    op.drop_table("biometric_credentials")

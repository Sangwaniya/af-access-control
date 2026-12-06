"""Add vehicles and vehicle_gate_logs tables for Stage 1 vehicle intelligence.

Revision ID: 0005_vehicles_documents_and_anpr_logs
Revises: 0004_biometrics_visitors_rfid_ba
Create Date: 2026-12-06 15:00:00+05:30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0005_vehicles_documents_and_anpr_logs"
down_revision: str | None = "0004_biometrics_visitors_rfid_ba"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _portable_json() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _enum_str(values: tuple[str, ...], name: str, length: int = 32) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, length=length)


def upgrade() -> None:
    """Create additive T-07 vehicles and vehicle_gate_logs tables."""
    op.create_table(
        "vehicles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("vehicle_pass_code", sa.String(length=112), nullable=False),
        sa.Column("plate_number_normalized", sa.String(length=32), nullable=False),
        sa.Column(
            "plate_format",
            _enum_str(
                (
                    "CIVILIAN_HSRP",
                    "BHARAT_SERIES",
                    "MILITARY_BROAD_ARROW",
                    "SPECIAL_INSTITUTIONAL",
                ),
                "plateformat",
            ),
            nullable=False,
        ),
        sa.Column("owner_identity_id", sa.Uuid(), nullable=False),
        sa.Column(
            "vehicle_category",
            _enum_str(
                (
                    "TWO_WHEELER",
                    "FOUR_WHEELER",
                    "HEAVY_COMMERCIAL",
                    "SCHOOL_BUS",
                    "MILITARY_SERVICE_VEHICLE",
                    "EMERGENCY_CONVOY",
                ),
                "vehiclecategory",
            ),
            nullable=False,
        ),
        sa.Column("make_model", sa.String(length=128), nullable=False),
        sa.Column("color", sa.String(length=48), nullable=False),
        sa.Column("station_permit_no", sa.String(length=64), nullable=True),
        sa.Column("rfid_tag_uid", sa.String(length=64), nullable=True),
        sa.Column("rc_number", sa.String(length=64), nullable=True),
        sa.Column("rc_expiry", sa.Date(), nullable=True),
        sa.Column("dl_number", sa.String(length=64), nullable=True),
        sa.Column("dl_holder_name", sa.String(length=160), nullable=True),
        sa.Column("dl_expiry", sa.Date(), nullable=True),
        sa.Column("insurance_policy_no", sa.String(length=64), nullable=True),
        sa.Column("insurance_provider", sa.String(length=128), nullable=True),
        sa.Column("insurance_expiry", sa.Date(), nullable=True),
        sa.Column("puc_number", sa.String(length=64), nullable=True),
        sa.Column("puc_expiry", sa.Date(), nullable=True),
        sa.Column("exempt_documents", _portable_json(), nullable=False),
        sa.Column("permit_valid_from", sa.Date(), nullable=False),
        sa.Column("permit_valid_until", sa.Date(), nullable=False),
        sa.Column(
            "status",
            _enum_str(
                ("ACTIVE", "SUSPENDED", "EXPIRED", "BLACKLISTED"),
                "vehiclestatus",
            ),
            nullable=False,
        ),
        sa.Column("status_reason", sa.String(length=160), nullable=True),
        sa.Column("is_blacklisted", sa.Boolean(), nullable=False),
        sa.Column("blacklist_reason", sa.String(length=240), nullable=True),
        sa.Column(
            "presence_state",
            _enum_str(("INSIDE", "OUTSIDE"), "presencestate", length=16),
            nullable=False,
        ),
        sa.Column("last_accepted_scan_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_gate_id", sa.String(length=64), nullable=True),
        sa.Column("created_approver_stamp", _portable_json(), nullable=False),
        sa.Column("last_renewal_approver_stamp", _portable_json(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "permit_valid_until >= permit_valid_from",
            name="ck_vehicles_permit_date_order",
        ),
        sa.ForeignKeyConstraint(["owner_identity_id"], ["identities.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("plate_number_normalized"),
        sa.UniqueConstraint("rfid_tag_uid"),
        sa.UniqueConstraint("station_permit_no"),
        sa.UniqueConstraint("vehicle_pass_code"),
    )
    op.create_index("ix_vehicles_owner_identity_id", "vehicles", ["owner_identity_id"])
    op.create_index("ix_vehicles_permit_valid_until", "vehicles", ["permit_valid_until"])
    op.create_index(
        "ix_vehicles_plate_number_normalized",
        "vehicles",
        ["plate_number_normalized"],
    )
    op.create_index("ix_vehicles_presence_state", "vehicles", ["presence_state"])
    op.create_index("ix_vehicles_status", "vehicles", ["status"])
    op.create_index("ix_vehicles_vehicle_pass_code", "vehicles", ["vehicle_pass_code"])

    op.create_table(
        "vehicle_gate_logs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("scanned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("gate_id", sa.String(length=64), nullable=False),
        sa.Column(
            "lane_type",
            _enum_str(
                (
                    "PEDESTRIAN",
                    "TWO_WHEELER",
                    "FOUR_WHEELER",
                    "HEAVY_VEHICLE",
                    "PASS_COUNTER",
                    "QRT_MOBILE",
                ),
                "lanetype",
            ),
            nullable=False,
        ),
        sa.Column("camera_id", sa.String(length=64), nullable=True),
        sa.Column("source_mode", sa.String(length=32), nullable=False),
        sa.Column("plate_number_normalized", sa.String(length=32), nullable=False),
        sa.Column("raw_ocr_text", sa.String(length=64), nullable=False),
        sa.Column("ocr_confidence", sa.Float(), nullable=False),
        sa.Column("vehicle_id", sa.Uuid(), nullable=True),
        sa.Column("owner_identity_id", sa.Uuid(), nullable=True),
        sa.Column(
            "alert_tier",
            _enum_str(("GREEN", "YELLOW", "RED"), "compliancealerttier", length=16),
            nullable=False,
        ),
        sa.Column("primary_reason", sa.String(length=160), nullable=False),
        sa.Column(
            "movement_decision",
            _enum_str(
                (
                    "ACCEPTED_IN",
                    "ACCEPTED_OUT",
                    "DUPLICATE_IGNORED",
                    "DENIED_TIME_WINDOW",
                    "DENIED_GATE_UNAUTHORIZED",
                    "DENIED_EXPIRED",
                    "DENIED_SUSPENDED",
                    "APPROVER_BIOMETRIC_STAMP",
                ),
                "punchdecision",
            ),
            nullable=False,
        ),
        sa.Column(
            "resulting_presence",
            _enum_str(("INSIDE", "OUTSIDE"), "presencestate", length=16),
            nullable=True,
        ),
        sa.Column("led_banner_snapshot", _portable_json(), nullable=False),
        sa.CheckConstraint(
            "ocr_confidence >= 0.0 AND ocr_confidence <= 1.0",
            name="ck_vehicle_gate_logs_confidence_bounds",
        ),
        sa.ForeignKeyConstraint(["owner_identity_id"], ["identities.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["vehicle_id"], ["vehicles.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_vehicle_gate_logs_alert_tier", "vehicle_gate_logs", ["alert_tier"])
    op.create_index("ix_vehicle_gate_logs_gate_id", "vehicle_gate_logs", ["gate_id"])
    op.create_index(
        "ix_vehicle_gate_logs_owner_identity_id",
        "vehicle_gate_logs",
        ["owner_identity_id"],
    )
    op.create_index(
        "ix_vehicle_gate_logs_plate_number_normalized",
        "vehicle_gate_logs",
        ["plate_number_normalized"],
    )
    op.create_index("ix_vehicle_gate_logs_scanned_at", "vehicle_gate_logs", ["scanned_at"])
    op.create_index("ix_vehicle_gate_logs_vehicle_id", "vehicle_gate_logs", ["vehicle_id"])


def downgrade() -> None:
    """Drop T-07 vehicle_gate_logs and vehicles tables in reverse dependency order."""
    op.drop_index("ix_vehicle_gate_logs_vehicle_id", table_name="vehicle_gate_logs")
    op.drop_index("ix_vehicle_gate_logs_scanned_at", table_name="vehicle_gate_logs")
    op.drop_index("ix_vehicle_gate_logs_plate_number_normalized", table_name="vehicle_gate_logs")
    op.drop_index("ix_vehicle_gate_logs_owner_identity_id", table_name="vehicle_gate_logs")
    op.drop_index("ix_vehicle_gate_logs_gate_id", table_name="vehicle_gate_logs")
    op.drop_index("ix_vehicle_gate_logs_alert_tier", table_name="vehicle_gate_logs")
    op.drop_table("vehicle_gate_logs")

    op.drop_index("ix_vehicles_vehicle_pass_code", table_name="vehicles")
    op.drop_index("ix_vehicles_status", table_name="vehicles")
    op.drop_index("ix_vehicles_presence_state", table_name="vehicles")
    op.drop_index("ix_vehicles_plate_number_normalized", table_name="vehicles")
    op.drop_index("ix_vehicles_permit_valid_until", table_name="vehicles")
    op.drop_index("ix_vehicles_owner_identity_id", table_name="vehicles")
    op.drop_table("vehicles")

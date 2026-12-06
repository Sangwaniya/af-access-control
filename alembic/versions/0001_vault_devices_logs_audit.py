"""Create vault-backed operators, devices, windows, partitioned logs, and audit ledger.

Revision ID: 0001_vault_devices_logs_audit
Revises:
Create Date: 2026-12-05 22:45:00+05:30
"""

from collections.abc import Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from core_server.models.transaction import build_monthly_partition_ddl

revision: str = "0001_vault_devices_logs_audit"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _portable_json() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _enum_str(values: tuple[str, ...], name: str, length: int = 32) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, length=length)


def upgrade() -> None:
    """Create initial T-02 tables, PostgreSQL 16 monthly partitions, and audit triggers."""
    op.create_table(
        "system_operators",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("service_no", sa.String(length=64), nullable=False),
        sa.Column("rank", sa.String(length=64), nullable=False),
        sa.Column("full_name", sa.String(length=160), nullable=False),
        sa.Column(
            "role",
            _enum_str(
                (
                    "MASTER_ADMIN",
                    "PASS_AUTHORIZER",
                    "DATA_FEEDER",
                    "GATE_SENTRY",
                    "COMMAND_VIEWER",
                ),
                "systemrole",
            ),
            nullable=False,
        ),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("can_approve_passes", sa.Boolean(), nullable=False),
        sa.Column("device_pin", sa.Integer(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_pin"),
        sa.UniqueConstraint("service_no"),
    )
    op.create_index("ix_system_operators_service_no", "system_operators", ["service_no"])

    op.create_table(
        "devices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("serial_number", sa.String(length=64), nullable=False),
        sa.Column("mac_address", sa.String(length=17), nullable=True),
        sa.Column("display_name", sa.String(length=160), nullable=False),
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
        sa.Column(
            "operational_mode",
            _enum_str(
                (
                    "BIDIRECTIONAL_GATE",
                    "PASS_GATE_ENROLL_IN",
                    "ENROLLMENT_DESK",
                    "HANDHELD_ROAMING",
                    "DORMANT_STANDBY",
                ),
                "deviceoperationalmode",
            ),
            nullable=False,
        ),
        sa.Column(
            "dock_state",
            _enum_str(
                ("OUTDOOR_MOUNTED", "GUMTI_DOCKED_SYNC", "OFFLINE_ROAMING"),
                "devicedockstate",
            ),
            nullable=False,
        ),
        sa.Column("duplicate_cooldown_sec", sa.Integer(), nullable=False),
        sa.Column("last_known_ip", sa.String(length=45), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attlog_stamp", sa.String(length=64), nullable=False),
        sa.Column("operlog_stamp", sa.String(length=64), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("mac_address"),
        sa.UniqueConstraint("serial_number"),
    )
    op.create_index("ix_devices_gate_id", "devices", ["gate_id"])
    op.create_index("ix_devices_serial_number", "devices", ["serial_number"])

    op.create_table(
        "gate_access_windows",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("window_code", sa.String(length=64), nullable=False),
        sa.Column("adms_timezone_id", sa.Integer(), nullable=False),
        sa.Column("display_name", sa.String(length=160), nullable=False),
        sa.Column("start_time_ist", sa.Time(), nullable=False),
        sa.Column("end_time_ist", sa.Time(), nullable=False),
        sa.Column("allowed_weekdays", _portable_json(), nullable=False),
        sa.Column("allowed_gate_ids", _portable_json(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("updated_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "adms_timezone_id >= 1 AND adms_timezone_id <= 50",
            name="ck_gate_access_windows_tz_id_range",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("adms_timezone_id"),
        sa.UniqueConstraint("window_code"),
    )

    op.create_table(
        "gate_transactions",
        sa.Column("event_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_uid", sa.String(length=64), nullable=False),
        sa.Column("device_serial", sa.String(length=64), nullable=False),
        sa.Column("device_display_name", sa.String(length=160), nullable=False),
        sa.Column("gate_id", sa.String(length=64), nullable=False),
        sa.Column("device_pin", sa.Integer(), nullable=False),
        sa.Column("identity_id", sa.Uuid(), nullable=True),
        sa.Column("service_no_snapshot", sa.String(length=64), nullable=True),
        sa.Column("full_name_snapshot", sa.String(length=160), nullable=True),
        sa.Column("category_snapshot", sa.String(length=32), nullable=True),
        sa.Column(
            "verify_method",
            _enum_str(
                ("FACE", "FINGERPRINT", "RFID_CARD", "SENTRY_OVERRIDE_BIO"),
                "verificationmethod",
            ),
            nullable=False,
        ),
        sa.Column(
            "decision",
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
        sa.Column("approver_lineage_snapshot", _portable_json(), nullable=True),
        sa.Column("raw_payload_encrypted", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("event_time", "id"),
        sa.UniqueConstraint("event_time", "event_uid", name="uq_gate_transactions_time_uid"),
        postgresql_partition_by="RANGE (event_time)",
    )
    op.create_index("ix_gate_transactions_device_serial", "gate_transactions", ["device_serial"])
    op.create_index("ix_gate_transactions_event_uid", "gate_transactions", ["event_uid"])
    op.create_index("ix_gate_transactions_gate_id", "gate_transactions", ["gate_id"])
    op.create_index("ix_gate_transactions_identity_id", "gate_transactions", ["identity_id"])

    op.create_table(
        "forensic_audit_ledger",
        sa.Column("seq_no", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("audit_id", sa.Uuid(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("actor_service_no", sa.String(length=64), nullable=False),
        sa.Column("actor_role", sa.String(length=32), nullable=False),
        sa.Column("approver_stamp_json", _portable_json(), nullable=True),
        sa.Column("action_type", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=64), nullable=False),
        sa.Column("target_id", sa.String(length=128), nullable=False),
        sa.Column("before_encrypted", sa.Text(), nullable=True),
        sa.Column("after_encrypted", sa.Text(), nullable=True),
        sa.Column("payload_digest", sa.String(length=64), nullable=False),
        sa.Column("prev_hash", sa.String(length=64), nullable=False),
        sa.Column("entry_hash", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("seq_no"),
        sa.UniqueConstraint("audit_id"),
        sa.UniqueConstraint("entry_hash"),
    )
    op.create_index(
        "ix_forensic_audit_ledger_action_type",
        "forensic_audit_ledger",
        ["action_type"],
    )

    if op.get_bind().dialect.name == "postgresql":
        now_ist = datetime.now(ZoneInfo("Asia/Kolkata"))
        months_to_create: list[tuple[int, int]] = []
        y, m = now_ist.year, now_ist.month
        for _ in range(3):
            months_to_create.append((y, m))
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)

        for part_year, part_month in dict.fromkeys(months_to_create):
            for ddl in build_monthly_partition_ddl(part_year, part_month):
                op.execute(ddl)

        op.execute(
            """
            CREATE OR REPLACE FUNCTION prevent_forensic_audit_mutation()
            RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'forensic_audit_ledger is append-only: % forbidden', TG_OP;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
        op.execute(
            """
            CREATE TRIGGER trg_forensic_audit_immutable
            BEFORE UPDATE OR DELETE ON forensic_audit_ledger
            FOR EACH ROW
            EXECUTE FUNCTION prevent_forensic_audit_mutation();
            """
        )


def downgrade() -> None:
    """Drop initial T-02 schema objects in reverse dependency order."""
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_forensic_audit_immutable ON forensic_audit_ledger;")
        op.execute("DROP FUNCTION IF EXISTS prevent_forensic_audit_mutation();")

    op.drop_index("ix_forensic_audit_ledger_action_type", table_name="forensic_audit_ledger")
    op.drop_table("forensic_audit_ledger")

    op.drop_index("ix_gate_transactions_identity_id", table_name="gate_transactions")
    op.drop_index("ix_gate_transactions_gate_id", table_name="gate_transactions")
    op.drop_index("ix_gate_transactions_event_uid", table_name="gate_transactions")
    op.drop_index("ix_gate_transactions_device_serial", table_name="gate_transactions")
    op.drop_table("gate_transactions")

    op.drop_table("gate_access_windows")

    op.drop_index("ix_devices_serial_number", table_name="devices")
    op.drop_index("ix_devices_gate_id", table_name="devices")
    op.drop_table("devices")

    op.drop_index("ix_system_operators_service_no", table_name="system_operators")
    op.drop_table("system_operators")

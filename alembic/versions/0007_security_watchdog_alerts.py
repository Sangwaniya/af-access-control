"""Add security_watchdog_alerts table for overstay and late-exit monitoring.

Revision ID: 0007_security_watchdog_alerts
Revises: 0006_adms_command_queue
Create Date: 2026-12-06 16:15:00+05:30
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0007_security_watchdog_alerts"
down_revision: str | None = "0006_adms_command_queue"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _enum_str(values: tuple[str, ...], name: str, length: int = 32) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, length=length)


def upgrade() -> None:
    """Create additive T-09 security_watchdog_alerts table and indexes."""
    op.create_table(
        "security_watchdog_alerts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("dedup_key", sa.String(length=160), nullable=False),
        sa.Column(
            "alert_kind",
            _enum_str(
                (
                    "PERSONNEL_SHIFT_OVERSTAY",
                    "PERSONNEL_MAX_HOURS_OVERSTAY",
                    "VISITOR_PASS_OVERSTAY",
                    "VEHICLE_OVERSTAY",
                    "LATE_EXIT_ATTEMPT",
                ),
                "watchdogalertkind",
                length=48,
            ),
            nullable=False,
        ),
        sa.Column(
            "severity",
            _enum_str(("INFO", "WARNING", "CRITICAL"), "alertseverity", length=16),
            nullable=False,
        ),
        sa.Column(
            "status",
            _enum_str(("OPEN", "ACKNOWLEDGED", "RESOLVED"), "alertstatus", length=24),
            nullable=False,
        ),
        sa.Column(
            "subject_kind",
            _enum_str(
                ("IDENTITY", "VISITOR_PASS", "VEHICLE"),
                "manualcheckoutsubjectkind",
                length=24,
            ),
            nullable=False,
        ),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("subject_code", sa.String(length=112), nullable=False),
        sa.Column("subject_display_name", sa.String(length=160), nullable=False),
        sa.Column("gate_id", sa.String(length=64), nullable=False),
        sa.Column("triggered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detail_message", sa.String(length=320), nullable=False),
        sa.Column("acknowledged_by_service_no", sa.String(length=64), nullable=True),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by_service_no", sa.String(length=64), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_note", sa.String(length=240), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dedup_key"),
    )
    op.create_index(
        "ix_security_watchdog_alerts_alert_kind",
        "security_watchdog_alerts",
        ["alert_kind"],
    )
    op.create_index(
        "ix_security_watchdog_alerts_dedup_key",
        "security_watchdog_alerts",
        ["dedup_key"],
    )
    op.create_index(
        "ix_security_watchdog_alerts_gate_id",
        "security_watchdog_alerts",
        ["gate_id"],
    )
    op.create_index(
        "ix_security_watchdog_alerts_severity",
        "security_watchdog_alerts",
        ["severity"],
    )
    op.create_index(
        "ix_security_watchdog_alerts_status",
        "security_watchdog_alerts",
        ["status"],
    )
    op.create_index(
        "ix_security_watchdog_alerts_status_triggered",
        "security_watchdog_alerts",
        ["status", "triggered_at"],
    )
    op.create_index(
        "ix_security_watchdog_alerts_subject_id",
        "security_watchdog_alerts",
        ["subject_id"],
    )
    op.create_index(
        "ix_security_watchdog_alerts_triggered_at",
        "security_watchdog_alerts",
        ["triggered_at"],
    )


def downgrade() -> None:
    """Drop T-09 security_watchdog_alerts indexes and table."""
    op.drop_index("ix_security_watchdog_alerts_triggered_at", table_name="security_watchdog_alerts")
    op.drop_index("ix_security_watchdog_alerts_subject_id", table_name="security_watchdog_alerts")
    op.drop_index(
        "ix_security_watchdog_alerts_status_triggered",
        table_name="security_watchdog_alerts",
    )
    op.drop_index("ix_security_watchdog_alerts_status", table_name="security_watchdog_alerts")
    op.drop_index("ix_security_watchdog_alerts_severity", table_name="security_watchdog_alerts")
    op.drop_index("ix_security_watchdog_alerts_gate_id", table_name="security_watchdog_alerts")
    op.drop_index("ix_security_watchdog_alerts_dedup_key", table_name="security_watchdog_alerts")
    op.drop_index("ix_security_watchdog_alerts_alert_kind", table_name="security_watchdog_alerts")
    op.drop_table("security_watchdog_alerts")

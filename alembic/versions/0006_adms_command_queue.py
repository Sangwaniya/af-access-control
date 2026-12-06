"""Add encrypted device_command_queue table for native ADMS Push/Pull orchestration.

Revision ID: 0006_adms_command_queue
Revises: 0005_vehicles_documents_and_anpr_logs
Create Date: 2026-12-06 16:00:00+05:30
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0006_adms_command_queue"
down_revision: str | None = "0005_vehicles_documents_and_anpr_logs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _enum_str(values: tuple[str, ...], name: str, length: int = 32) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, length=length)


def upgrade() -> None:
    """Create additive T-08 device_command_queue table and watermark indexes."""
    op.create_table(
        "device_command_queue",
        sa.Column("cmd_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("command_uid", sa.Uuid(), nullable=False),
        sa.Column("device_serial", sa.String(length=64), nullable=False),
        sa.Column("identity_id", sa.Uuid(), nullable=True),
        sa.Column(
            "command_verb",
            _enum_str(
                (
                    "USERINFO_UPSERT",
                    "USERINFO_DELETE",
                    "BIODATA_UPSERT",
                    "BIOPHOTO_UPSERT",
                    "FP_UPSERT",
                    "USERPIC_UPSERT",
                    "ENROLL_BIO",
                    "DEVICE_INFO",
                    "RAW_ADMIN",
                ),
                "admscommandverb",
            ),
            nullable=False,
        ),
        sa.Column("payload_encrypted", sa.Text(), nullable=False),
        sa.Column("payload_byte_size", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            _enum_str(
                ("PENDING", "SENT", "ACKED_OK", "FAILED_TERMINAL", "SUPERSEDED"),
                "devicecommandstatus",
            ),
            nullable=False,
        ),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("last_return_code", sa.Integer(), nullable=True),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("acked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("payload_byte_size >= 1", name="ck_device_command_queue_byte_size"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_device_command_queue_attempt_nonneg"),
        sa.CheckConstraint("max_attempts >= 1", name="ck_device_command_queue_max_attempts"),
        sa.PrimaryKeyConstraint("cmd_id"),
        sa.UniqueConstraint("command_uid"),
    )
    op.create_index(
        "ix_device_command_queue_device_serial",
        "device_command_queue",
        ["device_serial"],
    )
    op.create_index(
        "ix_device_command_queue_identity_id",
        "device_command_queue",
        ["identity_id"],
    )
    op.create_index(
        "ix_device_command_queue_queued_at",
        "device_command_queue",
        ["queued_at"],
    )
    op.create_index(
        "ix_device_command_queue_status",
        "device_command_queue",
        ["status"],
    )
    op.create_index(
        "ix_device_command_queue_serial_status_cmd",
        "device_command_queue",
        ["device_serial", "status", "cmd_id"],
    )


def downgrade() -> None:
    """Drop T-08 device_command_queue indexes and table."""
    op.drop_index(
        "ix_device_command_queue_serial_status_cmd",
        table_name="device_command_queue",
    )
    op.drop_index("ix_device_command_queue_status", table_name="device_command_queue")
    op.drop_index("ix_device_command_queue_queued_at", table_name="device_command_queue")
    op.drop_index("ix_device_command_queue_identity_id", table_name="device_command_queue")
    op.drop_index("ix_device_command_queue_device_serial", table_name="device_command_queue")
    op.drop_table("device_command_queue")

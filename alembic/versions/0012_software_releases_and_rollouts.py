"""Expand-and-Contract migration for T-15 software_releases rollout ledger."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0012_software_releases_and_rollouts"
down_revision: str | tuple[str, ...] | None = "0011_remap_g1_pass_section_verifier_and_docs"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Create software_releases table for Ed25519-signed .afspkg rollouts."""
    op.create_table(
        "software_releases",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("min_compatible_version", sa.String(length=64), nullable=False),
        sa.Column("alembic_head_revision", sa.String(length=128), nullable=False),
        sa.Column("package_filename", sa.String(length=200), nullable=False),
        sa.Column("package_sha256", sa.String(length=64), nullable=False),
        sa.Column("payload_tar_sha256", sa.String(length=64), nullable=False),
        sa.Column("package_byte_size", sa.Integer(), nullable=False),
        sa.Column("signer_key_id", sa.String(length=64), nullable=False),
        sa.Column("signature_algo", sa.String(length=32), nullable=False),
        sa.Column("signature_b64", sa.String(length=256), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("release_notes", sa.Text(), nullable=False),
        sa.Column("staged_package_path", sa.String(length=400), nullable=False),
        sa.Column("pre_upgrade_backup_id", sa.Uuid(), nullable=True),
        sa.Column("pre_upgrade_backup_code", sa.String(length=64), nullable=True),
        sa.Column("smoke_checks_passed", sa.Boolean(), nullable=False),
        sa.Column("rolled_back_from_version", sa.String(length=64), nullable=True),
        sa.Column("rollback_reason", sa.Text(), nullable=True),
        sa.Column("installed_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("approver_service_no", sa.String(length=64), nullable=True),
        sa.Column("installed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rolled_back_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("package_byte_size >= 1", name="ck_software_releases_byte_size_pos"),
        sa.ForeignKeyConstraint(
            ["pre_upgrade_backup_id"],
            ["backup_snapshots.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("package_sha256"),
    )
    op.create_index(
        op.f("ix_software_releases_installed_at"),
        "software_releases",
        ["installed_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_software_releases_package_sha256"),
        "software_releases",
        ["package_sha256"],
        unique=True,
    )
    op.create_index(
        op.f("ix_software_releases_status"),
        "software_releases",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_software_releases_version"),
        "software_releases",
        ["version"],
        unique=False,
    )


def downgrade() -> None:
    """Drop software_releases indexes and table cleanly."""
    op.drop_index(op.f("ix_software_releases_version"), table_name="software_releases")
    op.drop_index(op.f("ix_software_releases_status"), table_name="software_releases")
    op.drop_index(op.f("ix_software_releases_package_sha256"), table_name="software_releases")
    op.drop_index(op.f("ix_software_releases_installed_at"), table_name="software_releases")
    op.drop_table("software_releases")

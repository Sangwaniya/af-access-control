"""Remap G1_PASS -> PASS_SECTION / G1_TRICHY and add operator biometrics & identity documents."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0011_remap_g1_pass_section_verifier_and_docs"
down_revision: str | tuple[str, ...] | None = "0010_ha_backups_and_standby_telemetry"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Create operator_biometric_credentials & identity_documents and remap G1_PASS."""
    op.create_table(
        "operator_biometric_credentials",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("operator_id", sa.Uuid(), nullable=False),
        sa.Column("credential_kind", sa.String(length=32), nullable=False),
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
        sa.CheckConstraint(
            "slot_no >= 0 AND slot_no <= 9",
            name="ck_op_biometric_slot_bounds",
        ),
        sa.CheckConstraint(
            "byte_size >= 1 AND byte_size <= 900000",
            name="ck_op_biometric_byte_size_bounds",
        ),
        sa.ForeignKeyConstraint(["operator_id"], ["system_operators.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "operator_id",
            "credential_kind",
            "slot_no",
            name="uq_op_biometric_operator_kind_slot",
        ),
    )
    op.create_index(
        op.f("ix_operator_biometric_credentials_operator_id"),
        "operator_biometric_credentials",
        ["operator_id"],
        unique=False,
    )

    op.create_table(
        "identity_documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("identity_id", sa.Uuid(), nullable=False),
        sa.Column("doc_title", sa.String(length=160), nullable=False),
        sa.Column("doc_kind", sa.String(length=48), nullable=False),
        sa.Column("original_filename", sa.String(length=180), nullable=False),
        sa.Column("mime_type", sa.String(length=80), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("content_encrypted", sa.Text(), nullable=False),
        sa.Column("uploaded_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "byte_size >= 1 AND byte_size <= 5242880",
            name="ck_identity_doc_byte_size_bounds",
        ),
        sa.ForeignKeyConstraint(["identity_id"], ["identities.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_identity_documents_identity_id"),
        "identity_documents",
        ["identity_id"],
        unique=False,
    )

    op.execute(sa.text("UPDATE devices SET gate_id = 'PASS_SECTION' WHERE gate_id = 'G1_PASS'"))
    op.execute(
        sa.text(
            "UPDATE identities SET last_gate_id = 'PASS_SECTION' "
            "WHERE last_gate_id = 'G1_PASS'"
        )
    )
    op.execute(
        sa.text("UPDATE vehicles SET last_gate_id = 'PASS_SECTION' WHERE last_gate_id = 'G1_PASS'")
    )
    op.execute(
        sa.text(
            "UPDATE gate_transactions SET gate_id = 'PASS_SECTION' WHERE gate_id = 'G1_PASS'"
        )
    )
    op.execute(
        sa.text(
            "UPDATE security_watchdog_alerts SET gate_id = 'PASS_SECTION' "
            "WHERE gate_id = 'G1_PASS'"
        )
    )
    op.execute(
        sa.text(
            "UPDATE workstation_nodes SET assigned_gate_id = 'PASS_SECTION' "
            "WHERE assigned_gate_id = 'G1_PASS'"
        )
    )
    op.execute(
        sa.text(
            "UPDATE visitor_passes SET checked_in_gate_id = 'G2_MAIN' "
            "WHERE checked_in_gate_id = 'G1_PASS'"
        )
    )
    op.execute(
        sa.text(
            "UPDATE visitor_passes SET checked_out_gate_id = 'G2_MAIN' "
            "WHERE checked_out_gate_id = 'G1_PASS'"
        )
    )
    op.execute(sa.text("DELETE FROM identity_gate_permissions WHERE gate_id = 'G1_PASS'"))
    op.execute(
        sa.text(
            "DELETE FROM gate_capability_profiles WHERE gate_id = 'G1_PASS' "
            "AND EXISTS (SELECT 1 FROM gate_capability_profiles g2 WHERE g2.gate_id = 'G1_TRICHY')"
        )
    )
    op.execute(
        sa.text(
            "UPDATE gate_capability_profiles SET gate_id = 'G1_TRICHY' WHERE gate_id = 'G1_PASS'"
        )
    )


def downgrade() -> None:
    """Revert operator_biometric_credentials and identity_documents tables."""
    op.drop_index(op.f("ix_identity_documents_identity_id"), table_name="identity_documents")
    op.drop_table("identity_documents")
    op.drop_index(
        op.f("ix_operator_biometric_credentials_operator_id"),
        table_name="operator_biometric_credentials",
    )
    op.drop_table("operator_biometric_credentials")

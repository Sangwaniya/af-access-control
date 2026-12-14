"""Add visitor biometric columns and switch G7_TARANG default to normal bidirectional gate."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "0017_visitor_biometrics_and_tarang"
down_revision: str | tuple[str, ...] | None = "0016_walkthrough_features_and_pass_studio"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    """Add visitor device PIN/biometric storage and normalize G7_TARANG highway-to-tech gate."""
    op.add_column("visitor_passes", sa.Column("device_pin", sa.Integer(), nullable=True))
    op.add_column(
        "visitor_passes",
        sa.Column(
            "biometric_verified_in",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column("visitor_passes", sa.Column("biometrics_encrypted", sa.Text(), nullable=True))
    op.create_index("ix_visitor_passes_device_pin", "visitor_passes", ["device_pin"], unique=True)

    op.execute(
        sa.text(
            "UPDATE devices "
            "SET operational_mode = 'BIDIRECTIONAL_GATE', "
            "display_name = 'Tarang Shakti Gate (Tech Direct)' "
            "WHERE gate_id = 'G7_TARANG' AND operational_mode = 'DORMANT_STANDBY'"
        )
    )


def downgrade() -> None:
    """Revert visitor biometric columns and G7_TARANG migration adjustment."""
    op.execute(
        sa.text(
            "UPDATE devices "
            "SET operational_mode = 'DORMANT_STANDBY', "
            "display_name = 'Tarang Shakti Emergency Gate' "
            "WHERE gate_id = 'G7_TARANG' AND display_name = 'Tarang Shakti Gate (Tech Direct)'"
        )
    )
    op.drop_index("ix_visitor_passes_device_pin", table_name="visitor_passes")
    op.drop_column("visitor_passes", "biometrics_encrypted")
    op.drop_column("visitor_passes", "biometric_verified_in")
    op.drop_column("visitor_passes", "device_pin")

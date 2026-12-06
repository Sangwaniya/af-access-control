"""Add versioned station policies, gate capabilities, custom rules, and role grants."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0008_dynamic_policies_capabilities_and_rules"
down_revision: str | tuple[str, ...] | None = "0007_security_watchdog_alerts"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def _portable_json() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "station_policy_versions",
        sa.Column("version_no", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("policy_id", sa.Uuid(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("change_summary", sa.String(length=240), nullable=False),
        sa.Column("policy_payload", _portable_json(), nullable=False),
        sa.Column("created_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("approver_stamp_json", _portable_json(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("version_no >= 1", name="ck_station_policy_version_positive"),
        sa.PrimaryKeyConstraint("version_no"),
        sa.UniqueConstraint("policy_id"),
    )
    op.create_index(
        op.f("ix_station_policy_versions_is_active"),
        "station_policy_versions",
        ["is_active"],
        unique=False,
    )

    op.create_table(
        "gate_capability_profiles",
        sa.Column("gate_id", sa.String(length=64), nullable=False),
        sa.Column("posture_level", sa.String(length=40), nullable=False),
        sa.Column("biometric_face_enabled", sa.Boolean(), nullable=False),
        sa.Column("biometric_finger_enabled", sa.Boolean(), nullable=False),
        sa.Column("rfid_card_enabled", sa.Boolean(), nullable=False),
        sa.Column("anpr_enforcement_enabled", sa.Boolean(), nullable=False),
        sa.Column("block_yellow_vehicles", sa.Boolean(), nullable=False),
        sa.Column("tv_wall_broadcast_enabled", sa.Boolean(), nullable=False),
        sa.Column("time_window_check_enabled", sa.Boolean(), nullable=False),
        sa.Column("random_ba_check_pct", sa.Integer(), nullable=False),
        sa.Column("degraded_reason", sa.String(length=240), nullable=True),
        sa.Column("auto_restore_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("approver_stamp_json", _portable_json(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "random_ba_check_pct >= 0 AND random_ba_check_pct <= 100",
            name="ck_gate_cap_random_ba_pct",
        ),
        sa.PrimaryKeyConstraint("gate_id"),
    )
    op.create_index(
        op.f("ix_gate_capability_profiles_auto_restore_at"),
        "gate_capability_profiles",
        ["auto_restore_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_gate_capability_profiles_posture_level"),
        "gate_capability_profiles",
        ["posture_level"],
        unique=False,
    )

    op.create_table(
        "custom_access_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("rule_code", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=160), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("target_scope", sa.String(length=32), nullable=False),
        sa.Column("conditions_json", _portable_json(), nullable=False),
        sa.Column("effect_kind", sa.String(length=40), nullable=False),
        sa.Column("effect_value_int", sa.Integer(), nullable=True),
        sa.Column("rule_message", sa.String(length=240), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("approver_stamp_json", _portable_json(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "priority >= 1 AND priority <= 10000",
            name="ck_custom_rule_priority_range",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_custom_access_rules_is_enabled"),
        "custom_access_rules",
        ["is_enabled"],
        unique=False,
    )
    op.create_index(
        op.f("ix_custom_access_rules_priority"),
        "custom_access_rules",
        ["priority"],
        unique=False,
    )
    op.create_index(
        op.f("ix_custom_access_rules_rule_code"),
        "custom_access_rules",
        ["rule_code"],
        unique=True,
    )
    op.create_index(
        op.f("ix_custom_access_rules_target_scope"),
        "custom_access_rules",
        ["target_scope"],
        unique=False,
    )

    op.create_table(
        "role_capability_grants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("capability_key", sa.String(length=64), nullable=False),
        sa.Column("is_allowed", sa.Boolean(), nullable=False),
        sa.Column("requires_approver_ticket", sa.Boolean(), nullable=False),
        sa.Column("updated_by_service_no", sa.String(length=64), nullable=False),
        sa.Column("approver_stamp_json", _portable_json(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "role",
            "capability_key",
            name="uq_role_capability_grant",
        ),
    )
    op.create_index(
        op.f("ix_role_capability_grants_capability_key"),
        "role_capability_grants",
        ["capability_key"],
        unique=False,
    )
    op.create_index(
        op.f("ix_role_capability_grants_role"),
        "role_capability_grants",
        ["role"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_role_capability_grants_role"), table_name="role_capability_grants")
    op.drop_index(
        op.f("ix_role_capability_grants_capability_key"),
        table_name="role_capability_grants",
    )
    op.drop_table("role_capability_grants")

    op.drop_index(op.f("ix_custom_access_rules_target_scope"), table_name="custom_access_rules")
    op.drop_index(op.f("ix_custom_access_rules_rule_code"), table_name="custom_access_rules")
    op.drop_index(op.f("ix_custom_access_rules_priority"), table_name="custom_access_rules")
    op.drop_index(op.f("ix_custom_access_rules_is_enabled"), table_name="custom_access_rules")
    op.drop_table("custom_access_rules")

    op.drop_index(
        op.f("ix_gate_capability_profiles_posture_level"),
        table_name="gate_capability_profiles",
    )
    op.drop_index(
        op.f("ix_gate_capability_profiles_auto_restore_at"),
        table_name="gate_capability_profiles",
    )
    op.drop_table("gate_capability_profiles")

    op.drop_index(
        op.f("ix_station_policy_versions_is_active"),
        table_name="station_policy_versions",
    )
    op.drop_table("station_policy_versions")

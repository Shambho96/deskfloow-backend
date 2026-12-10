"""add_meal_plans

Adds meal_types, meal_plans, and meal_plan_rules tables, plus meal_plan_id and
meal_charges_total columns on reservations.

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-09 18:20:00.000000
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


revision: str = "e5f6a7b8c9d0"
down_revision: Union[str, Sequence[str], None] = "d4e5f6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "meal_types",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=False),
        sa.Column("outlet_id", sa.BigInteger(), nullable=False),
        sa.Column("code", sa.String(length=30), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("default_charge_category", sa.String(length=50), server_default="FOOD_BEVERAGE", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outlet_id"], ["outlets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("outlet_id", "code", name="uq_meal_type_outlet_code"),
    )
    op.create_index("ix_meal_types_client_id", "meal_types", ["client_id"])
    op.create_index("ix_meal_types_outlet_id", "meal_types", ["outlet_id"])

    op.create_table(
        "meal_plans",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=False),
        sa.Column("outlet_id", sa.BigInteger(), nullable=False),
        sa.Column("code", sa.String(length=30), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outlet_id"], ["outlets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("outlet_id", "code", name="uq_meal_plan_outlet_code"),
    )
    op.create_index("ix_meal_plans_client_id", "meal_plans", ["client_id"])
    op.create_index("ix_meal_plans_outlet_id", "meal_plans", ["outlet_id"])

    op.create_table(
        "meal_plan_rules",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=False),
        sa.Column("outlet_id", sa.BigInteger(), nullable=False),
        sa.Column("meal_plan_id", sa.BigInteger(), nullable=False),
        sa.Column("meal_type_id", sa.BigInteger(), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=True),
        sa.Column("valid_to", sa.Date(), nullable=True),
        sa.Column("charge_category", sa.String(length=50), server_default="FOOD_BEVERAGE", nullable=False),
        sa.Column("adult_rate", sa.Numeric(precision=10, scale=2), server_default="0.00", nullable=False),
        sa.Column("youth_rate", sa.Numeric(precision=10, scale=2), server_default="0.00", nullable=False),
        sa.Column("child_rate", sa.Numeric(precision=10, scale=2), server_default="0.00", nullable=False),
        sa.Column("post_next_day", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("per_room", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_percentage", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("post_once", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("currency", sa.String(length=10), server_default="INR", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outlet_id"], ["outlets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["meal_plan_id"], ["meal_plans.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["meal_type_id"], ["meal_types.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_meal_plan_rules_client_id", "meal_plan_rules", ["client_id"])
    op.create_index("ix_meal_plan_rules_outlet_id", "meal_plan_rules", ["outlet_id"])
    op.create_index("ix_meal_plan_rules_meal_plan_id", "meal_plan_rules", ["meal_plan_id"])
    op.create_index("ix_meal_plan_rules_meal_type_id", "meal_plan_rules", ["meal_type_id"])
    op.create_index("ix_meal_plan_rules_lookup", "meal_plan_rules", ["outlet_id", "meal_plan_id", "is_active"])

    op.add_column("reservations", sa.Column("meal_plan_id", sa.BigInteger(), nullable=True))
    op.add_column(
        "reservations",
        sa.Column("meal_charges_total", sa.Numeric(precision=12, scale=2), server_default="0.00", nullable=False),
    )
    op.create_foreign_key(
        "fk_reservations_meal_plan",
        "reservations",
        "meal_plans",
        ["meal_plan_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_reservations_meal_plan", "reservations", type_="foreignkey")
    op.drop_column("reservations", "meal_charges_total")
    op.drop_column("reservations", "meal_plan_id")
    op.drop_index("ix_meal_plan_rules_lookup", table_name="meal_plan_rules")
    op.drop_index("ix_meal_plan_rules_meal_type_id", table_name="meal_plan_rules")
    op.drop_index("ix_meal_plan_rules_meal_plan_id", table_name="meal_plan_rules")
    op.drop_index("ix_meal_plan_rules_outlet_id", table_name="meal_plan_rules")
    op.drop_index("ix_meal_plan_rules_client_id", table_name="meal_plan_rules")
    op.drop_table("meal_plan_rules")
    op.drop_index("ix_meal_plans_outlet_id", table_name="meal_plans")
    op.drop_index("ix_meal_plans_client_id", table_name="meal_plans")
    op.drop_table("meal_plans")
    op.drop_index("ix_meal_types_outlet_id", table_name="meal_types")
    op.drop_index("ix_meal_types_client_id", table_name="meal_types")
    op.drop_table("meal_types")

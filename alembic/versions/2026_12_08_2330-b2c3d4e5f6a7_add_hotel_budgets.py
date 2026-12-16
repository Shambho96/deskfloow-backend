"""add_hotel_budgets

Adds hotel_budgets and custom_budget_metrics tables for the Budgets & Forecasting module.

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-08 23:30:00.000000
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


revision: str = "b2c3d4e5f6a7"
down_revision: Union[str, Sequence[str], None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "hotel_budgets",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=False),
        sa.Column("outlet_id", sa.BigInteger(), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=False),
        sa.Column("dimension", sa.String(length=30), nullable=False),
        sa.Column("item_key", sa.String(length=80), nullable=False),
        sa.Column("month", sa.Integer(), nullable=False),
        sa.Column("budget_amount", sa.Numeric(precision=12, scale=2), server_default="0.00", nullable=False),
        sa.Column("updated_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outlet_id"], ["outlets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("outlet_id", "fiscal_year", "dimension", "item_key", "month", name="uq_hotel_budget_cell"),
        sa.CheckConstraint("month >= 1 AND month <= 12", name="chk_hotel_budget_month"),
        sa.CheckConstraint(
            "dimension IN ('OCCUPANCY','REVENUE','MARKET_SEGMENT','COVERS')", name="chk_hotel_budget_dimension"
        ),
    )
    op.create_index("ix_hotel_budgets_client_id", "hotel_budgets", ["client_id"])
    op.create_index("ix_hotel_budgets_outlet_id", "hotel_budgets", ["outlet_id"])
    op.create_index("ix_hotel_budgets_lookup", "hotel_budgets", ["outlet_id", "dimension", "item_key", "fiscal_year"])

    op.create_table(
        "custom_budget_metrics",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=False),
        sa.Column("outlet_id", sa.BigInteger(), nullable=False),
        sa.Column("dimension", sa.String(length=30), nullable=False),
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outlet_id"], ["outlets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("outlet_id", "dimension", "code", name="uq_custom_budget_metric"),
    )
    op.create_index("ix_custom_budget_metrics_client_id", "custom_budget_metrics", ["client_id"])
    op.create_index("ix_custom_budget_metrics_outlet_id", "custom_budget_metrics", ["outlet_id"])


def downgrade() -> None:
    op.drop_index("ix_custom_budget_metrics_outlet_id", table_name="custom_budget_metrics")
    op.drop_index("ix_custom_budget_metrics_client_id", table_name="custom_budget_metrics")
    op.drop_table("custom_budget_metrics")
    op.drop_index("ix_hotel_budgets_lookup", table_name="hotel_budgets")
    op.drop_index("ix_hotel_budgets_outlet_id", table_name="hotel_budgets")
    op.drop_index("ix_hotel_budgets_client_id", table_name="hotel_budgets")
    op.drop_table("hotel_budgets")

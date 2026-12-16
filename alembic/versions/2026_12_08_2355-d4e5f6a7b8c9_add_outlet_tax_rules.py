"""add_outlet_tax_rules

Adds outlet_tax_settings and outlet_tax_rules tables for per-outlet GST configuration.

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-08 23:55:00.000000
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


revision: str = "d4e5f6a7b8c9"
down_revision: Union[str, Sequence[str], None] = "c3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "outlet_tax_settings",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=False),
        sa.Column("outlet_id", sa.BigInteger(), nullable=False),
        sa.Column("gstin", sa.String(length=20), nullable=True),
        sa.Column("legal_name", sa.String(length=200), nullable=True),
        sa.Column("state_name", sa.String(length=100), nullable=True),
        sa.Column("is_specified_premises", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("show_cgst_sgst_split", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("is_tax_inclusive", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outlet_id"], ["outlets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("outlet_id", name="uq_outlet_tax_settings_outlet"),
    )
    op.create_index("ix_outlet_tax_settings_client_id", "outlet_tax_settings", ["client_id"])
    op.create_index("ix_outlet_tax_settings_outlet_id", "outlet_tax_settings", ["outlet_id"])

    op.create_table(
        "outlet_tax_rules",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=False),
        sa.Column("outlet_id", sa.BigInteger(), nullable=False),
        sa.Column("charge_category", sa.String(length=50), nullable=False),
        sa.Column("min_amount", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("max_amount", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("gst_rate", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("sac_code", sa.String(length=20), nullable=True),
        sa.Column("description", sa.String(length=160), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outlet_id"], ["outlets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("outlet_id", "charge_category", "min_amount", "max_amount", name="uq_outlet_tax_rule_slab"),
    )
    op.create_index("ix_outlet_tax_rules_client_id", "outlet_tax_rules", ["client_id"])
    op.create_index("ix_outlet_tax_rules_outlet_id", "outlet_tax_rules", ["outlet_id"])
    op.create_index(
        "ix_outlet_tax_rules_lookup",
        "outlet_tax_rules",
        ["outlet_id", "charge_category", "is_active"],
    )


def downgrade() -> None:
    op.drop_index("ix_outlet_tax_rules_lookup", table_name="outlet_tax_rules")
    op.drop_index("ix_outlet_tax_rules_outlet_id", table_name="outlet_tax_rules")
    op.drop_index("ix_outlet_tax_rules_client_id", table_name="outlet_tax_rules")
    op.drop_table("outlet_tax_rules")
    op.drop_index("ix_outlet_tax_settings_outlet_id", table_name="outlet_tax_settings")
    op.drop_index("ix_outlet_tax_settings_client_id", table_name="outlet_tax_settings")
    op.drop_table("outlet_tax_settings")

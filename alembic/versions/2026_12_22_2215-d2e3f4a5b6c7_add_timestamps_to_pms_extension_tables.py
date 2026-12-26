"""add_timestamps_to_pms_extension_tables

Revision ID: d2e3f4a5b6c7
Revises: c1a2b3d4e5f6
Create Date: 2026-12-22 22:15:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d2e3f4a5b6c7"
down_revision: Union[str, Sequence[str], None] = "c1a2b3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = (
    "group_bookings",
    "reservation_guests",
    "category_rate_overrides",
    "reservation_nightly_rates",
    "night_audits",
)


def upgrade() -> None:
    for tbl in TABLES:
        op.add_column(
            tbl,
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        )
        op.add_column(
            tbl,
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        )


def downgrade() -> None:
    for tbl in reversed(TABLES):
        op.drop_column(tbl, "updated_at")
        op.drop_column(tbl, "created_at")

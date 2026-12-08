"""add_guest_registration_token

Adds tokenized self-registration columns to reservations so guests booked via
Instant Booking (or any booking) can complete their KYC/profile details later.

Revision ID: a1b2c3d4e5f6
Revises: f2a3b4c5d6e7
Create Date: 2026-12-08 22:40:00.000000
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "f2a3b4c5d6e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "reservations",
        sa.Column("registration_token", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "reservations",
        sa.Column("registration_token_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "reservations",
        sa.Column("registration_completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "uq_res_registration_token",
        "reservations",
        ["registration_token"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_res_registration_token", table_name="reservations")
    op.drop_column("reservations", "registration_completed_at")
    op.drop_column("reservations", "registration_token_expires_at")
    op.drop_column("reservations", "registration_token")

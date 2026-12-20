"""add_booking_time_and_buffer_columns

Revision ID: b9d5f20c3e41
Revises: a8c4e19b2d30
Create Date: 2026-12-20 12:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "b9d5f20c3e41"
down_revision: Union[str, Sequence[str], None] = "a8c4e19b2d30"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "outlets",
        sa.Column("default_check_in_time", sa.Time(), server_default=sa.text("'12:00:00'"), nullable=False),
    )
    op.add_column(
        "outlets",
        sa.Column("default_check_out_time", sa.Time(), server_default=sa.text("'11:00:00'"), nullable=False),
    )
    op.add_column(
        "outlets",
        sa.Column("turnover_buffer_minutes", sa.Integer(), server_default=sa.text("30"), nullable=False),
    )
    op.add_column(
        "room_categories",
        sa.Column("hourly_rate", sa.Numeric(10, 2), nullable=True),
    )
    op.add_column(
        "reservations",
        sa.Column("check_in_time", sa.Time(), server_default=sa.text("'12:00:00'"), nullable=False),
    )
    op.add_column(
        "reservations",
        sa.Column("check_out_time", sa.Time(), server_default=sa.text("'11:00:00'"), nullable=False),
    )
    op.add_column(
        "reservations",
        sa.Column("is_hourly_booking", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "reservations",
        sa.Column("booked_hours", sa.Integer(), nullable=True),
    )
    op.drop_constraint("chk_reservation_dates", "reservations", type_="check")
    op.create_check_constraint(
        "chk_reservation_dates",
        "reservations",
        "check_out_date >= check_in_date",
    )


def downgrade() -> None:
    op.drop_constraint("chk_reservation_dates", "reservations", type_="check")
    op.create_check_constraint(
        "chk_reservation_dates",
        "reservations",
        "check_out_date > check_in_date",
    )
    op.drop_column("reservations", "booked_hours")
    op.drop_column("reservations", "is_hourly_booking")
    op.drop_column("reservations", "check_out_time")
    op.drop_column("reservations", "check_in_time")
    op.drop_column("room_categories", "hourly_rate")
    op.drop_column("outlets", "turnover_buffer_minutes")
    op.drop_column("outlets", "default_check_out_time")
    op.drop_column("outlets", "default_check_in_time")

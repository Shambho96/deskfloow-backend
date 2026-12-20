"""fix_hourly_and_shared_booking_constraints

Allows same-day hourly bookings (check_out_date = check_in_date AND check_out_time > check_in_time)
and excludes shared-room bookings (is_shared_booking = TRUE) from the single-occupant GiST constraint
while tightening private room overlap checks to exact timestamp ranges.

Revision ID: c4e8a91d7f02
Revises: b9d5f20c3e41
Create Date: 2026-12-20 21:00:00.000000

"""

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "c4e8a91d7f02"
down_revision: Union[str, Sequence[str], None] = "b9d5f20c3e41"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    op.drop_constraint("chk_reservation_dates", "reservations", type_="check")
    op.create_check_constraint(
        "chk_reservation_dates",
        "reservations",
        "check_out_date > check_in_date OR (check_out_date = check_in_date AND check_out_time > check_in_time)",
    )

    if is_pg:
        op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
        op.execute("ALTER TABLE reservations DROP CONSTRAINT IF EXISTS excl_reservations_room_daterange")
        op.execute(
            """
            ALTER TABLE reservations
            ADD CONSTRAINT excl_reservations_room_daterange
            EXCLUDE USING gist (
                room_id WITH =,
                tsrange(check_in_date + check_in_time, check_out_date + check_out_time, '[)') WITH &&
            )
            WHERE (room_id IS NOT NULL AND status IN ('RESERVED', 'CHECKED_IN') AND is_shared_booking = FALSE)
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if is_pg:
        op.execute("ALTER TABLE reservations DROP CONSTRAINT IF EXISTS excl_reservations_room_daterange")
        op.execute(
            """
            ALTER TABLE reservations
            ADD CONSTRAINT excl_reservations_room_daterange
            EXCLUDE USING gist (
                room_id WITH =,
                daterange(check_in_date, check_out_date, '[)') WITH &&
            )
            WHERE (room_id IS NOT NULL AND status IN ('RESERVED', 'CHECKED_IN'))
            """
        )

    op.drop_constraint("chk_reservation_dates", "reservations", type_="check")
    op.create_check_constraint(
        "chk_reservation_dates",
        "reservations",
        "check_out_date >= check_in_date",
    )

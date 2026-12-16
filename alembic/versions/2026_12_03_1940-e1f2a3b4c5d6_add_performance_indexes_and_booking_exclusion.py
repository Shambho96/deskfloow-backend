"""add_performance_indexes_and_booking_exclusion

Revision ID: e1f2a3b4c5d6
Revises: '228dc3229703'
Create Date: 2026-12-03 19:40:00.000000

"""

from typing import Sequence, Union
from alembic import op


# revision identifiers, used by Alembic.
revision: str = "e1f2a3b4c5d6"
down_revision: Union[str, Sequence[str], None] = "228dc3229703"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_payments_folio", table_name="folio_payments", if_exists=True)
    op.create_index(
        "ix_folio_line_items_client_outlet_posted",
        "folio_line_items",
        ["client_id", "outlet_id", "posted_at"],
        unique=False,
    )
    op.create_index(
        "ix_folio_payments_client_outlet_date_status",
        "folio_payments",
        ["client_id", "outlet_id", "payment_date", "status"],
        unique=False,
    )
    op.create_index(
        "ix_hk_tasks_outlet_status_completed",
        "housekeeping_tasks",
        ["outlet_id", "status", "completed_at"],
        unique=False,
    )
    op.create_index(
        "ix_maint_tickets_outlet_ooo_dates",
        "maintenance_tickets",
        ["outlet_id", "is_room_ooo", "blocked_from_date", "blocked_to_date"],
        unique=False,
    )
    op.create_index(
        "ix_rooms_outlet_active_status",
        "rooms",
        ["outlet_id", "is_active", "status"],
        unique=False,
    )
    op.create_index(
        "ix_guests_client_phone",
        "guests",
        ["client_id", "phone"],
        unique=False,
    )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
        op.execute(
            """
            ALTER TABLE reservations
            ADD CONSTRAINT excl_reservations_room_daterange
            EXCLUDE USING gist (
                room_id WITH =,
                daterange(check_in_date, check_out_date, '[)') WITH &&
            )
            WHERE (room_id IS NOT NULL AND status NOT IN ('CANCELLED', 'NO_SHOW'))
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE reservations DROP CONSTRAINT IF EXISTS excl_reservations_room_daterange")

    op.drop_index("ix_guests_client_phone", table_name="guests", if_exists=True)
    op.drop_index("ix_rooms_outlet_active_status", table_name="rooms", if_exists=True)
    op.drop_index("ix_maint_tickets_outlet_ooo_dates", table_name="maintenance_tickets", if_exists=True)
    op.drop_index("ix_hk_tasks_outlet_status_completed", table_name="housekeeping_tasks", if_exists=True)
    op.drop_index("ix_folio_payments_client_outlet_date_status", table_name="folio_payments", if_exists=True)
    op.drop_index("ix_folio_line_items_client_outlet_posted", table_name="folio_line_items", if_exists=True)
    op.create_index("ix_payments_folio", "folio_payments", ["folio_id"], unique=False)

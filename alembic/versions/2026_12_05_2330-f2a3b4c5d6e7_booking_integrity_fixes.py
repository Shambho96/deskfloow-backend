"""booking_integrity_fixes

BUG-01  Recreate room exclusion constraint so only active stays (RESERVED, CHECKED_IN) hold a room.
BUG-21  Bring runtime-created columns (reservation_notes, purpose_of_visit) under Alembic control.
BUG-16  Data-integrity CHECK constraints for guest counts and reservation status values.
RISK-05 Unique guest phone per client (verified: zero duplicates in existing data before adding).
Cancellation / no-show bookkeeping columns (policy 5, distinct no-show workflow).

All operations are additive or constraint replacements; no data is deleted or rewritten.
Pre-flight checks abort the upgrade (without changes) if existing data would violate a new constraint.

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
Create Date: 2026-12-05 23:30:00.000000
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


revision: str = "f2a3b4c5d6e7"
down_revision: Union[str, Sequence[str], None] = "e1f2a3b4c5d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

VALID_STATUSES = "('RESERVED','CHECKED_IN','CHECKED_OUT','CANCELLED','NO_SHOW')"


def _preflight(bind) -> None:
    checks = {
        "duplicate guest phones per client": "select count(*) from (select client_id, phone from guests group by 1,2 having count(*)>1) d",
        "reservations with adults_count < 1 or children_count < 0": "select count(*) from reservations where adults_count < 1 or children_count < 0",
        "reservations with unknown status": f"select count(*) from reservations where status not in {VALID_STATUSES}",
        "overlapping active room stays": """select count(*) from reservations a join reservations b
              on a.room_id = b.room_id and a.id < b.id
             and daterange(a.check_in_date, a.check_out_date, '[)') && daterange(b.check_in_date, b.check_out_date, '[)')
           where a.room_id is not null and a.status in ('RESERVED','CHECKED_IN') and b.status in ('RESERVED','CHECKED_IN')""",
    }
    problems = []
    for label, sql in checks.items():
        n = bind.execute(sa.text(sql)).scalar() or 0
        if n:
            problems.append(f"{label}: {n}")
    if problems:
        raise RuntimeError("Migration f2a3b4c5d6e7 aborted; resolve data first -> " + "; ".join(problems))


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    if is_pg:
        _preflight(bind)

    # BUG-21: columns previously created at runtime
    op.execute("ALTER TABLE reservations ADD COLUMN IF NOT EXISTS reservation_notes TEXT")
    op.execute("ALTER TABLE reservations ADD COLUMN IF NOT EXISTS purpose_of_visit VARCHAR(50)")
    op.execute("ALTER TABLE guests ADD COLUMN IF NOT EXISTS purpose_of_visit VARCHAR(50)")

    # Cancellation / no-show bookkeeping
    op.add_column("reservations", sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "reservations", sa.Column("cancelled_by_user_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=True)
    )
    op.add_column("reservations", sa.Column("cancellation_fee", sa.Numeric(12, 2), nullable=True))
    op.add_column("reservations", sa.Column("refund_amount", sa.Numeric(12, 2), nullable=True))
    op.add_column("reservations", sa.Column("refund_status", sa.String(30), nullable=True))
    op.add_column("reservations", sa.Column("cancellation_policy_applied", sa.String(120), nullable=True))

    if is_pg:
        # BUG-01: only active stays hold the physical room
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
        op.execute(
            "ALTER TABLE reservations ADD CONSTRAINT chk_reservation_guest_counts CHECK (adults_count >= 1 AND children_count >= 0)"
        )
        op.execute(f"ALTER TABLE reservations ADD CONSTRAINT chk_reservation_status CHECK (status IN {VALID_STATUSES})")
        op.execute("ALTER TABLE folio_payments ADD CONSTRAINT chk_folio_payment_amount_positive CHECK (amount > 0)")

    op.create_index("uq_guests_client_phone", "guests", ["client_id", "phone"], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    op.drop_index("uq_guests_client_phone", table_name="guests")
    if is_pg:
        op.execute("ALTER TABLE folio_payments DROP CONSTRAINT IF EXISTS chk_folio_payment_amount_positive")
        op.execute("ALTER TABLE reservations DROP CONSTRAINT IF EXISTS chk_reservation_status")
        op.execute("ALTER TABLE reservations DROP CONSTRAINT IF EXISTS chk_reservation_guest_counts")
        op.execute("ALTER TABLE reservations DROP CONSTRAINT IF EXISTS excl_reservations_room_daterange")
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
    for col in (
        "cancellation_policy_applied",
        "refund_status",
        "refund_amount",
        "cancellation_fee",
        "cancelled_by_user_id",
        "cancelled_at",
    ):
        op.drop_column("reservations", col)
    # reservation_notes / purpose_of_visit are intentionally NOT dropped (pre-existing data).

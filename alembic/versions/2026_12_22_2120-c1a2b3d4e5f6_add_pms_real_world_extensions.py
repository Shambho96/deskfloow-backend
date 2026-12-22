"""add_pms_real_world_extensions

Revision ID: c1a2b3d4e5f6
Revises: b9d5f20c3e41
Create Date: 2026-12-22 21:20:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "c1a2b3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "c4e8a91d7f02"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Group bookings
    op.create_table(
        "group_bookings",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=False),
        sa.Column("outlet_id", sa.BigInteger(), nullable=False),
        sa.Column("group_code", sa.String(length=50), nullable=False),
        sa.Column("group_name", sa.String(length=200), nullable=False),
        sa.Column("leader_guest_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=30), server_default="ACTIVE", nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by_user_id", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outlet_id"], ["outlets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["leader_guest_id"], ["guests.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("outlet_id", "group_code", name="uq_group_code_outlet"),
    )
    op.create_index("ix_group_bookings_client_id", "group_bookings", ["client_id"])
    op.create_index("ix_group_bookings_outlet_id", "group_bookings", ["outlet_id"])

    # 2. Accompanying / Reservation Guests
    op.create_table(
        "reservation_guests",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=False),
        sa.Column("outlet_id", sa.BigInteger(), nullable=False),
        sa.Column("reservation_id", sa.BigInteger(), nullable=False),
        sa.Column("full_name", sa.String(length=200), nullable=False),
        sa.Column("phone", sa.String(length=50), nullable=True),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("id_type", sa.String(length=50), nullable=True),
        sa.Column("id_number", sa.String(length=100), nullable=True),
        sa.Column("id_document_url", sa.String(length=500), nullable=True),
        sa.Column("nationality", sa.String(length=80), nullable=True),
        sa.Column("passport_number", sa.String(length=80), nullable=True),
        sa.Column("visa_number", sa.String(length=80), nullable=True),
        sa.Column("arrival_date_in_india", sa.Date(), nullable=True),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outlet_id"], ["outlets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reservation_id"], ["reservations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_reservation_guests_reservation_id", "reservation_guests", ["reservation_id"])

    # 3. Dynamic Rate Calendar Overrides & Per-Night Reservation Rates
    op.create_table(
        "category_rate_overrides",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=False),
        sa.Column("outlet_id", sa.BigInteger(), nullable=False),
        sa.Column("category_id", sa.BigInteger(), nullable=False),
        sa.Column("rate_date", sa.Date(), nullable=False),
        sa.Column("rate", sa.Numeric(10, 2), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outlet_id"], ["outlets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["category_id"], ["room_categories.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("outlet_id", "category_id", "rate_date", name="uq_cat_rate_override_date"),
    )
    op.create_index("ix_cat_rate_override_lookup", "category_rate_overrides", ["outlet_id", "category_id", "rate_date"])

    op.create_table(
        "reservation_nightly_rates",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=False),
        sa.Column("outlet_id", sa.BigInteger(), nullable=False),
        sa.Column("reservation_id", sa.BigInteger(), nullable=False),
        sa.Column("stay_date", sa.Date(), nullable=False),
        sa.Column("rate", sa.Numeric(10, 2), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outlet_id"], ["outlets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reservation_id"], ["reservations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_reservation_nightly_rates_reservation_id", "reservation_nightly_rates", ["reservation_id"])

    # 4. Night Audits
    op.create_table(
        "night_audits",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("client_id", sa.BigInteger(), nullable=False),
        sa.Column("outlet_id", sa.BigInteger(), nullable=False),
        sa.Column("audit_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=30), server_default="COMPLETED", nullable=False),
        sa.Column("occupied_rooms", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("total_rooms", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("occupancy_pct", sa.Numeric(5, 2), server_default="0.00", nullable=False),
        sa.Column("room_revenue", sa.Numeric(12, 2), server_default="0.00", nullable=False),
        sa.Column("pos_revenue", sa.Numeric(12, 2), server_default="0.00", nullable=False),
        sa.Column("tax_revenue", sa.Numeric(12, 2), server_default="0.00", nullable=False),
        sa.Column("payments_collected", sa.Numeric(12, 2), server_default="0.00", nullable=False),
        sa.Column(
            "payment_breakdown",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("adr", sa.Numeric(10, 2), server_default="0.00", nullable=False),
        sa.Column("revpar", sa.Numeric(10, 2), server_default="0.00", nullable=False),
        sa.Column("no_shows_marked", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("overstays_extended", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("run_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["outlet_id"], ["outlets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("outlet_id", "audit_date", name="uq_night_audit_outlet_date"),
    )

    # 5. Outlet policy columns
    op.add_column("outlets", sa.Column("early_checkin_grace_mins", sa.Integer(), server_default="60", nullable=False))
    op.add_column("outlets", sa.Column("early_checkin_fee", sa.Numeric(10, 2), server_default="0.00", nullable=False))
    op.add_column("outlets", sa.Column("late_checkout_grace_mins", sa.Integer(), server_default="60", nullable=False))
    op.add_column("outlets", sa.Column("late_checkout_fee", sa.Numeric(10, 2), server_default="0.00", nullable=False))
    op.add_column("outlets", sa.Column("free_cancel_hours_before", sa.Integer(), server_default="24", nullable=False))
    op.add_column(
        "outlets", sa.Column("cancel_penalty_type", sa.String(length=30), server_default="NONE", nullable=False)
    )
    op.add_column(
        "outlets", sa.Column("cancel_penalty_value", sa.Numeric(10, 2), server_default="0.00", nullable=False)
    )
    op.add_column("outlets", sa.Column("last_night_audit_date", sa.Date(), nullable=True))

    # 6. RoomCategory extra-person/bed columns
    op.add_column("room_categories", sa.Column("base_adults", sa.Integer(), server_default="2", nullable=False))
    op.add_column("room_categories", sa.Column("max_extra_beds", sa.Integer(), server_default="0", nullable=False))
    op.add_column(
        "room_categories", sa.Column("extra_adult_charge", sa.Numeric(10, 2), server_default="0.00", nullable=False)
    )
    op.add_column(
        "room_categories", sa.Column("extra_child_charge", sa.Numeric(10, 2), server_default="0.00", nullable=False)
    )

    # 7. GuestFolio & FolioPayment extensions
    op.add_column(
        "guest_folios", sa.Column("folio_type", sa.String(length=30), server_default="PERSONAL", nullable=False)
    )
    op.add_column("guest_folios", sa.Column("company_name", sa.String(length=255), nullable=True))
    op.add_column("guest_folios", sa.Column("company_gstin", sa.String(length=32), nullable=True))
    op.add_column("guest_folios", sa.Column("discount_reason", sa.String(length=255), nullable=True))
    op.add_column(
        "folio_payments", sa.Column("transaction_type", sa.String(length=30), server_default="PAYMENT", nullable=False)
    )
    op.add_column("folio_payments", sa.Column("deposit_status", sa.String(length=30), nullable=True))

    # 8. Reservations: Group, OTA, Snapshot & WAITLISTED status
    op.add_column("reservations", sa.Column("group_id", sa.BigInteger(), nullable=True))
    op.add_column("reservations", sa.Column("ota_booking_ref", sa.String(length=100), nullable=True))
    op.add_column("reservations", sa.Column("ota_commission_pct", sa.Numeric(5, 2), nullable=True))
    op.add_column(
        "reservations",
        sa.Column("is_prepaid_by_ota", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column("reservations", sa.Column("guest_name_snapshot", sa.String(length=255), nullable=True))
    op.create_foreign_key(
        "fk_reservations_group_id", "reservations", "group_bookings", ["group_id"], ["id"], ondelete="SET NULL"
    )
    op.create_index("ix_reservations_group_id", "reservations", ["group_id"])

    op.drop_constraint("chk_reservation_status", "reservations", type_="check")
    op.create_check_constraint(
        "chk_reservation_status",
        "reservations",
        "status IN ('RESERVED','CHECKED_IN','CHECKED_OUT','CANCELLED','NO_SHOW','WAITLISTED')",
    )


def downgrade() -> None:
    op.drop_constraint("chk_reservation_status", "reservations", type_="check")
    op.create_check_constraint(
        "chk_reservation_status",
        "reservations",
        "status IN ('RESERVED','CHECKED_IN','CHECKED_OUT','CANCELLED','NO_SHOW')",
    )
    op.drop_index("ix_reservations_group_id", table_name="reservations")
    op.drop_constraint("fk_reservations_group_id", "reservations", type_="foreignkey")
    op.drop_column("reservations", "guest_name_snapshot")
    op.drop_column("reservations", "is_prepaid_by_ota")
    op.drop_column("reservations", "ota_commission_pct")
    op.drop_column("reservations", "ota_booking_ref")
    op.drop_column("reservations", "group_id")

    op.drop_column("folio_payments", "deposit_status")
    op.drop_column("folio_payments", "transaction_type")
    op.drop_column("guest_folios", "discount_reason")
    op.drop_column("guest_folios", "company_gstin")
    op.drop_column("guest_folios", "company_name")
    op.drop_column("guest_folios", "folio_type")

    op.drop_column("room_categories", "extra_child_charge")
    op.drop_column("room_categories", "extra_adult_charge")
    op.drop_column("room_categories", "max_extra_beds")
    op.drop_column("room_categories", "base_adults")

    op.drop_column("outlets", "last_night_audit_date")
    op.drop_column("outlets", "cancel_penalty_value")
    op.drop_column("outlets", "cancel_penalty_type")
    op.drop_column("outlets", "free_cancel_hours_before")
    op.drop_column("outlets", "late_checkout_fee")
    op.drop_column("outlets", "late_checkout_grace_mins")
    op.drop_column("outlets", "early_checkin_fee")
    op.drop_column("outlets", "early_checkin_grace_mins")

    op.drop_table("night_audits")
    op.drop_index("ix_reservation_nightly_rates_reservation_id", table_name="reservation_nightly_rates")
    op.drop_table("reservation_nightly_rates")
    op.drop_index("ix_cat_rate_override_lookup", table_name="category_rate_overrides")
    op.drop_table("category_rate_overrides")
    op.drop_index("ix_reservation_guests_reservation_id", table_name="reservation_guests")
    op.drop_table("reservation_guests")
    op.drop_index("ix_group_bookings_outlet_id", table_name="group_bookings")
    op.drop_index("ix_group_bookings_client_id", table_name="group_bookings")
    op.drop_table("group_bookings")

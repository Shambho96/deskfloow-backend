from datetime import date, datetime
from decimal import Decimal
from typing import Optional
from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, BigIntPK


class GroupBooking(Base):
    __tablename__ = "group_bookings"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    outlet_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("outlets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    group_code: Mapped[str] = mapped_column(String(50), nullable=False)
    group_name: Mapped[str] = mapped_column(String(200), nullable=False)
    leader_guest_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("guests.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(30), default="ACTIVE", nullable=False)  # ACTIVE, COMPLETED, CANCELLED
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)

    __table_args__ = (UniqueConstraint("outlet_id", "group_code", name="uq_group_code_outlet"),)


class ReservationGuest(Base):
    __tablename__ = "reservation_guests"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    outlet_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("outlets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    reservation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("reservations.id", ondelete="CASCADE"), nullable=False, index=True
    )

    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    phone: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    id_type: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    id_number: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    id_document_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    nationality: Mapped[Optional[str]] = mapped_column(String(80), default="Indian", nullable=True)
    passport_number: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    visa_number: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    arrival_date_in_india: Mapped[Optional[date]] = mapped_column(Date, nullable=True)


class CategoryRateOverride(Base):
    __tablename__ = "category_rate_overrides"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    outlet_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("outlets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    category_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("room_categories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    rate_date: Mapped[date] = mapped_column(Date, nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)

    __table_args__ = (
        UniqueConstraint("outlet_id", "category_id", "rate_date", name="uq_cat_rate_override_date"),
        Index("ix_cat_rate_override_lookup", "outlet_id", "category_id", "rate_date"),
    )


class ReservationNightlyRate(Base):
    __tablename__ = "reservation_nightly_rates"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    outlet_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("outlets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    reservation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("reservations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    stay_date: Mapped[date] = mapped_column(Date, nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)


class NightAudit(Base):
    __tablename__ = "night_audits"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("clients.id", ondelete="CASCADE"), nullable=False, index=True
    )
    outlet_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("outlets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    audit_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="COMPLETED", nullable=False)

    occupied_rooms: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    total_rooms: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    occupancy_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("0.00"), nullable=False)
    room_revenue: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    pos_revenue: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    tax_revenue: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    payments_collected: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    payment_breakdown: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    adr: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"), nullable=False)
    revpar: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"), nullable=False)
    no_shows_marked: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    overstays_extended: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    run_by_user_id: Mapped[Optional[int]] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, nullable=False)

    __table_args__ = (UniqueConstraint("outlet_id", "audit_date", name="uq_night_audit_outlet_date"),)

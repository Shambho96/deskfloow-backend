from datetime import date, time
from decimal import Decimal
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy import String, Boolean, BigInteger, ForeignKey, Integer, Time, Numeric, Date
from typing import Optional, TYPE_CHECKING
from app.db.base import Base

if TYPE_CHECKING:
    from app.models.client import Client


class Outlet(Base):
    __tablename__ = "outlets"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("clients.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    city: Mapped[str] = mapped_column(String(100), nullable=False)
    phone: Mapped[str] = mapped_column(String(50), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Booking time & housekeeping turnover buffer policy
    default_check_in_time: Mapped[time] = mapped_column(
        Time, default=time(12, 0), server_default="12:00:00", nullable=False
    )
    default_check_out_time: Mapped[time] = mapped_column(
        Time, default=time(11, 0), server_default="11:00:00", nullable=False
    )
    turnover_buffer_minutes: Mapped[int] = mapped_column(Integer, default=30, server_default="30", nullable=False)

    # Early check-in / late check-out fee rules, cancellation policy & Night Audit
    early_checkin_grace_mins: Mapped[int] = mapped_column(Integer, default=60, server_default="60", nullable=False)
    early_checkin_fee: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), default=Decimal("0.00"), server_default="0.00", nullable=False
    )
    late_checkout_grace_mins: Mapped[int] = mapped_column(Integer, default=60, server_default="60", nullable=False)
    late_checkout_fee: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), default=Decimal("0.00"), server_default="0.00", nullable=False
    )
    free_cancel_hours_before: Mapped[int] = mapped_column(Integer, default=24, server_default="24", nullable=False)
    cancel_penalty_type: Mapped[str] = mapped_column(
        String(30), default="NONE", server_default="NONE", nullable=False
    )  # NONE, FIRST_NIGHT, PERCENT, FULL
    cancel_penalty_value: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), default=Decimal("0.00"), server_default="0.00", nullable=False
    )
    last_night_audit_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)

    # Relationships
    client: Mapped["Client"] = relationship("Client", back_populates="outlets")

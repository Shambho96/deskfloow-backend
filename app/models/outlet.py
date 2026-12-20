from datetime import time
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy import String, Boolean, BigInteger, ForeignKey, Integer, Time
from typing import TYPE_CHECKING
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

    # Relationships
    client: Mapped["Client"] = relationship("Client", back_populates="outlets")

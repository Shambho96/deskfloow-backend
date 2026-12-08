from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base, BigIntPK


class HotelBudget(Base):
    __tablename__ = "hotel_budgets"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("clients.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    outlet_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("outlets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    fiscal_year: Mapped[int] = mapped_column(Integer, nullable=False)  # 2026 = Apr 2026 - Mar 2027
    dimension: Mapped[str] = mapped_column(String(30), nullable=False)  # OCCUPANCY | REVENUE | MARKET_SEGMENT | COVERS
    item_key: Mapped[str] = mapped_column(String(80), nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)  # 1..12 (calendar month)
    budget_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"), nullable=False)
    updated_by_user_id: Mapped[Optional[int]] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint(
            "outlet_id",
            "fiscal_year",
            "dimension",
            "item_key",
            "month",
            name="uq_hotel_budget_cell",
        ),
        CheckConstraint("month >= 1 AND month <= 12", name="chk_hotel_budget_month"),
        CheckConstraint(
            "dimension IN ('OCCUPANCY','REVENUE','MARKET_SEGMENT','COVERS')",
            name="chk_hotel_budget_dimension",
        ),
        Index("ix_hotel_budgets_lookup", "outlet_id", "dimension", "item_key", "fiscal_year"),
    )


class CustomBudgetMetric(Base):
    __tablename__ = "custom_budget_metrics"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("clients.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    outlet_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("outlets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    dimension: Mapped[str] = mapped_column(String(30), nullable=False)
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    __table_args__ = (UniqueConstraint("outlet_id", "dimension", "code", name="uq_custom_budget_metric"),)

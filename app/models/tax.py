from decimal import Decimal
from typing import Optional
from sqlalchemy import (
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base, BigIntPK


class OutletTaxSettings(Base):
    __tablename__ = "outlet_tax_settings"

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
        unique=True,
        index=True,
    )
    gstin: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    legal_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    state_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    is_specified_premises: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    show_cgst_sgst_split: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_tax_inclusive: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class OutletTaxRule(Base):
    __tablename__ = "outlet_tax_rules"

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
    charge_category: Mapped[str] = mapped_column(
        String(50), nullable=False
    )  # ROOM_CHARGE | FOOD_BEVERAGE | LAUNDRY | SPA | MINIBAR | MISC
    min_amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 2), nullable=True)
    max_amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 2), nullable=True)
    gst_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    sac_code: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    __table_args__ = (
        Index("ix_outlet_tax_rules_lookup", "outlet_id", "charge_category", "is_active"),
        UniqueConstraint(
            "outlet_id",
            "charge_category",
            "min_amount",
            "max_amount",
            name="uq_outlet_tax_rule_slab",
        ),
    )

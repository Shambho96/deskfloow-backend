from datetime import datetime, timezone
from decimal import Decimal
from typing import List, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, BigIntPK


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class PosMenuCategory(Base):
    __tablename__ = "pos_menu_categories"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    outlet_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("outlets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    icon: Mapped[str] = mapped_column(String(32), nullable=False, default="utensils")
    display_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )

    items: Mapped[List["PosMenuItem"]] = relationship(
        "PosMenuItem",
        back_populates="category",
        cascade="all, delete-orphan",
    )

    __table_args__ = (Index("ix_pos_menu_categories_outlet_order", "outlet_id", "display_order"),)


class PosMenuItem(Base):
    __tablename__ = "pos_menu_items"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    outlet_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("outlets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    category_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("pos_menu_categories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False, default=Decimal("5.00"))
    item_type: Mapped[str] = mapped_column(String(24), nullable=False, default="VEG")
    station: Mapped[str] = mapped_column(String(24), nullable=False, default="KITCHEN")
    prep_time_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    is_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    image_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )

    category: Mapped["PosMenuCategory"] = relationship("PosMenuCategory", back_populates="items")

    __table_args__ = (Index("ix_pos_menu_items_outlet_cat_order", "outlet_id", "category_id", "display_order"),)


class PosFloor(Base):
    __tablename__ = "pos_floors"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    outlet_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("outlets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    display_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )

    tables: Mapped[List["PosTable"]] = relationship(
        "PosTable",
        back_populates="floor",
        cascade="all, delete-orphan",
    )

    __table_args__ = (Index("ix_pos_floors_outlet_order", "outlet_id", "display_order"),)


class PosTable(Base):
    __tablename__ = "pos_tables"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    outlet_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("outlets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    floor_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("pos_floors.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    table_number: Mapped[str] = mapped_column(String(40), nullable=False)
    capacity: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="VACANT")
    current_order_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    current_order_number: Mapped[Optional[str]] = mapped_column(String(48), nullable=True)
    seated_guests: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    time_seated: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    active_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    display_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )

    floor: Mapped["PosFloor"] = relationship("PosFloor", back_populates="tables")

    __table_args__ = (Index("ix_pos_tables_outlet_floor_order", "outlet_id", "floor_id", "display_order"),)

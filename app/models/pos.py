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
from sqlalchemy.dialects.postgresql import JSONB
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


class PosOrder(Base):
    __tablename__ = "pos_orders"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    outlet_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("outlets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_number: Mapped[str] = mapped_column(String(48), nullable=False)
    channel: Mapped[str] = mapped_column(String(24), nullable=False, default="DINE_IN")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="NEW")

    table_id: Mapped[Optional[int]] = mapped_column(
        BigInteger,
        ForeignKey("pos_tables.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    table_number: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    reservation_id: Mapped[Optional[int]] = mapped_column(
        BigInteger,
        ForeignKey("reservations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    room_number: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    guest_name: Mapped[str] = mapped_column(String(120), nullable=False, default="Walk-in Guest")
    guest_phone: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    guest_tags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    seated_guests: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    server_user_id: Mapped[Optional[int]] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    server_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)

    subtotal: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    grand_total: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))

    payment_status: Mapped[str] = mapped_column(String(24), nullable=False, default="UNPAID")
    payment_method: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    folio_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    settled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    guest_received_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )

    items: Mapped[List["PosOrderItem"]] = relationship(
        "PosOrderItem",
        back_populates="order",
        cascade="all, delete-orphan",
    )
    kots: Mapped[List["PosKotTicket"]] = relationship(
        "PosKotTicket",
        back_populates="order",
        cascade="all, delete-orphan",
    )
    payments: Mapped[List["PosPayment"]] = relationship(
        "PosPayment",
        back_populates="order",
        cascade="all, delete-orphan",
    )

    __table_args__ = (Index("ix_pos_orders_outlet_status_created", "outlet_id", "status", "created_at"),)


class PosKotTicket(Base):
    __tablename__ = "pos_kot_tickets"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    outlet_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("outlets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kot_number: Mapped[str] = mapped_column(String(48), nullable=False)
    order_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("pos_orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_number: Mapped[str] = mapped_column(String(48), nullable=False)
    order_channel: Mapped[str] = mapped_column(String(24), nullable=False, default="DINE_IN")
    station: Mapped[str] = mapped_column(String(24), nullable=False, default="KITCHEN")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="NEW")

    table_number: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    room_number: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    guest_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    guest_tags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    dispatched_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)

    order: Mapped["PosOrder"] = relationship("PosOrder", back_populates="kots")
    items: Mapped[List["PosOrderItem"]] = relationship("PosOrderItem", back_populates="kot")

    __table_args__ = (Index("ix_pos_kot_tickets_outlet_status", "outlet_id", "status", "station"),)


class PosOrderItem(Base):
    __tablename__ = "pos_order_items"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("pos_orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kot_id: Mapped[Optional[int]] = mapped_column(
        BigInteger,
        ForeignKey("pos_kot_tickets.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    menu_item_id: Mapped[Optional[int]] = mapped_column(
        BigInteger,
        ForeignKey("pos_menu_items.id", ondelete="SET NULL"),
        nullable=True,
    )
    item_name: Mapped[str] = mapped_column(String(160), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False, default=Decimal("5.00"))
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    special_instructions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    item_type: Mapped[str] = mapped_column(String(24), nullable=False, default="VEG")
    station: Mapped[str] = mapped_column(String(24), nullable=False, default="KITCHEN")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    kot_number: Mapped[Optional[str]] = mapped_column(String(48), nullable=True)

    order: Mapped["PosOrder"] = relationship("PosOrder", back_populates="items")
    kot: Mapped[Optional["PosKotTicket"]] = relationship("PosKotTicket", back_populates="items")


class PosPayment(Base):
    __tablename__ = "pos_payments"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    outlet_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("outlets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("pos_orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    payment_method: Mapped[str] = mapped_column(String(24), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    reference_number: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    received_by_user_id: Mapped[Optional[int]] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)

    order: Mapped["PosOrder"] = relationship("PosOrder", back_populates="payments")

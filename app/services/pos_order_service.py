from collections import defaultdict
from datetime import date, datetime, time, timezone
from decimal import Decimal
import secrets
from typing import Any, Dict, List, Optional

from sqlalchemy import and_, case, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.pos_ws import broadcast_pos_event
from app.models.folio import GuestFolio
from app.models.pos import PosKotTicket, PosMenuItem, PosOrder, PosOrderItem, PosPayment, PosTable
from app.models.reservation import Reservation
from app.services.operations.folio_service import add_folio_charge

VALID_CHANNELS = {"DINE_IN", "ROOM_SERVICE", "TAKEAWAY", "GUEST_QR"}
VALID_KOT_STATUSES = {"NEW", "IN_PROGRESS", "READY", "DISPATCHED"}
VALID_PAYMENT_METHODS = {"CASH", "CARD", "UPI", "ROOM_FOLIO", "COMPLIMENTARY"}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _generate_code(prefix: str) -> str:
    now = _utc_now()
    return f"{prefix}-{now.strftime('%H%M%S')}-{str(now.microsecond)[:3]}{secrets.token_hex(1).upper()}"


async def get_pos_orders(
    db: AsyncSession,
    outlet_id: int,
    include_settled: bool = False,
) -> List[PosOrder]:
    stmt = select(PosOrder).options(selectinload(PosOrder.items)).where(PosOrder.outlet_id == outlet_id)
    if not include_settled:
        stmt = stmt.where(PosOrder.status.notin_(["BILLED", "CANCELLED"]))
    return list((await db.execute(stmt.order_by(PosOrder.created_at.desc(), PosOrder.id.desc()))).scalars().all())


async def get_pos_kots(
    db: AsyncSession,
    outlet_id: int,
    include_dispatched: bool = False,
) -> List[PosKotTicket]:
    stmt = select(PosKotTicket).options(selectinload(PosKotTicket.items)).where(PosKotTicket.outlet_id == outlet_id)
    if not include_dispatched:
        stmt = stmt.where(PosKotTicket.status != "DISPATCHED")
    return list(
        (await db.execute(stmt.order_by(PosKotTicket.created_at.desc(), PosKotTicket.id.desc()))).scalars().all()
    )


async def fire_pos_order(
    db: AsyncSession,
    outlet_id: int,
    channel: str,
    items: List[Dict[str, Any]],
    table_id: Optional[int] = None,
    reservation_id: Optional[int] = None,
    room_number: Optional[str] = None,
    guest_name: Optional[str] = None,
    guest_phone: Optional[str] = None,
    guest_tags: Optional[List[str]] = None,
    seated_guests: Optional[int] = None,
    notes: Optional[str] = None,
    server_user_id: Optional[int] = None,
    server_name: Optional[str] = None,
) -> PosOrder:
    if not items:
        raise ValueError("Cannot fire an empty order.")

    norm_channel = (channel or "DINE_IN").strip().upper()
    if norm_channel not in VALID_CHANNELS:
        raise ValueError(f"Invalid POS channel: {norm_channel}")

    menu_ids = list({int(it["menu_item_id"]) for it in items})
    menu_rows = (
        (
            await db.execute(
                select(PosMenuItem).where(
                    PosMenuItem.outlet_id == outlet_id,
                    PosMenuItem.id.in_(menu_ids),
                    PosMenuItem.is_active,
                )
            )
        )
        .scalars()
        .all()
    )
    menu_map = {int(m.id): m for m in menu_rows}
    for mid in menu_ids:
        if mid not in menu_map:
            raise ValueError(f"Menu item #{mid} not found for this outlet.")
        if not menu_map[mid].is_available:
            raise ValueError(f"'{menu_map[mid].name}' is currently 86 Out of Stock.")

    target_table: Optional[PosTable] = None
    if norm_channel == "DINE_IN":
        if not table_id:
            raise ValueError("Please select a table for Dine-In orders.")
        target_table = (
            await db.execute(
                select(PosTable).where(
                    PosTable.id == table_id,
                    PosTable.outlet_id == outlet_id,
                    PosTable.is_active,
                )
            )
        ).scalar_one_or_none()
        if not target_table:
            raise ValueError("Selected table not found for this outlet.")

    linked_res: Optional[Reservation] = None
    if reservation_id:
        linked_res = (
            await db.execute(
                select(Reservation)
                .options(selectinload(Reservation.guest), selectinload(Reservation.room))
                .where(
                    Reservation.id == reservation_id,
                    Reservation.outlet_id == outlet_id,
                    Reservation.status == "CHECKED_IN",
                )
            )
        ).scalar_one_or_none()
        if not linked_res:
            raise ValueError("Checked-in reservation not found for this outlet.")

    resolved_room = room_number or (linked_res.room.room_number if linked_res and linked_res.room else None)
    resolved_guest_name = (
        (guest_name or "").strip()
        or (
            f"{linked_res.guest.first_name} {linked_res.guest.last_name}".strip()
            if linked_res and linked_res.guest
            else ""
        )
        or (f"Table {target_table.table_number}" if target_table else "Walk-in Guest")
    )
    resolved_phone = (guest_phone or "").strip() or (
        linked_res.guest.phone if linked_res and linked_res.guest else None
    )
    resolved_tags = list(guest_tags or [])
    if linked_res and not resolved_tags:
        if linked_res.guest and linked_res.guest.vip_status and linked_res.guest.vip_status != "STANDARD":
            resolved_tags.append(linked_res.guest.vip_status)
        if isinstance(linked_res.special_requests, list):
            resolved_tags.extend(linked_res.special_requests[:2])

    # Check if DINE_IN table already has an open running order
    order: Optional[PosOrder] = None
    if target_table and target_table.current_order_id:
        order = (
            await db.execute(
                select(PosOrder)
                .options(selectinload(PosOrder.items))
                .where(
                    PosOrder.id == target_table.current_order_id,
                    PosOrder.outlet_id == outlet_id,
                    PosOrder.payment_status == "UNPAID",
                    PosOrder.status != "CANCELLED",
                )
            )
        ).scalar_one_or_none()

    add_subtotal = Decimal("0.00")
    add_tax = Decimal("0.00")
    prepared_items: List[Dict[str, Any]] = []
    for raw in items:
        qty = max(1, int(raw.get("quantity", 1)))
        menu = menu_map[int(raw["menu_item_id"])]
        unit_price = Decimal(str(menu.price))
        tax_rate = Decimal(str(menu.tax_rate))
        line_sub = (unit_price * qty).quantize(Decimal("0.01"))
        line_tax = (line_sub * tax_rate / Decimal("100")).quantize(Decimal("0.01"))
        add_subtotal += line_sub
        add_tax += line_tax
        prepared_items.append(
            {
                "menu": menu,
                "qty": qty,
                "unit_price": unit_price,
                "tax_rate": tax_rate,
                "line_tax": line_tax,
                "line_total": line_sub + line_tax,
                "notes": (raw.get("notes") or "").strip() or None,
            }
        )

    if order is None:
        order = PosOrder(
            outlet_id=outlet_id,
            order_number=_generate_code("ORD"),
            channel=norm_channel,
            status="NEW",
            table_id=target_table.id if target_table else None,
            table_number=target_table.table_number if target_table else None,
            reservation_id=linked_res.id if linked_res else None,
            room_number=resolved_room,
            guest_name=resolved_guest_name,
            guest_phone=resolved_phone,
            guest_tags=resolved_tags,
            seated_guests=seated_guests,
            server_user_id=server_user_id,
            server_name=server_name or "POS Staff",
            subtotal=add_subtotal,
            tax_amount=add_tax,
            discount_amount=Decimal("0.00"),
            grand_total=add_subtotal + add_tax,
            payment_status="UNPAID",
            notes=(notes or "").strip() or None,
        )
        db.add(order)
        await db.flush()
    else:
        order.subtotal = Decimal(str(order.subtotal)) + add_subtotal
        order.tax_amount = Decimal(str(order.tax_amount)) + add_tax
        order.grand_total = order.subtotal + order.tax_amount - Decimal(str(order.discount_amount))
        if linked_res and not order.reservation_id:
            order.reservation_id = linked_res.id
            order.room_number = resolved_room
            order.guest_name = resolved_guest_name
            order.guest_phone = resolved_phone
        if notes:
            order.notes = f"{order.notes} | {notes}".strip(" |") if order.notes else notes

    # Group newly fired items by Kitchen Station -> 1 KOT per station
    by_station: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for entry in prepared_items:
        by_station[entry["menu"].station].append(entry)

    created_kots: List[PosKotTicket] = []
    for station, station_entries in by_station.items():
        kot = PosKotTicket(
            outlet_id=outlet_id,
            kot_number=_generate_code("KOT"),
            order_id=order.id,
            order_number=order.order_number,
            order_channel=order.channel,
            station=station,
            status="NEW",
            table_number=order.table_number,
            room_number=order.room_number,
            guest_name=order.guest_name,
            guest_tags=order.guest_tags,
            notes=(notes or "").strip() or None,
        )
        db.add(kot)
        await db.flush()
        created_kots.append(kot)

        for entry in station_entries:
            menu = entry["menu"]
            db.add(
                PosOrderItem(
                    order_id=order.id,
                    kot_id=kot.id,
                    menu_item_id=menu.id,
                    item_name=menu.name,
                    quantity=entry["qty"],
                    unit_price=entry["unit_price"],
                    tax_rate=entry["tax_rate"],
                    tax_amount=entry["line_tax"],
                    total_amount=entry["line_total"],
                    special_instructions=entry["notes"],
                    item_type=menu.item_type,
                    station=menu.station,
                    status="PENDING",
                    kot_number=kot.kot_number,
                )
            )

    if target_table:
        target_table.status = "OCCUPIED"
        target_table.current_order_id = order.id
        target_table.current_order_number = order.order_number
        target_table.active_total = order.grand_total
        target_table.seated_guests = seated_guests or target_table.seated_guests or 2
        if target_table.time_seated is None:
            target_table.time_seated = _utc_now()

    await db.commit()
    await broadcast_pos_event(
        outlet_id,
        "KOT_CREATED",
        {
            "orderId": int(order.id),
            "orderNumber": order.order_number,
            "channel": order.channel,
            "kotNumbers": [k.kot_number for k in created_kots],
        },
    )

    reloaded = (
        await db.execute(select(PosOrder).options(selectinload(PosOrder.items)).where(PosOrder.id == order.id))
    ).scalar_one()
    return reloaded


async def update_pos_kot_status(
    db: AsyncSession,
    outlet_id: int,
    kot_id: int,
    next_status: str,
) -> PosKotTicket:
    norm_status = (next_status or "").strip().upper()
    if norm_status not in VALID_KOT_STATUSES:
        raise ValueError(f"Invalid KOT status: {norm_status}")

    kot = (
        await db.execute(
            select(PosKotTicket)
            .options(selectinload(PosKotTicket.items))
            .where(PosKotTicket.id == kot_id, PosKotTicket.outlet_id == outlet_id)
        )
    ).scalar_one_or_none()
    if not kot:
        raise ValueError("KOT ticket not found for this outlet.")

    kot.status = norm_status
    item_status_map = {
        "NEW": "PENDING",
        "IN_PROGRESS": "COOKING",
        "READY": "READY",
        "DISPATCHED": "SERVED",
    }
    for it in kot.items:
        it.status = item_status_map[norm_status]
    if norm_status == "DISPATCHED":
        kot.dispatched_at = _utc_now()

    order = (await db.execute(select(PosOrder).where(PosOrder.id == kot.order_id))).scalar_one_or_none()
    if order and order.status not in ("BILLED", "CANCELLED"):
        kot_rank = {"NEW": 0, "IN_PROGRESS": 1, "READY": 2, "DISPATCHED": 3}
        order_status_map = {
            "NEW": "NEW",
            "IN_PROGRESS": "PREPARING",
            "READY": "READY",
            "DISPATCHED": "SERVED",
        }
        all_kot_statuses = (
            (await db.execute(select(PosKotTicket.status).where(PosKotTicket.order_id == order.id))).scalars().all()
        )
        if all_kot_statuses:
            least_advanced = min(all_kot_statuses, key=lambda s: kot_rank.get(s, 0))
            order.status = order_status_map.get(least_advanced, order_status_map[norm_status])
        else:
            order.status = order_status_map[norm_status]

    await db.commit()
    await broadcast_pos_event(outlet_id, "KOT_UPDATED", {"kotId": int(kot.id), "status": norm_status})
    return (
        await db.execute(
            select(PosKotTicket).options(selectinload(PosKotTicket.items)).where(PosKotTicket.id == kot.id)
        )
    ).scalar_one()


async def settle_pos_order(
    db: AsyncSession,
    outlet_id: int,
    order_id: int,
    payment_method: str,
    user_id: int,
    reference_number: Optional[str] = None,
    discount_amount: float = 0.0,
) -> PosOrder:
    norm_method = (payment_method or "").strip().upper()
    if norm_method not in VALID_PAYMENT_METHODS:
        raise ValueError(f"Invalid payment method: {norm_method}")

    order = (
        await db.execute(
            select(PosOrder)
            .options(selectinload(PosOrder.items))
            .where(PosOrder.id == order_id, PosOrder.outlet_id == outlet_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not order:
        raise ValueError("POS order not found for this outlet.")
    if order.status == "CANCELLED":
        raise ValueError("Cannot settle a cancelled POS order.")
    if order.payment_status in ("PAID", "POSTED_TO_ROOM"):
        return order

    disc = max(Decimal("0.00"), Decimal(str(round(discount_amount, 2))))
    orig_sub = Decimal(str(order.subtotal))
    orig_tax = Decimal(str(order.tax_amount))
    orig_gross = orig_sub + orig_tax
    net_total = max(Decimal("0.00"), orig_gross - disc)
    order.discount_amount = disc
    order.grand_total = net_total

    if norm_method == "ROOM_FOLIO":
        if not order.reservation_id:
            raise ValueError("Room Folio billing requires a checked-in hotel reservation.")
        folio = (
            await db.execute(
                select(GuestFolio).where(
                    GuestFolio.reservation_id == order.reservation_id,
                    GuestFolio.outlet_id == outlet_id,
                    GuestFolio.status.notin_(["VOID", "CANCELLED"]),
                )
            )
        ).scalar_one_or_none()
        if not folio:
            raise ValueError("Active guest folio not found for this reservation.")

        if net_total > Decimal("0.00"):
            from app.services.tax_service import is_outlet_tax_inclusive

            tax_inclusive = await is_outlet_tax_inclusive(db, outlet_id)
            if orig_gross > Decimal("0.00") and orig_sub > Decimal("0.00"):
                ratio = net_total / orig_gross
                discounted_sub = (orig_sub * ratio).quantize(Decimal("0.01"))
                if discounted_sub <= Decimal("0.00"):
                    discounted_sub = net_total
                    discounted_tax = Decimal("0.00")
                else:
                    discounted_tax = max(Decimal("0.00"), net_total - discounted_sub)
                eff_tax_rate = min(99.99, max(0.0, round(float(discounted_tax / discounted_sub * 100), 2)))
            else:
                discounted_sub = net_total
                eff_tax_rate = 0.0
            # In tax-inclusive mode, add_folio_charge extracts GST from unit_price, so pass gross net_total
            charge_unit_price = float(net_total) if tax_inclusive else float(discounted_sub)
            await add_folio_charge(
                db,
                int(folio.client_id),
                outlet_id,
                user_id,
                {
                    "folio_id": int(folio.id),
                    "charge_category": "FOOD_BEVERAGE",
                    "description": (
                        f"POS Order #{order.order_number} ({order.channel.replace('_', ' ')})"
                        f" - Room {order.room_number or ''} • {order.guest_name}"
                    ).strip(),
                    "quantity": 1,
                    "unit_price": charge_unit_price,
                    "tax_rate": eff_tax_rate,
                },
                _commit=False,
            )
        order.payment_status = "POSTED_TO_ROOM"
        order.folio_id = folio.id
    else:
        db.add(
            PosPayment(
                outlet_id=outlet_id,
                order_id=order.id,
                payment_method=norm_method,
                amount=net_total,
                reference_number=(reference_number or "").strip() or None,
                received_by_user_id=user_id,
            )
        )
        order.payment_status = "PAID"

    order.payment_method = norm_method
    order.status = "BILLED"
    order.settled_at = _utc_now()

    if order.table_id:
        tbl = (await db.execute(select(PosTable).where(PosTable.id == order.table_id))).scalar_one_or_none()
        if tbl:
            tbl.status = "CLEANING"
            tbl.current_order_id = None
            tbl.current_order_number = None
            tbl.seated_guests = None
            tbl.time_seated = None
            tbl.active_total = Decimal("0.00")

    await db.commit()
    await broadcast_pos_event(
        outlet_id,
        "ORDER_SETTLED",
        {"orderId": int(order.id), "paymentStatus": order.payment_status, "tableId": order.table_id},
    )
    return (
        await db.execute(select(PosOrder).options(selectinload(PosOrder.items)).where(PosOrder.id == order.id))
    ).scalar_one()


async def get_pos_order_history(
    db: AsyncSession,
    outlet_id: int,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    channel: Optional[str] = None,
    status: Optional[str] = None,
    payment_method: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    conditions = [PosOrder.outlet_id == outlet_id]

    if from_date and from_date.strip():
        try:
            d_from = date.fromisoformat(from_date.strip()[:10])
            conditions.append(PosOrder.created_at >= datetime.combine(d_from, time.min, tzinfo=timezone.utc))
        except ValueError:
            pass
    if to_date and to_date.strip():
        try:
            d_to = date.fromisoformat(to_date.strip()[:10])
            conditions.append(PosOrder.created_at <= datetime.combine(d_to, time.max, tzinfo=timezone.utc))
        except ValueError:
            pass

    norm_channel = (channel or "").strip().upper()
    if norm_channel and norm_channel != "ALL":
        conditions.append(PosOrder.channel == norm_channel)

    norm_status = (status or "").strip().upper()
    if norm_status and norm_status != "ALL":
        if norm_status == "ON_THE_WAY":
            conditions.append(
                and_(
                    PosOrder.status == "SERVED",
                    PosOrder.guest_received_at.is_(None),
                    PosOrder.channel.in_(["GUEST_QR", "ROOM_SERVICE"]),
                )
            )
        elif norm_status == "SERVED":
            conditions.append(
                or_(
                    PosOrder.guest_received_at.is_not(None),
                    and_(
                        PosOrder.status == "SERVED",
                        PosOrder.channel.notin_(["GUEST_QR", "ROOM_SERVICE"]),
                    ),
                )
            )
        else:
            conditions.append(PosOrder.status == norm_status)

    norm_pay = (payment_method or "").strip().upper()
    if norm_pay and norm_pay != "ALL":
        if norm_pay == "UNPAID":
            conditions.append(PosOrder.payment_status == "UNPAID")
        else:
            conditions.append(PosOrder.payment_method == norm_pay)

    clean_q = (search or "").strip()
    if clean_q:
        pat = f"%{clean_q}%"
        item_match = exists(
            select(PosOrderItem.id).where(
                PosOrderItem.order_id == PosOrder.id,
                PosOrderItem.item_name.ilike(pat),
            )
        )
        conditions.append(
            or_(
                PosOrder.order_number.ilike(pat),
                PosOrder.guest_name.ilike(pat),
                PosOrder.guest_phone.ilike(pat),
                PosOrder.room_number.ilike(pat),
                PosOrder.table_number.ilike(pat),
                item_match,
            )
        )

    where_clause = and_(*conditions)
    agg_stmt = select(
        func.count(PosOrder.id),
        func.coalesce(
            func.sum(case((PosOrder.status != "CANCELLED", PosOrder.grand_total), else_=Decimal("0.00"))),
            Decimal("0.00"),
        ),
        func.coalesce(
            func.sum(
                case(
                    (
                        and_(PosOrder.status != "CANCELLED", PosOrder.payment_status == "POSTED_TO_ROOM"),
                        PosOrder.grand_total,
                    ),
                    else_=Decimal("0.00"),
                )
            ),
            Decimal("0.00"),
        ),
        func.coalesce(
            func.sum(
                case(
                    (
                        and_(PosOrder.status != "CANCELLED", PosOrder.payment_status == "PAID"),
                        PosOrder.grand_total,
                    ),
                    else_=Decimal("0.00"),
                )
            ),
            Decimal("0.00"),
        ),
        func.coalesce(
            func.sum(
                case(
                    (
                        and_(PosOrder.status != "CANCELLED", PosOrder.payment_status == "UNPAID"),
                        PosOrder.grand_total,
                    ),
                    else_=Decimal("0.00"),
                )
            ),
            Decimal("0.00"),
        ),
    ).where(where_clause)

    agg_row = (await db.execute(agg_stmt)).one()
    total_count = int(agg_row[0] or 0)
    safe_limit = min(max(1, int(limit)), 200)
    safe_offset = max(0, int(offset))

    rows = (
        (
            await db.execute(
                select(PosOrder)
                .options(selectinload(PosOrder.items))
                .where(where_clause)
                .order_by(PosOrder.created_at.desc(), PosOrder.id.desc())
                .limit(safe_limit)
                .offset(safe_offset)
            )
        )
        .scalars()
        .all()
    )

    return {
        "orders": list(rows),
        "total_count": total_count,
        "has_more": (safe_offset + len(rows)) < total_count,
        "summary": {
            "total_orders": total_count,
            "total_revenue": float(agg_row[1] or 0),
            "room_folio_total": float(agg_row[2] or 0),
            "direct_paid_total": float(agg_row[3] or 0),
            "unpaid_amount": float(agg_row[4] or 0),
        },
    }

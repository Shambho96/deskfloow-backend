from datetime import datetime, timezone
import secrets
from typing import Any, Dict, List, Optional

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.pos_ws import broadcast_pos_event
from app.models.pos import PosMenuCategory, PosMenuItem, PosOrder
from app.models.reservation import Reservation
from app.services.pos_order_service import fire_pos_order


async def ensure_pos_order_token(db: AsyncSession, reservation: Reservation) -> str:
    if reservation.pos_order_token:
        return reservation.pos_order_token
    token = secrets.token_urlsafe(24)
    reservation.pos_order_token = token
    await db.flush()
    return token


async def _find_checked_in_reservation_by_token(db: AsyncSession, token: str) -> Reservation:
    clean = (token or "").strip()
    if not clean:
        raise ValueError("Missing guest order token.")
    res = (
        await db.execute(
            select(Reservation)
            .options(selectinload(Reservation.guest), selectinload(Reservation.room))
            .where(
                or_(
                    Reservation.pos_order_token == clean,
                    Reservation.registration_token == clean,
                )
            )
        )
    ).scalar_one_or_none()
    if not res:
        raise ValueError("Invalid room service link.")
    if res.status != "CHECKED_IN":
        raise ValueError("Room service ordering is only active while checked in.")
    return res


async def get_guest_qr_menu(db: AsyncSession, token: str) -> Dict[str, Any]:
    res = await _find_checked_in_reservation_by_token(db, token)
    outlet_id = int(res.outlet_id)

    categories = (
        (
            await db.execute(
                select(PosMenuCategory)
                .where(PosMenuCategory.outlet_id == outlet_id, PosMenuCategory.is_active)
                .order_by(PosMenuCategory.display_order, PosMenuCategory.id)
            )
        )
        .scalars()
        .all()
    )
    items = (
        (
            await db.execute(
                select(PosMenuItem)
                .where(
                    PosMenuItem.outlet_id == outlet_id,
                    PosMenuItem.is_active,
                    PosMenuItem.is_available,
                )
                .order_by(PosMenuItem.display_order, PosMenuItem.id)
            )
        )
        .scalars()
        .all()
    )
    cat_names = {int(c.id): c.name for c in categories}
    active_orders = (
        (
            await db.execute(
                select(PosOrder)
                .options(selectinload(PosOrder.items))
                .where(
                    PosOrder.outlet_id == outlet_id,
                    PosOrder.reservation_id == res.id,
                    PosOrder.status != "CANCELLED",
                )
                .order_by(PosOrder.created_at.desc(), PosOrder.id.desc())
                .limit(5)
            )
        )
        .scalars()
        .all()
    )
    guest_name = f"{res.guest.first_name} {res.guest.last_name}".strip() if res.guest else "In-House Guest"
    return {
        "outlet_id": outlet_id,
        "reservation_id": int(res.id),
        "room_number": res.room.room_number if res.room else "Room",
        "guest_name": guest_name,
        "categories": list(categories),
        "items": list(items),
        "category_names": cat_names,
        "active_orders": list(active_orders),
    }


async def place_guest_qr_order(
    db: AsyncSession,
    token: str,
    items: List[Dict[str, Any]],
    notes: Optional[str] = None,
) -> PosOrder:
    res = await _find_checked_in_reservation_by_token(db, token)
    return await fire_pos_order(
        db=db,
        outlet_id=int(res.outlet_id),
        channel="GUEST_QR",
        items=items,
        reservation_id=int(res.id),
        room_number=res.room.room_number if res.room else None,
        notes=notes,
        server_name="Guest QR / WhatsApp",
    )


async def confirm_guest_qr_order_received(
    db: AsyncSession,
    token: str,
    order_id: int,
) -> PosOrder:
    res = await _find_checked_in_reservation_by_token(db, token)
    order = (
        await db.execute(
            select(PosOrder)
            .options(selectinload(PosOrder.items))
            .where(
                PosOrder.id == order_id,
                PosOrder.outlet_id == res.outlet_id,
                PosOrder.reservation_id == res.id,
            )
        )
    ).scalar_one_or_none()
    if not order:
        raise ValueError("Order not found for your stay.")
    if not order.guest_received_at:
        order.guest_received_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(order)
        await broadcast_pos_event(
            int(res.outlet_id),
            "KOT_UPDATED",
            {"orderId": int(order.id), "guestReceivedAt": order.guest_received_at.isoformat()},
        )
    return order

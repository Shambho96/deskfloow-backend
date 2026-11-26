from datetime import datetime, date
from decimal import Decimal
from typing import Optional, Dict, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_, not_
from sqlalchemy.orm import selectinload

from app.models.room import Room
from app.models.guest import Guest
from app.models.reservation import Reservation
from app.models.folio import GuestFolio, FolioLineItem, FolioPayment
from app.models.housekeeping import HousekeepingTask
from app.models.audit_log import OperationalAuditLog
from app.services.idempotency_service import (
    check_or_lock_idempotency,
    finalize_idempotency,
)
from app.services.operations.common import (
    generate_random_code,
    calculate_gst_tax_rate,
    ensure_target_audience_columns,
)


async def validate_room_availability(
    session: AsyncSession,
    outlet_id: int,
    room_id: int,
    check_in: date,
    check_out: date,
    exclude_reservation_id: Optional[int] = None,
) -> bool:
    """Pessimistic concurrency lock check for double-booking prevention."""
    stmt = select(Reservation.id).where(
        Reservation.outlet_id == outlet_id,
        Reservation.room_id == room_id,
        Reservation.status.in_(["RESERVED", "CHECKED_IN"]),
        not_(
            or_(
                Reservation.check_out_date <= check_in,
                Reservation.check_in_date >= check_out,
            )
        ),
    )
    if exclude_reservation_id:
        stmt = stmt.where(Reservation.id != exclude_reservation_id)

    # Pessimistic write lock on conflicting rows
    stmt = stmt.with_for_update()
    result = await session.execute(stmt)
    conflict = result.scalars().first()
    return conflict is None


async def get_reservation_with_relations(session: AsyncSession, res_id: int) -> Reservation:
    """Eager loads reservation along with guest, room, and category for Strawberry GraphQL serialization."""
    stmt = (
        select(Reservation)
        .where(Reservation.id == res_id)
        .options(
            selectinload(Reservation.guest),
            selectinload(Reservation.room),
            selectinload(Reservation.category),
        )
    )
    result = await session.execute(stmt)
    res = result.scalars().first()
    if not res:
        raise ValueError(f"Reservation ID {res_id} not found.")
    return res


async def create_reservation(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    user_id: Optional[int],
    data: Dict[str, Any],
) -> Reservation:
    """
    Creates a new reservation with double-booking lock, automatic guest profile,
    open folio initialization, and optional advance payment.
    """
    await ensure_target_audience_columns(session)

    idempotency_key = data.get("idempotency_key")
    saved_response, is_new = await check_or_lock_idempotency(
        session, client_id, outlet_id, idempotency_key, "createReservation", data
    )
    if not is_new and saved_response:
        res_id = saved_response.get("reservation_id")
        existing = await session.get(
            Reservation,
            res_id,
            options=[selectinload(Reservation.guest), selectinload(Reservation.room)],
        )
        if existing:
            return existing

    check_in = data["check_in_date"]
    check_out = data["check_out_date"]
    if check_out <= check_in:
        raise ValueError("Check-out date must be after check-in date.")

    room_id = data.get("room_id")
    if room_id:
        is_avail = await validate_room_availability(session, outlet_id, room_id, check_in, check_out)
        if not is_avail:
            raise ValueError(f"Room is already reserved for the selected stay dates ({check_in} to {check_out}).")

    # Target audience & origin metadata
    dob_val = None
    if data.get("date_of_birth"):
        try:
            dob_val = datetime.strptime(str(data["date_of_birth"]).strip(), "%Y-%m-%d").date()
        except Exception:
            dob_val = None
    city_val = (data.get("city") or "").strip() or None
    state_val = (data.get("state") or "").strip() or None
    purpose_val = (data.get("purpose_of_visit") or "").strip().upper() or None

    # 1. Get or create guest
    guest_id = data.get("guest_id")
    if not guest_id:
        phone = (data.get("guest_phone") or "").strip()
        first_name = (data.get("guest_first_name") or "").strip() or "Guest"
        last_name = (data.get("guest_last_name") or "").strip() or "-"
        raw_email = (data.get("guest_email") or "").strip()
        email = raw_email if raw_email else None

        g_stmt = select(Guest).where(Guest.client_id == client_id, Guest.phone == phone)
        g_res = await session.execute(g_stmt)
        guest = g_res.scalars().first()

        if not guest:
            guest = Guest(
                client_id=client_id,
                outlet_id=outlet_id,
                first_name=first_name,
                last_name=last_name,
                phone=phone,
                email=email,
                id_type=data.get("id_type"),
                id_number=data.get("id_number"),
                tags=data.get("special_requests") or [],
                date_of_birth=dob_val,
                city=city_val,
                state=state_val,
                purpose_of_visit=purpose_val,
            )
            session.add(guest)
            await session.flush()
        else:
            if not guest.outlet_id:
                guest.outlet_id = outlet_id
            if data.get("id_type"):
                guest.id_type = data["id_type"]
            if data.get("id_number"):
                guest.id_number = data["id_number"]
            if dob_val:
                guest.date_of_birth = dob_val
            if city_val:
                guest.city = city_val
            if state_val:
                guest.state = state_val
            if purpose_val:
                guest.purpose_of_visit = purpose_val
            if data.get("special_requests"):
                existing_tags = list(guest.tags or [])
                for req in data["special_requests"]:
                    if req not in existing_tags:
                        existing_tags.append(str(req))
                guest.tags = existing_tags
            await session.flush()
        guest_id = guest.id
    else:
        guest = await session.get(Guest, guest_id)
        if not guest:
            raise ValueError(f"Guest ID {guest_id} not found.")

    # 2. Rate & Tax calculation
    category_id = data["category_id"]
    rate_per_night = Decimal(str(data.get("rate_per_night", "1500.00")))
    nights = max(1, (check_out - check_in).days)
    total_room_charges = rate_per_night * nights
    tax_rate = calculate_gst_tax_rate(rate_per_night)
    tax_amount = round(total_room_charges * (tax_rate / Decimal("100.00")), 2)
    grand_total = total_room_charges + tax_amount

    # 3. Direct booking source: WALKIN, DIRECT, WHATSAPP, WEBSITE, OTHER
    booking_source = data.get("booking_source", "WALKIN").upper()
    if booking_source not in ["WALKIN", "DIRECT", "WHATSAPP", "WEBSITE", "OTHER"]:
        booking_source = "WALKIN"

    # 4. Insert Reservation
    reservation_code = generate_random_code("RES")
    res = Reservation(
        reservation_code=reservation_code,
        client_id=client_id,
        outlet_id=outlet_id,
        guest_id=guest_id,
        room_id=room_id,
        category_id=category_id,
        check_in_date=check_in,
        check_out_date=check_out,
        eta=data.get("eta"),
        status="RESERVED",
        booking_source=booking_source,
        purpose_of_visit=purpose_val,
        adults_count=data.get("adults_count", 1),
        children_count=data.get("children_count", 0),
        special_requests=data.get("special_requests") or [],
        rate_per_night=rate_per_night,
        total_room_charges=total_room_charges,
        tax_amount=tax_amount,
        grand_total=grand_total,
        paid_amount=Decimal("0.00"),
        idempotency_key=idempotency_key,
    )
    session.add(res)
    await session.flush()

    # 5. Automatically Initialize Guest Folio
    folio_number = generate_random_code("FOL")
    folio = GuestFolio(
        folio_number=folio_number,
        client_id=client_id,
        outlet_id=outlet_id,
        reservation_id=res.id,
        guest_id=guest_id,
        status="OPEN",
        subtotal=total_room_charges,
        tax_total=tax_amount,
        grand_total=grand_total,
        paid_amount=Decimal("0.00"),
        balance_due=grand_total,
    )
    session.add(folio)
    await session.flush()

    # Post Nightly Room Charge Line Item
    line_item = FolioLineItem(
        client_id=client_id,
        outlet_id=outlet_id,
        folio_id=folio.id,
        charge_category="ROOM_CHARGE",
        description=f"Room Tariff ({nights} night{'s' if nights > 1 else ''} @ ₹{rate_per_night}/nt)",
        unit_price=rate_per_night,
        quantity=nights,
        tax_rate=tax_rate,
        tax_amount=tax_amount,
        total_amount=grand_total,
        posted_by_user_id=user_id,
    )
    session.add(line_item)

    # 6. Optional Advance Payment
    advance_amount = Decimal(str(data.get("advance_payment", "0.00")))
    if advance_amount > Decimal("0.00"):
        payment = FolioPayment(
            client_id=client_id,
            outlet_id=outlet_id,
            folio_id=folio.id,
            amount=advance_amount,
            payment_method=data.get("payment_method", "CASH").upper(),
            transaction_ref=data.get("transaction_ref"),
            receipt_number=generate_random_code("RCP"),
            received_by_user_id=user_id,
        )
        session.add(payment)
        folio.paid_amount += advance_amount
        folio.balance_due = max(Decimal("0.00"), folio.grand_total - folio.paid_amount)
        res.paid_amount += advance_amount

    await session.flush()

    # Finalize Idempotency
    await finalize_idempotency(
        session,
        client_id,
        idempotency_key,
        201,
        {
            "reservation_id": res.id,
            "reservation_code": res.reservation_code,
            "folio_id": folio.id,
        },
    )

    # Audit Log
    audit = OperationalAuditLog(
        client_id=client_id,
        outlet_id=outlet_id,
        action="CREATE_RESERVATION",
        entity_type="RESERVATION",
        entity_id=res.id,
        new_state={
            "code": res.reservation_code,
            "room_id": room_id,
            "source": booking_source,
            "total": float(grand_total),
        },
        performed_by_user_id=user_id,
    )
    session.add(audit)
    await session.commit()

    # Reload fresh with all relationships eagerly loaded
    return await get_reservation_with_relations(session, res.id)


async def check_in_guest(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    user_id: Optional[int],
) -> Reservation:
    """1-Click Guest Check-In with state machine idempotency."""
    res = await session.get(
        Reservation,
        reservation_id,
        options=[selectinload(Reservation.guest), selectinload(Reservation.room)],
    )
    if not res or res.client_id != client_id or res.outlet_id != outlet_id:
        raise ValueError("Reservation not found.")

    # Idempotent safety: if already checked in, return current state
    if res.status == "CHECKED_IN":
        return res

    res.status = "CHECKED_IN"
    res.actual_check_in_time = datetime.utcnow()

    # Update assigned room to OCCUPIED
    if res.room:
        res.room.status = "OCCUPIED"

    audit = OperationalAuditLog(
        client_id=client_id,
        outlet_id=outlet_id,
        action="CHECK_IN",
        entity_type="RESERVATION",
        entity_id=res.id,
        notes=f"Guest checked into Room #{res.room.room_number if res.room else 'Unallocated'}",
        performed_by_user_id=user_id,
    )
    session.add(audit)
    await session.commit()
    return await get_reservation_with_relations(session, res.id)


async def check_out_guest(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    user_id: Optional[int],
) -> Reservation:
    """1-Click Guest Check-Out, closes folio, switches room to CLEANING, and creates housekeeping task."""
    res = await session.get(
        Reservation,
        reservation_id,
        options=[
            selectinload(Reservation.guest),
            selectinload(Reservation.room),
            selectinload(Reservation.folios),
        ],
    )
    if not res or res.client_id != client_id or res.outlet_id != outlet_id:
        raise ValueError("Reservation not found.")

    if res.status == "CHECKED_OUT":
        return res

    res.status = "CHECKED_OUT"
    res.actual_check_out_time = datetime.utcnow()

    # Settle folios
    for f in res.folios:
        if f.status == "OPEN":
            f.status = "SETTLED"
            f.closed_at = datetime.utcnow()
            f.closed_by_user_id = user_id

    # Switch room to dirty and dispatch housekeeping
    if res.room:
        res.room.status = "CLEANING"
        hk_task = HousekeepingTask(
            client_id=client_id,
            outlet_id=outlet_id,
            room_id=res.room.id,
            task_type="DEPARTURE_CLEAN",
            priority="NORMAL",
            status="PENDING",
            room_status_before="DIRTY",
            room_status_after="CLEAN",
            notes=f"Auto-dispatched turnover after check-out of {res.guest.full_name}",
        )
        session.add(hk_task)

    audit = OperationalAuditLog(
        client_id=client_id,
        outlet_id=outlet_id,
        action="CHECK_OUT",
        entity_type="RESERVATION",
        entity_id=res.id,
        performed_by_user_id=user_id,
    )
    session.add(audit)
    await session.commit()
    return await get_reservation_with_relations(session, res.id)


async def reassign_room(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    new_room_id: int,
    user_id: Optional[int],
) -> Reservation:
    """Moves reservation to a new room with double-booking check."""
    res = await session.get(Reservation, reservation_id, options=[selectinload(Reservation.room)])
    if not res or res.client_id != client_id or res.outlet_id != outlet_id:
        raise ValueError("Reservation not found.")

    is_avail = await validate_room_availability(
        session,
        outlet_id,
        new_room_id,
        res.check_in_date,
        res.check_out_date,
        exclude_reservation_id=res.id,
    )
    if not is_avail:
        raise ValueError("Target room is occupied or reserved for the stay period.")

    old_room_id = res.room_id
    res.room_id = new_room_id

    # If guest is in-house, release old room and occupy new room
    if res.status == "CHECKED_IN":
        if old_room_id:
            old_r = await session.get(Room, old_room_id)
            if old_r:
                old_r.status = "CLEANING"
        new_r = await session.get(Room, new_room_id)
        if new_r:
            new_r.status = "OCCUPIED"

    audit = OperationalAuditLog(
        client_id=client_id,
        outlet_id=outlet_id,
        action="ROOM_REASSIGN",
        entity_type="RESERVATION",
        entity_id=res.id,
        notes=f"Reassigned from Room ID {old_room_id} to Room ID {new_room_id}",
        performed_by_user_id=user_id,
    )
    session.add(audit)
    await session.commit()
    return await get_reservation_with_relations(session, res.id)

from datetime import datetime, date, timedelta
from decimal import Decimal
from typing import Optional, Dict, Any, List
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_, not_, func
from sqlalchemy.orm import selectinload

from app.models.room import Room
from app.models.room_category import RoomCategory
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
    """Locks target Room row to prevent phantom-read double-booking and checks overlapping stays."""
    room_stmt = (
        select(Room).where(Room.id == room_id, Room.outlet_id == outlet_id, Room.is_active == True).with_for_update()
    )
    room = (await session.execute(room_stmt)).scalars().first()
    if not room:
        raise ValueError("Selected room does not belong to this property or is inactive.")
    if room.status in ("OOO", "MAINTENANCE"):
        raise ValueError(f"Room #{room.room_number} is currently under maintenance.")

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

    stmt = stmt.with_for_update()
    result = await session.execute(stmt)
    conflict = result.scalars().first()
    return conflict is None


async def validate_category_availability(
    session: AsyncSession,
    outlet_id: int,
    category_id: int,
    check_in: date,
    check_out: date,
    exclude_reservation_id: Optional[int] = None,
) -> int:
    """
    Locks the RoomCategory row and verifies at least 1 room in the category is available
    for every night in [check_in, check_out). Returns minimum available room count across nights.
    """
    cat_stmt = (
        select(RoomCategory)
        .where(RoomCategory.id == category_id, RoomCategory.outlet_id == outlet_id)
        .with_for_update()
    )
    cat_res = await session.execute(cat_stmt)
    category = cat_res.scalars().first()
    if not category:
        raise ValueError(f"Room category #{category_id} not found.")

    rooms_stmt = select(func.count(Room.id)).where(
        Room.outlet_id == outlet_id,
        Room.category_id == category_id,
        Room.is_active == True,
        Room.status.notin_(["OOO", "MAINTENANCE"]),
    )
    total_rooms = int((await session.execute(rooms_stmt)).scalar() or 0)
    if total_rooms <= 0:
        raise ValueError(f"No active rooms configured in {category.name}.")

    res_stmt = select(Reservation.check_in_date, Reservation.check_out_date).where(
        Reservation.outlet_id == outlet_id,
        Reservation.category_id == category_id,
        Reservation.status.in_(["RESERVED", "CHECKED_IN"]),
        not_(
            or_(
                Reservation.check_out_date <= check_in,
                Reservation.check_in_date >= check_out,
            )
        ),
    )
    if exclude_reservation_id:
        res_stmt = res_stmt.where(Reservation.id != exclude_reservation_id)
    overlapping = (await session.execute(res_stmt)).all()

    min_available = total_rooms
    curr = check_in
    while curr < check_out:
        booked_tonight = sum(1 for r in overlapping if r.check_in_date <= curr < r.check_out_date)
        avail = total_rooms - booked_tonight
        if avail <= 0:
            raise ValueError(f"All {total_rooms} {category.name} rooms are booked on {curr.isoformat()}.")
        if avail < min_available:
            min_available = avail
        curr += timedelta(days=1)

    return min_available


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
    if not is_new and saved_response is not None:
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

    category_id = data["category_id"]
    await validate_category_availability(session, outlet_id, category_id, check_in, check_out)

    room_id = data.get("room_id")
    if room_id:
        is_avail = await validate_room_availability(session, outlet_id, room_id, check_in, check_out)
        if not is_avail:
            raise ValueError(f"Room is already reserved for the selected stay dates ({check_in} to {check_out}).")
        room_obj = await session.get(Room, room_id)
        if room_obj and room_obj.category_id and room_obj.category_id != category_id:
            raise ValueError("Selected room does not belong to the selected room category.")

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
        if not guest or guest.client_id != client_id:
            raise ValueError(f"Guest ID {guest_id} not found.")

    # 2. Rate & Tax calculation
    category_id = data["category_id"]
    raw_rate = data.get("rate_per_night")
    if raw_rate is None:
        cat_obj = await session.get(RoomCategory, category_id)
        rate_per_night = Decimal(str(cat_obj.base_price)) if cat_obj else Decimal("1500.00")
    else:
        rate_per_night = Decimal(str(raw_rate))
    if rate_per_night < Decimal("0.00"):
        raise ValueError("Room rate per night cannot be negative.")
    advance_val = Decimal(str(data.get("advance_payment") or "0.00"))
    if advance_val < Decimal("0.00"):
        raise ValueError("Advance payment cannot be negative.")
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
        reservation_notes=(data.get("reservation_notes") or "").strip() or None,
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
    room_id: Optional[int] = None,
) -> Reservation:
    """1-Click Guest Check-In with optional physical room allotment if unassigned."""
    stmt = (
        select(Reservation)
        .options(selectinload(Reservation.guest), selectinload(Reservation.room))
        .where(Reservation.id == reservation_id)
        .with_for_update()
    )
    res = (await session.execute(stmt)).scalars().first()
    if not res or res.client_id != client_id or res.outlet_id != outlet_id:
        raise ValueError("Reservation not found.")

    # Idempotent safety: if already checked in, return current state
    if res.status == "CHECKED_IN":
        return res
    if res.status != "RESERVED":
        raise ValueError(f"Cannot check in a {res.status.lower()} reservation.")

    # If reservation has no room assigned yet, assign the provided room_id (with collision check)
    if res.room_id is None:
        if room_id is None:
            raise ValueError("Please assign a physical room before checking in this guest.")
        is_avail = await validate_room_availability(
            session,
            outlet_id,
            room_id,
            res.check_in_date,
            res.check_out_date,
            exclude_reservation_id=res.id,
        )
        if not is_avail:
            raise ValueError("Selected room is already occupied or reserved for these stay dates.")
        target_room = (
            (await session.execute(select(Room).where(Room.id == room_id).with_for_update())).scalars().first()
        )
        if not target_room or target_room.outlet_id != outlet_id or not target_room.is_active:
            raise ValueError("Selected room does not belong to this property.")
        if target_room.status in ("OOO", "MAINTENANCE", "OCCUPIED"):
            raise ValueError(f"Room #{target_room.room_number} is currently {target_room.status}.")
        res.room_id = room_id
        res.room = target_room
    else:
        assigned_room = (
            (await session.execute(select(Room).where(Room.id == res.room_id).with_for_update())).scalars().first()
        )
        if assigned_room:
            if assigned_room.status in ("OOO", "MAINTENANCE", "OCCUPIED"):
                raise ValueError(f"Assigned Room #{assigned_room.room_number} is currently {assigned_room.status}.")
            res.room = assigned_room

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
    """1-Click Guest Check-Out, closes paid folios, switches room to CLEANING, and creates housekeeping task."""
    stmt = (
        select(Reservation)
        .options(
            selectinload(Reservation.guest),
            selectinload(Reservation.room),
            selectinload(Reservation.folios),
        )
        .where(Reservation.id == reservation_id)
        .with_for_update()
    )
    res = (await session.execute(stmt)).scalars().first()
    if not res or res.client_id != client_id or res.outlet_id != outlet_id:
        raise ValueError("Reservation not found.")

    if res.status == "CHECKED_OUT":
        return res
    if res.status != "CHECKED_IN":
        raise ValueError(f"Only checked-in reservations can be checked out (current status: {res.status}).")

    res.status = "CHECKED_OUT"
    res.actual_check_out_time = datetime.utcnow()

    # Settle only fully-paid folios; keep unpaid folios OPEN so balance_due remains collectable
    for f in res.folios:
        if f.status == "OPEN" and (f.balance_due or Decimal("0.00")) <= Decimal("0.00"):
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
    stmt = (
        select(Reservation)
        .options(selectinload(Reservation.room))
        .where(Reservation.id == reservation_id)
        .with_for_update()
    )
    res = (await session.execute(stmt)).scalars().first()
    if not res or res.client_id != client_id or res.outlet_id != outlet_id:
        raise ValueError("Reservation not found.")
    if res.status not in ("RESERVED", "CHECKED_IN"):
        raise ValueError(f"Cannot reassign room for a {res.status.lower()} reservation.")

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

    new_r = (
        (
            await session.execute(
                select(Room).where(Room.id == new_room_id, Room.outlet_id == outlet_id).with_for_update()
            )
        )
        .scalars()
        .first()
    )
    if not new_r or not new_r.is_active:
        raise ValueError("Target room does not belong to this property or is inactive.")

    old_room_id = res.room_id
    res.room_id = new_room_id
    if new_r.category_id and new_r.category_id != res.category_id:
        await validate_category_availability(
            session,
            outlet_id,
            new_r.category_id,
            res.check_in_date,
            res.check_out_date,
            exclude_reservation_id=res.id,
        )
        res.category_id = new_r.category_id

    # If guest is in-house, release old room and occupy new room
    if res.status == "CHECKED_IN":
        if old_room_id and old_room_id != new_room_id:
            old_r = (
                (await session.execute(select(Room).where(Room.id == old_room_id).with_for_update())).scalars().first()
            )
            if old_r:
                old_r.status = "CLEANING"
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


async def update_reservation_tags_notes(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    special_requests: Optional[List[str]] = None,
    reservation_notes: Optional[str] = None,
) -> Reservation:
    """Updates reservation tags (special_requests) and internal front-desk notes."""
    await ensure_target_audience_columns(session)
    res = await session.get(Reservation, reservation_id)
    if not res or res.client_id != client_id or res.outlet_id != outlet_id:
        raise ValueError("Reservation not found.")

    if special_requests is not None:
        res.special_requests = [str(t).strip() for t in special_requests if str(t).strip()]
    if reservation_notes is not None:
        res.reservation_notes = reservation_notes.strip() or None

    await session.commit()
    return await get_reservation_with_relations(session, res.id)


async def update_reservation(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    user_id: Optional[int],
    data: Dict[str, Any],
) -> Reservation:
    """Updates reservation guest, stay dates, category, room allotment, pricing, tags, and notes."""
    await ensure_target_audience_columns(session)
    res = (
        (
            await session.execute(
                select(Reservation)
                .options(
                    selectinload(Reservation.guest),
                    selectinload(Reservation.room),
                    selectinload(Reservation.category),
                    selectinload(Reservation.folios).selectinload(GuestFolio.line_items),
                )
                .where(Reservation.id == reservation_id)
                .with_for_update()
            )
        )
        .scalars()
        .first()
    )
    if not res or res.client_id != client_id or res.outlet_id != outlet_id:
        raise ValueError("Reservation not found.")

    if res.status in ("CHECKED_OUT", "CANCELLED", "NO_SHOW"):
        raise ValueError(f"Cannot edit a {res.status.lower()} reservation.")

    new_check_in = data.get("check_in_date") or res.check_in_date
    new_check_out = data.get("check_out_date") or res.check_out_date
    if new_check_out <= new_check_in:
        raise ValueError("Check-out date must be after check-in date.")

    old_category_id = res.category_id
    new_category_id = data.get("category_id") or res.category_id
    category = await session.get(RoomCategory, new_category_id)
    if not category or category.outlet_id != outlet_id:
        raise ValueError("Invalid room category.")

    # Handle physical room change / clear before category availability check
    clear_room = bool(data.get("clear_room"))
    target_room_id = res.room_id
    if clear_room:
        if res.status == "CHECKED_IN":
            raise ValueError("Cannot unassign room for a checked-in guest.")
        target_room_id = None
    elif data.get("room_id") is not None:
        target_room_id = int(data["room_id"])

    if target_room_id is not None and (
        target_room_id != res.room_id or new_check_in != res.check_in_date or new_check_out != res.check_out_date
    ):
        target_room = (
            (
                await session.execute(
                    select(Room).where(Room.id == target_room_id, Room.outlet_id == outlet_id).with_for_update()
                )
            )
            .scalars()
            .first()
        )
        if not target_room or not target_room.is_active:
            raise ValueError("Selected room does not belong to this property.")
        if target_room.category_id is not None and target_room.category_id != new_category_id:
            new_category_id = target_room.category_id
            category = await session.get(RoomCategory, new_category_id) or category
        is_avail = await validate_room_availability(
            session,
            outlet_id,
            target_room_id,
            new_check_in,
            new_check_out,
            exclude_reservation_id=res.id,
        )
        if not is_avail:
            raise ValueError("Selected room is occupied or reserved for these stay dates.")

        if res.status == "CHECKED_IN" and target_room_id != res.room_id:
            if res.room_id:
                old_r = (
                    (await session.execute(select(Room).where(Room.id == res.room_id).with_for_update()))
                    .scalars()
                    .first()
                )
                if old_r:
                    old_r.status = "CLEANING"
            target_room.status = "OCCUPIED"

    dates_or_category_changed = (
        new_check_in != res.check_in_date or new_check_out != res.check_out_date or new_category_id != old_category_id
    )

    if dates_or_category_changed and res.status in ("RESERVED", "CHECKED_IN"):
        avail_cat = await validate_category_availability(
            session,
            outlet_id,
            new_category_id,
            new_check_in,
            new_check_out,
            exclude_reservation_id=res.id,
        )
        if not avail_cat:
            raise ValueError(f"No rooms available in {category.name} for {new_check_in} to {new_check_out}.")

    res.room_id = target_room_id
    res.category_id = new_category_id
    res.check_in_date = new_check_in
    res.check_out_date = new_check_out

    # Update Guest Fields
    guest = res.guest
    if guest:
        if data.get("guest_first_name") is not None:
            guest.first_name = data["guest_first_name"].strip() or guest.first_name
        if data.get("guest_last_name") is not None:
            guest.last_name = data["guest_last_name"].strip()
        if data.get("guest_phone") is not None and data["guest_phone"].strip():
            guest.phone = data["guest_phone"].strip()
        if "guest_email" in data and data["guest_email"] is not None:
            guest.email = data["guest_email"].strip() or None
        if "id_type" in data and data["id_type"] is not None:
            guest.id_type = data["id_type"].strip() or None
        if "id_number" in data and data["id_number"] is not None:
            guest.id_number = data["id_number"].strip() or None
        if "city" in data and data["city"] is not None:
            guest.city = data["city"].strip() or None
        if "state" in data and data["state"] is not None:
            guest.state = data["state"].strip() or None
        if "date_of_birth" in data and data["date_of_birth"] is not None:
            dob_str = data["date_of_birth"].strip()
            if dob_str:
                try:
                    guest.date_of_birth = datetime.strptime(dob_str, "%Y-%m-%d").date()
                except ValueError:
                    pass
            else:
                guest.date_of_birth = None
        if data.get("purpose_of_visit") is not None:
            guest.purpose_of_visit = data["purpose_of_visit"].strip() or None

    # Update Stay Metadata
    if data.get("booking_source") is not None:
        src = str(data["booking_source"]).upper()
        if src in ["WALKIN", "DIRECT", "WHATSAPP", "WEBSITE", "OTHER"]:
            res.booking_source = src
    if data.get("purpose_of_visit") is not None:
        res.purpose_of_visit = data["purpose_of_visit"].strip() or None
    if data.get("adults_count") is not None:
        res.adults_count = max(1, int(data["adults_count"]))
    if data.get("children_count") is not None:
        res.children_count = max(0, int(data["children_count"]))
    if "eta" in data and data["eta"] is not None:
        res.eta = data["eta"].strip() or None
    if data.get("special_requests") is not None:
        res.special_requests = [str(t).strip() for t in data["special_requests"] if str(t).strip()]
    if "reservation_notes" in data and data["reservation_notes"] is not None:
        res.reservation_notes = data["reservation_notes"].strip() or None

    # Recompute Tariff & Sync Open/Settled Folio
    nights = max(1, (new_check_out - new_check_in).days)
    if data.get("rate_per_night") is not None:
        rate_per_night = Decimal(str(data["rate_per_night"]))
    elif new_category_id != old_category_id:
        rate_per_night = Decimal(str(category.base_price))
    else:
        rate_per_night = res.rate_per_night

    if rate_per_night < Decimal("0.00"):
        raise ValueError("Room rate per night cannot be negative.")

    total_room_charges = rate_per_night * nights
    tax_rate = calculate_gst_tax_rate(rate_per_night)
    tax_amount = round((total_room_charges * tax_rate) / Decimal("100.00"), 2)
    room_grand_total = total_room_charges + tax_amount

    res.rate_per_night = rate_per_night
    res.total_room_charges = total_room_charges
    res.tax_amount = tax_amount
    res.grand_total = room_grand_total

    for folio in res.folios:
        if folio.status in ("OPEN", "SETTLED"):
            room_item = next(
                (li for li in folio.line_items if li.charge_category == "ROOM_CHARGE"),
                None,
            )
            if room_item:
                room_item.description = (
                    f"Room Tariff ({nights} night{'s' if nights > 1 else ''} @ ₹{rate_per_night}/nt)"
                )
                room_item.unit_price = rate_per_night
                room_item.quantity = nights
                room_item.tax_rate = tax_rate
                room_item.tax_amount = tax_amount
                room_item.total_amount = room_grand_total

            other_items = [li for li in folio.line_items if li.charge_category != "ROOM_CHARGE"]
            extra_sub = sum((li.unit_price * li.quantity for li in other_items), Decimal("0.00"))
            extra_tax = sum((li.tax_amount for li in other_items), Decimal("0.00"))
            folio.subtotal = total_room_charges + extra_sub
            folio.tax_total = tax_amount + extra_tax
            discount_amt = folio.discount_amount or Decimal("0.00")
            folio.grand_total = max(Decimal("0.00"), folio.subtotal + folio.tax_total - discount_amt)
            folio.balance_due = max(Decimal("0.00"), folio.grand_total - folio.paid_amount)
            if folio.balance_due > Decimal("0.00") and folio.status == "SETTLED":
                folio.status = "OPEN"
                folio.closed_at = None
                folio.closed_by_user_id = None
            elif folio.balance_due == Decimal("0.00"):
                folio.status = "SETTLED"
            break

    audit = OperationalAuditLog(
        client_id=client_id,
        outlet_id=outlet_id,
        action="UPDATE_RESERVATION",
        entity_type="RESERVATION",
        entity_id=res.id,
        new_state={
            "category_id": res.category_id,
            "room_id": res.room_id,
            "check_in": str(res.check_in_date),
            "check_out": str(res.check_out_date),
            "grand_total": float(res.grand_total),
        },
        performed_by_user_id=user_id,
    )
    session.add(audit)
    await session.commit()
    return await get_reservation_with_relations(session, res.id)

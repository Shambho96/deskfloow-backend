"""Comprehensive PMS Extensions Service:
- Waitlist Promotion & Cancellation Matching (MISSING-14)
- Accompanying Guests / Form C (MISSING-05)
- Folio Discounts, Security Deposits, Refunds & Company B2B GSTIN (MISSING-06, 07, 08)
- Dynamic Rate Calendar & Nightly Rate Breakdown (MISSING-03)
- Group / Multi-Room Bookings (MISSING-01)
- Night Audit Preview, Execution & Immutable History (MISSING-11)
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.audit_log import OperationalAuditLog
from app.models.folio import FolioLineItem, FolioPayment, GuestFolio
from app.models.guest import Guest
from app.models.housekeeping import MaintenanceTicket
from app.models.outlet import Outlet
from app.models.pms_extensions import (
    CategoryRateOverride,
    GroupBooking,
    NightAudit,
    ReservationGuest,
    ReservationNightlyRate,
)
from app.models.pos import PosOrder
from app.models.reservation import Reservation
from app.models.room import Room
from app.models.room_category import RoomCategory
from app.services.operations.common import (
    ACTIVE_STAY_STATUSES,
    BookingError,
    ZERO,
    business_today,
    generate_random_code,
    money,
    utc_now,
)


# ─── 1. WAITLIST MATCHING & PROMOTION (MISSING-14) ─────────────────────────────


async def find_waitlist_matches(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    category_id: int,
    check_in_date: date,
    check_out_date: date,
) -> List[Reservation]:
    """Finds waitlisted reservations whose category & date range overlap a newly freed room/slot."""
    stmt = (
        select(Reservation)
        .options(selectinload(Reservation.guest), selectinload(Reservation.category))
        .where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            Reservation.category_id == category_id,
            Reservation.status == "WAITLISTED",
            Reservation.check_in_date < check_out_date,
            Reservation.check_out_date > check_in_date,
        )
        .order_by(Reservation.id.asc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def promote_waitlisted_reservation(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    user_id: Optional[int],
    room_id: Optional[int] = None,
) -> Reservation:
    """Promotes a WAITLISTED reservation into RESERVED after verifying live room/category availability."""
    from app.services.operations import reservation_service as rs

    res = (
        (
            await session.execute(
                select(Reservation)
                .options(
                    selectinload(Reservation.guest),
                    selectinload(Reservation.category),
                    selectinload(Reservation.folios).selectinload(GuestFolio.line_items),
                )
                .where(
                    Reservation.id == reservation_id,
                    Reservation.client_id == client_id,
                    Reservation.outlet_id == outlet_id,
                )
                .with_for_update(of=Reservation)
            )
        )
        .scalars()
        .first()
    )
    if not res:
        raise BookingError("Waitlisted reservation not found.", "RESERVATION_NOT_FOUND")
    if res.status != "WAITLISTED":
        raise BookingError(f"Reservation is not waitlisted (status: {res.status}).", "INVALID_STATUS")

    target_room_id = room_id if room_id is not None else res.room_id
    if target_room_id is not None:
        ok = await rs.validate_room_availability(
            session,
            outlet_id,
            target_room_id,
            res.check_in_date,
            res.check_out_date,
            exclude_reservation_id=res.id,
            is_shared_booking=bool(res.is_shared_booking),
            check_in_time=res.check_in_time,
            check_out_time=res.check_out_time,
        )
        if not ok:
            raise BookingError("Selected room is not available for the waitlisted dates/times.", "ROOM_UNAVAILABLE")
        res.room_id = target_room_id
    else:
        cat_ok = await rs.validate_category_availability(
            session,
            outlet_id,
            res.category_id,
            res.check_in_date,
            res.check_out_date,
            exclude_reservation_id=res.id,
            is_shared_booking=bool(res.is_shared_booking),
            check_in_time=res.check_in_time,
            check_out_time=res.check_out_time,
        )
        if not cat_ok:
            raise BookingError("Category is still sold out for these dates/times.", "CATEGORY_SOLD_OUT")

    res.status = "RESERVED"
    session.add(
        OperationalAuditLog(
            client_id=client_id,
            outlet_id=outlet_id,
            performed_by_user_id=user_id,
            entity_type="RESERVATION",
            entity_id=res.id,
            action="WAITLIST_PROMOTED",
            notes=f"Promoted waitlisted booking {res.reservation_code} to RESERVED.",
        )
    )
    await session.commit()
    return await rs.get_reservation_with_relations(session, res.id)


# ─── 2. ACCOMPANYING GUESTS (MISSING-05) ───────────────────────────────────────


async def list_reservation_guests(
    session: AsyncSession, client_id: int, outlet_id: int, reservation_id: int
) -> List[ReservationGuest]:
    stmt = (
        select(ReservationGuest)
        .where(
            ReservationGuest.client_id == client_id,
            ReservationGuest.outlet_id == outlet_id,
            ReservationGuest.reservation_id == reservation_id,
        )
        .order_by(ReservationGuest.is_primary.desc(), ReservationGuest.id.asc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def add_reservation_guest(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    data: Dict[str, Any],
) -> ReservationGuest:
    res = (
        (
            await session.execute(
                select(Reservation).where(
                    Reservation.id == reservation_id,
                    Reservation.client_id == client_id,
                    Reservation.outlet_id == outlet_id,
                )
            )
        )
        .scalars()
        .first()
    )
    if not res:
        raise BookingError("Reservation not found.", "RESERVATION_NOT_FOUND")

    full_name = (data.get("full_name") or "").strip()
    if not full_name:
        raise BookingError("Accompanying guest name is required.", "INVALID_INPUT")

    co_guest = ReservationGuest(
        client_id=client_id,
        outlet_id=outlet_id,
        reservation_id=reservation_id,
        full_name=full_name[:200],
        phone=(data.get("phone") or "").strip() or None,
        is_primary=bool(data.get("is_primary", False)),
        id_type=(data.get("id_type") or "").strip() or None,
        id_number=(data.get("id_number") or "").strip() or None,
        id_document_url=(data.get("id_document_url") or "").strip() or None,
        nationality=(data.get("nationality") or "Indian").strip()[:80],
        passport_number=(data.get("passport_number") or "").strip() or None,
        visa_number=(data.get("visa_number") or "").strip() or None,
        arrival_date_in_india=data.get("arrival_date_in_india"),
    )
    session.add(co_guest)
    await session.commit()
    await session.refresh(co_guest)
    return co_guest


async def remove_reservation_guest(session: AsyncSession, client_id: int, outlet_id: int, guest_record_id: int) -> bool:
    rec = (
        (
            await session.execute(
                select(ReservationGuest).where(
                    ReservationGuest.id == guest_record_id,
                    ReservationGuest.client_id == client_id,
                    ReservationGuest.outlet_id == outlet_id,
                )
            )
        )
        .scalars()
        .first()
    )
    if not rec:
        raise BookingError("Guest record not found.", "NOT_FOUND")
    await session.delete(rec)
    await session.commit()
    return True


# ─── 3. FOLIO DISCOUNTS, REFUNDS, DEPOSITS & B2B GSTIN (MISSING-06, 07, 08) ────


async def apply_folio_discount(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    user_id: Optional[int],
    folio_id: int,
    discount_type: str,
    value: Decimal,
    reason: str,
) -> GuestFolio:
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise BookingError("A reason is required to apply a folio discount.", "INVALID_INPUT")

    folio = (
        (
            await session.execute(
                select(GuestFolio)
                .options(selectinload(GuestFolio.line_items), selectinload(GuestFolio.payments))
                .where(GuestFolio.id == folio_id, GuestFolio.client_id == client_id, GuestFolio.outlet_id == outlet_id)
                .with_for_update(of=GuestFolio)
            )
        )
        .scalars()
        .first()
    )
    if not folio:
        raise BookingError("Folio not found.", "FOLIO_NOT_FOUND")

    val = money(value)
    if val < ZERO:
        raise BookingError("Discount cannot be negative.", "INVALID_AMOUNT")

    dtype = (discount_type or "AMOUNT").upper()
    gross_before_discount = money(folio.subtotal + folio.tax_total)
    if dtype == "PERCENT":
        if val > Decimal("100.00"):
            raise BookingError("Discount percentage cannot exceed 100%.", "INVALID_AMOUNT")
        discount_amt = money(gross_before_discount * val / Decimal("100.00"))
    else:
        discount_amt = val

    if discount_amt > gross_before_discount:
        raise BookingError("Discount cannot exceed total folio charges.", "INVALID_AMOUNT")

    folio.discount_amount = discount_amt
    folio.discount_reason = clean_reason[:255]
    folio.grand_total = money(max(ZERO, gross_before_discount - discount_amt))
    folio.balance_due = money(max(ZERO, folio.grand_total - folio.paid_amount))
    folio.status = "SETTLED" if folio.balance_due == ZERO and folio.paid_amount >= folio.grand_total else "OPEN"

    res = (
        await session.execute(select(Reservation).where(Reservation.id == folio.reservation_id))
    ).scalar_one_or_none()
    if res:
        res.grand_total = folio.grand_total

    session.add(
        OperationalAuditLog(
            client_id=client_id,
            outlet_id=outlet_id,
            performed_by_user_id=user_id,
            entity_type="FOLIO",
            entity_id=folio.id,
            action="FOLIO_DISCOUNT",
            notes=f"Applied {dtype} discount of ₹{discount_amt}: {clean_reason}",
        )
    )
    await session.commit()
    return (
        (
            await session.execute(
                select(GuestFolio)
                .options(selectinload(GuestFolio.line_items), selectinload(GuestFolio.payments))
                .where(GuestFolio.id == folio.id)
            )
        )
        .scalars()
        .one()
    )


async def record_folio_refund(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    user_id: Optional[int],
    folio_id: int,
    amount: Decimal,
    payment_method: str,
    reason: str,
) -> FolioPayment:
    clean_reason = (reason or "").strip() or "Guest refund"
    amt = money(amount)
    if amt <= ZERO:
        raise BookingError("Refund amount must be positive.", "INVALID_AMOUNT")

    folio = (
        (
            await session.execute(
                select(GuestFolio)
                .where(GuestFolio.id == folio_id, GuestFolio.client_id == client_id, GuestFolio.outlet_id == outlet_id)
                .with_for_update(of=GuestFolio)
            )
        )
        .scalars()
        .first()
    )
    if not folio:
        raise BookingError("Folio not found.", "FOLIO_NOT_FOUND")

    refundable = money(max(ZERO, folio.paid_amount - folio.grand_total))
    if amt > refundable:
        raise BookingError(f"Refund (₹{amt}) exceeds refundable overpayment (₹{refundable}).", "INVALID_AMOUNT")

    refund_row = FolioPayment(
        client_id=client_id,
        outlet_id=outlet_id,
        folio_id=folio.id,
        amount=amt,
        transaction_type="REFUND",
        payment_method=(payment_method or "CASH").upper(),
        transaction_ref=clean_reason[:100],
        status="REFUNDED",
        receipt_number=generate_random_code("RFD", 6),
        received_by_user_id=user_id,
        payment_date=utc_now(),
    )
    session.add(refund_row)

    folio.paid_amount = money(max(ZERO, folio.paid_amount - amt))
    folio.balance_due = money(max(ZERO, folio.grand_total - folio.paid_amount))
    if folio.paid_amount == folio.grand_total:
        folio.status = "SETTLED"

    res = (
        await session.execute(select(Reservation).where(Reservation.id == folio.reservation_id))
    ).scalar_one_or_none()
    if res:
        res.paid_amount = folio.paid_amount
        if folio.paid_amount <= folio.grand_total:
            res.refund_status = "REFUNDED"

    session.add(
        OperationalAuditLog(
            client_id=client_id,
            outlet_id=outlet_id,
            performed_by_user_id=user_id,
            entity_type="FOLIO",
            entity_id=folio.id,
            action="FOLIO_REFUND",
            notes=f"Refunded ₹{amt} via {refund_row.payment_method}: {clean_reason}",
        )
    )
    await session.commit()
    await session.refresh(refund_row)
    return refund_row


async def update_folio_company_billing(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    folio_id: int,
    folio_type: str,
    company_name: Optional[str] = None,
    company_gstin: Optional[str] = None,
) -> GuestFolio:
    folio = (
        (
            await session.execute(
                select(GuestFolio).where(
                    GuestFolio.id == folio_id, GuestFolio.client_id == client_id, GuestFolio.outlet_id == outlet_id
                )
            )
        )
        .scalars()
        .first()
    )
    if not folio:
        raise BookingError("Folio not found.", "FOLIO_NOT_FOUND")
    ftype = (folio_type or "PERSONAL").upper()
    if ftype not in ("PERSONAL", "COMPANY"):
        raise BookingError("Invalid folio type.", "INVALID_INPUT")
    folio.folio_type = ftype
    folio.company_name = (company_name or "").strip() or None
    folio.company_gstin = (company_gstin or "").strip().upper() or None
    await session.commit()
    return (
        (
            await session.execute(
                select(GuestFolio)
                .options(selectinload(GuestFolio.line_items), selectinload(GuestFolio.payments))
                .where(GuestFolio.id == folio.id)
            )
        )
        .scalars()
        .one()
    )


# ─── 4. DYNAMIC RATE CALENDAR (MISSING-03) ─────────────────────────────────────


async def list_category_rate_overrides(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    from_date: date,
    to_date: date,
    category_id: Optional[int] = None,
) -> List[CategoryRateOverride]:
    stmt = select(CategoryRateOverride).where(
        CategoryRateOverride.client_id == client_id,
        CategoryRateOverride.outlet_id == outlet_id,
        CategoryRateOverride.rate_date >= from_date,
        CategoryRateOverride.rate_date <= to_date,
    )
    if category_id is not None:
        stmt = stmt.where(CategoryRateOverride.category_id == category_id)
    return list((await session.execute(stmt.order_by(CategoryRateOverride.rate_date.asc()))).scalars().all())


async def upsert_category_rate_overrides(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    category_id: int,
    from_date: date,
    to_date: date,
    rate: Decimal,
) -> List[CategoryRateOverride]:
    if to_date < from_date:
        raise BookingError("End date cannot be before start date.", "INVALID_DATES")
    if (to_date - from_date).days > 180:
        raise BookingError("Cannot update more than 180 days in a single batch.", "INVALID_DATES")
    clean_rate = money(rate)
    if clean_rate < ZERO:
        raise BookingError("Rate cannot be negative.", "INVALID_AMOUNT")

    cat = (
        (
            await session.execute(
                select(RoomCategory).where(
                    RoomCategory.id == category_id,
                    RoomCategory.client_id == client_id,
                    RoomCategory.outlet_id == outlet_id,
                )
            )
        )
        .scalars()
        .first()
    )
    if not cat:
        raise BookingError("Room category not found.", "CATEGORY_NOT_FOUND")

    existing_rows = {
        r.rate_date: r
        for r in (
            await session.execute(
                select(CategoryRateOverride).where(
                    CategoryRateOverride.outlet_id == outlet_id,
                    CategoryRateOverride.category_id == category_id,
                    CategoryRateOverride.rate_date >= from_date,
                    CategoryRateOverride.rate_date <= to_date,
                )
            )
        )
        .scalars()
        .all()
    }

    updated: List[CategoryRateOverride] = []
    cur = from_date
    while cur <= to_date:
        row = existing_rows.get(cur)
        if row:
            row.rate = clean_rate
        else:
            row = CategoryRateOverride(
                client_id=client_id,
                outlet_id=outlet_id,
                category_id=category_id,
                rate_date=cur,
                rate=clean_rate,
            )
            session.add(row)
        updated.append(row)
        cur += timedelta(days=1)

    await session.commit()
    return updated


# ─── 5. NIGHT AUDIT BACKEND (MISSING-11) ────────────────────────────────────────


async def preview_night_audit(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    audit_date: date,
) -> Dict[str, Any]:
    rooms = list(
        (
            await session.execute(
                select(Room).where(Room.client_id == client_id, Room.outlet_id == outlet_id, Room.is_active.is_(True))
            )
        )
        .scalars()
        .all()
    )
    total_rooms = len(rooms)
    occupied_rooms = sum(1 for r in rooms if r.status == "OCCUPIED")
    occupancy_pct = round((occupied_rooms / total_rooms) * 100, 2) if total_rooms else 0.0

    no_show_candidates = list(
        (
            await session.execute(
                select(Reservation)
                .options(
                    selectinload(Reservation.guest),
                    selectinload(Reservation.room),
                    selectinload(Reservation.category),
                )
                .where(
                    Reservation.client_id == client_id,
                    Reservation.outlet_id == outlet_id,
                    Reservation.status == "RESERVED",
                    Reservation.check_in_date <= audit_date,
                )
            )
        )
        .scalars()
        .all()
    )
    overstays = list(
        (
            await session.execute(
                select(Reservation)
                .options(
                    selectinload(Reservation.guest),
                    selectinload(Reservation.room),
                    selectinload(Reservation.category),
                )
                .where(
                    Reservation.client_id == client_id,
                    Reservation.outlet_id == outlet_id,
                    Reservation.status == "CHECKED_IN",
                    Reservation.check_out_date <= audit_date,
                )
            )
        )
        .scalars()
        .all()
    )
    open_pos_count = int(
        (
            await session.execute(
                select(func.count(PosOrder.id)).where(
                    PosOrder.outlet_id == outlet_id,
                    PosOrder.status.in_(["OPEN", "SENT_TO_KITCHEN", "PREPARING", "READY", "SERVED"]),
                )
            )
        ).scalar_one()
        or 0
    )

    in_house_res = list(
        (
            await session.execute(
                select(Reservation).where(
                    Reservation.client_id == client_id,
                    Reservation.outlet_id == outlet_id,
                    Reservation.status == "CHECKED_IN",
                )
            )
        )
        .scalars()
        .all()
    )
    room_revenue = sum((Decimal(r.rate_per_night or 0) for r in in_house_res), ZERO)
    adr = money(room_revenue / occupied_rooms) if occupied_rooms > 0 else ZERO
    revpar = money(room_revenue / total_rooms) if total_rooms > 0 else ZERO

    already_closed = (
        await session.execute(
            select(NightAudit).where(NightAudit.outlet_id == outlet_id, NightAudit.audit_date == audit_date)
        )
    ).scalar_one_or_none()

    from app.services.operations.common import to_business_date

    day_payments = (
        (
            await session.execute(
                select(FolioPayment).where(
                    FolioPayment.client_id == client_id,
                    FolioPayment.outlet_id == outlet_id,
                    FolioPayment.status == "COMPLETED",
                )
            )
        )
        .scalars()
        .all()
    )
    cash_collected = ZERO
    card_collected = ZERO
    upi_collected = ZERO
    total_payments = ZERO
    for p in day_payments:
        if p.payment_date and to_business_date(p.payment_date) == audit_date:
            amt = money(p.amount)
            total_payments = money(total_payments + amt)
            pm = (p.payment_method or "").upper()
            if pm == "CASH":
                cash_collected = money(cash_collected + amt)
            elif pm in ("CREDIT_CARD", "DEBIT_CARD"):
                card_collected = money(card_collected + amt)
            elif pm == "UPI_QR":
                upi_collected = money(upi_collected + amt)

    return {
        "audit_date": audit_date.isoformat(),
        "is_closed": already_closed is not None,
        "total_rooms": total_rooms,
        "occupied_rooms": occupied_rooms,
        "occupancy_pct": occupancy_pct,
        "room_revenue": float(room_revenue),
        "adr": float(adr),
        "revpar": float(revpar),
        "no_show_candidates": no_show_candidates,
        "overstays": overstays,
        "open_pos_count": open_pos_count,
        "cash_collected": float(cash_collected),
        "card_collected": float(card_collected),
        "upi_collected": float(upi_collected),
        "total_payments": float(total_payments),
    }


async def run_night_audit(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    user_id: Optional[int],
    audit_date: date,
    mark_no_show_ids: Optional[List[int]] = None,
    extend_overstay_ids: Optional[List[int]] = None,
    notes: Optional[str] = None,
) -> NightAudit:
    from app.services.operations import reservation_service as rs

    existing = (
        await session.execute(
            select(NightAudit).where(NightAudit.outlet_id == outlet_id, NightAudit.audit_date == audit_date)
        )
    ).scalar_one_or_none()
    if existing:
        raise BookingError(f"Night Audit is already closed for {audit_date}.", "ALREADY_CLOSED")

    no_shows_count = 0
    for rid in mark_no_show_ids or []:
        await rs.mark_no_show(
            session,
            client_id,
            outlet_id,
            int(rid),
            user_id,
            reason="Marked No-Show during Night Audit",
            actor_role="MANAGER",
        )
        no_shows_count += 1

    overstays_count = 0
    for rid in extend_overstay_ids or []:
        res = (
            (
                await session.execute(
                    select(Reservation).where(
                        Reservation.id == int(rid),
                        Reservation.client_id == client_id,
                        Reservation.outlet_id == outlet_id,
                    )
                )
            )
            .scalars()
            .first()
        )
        if res and res.status == "CHECKED_IN":
            new_out = max(res.check_out_date, audit_date) + timedelta(days=1)
            await rs.update_reservation(
                session,
                client_id,
                outlet_id,
                res.id,
                user_id,
                {"check_out_date": new_out},
                actor_role="MANAGER",
            )
            overstays_count += 1

    prev = await preview_night_audit(session, client_id, outlet_id, audit_date)
    audit = NightAudit(
        client_id=client_id,
        outlet_id=outlet_id,
        audit_date=audit_date,
        status="COMPLETED",
        occupied_rooms=prev["occupied_rooms"],
        total_rooms=prev["total_rooms"],
        occupancy_pct=Decimal(str(prev["occupancy_pct"])),
        room_revenue=money(prev["room_revenue"]),
        pos_revenue=ZERO,
        tax_revenue=ZERO,
        payments_collected=ZERO,
        payment_breakdown={},
        adr=money(prev["adr"]),
        revpar=money(prev["revpar"]),
        no_shows_marked=no_shows_count,
        overstays_extended=overstays_count,
        notes=(notes or "").strip() or None,
        run_by_user_id=user_id,
        completed_at=utc_now(),
    )
    session.add(audit)

    outlet = (await session.execute(select(Outlet).where(Outlet.id == outlet_id))).scalar_one_or_none()
    if outlet and (outlet.last_night_audit_date is None or audit_date > outlet.last_night_audit_date):
        outlet.last_night_audit_date = audit_date

    await session.commit()
    await session.refresh(audit)
    return audit


async def list_night_audits(session: AsyncSession, client_id: int, outlet_id: int, limit: int = 30) -> List[NightAudit]:
    stmt = (
        select(NightAudit)
        .where(NightAudit.client_id == client_id, NightAudit.outlet_id == outlet_id)
        .order_by(NightAudit.audit_date.desc())
        .limit(max(1, min(90, int(limit))))
    )
    return list((await session.execute(stmt)).scalars().all())


# ─── 6. GROUP / MULTI-ROOM BOOKINGS (MISSING-01) ────────────────────────────────


async def create_group_booking(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    user_id: Optional[int],
    data: Dict[str, Any],
    actor_role: Optional[str] = None,
) -> Dict[str, Any]:
    from app.services.operations import reservation_service as rs
    from app.services.operations.common import validate_guest_phone

    group_name = (data.get("group_name") or "").strip()
    if not group_name:
        raise BookingError("Group name is required.", "INVALID_INPUT")
    rooms_spec = data.get("rooms") or []
    if not rooms_spec:
        raise BookingError("At least one room is required for a group booking.", "INVALID_INPUT")

    phone = validate_guest_phone(data.get("leader_phone"))
    first_name = (data.get("leader_first_name") or "").strip()
    if not first_name:
        raise BookingError("Group leader first name is required.", "GUEST_NAME_REQUIRED")
    last_name = (data.get("leader_last_name") or "Group").strip() or "Group"

    leader = await rs._get_or_create_guest(
        session,
        client_id,
        outlet_id,
        phone,
        {
            "guest_first_name": first_name,
            "guest_last_name": last_name,
            "guest_email": data.get("leader_email"),
            "booking_source": data.get("booking_source") or "DIRECT",
        },
    )

    grp = GroupBooking(
        client_id=client_id,
        outlet_id=outlet_id,
        group_code=generate_random_code("GRP"),
        group_name=group_name,
        leader_guest_id=leader.id,
        status="ACTIVE",
        notes=(data.get("notes") or "").strip() or None,
        created_by_user_id=user_id,
    )
    session.add(grp)
    await session.flush()

    remaining_adv = money(data.get("advance_payment") or 0)
    pay_method = str(data.get("payment_method") or "CASH").upper()
    created_reservations: List[Reservation] = []

    for idx, spec in enumerate(rooms_spec):
        res_payload = {
            "category_id": int(spec["category_id"]),
            "room_id": spec.get("room_id"),
            "check_in_date": data["check_in_date"],
            "check_out_date": data["check_out_date"],
            "guest_first_name": first_name,
            "guest_last_name": last_name,
            "guest_phone": phone,
            "guest_email": data.get("leader_email"),
            "booking_source": data.get("booking_source") or "DIRECT",
            "adults_count": int(spec.get("adults_count") or 2),
            "children_count": int(spec.get("children_count") or 0),
            "rate_per_night": spec.get("rate_per_night"),
            "reservation_notes": f"Group {grp.group_code}: {group_name}",
            "advance_payment": ZERO,
            "payment_method": pay_method,
            "group_id": grp.id,
        }
        res = await rs.create_reservation(session, client_id, outlet_id, user_id, res_payload, actor_role=actor_role)
        created_reservations.append(res)

    # Allocate combined advance payment across created reservations' folios
    if remaining_adv > ZERO and created_reservations:
        from app.services.operations.folio_service import settle_folio_payment

        for res in created_reservations:
            if remaining_adv <= ZERO:
                break
            folio = (
                await session.execute(select(GuestFolio).where(GuestFolio.reservation_id == res.id))
            ).scalar_one_or_none()
            if not folio:
                continue
            due = money(folio.balance_due)
            if due <= ZERO:
                continue
            alloc = min(remaining_adv, due)
            await settle_folio_payment(
                session,
                client_id,
                outlet_id,
                user_id,
                {
                    "folio_id": folio.id,
                    "amount": alloc,
                    "payment_method": pay_method,
                },
            )
            remaining_adv = money(remaining_adv - alloc)
            await session.refresh(res)

    return {
        "group": grp,
        "reservations": created_reservations,
    }


async def list_group_bookings(session: AsyncSession, client_id: int, outlet_id: int) -> List[Dict[str, Any]]:
    groups = list(
        (
            await session.execute(
                select(GroupBooking)
                .where(GroupBooking.client_id == client_id, GroupBooking.outlet_id == outlet_id)
                .order_by(GroupBooking.id.desc())
                .limit(50)
            )
        )
        .scalars()
        .all()
    )
    out: List[Dict[str, Any]] = []
    for g in groups:
        res_list = list(
            (
                await session.execute(
                    select(Reservation)
                    .options(
                        selectinload(Reservation.guest),
                        selectinload(Reservation.room),
                        selectinload(Reservation.category),
                    )
                    .where(Reservation.group_id == g.id)
                    .order_by(Reservation.id.asc())
                )
            )
            .scalars()
            .all()
        )
        grand_total = sum((money(r.grand_total) for r in res_list), ZERO)
        paid_total = sum((money(r.paid_amount) for r in res_list), ZERO)
        out.append(
            {
                "group": g,
                "reservations": res_list,
                "room_count": len(res_list),
                "grand_total": float(grand_total),
                "paid_amount": float(paid_total),
                "balance_due": float(max(ZERO, money(grand_total - paid_total))),
            }
        )
    return out


# ─── 7. DUPLICATE BOOKING CHECK (MISSING-15) ────────────────────────────────────


async def check_duplicate_bookings(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    phone: str,
    check_in_date: date,
    check_out_date: date,
) -> List[Reservation]:
    import re
    from sqlalchemy import or_
    from app.services.operations.common import validate_guest_phone

    try:
        norm_phone = validate_guest_phone(phone)
    except BookingError:
        return []
    digits = re.sub(r"\D", "", norm_phone)
    tail10 = digits[-10:] if len(digits) >= 10 else digits
    phone_match = (
        or_(Guest.phone == norm_phone, Guest.phone.endswith(tail10)) if tail10 else (Guest.phone == norm_phone)
    )
    stmt = (
        select(Reservation)
        .join(Guest, Guest.id == Reservation.guest_id)
        .options(
            selectinload(Reservation.guest),
            selectinload(Reservation.room),
            selectinload(Reservation.category),
        )
        .where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            phone_match,
            Reservation.status.in_(["RESERVED", "CHECKED_IN", "WAITLISTED"]),
            Reservation.check_in_date < check_out_date,
            Reservation.check_out_date > check_in_date,
        )
        .order_by(Reservation.id.desc())
    )
    return list((await session.execute(stmt)).scalars().all())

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
from app.models.pos import PosOrder, PosPayment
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
    if folio.status in ("VOID", "CANCELLED"):
        raise BookingError(f"Cannot apply discount to a {folio.status.lower()} folio.", "INVALID_STATUS")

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

    res = (
        await session.execute(select(Reservation).where(Reservation.id == folio.reservation_id))
    ).scalar_one_or_none()
    if folio.status == "CANCELLED":
        retained_fee = money(res.cancellation_fee or 0) if res else ZERO
        refundable = money(max(ZERO, folio.paid_amount - retained_fee))
    else:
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
    if folio.status == "CANCELLED":
        retained_fee = money(res.cancellation_fee or 0) if res else ZERO
        folio.balance_due = money(max(ZERO, retained_fee - folio.paid_amount))
    else:
        folio.balance_due = money(max(ZERO, folio.grand_total - folio.paid_amount))
        if folio.paid_amount == folio.grand_total:
            folio.status = "SETTLED"

    if res:
        res.paid_amount = folio.paid_amount
        target_cap = money(res.cancellation_fee or 0) if folio.status == "CANCELLED" else folio.grand_total
        if folio.paid_amount <= target_cap:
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


def _normalize_days_of_week(days_of_week: Optional[List[int]]) -> Optional[set[int]]:
    if days_of_week is None or len(days_of_week) == 0:
        return None
    valid: set[int] = set()
    for d_idx in days_of_week:
        ival = int(d_idx)
        if ival < 0 or ival > 6:
            raise BookingError("Days of week must be between 0 (Mon) and 6 (Sun).", "INVALID_INPUT")
        valid.add(ival)
    return valid


async def upsert_category_rate_overrides(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    category_id: int,
    from_date: date,
    to_date: date,
    rate: Decimal,
    days_of_week: Optional[List[int]] = None,
) -> List[CategoryRateOverride]:
    if to_date < from_date:
        raise BookingError("End date cannot be before start date.", "INVALID_DATES")
    if (to_date - from_date).days > 180:
        raise BookingError("Cannot update more than 180 days in a single batch.", "INVALID_DATES")
    try:
        clean_rate = money(rate)
    except Exception:
        raise BookingError("Rate must be a valid finite number.", "INVALID_AMOUNT")
    if clean_rate < ZERO:
        raise BookingError("Rate cannot be negative.", "INVALID_AMOUNT")
    allowed_days = _normalize_days_of_week(days_of_week)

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
        if allowed_days is None or cur.weekday() in allowed_days:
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


async def delete_category_rate_overrides(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    category_id: int,
    from_date: date,
    to_date: date,
    days_of_week: Optional[List[int]] = None,
) -> int:
    """Clears date-range rate overrides so dates revert to the category base rate."""
    if to_date < from_date:
        raise BookingError("End date cannot be before start date.", "INVALID_DATES")
    if (to_date - from_date).days > 180:
        raise BookingError("Cannot clear more than 180 days in a single batch.", "INVALID_DATES")
    allowed_days = _normalize_days_of_week(days_of_week)

    rows = list(
        (
            await session.execute(
                select(CategoryRateOverride).where(
                    CategoryRateOverride.client_id == client_id,
                    CategoryRateOverride.outlet_id == outlet_id,
                    CategoryRateOverride.category_id == category_id,
                    CategoryRateOverride.rate_date >= from_date,
                    CategoryRateOverride.rate_date <= to_date,
                )
            )
        )
        .scalars()
        .all()
    )
    removed = 0
    for row in rows:
        if allowed_days is None or row.rate_date.weekday() in allowed_days:
            await session.delete(row)
            removed += 1
    await session.commit()
    return removed


async def resolve_nightly_rates(
    session: AsyncSession,
    outlet_id: int,
    category: RoomCategory,
    room: Optional[Room],
    check_in: date,
    check_out: date,
    adults: int,
    children: int,
) -> Tuple[List[Tuple[date, Decimal]], bool]:
    """Resolves per-night tariffs across [check_in, check_out) combining CategoryRateOverride + extra pax fees."""
    nights = max(1, (check_out - check_in).days)
    base_rate = (
        money(room.custom_price) if room is not None and room.custom_price is not None else money(category.base_price)
    )
    base_adults = int(getattr(category, "base_adults", 2) or 2)
    extra_adults = max(0, int(adults) - base_adults)
    extra_adult_fee = money(getattr(category, "extra_adult_charge", ZERO) or ZERO)
    extra_child_fee = money(getattr(category, "extra_child_charge", ZERO) or ZERO)
    extra_pax_fee = money((extra_adults * extra_adult_fee) + (max(0, int(children)) * extra_child_fee))

    override_rows = (
        (
            await session.execute(
                select(CategoryRateOverride).where(
                    CategoryRateOverride.outlet_id == outlet_id,
                    CategoryRateOverride.category_id == category.id,
                    CategoryRateOverride.rate_date >= check_in,
                    CategoryRateOverride.rate_date < check_out,
                )
            )
        )
        .scalars()
        .all()
    )
    override_map = {ov.rate_date: money(ov.rate) for ov in override_rows}
    breakdown: List[Tuple[date, Decimal]] = []
    for offset in range(nights):
        stay_day = check_in + timedelta(days=offset)
        day_base = override_map.get(stay_day, base_rate)
        breakdown.append((stay_day, money(day_base + extra_pax_fee)))
    return breakdown, bool(override_map)


async def compute_nightly_room_charges(
    session: AsyncSession,
    outlet_id: int,
    nightly_rates: List[Tuple[date, Decimal]],
) -> Tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
    """Computes exact room subtotal, effective GST %, tax total, grand total, and average nightly rate.
    Evaluates GST slab per night (Indian GST tariff rules) with zero rounding drift across variable-rate stays."""
    from app.services.tax_service import is_outlet_tax_inclusive, resolve_gst_rate

    if not nightly_rates:
        return ZERO, ZERO, ZERO, ZERO, ZERO

    tax_inclusive = await is_outlet_tax_inclusive(session, outlet_id)
    total_sub = ZERO
    total_tax = ZERO
    total_grand = ZERO
    raw_sum = ZERO
    tax_rates_seen: set[Decimal] = set()

    for _, day_rate in nightly_rates:
        r = money(day_rate)
        raw_sum = money(raw_sum + r)
        tr = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", r)
        tax_rates_seen.add(tr)
        if tax_inclusive and tr > ZERO:
            sub = money(r * Decimal("100") / (Decimal("100") + tr))
            tax = money(r - sub)
            grand = r
        else:
            sub = r
            tax = money(sub * tr / Decimal("100"))
            grand = money(sub + tax)
        total_sub = money(total_sub + sub)
        total_tax = money(total_tax + tax)
        total_grand = money(total_grand + grand)

    avg_rate = money(raw_sum / len(nightly_rates))
    if len(tax_rates_seen) == 1:
        effective_tax_rate = next(iter(tax_rates_seen))
    elif total_sub > ZERO:
        effective_tax_rate = money((total_tax * Decimal("100")) / total_sub)
    else:
        effective_tax_rate = ZERO
    return total_sub, effective_tax_rate, total_tax, total_grand, avg_rate


# ─── 5. NIGHT AUDIT BACKEND (MISSING-11) ────────────────────────────────────────


async def _load_night_audit_room_revenue(
    session: AsyncSession,
    outlet_id: int,
    reservations: List[Reservation],
    audit_date: date,
) -> Tuple[Decimal, Decimal]:
    """Returns (room_revenue_net, room_tax) for the given reservations on audit_date,
    honoring per-night ReservationNightlyRate overrides and outlet GST rules in O(1) queries."""
    from app.models.tax import OutletTaxRule
    from app.services.tax_service import _match_rule_rate, is_outlet_tax_inclusive

    if not reservations:
        return ZERO, ZERO

    res_ids = [int(r.id) for r in reservations]
    nightly_rows = (
        (
            await session.execute(
                select(ReservationNightlyRate).where(
                    ReservationNightlyRate.outlet_id == outlet_id,
                    ReservationNightlyRate.reservation_id.in_(res_ids),
                    ReservationNightlyRate.stay_date == audit_date,
                )
            )
        )
        .scalars()
        .all()
    )
    nightly_map = {int(nr.reservation_id): money(nr.rate) for nr in nightly_rows}
    tax_inclusive = await is_outlet_tax_inclusive(session, outlet_id)
    room_tax_rules = list(
        (
            await session.execute(
                select(OutletTaxRule)
                .where(
                    OutletTaxRule.outlet_id == outlet_id,
                    OutletTaxRule.charge_category == "ROOM_CHARGE",
                    OutletTaxRule.is_active == True,
                )
                .order_by(OutletTaxRule.min_amount.nullsfirst(), OutletTaxRule.id)
            )
        )
        .scalars()
        .all()
    )

    def _resolve_room_gst_fast(amt: Decimal) -> Decimal:
        if room_tax_rules:
            matched = _match_rule_rate(room_tax_rules, amt)
            if matched is not None:
                return matched
            return Decimal(str(room_tax_rules[0].gst_rate))
        return Decimal("18.00") if amt > Decimal("7500.00") else Decimal("5.00")

    total_room_rev = ZERO
    total_room_tax = ZERO
    for r in reservations:
        if r.is_hourly_booking:
            total_room_rev = money(total_room_rev + money(r.total_room_charges or 0))
            total_room_tax = money(total_room_tax + money(r.tax_amount or 0))
            continue
        gross_night = nightly_map.get(int(r.id), money(r.rate_per_night or 0))
        tr = _resolve_room_gst_fast(gross_night)
        if tax_inclusive and tr > ZERO:
            net = money(gross_night * Decimal("100") / (Decimal("100") + tr))
            tax = money(gross_night - net)
        else:
            net = gross_night
            tax = money(net * tr / Decimal("100"))
        total_room_rev = money(total_room_rev + net)
        total_room_tax = money(total_room_tax + tax)
    return total_room_rev, total_room_tax


async def preview_night_audit(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    audit_date: date,
) -> Dict[str, Any]:
    from sqlalchemy import or_
    from sqlalchemy.orm import joinedload
    from app.services.operations.common import to_business_date

    today = business_today()
    rooms = list(
        (
            await session.execute(
                select(Room.id, Room.status).where(
                    Room.client_id == client_id, Room.outlet_id == outlet_id, Room.is_active.is_(True)
                )
            )
        ).all()
    )
    total_rooms = len(rooms)

    # Single joined query fetches all candidate reservations needed for No-Shows, Overstays, Revenue & Pending Dues
    candidate_res = list(
        (
            await session.execute(
                select(Reservation)
                .options(
                    joinedload(Reservation.guest),
                    joinedload(Reservation.room),
                    joinedload(Reservation.category),
                )
                .where(
                    Reservation.client_id == client_id,
                    Reservation.outlet_id == outlet_id,
                    or_(
                        and_(Reservation.status == "RESERVED", Reservation.check_in_date <= audit_date),
                        Reservation.status == "CHECKED_IN",
                        and_(
                            Reservation.status == "CHECKED_OUT",
                            or_(
                                and_(
                                    Reservation.check_in_date <= audit_date,
                                    Reservation.check_out_date >= audit_date,
                                ),
                                and_(
                                    Reservation.check_out_date <= audit_date,
                                    Reservation.grand_total > Reservation.paid_amount,
                                ),
                            ),
                        ),
                    ),
                )
                .order_by(Reservation.id.asc())
            )
        )
        .unique()
        .scalars()
        .all()
    )

    no_show_candidates = sorted(
        [r for r in candidate_res if r.status == "RESERVED" and r.check_in_date <= audit_date],
        key=lambda r: (r.check_in_date, r.id),
    )
    overstays = sorted(
        [r for r in candidate_res if r.status == "CHECKED_IN" and r.check_out_date <= audit_date],
        key=lambda r: (r.check_out_date, r.id),
    )
    pending_balance_res = sorted(
        [
            r
            for r in candidate_res
            if r.status in ("CHECKED_IN", "CHECKED_OUT")
            and r.check_out_date <= audit_date
            and money(r.grand_total or 0) > money(r.paid_amount or 0)
        ],
        key=lambda r: (r.check_out_date, r.id),
    )

    if audit_date >= today:
        stay_res = [r for r in candidate_res if r.status == "CHECKED_IN"]
        same_day_checked_out = [
            r
            for r in candidate_res
            if r.status == "CHECKED_OUT" and r.check_in_date == audit_date and r.check_out_date == audit_date
        ]
        revenue_res = stay_res + same_day_checked_out
        live_occ_room_ids = {int(rid) for rid, st in rooms if st == "OCCUPIED"}
        stay_room_ids = {int(r.room_id) for r in stay_res if r.room_id is not None}
        occupied_rooms = (
            len(live_occ_room_ids | stay_room_ids) if (live_occ_room_ids or stay_room_ids) else len(stay_res)
        )
    else:
        revenue_res = [
            r
            for r in candidate_res
            if r.status in ("CHECKED_IN", "CHECKED_OUT")
            and (
                (r.check_in_date <= audit_date < r.check_out_date)
                or (r.check_in_date == audit_date and r.check_out_date == audit_date)
            )
        ]
        occ_ids = {int(r.room_id) for r in revenue_res if r.room_id is not None}
        occupied_rooms = len(occ_ids) if occ_ids else len(revenue_res)

    open_pos_count = int(
        (
            await session.execute(
                select(func.count(PosOrder.id)).where(
                    PosOrder.outlet_id == outlet_id,
                    PosOrder.status.notin_(["BILLED", "CANCELLED"]),
                )
            )
        ).scalar_one()
        or 0
    )

    occupancy_pct = round((occupied_rooms / total_rooms) * 100, 2) if total_rooms else 0.0
    room_revenue, room_tax = await _load_night_audit_room_revenue(session, outlet_id, revenue_res, audit_date)
    adr = money(room_revenue / occupied_rooms) if occupied_rooms > 0 else ZERO
    revpar = money(room_revenue / total_rooms) if total_rooms > 0 else ZERO

    # POS / ancillary folio line items posted on audit_date (non-room) + standalone paid POS orders on audit_date
    # Use a ±1 day UTC SQL window before exact IST business-date filtering to avoid full-table scans
    from datetime import datetime as _dt, time as _time, timezone as _tz

    win_start = _dt.combine(audit_date - timedelta(days=1), _time.min, tzinfo=_tz.utc)
    win_end = _dt.combine(audit_date + timedelta(days=2), _time.min, tzinfo=_tz.utc)
    non_room_items = (
        (
            await session.execute(
                select(FolioLineItem)
                .join(GuestFolio, GuestFolio.id == FolioLineItem.folio_id)
                .where(
                    FolioLineItem.client_id == client_id,
                    FolioLineItem.outlet_id == outlet_id,
                    GuestFolio.status.notin_(["VOID", "CANCELLED"]),
                    FolioLineItem.charge_category != "ROOM_CHARGE",
                    FolioLineItem.posted_at >= win_start,
                    FolioLineItem.posted_at < win_end,
                )
            )
        )
        .scalars()
        .all()
    )
    pos_revenue = ZERO
    ancillary_tax = ZERO
    for li in non_room_items:
        if li.posted_at and to_business_date(li.posted_at) == audit_date:
            li_tax = money(li.tax_amount or 0)
            li_net = money(money(li.total_amount or 0) - li_tax)
            pos_revenue = money(pos_revenue + li_net)
            ancillary_tax = money(ancillary_tax + li_tax)

    pos_event_ts = func.coalesce(PosOrder.settled_at, PosOrder.created_at)
    standalone_pos = (
        (
            await session.execute(
                select(PosOrder).where(
                    PosOrder.outlet_id == outlet_id,
                    PosOrder.payment_status == "PAID",
                    PosOrder.status != "CANCELLED",
                    PosOrder.payment_method != "COMPLIMENTARY",
                    PosOrder.folio_id.is_(None),
                    pos_event_ts >= win_start,
                    pos_event_ts < win_end,
                )
            )
        )
        .scalars()
        .all()
    )
    for po in standalone_pos:
        ref_dt = po.settled_at or po.created_at
        if ref_dt and to_business_date(ref_dt) == audit_date:
            po_tax = money(po.tax_amount or 0)
            po_net = max(ZERO, money(money(po.grand_total or 0) - po_tax))
            pos_revenue = money(pos_revenue + po_net)
            ancillary_tax = money(ancillary_tax + po_tax)

    tax_revenue = money(room_tax + ancillary_tax)

    already_closed = (
        await session.execute(
            select(NightAudit).where(NightAudit.outlet_id == outlet_id, NightAudit.audit_date == audit_date)
        )
    ).scalar_one_or_none()

    day_payments = (
        (
            await session.execute(
                select(FolioPayment).where(
                    FolioPayment.client_id == client_id,
                    FolioPayment.outlet_id == outlet_id,
                    FolioPayment.status.in_(["SUCCESS", "COMPLETED", "REFUNDED"]),
                    FolioPayment.payment_date >= win_start,
                    FolioPayment.payment_date < win_end,
                )
            )
        )
        .scalars()
        .all()
    )
    cash_collected = ZERO
    card_collected = ZERO
    upi_collected = ZERO
    bank_transfer_collected = ZERO
    refunds_issued = ZERO
    gross_payments = ZERO
    for p in day_payments:
        if p.payment_date and to_business_date(p.payment_date) == audit_date:
            amt = money(p.amount)
            is_refund = (p.transaction_type or "").upper() == "REFUND" or (p.status or "").upper() == "REFUNDED"
            if is_refund:
                refunds_issued = money(refunds_issued + amt)
                continue
            gross_payments = money(gross_payments + amt)
            pm = (p.payment_method or "").upper()
            if pm == "CASH":
                cash_collected = money(cash_collected + amt)
            elif pm in ("CREDIT_CARD", "DEBIT_CARD"):
                card_collected = money(card_collected + amt)
            elif pm == "UPI_QR":
                upi_collected = money(upi_collected + amt)
            elif pm == "BANK_TRANSFER":
                bank_transfer_collected = money(bank_transfer_collected + amt)

    pos_payments = (
        (
            await session.execute(
                select(PosPayment).where(
                    PosPayment.outlet_id == outlet_id,
                    PosPayment.payment_method.notin_(["COMPLIMENTARY", "ROOM_FOLIO"]),
                    PosPayment.created_at >= win_start,
                    PosPayment.created_at < win_end,
                )
            )
        )
        .scalars()
        .all()
    )
    for pp in pos_payments:
        if pp.created_at and to_business_date(pp.created_at) == audit_date:
            amt = money(pp.amount)
            gross_payments = money(gross_payments + amt)
            pm = (pp.payment_method or "").upper()
            if pm == "CASH":
                cash_collected = money(cash_collected + amt)
            elif pm in ("CARD", "CREDIT_CARD", "DEBIT_CARD"):
                card_collected = money(card_collected + amt)
            elif pm in ("UPI", "UPI_QR"):
                upi_collected = money(upi_collected + amt)
            elif pm == "BANK_TRANSFER":
                bank_transfer_collected = money(bank_transfer_collected + amt)
    total_payments = money(gross_payments - refunds_issued)

    return {
        "audit_date": audit_date.isoformat(),
        "is_closed": already_closed is not None,
        "total_rooms": total_rooms,
        "occupied_rooms": occupied_rooms,
        "occupancy_pct": occupancy_pct,
        "room_revenue": float(room_revenue),
        "pos_revenue": float(pos_revenue),
        "tax_revenue": float(tax_revenue),
        "adr": float(adr),
        "revpar": float(revpar),
        "no_show_candidates": no_show_candidates,
        "overstays": overstays,
        "pending_folio_balances": pending_balance_res,
        "open_pos_count": open_pos_count,
        "cash_collected": float(cash_collected),
        "card_collected": float(card_collected),
        "upi_collected": float(upi_collected),
        "bank_transfer_collected": float(bank_transfer_collected),
        "refunds_issued": float(refunds_issued),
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
    void_no_show_balance: bool = False,
) -> NightAudit:
    from app.services.operations import reservation_service as rs

    if audit_date > business_today():
        raise BookingError("Cannot run Night Audit for a future business date.", "INVALID_DATES")

    existing = (
        await session.execute(
            select(NightAudit).where(NightAudit.outlet_id == outlet_id, NightAudit.audit_date == audit_date)
        )
    ).scalar_one_or_none()
    if existing:
        raise BookingError(f"Night Audit is already closed for {audit_date}.", "ALREADY_CLOSED")

    # Pre-validate no-show and overstay targets BEFORE mutating any reservation so audit never half-commits
    unique_ns_ids = list(dict.fromkeys(int(x) for x in (mark_no_show_ids or [])))
    unique_os_ids = list(dict.fromkeys(int(x) for x in (extend_overstay_ids or [])))

    outlet = (await session.execute(select(Outlet).where(Outlet.id == outlet_id))).scalar_one_or_none()
    has_cancel_policy = bool(outlet and str(getattr(outlet, "cancel_penalty_type", "NONE") or "NONE").upper() != "NONE")

    ns_targets: List[Tuple[int, Optional[Decimal]]] = []
    for rid in unique_ns_ids:
        res = (
            (
                await session.execute(
                    select(Reservation).where(
                        Reservation.id == rid,
                        Reservation.client_id == client_id,
                        Reservation.outlet_id == outlet_id,
                    )
                )
            )
            .scalars()
            .first()
        )
        if not res:
            raise BookingError(f"No-show reservation #{rid} not found.", "RESERVATION_NOT_FOUND")
        if res.status != "RESERVED":
            raise BookingError(
                f"Reservation {res.reservation_code} cannot be marked No-Show (status: {res.status}).",
                "INVALID_STATUS",
            )
        if business_today() < res.check_in_date:
            raise BookingError(
                f"Reservation {res.reservation_code} check-in date is in the future.",
                "NO_SHOW_TOO_EARLY",
            )
        paid = money(res.paid_amount or 0)
        retained_override: Optional[Decimal] = None
        if paid > ZERO:
            if void_no_show_balance:
                retained_override = ZERO
            elif not has_cancel_policy:
                raise BookingError(
                    f"Reservation {res.reservation_code} has ₹{paid} paid and no cancellation policy is configured. "
                    "Configure a cancellation policy in Settings or enable Void No-Show Balance.",
                    "CANCELLATION_POLICY_REQUIRED",
                )
        ns_targets.append((rid, retained_override))

    os_targets: List[Tuple[Reservation, date]] = []
    for rid in unique_os_ids:
        res = (
            (
                await session.execute(
                    select(Reservation).where(
                        Reservation.id == rid,
                        Reservation.client_id == client_id,
                        Reservation.outlet_id == outlet_id,
                    )
                )
            )
            .scalars()
            .first()
        )
        if not res:
            raise BookingError(f"Overstay reservation #{rid} not found.", "RESERVATION_NOT_FOUND")
        if res.status != "CHECKED_IN":
            continue
        new_out = max(res.check_out_date, audit_date) + timedelta(days=1)
        if res.room_id is not None:
            room_ok = await rs.validate_room_availability(
                session,
                outlet_id,
                int(res.room_id),
                res.check_in_date,
                new_out,
                exclude_reservation_id=res.id,
                is_shared_booking=bool(res.is_shared_booking),
                check_in_time=res.check_in_time,
                check_out_time=res.check_out_time,
            )
            if not room_ok:
                raise BookingError(
                    f"Cannot extend overstay {res.reservation_code} to {new_out}: room is booked for another guest.",
                    "ROOM_UNAVAILABLE",
                )
        os_targets.append((res, new_out))

    no_shows_count = 0
    for rid, retained_override in ns_targets:
        await rs.mark_no_show(
            session,
            client_id,
            outlet_id,
            rid,
            user_id,
            reason="Marked No-Show during Night Audit",
            actor_role="MANAGER",
            retained_fee=retained_override,
            _commit=False,
        )
        no_shows_count += 1

    overstays_count = 0
    for res, new_out in os_targets:
        await rs.update_reservation(
            session,
            client_id,
            outlet_id,
            res.id,
            user_id,
            {"check_out_date": new_out},
            actor_role="MANAGER",
            _commit=False,
        )
        overstays_count += 1

    prev = await preview_night_audit(session, client_id, outlet_id, audit_date)
    breakdown = {
        "CASH": prev["cash_collected"],
        "CARD": prev["card_collected"],
        "UPI_QR": prev["upi_collected"],
        "BANK_TRANSFER": prev["bank_transfer_collected"],
        "REFUNDS": prev["refunds_issued"],
        "NET_TOTAL": prev["total_payments"],
    }
    audit = NightAudit(
        client_id=client_id,
        outlet_id=outlet_id,
        audit_date=audit_date,
        status="COMPLETED",
        occupied_rooms=prev["occupied_rooms"],
        total_rooms=prev["total_rooms"],
        occupancy_pct=Decimal(str(prev["occupancy_pct"])),
        room_revenue=money(prev["room_revenue"]),
        pos_revenue=money(prev["pos_revenue"]),
        tax_revenue=money(prev["tax_revenue"]),
        payments_collected=money(prev["total_payments"]),
        payment_breakdown=breakdown,
        adr=money(prev["adr"]),
        revpar=money(prev["revpar"]),
        no_shows_marked=no_shows_count,
        overstays_extended=overstays_count,
        notes=(notes or "").strip() or None,
        run_by_user_id=user_id,
        completed_at=utc_now(),
    )
    session.add(audit)
    await session.flush()

    if outlet and (outlet.last_night_audit_date is None or audit_date > outlet.last_night_audit_date):
        outlet.last_night_audit_date = audit_date

    session.add(
        OperationalAuditLog(
            client_id=client_id,
            outlet_id=outlet_id,
            performed_by_user_id=user_id,
            entity_type="NIGHT_AUDIT",
            entity_id=audit.id,
            action="NIGHT_AUDIT_RUN",
            new_state={
                "audit_date": audit_date.isoformat(),
                "occupied_rooms": prev["occupied_rooms"],
                "room_revenue": prev["room_revenue"],
                "pos_revenue": prev["pos_revenue"],
                "tax_revenue": prev["tax_revenue"],
                "payments_collected": prev["total_payments"],
                "no_shows_marked": no_shows_count,
                "overstays_extended": overstays_count,
            },
            notes=(notes or "").strip() or f"Night Audit closed for {audit_date.isoformat()}",
        )
    )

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


def _compute_group_status(grp: GroupBooking, res_list: List[Reservation]) -> str:
    if not res_list:
        return grp.status
    statuses = {r.status for r in res_list}
    if statuses <= {"CANCELLED", "NO_SHOW"}:
        return "CANCELLED"
    if statuses <= {"CHECKED_OUT", "CANCELLED", "NO_SHOW"} and "CHECKED_OUT" in statuses:
        return "COMPLETED"
    return "ACTIVE"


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
    from app.services.operations.folio_service import settle_folio_payment

    group_name = (data.get("group_name") or "").strip()
    if not group_name:
        raise BookingError("Group name is required.", "INVALID_INPUT")
    rooms_spec = data.get("rooms") or []
    if not rooms_spec:
        raise BookingError("At least one room is required for a group booking.", "INVALID_INPUT")
    if len(rooms_spec) > 50:
        raise BookingError("A single group booking cannot exceed 50 rooms.", "INVALID_INPUT")

    check_in: date = data["check_in_date"]
    check_out: date = data["check_out_date"]
    if check_out <= check_in:
        raise BookingError("Check-out date must be after check-in date for a group booking.", "INVALID_DATES")
    if check_in < business_today():
        raise BookingError("Check-in date cannot be in the past.", "PAST_CHECKIN_DATE")

    # Reject duplicate explicit room assignments inside the same group
    seen_room_ids: set[int] = set()
    cat_counts: Dict[int, int] = {}
    for spec in rooms_spec:
        cid = int(spec["category_id"])
        cat_counts[cid] = cat_counts.get(cid, 0) + 1
        rid = spec.get("room_id")
        if rid is not None:
            irid = int(rid)
            if irid in seen_room_ids:
                raise BookingError("Cannot assign the same physical room twice in one group booking.", "INVALID_INPUT")
            seen_room_ids.add(irid)

    # Pre-validate aggregate category availability across ALL requested rooms before touching the DB
    for cid, needed in cat_counts.items():
        avail = await rs.validate_category_availability(session, outlet_id, cid, check_in, check_out)
        if avail < needed:
            cat = await session.get(RoomCategory, cid)
            cname = cat.name if cat else f"Category #{cid}"
            raise BookingError(
                f"Only {avail} {cname} room(s) available for {check_in} → {check_out}, but {needed} requested.",
                "CATEGORY_SOLD_OUT",
            )

    phone = validate_guest_phone(data.get("leader_phone"))
    first_name = (data.get("leader_first_name") or "").strip()
    if not first_name:
        raise BookingError("Group leader first name is required.", "GUEST_NAME_REQUIRED")
    raw_last = (data.get("leader_last_name") or "").strip()
    if not raw_last and " " in first_name:
        parts = first_name.split(None, 1)
        first_name, last_name = parts[0], parts[1]
    else:
        last_name = raw_last or "-"

    try:
        advance_total = money(data.get("advance_payment") or 0)
    except Exception:
        raise BookingError("Advance payment must be a valid finite number.", "INVALID_AMOUNT")
    if advance_total < ZERO:
        raise BookingError("Advance payment cannot be negative.", "INVALID_AMOUNT")

    pay_method = str(data.get("payment_method") or "CASH").upper()
    instant_check_in = bool(data.get("instant_check_in", False))
    if instant_check_in and check_in != business_today():
        raise BookingError("Instant check-in is only allowed for today's arrivals.", "INVALID_DATES")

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

    created_reservations: List[Reservation] = []
    for idx, spec in enumerate(rooms_spec):
        rm_first = (spec.get("guest_first_name") or "").strip() or first_name
        rm_last = (spec.get("guest_last_name") or "").strip() or last_name
        res_payload = {
            "category_id": int(spec["category_id"]),
            "room_id": spec.get("room_id"),
            "check_in_date": check_in,
            "check_out_date": check_out,
            "guest_first_name": rm_first,
            "guest_last_name": rm_last,
            "guest_phone": phone,
            "guest_email": data.get("leader_email"),
            "booking_source": data.get("booking_source") or "DIRECT",
            "adults_count": int(spec.get("adults_count") or 2),
            "children_count": int(spec.get("children_count") or 0),
            "rate_per_night": spec.get("rate_per_night"),
            "reservation_notes": f"Group {grp.group_code}: {group_name}",
            "advance_payment": ZERO,
            "payment_method": pay_method,
            "instant_check_in": instant_check_in,
            "group_id": grp.id,
        }
        res = await rs.create_reservation(
            session, client_id, outlet_id, user_id, res_payload, actor_role=actor_role, _commit=False
        )
        created_reservations.append(res)

    total_group_grand = sum((money(r.grand_total) for r in created_reservations), ZERO)
    if advance_total > total_group_grand:
        await session.rollback()
        raise BookingError(
            f"Advance payment (₹{advance_total}) cannot exceed group total (₹{total_group_grand}).",
            "OVERPAYMENT",
        )

    # Allocate combined advance payment across created reservations' folios in the same atomic transaction
    remaining_adv = advance_total
    if remaining_adv > ZERO and created_reservations:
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
                _commit=False,
            )
            remaining_adv = money(remaining_adv - alloc)

    session.add(
        OperationalAuditLog(
            client_id=client_id,
            outlet_id=outlet_id,
            performed_by_user_id=user_id,
            entity_type="GROUP_BOOKING",
            entity_id=grp.id,
            action="CREATE_GROUP_BOOKING",
            new_state={
                "group_code": grp.group_code,
                "room_count": len(created_reservations),
                "grand_total": float(total_group_grand),
                "advance_payment": float(advance_total),
                "instant_check_in": instant_check_in,
            },
            notes=f"Created group {grp.group_code} ({group_name}) with {len(created_reservations)} room(s)",
        )
    )
    await session.commit()
    refreshed_res = [await rs.get_reservation_with_relations(session, int(r.id)) for r in created_reservations]
    return {
        "group": grp,
        "leader": leader,
        "reservations": refreshed_res,
    }


async def _load_group_summary(session: AsyncSession, client_id: int, outlet_id: int, group_id: int) -> Dict[str, Any]:
    grp = (
        (
            await session.execute(
                select(GroupBooking).where(
                    GroupBooking.id == group_id,
                    GroupBooking.client_id == client_id,
                    GroupBooking.outlet_id == outlet_id,
                )
            )
        )
        .scalars()
        .first()
    )
    if not grp:
        raise BookingError("Group booking not found.", "GROUP_NOT_FOUND")
    leader = await session.get(Guest, grp.leader_guest_id)
    res_list = list(
        (
            await session.execute(
                select(Reservation)
                .options(
                    selectinload(Reservation.guest),
                    selectinload(Reservation.room),
                    selectinload(Reservation.category),
                )
                .where(Reservation.group_id == grp.id)
                .order_by(Reservation.id.asc())
            )
        )
        .scalars()
        .all()
    )
    live_status = _compute_group_status(grp, res_list)
    if grp.status != live_status:
        grp.status = live_status
        await session.flush()
    active_res = [r for r in res_list if r.status not in ("CANCELLED", "NO_SHOW")]
    grand_total = sum((money(r.grand_total) for r in active_res), ZERO)
    paid_total = sum((money(r.paid_amount) for r in active_res), ZERO)
    check_in = min((r.check_in_date for r in res_list), default=None)
    check_out = max((r.check_out_date for r in res_list), default=None)
    return {
        "group": grp,
        "leader_name": f"{leader.first_name} {leader.last_name}".strip() if leader else None,
        "leader_phone": leader.phone if leader else None,
        "check_in_date": check_in.isoformat() if check_in else None,
        "check_out_date": check_out.isoformat() if check_out else None,
        "reservations": res_list,
        "room_count": len(res_list),
        "grand_total": float(grand_total),
        "paid_amount": float(paid_total),
        "balance_due": float(max(ZERO, money(grand_total - paid_total))),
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
        out.append(await _load_group_summary(session, client_id, outlet_id, int(g.id)))
    return out


async def group_bulk_check_in(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    group_id: int,
    user_id: Optional[int],
    actor_role: Optional[str] = None,
) -> Dict[str, Any]:
    """Checks in all RESERVED rooms in a group atomically, auto-assigning ready rooms if unassigned."""
    from app.services.operations import reservation_service as rs

    summary = await _load_group_summary(session, client_id, outlet_id, group_id)
    targets = [r for r in summary["reservations"] if r.status == "RESERVED"]
    if not targets:
        raise BookingError("No reserved rooms pending check-in in this group.", "INVALID_STATUS")

    today = business_today()
    for res in targets:
        if res.check_in_date > today:
            raise BookingError(
                f"Cannot bulk check-in group arriving on {res.check_in_date.isoformat()} before its check-in date.",
                "EARLY_CHECKIN_BLOCKED",
            )

    for res in targets:
        target_room_id = res.room_id
        if target_room_id is None:
            ready = await rs._pick_ready_room(
                session,
                outlet_id,
                res.category_id,
                res.check_in_date,
                res.check_out_date,
                is_shared_booking=bool(res.is_shared_booking),
                check_in_time=res.check_in_time,
                check_out_time=res.check_out_time,
            )
            if ready is None:
                await session.rollback()
                raise BookingError(
                    f"Not enough clean, available rooms to check in {res.reservation_code}.",
                    "NO_READY_ROOM",
                )
            target_room_id = ready.id
        await rs.check_in_guest(
            session,
            client_id,
            outlet_id,
            int(res.id),
            user_id,
            room_id=target_room_id,
            actor_role=actor_role,
            _commit=False,
        )

    await session.commit()
    return await _load_group_summary(session, client_id, outlet_id, group_id)


async def group_bulk_check_out(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    group_id: int,
    user_id: Optional[int],
) -> Dict[str, Any]:
    """Checks out all CHECKED_IN rooms in a group atomically and syncs group status."""
    from app.services.operations import reservation_service as rs

    summary = await _load_group_summary(session, client_id, outlet_id, group_id)
    targets = [r for r in summary["reservations"] if r.status == "CHECKED_IN"]
    if not targets:
        raise BookingError("No checked-in rooms pending check-out in this group.", "INVALID_STATUS")

    for res in targets:
        await rs.check_out_guest(session, client_id, outlet_id, int(res.id), user_id, _commit=False)

    updated = await _load_group_summary(session, client_id, outlet_id, group_id)
    await session.commit()
    return updated


async def settle_group_payment(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    group_id: int,
    user_id: Optional[int],
    amount: Decimal,
    payment_method: str,
) -> Dict[str, Any]:
    """Allocates a lump-sum group payment across open folios in the group in one atomic transaction."""
    from app.services.operations.folio_service import settle_folio_payment

    try:
        pay_amt = money(amount)
    except Exception:
        raise BookingError("Payment amount must be a valid finite number.", "INVALID_AMOUNT")
    if pay_amt <= ZERO:
        raise BookingError("Payment amount must be greater than zero.", "INVALID_AMOUNT")

    summary = await _load_group_summary(session, client_id, outlet_id, group_id)
    res_ids = [int(r.id) for r in summary["reservations"] if r.status not in ("CANCELLED", "NO_SHOW")]
    if not res_ids:
        raise BookingError("Group has no active reservations to settle.", "INVALID_STATUS")

    folios = list(
        (
            await session.execute(
                select(GuestFolio)
                .where(
                    GuestFolio.client_id == client_id,
                    GuestFolio.outlet_id == outlet_id,
                    GuestFolio.reservation_id.in_(res_ids),
                    GuestFolio.status == "OPEN",
                )
                .order_by(GuestFolio.id.asc())
            )
        )
        .scalars()
        .all()
    )
    total_due = sum((max(ZERO, money(f.grand_total) - money(f.paid_amount)) for f in folios), ZERO)
    if total_due <= ZERO:
        raise BookingError("Group has no outstanding balance.", "NO_BALANCE_DUE")
    if pay_amt > total_due:
        raise BookingError(
            f"Payment amount (₹{pay_amt}) exceeds total group balance due (₹{total_due}).",
            "OVERPAYMENT",
        )

    remaining = pay_amt
    pm = str(payment_method or "CASH").upper()
    for folio in folios:
        if remaining <= ZERO:
            break
        due = max(ZERO, money(folio.grand_total) - money(folio.paid_amount))
        if due <= ZERO:
            continue
        alloc = min(remaining, due)
        await settle_folio_payment(
            session,
            client_id,
            outlet_id,
            user_id,
            {"folio_id": folio.id, "amount": alloc, "payment_method": pm},
            _commit=False,
        )
        remaining = money(remaining - alloc)

    await session.commit()
    return await _load_group_summary(session, client_id, outlet_id, group_id)


async def cancel_group_booking(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    group_id: int,
    user_id: Optional[int],
    actor_role: Optional[str],
    reason: str,
) -> Dict[str, Any]:
    """Cancels all unarrived (RESERVED/WAITLISTED) reservations in a group atomically."""
    from app.services.operations import reservation_service as rs

    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise BookingError("A cancellation reason is required.", "REASON_REQUIRED")

    summary = await _load_group_summary(session, client_id, outlet_id, group_id)
    targets = [r for r in summary["reservations"] if r.status in ("RESERVED", "WAITLISTED")]
    if not targets:
        raise BookingError("No unarrived reservations left to cancel in this group.", "INVALID_STATUS")

    outlet = (await session.execute(select(Outlet).where(Outlet.id == outlet_id))).scalar_one_or_none()
    has_cancel_policy = bool(outlet and str(getattr(outlet, "cancel_penalty_type", "NONE") or "NONE").upper() != "NONE")

    for res in targets:
        paid = money(res.paid_amount or 0)
        retained_arg: Optional[Decimal] = None
        if paid > ZERO and not has_cancel_policy:
            retained_arg = ZERO
        await rs.cancel_reservation(
            session,
            client_id,
            outlet_id,
            int(res.id),
            user_id,
            actor_role,
            clean_reason,
            retained_fee=retained_arg,
            _commit=False,
        )

    updated = await _load_group_summary(session, client_id, outlet_id, group_id)
    await session.commit()
    return updated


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

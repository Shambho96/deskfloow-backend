from datetime import date, datetime, time, timedelta, timezone
import math
import secrets
from decimal import Decimal
from typing import Optional, Dict, Any, List, Tuple

from sqlalchemy import select, or_, and_, func, delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.outlet import Outlet
from app.models.room import Room
from app.models.room_category import RoomCategory
from app.models.guest import Guest
from app.models.reservation import Reservation
from app.models.folio import GuestFolio, FolioLineItem, FolioPayment
from app.models.housekeeping import HousekeepingTask, MaintenanceTicket
from app.models.audit_log import OperationalAuditLog
from app.models.pms_extensions import CategoryRateOverride, ReservationNightlyRate
from app.services.idempotency_service import check_or_lock_idempotency, finalize_idempotency
from app.services.tax_service import compute_room_charges_for_outlet, is_outlet_tax_inclusive, resolve_gst_rate
from app.services.operations.common import (
    ACTIVE_STAY_STATUSES,
    BLACKLIST_OVERRIDE_ROLES,
    ROOM_BLOCKED_STATUSES,
    ROOM_NOT_READY_STATUSES,
    TERMINAL_STATUSES,
    VALID_BOOKING_SOURCES,
    ZERO,
    BookingError,
    business_today,
    compute_room_charges,
    generate_random_code,
    generate_unique_code,
    money,
    to_business_date,
    utc_now,
    validate_guest_phone,
)

VALID_PAYMENT_METHODS = ("CASH", "UPI_QR", "CREDIT_CARD", "DEBIT_CARD", "BANK_TRANSFER")
CANCELLATION_ROLES = ("OWNER", "MANAGER")


# =============================================================================
# Availability primitives (lock order: Reservation -> RoomCategory -> Room(s by id))
# =============================================================================


def _overlaps(check_in: date, check_out: date):
    """Half-open [check_in, check_out) overlap against Reservation rows."""
    return and_(Reservation.check_in_date < check_out, Reservation.check_out_date > check_in)


def _date_range_overlaps_inclusive(check_in: date, check_out: date):
    """Inclusive date overlap pre-filter so same-day and same-day-turnover stays are loaded for exact time checks."""
    return and_(Reservation.check_in_date <= check_out, Reservation.check_out_date >= check_in)


def _parse_time_str(raw: Any, fallback: time) -> time:
    if raw is None or raw == "":
        return fallback
    if isinstance(raw, time):
        return raw.replace(tzinfo=None)
    cleaned = str(raw).strip()
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(cleaned, fmt).time()
        except ValueError:
            continue
    raise BookingError("Invalid time format. Expected HH:MM (24-hour).", "INVALID_TIME")


async def get_outlet_booking_policy(session: AsyncSession, outlet_id: int) -> Tuple[time, time, int]:
    """Returns (default_check_in_time, default_check_out_time, turnover_buffer_minutes) for the outlet."""
    from app.core.redis_client import cache_get_json, cache_set_json

    cache_key = f"outlet:{outlet_id}:booking_policy"
    cached = await cache_get_json(cache_key)
    if isinstance(cached, dict):
        try:
            ci_t = _parse_time_str(cached.get("ci"), time(12, 0))
            co_t = _parse_time_str(cached.get("co"), time(11, 0))
            buf = max(0, min(720, int(cached.get("buf", 30))))
            return ci_t, co_t, buf
        except Exception:
            pass

    row = (
        await session.execute(
            select(
                Outlet.default_check_in_time,
                Outlet.default_check_out_time,
                Outlet.turnover_buffer_minutes,
            ).where(Outlet.id == outlet_id)
        )
    ).first()
    if not row:
        return time(12, 0), time(11, 0), 30
    ci_t = row[0] or time(12, 0)
    co_t = row[1] or time(11, 0)
    buf = max(0, min(720, int(row[2] if row[2] is not None else 30)))
    await cache_set_json(
        cache_key,
        {"ci": ci_t.strftime("%H:%M"), "co": co_t.strftime("%H:%M"), "buf": buf},
        3600,
    )
    return ci_t, co_t, buf


def _stays_overlap_dt(
    ci1_d: date,
    ci1_t: time,
    co1_d: date,
    co1_t: time,
    ci2_d: date,
    ci2_t: time,
    co2_d: date,
    co2_t: time,
    buffer_minutes: int = 0,
) -> bool:
    s1 = datetime.combine(ci1_d, ci1_t)
    e1 = datetime.combine(co1_d, co1_t) + timedelta(minutes=buffer_minutes)
    s2 = datetime.combine(ci2_d, ci2_t)
    e2 = datetime.combine(co2_d, co2_t) + timedelta(minutes=buffer_minutes)
    return s1 < e2 and e1 > s2


def _peak_overlap_count_dt(
    stays: List[Tuple[int, date, time, date, time, bool]],
    req_ci_d: date,
    req_ci_t: time,
    req_co_d: date,
    req_co_t: time,
    buffer_minutes: int = 0,
) -> int:
    """Exact sweep-line peak concurrent stays over [req_start, req_end + buffer)."""
    req_s = datetime.combine(req_ci_d, req_ci_t)
    req_e = datetime.combine(req_co_d, req_co_t) + timedelta(minutes=buffer_minutes)
    intervals = [
        (datetime.combine(ci_d, ci_t), datetime.combine(co_d, co_t) + timedelta(minutes=buffer_minutes))
        for _, ci_d, ci_t, co_d, co_t, _ in stays
    ]
    points = sorted({req_s} | {max(req_s, min(req_e, s)) for s, e in intervals if s < req_e and e > req_s})
    peak = 0
    for pt in points:
        if pt >= req_e:
            continue
        cnt = sum(1 for s, e in intervals if s <= pt < e)
        if cnt > peak:
            peak = cnt
    return peak


def _default_hourly_rate(room: Optional[Room], category: RoomCategory) -> Decimal:
    if category.hourly_rate is not None:
        return money(category.hourly_rate)
    base = room.custom_price if room is not None and room.custom_price is not None else category.base_price
    return money(Decimal(base) / Decimal("12"))


def _compute_stay_units(
    check_in: date,
    check_in_time: time,
    check_out: date,
    check_out_time: time,
) -> Tuple[bool, int]:
    """Returns (is_hourly_booking, billable_units) — hours for same-day stays, nights for multi-day."""
    start_dt = datetime.combine(check_in, check_in_time)
    end_dt = datetime.combine(check_out, check_out_time)
    if end_dt <= start_dt:
        raise BookingError("Check-out date and time must be after check-in date and time.", "INVALID_DATES")
    if check_in == check_out:
        hours = max(1, math.ceil((end_dt - start_dt).total_seconds() / 3600))
        return True, hours
    return False, (check_out - check_in).days


def _maintenance_overlap(check_in: date, check_out: date):
    """Active out-of-order maintenance tickets whose inclusive block dates touch a night in [check_in, check_out) or same-day hourly stay."""
    upper_bound = (
        MaintenanceTicket.blocked_from_date <= check_in
        if check_in == check_out
        else MaintenanceTicket.blocked_from_date < check_out
    )
    return and_(
        MaintenanceTicket.is_room_ooo.is_(True),
        MaintenanceTicket.status.notin_(["RESOLVED", "CANCELLED"]),
        MaintenanceTicket.blocked_from_date.isnot(None),
        upper_bound,
        or_(MaintenanceTicket.blocked_to_date.is_(None), MaintenanceTicket.blocked_to_date >= check_in),
    )


def _assert_room_ready(room: Room, allow_shared_occupied: bool = False) -> None:
    if allow_shared_occupied and room.is_shared_room and room.status == "OCCUPIED":
        return
    if room.status in ROOM_NOT_READY_STATUSES:
        label = "under maintenance" if room.status in ROOM_BLOCKED_STATUSES else room.status.lower()
        raise BookingError(
            f"Room #{room.room_number} is {label} and cannot receive a guest right now.", "ROOM_NOT_READY"
        )


async def _lock_rooms(session: AsyncSession, outlet_id: int, room_ids: List[int]) -> Dict[int, Room]:
    ids = sorted({int(r) for r in room_ids if r})
    if not ids:
        return {}
    rows = (
        (
            await session.execute(
                select(Room)
                .where(Room.id.in_(ids), Room.outlet_id == outlet_id)
                .order_by(Room.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    return {r.id: r for r in rows}


def _peak_overlap_count(overlapping_stays: List[Tuple[int, date, date, bool]], check_in: date, check_out: date) -> int:
    """Returns max concurrent stays on any single night in [check_in, check_out)."""
    peak = 0
    curr = check_in
    while curr < check_out:
        cnt = sum(1 for _, ci, co, _ in overlapping_stays if ci <= curr < co)
        if cnt > peak:
            peak = cnt
        curr += timedelta(days=1)
    return peak


async def validate_room_availability(
    session: AsyncSession,
    outlet_id: int,
    room_id: int,
    check_in: date,
    check_out: date,
    exclude_reservation_id: Optional[int] = None,
    locked_room: Optional[Room] = None,
    is_shared_booking: bool = False,
    check_in_time: Optional[time] = None,
    check_out_time: Optional[time] = None,
) -> bool:
    """Locks the room (unless already locked), enforces exact time-window + buffer & private/shared rules."""
    if (
        locked_room is not None
        and locked_room.id == room_id
        and locked_room.outlet_id == outlet_id
        and locked_room.is_active
    ):
        room = locked_room
    else:
        room = (
            (
                await session.execute(
                    select(Room)
                    .where(Room.id == room_id, Room.outlet_id == outlet_id, Room.is_active == True)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            .scalars()
            .first()
        )
    if not room:
        raise BookingError("Selected room does not belong to this property or is inactive.", "ROOM_NOT_FOUND")
    if room.status in ROOM_BLOCKED_STATUSES:
        raise BookingError(f"Room #{room.room_number} is currently under maintenance.", "ROOM_MAINTENANCE")

    blocked = (
        await session.execute(
            select(MaintenanceTicket.id)
            .where(MaintenanceTicket.room_id == room_id, _maintenance_overlap(check_in, check_out))
            .limit(1)
        )
    ).first()
    if blocked:
        raise BookingError(
            f"Room #{room.room_number} is blocked for maintenance during these dates.", "ROOM_MAINTENANCE"
        )

    def_ci, def_co, buf = await get_outlet_booking_policy(session, outlet_id)
    req_ci_t = check_in_time or def_ci
    req_co_t = check_out_time or def_co

    today = business_today()
    stmt = select(
        Reservation.id,
        Reservation.check_in_date,
        Reservation.check_in_time,
        Reservation.check_out_date,
        Reservation.check_out_time,
        Reservation.is_shared_booking,
        Reservation.status,
    ).where(
        Reservation.outlet_id == outlet_id,
        Reservation.room_id == room_id,
        Reservation.status.in_(ACTIVE_STAY_STATUSES),
        or_(
            _date_range_overlaps_inclusive(check_in, check_out),
            and_(Reservation.status == "CHECKED_IN", Reservation.check_out_date < today),
        ),
    )
    if exclude_reservation_id:
        stmt = stmt.where(Reservation.id != exclude_reservation_id)
    raw_rows = (await session.execute(stmt.with_for_update())).all()
    overlapping = []
    for r in raw_rows:
        eff_co_d = max(r[3], today + timedelta(days=1)) if (r[6] == "CHECKED_IN" and r[3] < today) else r[3]
        if _stays_overlap_dt(
            r[1], r[2] or def_ci, eff_co_d, r[4] or def_co, check_in, req_ci_t, check_out, req_co_t, buf
        ):
            overlapping.append((int(r[0]), r[1], r[2] or def_ci, eff_co_d, r[4] or def_co, bool(r[5])))
    if is_shared_booking and (not room.is_shared_room or int(room.bed_capacity or 1) <= 1):
        raise BookingError(
            f"Room #{room.room_number} is a private room and does not support shared bed bookings.",
            "SHARED_NOT_SUPPORTED",
        )
    if not overlapping:
        return True
    if not is_shared_booking:
        return False
    if any(not shared for _, _, _, _, _, shared in overlapping):
        return False
    peak = _peak_overlap_count_dt(overlapping, check_in, req_ci_t, check_out, req_co_t, buf)
    return peak < int(room.bed_capacity)


async def _blocked_rooms_by_night(
    session: AsyncSession, outlet_id: int, category_id: int, check_in: date, check_out: date
) -> List[Tuple[int, date, Optional[date]]]:
    rows = (
        await session.execute(
            select(MaintenanceTicket.room_id, MaintenanceTicket.blocked_from_date, MaintenanceTicket.blocked_to_date)
            .join(Room, Room.id == MaintenanceTicket.room_id)
            .where(
                MaintenanceTicket.outlet_id == outlet_id,
                Room.category_id == category_id,
                Room.is_active == True,
                Room.status.notin_(ROOM_BLOCKED_STATUSES),
                _maintenance_overlap(check_in, check_out),
            )
        )
    ).all()
    return [(r[0], r[1], r[2]) for r in rows]


def _count_blocked(blocks: List[Tuple[int, date, Optional[date]]], night: date) -> int:
    return len({rid for rid, frm, to in blocks if frm <= night and (to is None or night <= to)})


async def validate_category_availability(
    session: AsyncSession,
    outlet_id: int,
    category_id: int,
    check_in: date,
    check_out: date,
    exclude_reservation_id: Optional[int] = None,
    is_shared_booking: bool = False,
    check_in_time: Optional[time] = None,
    check_out_time: Optional[time] = None,
) -> int:
    """Locks the category row and verifies >= 1 sellable room (or bed for shared bookings)
    across the requested [check_in_dt, check_out_dt + buffer) window."""
    category = (
        (
            await session.execute(
                select(RoomCategory)
                .where(RoomCategory.id == category_id, RoomCategory.outlet_id == outlet_id)
                .with_for_update()
            )
        )
        .scalars()
        .first()
    )
    if not category:
        raise BookingError(f"Room category #{category_id} not found.", "CATEGORY_NOT_FOUND")

    active_rooms = (
        await session.execute(
            select(Room.id, Room.is_shared_room, Room.bed_capacity).where(
                Room.outlet_id == outlet_id,
                Room.category_id == category_id,
                Room.is_active == True,
                Room.status.notin_(ROOM_BLOCKED_STATUSES),
            )
        )
    ).all()
    total_rooms = len(active_rooms)
    if total_rooms <= 0:
        raise BookingError(f"No active rooms configured in {category.name}.", "CATEGORY_SOLD_OUT")

    def_ci, def_co, buf = await get_outlet_booking_policy(session, outlet_id)
    req_ci_t = check_in_time or def_ci
    req_co_t = check_out_time or def_co
    req_s = datetime.combine(check_in, req_ci_t)
    req_e = datetime.combine(check_out, req_co_t) + timedelta(minutes=buf)

    today = business_today()
    res_stmt = select(
        Reservation.room_id,
        Reservation.check_in_date,
        Reservation.check_in_time,
        Reservation.check_out_date,
        Reservation.check_out_time,
        Reservation.is_shared_booking,
        Reservation.status,
    ).where(
        Reservation.outlet_id == outlet_id,
        Reservation.category_id == category_id,
        Reservation.status.in_(ACTIVE_STAY_STATUSES),
        or_(
            _date_range_overlaps_inclusive(check_in, check_out),
            and_(Reservation.status == "CHECKED_IN", Reservation.check_out_date < today),
        ),
    )
    if exclude_reservation_id:
        res_stmt = res_stmt.where(Reservation.id != exclude_reservation_id)
    raw_overlapping = (await session.execute(res_stmt)).all()
    overlapping_intervals = []
    for rid, ci_d, ci_t, co_d, co_t, shared, st in raw_overlapping:
        eff_co_d = max(co_d, today + timedelta(days=1)) if (st == "CHECKED_IN" and co_d < today) else co_d
        s = datetime.combine(ci_d, ci_t or def_ci)
        e = datetime.combine(eff_co_d, co_t or def_co) + timedelta(minutes=buf)
        if s < req_e and e > req_s:
            overlapping_intervals.append((int(rid) if rid is not None else None, s, e, bool(shared)))

    blocks = await _blocked_rooms_by_night(session, outlet_id, category_id, check_in, check_out)
    room_meta = {
        int(rid): (bool(is_shared), max(1, int(cap or 1)) if is_shared else 1) for rid, is_shared, cap in active_rooms
    }

    # Check every unique timestamp slice in [req_s, req_e), including maintenance block boundary dates
    block_points = set()
    for _, b_from, b_to in blocks:
        if b_from:
            b_start_dt = datetime.combine(b_from, time.min)
            if b_start_dt < req_e:
                block_points.add(max(req_s, b_start_dt))
        if b_to:
            b_after_dt = datetime.combine(b_to + timedelta(days=1), time.min)
            if req_s < b_after_dt < req_e:
                block_points.add(b_after_dt)

    check_points = sorted({req_s} | {max(req_s, min(req_e, s)) for _, s, e, _ in overlapping_intervals} | block_points)
    min_available: Optional[int] = None
    for pt in check_points:
        if pt >= req_e:
            continue
        pt_date = pt.date()
        blocked_ids = {
            int(rid) for rid, b_from, b_to in blocks if b_from <= pt_date and (b_to is None or pt_date <= b_to)
        }
        stays_here = [(rid, shared) for rid, s, e, shared in overlapping_intervals if s <= pt < e]
        unassigned_private = sum(1 for rid, shared in stays_here if rid is None and not shared)
        unassigned_shared = sum(1 for rid, shared in stays_here if rid is None and shared)
        assigned_by_room: Dict[int, List[bool]] = {}
        for rid, shared in stays_here:
            if rid is not None:
                assigned_by_room.setdefault(rid, []).append(shared)

        if is_shared_booking:
            empty_room_caps: List[int] = []
            partial_shared_beds = 0
            for rid, (is_shared, cap) in room_meta.items():
                if rid in blocked_ids:
                    continue
                room_stays = assigned_by_room.get(rid, [])
                if not room_stays:
                    empty_room_caps.append(cap if is_shared else 1)
                elif is_shared and cap > 1 and all(room_stays):
                    partial_shared_beds += max(0, cap - len(room_stays))
            # Reserve full empty rooms for unassigned private bookings first (consume smallest rooms first)
            empty_room_caps.sort()
            remaining_empty_caps = empty_room_caps[unassigned_private:]
            available_slots = sum(remaining_empty_caps) + partial_shared_beds
            avail = available_slots - unassigned_shared
            if avail <= 0:
                raise BookingError(
                    f"All {category.name} rooms/beds are booked during {pt.strftime('%d %b %H:%M')}.",
                    "CATEGORY_SOLD_OUT",
                )
        else:
            occupied_room_ids = set(assigned_by_room.keys()) | blocked_ids
            unassigned_here = unassigned_private + unassigned_shared
            avail = len(set(room_meta.keys()) - occupied_room_ids) - unassigned_here
            if avail <= 0:
                raise BookingError(
                    f"All {total_rooms} {category.name} rooms are booked during {pt.strftime('%d %b %H:%M')}.",
                    "CATEGORY_SOLD_OUT",
                )
        min_available = avail if min_available is None else min(min_available, avail)
    return int(min_available or 0)


# =============================================================================
# Loading helpers
# =============================================================================


async def get_reservation_with_relations(session: AsyncSession, res_id: int) -> Reservation:
    """Eager loads guest, room and category (fresh from DB) for GraphQL serialization."""
    stmt = (
        select(Reservation)
        .where(Reservation.id == res_id)
        .options(selectinload(Reservation.guest), selectinload(Reservation.room), selectinload(Reservation.category))
        .execution_options(populate_existing=True)
    )
    res = (await session.execute(stmt)).scalars().first()
    if not res:
        raise BookingError(f"Reservation ID {res_id} not found.", "RESERVATION_NOT_FOUND")
    return res


async def _load_for_update(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    load_folios: bool = True,
) -> Reservation:
    opts = [
        selectinload(Reservation.guest),
        selectinload(Reservation.room),
        selectinload(Reservation.category),
    ]
    if load_folios:
        opts.extend(
            [
                selectinload(Reservation.folios).selectinload(GuestFolio.line_items),
                selectinload(Reservation.folios).selectinload(GuestFolio.payments),
            ]
        )
    stmt = (
        select(Reservation)
        .where(Reservation.id == reservation_id)
        .options(*opts)
        .with_for_update(of=Reservation)
        .execution_options(populate_existing=True)
    )
    res = (await session.execute(stmt)).scalars().first()
    if not res or res.client_id != client_id or res.outlet_id != outlet_id:
        raise BookingError("Reservation not found.", "RESERVATION_NOT_FOUND")
    return res


def _primary_folio(res: Reservation) -> Optional[GuestFolio]:
    folios = sorted(res.folios or [], key=lambda f: f.id)
    return folios[0] if folios else None


def default_rate(room: Optional[Room], category: RoomCategory) -> Decimal:
    """Room.custom_price overrides the category base price (BUG-08)."""
    if room is not None and room.custom_price is not None:
        return money(room.custom_price)
    return money(category.base_price)


def _snapshot(res: Reservation) -> Dict[str, Any]:
    return {
        "status": res.status,
        "guest_id": res.guest_id,
        "room_id": res.room_id,
        "category_id": res.category_id,
        "check_in": str(res.check_in_date),
        "check_out": str(res.check_out_date),
        "adults": res.adults_count,
        "children": res.children_count,
        "rate_per_night": float(res.rate_per_night),
        "total_room_charges": float(res.total_room_charges),
        "tax_amount": float(res.tax_amount),
        "grand_total": float(res.grand_total),
        "paid_amount": float(res.paid_amount),
    }


def _audit(
    session, client_id, outlet_id, user_id, action, res_id, old=None, new=None, notes=None, entity_type="RESERVATION"
):
    session.add(
        OperationalAuditLog(
            client_id=client_id,
            outlet_id=outlet_id,
            action=action,
            entity_type=entity_type,
            entity_id=res_id,
            old_state=old,
            new_state=new,
            notes=notes,
            performed_by_user_id=user_id,
        )
    )


def refund_due(folio: Optional[GuestFolio]) -> Decimal:
    if not folio:
        return ZERO
    return max(ZERO, money(folio.paid_amount) - money(folio.grand_total))


def _recalculate_folio_totals(res: Reservation, folio: Optional[GuestFolio]) -> None:
    if not folio or folio.status not in ("OPEN", "SETTLED"):
        return
    folio.subtotal = money(sum((money(li.total_amount) - money(li.tax_amount) for li in folio.line_items), ZERO))
    folio.tax_total = money(sum((money(li.tax_amount) for li in folio.line_items), ZERO))
    folio.grand_total = max(ZERO, money(folio.subtotal + folio.tax_total - money(folio.discount_amount or 0)))
    res.tax_amount = money(folio.tax_total)
    res.grand_total = money(folio.grand_total)
    _refresh_folio_status(folio)


def _apply_room_pricing(
    res: Reservation,
    folio: Optional[GuestFolio],
    rate: Decimal,
    units: int,
    tax_rate_override: Optional[Decimal] = None,
    is_hourly: Optional[bool] = None,
    tax_inclusive: bool = False,
) -> None:
    """Single authoritative tariff + folio recomputation. Never hides an overpayment (refund due is derived)."""
    hourly = bool(res.is_hourly_booking) if is_hourly is None else bool(is_hourly)
    gross_total, tax_rate, tax, grand = compute_room_charges(rate, units, tax_rate_override=tax_rate_override)
    if tax_inclusive and tax_rate > ZERO:
        total = money(gross_total * Decimal("100") / (Decimal("100") + tax_rate))
        tax = money(gross_total - total)
        grand = gross_total
    else:
        total = gross_total
    res.rate_per_night = money(rate)
    res.total_room_charges = total
    res.tax_amount = tax
    res.grand_total = grand
    if not folio or folio.status not in ("OPEN", "SETTLED"):
        return
    room_items = [li for li in folio.line_items if li.charge_category == "ROOM_CHARGE"]
    room_item = room_items[0] if room_items else None
    if room_item:
        room_item.description = (
            f"Room Tariff ({units} hour{'s' if units != 1 else ''} @ ₹{money(rate)}/hr)"
            if hourly
            else f"Room Tariff ({units} night{'s' if units != 1 else ''} @ ₹{money(rate)}/nt)"
        )
        room_item.unit_price = money(rate)
        room_item.quantity = units
        room_item.tax_rate = tax_rate
        room_item.tax_amount = tax
        room_item.total_amount = grand
        for extra_room_item in room_items[1:]:
            folio.line_items.remove(extra_room_item)
    _recalculate_folio_totals(res, folio)


def _apply_exact_room_pricing(
    res: Reservation,
    folio: Optional[GuestFolio],
    avg_rate: Decimal,
    total_sub: Decimal,
    effective_tax_rate: Decimal,
    total_tax: Decimal,
    total_grand: Decimal,
    units: int,
    *,
    is_hourly: bool = False,
) -> None:
    """Applies pre-computed exact per-night room charges (zero rounding drift for variable-rate stays)."""
    res.rate_per_night = money(avg_rate)
    res.total_room_charges = money(total_sub)
    res.tax_amount = money(total_tax)
    res.grand_total = money(total_grand)
    if not folio or folio.status not in ("OPEN", "SETTLED"):
        return
    room_items = [li for li in folio.line_items if li.charge_category == "ROOM_CHARGE"]
    room_item = room_items[0] if room_items else None
    if room_item:
        room_item.description = (
            f"Room Tariff ({units} hour{'s' if units != 1 else ''} @ ₹{money(avg_rate)}/hr)"
            if is_hourly
            else f"Room Tariff ({units} night{'s' if units != 1 else ''} · avg ₹{money(avg_rate)}/nt)"
        )
        room_item.unit_price = money(avg_rate)
        room_item.quantity = units
        room_item.tax_rate = money(effective_tax_rate)
        room_item.tax_amount = money(total_tax)
        room_item.total_amount = money(total_grand)
        for extra_room_item in room_items[1:]:
            folio.line_items.remove(extra_room_item)
    _recalculate_folio_totals(res, folio)


async def _recompute_meal_plan_for_folio(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    user_id: Optional[int],
    res: Reservation,
    folio: Optional[GuestFolio],
    effective_check_out: date,
) -> None:
    """Recomputes meal plan line items on folio when stay dates, guest counts, or rates change."""
    if not res.meal_plan_id or not folio or folio.status not in ("OPEN", "SETTLED"):
        return
    from app.models.meal_plan import MealPlan
    from app.services.meal_plan_service import calculate_meal_plan_charges

    plan = await session.get(MealPlan, int(res.meal_plan_id))
    if not plan:
        return
    prefix = f"{plan.code} · "
    old_meal_items = [li for li in list(folio.line_items) if (li.description or "").startswith(prefix)]
    for old_li in old_meal_items:
        folio.line_items.remove(old_li)
        await session.delete(old_li)

    _, meal_items, _, _, meal_grand = await calculate_meal_plan_charges(
        session,
        outlet_id,
        int(res.meal_plan_id),
        res.check_in_date,
        effective_check_out,
        res.adults_count,
        res.children_count,
        money(res.rate_per_night),
    )
    for m_item in meal_items:
        li = FolioLineItem(
            client_id=client_id,
            outlet_id=outlet_id,
            folio_id=folio.id,
            charge_category=m_item["charge_category"],
            description=m_item["description"],
            unit_price=m_item["unit_price"],
            quantity=m_item["quantity"],
            tax_rate=m_item["tax_rate"],
            tax_amount=m_item["tax_amount"],
            total_amount=m_item["total_amount"],
            posted_by_user_id=user_id,
            posted_at=utc_now(),
        )
        folio.line_items.append(li)
        session.add(li)
    res.meal_charges_total = meal_grand
    _recalculate_folio_totals(res, folio)


def _refresh_folio_status(folio: GuestFolio, user_id: Optional[int] = None) -> None:
    folio.balance_due = max(ZERO, money(folio.grand_total) - money(folio.paid_amount))
    if folio.status not in ("OPEN", "SETTLED"):
        return
    if folio.balance_due == ZERO and money(folio.paid_amount) == money(folio.grand_total):
        if folio.status != "SETTLED":
            folio.status = "SETTLED"
            folio.closed_at = utc_now()
            folio.closed_by_user_id = user_id
    else:
        # Outstanding balance OR refund due to guest (handled outside the PMS) keeps the folio open.
        folio.status = "OPEN"
        folio.closed_at = None
        folio.closed_by_user_id = None


def _validate_occupancy(category: RoomCategory, adults: int, children: int) -> None:
    if adults is None or int(adults) < 1:
        raise BookingError("At least one adult is required.", "INVALID_GUEST_COUNT")
    if children is None or int(children) < 0:
        raise BookingError("Children count cannot be negative.", "INVALID_GUEST_COUNT")
    if int(adults) > int(category.max_adults) or int(children) > int(category.max_children):
        raise BookingError(
            f"{category.name} allows at most {category.max_adults} adult(s) and {category.max_children} child(ren).",
            "OCCUPANCY_EXCEEDED",
        )


def _enforce_blacklist(guest: Guest, actor_role: Optional[str], override_reason: Optional[str]) -> bool:
    """Returns True when an authorized override is applied; raises otherwise for blacklisted guests."""
    if not guest or not guest.is_blacklisted:
        return False
    reason = (override_reason or "").strip()
    if (actor_role or "").upper() not in BLACKLIST_OVERRIDE_ROLES:
        raise BookingError(
            "This guest is blacklisted. You are not authorized to override the blacklist.",
            "BLACKLIST_OVERRIDE_FORBIDDEN",
        )
    if not reason:
        detail = f" Reason on file: {guest.blacklist_reason}." if guest.blacklist_reason else ""
        raise BookingError(
            f"This guest is blacklisted.{detail} Provide an override reason to continue.", "GUEST_BLACKLISTED"
        )
    return True


def _parse_dob(raw: Any) -> Optional[date]:
    from datetime import datetime as _dt

    if not raw or not str(raw).strip():
        return None
    try:
        return _dt.strptime(str(raw).strip(), "%Y-%m-%d").date()
    except ValueError:
        raise BookingError("Date of birth must be in YYYY-MM-DD format.", "INVALID_DATE")


async def _get_or_create_guest(
    session: AsyncSession, client_id: int, outlet_id: int, phone: str, data: Dict[str, Any]
) -> Guest:
    guest = (
        (await session.execute(select(Guest).where(Guest.client_id == client_id, Guest.phone == phone)))
        .scalars()
        .first()
    )
    dob = _parse_dob(data.get("date_of_birth"))
    city = (data.get("city") or "").strip() or None
    state = (data.get("state") or "").strip() or None
    purpose = (data.get("purpose_of_visit") or "").strip().upper() or None
    if guest is None:
        first = (data.get("guest_first_name") or "").strip()
        if not first:
            raise BookingError("Guest first name is required.", "GUEST_NAME_REQUIRED")
        guest = Guest(
            client_id=client_id,
            outlet_id=outlet_id,
            first_name=first,
            last_name=(data.get("guest_last_name") or "").strip() or "-",
            phone=phone,
            email=(data.get("guest_email") or "").strip() or None,
            id_type=data.get("id_type"),
            id_number=data.get("id_number"),
            tags=list(data.get("special_requests") or []),
            date_of_birth=dob,
            city=city,
            state=state,
            purpose_of_visit=purpose,
        )
        try:
            async with session.begin_nested():
                session.add(guest)
                await session.flush()
        except IntegrityError:
            guest = (
                (await session.execute(select(Guest).where(Guest.client_id == client_id, Guest.phone == phone)))
                .scalars()
                .first()
            )
            if guest is None:
                raise
        return guest
    if not guest.outlet_id:
        guest.outlet_id = outlet_id
    if data.get("id_type"):
        guest.id_type = data["id_type"]
    if data.get("id_number"):
        guest.id_number = data["id_number"]
    if dob:
        guest.date_of_birth = dob
    if city:
        guest.city = city
    if state:
        guest.state = state
    if purpose:
        guest.purpose_of_visit = purpose
    if data.get("special_requests"):
        tags = list(guest.tags or [])
        for req in data["special_requests"]:
            if req not in tags:
                tags.append(str(req))
        guest.tags = tags
    return guest


async def _pick_ready_room(
    session,
    outlet_id,
    category_id,
    check_in,
    check_out,
    is_shared_booking: bool = False,
    check_in_time: Optional[time] = None,
    check_out_time: Optional[time] = None,
) -> Optional[Room]:
    # Pre-filter out rooms with maintenance blocks in SQL to avoid N+1 locking loops
    blocked_room_ids = select(MaintenanceTicket.room_id).where(
        MaintenanceTicket.outlet_id == outlet_id,
        _maintenance_overlap(check_in, check_out),
    )
    stmt = select(Room.id).where(
        Room.outlet_id == outlet_id,
        Room.category_id == category_id,
        Room.is_active == True,
        Room.id.notin_(blocked_room_ids),
    )
    if is_shared_booking:
        stmt = stmt.where(
            or_(
                Room.status == "AVAILABLE",
                and_(Room.status == "OCCUPIED", Room.is_shared_room == True, Room.bed_capacity > 1),
            )
        )
    else:
        stmt = stmt.where(Room.status == "AVAILABLE")

    candidates = (await session.execute(stmt.order_by(Room.room_number))).scalars().all()
    for rid in candidates:
        try:
            if await validate_room_availability(
                session,
                outlet_id,
                rid,
                check_in,
                check_out,
                is_shared_booking=is_shared_booking,
                check_in_time=check_in_time,
                check_out_time=check_out_time,
            ):
                room = await session.get(Room, rid)
                if room:
                    _assert_room_ready(room, allow_shared_occupied=is_shared_booking)
                    return room
        except BookingError:
            continue
    return None


async def _vacate_room_if_empty(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    room: Room,
    exclude_reservation_id: int,
    notes: str,
) -> None:
    """Marks a room CLEANING and creates a housekeeping task only when no other guest stays CHECKED_IN."""
    remaining_in_house = (
        await session.execute(
            select(Reservation.id)
            .where(
                Reservation.outlet_id == outlet_id,
                Reservation.room_id == room.id,
                Reservation.id != exclude_reservation_id,
                Reservation.status == "CHECKED_IN",
            )
            .limit(1)
        )
    ).first()
    if remaining_in_house:
        room.status = "OCCUPIED"
        return
    room.status = "CLEANING"
    existing_open_hk = (
        await session.execute(
            select(HousekeepingTask.id)
            .where(
                HousekeepingTask.client_id == client_id,
                HousekeepingTask.outlet_id == outlet_id,
                HousekeepingTask.room_id == room.id,
                HousekeepingTask.status.in_(("PENDING", "IN_PROGRESS")),
            )
            .limit(1)
        )
    ).first()
    if not existing_open_hk:
        session.add(_housekeeping_task(client_id, outlet_id, room.id, notes))


def _housekeeping_task(client_id, outlet_id, room_id, notes, priority="NORMAL") -> HousekeepingTask:
    return HousekeepingTask(
        client_id=client_id,
        outlet_id=outlet_id,
        room_id=room_id,
        task_type="DEPARTURE_CLEAN",
        priority=priority,
        status="PENDING",
        room_status_before="DIRTY",
        room_status_after="CLEAN",
        notes=notes,
    )


# =============================================================================
# Create
# =============================================================================


async def create_reservation(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    user_id: Optional[int],
    data: Dict[str, Any],
    actor_role: Optional[str] = None,
    *,
    _commit: bool = True,
) -> Reservation:
    """Creates ONE reservation for ONE room/category with guest upsert, folio, optional advance payment and
    optional atomic instant check-in, all inside a single transaction."""
    idempotency_key = data.get("idempotency_key")
    saved, is_new = await check_or_lock_idempotency(
        session, client_id, outlet_id, idempotency_key, "createReservation", data
    )
    if not is_new and saved is not None and saved.get("reservation_id"):
        return await get_reservation_with_relations(session, int(saved["reservation_id"]))

    check_in: date = data["check_in_date"]
    check_out: date = data["check_out_date"]
    def_ci, def_co, _ = await get_outlet_booking_policy(session, outlet_id)
    check_in_t = _parse_time_str(data.get("check_in_time"), def_ci)
    check_out_t = _parse_time_str(data.get("check_out_time"), def_co)
    is_hourly, billable_units = _compute_stay_units(check_in, check_in_t, check_out, check_out_t)
    if check_in < business_today():
        raise BookingError("Check-in date cannot be in the past.", "PAST_CHECKIN_DATE")

    phone = validate_guest_phone(data.get("guest_phone"))
    if not (data.get("guest_first_name") or "").strip():
        raise BookingError("Guest first name is required.", "GUEST_NAME_REQUIRED")

    booking_source = str(data.get("booking_source") or "WALKIN").upper()
    if booking_source not in VALID_BOOKING_SOURCES:
        raise BookingError(f"Unsupported booking source {booking_source}.", "INVALID_SOURCE")
    payment_method = str(data.get("payment_method") or "CASH").upper()
    if payment_method not in VALID_PAYMENT_METHODS:
        raise BookingError(f"Unsupported payment method {payment_method}.", "INVALID_PAYMENT_METHOD")

    category_id = int(data["category_id"])
    is_shared_booking = bool(data.get("is_shared_booking"))

    # Lock order: category -> room
    is_waitlisted = bool(data.get("is_waitlisted", False))
    instant = bool(data.get("instant_check_in"))
    if is_waitlisted and instant:
        raise BookingError("Waitlisted bookings cannot be checked in immediately.", "INVALID_STATUS")

    category = await session.get(RoomCategory, category_id)
    if not category or category.client_id != client_id or category.outlet_id != outlet_id or not category.is_active:
        raise BookingError("Room category not found for this outlet.", "CATEGORY_NOT_FOUND")
    adults = int(data.get("adults_count") if data.get("adults_count") is not None else 1)
    children = int(data.get("children_count") if data.get("children_count") is not None else 0)
    _validate_occupancy(category, adults, children)

    room: Optional[Room] = None
    room_id = None if is_waitlisted else data.get("room_id")

    if not is_waitlisted:
        await validate_category_availability(
            session,
            outlet_id,
            category_id,
            check_in,
            check_out,
            is_shared_booking=is_shared_booking,
            check_in_time=check_in_t,
            check_out_time=check_out_t,
        )
        if room_id:
            if not await validate_room_availability(
                session,
                outlet_id,
                int(room_id),
                check_in,
                check_out,
                is_shared_booking=is_shared_booking,
                check_in_time=check_in_t,
                check_out_time=check_out_t,
            ):
                raise BookingError(
                    f"Room is full or booked during {check_in} {check_in_t.strftime('%H:%M')} → {check_out} {check_out_t.strftime('%H:%M')}.",
                    "ROOM_UNAVAILABLE",
                )
            room = await session.get(Room, int(room_id))
            if room.category_id and room.category_id != category_id:
                raise BookingError(
                    "Selected room does not belong to the selected room category.", "ROOM_CATEGORY_MISMATCH"
                )
            if instant or check_in <= business_today():
                _assert_room_ready(room, allow_shared_occupied=is_shared_booking)
        elif instant:
            room = await _pick_ready_room(
                session,
                outlet_id,
                category_id,
                check_in,
                check_out,
                is_shared_booking=is_shared_booking,
                check_in_time=check_in_t,
                check_out_time=check_out_t,
            )
            if room is None:
                raise BookingError(f"No clean, available {category.name} room is ready for check-in.", "NO_READY_ROOM")

    guest = await _get_or_create_guest(session, client_id, outlet_id, phone, data)
    blacklist_overridden = _enforce_blacklist(guest, actor_role, data.get("blacklist_override_reason"))

    raw_rate = data.get("rate_per_night")
    nightly_breakdown: List[Tuple[date, Decimal]] = []
    has_dynamic_overrides = False
    if raw_rate is not None:
        rate = money(raw_rate)
    elif is_hourly:
        rate = _default_hourly_rate(room, category)
    else:
        from app.services.operations.pms_extensions_service import (
            compute_nightly_room_charges,
            resolve_nightly_rates,
        )

        resolved_nights, has_dynamic_overrides = await resolve_nightly_rates(
            session, outlet_id, category, room, check_in, check_out, adults, children
        )
        if has_dynamic_overrides and resolved_nights:
            nightly_breakdown = resolved_nights
            total, tax_rate, tax, grand, rate = await compute_nightly_room_charges(
                session, outlet_id, nightly_breakdown
            )
        else:
            rate = resolved_nights[0][1] if resolved_nights else default_rate(room, category)
    if rate < ZERO:
        raise BookingError("Room rate cannot be negative.", "INVALID_RATE")
    if not has_dynamic_overrides:
        total, tax_rate, tax, grand = await compute_room_charges_for_outlet(
            session, outlet_id, rate, billable_units, is_hourly=is_hourly
        )

    meal_plan_id = data.get("meal_plan_id")
    meal_items: List[Dict[str, Any]] = []
    meal_sub = ZERO
    meal_tax = ZERO
    meal_grand = ZERO
    if meal_plan_id:
        from app.services.meal_plan_service import calculate_meal_plan_charges

        _, meal_items, meal_sub, meal_tax, meal_grand = await calculate_meal_plan_charges(
            session,
            outlet_id,
            int(meal_plan_id),
            check_in,
            check_out,
            adults,
            children,
            rate,
        )

    combined_tax = money(tax + meal_tax)
    combined_grand = money(grand + meal_grand)
    combined_sub = money(total + meal_sub)

    advance = money(data.get("advance_payment") or 0)
    if advance < ZERO:
        raise BookingError("Advance payment cannot be negative.", "INVALID_AMOUNT")
    if is_waitlisted and advance > ZERO:
        raise BookingError("Advance payments cannot be collected on waitlisted bookings.", "INVALID_AMOUNT")
    if advance > combined_grand:
        raise BookingError(
            f"Advance payment (₹{advance}) cannot exceed the booking total (₹{combined_grand}).", "OVERPAYMENT"
        )

    guest_snapshot = (
        f"{(data.get('guest_first_name') or '').strip()} {(data.get('guest_last_name') or '').strip()}".strip()
    )
    res = Reservation(
        reservation_code=await generate_unique_code(
            session, Reservation.reservation_code, Reservation.outlet_id, outlet_id, "RES"
        ),
        client_id=client_id,
        outlet_id=outlet_id,
        guest_id=guest.id,
        room_id=room.id if room else None,
        category_id=category_id,
        check_in_date=check_in,
        check_out_date=check_out,
        check_in_time=check_in_t,
        check_out_time=check_out_t,
        is_hourly_booking=is_hourly,
        booked_hours=billable_units if is_hourly else None,
        eta=(data.get("eta") or "").strip() or None,
        status="WAITLISTED" if is_waitlisted else "RESERVED",
        booking_source=booking_source,
        purpose_of_visit=(data.get("purpose_of_visit") or "").strip().upper() or None,
        adults_count=adults,
        children_count=children,
        special_requests=list(data.get("special_requests") or []),
        reservation_notes=(data.get("reservation_notes") or "").strip() or None,
        rate_per_night=rate,
        total_room_charges=total,
        tax_amount=combined_tax,
        grand_total=combined_grand,
        paid_amount=ZERO,
        idempotency_key=idempotency_key,
        registration_token=secrets.token_urlsafe(24),
        registration_token_expires_at=datetime.combine(check_out + timedelta(days=1), time.max, tzinfo=timezone.utc),
        meal_plan_id=int(meal_plan_id) if meal_plan_id else None,
        meal_charges_total=meal_grand,
        is_shared_booking=is_shared_booking,
        group_id=data.get("group_id"),
        ota_booking_ref=(data.get("ota_booking_ref") or "").strip() or None,
        ota_commission_pct=money(data["ota_commission_pct"]) if data.get("ota_commission_pct") is not None else None,
        is_prepaid_by_ota=bool(data.get("is_prepaid_by_ota", False)),
        guest_name_snapshot=guest_snapshot or None,
    )
    session.add(res)
    await session.flush()

    folio = GuestFolio(
        folio_number=await generate_unique_code(
            session, GuestFolio.folio_number, GuestFolio.outlet_id, outlet_id, "FOL"
        ),
        client_id=client_id,
        outlet_id=outlet_id,
        reservation_id=res.id,
        guest_id=guest.id,
        status="OPEN",
        subtotal=combined_sub,
        tax_total=combined_tax,
        grand_total=combined_grand,
        paid_amount=ZERO,
        balance_due=combined_grand,
    )
    session.add(folio)
    await session.flush()
    session.add(
        FolioLineItem(
            client_id=client_id,
            outlet_id=outlet_id,
            folio_id=folio.id,
            charge_category="ROOM_CHARGE",
            description=(
                f"Room Tariff ({billable_units} hour{'s' if billable_units != 1 else ''} @ ₹{rate}/hr)"
                if is_hourly
                else f"Room Tariff ({billable_units} night{'s' if billable_units != 1 else ''} @ ₹{rate}/nt)"
            ),
            unit_price=rate,
            quantity=billable_units,
            tax_rate=tax_rate,
            tax_amount=tax,
            total_amount=grand,
            posted_by_user_id=user_id,
            posted_at=utc_now(),
        )
    )
    for m_item in meal_items:
        session.add(
            FolioLineItem(
                client_id=client_id,
                outlet_id=outlet_id,
                folio_id=folio.id,
                charge_category=m_item["charge_category"],
                description=m_item["description"],
                unit_price=m_item["unit_price"],
                quantity=m_item["quantity"],
                tax_rate=m_item["tax_rate"],
                tax_amount=m_item["tax_amount"],
                total_amount=m_item["total_amount"],
                posted_by_user_id=user_id,
                posted_at=utc_now(),
            )
        )

    for stay_day, day_rate in nightly_breakdown:
        session.add(
            ReservationNightlyRate(
                client_id=client_id,
                outlet_id=outlet_id,
                reservation_id=res.id,
                stay_date=stay_day,
                rate=day_rate,
            )
        )

    if advance > ZERO:
        session.add(
            FolioPayment(
                client_id=client_id,
                outlet_id=outlet_id,
                folio_id=folio.id,
                amount=advance,
                payment_method=payment_method,
                receipt_number=generate_random_code("RCP"),
                received_by_user_id=user_id,
                payment_date=utc_now(),
            )
        )
        folio.paid_amount = advance
        res.paid_amount = advance
    _refresh_folio_status(folio, user_id)

    _audit(
        session,
        client_id,
        outlet_id,
        user_id,
        "CREATE_RESERVATION",
        res.id,
        new={
            "code": res.reservation_code,
            "room_id": res.room_id,
            "source": booking_source,
            "total": float(grand),
            "advance": float(advance),
            "payment_method": payment_method if advance else None,
        },
    )
    if blacklist_overridden:
        _audit(
            session,
            client_id,
            outlet_id,
            user_id,
            "BLACKLIST_OVERRIDE",
            res.id,
            new={
                "guest_id": guest.id,
                "role": actor_role,
                "blacklist_reason": guest.blacklist_reason,
                "at": utc_now().isoformat(),
            },
            notes=(data.get("blacklist_override_reason") or "").strip(),
        )

    if instant:
        res.status = "CHECKED_IN"
        res.actual_check_in_time = utc_now()
        room.status = "OCCUPIED"
        # Ensure occupied room never lingers in the cleaning queue while guest is in-house
        await session.execute(
            delete(HousekeepingTask).where(
                HousekeepingTask.client_id == client_id,
                HousekeepingTask.outlet_id == outlet_id,
                HousekeepingTask.room_id == room.id,
                HousekeepingTask.status.in_(["PENDING", "IN_PROGRESS"]),
            )
        )
        _audit(
            session,
            client_id,
            outlet_id,
            user_id,
            "CHECK_IN",
            res.id,
            notes=f"Instant check-in into Room #{room.room_number}",
        )

    res.guest = guest
    res.room = room
    res.category = category

    await session.flush()
    await finalize_idempotency(
        session,
        client_id,
        idempotency_key,
        201,
        {"reservation_id": res.id, "reservation_code": res.reservation_code, "folio_id": folio.id},
    )
    if _commit:
        await session.commit()
    else:
        await session.flush()
    return res


# =============================================================================
# Check-in / Check-out
# =============================================================================


async def _has_blacklist_override(session: AsyncSession, reservation_id: int) -> bool:
    row = (
        await session.execute(
            select(OperationalAuditLog.id)
            .where(
                OperationalAuditLog.entity_type == "RESERVATION",
                OperationalAuditLog.entity_id == reservation_id,
                OperationalAuditLog.action == "BLACKLIST_OVERRIDE",
            )
            .limit(1)
        )
    ).first()
    return row is not None


async def check_in_guest(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    user_id: Optional[int],
    room_id: Optional[int] = None,
    actor_role: Optional[str] = None,
    blacklist_override_reason: Optional[str] = None,
    *,
    _commit: bool = True,
) -> Reservation:
    res = await _load_for_update(session, client_id, outlet_id, reservation_id, load_folios=False)
    if res.status == "CHECKED_IN":
        return res
    if res.status != "RESERVED":
        raise BookingError(f"Cannot check in a {res.status.lower()} reservation.", "INVALID_STATUS")

    overridden = False
    if res.guest and res.guest.is_blacklisted and not await _has_blacklist_override(session, res.id):
        overridden = _enforce_blacklist(res.guest, actor_role, blacklist_override_reason)

    if res.room_id is None:
        if room_id is None:
            raise BookingError("Please assign a physical room before checking in this guest.", "ROOM_REQUIRED")
        if not await validate_room_availability(
            session,
            outlet_id,
            int(room_id),
            res.check_in_date,
            res.check_out_date,
            res.id,
            is_shared_booking=bool(res.is_shared_booking),
            check_in_time=res.check_in_time,
            check_out_time=res.check_out_time,
        ):
            raise BookingError("Selected room is already occupied or full for these stay dates.", "ROOM_UNAVAILABLE")
        target = await session.get(Room, int(room_id))
        if target.category_id and target.category_id != res.category_id:
            raise BookingError(
                "Selected room is in a different category. Use Change Room to confirm the price difference first.",
                "ROOM_CATEGORY_MISMATCH",
            )
        _assert_room_ready(target, allow_shared_occupied=bool(res.is_shared_booking))
        res.room_id = target.id
        res.room = target
        room = target
    else:
        room = (await _lock_rooms(session, outlet_id, [res.room_id])).get(res.room_id)
        if room is None:
            raise BookingError("Assigned room no longer exists.", "ROOM_NOT_FOUND")
        _assert_room_ready(room, allow_shared_occupied=bool(res.is_shared_booking))
        res.room = room

    res.status = "CHECKED_IN"
    res.actual_check_in_time = utc_now()
    room.status = "OCCUPIED"

    # Early Check-In Fee (MISSING-04)
    outlet_obj = (await session.execute(select(Outlet).where(Outlet.id == outlet_id))).scalar_one_or_none()
    if outlet_obj and money(getattr(outlet_obj, "early_checkin_fee", ZERO) or ZERO) > ZERO:
        local_dt = res.actual_check_in_time.astimezone(timezone(timedelta(hours=5, minutes=30)))
        if local_dt.date() == res.check_in_date:
            std_ci = datetime.combine(res.check_in_date, outlet_obj.default_check_in_time or time(12, 0))
            grace = int(getattr(outlet_obj, "early_checkin_grace_mins", 60) or 60)
            if local_dt.replace(tzinfo=None) < (std_ci - timedelta(minutes=grace)):
                early_fee = money(outlet_obj.early_checkin_fee)
                early_sub, gst_r, early_tax, early_grand = await compute_room_charges_for_outlet(
                    session, outlet_id, early_fee, 1
                )
                folio_ci = (
                    (
                        await session.execute(
                            select(GuestFolio)
                            .options(selectinload(GuestFolio.line_items), selectinload(GuestFolio.payments))
                            .where(GuestFolio.reservation_id == res.id)
                        )
                    )
                    .scalars()
                    .first()
                )
                if folio_ci:
                    session.add(
                        FolioLineItem(
                            client_id=client_id,
                            outlet_id=outlet_id,
                            folio_id=folio_ci.id,
                            charge_category="EARLY_CHECKIN",
                            description=f"Early Check-In Fee (before {std_ci.strftime('%H:%M')})",
                            unit_price=early_fee,
                            quantity=1,
                            tax_rate=gst_r,
                            tax_amount=early_tax,
                            total_amount=early_grand,
                            posted_by_user_id=user_id,
                            posted_at=utc_now(),
                        )
                    )
                    folio_ci.subtotal = money(folio_ci.subtotal + early_sub)
                    folio_ci.tax_total = money(folio_ci.tax_total + early_tax)
                    folio_ci.grand_total = max(
                        ZERO, money(folio_ci.subtotal + folio_ci.tax_total - money(folio_ci.discount_amount))
                    )
                    folio_ci.balance_due = max(ZERO, money(folio_ci.grand_total - folio_ci.paid_amount))
                    res.tax_amount = money(folio_ci.tax_total)
                    res.grand_total = folio_ci.grand_total
                    _refresh_folio_status(folio_ci, user_id)
    # Ensure occupied room never appears in Housekeeping cleaning queue until guest checks out
    await session.execute(
        delete(HousekeepingTask).where(
            HousekeepingTask.client_id == client_id,
            HousekeepingTask.outlet_id == outlet_id,
            HousekeepingTask.room_id == room.id,
            HousekeepingTask.status.in_(["PENDING", "IN_PROGRESS"]),
        )
    )
    _audit(
        session, client_id, outlet_id, user_id, "CHECK_IN", res.id, notes=f"Guest checked into Room #{room.room_number}"
    )
    if overridden:
        _audit(
            session,
            client_id,
            outlet_id,
            user_id,
            "BLACKLIST_OVERRIDE",
            res.id,
            new={"guest_id": res.guest_id, "role": actor_role, "stage": "CHECK_IN", "at": utc_now().isoformat()},
            notes=(blacklist_override_reason or "").strip(),
        )
    if _commit:
        await session.commit()
    else:
        await session.flush()
    return res


async def check_out_guest(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    user_id: Optional[int],
    *,
    _commit: bool = True,
) -> Reservation:
    """Check-out. Early departure is charged only for nights actually stayed (policy 1); scheduled dates are kept."""
    res = await _load_for_update(session, client_id, outlet_id, reservation_id)
    if res.status == "CHECKED_OUT":
        return res
    if res.status != "CHECKED_IN":
        raise BookingError(
            f"Only checked-in reservations can be checked out (current status: {res.status}).", "INVALID_STATUS"
        )

    now = utc_now()
    actual_date = to_business_date(now)
    folio = _primary_folio(res)
    if not res.is_hourly_booking:
        scheduled_nights = (res.check_out_date - res.check_in_date).days
        # Minimum one chargeable night (pre-existing rule); a same-day departure is charged one night.
        stayed_nights = max(1, (actual_date - res.check_in_date).days)

        if actual_date < res.check_out_date and stayed_nights < scheduled_nights:
            before = _snapshot(res)
            original_total = money(res.grand_total)
            saved_nightly = (
                (
                    await session.execute(
                        select(ReservationNightlyRate)
                        .where(ReservationNightlyRate.reservation_id == res.id)
                        .order_by(ReservationNightlyRate.stay_date.asc())
                    )
                )
                .scalars()
                .all()
            )
            if saved_nightly:
                from app.services.operations.pms_extensions_service import compute_nightly_room_charges

                stayed_end = res.check_in_date + timedelta(days=stayed_nights)
                stayed_list = [(nr.stay_date, money(nr.rate)) for nr in saved_nightly if nr.stay_date < stayed_end]
                if len(stayed_list) == stayed_nights:
                    t_sub, t_tr, t_tax, t_grand, t_avg = await compute_nightly_room_charges(
                        session, outlet_id, stayed_list
                    )
                    _apply_exact_room_pricing(res, folio, t_avg, t_sub, t_tr, t_tax, t_grand, stayed_nights)
                else:
                    resolved_tax_rate = await resolve_gst_rate(
                        session, outlet_id, "ROOM_CHARGE", money(res.rate_per_night)
                    )
                    tax_inc = await is_outlet_tax_inclusive(session, outlet_id)
                    _apply_room_pricing(
                        res,
                        folio,
                        money(res.rate_per_night),
                        stayed_nights,
                        tax_rate_override=resolved_tax_rate,
                        tax_inclusive=tax_inc,
                    )
            else:
                resolved_tax_rate = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", money(res.rate_per_night))
                tax_inc = await is_outlet_tax_inclusive(session, outlet_id)
                _apply_room_pricing(
                    res,
                    folio,
                    money(res.rate_per_night),
                    stayed_nights,
                    tax_rate_override=resolved_tax_rate,
                    tax_inclusive=tax_inc,
                )
            await _recompute_meal_plan_for_folio(
                session,
                client_id,
                outlet_id,
                user_id,
                res,
                folio,
                res.check_in_date + timedelta(days=stayed_nights),
            )
            _audit(
                session,
                client_id,
                outlet_id,
                user_id,
                "EARLY_CHECKOUT_ADJUSTMENT",
                res.id,
                old=before,
                new={
                    **_snapshot(res),
                    "scheduled_nights": scheduled_nights,
                    "nights_stayed": stayed_nights,
                    "actual_checkout_date": actual_date.isoformat(),
                    "original_total": float(original_total),
                    "revised_total": float(res.grand_total),
                    "adjustment": float(money(res.grand_total) - original_total),
                    "refund_due": float(refund_due(folio)),
                },
            )
        elif actual_date > res.check_out_date and stayed_nights > scheduled_nights:
            before = _snapshot(res)
            original_total = money(res.grand_total)
            saved_nightly = (
                (
                    await session.execute(
                        select(ReservationNightlyRate)
                        .where(ReservationNightlyRate.reservation_id == res.id)
                        .order_by(ReservationNightlyRate.stay_date.asc())
                    )
                )
                .scalars()
                .all()
            )
            stayed_end = res.check_in_date + timedelta(days=stayed_nights)
            extra_overrides = (
                (
                    await session.execute(
                        select(CategoryRateOverride).where(
                            CategoryRateOverride.outlet_id == outlet_id,
                            CategoryRateOverride.category_id == res.category_id,
                            CategoryRateOverride.rate_date >= res.check_out_date,
                            CategoryRateOverride.rate_date < stayed_end,
                        )
                    )
                )
                .scalars()
                .all()
            )
            if saved_nightly or extra_overrides:
                from app.services.operations.pms_extensions_service import (
                    compute_nightly_room_charges,
                    resolve_nightly_rates,
                )

                saved_map = {nr.stay_date: money(nr.rate) for nr in saved_nightly}
                resolved_all, _ = await resolve_nightly_rates(
                    session,
                    outlet_id,
                    res.category,
                    res.room,
                    res.check_in_date,
                    stayed_end,
                    res.adults_count,
                    res.children_count,
                )
                fallback_map = dict(resolved_all)
                stayed_list: List[Tuple[date, Decimal]] = []
                for offset in range(stayed_nights):
                    sday = res.check_in_date + timedelta(days=offset)
                    if sday in saved_map:
                        stayed_list.append((sday, saved_map[sday]))
                    elif sday < res.check_out_date:
                        stayed_list.append((sday, money(res.rate_per_night)))
                    else:
                        stayed_list.append((sday, fallback_map.get(sday, money(res.rate_per_night))))
                t_sub, t_tr, t_tax, t_grand, t_avg = await compute_nightly_room_charges(session, outlet_id, stayed_list)
                _apply_exact_room_pricing(res, folio, t_avg, t_sub, t_tr, t_tax, t_grand, stayed_nights)
            else:
                resolved_tax_rate = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", money(res.rate_per_night))
                tax_inc = await is_outlet_tax_inclusive(session, outlet_id)
                _apply_room_pricing(
                    res,
                    folio,
                    money(res.rate_per_night),
                    stayed_nights,
                    tax_rate_override=resolved_tax_rate,
                    tax_inclusive=tax_inc,
                )
            await _recompute_meal_plan_for_folio(
                session,
                client_id,
                outlet_id,
                user_id,
                res,
                folio,
                res.check_in_date + timedelta(days=stayed_nights),
            )
            _audit(
                session,
                client_id,
                outlet_id,
                user_id,
                "OVERSTAY_CHECKOUT_ADJUSTMENT",
                res.id,
                old=before,
                new={
                    **_snapshot(res),
                    "scheduled_nights": scheduled_nights,
                    "nights_stayed": stayed_nights,
                    "actual_checkout_date": actual_date.isoformat(),
                    "original_total": float(original_total),
                    "revised_total": float(res.grand_total),
                    "adjustment": float(money(res.grand_total) - original_total),
                },
            )

    res.status = "CHECKED_OUT"
    res.actual_check_out_time = now
    res.registration_token_expires_at = now
    res.pos_order_token = None

    # Late Check-Out Fee (MISSING-04)
    outlet_co = (await session.execute(select(Outlet).where(Outlet.id == outlet_id))).scalar_one_or_none()
    if folio and outlet_co and money(getattr(outlet_co, "late_checkout_fee", ZERO) or ZERO) > ZERO:
        local_co = now.astimezone(timezone(timedelta(hours=5, minutes=30)))
        if local_co.date() == res.check_out_date:
            std_co = datetime.combine(res.check_out_date, outlet_co.default_check_out_time or time(11, 0))
            grace_co = int(getattr(outlet_co, "late_checkout_grace_mins", 60) or 60)
            if local_co.replace(tzinfo=None) > (std_co + timedelta(minutes=grace_co)):
                late_fee = money(outlet_co.late_checkout_fee)
                late_sub, gst_r, late_tax, late_grand = await compute_room_charges_for_outlet(
                    session, outlet_id, late_fee, 1
                )
                session.add(
                    FolioLineItem(
                        client_id=client_id,
                        outlet_id=outlet_id,
                        folio_id=folio.id,
                        charge_category="LATE_CHECKOUT",
                        description=f"Late Check-Out Fee (after {std_co.strftime('%H:%M')})",
                        unit_price=late_fee,
                        quantity=1,
                        tax_rate=gst_r,
                        tax_amount=late_tax,
                        total_amount=late_grand,
                        posted_by_user_id=user_id,
                        posted_at=now,
                    )
                )
                folio.subtotal = money(folio.subtotal + late_sub)
                folio.tax_total = money(folio.tax_total + late_tax)
                folio.grand_total = max(ZERO, money(folio.subtotal + folio.tax_total - money(folio.discount_amount)))
                folio.balance_due = max(ZERO, money(folio.grand_total - folio.paid_amount))
                res.tax_amount = money(folio.tax_total)
                res.grand_total = folio.grand_total

    if folio:
        _refresh_folio_status(folio, user_id)

    if res.room_id:
        room = (await _lock_rooms(session, outlet_id, [res.room_id])).get(res.room_id)
        if room:
            remaining_in_house = (
                await session.execute(
                    select(Reservation.id)
                    .where(
                        Reservation.outlet_id == outlet_id,
                        Reservation.room_id == room.id,
                        Reservation.id != res.id,
                        Reservation.status == "CHECKED_IN",
                    )
                    .limit(1)
                )
            ).first()
            if remaining_in_house:
                room.status = "OCCUPIED"
            else:
                room.status = "CLEANING"
                # Replace any stale active tasks on this room so check-out leaves exactly one clean DEPARTURE_CLEAN task
                await session.execute(
                    delete(HousekeepingTask).where(
                        HousekeepingTask.client_id == client_id,
                        HousekeepingTask.outlet_id == outlet_id,
                        HousekeepingTask.room_id == room.id,
                        HousekeepingTask.status.in_(["PENDING", "IN_PROGRESS"]),
                    )
                )
                session.add(
                    _housekeeping_task(
                        client_id,
                        outlet_id,
                        room.id,
                        f"Auto-dispatched turnover after check-out of {res.guest.full_name if res.guest else 'guest'}",
                    )
                )
    _audit(
        session,
        client_id,
        outlet_id,
        user_id,
        "CHECK_OUT",
        res.id,
        new={
            "actual_checkout_date": actual_date.isoformat(),
            "balance_due": float(folio.balance_due) if folio else 0.0,
        },
    )
    if _commit:
        await session.commit()
    else:
        await session.flush()
    return res


async def revert_check_out(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    user_id: Optional[int],
    reason: Optional[str] = None,
) -> Reservation:
    """Reverts a CHECKED_OUT reservation back to CHECKED_IN (In-House), restores room to OCCUPIED, and clears pending turnover cleaning."""
    from sqlalchemy import delete as _sql_delete

    res = await _load_for_update(session, client_id, outlet_id, reservation_id)
    if res.status == "CHECKED_IN":
        return res
    if res.status != "CHECKED_OUT":
        raise BookingError(
            f"Only checked-out reservations can be reverted to In-House (current status: {res.status}).",
            "INVALID_STATUS",
        )
    if not res.room_id:
        raise BookingError(
            "Cannot revert check-out because no physical room is linked to this reservation.", "ROOM_REQUIRED"
        )

    room = (await _lock_rooms(session, outlet_id, [res.room_id])).get(res.room_id)
    if not room or not room.is_active:
        raise BookingError("Assigned room no longer exists or is inactive.", "ROOM_NOT_FOUND")
    if room.status in ROOM_BLOCKED_STATUSES:
        raise BookingError(
            f"Room #{room.room_number} is currently under maintenance ({room.status}).", "ROOM_NOT_READY"
        )

    is_shared_revert = bool(res.is_shared_booking and room.is_shared_room and int(room.bed_capacity or 1) > 1)
    # Ensure no other guest is currently checked into this private room
    if not is_shared_revert:
        other_in_house = (
            await session.execute(
                select(Reservation.id)
                .where(
                    Reservation.outlet_id == outlet_id,
                    Reservation.room_id == room.id,
                    Reservation.id != res.id,
                    Reservation.status == "CHECKED_IN",
                )
                .limit(1)
            )
        ).first()
        if other_in_house or room.status == "OCCUPIED":
            raise BookingError(
                f"Room #{room.room_number} is already occupied by another checked-in guest.",
                "ROOM_UNAVAILABLE",
            )

    # Also verify no conflicting future/shared reservations took this room/bed after checkout
    if not await validate_room_availability(
        session,
        outlet_id,
        room.id,
        res.check_in_date,
        res.check_out_date,
        exclude_reservation_id=res.id,
        locked_room=room,
        is_shared_booking=bool(res.is_shared_booking),
        check_in_time=res.check_in_time,
        check_out_time=res.check_out_time,
    ):
        raise BookingError(
            f"Room #{room.room_number} has a conflicting reservation or is full for these stay dates.",
            "ROOM_UNAVAILABLE",
        )

    before = _snapshot(res)
    folio = _primary_folio(res)
    scheduled_nights = max(1, (res.check_out_date - res.check_in_date).days)

    # Restore full scheduled nights tariff if early check-out had shortened billed nights
    if folio and not res.is_hourly_booking:
        room_items = [li for li in folio.line_items if li.charge_category == "ROOM_CHARGE"]
        billed_nights = sum(int(li.quantity or 0) for li in room_items)
        if room_items and billed_nights != scheduled_nights:
            saved_nightly = (
                (
                    await session.execute(
                        select(ReservationNightlyRate)
                        .where(ReservationNightlyRate.reservation_id == res.id)
                        .order_by(ReservationNightlyRate.stay_date.asc())
                    )
                )
                .scalars()
                .all()
            )
            if saved_nightly and len(saved_nightly) == scheduled_nights:
                from app.services.operations.pms_extensions_service import compute_nightly_room_charges

                full_list = [(nr.stay_date, money(nr.rate)) for nr in saved_nightly]
                t_sub, t_tr, t_tax, t_grand, t_avg = await compute_nightly_room_charges(session, outlet_id, full_list)
                _apply_exact_room_pricing(res, folio, t_avg, t_sub, t_tr, t_tax, t_grand, scheduled_nights)
            else:
                resolved_tax_rate = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", money(res.rate_per_night))
                tax_inc = await is_outlet_tax_inclusive(session, outlet_id)
                _apply_room_pricing(
                    res,
                    folio,
                    money(res.rate_per_night),
                    scheduled_nights,
                    tax_rate_override=resolved_tax_rate,
                    tax_inclusive=tax_inc,
                )
            await _recompute_meal_plan_for_folio(session, client_id, outlet_id, user_id, res, folio, res.check_out_date)
        else:
            _refresh_folio_status(folio, user_id)
    elif folio:
        _refresh_folio_status(folio, user_id)

    res.status = "CHECKED_IN"
    res.actual_check_out_time = None
    room.status = "OCCUPIED"

    # Remove active auto-dispatched departure cleaning task for this room since guest is back in-house
    await session.execute(
        _sql_delete(HousekeepingTask).where(
            HousekeepingTask.client_id == client_id,
            HousekeepingTask.outlet_id == outlet_id,
            HousekeepingTask.room_id == room.id,
            HousekeepingTask.task_type == "DEPARTURE_CLEAN",
            HousekeepingTask.status.in_(["PENDING", "IN_PROGRESS"]),
        )
    )

    clean_reason = (reason or "").strip() or "Front-desk reverted check-out back to In-House via Kanban"
    _audit(
        session,
        client_id,
        outlet_id,
        user_id,
        "REVERT_CHECK_OUT",
        res.id,
        old=before,
        new={**_snapshot(res), "room_number": room.room_number, "room_status": room.status},
        notes=clean_reason,
    )
    await session.commit()
    return res


# =============================================================================
# Room change / category change (policy 2)
# =============================================================================


def quote_room_change(
    res: Reservation,
    target_room: Room,
    target_category: RoomCategory,
    *,
    old_tax_rate_override: Optional[Decimal] = None,
    new_tax_rate_override: Optional[Decimal] = None,
    tax_inclusive: bool = False,
) -> Dict[str, Any]:
    is_hourly = bool(res.is_hourly_booking)
    units = max(1, int(res.booked_hours or 1)) if is_hourly else max(1, (res.check_out_date - res.check_in_date).days)
    current_rate = money(res.rate_per_night)
    category_changed = target_category.id != res.category_id
    if category_changed:
        new_rate = (
            _default_hourly_rate(target_room, target_category)
            if is_hourly
            else default_rate(target_room, target_category)
        )
    else:
        new_rate = current_rate

    def _calc_total(rate: Decimal, qty: int, tr_override: Optional[Decimal]) -> Decimal:
        gross, _, _, excl_grand = compute_room_charges(rate, qty, tax_rate_override=tr_override)
        return gross if tax_inclusive else excl_grand

    current_total = _calc_total(current_rate, units, old_tax_rate_override)

    past_nights = 0
    remaining_units = units
    if res.status == "CHECKED_IN" and not is_hourly:
        stayed = (business_today() - res.check_in_date).days
        if 0 < stayed < units:
            past_nights = stayed
            remaining_units = units - stayed

    if past_nights > 0 and category_changed:
        past_total = _calc_total(current_rate, past_nights, old_tax_rate_override)
        rem_total = _calc_total(new_rate, remaining_units, new_tax_rate_override)
        new_total = money(past_total + rem_total)
    else:
        new_total = _calc_total(new_rate, units, new_tax_rate_override if category_changed else old_tax_rate_override)

    return {
        "reservation_id": res.id,
        "target_room_id": target_room.id,
        "target_room_number": target_room.room_number,
        "current_category_id": res.category_id,
        "current_category_name": res.category.name if res.category else "",
        "target_category_id": target_category.id,
        "target_category_name": target_category.name,
        "category_changed": category_changed,
        "nights": units,
        "past_nights": past_nights,
        "remaining_nights": remaining_units,
        "is_hourly": is_hourly,
        "current_rate": current_rate,
        "new_rate": new_rate,
        "current_total": current_total,
        "new_total": new_total,
        "difference": money(new_total - current_total),
        "requires_confirmation": category_changed and new_rate != current_rate,
    }


async def get_room_change_quote(session, client_id, outlet_id, reservation_id, new_room_id) -> Dict[str, Any]:
    res = await get_reservation_with_relations(session, reservation_id)
    if res.client_id != client_id or res.outlet_id != outlet_id:
        raise BookingError("Reservation not found.", "RESERVATION_NOT_FOUND")
    room = (
        (await session.execute(select(Room).where(Room.id == new_room_id, Room.outlet_id == outlet_id)))
        .scalars()
        .first()
    )
    if not room or not room.is_active:
        raise BookingError("Target room does not belong to this property or is inactive.", "ROOM_NOT_FOUND")
    cat = await session.get(RoomCategory, room.category_id or res.category_id)
    is_hourly = bool(res.is_hourly_booking)
    units = max(1, int(res.booked_hours or 1)) if is_hourly else max(1, (res.check_out_date - res.check_in_date).days)
    old_rate = money(res.rate_per_night)
    new_rate = (
        (_default_hourly_rate(room, cat) if is_hourly else default_rate(room, cat))
        if cat.id != res.category_id
        else old_rate
    )
    old_basis = max(old_rate, money(old_rate * units)) if is_hourly else old_rate
    new_basis = max(new_rate, money(new_rate * units)) if is_hourly else new_rate
    old_tr = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", old_basis)
    new_tr = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", new_basis)
    tax_inc = await is_outlet_tax_inclusive(session, outlet_id)
    return quote_room_change(
        res,
        room,
        cat,
        old_tax_rate_override=old_tr,
        new_tax_rate_override=new_tr,
        tax_inclusive=tax_inc,
    )


def _price_confirmation_error(q: Dict[str, Any]) -> BookingError:
    direction = "upgrade" if q["difference"] > 0 else "downgrade"
    return BookingError(
        f"Category {direction} from {q['current_category_name']} to {q['target_category_name']} changes the rate "
        f"from ₹{q['current_rate']} to ₹{q['new_rate']}/night (total ₹{q['current_total']} → ₹{q['new_total']}, "
        f"difference ₹{q['difference']}). Staff confirmation is required.",
        "PRICE_CONFIRMATION_REQUIRED",
    )


async def reassign_room(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    new_room_id: int,
    user_id: Optional[int],
    confirm_price_change: bool = False,
) -> Reservation:
    res = await _load_for_update(session, client_id, outlet_id, reservation_id)
    if res.status not in ACTIVE_STAY_STATUSES:
        raise BookingError(f"Cannot reassign room for a {res.status.lower()} reservation.", "INVALID_STATUS")
    if res.room_id == new_room_id:
        return res

    target = (
        (await session.execute(select(Room).where(Room.id == new_room_id, Room.outlet_id == outlet_id)))
        .scalars()
        .first()
    )
    if not target or not target.is_active:
        raise BookingError("Target room does not belong to this property or is inactive.", "ROOM_NOT_FOUND")
    target_category = await session.get(RoomCategory, target.category_id or res.category_id)
    is_hourly = bool(res.is_hourly_booking)
    units = max(1, int(res.booked_hours or 1)) if is_hourly else max(1, (res.check_out_date - res.check_in_date).days)
    old_rate_q = money(res.rate_per_night)
    new_rate_q = (
        (_default_hourly_rate(target, target_category) if is_hourly else default_rate(target, target_category))
        if target_category.id != res.category_id
        else old_rate_q
    )
    old_basis_q = max(old_rate_q, money(old_rate_q * units)) if is_hourly else old_rate_q
    new_basis_q = max(new_rate_q, money(new_rate_q * units)) if is_hourly else new_rate_q
    old_tr_q = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", old_basis_q)
    new_tr_q = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", new_basis_q)
    tax_inc_q = await is_outlet_tax_inclusive(session, outlet_id)
    quote = quote_room_change(
        res,
        target,
        target_category,
        old_tax_rate_override=old_tr_q,
        new_tax_rate_override=new_tr_q,
        tax_inclusive=tax_inc_q,
    )
    if quote["requires_confirmation"] and not confirm_price_change:
        raise _price_confirmation_error(quote)
    is_shared = bool(res.is_shared_booking)
    if quote["category_changed"]:
        _validate_occupancy(target_category, res.adults_count, res.children_count)
        await validate_category_availability(
            session,
            outlet_id,
            target_category.id,
            res.check_in_date,
            res.check_out_date,
            res.id,
            is_shared_booking=is_shared,
            check_in_time=res.check_in_time,
            check_out_time=res.check_out_time,
        )

    old_room_id = res.room_id
    rooms = await _lock_rooms(session, outlet_id, [old_room_id, new_room_id])
    locked_target = rooms.get(new_room_id)
    if not locked_target or not locked_target.is_active:
        raise BookingError("Target room does not belong to this property or is inactive.", "ROOM_NOT_FOUND")
    if not await validate_room_availability(
        session,
        outlet_id,
        new_room_id,
        res.check_in_date,
        res.check_out_date,
        res.id,
        locked_room=locked_target,
        is_shared_booking=is_shared,
        check_in_time=res.check_in_time,
        check_out_time=res.check_out_time,
    ):
        raise BookingError("Target room is occupied or reserved for the stay period.", "ROOM_UNAVAILABLE")
    if res.status == "CHECKED_IN":
        _assert_room_ready(locked_target, allow_shared_occupied=is_shared)

    before = _snapshot(res)
    res.room_id = new_room_id
    res.room = locked_target
    if quote["category_changed"]:
        old_rate = money(res.rate_per_night)
        res.category_id = target_category.id
        res.category = target_category
        # Clear stale prior-category nightly overrides so Night Audit & checkout honor the confirmed room change rate
        await session.execute(delete(ReservationNightlyRate).where(ReservationNightlyRate.reservation_id == res.id))
        folio = _primary_folio(res)
        tax_inc = await is_outlet_tax_inclusive(session, outlet_id)
        if quote["past_nights"] > 0 and folio and folio.status in ("OPEN", "SETTLED"):
            past_n = quote["past_nights"]
            rem_n = quote["remaining_nights"]
            old_tax_rate = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", old_rate)
            new_tax_rate = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", quote["new_rate"])
            p_gross, p_tr, p_tax, p_grand = compute_room_charges(old_rate, past_n, tax_rate_override=old_tax_rate)
            r_gross, r_tr, r_tax, r_grand = compute_room_charges(
                quote["new_rate"], rem_n, tax_rate_override=new_tax_rate
            )
            if tax_inc:
                p_sub = money(p_gross * Decimal("100") / (Decimal("100") + p_tr)) if p_tr > ZERO else p_gross
                p_tax, p_grand = money(p_gross - p_sub), p_gross
                r_sub = money(r_gross * Decimal("100") / (Decimal("100") + r_tr)) if r_tr > ZERO else r_gross
                r_tax, r_grand = money(r_gross - r_sub), r_gross
            else:
                p_sub, r_sub = p_gross, r_gross

            res.rate_per_night = quote["new_rate"]
            res.total_room_charges = money(p_sub + r_sub)
            room_items = [li for li in folio.line_items if li.charge_category == "ROOM_CHARGE"]
            if room_items:
                first_li = room_items[0]
                first_li.description = (
                    f"Room Tariff — Prior Room ({past_n} night{'s' if past_n != 1 else ''} @ ₹{old_rate}/nt)"
                )
                first_li.unit_price = old_rate
                first_li.quantity = past_n
                first_li.tax_rate = p_tr
                first_li.tax_amount = p_tax
                first_li.total_amount = p_grand
                for extra in room_items[1:]:
                    folio.line_items.remove(extra)
                    await session.delete(extra)
            new_li = FolioLineItem(
                client_id=client_id,
                outlet_id=outlet_id,
                folio_id=folio.id,
                charge_category="ROOM_CHARGE",
                description=(
                    f"Room Tariff — {target_category.name} "
                    f"({rem_n} night{'s' if rem_n != 1 else ''} @ ₹{quote['new_rate']}/nt)"
                ),
                unit_price=quote["new_rate"],
                quantity=rem_n,
                tax_rate=r_tr,
                tax_amount=r_tax,
                total_amount=r_grand,
                posted_by_user_id=user_id,
                posted_at=utc_now(),
            )
            folio.line_items.append(new_li)
            session.add(new_li)
            _recalculate_folio_totals(res, folio)
        else:
            slab_basis = (
                max(quote["new_rate"], money(quote["new_rate"] * quote["nights"]))
                if quote["is_hourly"]
                else quote["new_rate"]
            )
            resolved_tax_rate = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", slab_basis)
            _apply_room_pricing(
                res,
                folio,
                quote["new_rate"],
                quote["nights"],
                tax_rate_override=resolved_tax_rate,
                is_hourly=quote["is_hourly"],
                tax_inclusive=tax_inc,
            )

        if res.meal_plan_id:
            await _recompute_meal_plan_for_folio(session, client_id, outlet_id, user_id, res, folio, res.check_out_date)

    if res.status == "CHECKED_IN":
        if old_room_id and old_room_id in rooms:
            await _vacate_room_if_empty(
                session,
                client_id,
                outlet_id,
                rooms[old_room_id],
                res.id,
                f"Room vacated by in-house move of reservation {res.reservation_code}",
            )
        locked_target.status = "OCCUPIED"
        await session.execute(
            delete(HousekeepingTask).where(
                HousekeepingTask.client_id == client_id,
                HousekeepingTask.outlet_id == outlet_id,
                HousekeepingTask.room_id == locked_target.id,
                HousekeepingTask.status.in_(("PENDING", "IN_PROGRESS")),
            )
        )

    _audit(
        session,
        client_id,
        outlet_id,
        user_id,
        "ROOM_REASSIGN",
        res.id,
        old=before,
        new={
            **_snapshot(res),
            "price_confirmation": (
                {
                    "confirmed_by_user_id": user_id,
                    "confirmed_at": utc_now().isoformat(),
                    "old_rate": float(quote["current_rate"]),
                    "new_rate": float(quote["new_rate"]),
                    "difference": float(quote["difference"]),
                }
                if quote["category_changed"]
                else None
            ),
        },
        notes=f"Reassigned from Room ID {old_room_id} to Room ID {new_room_id}",
    )
    await session.commit()
    return res


# =============================================================================
# Update
# =============================================================================


async def update_reservation_tags_notes(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    special_requests: Optional[List[str]] = None,
    reservation_notes: Optional[str] = None,
    user_id: Optional[int] = None,
) -> Reservation:
    res = await _load_for_update(session, client_id, outlet_id, reservation_id, load_folios=False)
    if res.status in TERMINAL_STATUSES:
        raise BookingError(f"Cannot edit a {res.status.lower()} reservation.", "INVALID_STATUS")
    old = {"special_requests": list(res.special_requests or []), "reservation_notes": res.reservation_notes}
    if special_requests is not None:
        res.special_requests = [str(t).strip() for t in special_requests if str(t).strip()]
    if reservation_notes is not None:
        res.reservation_notes = reservation_notes.strip() or None
    _audit(
        session,
        client_id,
        outlet_id,
        user_id,
        "UPDATE_RESERVATION_NOTES",
        res.id,
        old=old,
        new={"special_requests": res.special_requests, "reservation_notes": res.reservation_notes},
    )
    await session.commit()
    return res


async def update_reservation(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    reservation_id: int,
    user_id: Optional[int],
    data: Dict[str, Any],
    actor_role: Optional[str] = None,
    *,
    _commit: bool = True,
) -> Reservation:
    res = await _load_for_update(session, client_id, outlet_id, reservation_id)
    if res.status in TERMINAL_STATUSES:
        raise BookingError(f"Cannot edit a {res.status.lower()} reservation.", "INVALID_STATUS")
    before = _snapshot(res)

    new_ci = data.get("check_in_date") or res.check_in_date
    new_co = data.get("check_out_date") or res.check_out_date
    def_ci, def_co, _ = await get_outlet_booking_policy(session, outlet_id)
    new_ci_t = _parse_time_str(data.get("check_in_time"), res.check_in_time or def_ci)
    new_co_t = _parse_time_str(data.get("check_out_time"), res.check_out_time or def_co)
    if res.status == "CHECKED_IN" and new_ci != res.check_in_date:
        raise BookingError("Check-in date cannot be changed after the guest has checked in.", "CHECKIN_DATE_LOCKED")
    is_hourly, billable_units = _compute_stay_units(new_ci, new_ci_t, new_co, new_co_t)

    # Room / category resolution
    target_room_id = res.room_id
    if data.get("clear_room"):
        if res.status == "CHECKED_IN":
            raise BookingError("Cannot unassign room for a checked-in guest.", "ROOM_REQUIRED")
        target_room_id = None
    elif data.get("room_id") is not None:
        target_room_id = int(data["room_id"])
    target_room: Optional[Room] = None
    if target_room_id is not None:
        target_room = (
            (await session.execute(select(Room).where(Room.id == target_room_id, Room.outlet_id == outlet_id)))
            .scalars()
            .first()
        )
        if not target_room or not target_room.is_active:
            raise BookingError("Selected room does not belong to this property.", "ROOM_NOT_FOUND")

    requested_cat = int(data["category_id"]) if data.get("category_id") else None
    if target_room is not None and target_room.category_id:
        if requested_cat and requested_cat != target_room.category_id:
            raise BookingError("Selected room does not belong to the selected room category.", "ROOM_CATEGORY_MISMATCH")
        new_category_id = target_room.category_id
    else:
        new_category_id = requested_cat or res.category_id
    category = await session.get(RoomCategory, new_category_id)
    if not category or category.outlet_id != outlet_id:
        raise BookingError("Invalid room category.", "CATEGORY_NOT_FOUND")

    adults = int(data["adults_count"]) if data.get("adults_count") is not None else res.adults_count
    children = int(data["children_count"]) if data.get("children_count") is not None else res.children_count
    _validate_occupancy(category, adults, children)

    category_changed = new_category_id != res.category_id
    dates_changed = (
        new_ci != res.check_in_date
        or new_co != res.check_out_date
        or new_ci_t != (res.check_in_time or def_ci)
        or new_co_t != (res.check_out_time or def_co)
    )
    room_changed = target_room_id != res.room_id

    was_hourly = bool(res.is_hourly_booking)
    guests_changed = adults != res.adults_count or children != res.children_count

    # Pricing decision: never silently overwrite a negotiated rate (BUG-07 / policy 2)
    explicit_rate = data.get("rate_per_night")
    if explicit_rate is not None:
        rate = money(explicit_rate)
        if rate < ZERO:
            raise BookingError("Room rate per night cannot be negative.", "INVALID_RATE")
    elif was_hourly != is_hourly:
        # Switching between overnight and same-day hourly must switch to the matching unit rate
        rate = _default_hourly_rate(target_room, category) if is_hourly else default_rate(target_room, category)
    elif category_changed:
        rate = _default_hourly_rate(target_room, category) if is_hourly else default_rate(target_room, category)
        if rate != money(res.rate_per_night) and not data.get("confirm_price_change"):
            if target_room is not None:
                q = quote_room_change(res, target_room, category)
            else:
                _, _, _, cur_total = await compute_room_charges_for_outlet(
                    session, outlet_id, money(res.rate_per_night), billable_units
                )
                _, _, _, new_total = await compute_room_charges_for_outlet(session, outlet_id, rate, billable_units)
                q = {
                    "current_category_name": res.category.name if res.category else "",
                    "target_category_name": category.name,
                    "current_rate": money(res.rate_per_night),
                    "new_rate": rate,
                    "current_total": cur_total,
                    "new_total": new_total,
                    "difference": money(new_total - cur_total),
                }
            raise _price_confirmation_error(q)
    else:
        rate = money(res.rate_per_night)

    new_shared = (
        bool(data["is_shared_booking"])
        if "is_shared_booking" in data and data["is_shared_booking"] is not None
        else bool(res.is_shared_booking)
    )
    shared_changed = new_shared != bool(res.is_shared_booking)

    # Availability (lock order: category -> rooms)
    if dates_changed or category_changed or shared_changed:
        await validate_category_availability(
            session,
            outlet_id,
            new_category_id,
            new_ci,
            new_co,
            res.id,
            is_shared_booking=new_shared,
            check_in_time=new_ci_t,
            check_out_time=new_co_t,
        )
    rooms = await _lock_rooms(session, outlet_id, [res.room_id, target_room_id])
    locked_target_room = rooms.get(target_room_id) if target_room_id is not None else None
    if target_room_id is not None and (room_changed or dates_changed or shared_changed):
        if not await validate_room_availability(
            session,
            outlet_id,
            target_room_id,
            new_ci,
            new_co,
            res.id,
            locked_room=locked_target_room,
            is_shared_booking=new_shared,
            check_in_time=new_ci_t,
            check_out_time=new_co_t,
        ):
            raise BookingError("Selected room is occupied or reserved for these stay dates.", "ROOM_UNAVAILABLE")
        if room_changed and res.status == "CHECKED_IN":
            _assert_room_ready(locked_target_room or target_room, allow_shared_occupied=new_shared)

    if res.status == "CHECKED_IN" and room_changed:
        if res.room_id and res.room_id in rooms:
            await _vacate_room_if_empty(
                session,
                client_id,
                outlet_id,
                rooms[res.room_id],
                res.id,
                f"Room vacated by in-house move of reservation {res.reservation_code}",
            )
        if target_room_id in rooms:
            rooms[target_room_id].status = "OCCUPIED"
            await session.execute(
                delete(HousekeepingTask).where(
                    HousekeepingTask.client_id == client_id,
                    HousekeepingTask.outlet_id == outlet_id,
                    HousekeepingTask.room_id == target_room_id,
                    HousekeepingTask.status.in_(("PENDING", "IN_PROGRESS")),
                )
            )

    res.room_id = target_room_id
    res.room = locked_target_room
    res.category_id = new_category_id
    res.category = category
    res.check_in_date = new_ci
    res.check_out_date = new_co
    res.check_in_time = new_ci_t
    res.check_out_time = new_co_t
    res.is_hourly_booking = is_hourly
    res.booked_hours = billable_units if is_hourly else None
    res.adults_count = adults
    res.children_count = children
    res.is_shared_booking = new_shared

    # Guest: a phone change re-links to the matching guest profile instead of rewriting history (RISK-05)
    guest = res.guest
    if data.get("guest_phone") is not None:
        new_phone = validate_guest_phone(data["guest_phone"])
        if guest is None or new_phone != guest.phone:
            other = (
                (await session.execute(select(Guest).where(Guest.client_id == client_id, Guest.phone == new_phone)))
                .scalars()
                .first()
            )
            if other is None:
                other = Guest(
                    client_id=client_id,
                    outlet_id=outlet_id,
                    first_name=(data.get("guest_first_name") or (guest.first_name if guest else "")).strip() or "Guest",
                    last_name=(data.get("guest_last_name") or (guest.last_name if guest else "")).strip() or "-",
                    phone=new_phone,
                    tags=[],
                )
                session.add(other)
                await session.flush()
            if other.is_blacklisted and _enforce_blacklist(other, actor_role, data.get("blacklist_override_reason")):
                _audit(
                    session,
                    client_id,
                    outlet_id,
                    user_id,
                    "BLACKLIST_OVERRIDE",
                    res.id,
                    new={"guest_id": other.id, "role": actor_role, "stage": "EDIT", "at": utc_now().isoformat()},
                    notes=(data.get("blacklist_override_reason") or "").strip(),
                )
            res.guest_id = other.id
            res.guest = other
            for f in res.folios or []:
                f.guest_id = other.id
            guest = other
    if guest is not None:
        if data.get("guest_first_name") is not None and data["guest_first_name"].strip():
            guest.first_name = data["guest_first_name"].strip()
        if data.get("guest_last_name") is not None:
            guest.last_name = data["guest_last_name"].strip() or guest.last_name
        for field in ("email", "id_type", "id_number", "city", "state"):
            key = "guest_email" if field == "email" else field
            if data.get(key) is not None:
                setattr(guest, field, str(data[key]).strip() or None)
        if data.get("date_of_birth") is not None:
            guest.date_of_birth = _parse_dob(data["date_of_birth"])
        if data.get("purpose_of_visit") is not None:
            guest.purpose_of_visit = data["purpose_of_visit"].strip() or None

    if data.get("booking_source") is not None:
        src = str(data["booking_source"]).upper()
        if src not in VALID_BOOKING_SOURCES:
            raise BookingError(f"Unsupported booking source {src}.", "INVALID_SOURCE")
        res.booking_source = src
    if data.get("purpose_of_visit") is not None:
        res.purpose_of_visit = data["purpose_of_visit"].strip() or None
    if data.get("eta") is not None:
        res.eta = data["eta"].strip() or None
    if data.get("special_requests") is not None:
        res.special_requests = [str(t).strip() for t in data["special_requests"] if str(t).strip()]
    if data.get("reservation_notes") is not None:
        res.reservation_notes = data["reservation_notes"].strip() or None

    pricing_changed = dates_changed or category_changed or rate != money(res.rate_per_night) or was_hourly != is_hourly
    folio = _primary_folio(res)
    if pricing_changed or (guests_changed and not is_hourly and explicit_rate is None):
        dynamic_applied = False
        if not is_hourly and explicit_rate is None and (dates_changed or category_changed or guests_changed):
            from app.services.operations.pms_extensions_service import (
                compute_nightly_room_charges,
                resolve_nightly_rates,
            )

            existing_nightly = (
                await session.execute(
                    select(ReservationNightlyRate.id).where(ReservationNightlyRate.reservation_id == res.id).limit(1)
                )
            ).first() is not None
            resolved_nights, has_new_overrides = await resolve_nightly_rates(
                session, outlet_id, category, locked_target_room, new_ci, new_co, adults, children
            )
            if existing_nightly or has_new_overrides:
                await session.execute(
                    delete(ReservationNightlyRate).where(ReservationNightlyRate.reservation_id == res.id)
                )
                if has_new_overrides:
                    for stay_day, day_rate in resolved_nights:
                        session.add(
                            ReservationNightlyRate(
                                client_id=client_id,
                                outlet_id=outlet_id,
                                reservation_id=res.id,
                                stay_date=stay_day,
                                rate=day_rate,
                            )
                        )
                t_sub, t_tr, t_tax, t_grand, t_avg = await compute_nightly_room_charges(
                    session, outlet_id, resolved_nights
                )
                rate = t_avg
                _apply_exact_room_pricing(res, folio, t_avg, t_sub, t_tr, t_tax, t_grand, billable_units)
                dynamic_applied = True
        if not dynamic_applied and pricing_changed:
            slab_basis = max(rate, money(rate * billable_units)) if is_hourly else rate
            resolved_tax_rate = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", slab_basis)
            tax_inc = await is_outlet_tax_inclusive(session, outlet_id)
            _apply_room_pricing(
                res,
                folio,
                rate,
                billable_units,
                tax_rate_override=resolved_tax_rate,
                is_hourly=is_hourly,
                tax_inclusive=tax_inc,
            )
    if (pricing_changed or guests_changed) and res.meal_plan_id:
        await _recompute_meal_plan_for_folio(session, client_id, outlet_id, user_id, res, folio, new_co)

    after = _snapshot(res)
    if category_changed:
        after["price_confirmation"] = {
            "confirmed_by_user_id": user_id,
            "confirmed_at": utc_now().isoformat(),
            "old_rate": before["rate_per_night"],
            "new_rate": float(rate),
        }
    _audit(session, client_id, outlet_id, user_id, "UPDATE_RESERVATION", res.id, old=before, new=after)
    if _commit:
        await session.commit()
    else:
        await session.flush()
    return res


# =============================================================================
# Cancellation / No-show (policy 5; distinct workflows)
# =============================================================================


async def _close_unarrived(
    session,
    client_id,
    outlet_id,
    reservation_id,
    user_id,
    actor_role,
    new_status,
    reason,
    retained_fee,
    *,
    _commit: bool = True,
) -> Reservation:
    res = await _load_for_update(session, client_id, outlet_id, reservation_id)
    action = "cancel" if new_status == "CANCELLED" else "mark as no-show"
    if res.status not in ("RESERVED", "WAITLISTED"):
        hint = " Checked-in guests must be checked out instead." if res.status == "CHECKED_IN" else ""
        raise BookingError(f"Cannot {action} a {res.status.lower()} reservation.{hint}", "INVALID_STATUS")
    folio = _primary_folio(res)
    paid = money(folio.paid_amount) if folio else money(res.paid_amount)
    if paid > ZERO and (actor_role or "").upper() not in CANCELLATION_ROLES:
        raise BookingError(f"Only managers or owners can {action} paid reservations.", "FORBIDDEN")
    clean_reason = (reason or "").strip()
    if new_status == "CANCELLED" and not clean_reason:
        raise BookingError("A cancellation reason is required.", "REASON_REQUIRED")
    if new_status == "NO_SHOW" and business_today() < res.check_in_date:
        raise BookingError(
            "A reservation can be marked as no-show only on or after its check-in date.", "NO_SHOW_TOO_EARLY"
        )

    if paid > ZERO:
        if retained_fee is None:
            # Automated Cancellation Policy Engine (MISSING-12)
            outlet_pol = (await session.execute(select(Outlet).where(Outlet.id == outlet_id))).scalar_one_or_none()
            pen_type = (
                str(getattr(outlet_pol, "cancel_penalty_type", "NONE") or "NONE").upper() if outlet_pol else "NONE"
            )
            free_hrs = int(getattr(outlet_pol, "free_cancel_hours_before", 24) or 24) if outlet_pol else 24
            pen_val = money(getattr(outlet_pol, "cancel_penalty_value", ZERO) or ZERO) if outlet_pol else ZERO

            if outlet_pol and pen_type != "NONE":
                local_now = utc_now().astimezone(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None)
                ci_dt = datetime.combine(res.check_in_date, outlet_pol.default_check_in_time or time(12, 0))
                hours_until = (ci_dt - local_now).total_seconds() / 3600.0
                if hours_until >= free_hrs:
                    fee = ZERO
                    policy = f"POLICY_FREE_CANCEL_{free_hrs}H"
                elif pen_type == "ONE_NIGHT":
                    fee = min(paid, money(res.rate_per_night))
                    policy = "POLICY_ONE_NIGHT"
                elif pen_type == "PERCENT":
                    fee = min(paid, money((paid * pen_val) / Decimal("100")))
                    policy = f"POLICY_PERCENT_{pen_val}"
                else:
                    fee = min(paid, pen_val)
                    policy = f"POLICY_FIXED_{pen_val}"
                refund = money(paid - fee)
                refund_status = "PENDING_MANUAL_REFUND" if refund > ZERO else "NOT_APPLICABLE"
            else:
                raise BookingError(
                    f"₹{paid} has been paid. No cancellation policy is configured, so an authorized staff member must "
                    f"enter the amount to retain (₹0 to ₹{paid}); the remainder is recorded as a refund due.",
                    "CANCELLATION_POLICY_REQUIRED",
                )
        else:
            fee = money(retained_fee)
            if fee < ZERO or fee > paid:
                raise BookingError(f"Retained amount must be between ₹0 and ₹{paid}.", "INVALID_AMOUNT")
            refund = money(paid - fee)
            policy = "NO_POLICY_CONFIGURED:STAFF_DETERMINED"
            refund_status = "PENDING_MANUAL_REFUND" if refund > ZERO else "NOT_APPLICABLE"
    else:
        if retained_fee not in (None, 0) and money(retained_fee) != ZERO:
            raise BookingError("Nothing has been paid; a retained amount cannot be recorded.", "INVALID_AMOUNT")
        fee, refund, policy, refund_status = ZERO, ZERO, "NO_PAYMENT_RECEIVED", "NOT_APPLICABLE"

    before = _snapshot(res)
    res.status = new_status
    res.cancelled_at = utc_now()
    res.cancelled_by_user_id = user_id
    res.cancellation_reason = clean_reason or ("No-show" if new_status == "NO_SHOW" else None)
    res.cancellation_fee = fee
    res.refund_amount = refund
    res.refund_status = refund_status
    res.cancellation_policy_applied = policy
    if folio:
        folio.status = "VOID" if paid == ZERO else "CANCELLED"
        folio.balance_due = ZERO
        folio.closed_at = utc_now()
        folio.closed_by_user_id = user_id

    _audit(
        session,
        client_id,
        outlet_id,
        user_id,
        "CANCEL_RESERVATION" if new_status == "CANCELLED" else "NO_SHOW",
        res.id,
        old=before,
        new={
            "status": new_status,
            "reason": res.cancellation_reason,
            "advance_paid": float(paid),
            "retained_fee": float(fee),
            "refund_amount": float(refund),
            "refund_status": refund_status,
            "policy_applied": policy,
            "role": actor_role,
        },
    )
    if _commit:
        await session.commit()
    else:
        await session.flush()
    return res


async def cancel_reservation(
    session,
    client_id,
    outlet_id,
    reservation_id,
    user_id,
    actor_role,
    reason,
    retained_fee=None,
    *,
    _commit: bool = True,
):
    return await _close_unarrived(
        session,
        client_id,
        outlet_id,
        reservation_id,
        user_id,
        actor_role,
        "CANCELLED",
        reason,
        retained_fee,
        _commit=_commit,
    )


async def mark_no_show(
    session,
    client_id,
    outlet_id,
    reservation_id,
    user_id,
    actor_role,
    reason=None,
    retained_fee=None,
    *,
    _commit: bool = True,
):
    return await _close_unarrived(
        session,
        client_id,
        outlet_id,
        reservation_id,
        user_id,
        actor_role,
        "NO_SHOW",
        reason,
        retained_fee,
        _commit=_commit,
    )

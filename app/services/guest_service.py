from datetime import datetime, date
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple
import uuid

from sqlalchemy import and_, case, desc, exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.folio import GuestFolio
from app.models.guest import Guest
from app.models.loyalty import LoyaltyTier
from app.models.reservation import Reservation
from app.models.room import Room
from app.models.room_category import RoomCategory
from app.services.loyalty_service import get_loyalty_tiers, resolve_guest_tier
from app.services.operations.common import validate_guest_phone


def _guest_outlet_filter(outlet_id: int):
    """Scopes guests to those registered at or having a reservation at this outlet."""
    return or_(
        Guest.outlet_id == outlet_id,
        exists(
            select(Reservation.id).where(
                Reservation.guest_id == Guest.id,
                Reservation.outlet_id == outlet_id,
            )
        ),
    )


def _filter_outlet_notes(notes: Any, outlet_id: int) -> List[Dict[str, Any]]:
    """Return only notes belonging to this outlet (or legacy notes without outlet_id)."""
    return [n for n in (notes or []) if n.get("outlet_id") in (None, outlet_id)]


async def _ensure_guest_in_outlet(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    guest_id: int,
    *,
    lock: bool = False,
) -> Optional[Guest]:
    stmt = select(Guest).where(
        Guest.id == guest_id,
        Guest.client_id == client_id,
        _guest_outlet_filter(outlet_id),
    )
    if lock:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalars().first()


async def get_outlet_guests(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    search: Optional[str] = None,
    tier_filter: Optional[str] = None,
    id_verified: Optional[bool] = None,
    is_blacklisted: Optional[bool] = None,
    page: int = 1,
    limit: int = 50,
) -> Tuple[List[Dict[str, Any]], int, int]:
    """
    Retrieves guests who have registered at or stayed at this specific outlet.
    Aggregates outlet-specific lifetime spend, total stays, active room, and dynamic tier.
    """
    tiers = await get_loyalty_tiers(session, client_id, outlet_id)

    # 1. Base query: guests linked to this outlet or having reservations at this outlet
    outlet_reservation_guest_ids = select(Reservation.guest_id).where(Reservation.outlet_id == outlet_id).distinct()

    stmt = select(Guest).where(
        Guest.client_id == client_id,
        or_(
            Guest.outlet_id == outlet_id,
            Guest.id.in_(outlet_reservation_guest_ids),
        ),
    )

    if id_verified is not None:
        stmt = stmt.where(Guest.id_verified == id_verified)

    if is_blacklisted is not None:
        stmt = stmt.where(Guest.is_blacklisted == is_blacklisted)

    if search and search.strip():
        q = f"%{search.strip().lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(Guest.first_name).like(q),
                func.lower(Guest.last_name).like(q),
                Guest.phone.like(q),
                func.lower(Guest.email).like(q),
                func.lower(Guest.id_number).like(q),
                func.lower(Guest.company_name).like(q),
            )
        )

    # When no specific tier filter is active, paginate in SQL first so we only load
    # reservations and folios for the current page of guests.
    has_tier_filter = bool(tier_filter and tier_filter.upper() not in ("ALL", "ANY"))

    if not has_tier_filter:
        count_stmt = select(func.count()).select_from(stmt.subquery())
        total_count = int((await session.execute(count_stmt)).scalar() or 0)
        total_pages = max(1, (total_count + limit - 1) // limit)
        safe_page = max(1, min(page, total_pages))
        offset = (safe_page - 1) * limit

        paged_stmt = (
            stmt.options(
                selectinload(Guest.reservations).selectinload(Reservation.room),
                selectinload(Guest.folios),
            )
            .order_by(Guest.id.desc())
            .offset(offset)
            .limit(limit)
        )
        all_guests = (await session.execute(paged_stmt)).scalars().all()
    else:
        stmt = stmt.options(
            selectinload(Guest.reservations).selectinload(Reservation.room),
            selectinload(Guest.folios),
        ).order_by(Guest.id.desc())
        all_guests = (await session.execute(stmt)).scalars().all()

    # Process and compute outlet-scoped metrics
    enriched_items = []
    for g in all_guests:
        # Outlet-only reservations
        outlet_res = [r for r in g.reservations if r.outlet_id == outlet_id]

        # Fulfilled stays where guest successfully checked in or checked out
        fulfilled_stays = [r for r in outlet_res if r.status in ("CHECKED_IN", "CHECKED_OUT")]
        total_stays = len(fulfilled_stays)

        # Total nights from fulfilled stays
        total_nights = 0
        for r in fulfilled_stays:
            try:
                nights = (r.check_out_date - r.check_in_date).days
                total_nights += max(1, nights)
            except Exception:
                total_nights += 1

        # Spend is only credited when check-in or checkout has been successfully done.
        # Compute per-stay revenue so partial payment on one stay doesn't wipe out unpaid fulfilled stays,
        # and cap paid_amount at folio grand_total so refunded overpayments are not credited as spend.
        folios_by_res: Dict[int, List[GuestFolio]] = {}
        for f in g.folios:
            if f.outlet_id == outlet_id and f.reservation_id is not None and f.status not in ("VOID", "CANCELLED"):
                folios_by_res.setdefault(int(f.reservation_id), []).append(f)

        total_spend = 0.0
        for r in fulfilled_stays:
            res_folios = folios_by_res.get(int(r.id), [])
            paid_sum = sum(
                min(float(f.paid_amount or 0.0), float(f.grand_total or 0.0))
                if float(f.grand_total or 0.0) > 0
                else float(f.paid_amount or 0.0)
                for f in res_folios
            )
            if paid_sum > 0.0:
                total_spend += paid_sum
            else:
                folio_total = sum(float(f.grand_total or 0.0) for f in res_folios)
                total_spend += folio_total if folio_total > 0.0 else float(r.grand_total or 0.0)

        # Last visit date only from checked-in or checked-out stays
        last_visit_date = None
        if fulfilled_stays:
            sorted_stays = sorted(fulfilled_stays, key=lambda r: r.check_in_date, reverse=True)
            last_visit_date = sorted_stays[0].check_in_date.isoformat()

        # Active in-house room (display actual room_number instead of internal DB room_id)
        active_room = None
        in_house = [r for r in outlet_res if r.status == "CHECKED_IN"]
        if in_house and in_house[0].room_id:
            rm_num = in_house[0].room.room_number if in_house[0].room else str(in_house[0].room_id)
            active_room = f"Room #{rm_num}"

        # Resolve tier dynamically against configured Settings
        resolved_tier = resolve_guest_tier(total_spend, total_stays, tiers)

        # Apply tier filter if requested
        if tier_filter and tier_filter.upper() not in ("ALL", "ANY"):
            if tier_filter.upper() == "BLACKLIST":
                if not g.is_blacklisted:
                    continue
            elif resolved_tier.tier_code.upper() != tier_filter.upper():
                continue

        enriched_items.append(
            {
                "id": g.id,
                "client_id": g.client_id,
                "outlet_id": g.outlet_id or outlet_id,
                "first_name": g.first_name,
                "last_name": g.last_name,
                "full_name": g.full_name,
                "phone": g.phone,
                "email": g.email,
                "date_of_birth": g.date_of_birth.isoformat() if g.date_of_birth else None,
                "gender": g.gender,
                "address_line1": g.address_line1,
                "city": g.city,
                "state": g.state,
                "postal_code": g.postal_code,
                "country": g.country,
                "company_name": g.company_name,
                "gst_number": g.gst_number,
                "id_type": g.id_type,
                "id_number": g.id_number,
                "id_verified": g.id_verified,
                "id_document_url": g.id_document_url,
                "vip_status": g.vip_status,
                "is_blacklisted": g.is_blacklisted,
                "blacklist_reason": g.blacklist_reason,
                "nationality": g.nationality,
                "special_preferences": g.special_preferences,
                "tags": g.tags or [],
                "notes": _filter_outlet_notes(g.notes, outlet_id),
                "total_stays": total_stays,
                "total_nights": total_nights,
                "total_spend": round(total_spend, 2),
                "last_visit_date": last_visit_date,
                "active_stay_room": active_room,
                "tier_code": resolved_tier.tier_code,
                "tier_name": resolved_tier.name,
                "tier_badge_color": resolved_tier.badge_color,
                "tier_discount": float(resolved_tier.discount_percent),
                "tier_perks": resolved_tier.perks or [],
                "created_at": g.created_at.isoformat() if hasattr(g, "created_at") and g.created_at else None,
            }
        )

    # Pagination
    if not has_tier_filter:
        return enriched_items, total_count, total_pages

    total_count = len(enriched_items)
    total_pages = max(1, (total_count + limit - 1) // limit)
    start_idx = (page - 1) * limit
    paginated_items = enriched_items[start_idx : start_idx + limit]

    return paginated_items, total_count, total_pages


async def get_guest_by_id(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    guest_id: int,
) -> Optional[Dict[str, Any]]:
    """
    Retrieves full details for a single guest with outlet-scoped metrics.
    """
    stmt = (
        select(Guest)
        .where(
            Guest.id == guest_id,
            Guest.client_id == client_id,
            _guest_outlet_filter(outlet_id),
        )
        .options(
            selectinload(Guest.reservations).selectinload(Reservation.room),
            selectinload(Guest.folios),
        )
    )
    result = await session.execute(stmt)
    g = result.scalars().first()
    if not g:
        return None

    tiers = await get_loyalty_tiers(session, client_id, outlet_id)

    outlet_res = [r for r in g.reservations if r.outlet_id == outlet_id]
    fulfilled_stays = [r for r in outlet_res if r.status in ("CHECKED_IN", "CHECKED_OUT")]
    total_stays = len(fulfilled_stays)

    total_nights = 0
    for r in fulfilled_stays:
        try:
            nights = (r.check_out_date - r.check_in_date).days
            total_nights += max(1, nights)
        except Exception:
            total_nights += 1

    folios_by_res: Dict[int, List[GuestFolio]] = {}
    for f in g.folios:
        if f.outlet_id == outlet_id and f.reservation_id is not None and f.status not in ("VOID", "CANCELLED"):
            folios_by_res.setdefault(int(f.reservation_id), []).append(f)

    total_spend = 0.0
    for r in fulfilled_stays:
        res_folios = folios_by_res.get(int(r.id), [])
        paid_sum = sum(
            min(float(f.paid_amount or 0.0), float(f.grand_total or 0.0))
            if float(f.grand_total or 0.0) > 0
            else float(f.paid_amount or 0.0)
            for f in res_folios
        )
        if paid_sum > 0.0:
            total_spend += paid_sum
        else:
            folio_total = sum(float(f.grand_total or 0.0) for f in res_folios)
            total_spend += folio_total if folio_total > 0.0 else float(r.grand_total or 0.0)

    last_visit_date = None
    if fulfilled_stays:
        sorted_stays = sorted(fulfilled_stays, key=lambda r: r.check_in_date, reverse=True)
        last_visit_date = sorted_stays[0].check_in_date.isoformat()

    active_room = None
    in_house = [r for r in outlet_res if r.status == "CHECKED_IN"]
    if in_house and in_house[0].room_id:
        rm_num = in_house[0].room.room_number if in_house[0].room else str(in_house[0].room_id)
        active_room = f"Room #{rm_num}"

    resolved_tier = resolve_guest_tier(total_spend, total_stays, tiers)

    return {
        "id": g.id,
        "client_id": g.client_id,
        "outlet_id": g.outlet_id or outlet_id,
        "first_name": g.first_name,
        "last_name": g.last_name,
        "full_name": g.full_name,
        "phone": g.phone,
        "email": g.email,
        "date_of_birth": g.date_of_birth.isoformat() if g.date_of_birth else None,
        "gender": g.gender,
        "address_line1": g.address_line1,
        "city": g.city,
        "state": g.state,
        "postal_code": g.postal_code,
        "country": g.country,
        "company_name": g.company_name,
        "gst_number": g.gst_number,
        "id_type": g.id_type,
        "id_number": g.id_number,
        "id_verified": g.id_verified,
        "id_document_url": g.id_document_url,
        "vip_status": g.vip_status,
        "is_blacklisted": g.is_blacklisted,
        "blacklist_reason": g.blacklist_reason,
        "nationality": g.nationality,
        "special_preferences": g.special_preferences,
        "tags": g.tags or [],
        "notes": _filter_outlet_notes(g.notes, outlet_id),
        "total_stays": total_stays,
        "total_nights": total_nights,
        "total_spend": round(total_spend, 2),
        "last_visit_date": last_visit_date,
        "active_stay_room": active_room,
        "tier_code": resolved_tier.tier_code,
        "tier_name": resolved_tier.name,
        "tier_badge_color": resolved_tier.badge_color,
        "tier_discount": float(resolved_tier.discount_percent),
        "tier_perks": resolved_tier.perks or [],
        "created_at": g.created_at.isoformat() if hasattr(g, "created_at") and g.created_at else None,
    }


async def get_guest_stay_history(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    guest_id: int,
) -> List[Dict[str, Any]]:
    """
    Returns full chronological stay history for this guest at this outlet.
    """
    stmt = (
        select(Reservation)
        .where(
            Reservation.guest_id == guest_id,
            Reservation.outlet_id == outlet_id,
            Reservation.client_id == client_id,
        )
        .options(
            selectinload(Reservation.room),
            selectinload(Reservation.category),
            selectinload(Reservation.folios),
        )
        .order_by(Reservation.check_in_date.desc(), Reservation.id.desc())
    )
    result = await session.execute(stmt)
    reservations = result.scalars().all()

    stays = []
    for r in reservations:
        room_num = r.room.room_number if r.room else "Unassigned"
        category_name = r.category.name if r.category else "Standard"

        total_amount = float(r.grand_total or 0.0)
        paid_amount = 0.0
        active_folios = [f for f in (r.folios or []) if f.status not in ("VOID", "CANCELLED")]
        if active_folios:
            paid_amount = sum(float(f.paid_amount or 0.0) for f in active_folios)
            folios_grand_total = sum(float(f.grand_total or 0.0) for f in active_folios)
            if folios_grand_total > 0:
                total_amount = folios_grand_total

        balance_due = max(0.0, total_amount - paid_amount)

        stays.append(
            {
                "reservation_id": r.id,
                "reservation_code": r.reservation_code,
                "room_number": room_num,
                "category_name": category_name,
                "check_in_date": r.check_in_date.isoformat(),
                "check_out_date": r.check_out_date.isoformat(),
                "status": r.status,
                "adults_count": r.adults_count,
                "children_count": r.children_count,
                "booking_source": r.booking_source,
                "total_amount": round(total_amount, 2),
                "paid_amount": round(paid_amount, 2),
                "balance_due": round(balance_due, 2),
            }
        )

    return stays


async def get_outlet_crm_stats(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
) -> Dict[str, Any]:
    """
    Calculates outlet-specific CRM KPIs and Tier breakdowns using SQL aggregations.
    """
    tiers = await get_loyalty_tiers(session, client_id, outlet_id)

    outlet_reservation_guest_ids = select(Reservation.guest_id).where(Reservation.outlet_id == outlet_id).distinct()

    fulfilled_stays_sub = (
        select(
            Reservation.guest_id.label("guest_id"),
            func.count(Reservation.id).label("stays_count"),
            func.coalesce(func.sum(Reservation.grand_total), 0.0).label("grand_total_sum"),
        )
        .where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            Reservation.status.in_(["CHECKED_IN", "CHECKED_OUT"]),
        )
        .group_by(Reservation.guest_id)
        .subquery()
    )

    fulfilled_paid_sub = (
        select(
            GuestFolio.guest_id.label("guest_id"),
            func.coalesce(func.sum(GuestFolio.paid_amount), 0.0).label("paid_sum"),
        )
        .join(Reservation, GuestFolio.reservation_id == Reservation.id)
        .where(
            GuestFolio.client_id == client_id,
            GuestFolio.outlet_id == outlet_id,
            GuestFolio.status.notin_(["VOID", "CANCELLED"]),
            Reservation.outlet_id == outlet_id,
            Reservation.status.in_(["CHECKED_IN", "CHECKED_OUT"]),
        )
        .group_by(GuestFolio.guest_id)
        .subquery()
    )

    stats_stmt = (
        select(
            Guest.id,
            Guest.id_verified,
            Guest.is_blacklisted,
            func.coalesce(fulfilled_stays_sub.c.stays_count, 0).label("stays_count"),
            func.coalesce(fulfilled_stays_sub.c.grand_total_sum, 0.0).label("grand_total_sum"),
            func.coalesce(fulfilled_paid_sub.c.paid_sum, 0.0).label("paid_sum"),
        )
        .outerjoin(fulfilled_stays_sub, Guest.id == fulfilled_stays_sub.c.guest_id)
        .outerjoin(fulfilled_paid_sub, Guest.id == fulfilled_paid_sub.c.guest_id)
        .where(
            Guest.client_id == client_id,
            or_(
                Guest.outlet_id == outlet_id,
                Guest.id.in_(outlet_reservation_guest_ids),
            ),
        )
    )

    rows = (await session.execute(stats_stmt)).all()
    total_count = len(rows)
    repeat_guests = 0
    kyc_verified_count = 0
    blacklisted_count = 0
    tier_counts: Dict[str, int] = {t.tier_code.upper(): 0 for t in tiers}

    for row in rows:
        stays = int(row.stays_count or 0)
        if stays > 1:
            repeat_guests += 1
        if row.id_verified:
            kyc_verified_count += 1
        if row.is_blacklisted:
            blacklisted_count += 1
        paid = float(row.paid_sum or 0.0)
        spend = paid if paid > 0.0 or stays == 0 else float(row.grand_total_sum or 0.0)
        resolved = resolve_guest_tier(spend, stays, tiers)
        code = resolved.tier_code.upper()
        if code in tier_counts:
            tier_counts[code] += 1

    repeat_rate = round((repeat_guests / total_count * 100), 1) if total_count > 0 else 0.0

    tier_breakdowns = [
        {
            "tier_code": t.tier_code,
            "tier_name": t.name,
            "badge_color": t.badge_color,
            "min_spend": float(t.min_spend),
            "guest_count": tier_counts.get(t.tier_code.upper(), 0),
        }
        for t in tiers
    ]

    return {
        "total_guests": total_count,
        "repeat_guests_count": repeat_guests,
        "repeat_guests_rate": repeat_rate,
        "kyc_verified_count": kyc_verified_count,
        "blacklisted_count": blacklisted_count,
        "tier_breakdowns": tier_breakdowns,
    }


async def create_crm_guest(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    data: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Creates a new guest profile or updates existing by phone within the client.
    """
    phone = validate_guest_phone(data.get("phone"))

    # Check if guest with phone already exists under this client
    stmt = select(Guest).where(Guest.client_id == client_id, Guest.phone == phone).with_for_update()
    result = await session.execute(stmt)
    existing = result.scalars().first()

    if existing:
        if existing.outlet_id and int(existing.outlet_id) != int(outlet_id):
            raise ValueError("A guest profile with this phone number already exists in another property.")
        raise ValueError(
            f'A guest profile with phone "{phone}" already exists ({existing.full_name}). Please edit the existing profile instead.'
        )

    # Parse date of birth
    dob_val = None
    if data.get("date_of_birth"):
        try:
            dob_val = date.fromisoformat(str(data["date_of_birth"]))
        except Exception:
            dob_val = None

    guest = Guest(
        client_id=client_id,
        outlet_id=outlet_id,
        first_name=str(data.get("first_name") or "Guest").strip(),
        last_name=str(data.get("last_name") or "-").strip(),
        phone=phone,
        email=(data.get("email") or "").strip() or None,
        date_of_birth=dob_val,
        gender=data.get("gender"),
        address_line1=data.get("address_line1"),
        city=data.get("city"),
        state=data.get("state"),
        postal_code=data.get("postal_code"),
        country=data.get("country") or "India",
        company_name=data.get("company_name"),
        gst_number=data.get("gst_number"),
        id_type=data.get("id_type"),
        id_number=data.get("id_number"),
        id_verified=bool(data.get("id_verified", False)),
        id_document_url=data.get("id_document_url"),
        vip_status=data.get("vip_status") or "STANDARD",
        is_blacklisted=bool(data.get("is_blacklisted", False)),
        blacklist_reason=data.get("blacklist_reason"),
        nationality=data.get("nationality") or "Indian",
        special_preferences=data.get("special_preferences"),
        tags=data.get("tags") or [],
        notes=[],
    )
    try:
        async with session.begin_nested():
            session.add(guest)
        await session.commit()
    except IntegrityError:
        await session.rollback()
        race_res = await session.execute(select(Guest).where(Guest.client_id == client_id, Guest.phone == phone))
        race_existing = race_res.scalars().first()
        if race_existing:
            return (await get_guest_by_id(session, client_id, outlet_id, race_existing.id)) or {}
        raise

    return (await get_guest_by_id(session, client_id, outlet_id, guest.id)) or {}


async def update_crm_guest(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    guest_id: int,
    data: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Updates an existing guest's demographic, address, corporate, or preference fields.
    """
    guest = await _ensure_guest_in_outlet(session, client_id, outlet_id, guest_id)
    if not guest:
        raise ValueError("Guest not found.")

    for field in (
        "first_name",
        "last_name",
        "email",
        "gender",
        "address_line1",
        "city",
        "state",
        "postal_code",
        "country",
        "company_name",
        "gst_number",
        "id_type",
        "id_number",
        "id_document_url",
        "vip_status",
        "nationality",
        "special_preferences",
    ):
        if field in data and data[field] is not None:
            setattr(guest, field, data[field])

    if "phone" in data and data["phone"] is not None:
        new_phone = validate_guest_phone(data["phone"])
        if new_phone != guest.phone:
            clash = (
                await session.execute(
                    select(Guest.id).where(Guest.client_id == client_id, Guest.phone == new_phone, Guest.id != guest.id)
                )
            ).first()
            if clash:
                raise ValueError("Another guest profile already uses this phone number.")
        guest.phone = new_phone

    if "id_verified" in data and data["id_verified"] is not None:
        guest.id_verified = bool(data["id_verified"])

    if "is_blacklisted" in data and data["is_blacklisted"] is not None:
        guest.is_blacklisted = bool(data["is_blacklisted"])
        if not guest.is_blacklisted:
            guest.blacklist_reason = None
        elif "blacklist_reason" in data:
            guest.blacklist_reason = data["blacklist_reason"]

    if "date_of_birth" in data and data["date_of_birth"]:
        try:
            guest.date_of_birth = date.fromisoformat(str(data["date_of_birth"]))
        except Exception:
            pass

    if "tags" in data and isinstance(data["tags"], list):
        guest.tags = data["tags"]

    await session.commit()
    return (await get_guest_by_id(session, client_id, outlet_id, guest.id)) or {}


async def verify_guest_kyc(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    guest_id: int,
    id_type: Optional[str] = None,
    id_number: Optional[str] = None,
    id_document_url: Optional[str] = None,
    verified: bool = True,
) -> Dict[str, Any]:
    """
    Verifies or updates guest identity document KYC.
    """
    guest = await _ensure_guest_in_outlet(session, client_id, outlet_id, guest_id)
    if not guest:
        raise ValueError("Guest not found.")

    guest.id_verified = verified
    if id_type:
        guest.id_type = id_type
    if id_number:
        guest.id_number = id_number
    if id_document_url:
        guest.id_document_url = id_document_url

    await session.commit()
    return (await get_guest_by_id(session, client_id, outlet_id, guest.id)) or {}


async def add_guest_crm_note(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    guest_id: int,
    author_name: str,
    note_text: str,
) -> Dict[str, Any]:
    """
    Appends a new timestamped note to the guest profile notes timeline.
    """
    clean_note = (note_text or "").strip()
    if not clean_note:
        raise ValueError("Note text cannot be empty.")

    guest = await _ensure_guest_in_outlet(session, client_id, outlet_id, guest_id, lock=True)
    if not guest:
        raise ValueError("Guest not found.")

    current_notes = list(guest.notes or [])
    new_note = {
        "id": str(uuid.uuid4())[:8],
        "author_name": author_name or "Staff",
        "outlet_id": outlet_id,
        "text": clean_note,
        "created_at": datetime.now().isoformat(),
    }
    current_notes.append(new_note)
    guest.notes = current_notes

    await session.commit()
    return (await get_guest_by_id(session, client_id, outlet_id, guest.id)) or {}


async def set_guest_blacklist(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    guest_id: int,
    is_blacklisted: bool,
    reason: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Blacklists or un-blacklists a guest.
    """
    guest = await _ensure_guest_in_outlet(session, client_id, outlet_id, guest_id)
    if not guest:
        raise ValueError("Guest not found.")

    guest.is_blacklisted = is_blacklisted
    guest.blacklist_reason = reason if is_blacklisted else None

    await session.commit()
    return (await get_guest_by_id(session, client_id, outlet_id, guest.id)) or {}

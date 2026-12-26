from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Optional, List, Dict, Any, Tuple
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, or_, not_, func, case
from sqlalchemy.orm import selectinload

from app.config import settings
from app.models.building import Building
from app.models.floor import Floor
from app.models.room import Room
from app.models.room_category import RoomCategory
from app.models.guest import Guest
from app.models.reservation import Reservation
from app.models.housekeeping import HousekeepingTask, MaintenanceTicket
from app.services.operations.common import ensure_target_audience_columns, business_today, ROOM_BLOCKED_STATUSES, money


def _business_day_utc_bounds(target_date: date) -> Tuple[datetime, datetime]:
    """Returns [start_utc, end_utc) for target_date in the configured property timezone."""
    if settings.PROPERTY_TIMEZONE:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(settings.PROPERTY_TIMEZONE)
    else:
        tz = datetime.now().astimezone().tzinfo
    day_start_utc = datetime.combine(target_date, time.min, tzinfo=tz).astimezone(timezone.utc)
    day_end_utc = datetime.combine(target_date + timedelta(days=1), time.min, tzinfo=tz).astimezone(timezone.utc)
    return day_start_utc, day_end_utc


async def get_operations_board(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    target_date: date,
    building_id: Optional[int] = None,
    floor_id: Optional[int] = None,
    status_filter: Optional[str] = None,
    search: Optional[str] = None,
    limit: Optional[int] = None,
    offset: int = 0,
) -> Dict[str, Any]:
    """
    Returns complete room occupancy board grouped by building and floor for target_date.
    """
    await ensure_target_audience_columns(session)
    # 1. Fetch buildings, floors, categories, and rooms
    b_query = (
        select(Building)
        .where(
            Building.client_id == client_id,
            Building.outlet_id == outlet_id,
            Building.is_active == True,
        )
        .order_by(Building.display_order, Building.id)
    )
    if building_id:
        b_query = b_query.where(Building.id == building_id)
    b_res = await session.execute(b_query)
    buildings = b_res.scalars().all()

    # 2. Fetch rooms (scoped by building_id and/or floor_id when provided)
    r_query = (
        select(Room)
        .where(
            Room.client_id == client_id,
            Room.outlet_id == outlet_id,
            Room.is_active == True,
        )
        .options(selectinload(Room.floor), selectinload(Room.category))
        .order_by(Room.room_number)
    )
    if building_id:
        r_query = r_query.join(Floor, Room.floor_id == Floor.id).where(Floor.building_id == building_id)
    if floor_id:
        r_query = r_query.where(Room.floor_id == floor_id)
    r_res = await session.execute(r_query)
    rooms = r_res.scalars().all()

    # 3. Fetch reservations strictly for target_date (skip query if no matching rooms)
    today = business_today()
    active_reservations: List[Reservation] = []
    if rooms:
        same_day_stay = and_(Reservation.check_in_date == target_date, Reservation.check_out_date == target_date)
        covers_night = and_(Reservation.check_in_date <= target_date, Reservation.check_out_date > target_date)
        if target_date < today:
            # Historical date: include checked-out stays that occupied rooms on target_date (plus same-day hourly stays)
            res_cond = and_(
                Reservation.status.in_(["RESERVED", "CHECKED_IN", "CHECKED_OUT"]),
                or_(covers_night, same_day_stay),
            )
        elif target_date > today:
            # Future date: only stays scheduled to cover target_date (plus same-day hourly stays)
            res_cond = and_(
                Reservation.status.in_(["RESERVED", "CHECKED_IN"]),
                or_(covers_night, same_day_stay),
            )
        else:
            # Today: active stays covering today + same-day hourly stays + overstaying in-house guests (BUG-13)
            res_cond = and_(
                Reservation.status.in_(["RESERVED", "CHECKED_IN"]),
                or_(
                    covers_night,
                    same_day_stay,
                    and_(
                        Reservation.check_in_date <= target_date,
                        Reservation.status == "CHECKED_IN",
                    ),
                ),
            )

        res_query = (
            select(Reservation)
            .where(
                Reservation.client_id == client_id,
                Reservation.outlet_id == outlet_id,
                res_cond,
            )
            .options(selectinload(Reservation.guest), selectinload(Reservation.category))
        )
        if building_id or floor_id:
            res_query = res_query.where(Reservation.room_id.in_([rm.id for rm in rooms]))
        reservations_res = await session.execute(res_query)
        active_reservations = list(reservations_res.scalars().all())

    # Index reservations by room_id, prioritizing in-house occupants, and track active occupancy count
    room_res_map: Dict[int, Reservation] = {}
    room_res_list_map: Dict[int, List[Reservation]] = {}
    room_occ_counts: Dict[int, int] = {}
    for res in active_reservations:
        if res.room_id:
            room_occ_counts[res.room_id] = room_occ_counts.get(res.room_id, 0) + 1
            room_res_list_map.setdefault(res.room_id, []).append(res)
            existing = room_res_map.get(res.room_id)
            if not existing or (res.status == "CHECKED_IN" and existing.status != "CHECKED_IN"):
                room_res_map[res.room_id] = res
    for rid in room_res_list_map:
        room_res_list_map[rid].sort(key=lambda r: (0 if r.status == "CHECKED_IN" else 1, r.id))

    # 4. Compute statistics
    total_rooms = len(rooms)
    available_count = 0
    reserved_count = 0
    occupied_count = 0
    ooo_count = 0

    room_items = []
    for rm in rooms:
        active_res = room_res_map.get(rm.id)
        computed_status = "AVAILABLE"

        if rm.status in ROOM_BLOCKED_STATUSES:
            computed_status = "OOO"
            ooo_count += 1
        elif active_res:
            if active_res.status in ("CHECKED_IN", "CHECKED_OUT"):
                computed_status = "OCCUPIED"
                occupied_count += 1
            else:
                computed_status = "RESERVED"
                reserved_count += 1
        else:
            available_count += 1

        effective_price = (
            rm.custom_price
            if rm.custom_price is not None
            else (rm.category.base_price if rm.category else Decimal("0.00"))
        )
        category_name = rm.custom_name if rm.custom_name else (rm.category.name if rm.category else "Standard")

        room_items.append(
            {
                "room": rm,
                "computed_status": computed_status,
                "active_reservation": active_res,
                "active_reservations": room_res_list_map.get(rm.id, []),
                "effective_price": effective_price,
                "category_name": category_name,
                "active_occupancy_count": room_occ_counts.get(rm.id, 0),
                "floor_id": rm.floor_id,
                "building_id": rm.floor.building_id if rm.floor else None,
            }
        )

    booked_count = reserved_count + occupied_count
    occupancy_pct = round((booked_count / total_rooms * 100), 1) if total_rooms > 0 else 0.0
    vacant_cleaning_count = sum(
        1
        for item in room_items
        if target_date == today and item["computed_status"] == "AVAILABLE" and item["room"].status == "CLEANING"
    )
    cleaning_count = sum(
        1
        for item in room_items
        if target_date == today
        and item["computed_status"] in ("AVAILABLE", "RESERVED")
        and item["room"].status == "CLEANING"
    )
    clean_available_count = max(0, available_count - vacant_cleaning_count)

    # Sort deterministically by category then room number so server-side Load More keeps categories grouped
    room_items.sort(key=lambda item: (item["category_name"].lower(), item["room"].room_number))

    # Apply optional server-side status & search filters
    filtered_items = room_items
    if status_filter and status_filter != "ALL":
        sf = status_filter.upper()
        if sf == "CLEANING":
            filtered_items = [
                item
                for item in filtered_items
                if target_date == today
                and item["computed_status"] in ("AVAILABLE", "RESERVED")
                and item["room"].status == "CLEANING"
            ]
        elif sf == "AVAILABLE":
            filtered_items = [
                item
                for item in filtered_items
                if item["computed_status"] == "AVAILABLE"
                and not (target_date == today and item["room"].status == "CLEANING")
            ]
        else:
            filtered_items = [item for item in filtered_items if item["computed_status"] == sf]

    clean_q = (search or "").strip().lower()
    if clean_q:
        filtered_items = [
            item
            for item in filtered_items
            if clean_q in (item["room"].room_number or "").lower()
            or clean_q in (item["category_name"] or "").lower()
            or (
                item["active_reservation"] is not None
                and item["active_reservation"].guest is not None
                and clean_q
                in f"{item['active_reservation'].guest.first_name} {item['active_reservation'].guest.last_name}".lower()
            )
        ]

    filtered_total_count = len(filtered_items)
    if limit is not None:
        safe_offset = max(0, offset)
        safe_limit = max(1, limit)
        paged_items = filtered_items[safe_offset : safe_offset + safe_limit]
    else:
        paged_items = filtered_items

    return {
        "date": target_date.isoformat(),
        "summary": {
            "total_rooms": total_rooms,
            "available_rooms": clean_available_count,
            "reserved_rooms": reserved_count,
            "occupied_rooms": occupied_count,
            "ooo_rooms": ooo_count,
            "booked_count": booked_count,
            "occupancy_percentage": occupancy_pct,
            "cleaning_rooms": cleaning_count,
        },
        "buildings": buildings,
        "rooms_data": paged_items,
        "filtered_total_count": filtered_total_count,
    }


async def get_operations_kanban(
    session: AsyncSession, client_id: int, outlet_id: int, target_date: date
) -> Dict[str, List[Reservation]]:
    """Returns arrivals, in-house, departures, and settled reservations strictly scoped to target_date."""
    await ensure_target_audience_columns(session)
    today = business_today()
    day_start_utc, day_end_utc = _business_day_utc_bounds(target_date)

    if target_date == today:
        inhouse_or_dep_cond = and_(
            Reservation.status == "CHECKED_IN",
            or_(
                Reservation.check_in_date <= target_date,
                Reservation.check_out_date <= target_date,
            ),
        )
    elif target_date > today:
        inhouse_or_dep_cond = and_(
            Reservation.status == "CHECKED_IN",
            Reservation.check_in_date <= target_date,
            Reservation.check_out_date >= target_date,
        )
    else:
        inhouse_or_dep_cond = and_(
            Reservation.status.in_(["CHECKED_IN", "CHECKED_OUT"]),
            Reservation.check_in_date <= target_date,
            Reservation.check_out_date > target_date,
        )

    checked_out_or = [
        Reservation.check_out_date == target_date,
        and_(
            Reservation.actual_check_out_time >= day_start_utc,
            Reservation.actual_check_out_time < day_end_utc,
        ),
    ]
    if target_date >= today:
        checked_out_or.append(Reservation.check_in_date == target_date)

    kanban_q = (
        select(Reservation)
        .where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            or_(
                and_(
                    Reservation.status == "RESERVED",
                    Reservation.check_in_date == target_date,
                ),
                inhouse_or_dep_cond,
                and_(
                    Reservation.status == "CHECKED_OUT",
                    or_(*checked_out_or),
                ),
            ),
        )
        .options(
            selectinload(Reservation.guest),
            selectinload(Reservation.room),
            selectinload(Reservation.category),
        )
    )
    rows = (await session.execute(kanban_q)).scalars().all()

    arrivals: List[Reservation] = []
    in_house: List[Reservation] = []
    departures: List[Reservation] = []
    settled: List[Reservation] = []

    for r in rows:
        if r.status == "RESERVED":
            if r.check_in_date == target_date:
                arrivals.append(r)
        elif r.status == "CHECKED_IN":
            if target_date == today:
                if r.check_in_date <= target_date:
                    in_house.append(r)
                if r.check_out_date <= target_date:
                    departures.append(r)
            else:
                if r.check_in_date <= target_date < r.check_out_date:
                    in_house.append(r)
                if r.check_out_date == target_date:
                    departures.append(r)
        elif r.status == "CHECKED_OUT":
            if target_date < today and r.check_in_date <= target_date < r.check_out_date:
                in_house.append(r)
            if r.check_out_date == target_date or (target_date >= today and r.check_in_date == target_date):
                settled.append(r)
            elif r.actual_check_out_time is not None:
                co_ts = (
                    r.actual_check_out_time
                    if r.actual_check_out_time.tzinfo is not None
                    else r.actual_check_out_time.replace(tzinfo=timezone.utc)
                )
                if day_start_utc <= co_ts < day_end_utc:
                    settled.append(r)

    return {
        "arrivals": arrivals,
        "in_house": in_house,
        "departures": departures,
        "settled": settled,
    }


async def get_operations_tape_chart(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    start_date: date,
    days_count: int = 7,
) -> Dict[str, Any]:
    """Returns rooms and all intersecting reservations for a multi-day tape chart window."""
    await ensure_target_audience_columns(session)
    end_date = start_date + timedelta(days=days_count)

    r_query = (
        select(Room)
        .where(
            Room.client_id == client_id,
            Room.outlet_id == outlet_id,
            Room.is_active == True,
        )
        .options(selectinload(Room.floor), selectinload(Room.category))
        .order_by(Room.room_number)
    )
    rooms = (await session.execute(r_query)).scalars().all()

    today = business_today()
    window_start_utc, _ = _business_day_utc_bounds(start_date)
    date_filters = [
        not_(
            or_(
                Reservation.check_out_date < start_date,
                Reservation.check_in_date > end_date,
            )
        ),
        and_(
            Reservation.status == "CHECKED_OUT",
            Reservation.check_in_date <= end_date,
            Reservation.actual_check_out_time.isnot(None),
            Reservation.actual_check_out_time >= window_start_utc,
        ),
    ]
    if start_date <= today:
        date_filters.append(
            and_(
                Reservation.status == "CHECKED_IN",
                Reservation.check_in_date <= end_date,
                Reservation.check_out_date < start_date,
            )
        )
    res_query = (
        select(Reservation)
        .where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            Reservation.status.in_(["RESERVED", "CHECKED_IN", "CHECKED_OUT"]),
            or_(*date_filters),
        )
        .options(selectinload(Reservation.guest), selectinload(Reservation.category))
    )
    reservations = (await session.execute(res_query)).scalars().all()

    return {
        "start_date": start_date.isoformat(),
        "days_count": days_count,
        "rooms": rooms,
        "reservations": reservations,
    }


async def get_housekeeping_board(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    floor_id: Optional[int] = None,
    status_filter: Optional[str] = None,
    target_date: Optional[date] = None,
) -> Dict[str, Any]:
    """Returns date-scoped housekeeping KPIs and tasks.
    Strictly excludes any room with an active CHECKED_IN guest until check-out,
    and scopes both KPIs and tasks strictly to target_date when provided."""
    today = business_today()
    is_live_today = target_date is None or target_date == today

    checked_in_room_ids = select(Reservation.room_id).where(
        Reservation.client_id == client_id,
        Reservation.outlet_id == outlet_id,
        Reservation.status == "CHECKED_IN",
        Reservation.room_id.isnot(None),
    )

    norm_status = (status_filter or "ALL").upper()
    status_rank = case(
        (HousekeepingTask.status == "PENDING", 0),
        (HousekeepingTask.status == "IN_PROGRESS", 1),
        (HousekeepingTask.status == "COMPLETED", 2),
        else_=3,
    )
    tasks_q = (
        select(HousekeepingTask)
        .join(Room, HousekeepingTask.room_id == Room.id)
        .where(
            HousekeepingTask.client_id == client_id,
            HousekeepingTask.outlet_id == outlet_id,
            Room.is_active == True,
        )
        .options(selectinload(HousekeepingTask.room))
        .order_by(status_rank.asc(), HousekeepingTask.id.desc())
    )
    if target_date is None or target_date >= today:
        tasks_q = tasks_q.where(
            Room.status != "OCCUPIED",
            HousekeepingTask.room_id.notin_(checked_in_room_ids),
        )
    if floor_id:
        tasks_q = tasks_q.where(Room.floor_id == floor_id)

    if norm_status in ("PENDING", "IN_PROGRESS", "COMPLETED", "INSPECTED"):
        tasks_q = tasks_q.where(HousekeepingTask.status == norm_status)
    elif target_date is None:
        tasks_q = tasks_q.where(HousekeepingTask.status.in_(["PENDING", "IN_PROGRESS"]))

    day_start_utc = None
    day_end_utc = None
    if target_date is not None:
        day_start_utc, day_end_utc = _business_day_utc_bounds(target_date)
        date_window = or_(
            # Carry forward all not-yet-cleaned rooms (PENDING / IN_PROGRESS) onto subsequent days until cleaned
            and_(
                HousekeepingTask.status.in_(["PENDING", "IN_PROGRESS"]),
                HousekeepingTask.created_at < day_end_utc,
            ),
            and_(HousekeepingTask.completed_at >= day_start_utc, HousekeepingTask.completed_at < day_end_utc),
            and_(HousekeepingTask.started_at >= day_start_utc, HousekeepingTask.started_at < day_end_utc),
            and_(HousekeepingTask.created_at >= day_start_utc, HousekeepingTask.created_at < day_end_utc),
        )
        tasks_q = tasks_q.where(date_window)

    active_tasks = list((await session.execute(tasks_q)).scalars().all())

    # Map rooms that have an arriving RESERVED guest on the viewed date (or today) for RUSH / arrival badges
    effective_date = target_date or today
    arrival_rows = (
        (
            await session.execute(
                select(Reservation)
                .where(
                    Reservation.client_id == client_id,
                    Reservation.outlet_id == outlet_id,
                    Reservation.status == "RESERVED",
                    Reservation.room_id.isnot(None),
                    Reservation.check_in_date == effective_date,
                )
                .options(selectinload(Reservation.guest))
            )
        )
        .scalars()
        .all()
    )
    arrival_by_room: Dict[int, str] = {}
    for ar in arrival_rows:
        if ar.room_id and ar.room_id not in arrival_by_room:
            guest_name = f"{ar.guest.first_name} {ar.guest.last_name}".strip() if ar.guest else "Reserved Guest"
            arrival_by_room[int(ar.room_id)] = guest_name

    # Prioritize open rush tasks (rooms with an arriving guest today) above non-rush open tasks
    _rank = {"PENDING": 0, "IN_PROGRESS": 1, "COMPLETED": 2, "INSPECTED": 3}
    active_tasks.sort(
        key=lambda t: (
            _rank.get(t.status, 4),
            0 if (t.status in ("PENDING", "IN_PROGRESS") and int(t.room_id) in arrival_by_room) else 1,
            -int(t.id),
        )
    )

    room_base = [
        Room.client_id == client_id,
        Room.outlet_id == outlet_id,
        Room.is_active == True,
    ]
    if floor_id:
        room_base.append(Room.floor_id == floor_id)

    if is_live_today:
        reserved_today_room_ids = select(Reservation.room_id).where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            Reservation.room_id.isnot(None),
            Reservation.status == "RESERVED",
            or_(
                and_(Reservation.check_in_date <= today, Reservation.check_out_date > today),
                and_(Reservation.check_in_date == today, Reservation.check_out_date == today),
            ),
        )
        kpi_q = select(
            func.count(Room.id).label("total_rooms"),
            func.count(case((Room.status.in_(ROOM_BLOCKED_STATUSES), 1))).label("ooo_rooms"),
            func.count(
                case(
                    (
                        and_(
                            Room.status.notin_(ROOM_BLOCKED_STATUSES),
                            Room.id.in_(checked_in_room_ids),
                        ),
                        1,
                    )
                )
            ).label("occ_rooms"),
            func.count(
                case(
                    (
                        and_(
                            Room.status == "CLEANING",
                            Room.id.notin_(checked_in_room_ids),
                        ),
                        1,
                    )
                )
            ).label("dirty_rooms"),
            func.count(
                case(
                    (
                        and_(
                            Room.status.notin_(ROOM_BLOCKED_STATUSES),
                            Room.status != "CLEANING",
                            Room.id.notin_(checked_in_room_ids),
                            Room.id.notin_(reserved_today_room_ids),
                        ),
                        1,
                    )
                )
            ).label("clean_rooms"),
        ).where(*room_base)
        row = (await session.execute(kpi_q)).one()
        ooo_count = int(row.ooo_rooms or 0)
        occupied_count = int(row.occ_rooms or 0)
        dirty_count = int(row.dirty_rooms or 0)
        clean_count = int(row.clean_rooms or 0)
    else:
        # Date-scoped KPI counts for past/future target_date (never count RESERVED as in-house stays)
        date_occ_statuses = ["CHECKED_IN", "CHECKED_OUT"] if target_date < today else ["CHECKED_IN"]
        date_occ_room_ids = select(Reservation.room_id).where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            Reservation.room_id.isnot(None),
            Reservation.status.in_(date_occ_statuses),
            or_(
                and_(Reservation.check_in_date <= target_date, Reservation.check_out_date > target_date),
                and_(Reservation.check_in_date == target_date, Reservation.check_out_date == target_date),
            ),
        )
        date_res_room_ids = select(Reservation.room_id).where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            Reservation.room_id.isnot(None),
            Reservation.status == "RESERVED",
            or_(
                and_(Reservation.check_in_date <= target_date, Reservation.check_out_date > target_date),
                and_(Reservation.check_in_date == target_date, Reservation.check_out_date == target_date),
            ),
        )
        open_dirty_q = (
            select(HousekeepingTask.room_id)
            .join(Room, HousekeepingTask.room_id == Room.id)
            .where(
                HousekeepingTask.client_id == client_id,
                HousekeepingTask.outlet_id == outlet_id,
                Room.is_active == True,
                HousekeepingTask.status.in_(["PENDING", "IN_PROGRESS"]),
                HousekeepingTask.created_at < day_end_utc,
            )
            .distinct()
        )
        if target_date >= today:
            # Only carry forward rooms physically still in CLEANING (never count clean AVAILABLE rooms with turndown tasks)
            open_dirty_q = open_dirty_q.where(
                Room.status == "CLEANING",
                HousekeepingTask.room_id.notin_(checked_in_room_ids),
            )
        else:
            open_dirty_q = open_dirty_q.where(
                HousekeepingTask.task_type.in_(["DEPARTURE_CLEAN", "TURNOVER_CLEAN"]),
                Room.status == "CLEANING",
            )
        if floor_id:
            open_dirty_q = open_dirty_q.where(Room.floor_id == floor_id)
        dirty_room_ids = set((await session.execute(open_dirty_q)).scalars().all())
        kpi_q = select(
            func.count(Room.id).label("total_rooms"),
            func.count(case((Room.status.in_(ROOM_BLOCKED_STATUSES), 1))).label("ooo_rooms"),
            func.count(
                case(
                    (
                        and_(
                            Room.status.notin_(ROOM_BLOCKED_STATUSES),
                            Room.id.in_(date_occ_room_ids),
                        ),
                        1,
                    )
                )
            ).label("occ_rooms"),
            func.count(
                case(
                    (
                        and_(
                            Room.status.notin_(ROOM_BLOCKED_STATUSES),
                            Room.id.notin_(date_occ_room_ids),
                            Room.id.in_(dirty_room_ids or {-1}),
                        ),
                        1,
                    )
                )
            ).label("dirty_rooms"),
            func.count(
                case(
                    (
                        and_(
                            Room.status.notin_(ROOM_BLOCKED_STATUSES),
                            Room.id.notin_(date_occ_room_ids),
                            Room.id.notin_(date_res_room_ids),
                            Room.id.notin_(dirty_room_ids or {-1}),
                        ),
                        1,
                    )
                )
            ).label("clean_rooms"),
        ).where(*room_base)
        row = (await session.execute(kpi_q)).one()
        ooo_count = int(row.ooo_rooms or 0)
        occupied_count = int(row.occ_rooms or 0)
        dirty_count = int(row.dirty_rooms or 0)
        clean_count = int(row.clean_rooms or 0)

    return {
        "dirty_count": dirty_count,
        "clean_count": clean_count,
        "occupied_count": occupied_count,
        "ooo_count": ooo_count,
        "active_tasks": active_tasks,
        "arrival_by_room": arrival_by_room,
    }


async def get_reservations_list(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    target_date: Optional[date] = None,
    status_filter: Optional[str] = None,
    booking_source: Optional[str] = None,
    unassigned_only: bool = False,
    limit: int = 150,
) -> List[Reservation]:
    """Returns reservations for PMS list & room allotment queue."""
    await ensure_target_audience_columns(session)
    stmt = (
        select(Reservation)
        .where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
        )
        .options(
            selectinload(Reservation.guest),
            selectinload(Reservation.room),
            selectinload(Reservation.category),
        )
        .order_by(Reservation.check_in_date.desc(), Reservation.id.desc())
        .limit(limit)
    )
    if target_date is not None:
        stmt = stmt.where(
            Reservation.check_in_date <= target_date,
            Reservation.check_out_date >= target_date,
        )
    if status_filter and status_filter != "ALL":
        stmt = stmt.where(Reservation.status == status_filter)
    if booking_source and booking_source != "ALL":
        stmt = stmt.where(Reservation.booking_source == booking_source)
    if unassigned_only:
        stmt = stmt.where(
            Reservation.room_id.is_(None),
            Reservation.status.in_(["RESERVED", "CHECKED_IN"]),
        )
    res = await session.execute(stmt)
    return list(res.scalars().all())


async def get_reservations_page(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    target_date: Optional[date] = None,
    status_filter: Optional[str] = None,
    booking_source: Optional[str] = None,
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 10,
) -> Dict[str, Any]:
    """Returns paginated reservations plus date-scoped KPI counts."""
    await ensure_target_audience_columns(session)
    safe_page = max(1, page)
    safe_size = max(1, min(100, page_size))

    base_conditions = [
        Reservation.client_id == client_id,
        Reservation.outlet_id == outlet_id,
    ]
    if target_date is not None:
        base_conditions.extend(
            [
                Reservation.check_in_date <= target_date,
                Reservation.check_out_date >= target_date,
            ]
        )

    # Date-scoped KPI counts (single aggregate query strictly scoped to target_date when set)
    effective_arrival_date = target_date or business_today()
    kpi_row = (
        await session.execute(
            select(
                func.count(Reservation.id).label("all_count"),
                func.count(
                    case(
                        (
                            and_(
                                Reservation.room_id.is_(None),
                                Reservation.status.in_(["RESERVED", "CHECKED_IN"]),
                            ),
                            1,
                        )
                    )
                ).label("unassigned_count"),
                func.count(
                    case(
                        (
                            and_(
                                Reservation.check_in_date == effective_arrival_date,
                                Reservation.status == "RESERVED",
                            ),
                            1,
                        )
                    )
                ).label("arriving_today_count"),
                func.count(case((Reservation.status == "CHECKED_IN", 1))).label("checked_in_count"),
            ).where(*base_conditions)
        )
    ).one()
    all_count = kpi_row.all_count or 0
    unassigned_count = kpi_row.unassigned_count or 0
    arriving_today_count = kpi_row.arriving_today_count or 0
    checked_in_count = kpi_row.checked_in_count or 0

    # Active overstay count across the outlet (CHECKED_IN past scheduled check_out_date)
    today = business_today()
    overstay_count = int(
        (
            await session.execute(
                select(func.count(Reservation.id)).where(
                    Reservation.client_id == client_id,
                    Reservation.outlet_id == outlet_id,
                    Reservation.status == "CHECKED_IN",
                    Reservation.check_out_date < today,
                )
            )
        ).scalar()
        or 0
    )

    # Filtered conditions
    if status_filter == "OVERSTAY":
        filter_conditions = [
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            Reservation.status == "CHECKED_IN",
            Reservation.check_out_date < today,
        ]
    else:
        filter_conditions = list(base_conditions)
        if status_filter == "UNASSIGNED":
            filter_conditions.extend(
                [
                    Reservation.room_id.is_(None),
                    Reservation.status.in_(["RESERVED", "CHECKED_IN"]),
                ]
            )
        elif status_filter and status_filter != "ALL":
            filter_conditions.append(Reservation.status == status_filter)

    if booking_source and booking_source != "ALL":
        filter_conditions.append(Reservation.booking_source == booking_source)

    clean_search = (search or "").strip()
    if clean_search:
        pattern = f"%{clean_search}%"
        filter_conditions.append(
            or_(
                Reservation.reservation_code.ilike(pattern),
                Reservation.reservation_notes.ilike(pattern),
                Reservation.guest.has(
                    or_(
                        Guest.first_name.ilike(pattern),
                        Guest.last_name.ilike(pattern),
                        Guest.phone.ilike(pattern),
                    )
                ),
                Reservation.category.has(RoomCategory.name.ilike(pattern)),
                Reservation.room.has(Room.room_number.ilike(pattern)),
            )
        )

    has_extra_source = bool(booking_source and booking_source != "ALL")
    if not has_extra_source and not clean_search and (not status_filter or status_filter == "ALL"):
        total_count = all_count
    elif not has_extra_source and not clean_search and status_filter == "UNASSIGNED":
        total_count = unassigned_count
    elif not has_extra_source and not clean_search and status_filter == "CHECKED_IN":
        total_count = checked_in_count
    elif not has_extra_source and not clean_search and status_filter == "OVERSTAY":
        total_count = overstay_count
    else:
        total_count = (
            await session.execute(select(func.count(Reservation.id)).where(*filter_conditions))
        ).scalar() or 0

    total_pages = max(1, (total_count + safe_size - 1) // safe_size)
    clamped_page = min(safe_page, total_pages)
    offset = (clamped_page - 1) * safe_size

    if total_count == 0:
        items: List[Reservation] = []
    else:
        stmt = (
            select(Reservation)
            .where(*filter_conditions)
            .options(
                selectinload(Reservation.guest),
                selectinload(Reservation.room),
                selectinload(Reservation.category),
            )
            .order_by(Reservation.check_in_date.desc(), Reservation.id.desc())
            .offset(offset)
            .limit(safe_size)
        )
        items = list((await session.execute(stmt)).scalars().all())

    return {
        "items": items,
        "total_count": int(total_count),
        "page": clamped_page,
        "page_size": safe_size,
        "total_pages": total_pages,
        "all_count": int(all_count),
        "unassigned_count": int(unassigned_count),
        "arriving_today_count": int(arriving_today_count),
        "checked_in_count": int(checked_in_count),
        "overstay_count": int(overstay_count),
    }


async def get_category_availability(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    check_in: date,
    check_out: date,
    check_in_time: Optional[str] = None,
    check_out_time: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Returns per-category total, booked, and available room counts across [check_in_dt, check_out_dt + buffer)."""
    from app.models.room_category import RoomCategory
    from app.services.operations.reservation_service import (
        _date_range_overlaps_inclusive,
        _parse_time_str,
        get_outlet_booking_policy,
    )

    def_ci, def_co, buf = await get_outlet_booking_policy(session, outlet_id)
    req_ci_t = _parse_time_str(check_in_time, def_ci)
    req_co_t = _parse_time_str(check_out_time, def_co)
    req_s = datetime.combine(check_in, req_ci_t)
    req_e = datetime.combine(check_out, req_co_t) + timedelta(minutes=buf)

    cats_res = await session.execute(
        select(RoomCategory)
        .where(
            RoomCategory.client_id == client_id,
            RoomCategory.outlet_id == outlet_id,
            RoomCategory.is_active == True,
        )
        .order_by(RoomCategory.id)
    )
    categories = cats_res.scalars().all()

    rooms_res = await session.execute(
        select(Room.id, Room.category_id, Room.status, Room.is_shared_room, Room.bed_capacity).where(
            Room.client_id == client_id,
            Room.outlet_id == outlet_id,
            Room.is_active == True,
        )
    )
    rooms = rooms_res.all()

    today = business_today()
    res_rows = (
        await session.execute(
            select(
                Reservation.category_id,
                Reservation.room_id,
                Reservation.check_in_date,
                Reservation.check_in_time,
                Reservation.check_out_date,
                Reservation.check_out_time,
                Reservation.is_shared_booking,
                Reservation.status,
            ).where(
                Reservation.client_id == client_id,
                Reservation.outlet_id == outlet_id,
                Reservation.status.in_(["RESERVED", "CHECKED_IN"]),
                or_(
                    _date_range_overlaps_inclusive(check_in, check_out),
                    and_(Reservation.status == "CHECKED_IN", Reservation.check_out_date < today),
                ),
            )
        )
    ).all()

    overlapping_res = []
    for cid, rid, ci_d, ci_t, co_d, co_t, shared, st in res_rows:
        eff_co_d = max(co_d, today + timedelta(days=1)) if (st == "CHECKED_IN" and co_d < today) else co_d
        s = datetime.combine(ci_d, ci_t or def_ci)
        e = datetime.combine(eff_co_d, co_t or def_co) + timedelta(minutes=buf)
        if s < req_e and e > req_s:
            overlapping_res.append((cid, rid, s, e, bool(shared)))

    room_cat = {r.id: r.category_id for r in rooms if r.status not in ROOM_BLOCKED_STATUSES}
    room_shared_meta = {
        r.id: (bool(r.is_shared_room), max(1, int(r.bed_capacity or 1)) if r.is_shared_room else 1)
        for r in rooms
        if r.status not in ROOM_BLOCKED_STATUSES
    }
    unready_room_ids_by_cat: Dict[int, set[int]] = {}
    for r in rooms:
        if r.status not in ROOM_BLOCKED_STATUSES and r.status != "AVAILABLE" and r.category_id:
            unready_room_ids_by_cat.setdefault(r.category_id, set()).add(r.id)
    starts_now = check_in <= today
    blocks = (
        await session.execute(
            select(
                MaintenanceTicket.room_id, MaintenanceTicket.blocked_from_date, MaintenanceTicket.blocked_to_date
            ).where(MaintenanceTicket.outlet_id == outlet_id, _maintenance_overlap(check_in, check_out))
        )
    ).all()

    output: List[Dict[str, Any]] = []
    for cat in categories:
        cat_room_ids = [rid for rid, cid in room_cat.items() if cid == cat.id]
        total_rooms = len(cat_room_ids)
        has_shared_rooms = any(room_shared_meta[rid][0] for rid in cat_room_ids)
        cat_res = [r for r in overlapping_res if r[0] == cat.id]
        cat_blocks = [b for b in blocks if room_cat.get(b[0]) == cat.id]

        block_points = set()
        for _, b_from, b_to in cat_blocks:
            if b_from:
                b_start_dt = datetime.combine(b_from, time.min)
                if b_start_dt < req_e:
                    block_points.add(max(req_s, b_start_dt))
            if b_to:
                b_after_dt = datetime.combine(b_to + timedelta(days=1), time.min)
                if req_s < b_after_dt < req_e:
                    block_points.add(b_after_dt)

        check_points = sorted({req_s} | {max(req_s, min(req_e, r[2])) for r in cat_res} | block_points)
        max_booked = 0
        for pt in check_points:
            if pt >= req_e:
                continue
            pt_date = pt.date()
            active_res = [r for r in cat_res if r[2] <= pt < r[3]]
            blocked_room_ids = {b[0] for b in cat_blocks if b[1] <= pt_date and (b[2] is None or pt_date <= b[2])}
            if has_shared_rooms:
                assigned_by_room: Dict[int, List[bool]] = {}
                unassigned_private = 0
                unassigned_shared = 0
                for _, rid, _, _, shared in active_res:
                    if rid is not None:
                        assigned_by_room.setdefault(int(rid), []).append(shared)
                    elif shared:
                        unassigned_shared += 1
                    else:
                        unassigned_private += 1
                fully_booked_rooms = set(blocked_room_ids)
                for rid in cat_room_ids:
                    if rid in fully_booked_rooms:
                        continue
                    is_sh, cap = room_shared_meta[rid]
                    r_stays = assigned_by_room.get(rid, [])
                    if not r_stays:
                        continue
                    if not is_sh or cap <= 1 or any(not sh for sh in r_stays) or len(r_stays) >= cap:
                        fully_booked_rooms.add(rid)
                extra_unready = 0
                if starts_now and pt_date == check_in:
                    for rid in unready_room_ids_by_cat.get(cat.id, set()):
                        if rid in fully_booked_rooms:
                            continue
                        is_sh, _ = room_shared_meta.get(rid, (False, 1))
                        if not (is_sh and assigned_by_room.get(rid) and all(assigned_by_room[rid])):
                            extra_unready += 1
                booked_here = len(fully_booked_rooms) + unassigned_private + extra_unready
                if unassigned_shared > 0 and booked_here < total_rooms:
                    # Estimate remaining bed capacity; only count room full if unassigned shared bookings exhaust all beds
                    rem_beds = 0
                    for rid in cat_room_ids:
                        if rid in fully_booked_rooms:
                            continue
                        is_sh, cap = room_shared_meta[rid]
                        r_stays = assigned_by_room.get(rid, [])
                        rem_beds += max(0, cap - len(r_stays)) if is_sh else (1 if not r_stays else 0)
                    if unassigned_shared >= rem_beds:
                        booked_here = total_rooms
            else:
                booked_room_ids = {r[1] for r in active_res if r[1] is not None}
                unassigned_count = sum(1 for r in active_res if r[1] is None)
                occupied_ids = booked_room_ids | blocked_room_ids
                extra_unready = 0
                if starts_now and pt_date == check_in:
                    extra_unready = len(unready_room_ids_by_cat.get(cat.id, set()) - occupied_ids)
                booked_here = len(occupied_ids) + unassigned_count + extra_unready
            if booked_here > max_booked:
                max_booked = booked_here
        avail = max(0, total_rooms - max_booked)
        hourly_val = (
            float(cat.hourly_rate)
            if getattr(cat, "hourly_rate", None) is not None
            else round(float(cat.base_price) / 12.0, 2)
        )
        output.append(
            {
                "category_id": int(cat.id),
                "category_name": cat.name,
                "base_price": float(cat.base_price),
                "hourly_rate": hourly_val,
                "total_rooms": total_rooms,
                "booked_count": max_booked,
                "available_count": avail,
            }
        )
    return output


def _maintenance_overlap(check_in: date, check_out: date):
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


async def get_available_rooms(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    check_in: date,
    check_out: date,
    category_id: Optional[int] = None,
    exclude_reservation_id: Optional[int] = None,
    is_shared_booking: bool = False,
    check_in_time: Optional[str] = None,
    check_out_time: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Authoritative per-room availability for [check_in_dt, check_out_dt + buffer).
    Supports time-slot/half-day turnover and private vs shared room capacity."""
    from app.services.operations.reservation_service import (
        _date_range_overlaps_inclusive,
        _parse_time_str,
        _peak_overlap_count_dt,
        _stays_overlap_dt,
        get_outlet_booking_policy,
    )

    def_ci, def_co, buf = await get_outlet_booking_policy(session, outlet_id)
    req_ci_t = _parse_time_str(check_in_time, def_ci)
    req_co_t = _parse_time_str(check_out_time, def_co)

    rooms = (
        (
            await session.execute(
                select(Room)
                .where(Room.client_id == client_id, Room.outlet_id == outlet_id, Room.is_active == True)
                .options(selectinload(Room.category))
                .order_by(Room.room_number)
            )
        )
        .scalars()
        .all()
    )
    if category_id:
        rooms = [r for r in rooms if r.category_id == category_id]
    room_ids = [r.id for r in rooms]
    today = business_today()
    room_stays: Dict[int, List[tuple]] = {}
    departing_before_req: Dict[int, datetime] = {}
    maintenance_blocked: set[int] = set()
    req_s = datetime.combine(check_in, req_ci_t)
    if room_ids:
        stmt = select(
            Reservation.room_id,
            Reservation.id,
            Reservation.reservation_code,
            Reservation.check_in_date,
            Reservation.check_in_time,
            Reservation.check_out_date,
            Reservation.check_out_time,
            Reservation.is_shared_booking,
            Reservation.status,
        ).where(
            Reservation.outlet_id == outlet_id,
            Reservation.room_id.in_(room_ids),
            Reservation.status.in_(["RESERVED", "CHECKED_IN"]),
            or_(
                _date_range_overlaps_inclusive(check_in, check_out),
                and_(Reservation.status == "CHECKED_IN", Reservation.check_out_date < today),
            ),
        )
        if exclude_reservation_id:
            stmt = stmt.where(Reservation.id != exclude_reservation_id)
        for rid, res_id, code, ci_d, ci_t, co_d, co_t, shared, st in (await session.execute(stmt)).all():
            eff_ci_t = ci_t or def_ci
            eff_co_t = co_t or def_co
            eff_co_d = max(co_d, today + timedelta(days=1)) if (st == "CHECKED_IN" and co_d < today) else co_d
            if _stays_overlap_dt(ci_d, eff_ci_t, eff_co_d, eff_co_t, check_in, req_ci_t, check_out, req_co_t, buf):
                room_stays.setdefault(int(rid), []).append(
                    (int(res_id), ci_d, eff_ci_t, eff_co_d, eff_co_t, bool(shared), code)
                )
            elif st == "CHECKED_IN" and co_d == check_in:
                free_at = datetime.combine(co_d, eff_co_t) + timedelta(minutes=buf)
                if free_at <= req_s:
                    prev = departing_before_req.get(int(rid))
                    if prev is None or free_at > prev:
                        departing_before_req[int(rid)] = free_at
        blocked = (
            (
                await session.execute(
                    select(MaintenanceTicket.room_id).where(
                        MaintenanceTicket.room_id.in_(room_ids), _maintenance_overlap(check_in, check_out)
                    )
                )
            )
            .scalars()
            .all()
        )
        for rid in blocked:
            maintenance_blocked.add(int(rid))

    own_occupied_room_id: Optional[int] = None
    if exclude_reservation_id:
        excl = (
            await session.execute(
                select(Reservation.room_id, Reservation.status).where(
                    Reservation.id == exclude_reservation_id,
                    Reservation.outlet_id == outlet_id,
                )
            )
        ).first()
        if excl and excl.status == "CHECKED_IN" and excl.room_id:
            own_occupied_room_id = int(excl.room_id)

    starts_now = check_in <= business_today()
    output: List[Dict[str, Any]] = []
    for r in rooms:
        stays = room_stays.get(int(r.id), [])
        peak = (
            _peak_overlap_count_dt(
                [(s[0], s[1], s[2], s[3], s[4], s[5]) for s in stays],
                check_in,
                req_ci_t,
                check_out,
                req_co_t,
                buf,
            )
            if stays
            else 0
        )
        cap = int(r.bed_capacity or 1) if r.is_shared_room else 1
        is_own_room = own_occupied_room_id is not None and int(r.id) == own_occupied_room_id and r.status == "OCCUPIED"
        has_private_stay = any(not s[5] for s in stays)

        if r.status in ROOM_BLOCKED_STATUSES or int(r.id) in maintenance_blocked:
            reason, available = (
                ("Under maintenance" if r.status in ROOM_BLOCKED_STATUSES else "Maintenance block during stay"),
                False,
            )
        elif is_own_room:
            reason, available = "Current Room", True
        elif not stays:
            reason, available = "Available", True
        elif not is_shared_booking:
            first = stays[0]
            free_after = (datetime.combine(first[3], first[4]) + timedelta(minutes=buf)).strftime("%H:%M")
            if first[1] == first[3]:
                reason = f"Booked {first[2].strftime('%H:%M')}→{first[4].strftime('%H:%M')} (free {free_after})"
            else:
                reason = f"Booked {first[1].isoformat()} {first[2].strftime('%H:%M')} → {first[3].isoformat()} {first[4].strftime('%H:%M')}"
            available = False
        elif not r.is_shared_room or cap <= 1:
            first = stays[0]
            reason, available = f"Private room booked ({first[6]})", False
        elif has_private_stay:
            reason, available = "Locked as Private for this time", False
        elif peak >= cap:
            reason, available = f"Shared room full ({peak}/{cap})", False
        else:
            left = cap - peak
            reason, available = f"{left}/{cap} beds left", True

        is_ready = (
            r.status == "AVAILABLE"
            or is_own_room
            or (is_shared_booking and bool(r.is_shared_room) and r.status == "OCCUPIED")
        )
        if available and starts_now and not is_ready:
            if r.status == "OCCUPIED" and int(r.id) in departing_before_req:
                free_str = departing_before_req[int(r.id)].strftime("%H:%M")
                reason = f"Available after {free_str} turnover"
            else:
                reason, available = (
                    ("Needs cleaning" if r.status == "CLEANING" else f"Room is {r.status.lower()}"),
                    False,
                )
        price = r.custom_price if r.custom_price is not None else (r.category.base_price if r.category else 0)
        output.append(
            {
                "room_id": int(r.id),
                "room_number": r.room_number,
                "category_id": int(r.category_id) if r.category_id else None,
                "category_name": r.custom_name or (r.category.name if r.category else "Custom Room"),
                "floor_id": int(r.floor_id),
                "room_status": r.status,
                "effective_price": float(money(price)),
                "is_available": available,
                "is_ready": is_ready,
                "reason": reason,
                "is_shared_room": bool(r.is_shared_room),
                "bed_capacity": cap,
                "active_occupancy_count": peak,
            }
        )
    return output

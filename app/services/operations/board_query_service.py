from datetime import date, timedelta
from decimal import Decimal
from typing import Optional, List, Dict, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, or_, not_
from sqlalchemy.orm import selectinload

from app.models.building import Building
from app.models.room import Room
from app.models.reservation import Reservation
from app.models.housekeeping import HousekeepingTask
from app.services.operations.common import ensure_target_audience_columns


async def get_operations_board(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    target_date: date,
    building_id: Optional[int] = None,
    floor_id: Optional[int] = None,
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

    # 2. Fetch all rooms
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
    if floor_id:
        r_query = r_query.where(Room.floor_id == floor_id)
    r_res = await session.execute(r_query)
    rooms = r_res.scalars().all()

    # 3. Fetch active reservations covering target_date
    res_query = (
        select(Reservation)
        .where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            Reservation.status.in_(["RESERVED", "CHECKED_IN"]),
            or_(
                and_(
                    Reservation.check_in_date <= target_date,
                    Reservation.check_out_date > target_date,
                ),
                and_(
                    Reservation.check_out_date == target_date,
                    Reservation.status == "CHECKED_IN",
                ),
            ),
        )
        .options(selectinload(Reservation.guest), selectinload(Reservation.category))
    )
    reservations_res = await session.execute(res_query)
    active_reservations = reservations_res.scalars().all()

    # Index reservations by room_id, prioritizing in-house occupants
    room_res_map: Dict[int, Reservation] = {}
    for res in active_reservations:
        if res.room_id:
            existing = room_res_map.get(res.room_id)
            if not existing or (res.status == "CHECKED_IN" and existing.status != "CHECKED_IN"):
                room_res_map[res.room_id] = res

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

        if rm.status == "MAINTENANCE":
            computed_status = "OOO"
            ooo_count += 1
        elif active_res:
            if active_res.status == "CHECKED_IN":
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
                "effective_price": effective_price,
                "category_name": category_name,
                "floor_id": rm.floor_id,
                "building_id": rm.floor.building_id if rm.floor else None,
            }
        )

    booked_count = reserved_count + occupied_count
    occupancy_pct = round((booked_count / total_rooms * 100), 1) if total_rooms > 0 else 0.0

    return {
        "date": target_date.isoformat(),
        "summary": {
            "total_rooms": total_rooms,
            "available_rooms": available_count,
            "reserved_rooms": reserved_count,
            "occupied_rooms": occupied_count,
            "ooo_rooms": ooo_count,
            "booked_count": booked_count,
            "occupancy_percentage": occupancy_pct,
        },
        "buildings": buildings,
        "rooms_data": room_items,
    }


async def get_operations_kanban(
    session: AsyncSession, client_id: int, outlet_id: int, target_date: date
) -> Dict[str, List[Reservation]]:
    """Returns arrivals, in-house, departures, and settled reservations for a date."""
    # Arrivals expected today
    arr_q = (
        select(Reservation)
        .where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            Reservation.check_in_date == target_date,
            Reservation.status == "RESERVED",
        )
        .options(
            selectinload(Reservation.guest),
            selectinload(Reservation.room),
            selectinload(Reservation.category),
        )
    )
    arrivals = (await session.execute(arr_q)).scalars().all()

    # In-House currently checked in on target_date
    inhouse_q = (
        select(Reservation)
        .where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            Reservation.status == "CHECKED_IN",
            Reservation.check_in_date <= target_date,
            Reservation.check_out_date >= target_date,
        )
        .options(
            selectinload(Reservation.guest),
            selectinload(Reservation.room),
            selectinload(Reservation.category),
        )
    )
    in_house = (await session.execute(inhouse_q)).scalars().all()

    # Departures due today
    dep_q = (
        select(Reservation)
        .where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            Reservation.check_out_date == target_date,
            Reservation.status == "CHECKED_IN",
        )
        .options(
            selectinload(Reservation.guest),
            selectinload(Reservation.room),
            selectinload(Reservation.category),
        )
    )
    departures = (await session.execute(dep_q)).scalars().all()

    # Settled / Checked out today
    settled_q = (
        select(Reservation)
        .where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            Reservation.check_out_date == target_date,
            Reservation.status == "CHECKED_OUT",
        )
        .options(
            selectinload(Reservation.guest),
            selectinload(Reservation.room),
            selectinload(Reservation.category),
        )
    )
    settled = (await session.execute(settled_q)).scalars().all()

    return {
        "arrivals": list(arrivals),
        "in_house": list(in_house),
        "departures": list(departures),
        "settled": list(settled),
    }


async def get_operations_tape_chart(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    start_date: date,
    days_count: int = 7,
) -> Dict[str, Any]:
    """Returns rooms and all intersecting reservations for a multi-day tape chart window."""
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

    res_query = (
        select(Reservation)
        .where(
            Reservation.client_id == client_id,
            Reservation.outlet_id == outlet_id,
            Reservation.status.in_(["RESERVED", "CHECKED_IN", "CHECKED_OUT"]),
            not_(
                or_(
                    Reservation.check_out_date < start_date,
                    Reservation.check_in_date > end_date,
                )
            ),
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
) -> Dict[str, Any]:
    """Returns rooms organized by housekeeping / turnover status and active cleaning tasks."""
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
    if floor_id:
        r_query = r_query.where(Room.floor_id == floor_id)
    rooms = (await session.execute(r_query)).scalars().all()

    tasks_q = (
        select(HousekeepingTask)
        .where(
            HousekeepingTask.client_id == client_id,
            HousekeepingTask.outlet_id == outlet_id,
            HousekeepingTask.status.in_(["PENDING", "IN_PROGRESS"]),
        )
        .options(selectinload(HousekeepingTask.room))
    )
    active_tasks = (await session.execute(tasks_q)).scalars().all()

    dirty_rooms = [r for r in rooms if r.status == "CLEANING"]
    clean_rooms = [r for r in rooms if r.status == "AVAILABLE"]
    occupied_rooms = [r for r in rooms if r.status == "OCCUPIED"]
    ooo_rooms = [r for r in rooms if r.status == "MAINTENANCE"]

    return {
        "rooms": rooms,
        "dirty_rooms": dirty_rooms,
        "clean_rooms": clean_rooms,
        "occupied_rooms": occupied_rooms,
        "ooo_rooms": ooo_rooms,
        "active_tasks": active_tasks,
    }

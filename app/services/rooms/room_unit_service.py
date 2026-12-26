from typing import Optional, List, Dict, Any, Union
from decimal import Decimal
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from fastapi import HTTPException, status

from app.models import Floor, RoomCategory, Room, Building
from app.core.context import UserContext
from .common import VALID_ROOM_STATUSES, ensure_authorized


async def create_room(
    db: AsyncSession,
    ctx: UserContext,
    floor_id: int,
    room_number: str,
    category_id: Optional[int] = None,
    custom_name: Optional[str] = None,
    custom_price: Optional[float] = None,
    custom_amenities: Optional[List[str]] = None,
    is_shared_room: bool = False,
    bed_capacity: int = 1,
) -> Room:
    ensure_authorized(ctx)

    clean_room_number = room_number.strip()
    if not clean_room_number:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Room number is required.")

    floor = await db.get(Floor, floor_id)
    if not floor or floor.outlet_id != int(ctx.outlet_id) or not floor.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Floor ID {floor_id} does not exist or is inactive in this hotel property.",
        )

    if category_id is not None:
        cat = await db.get(RoomCategory, category_id)
        if not cat or cat.outlet_id != int(ctx.outlet_id) or not cat.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Room category ID {category_id} does not exist or is inactive in this hotel property.",
            )

    existing = await db.execute(
        select(Room).where(
            Room.outlet_id == ctx.outlet_id,
            Room.room_number.ilike(clean_room_number),
            Room.is_active == True,
        )
    )
    if existing.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f'Room number "{clean_room_number}" already exists in this hotel property.',
        )

    custom_amenities_str = ",".join([a.strip() for a in custom_amenities if a.strip()]) if custom_amenities else None
    c_price = Decimal(str(custom_price)) if custom_price is not None else None

    new_room = Room(
        client_id=ctx.client_id,
        outlet_id=ctx.outlet_id,
        floor_id=floor_id,
        category_id=category_id,
        room_number=clean_room_number,
        custom_name=custom_name.strip() if custom_name else None,
        custom_price=c_price,
        custom_amenities=custom_amenities_str,
        is_shared_room=bool(is_shared_room),
        bed_capacity=max(2, int(bed_capacity)) if is_shared_room else 1,
        status="AVAILABLE",
        is_active=True,
    )
    db.add(new_room)
    await db.commit()
    await db.refresh(new_room)
    return new_room


async def create_bulk_rooms(
    db: AsyncSession,
    ctx: UserContext,
    floor_id: int,
    start_number: int,
    end_number: int,
    category_id: Optional[int] = None,
    prefix: Optional[str] = None,
    custom_price: Optional[float] = None,
) -> Dict[str, Any]:
    ensure_authorized(ctx)

    if start_number > end_number:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Start number cannot be greater than end number.",
        )

    count = end_number - start_number + 1
    if count > 100:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot generate more than 100 rooms in a single bulk operation.",
        )

    floor = await db.get(Floor, floor_id)
    if not floor or floor.outlet_id != int(ctx.outlet_id) or not floor.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Floor ID {floor_id} does not exist or is inactive in this hotel property.",
        )

    cat = None
    if category_id is not None:
        cat = await db.get(RoomCategory, category_id)
        if not cat or cat.outlet_id != int(ctx.outlet_id) or not cat.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Room category ID {category_id} does not exist or is inactive in this hotel property.",
            )

    pfx = prefix.strip() if prefix else ""
    room_numbers = [f"{pfx}{num}" for num in range(start_number, end_number + 1)]

    existing_res = await db.execute(
        select(Room.room_number).where(
            Room.outlet_id == ctx.outlet_id,
            Room.room_number.in_(room_numbers),
            Room.is_active == True,
        )
    )
    existing_nums = set(existing_res.scalars().all())
    if existing_nums:
        conflict_str = ", ".join(sorted(existing_nums))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"The following room number(s) already exist: {conflict_str}",
        )

    c_price = Decimal(str(custom_price)) if custom_price is not None else None

    created_rooms: List[Room] = []
    for r_num in room_numbers:
        r = Room(
            client_id=ctx.client_id,
            outlet_id=ctx.outlet_id,
            floor_id=floor_id,
            category_id=category_id,
            room_number=r_num,
            custom_price=c_price,
            status="AVAILABLE",
            is_active=True,
        )
        db.add(r)
        created_rooms.append(r)

    await db.commit()

    return {
        "status": "success",
        "message": f"Successfully created {len(created_rooms)} rooms.",
        "created_count": len(created_rooms),
        "floor": floor,
        "category": cat,
        "rooms": created_rooms,
    }


async def update_room(
    db: AsyncSession,
    ctx: UserContext,
    room_id: int,
    floor_id: Optional[int] = None,
    category_id: Optional[Union[int, str]] = "UNSET",
    room_number: Optional[str] = None,
    custom_name: Optional[Union[str, None]] = "UNSET",
    custom_price: Optional[Union[float, None]] = "UNSET",
    custom_amenities: Optional[Union[List[str], None]] = "UNSET",
    status_val: Optional[str] = None,
    is_active: Optional[bool] = None,
    is_shared_room: Optional[bool] = None,
    bed_capacity: Optional[int] = None,
) -> Room:
    ensure_authorized(ctx)

    room = await db.get(Room, room_id)
    if not room or room.client_id != int(ctx.client_id) or room.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Room with ID {room_id} not found.",
        )

    if floor_id is not None:
        floor = await db.get(Floor, floor_id)
        if (
            not floor
            or floor.client_id != int(ctx.client_id)
            or floor.outlet_id != int(ctx.outlet_id)
            or not floor.is_active
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid floor ID {floor_id}.",
            )
        room.floor_id = floor_id

    if category_id != "UNSET":
        next_cat_id = None if category_id is None else int(category_id)
        if next_cat_id != room.category_id:
            from app.models.reservation import Reservation

            active_res = (
                await db.execute(
                    select(Reservation.id)
                    .where(
                        Reservation.outlet_id == ctx.outlet_id,
                        Reservation.room_id == room.id,
                        Reservation.status.in_(("RESERVED", "CHECKED_IN")),
                    )
                    .limit(1)
                )
            ).first()
            if active_res:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f'Cannot change category of room "{room.room_number}" while active reservations exist on it.',
                )
        if next_cat_id is None:
            room.category_id = None
        else:
            cat = await db.get(RoomCategory, next_cat_id)
            if (
                not cat
                or cat.client_id != int(ctx.client_id)
                or cat.outlet_id != int(ctx.outlet_id)
                or not cat.is_active
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid category ID {category_id}.",
                )
            room.category_id = next_cat_id

    if room_number is not None:
        clean_num = room_number.strip()
        existing = await db.execute(
            select(Room).where(
                Room.client_id == ctx.client_id,
                Room.outlet_id == ctx.outlet_id,
                Room.room_number.ilike(clean_num),
                Room.id != room_id,
                Room.is_active == True,
            )
        )
        if existing.scalars().first():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f'Room number "{clean_num}" is already in use by another room.',
            )
        room.room_number = clean_num

    if custom_name != "UNSET":
        room.custom_name = custom_name.strip() if custom_name else None

    if custom_price != "UNSET":
        if custom_price is not None and custom_price < 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Room price cannot be negative.",
            )
        room.custom_price = Decimal(str(custom_price)) if custom_price is not None else None

    if custom_amenities != "UNSET":
        room.custom_amenities = (
            ",".join([a.strip() for a in custom_amenities if a.strip()]) if custom_amenities else None
        )

    if status_val is not None:
        s_upper = status_val.upper()
        await _apply_room_status_transition(db, ctx, room, s_upper)

    if is_active is not None:
        if not is_active and room.is_active:
            from app.models.reservation import Reservation

            active_res = (
                await db.execute(
                    select(Reservation.id)
                    .where(
                        Reservation.outlet_id == ctx.outlet_id,
                        Reservation.room_id == room.id,
                        Reservation.status.in_(("RESERVED", "CHECKED_IN")),
                    )
                    .limit(1)
                )
            ).first()
            if active_res:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f'Cannot deactivate room "{room.room_number}" while active reservations exist on it.',
                )
        room.is_active = is_active

    next_shared = bool(is_shared_room) if is_shared_room is not None else bool(room.is_shared_room)
    if not next_shared:
        next_capacity = 1
    elif bed_capacity is not None:
        next_capacity = max(2, int(bed_capacity))
    elif int(room.bed_capacity or 1) < 2:
        next_capacity = 3
    else:
        next_capacity = int(room.bed_capacity)

    if (next_shared != bool(room.is_shared_room) or next_capacity < int(room.bed_capacity or 1)) and (
        not next_shared or next_capacity < int(room.bed_capacity or 1)
    ):
        from app.models.reservation import Reservation

        active_stays = (
            await db.execute(
                select(Reservation.check_in_date, Reservation.check_out_date).where(
                    Reservation.outlet_id == ctx.outlet_id,
                    Reservation.room_id == room.id,
                    Reservation.status.in_(("RESERVED", "CHECKED_IN")),
                )
            )
        ).all()
        if active_stays:
            check_dates = sorted({ci for ci, _ in active_stays})
            peak = 0
            for d in check_dates:
                cnt = sum(1 for ci, co in active_stays if (ci <= d < co) or (ci == co == d))
                if cnt > peak:
                    peak = cnt
            if peak > next_capacity:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"Cannot reduce Room {room.room_number} capacity to {next_capacity} bed(s): "
                        f"{peak} overlapping active reservation(s) exist."
                    ),
                )

    room.is_shared_room = next_shared
    room.bed_capacity = next_capacity

    await db.commit()
    await db.refresh(room)
    return room


async def _apply_room_status_transition(db: AsyncSession, ctx: UserContext, room: Room, s_upper: str) -> None:
    if s_upper not in VALID_ROOM_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid room status. Must be one of: {list(VALID_ROOM_STATUSES)}",
        )

    outlet_id = int(ctx.outlet_id)
    client_id = int(ctx.client_id)

    if s_upper != "OCCUPIED":
        from app.models.reservation import Reservation

        has_checked_in = (
            await db.execute(
                select(Reservation.id)
                .where(
                    Reservation.outlet_id == outlet_id,
                    Reservation.room_id == room.id,
                    Reservation.status == "CHECKED_IN",
                )
                .limit(1)
            )
        ).first()
        if has_checked_in:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f'Cannot change room "{room.room_number}" status to {s_upper} while a guest is CHECKED_IN.',
            )

    if s_upper == "MAINTENANCE":
        from app.models.reservation import Reservation
        from app.services.operations.common import business_today

        has_reserved = (
            await db.execute(
                select(Reservation.id)
                .where(
                    Reservation.outlet_id == outlet_id,
                    Reservation.room_id == room.id,
                    Reservation.status == "RESERVED",
                    Reservation.check_out_date >= business_today(),
                )
                .limit(1)
            )
        ).first()
        if has_reserved:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f'Cannot put room "{room.room_number}" into MAINTENANCE while active reservations exist on it. Reassign or cancel them first.',
            )

    prev_status = room.status
    room.status = s_upper

    from app.models.housekeeping import HousekeepingTask, MaintenanceTicket
    from app.services.operations.common import utc_now

    if s_upper == "AVAILABLE":
        open_tasks = (
            (
                await db.execute(
                    select(HousekeepingTask).where(
                        HousekeepingTask.client_id == client_id,
                        HousekeepingTask.outlet_id == outlet_id,
                        HousekeepingTask.room_id == room.id,
                        HousekeepingTask.status.in_(("PENDING", "IN_PROGRESS")),
                    )
                )
            )
            .scalars()
            .all()
        )
        now_ts = utc_now()
        for t in open_tasks:
            t.status = "COMPLETED"
            t.completed_at = now_ts

        open_tickets = (
            (
                await db.execute(
                    select(MaintenanceTicket).where(
                        MaintenanceTicket.client_id == client_id,
                        MaintenanceTicket.outlet_id == outlet_id,
                        MaintenanceTicket.room_id == room.id,
                        MaintenanceTicket.status.notin_(["RESOLVED", "CANCELLED"]),
                    )
                )
            )
            .scalars()
            .all()
        )
        for tk in open_tickets:
            tk.status = "RESOLVED"
            tk.resolved_at = now_ts
    elif s_upper == "CLEANING":
        if prev_status in ("MAINTENANCE", "OOO"):
            open_tickets = (
                (
                    await db.execute(
                        select(MaintenanceTicket).where(
                            MaintenanceTicket.client_id == client_id,
                            MaintenanceTicket.outlet_id == outlet_id,
                            MaintenanceTicket.room_id == room.id,
                            MaintenanceTicket.status.notin_(["RESOLVED", "CANCELLED"]),
                        )
                    )
                )
                .scalars()
                .all()
            )
            now_ts = utc_now()
            for tk in open_tickets:
                tk.status = "RESOLVED"
                tk.resolved_at = now_ts

        has_open_task = (
            await db.execute(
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
        if not has_open_task:
            db.add(
                HousekeepingTask(
                    client_id=client_id,
                    outlet_id=outlet_id,
                    room_id=room.id,
                    task_type="TURNOVER_CLEAN",
                    priority="NORMAL",
                    status="PENDING",
                    room_status_before="DIRTY",
                    room_status_after="CLEAN",
                    notes=f"Marked for cleaning from Rooms setup (Room #{room.room_number})",
                )
            )


async def update_room_status(db: AsyncSession, ctx: UserContext, room_id: int, new_status: str) -> Room:
    ensure_authorized(ctx)

    s_upper = new_status.upper()
    room = await db.get(Room, room_id)
    if not room or room.client_id != int(ctx.client_id) or room.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Room with ID {room_id} not found.",
        )

    await _apply_room_status_transition(db, ctx, room, s_upper)
    await db.commit()
    await db.refresh(room)
    return room


async def get_room_by_id(db: AsyncSession, ctx: UserContext, room_id: int) -> Room:
    ensure_authorized(ctx)
    room = await db.get(Room, room_id)
    if not room or room.client_id != int(ctx.client_id) or room.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Room with ID {room_id} not found.",
        )
    return room


async def delete_room(db: AsyncSession, ctx: UserContext, room_id: int) -> Dict[str, Any]:
    ensure_authorized(ctx)

    room = await db.get(Room, room_id)
    if not room or room.client_id != int(ctx.client_id) or room.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Room with ID {room_id} not found.",
        )

    if room.status == "OCCUPIED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f'Cannot delete room "{room.room_number}" while it is OCCUPIED by a guest.',
        )

    from app.models.reservation import Reservation

    active_res = (
        await db.execute(
            select(Reservation.id)
            .where(
                Reservation.outlet_id == ctx.outlet_id,
                Reservation.room_id == room.id,
                Reservation.status.in_(("RESERVED", "CHECKED_IN")),
            )
            .limit(1)
        )
    ).first()
    if active_res:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Cannot delete room "{room.room_number}" while active or upcoming reservations exist on it.',
        )

    room.is_active = False
    await db.commit()
    return {
        "status": "success",
        "message": f'Room "{room.room_number}" removed successfully.',
    }


async def list_rooms(
    db: AsyncSession,
    ctx: UserContext,
    building_id: Optional[int] = None,
    floor_id: Optional[int] = None,
    category_id: Optional[int] = None,
    status_val: Optional[str] = None,
    is_active: bool = True,
) -> List[Dict[str, Any]]:
    ensure_authorized(ctx)

    query = (
        select(
            Room,
            Floor.name.label("floor_name"),
            Floor.floor_number.label("floor_number"),
            Floor.building_id.label("building_id"),
            Building.name.label("building_name"),
            RoomCategory.name.label("category_name"),
            RoomCategory.base_price.label("base_price"),
            RoomCategory.amenities.label("category_amenities"),
        )
        .join(Floor, Room.floor_id == Floor.id)
        .outerjoin(Building, Floor.building_id == Building.id)
        .outerjoin(RoomCategory, Room.category_id == RoomCategory.id)
        .where(Room.outlet_id == ctx.outlet_id, Room.is_active == is_active)
        .order_by(Floor.floor_number.asc(), Room.room_number.asc())
    )

    if building_id:
        query = query.where(Floor.building_id == building_id)
    if floor_id:
        query = query.where(Room.floor_id == floor_id)
    if category_id:
        query = query.where(Room.category_id == category_id)
    if status_val:
        query = query.where(Room.status == status_val.upper())

    res = await db.execute(query)
    rows = res.all()

    formatted = []
    for r, f_name, f_num, b_id, b_name, c_name, c_price, c_amenities in rows:
        if r.custom_price is not None:
            eff_price = float(r.custom_price)
        elif c_price is not None:
            eff_price = float(c_price)
        else:
            eff_price = 0.0

        if r.custom_amenities:
            eff_amenities = [a.strip() for a in r.custom_amenities.split(",") if a.strip()]
        elif c_amenities:
            eff_amenities = [a.strip() for a in c_amenities.split(",") if a.strip()]
        else:
            eff_amenities = []

        formatted.append(
            {
                "room": r,
                "floor_name": f_name,
                "floor_number": f_num,
                "building_id": b_id,
                "building_name": b_name or "Main Tower",
                "category_id": r.category_id,
                "category_name": c_name or (r.custom_name or "Custom Room"),
                "base_price": eff_price,
                "amenities": eff_amenities,
                "custom_name": r.custom_name,
                "custom_price": float(r.custom_price) if r.custom_price is not None else None,
                "custom_amenities": [a.strip() for a in r.custom_amenities.split(",") if a.strip()]
                if r.custom_amenities
                else [],
            }
        )

    return formatted

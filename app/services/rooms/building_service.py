from typing import Optional, List, Dict, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from fastapi import HTTPException, status

from app.models import Floor, Room, Building, Utility
from app.core.context import UserContext
from .common import (
    VALID_BUILDING_TYPES,
    ensure_authorized,
    _get_or_create_default_building,
)


async def create_building(
    db: AsyncSession,
    ctx: UserContext,
    name: str,
    code: Optional[str] = None,
    building_type: str = "HOTEL_TOWER",
    display_order: Optional[int] = None,
) -> Building:
    ensure_authorized(ctx)
    clean_name = name.strip()
    if not clean_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Building name cannot be empty.",
        )

    b_type = building_type.upper() if building_type else "HOTEL_TOWER"
    if b_type not in VALID_BUILDING_TYPES:
        b_type = "HOTEL_TOWER"

    # Check for name uniqueness in outlet
    existing = await db.execute(
        select(Building).where(
            Building.outlet_id == ctx.outlet_id,
            Building.name.ilike(clean_name),
            Building.is_active == True,
        )
    )
    if existing.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f'Building with name "{clean_name}" already exists in this property.',
        )

    if display_order is None:
        max_order_res = await db.execute(
            select(func.coalesce(func.max(Building.display_order), 0)).where(
                Building.outlet_id == ctx.outlet_id, Building.is_active == True
            )
        )
        display_order = (max_order_res.scalar() or 0) + 1

    building = Building(
        client_id=ctx.client_id,
        outlet_id=ctx.outlet_id,
        name=clean_name,
        code=code.strip().upper() if code else None,
        building_type=b_type,
        display_order=display_order,
        is_active=True,
    )
    db.add(building)
    await db.commit()
    await db.refresh(building)
    return building


async def list_buildings(db: AsyncSession, ctx: UserContext, is_active: bool = True) -> List[Dict[str, Any]]:
    ensure_authorized(ctx)

    floors_count_subq = (
        select(Floor.building_id, func.count(Floor.id).label("floor_count"))
        .where(Floor.outlet_id == ctx.outlet_id, Floor.is_active == True)
        .group_by(Floor.building_id)
        .subquery()
    )

    utils_count_subq = (
        select(Utility.building_id, func.count(Utility.id).label("utility_count"))
        .where(Utility.outlet_id == ctx.outlet_id, Utility.is_active == True)
        .group_by(Utility.building_id)
        .subquery()
    )

    rooms_count_subq = (
        select(Floor.building_id, func.count(Room.id).label("room_count"))
        .join(Room, Floor.id == Room.floor_id)
        .where(Room.outlet_id == ctx.outlet_id, Room.is_active == True)
        .group_by(Floor.building_id)
        .subquery()
    )

    query = (
        select(
            Building,
            func.coalesce(floors_count_subq.c.floor_count, 0).label("floor_count"),
            func.coalesce(utils_count_subq.c.utility_count, 0).label("utility_count"),
            func.coalesce(rooms_count_subq.c.room_count, 0).label("room_count"),
        )
        .outerjoin(floors_count_subq, Building.id == floors_count_subq.c.building_id)
        .outerjoin(utils_count_subq, Building.id == utils_count_subq.c.building_id)
        .outerjoin(rooms_count_subq, Building.id == rooms_count_subq.c.building_id)
        .where(Building.outlet_id == ctx.outlet_id, Building.is_active == is_active)
        .order_by(Building.display_order.asc(), Building.id.asc())
    )

    res = await db.execute(query)
    rows = res.all()

    if not rows and is_active:
        default_b = await _get_or_create_default_building(db, ctx)
        return [
            {
                "building": default_b,
                "floor_count": 0,
                "utility_count": 0,
                "room_count": 0,
            }
        ]

    return [
        {
            "building": b,
            "floor_count": f_cnt,
            "utility_count": u_cnt,
            "room_count": r_cnt,
        }
        for b, f_cnt, u_cnt, r_cnt in rows
    ]


async def get_building_by_id(db: AsyncSession, ctx: UserContext, building_id: int) -> Building:
    ensure_authorized(ctx)
    building = await db.get(Building, building_id)
    if not building or building.client_id != int(ctx.client_id) or building.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Building with ID {building_id} not found.",
        )
    return building


async def update_building(
    db: AsyncSession,
    ctx: UserContext,
    building_id: int,
    name: Optional[str] = None,
    code: Optional[str] = None,
    building_type: Optional[str] = None,
    display_order: Optional[int] = None,
    is_active: Optional[bool] = None,
) -> Building:
    ensure_authorized(ctx)
    building = await get_building_by_id(db, ctx, building_id)

    if name is not None:
        clean_name = name.strip()
        if not clean_name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Building name cannot be empty.",
            )
        existing = await db.execute(
            select(Building).where(
                Building.client_id == ctx.client_id,
                Building.outlet_id == ctx.outlet_id,
                Building.name.ilike(clean_name),
                Building.id != building_id,
                Building.is_active == True,
            )
        )
        if existing.scalars().first():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f'Building with name "{clean_name}" already exists in this property.',
            )
        building.name = clean_name

    if code is not None:
        building.code = code.strip().upper() if code else None

    if building_type is not None:
        b_type = building_type.upper()
        if b_type in VALID_BUILDING_TYPES:
            building.building_type = b_type

    if display_order is not None:
        building.display_order = display_order

    if is_active is not None:
        if not is_active and building.is_active:
            room_count_res = await db.execute(
                select(func.count(Room.id))
                .join(Floor, Room.floor_id == Floor.id)
                .where(Floor.building_id == building_id, Room.is_active == True)
            )
            room_count = room_count_res.scalar() or 0
            if room_count > 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f'Cannot deactivate building "{building.name}" because {room_count} active room(s) reside in it. Move or delete rooms first.',
                )
            total_b_res = await db.execute(
                select(func.count(Building.id)).where(
                    Building.client_id == ctx.client_id,
                    Building.outlet_id == ctx.outlet_id,
                    Building.is_active == True,
                )
            )
            if (total_b_res.scalar() or 0) <= 1:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot deactivate the only building in this property. A hotel must have at least one building.",
                )
        building.is_active = is_active

    await db.commit()
    await db.refresh(building)
    return building


async def delete_building(db: AsyncSession, ctx: UserContext, building_id: int) -> Dict[str, Any]:
    ensure_authorized(ctx)
    building = await get_building_by_id(db, ctx, building_id)

    room_count_res = await db.execute(
        select(func.count(Room.id))
        .join(Floor, Room.floor_id == Floor.id)
        .where(Floor.building_id == building_id, Room.is_active == True)
    )
    room_count = room_count_res.scalar() or 0
    if room_count > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f'Cannot delete building "{building.name}" because {room_count} active room(s) reside in it. Move or delete rooms first.',
        )

    total_b_res = await db.execute(
        select(func.count(Building.id)).where(
            Building.client_id == ctx.client_id,
            Building.outlet_id == ctx.outlet_id,
            Building.is_active == True,
        )
    )
    if (total_b_res.scalar() or 0) <= 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete the only building in this property. A hotel must have at least one building.",
        )

    building.is_active = False
    await db.commit()
    return {
        "status": "success",
        "message": f'Building "{building.name}" removed successfully.',
    }


async def reorder_buildings(db: AsyncSession, ctx: UserContext, building_ids: List[int]) -> List[Building]:
    ensure_authorized(ctx)
    if not building_ids:
        return []

    buildings_res = await db.execute(
        select(Building).where(
            Building.id.in_(building_ids),
            Building.client_id == ctx.client_id,
            Building.outlet_id == ctx.outlet_id,
            Building.is_active == True,
        )
    )
    buildings_map = {b.id: b for b in buildings_res.scalars().all()}

    ordered_list = []
    for idx, bid in enumerate(building_ids):
        b = buildings_map.get(bid)
        if b:
            b.display_order = idx + 1
            ordered_list.append(b)

    await db.commit()
    return ordered_list

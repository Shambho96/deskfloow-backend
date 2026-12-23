from typing import Optional, List, Dict, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from fastapi import HTTPException, status

from app.models import Floor, Room, Building
from app.core.context import UserContext
from .common import ensure_authorized, _get_or_create_default_building


async def create_floor(
    db: AsyncSession,
    ctx: UserContext,
    floor_number: int,
    name: str,
    building_id: Optional[int] = None,
) -> Floor:
    ensure_authorized(ctx)

    if building_id is None:
        def_b = await _get_or_create_default_building(db, ctx)
        building_id = def_b.id
    else:
        b = await db.get(Building, building_id)
        if not b or b.outlet_id != int(ctx.outlet_id) or not b.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Building ID {building_id} not found in this hotel property.",
            )

    existing = await db.execute(
        select(Floor).where(
            Floor.building_id == building_id,
            Floor.floor_number == floor_number,
            Floor.is_active == True,
        )
    )
    if existing.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Floor number {floor_number} already exists in this building.",
        )

    new_floor = Floor(
        client_id=ctx.client_id,
        outlet_id=ctx.outlet_id,
        building_id=building_id,
        floor_number=floor_number,
        name=name.strip(),
        is_active=True,
    )
    db.add(new_floor)
    await db.commit()
    await db.refresh(new_floor)
    return new_floor


async def update_floor(
    db: AsyncSession,
    ctx: UserContext,
    floor_id: int,
    floor_number: Optional[int] = None,
    name: Optional[str] = None,
    building_id: Optional[int] = None,
    is_active: Optional[bool] = None,
) -> Floor:
    ensure_authorized(ctx)

    floor = await db.get(Floor, floor_id)
    if not floor or floor.client_id != int(ctx.client_id) or floor.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Floor with ID {floor_id} not found in this hotel property.",
        )

    old_building_id = floor.building_id
    target_building_id = building_id if building_id is not None else old_building_id
    if building_id is not None and building_id != old_building_id:
        b = await db.get(Building, building_id)
        if not b or b.client_id != int(ctx.client_id) or b.outlet_id != int(ctx.outlet_id) or not b.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Target building ID {building_id} not found.",
            )

    target_number = floor_number if floor_number is not None else floor.floor_number
    if (floor_number is not None and floor_number != floor.floor_number) or (
        building_id is not None and building_id != old_building_id
    ):
        existing = await db.execute(
            select(Floor).where(
                Floor.client_id == ctx.client_id,
                Floor.building_id == target_building_id,
                Floor.floor_number == target_number,
                Floor.id != floor_id,
                Floor.is_active == True,
            )
        )
        if existing.scalars().first():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Floor number {target_number} is already in use in this building.",
            )
        floor.floor_number = target_number

    if building_id is not None:
        floor.building_id = building_id

    if name is not None:
        floor.name = name.strip()
    if is_active is not None:
        if not is_active and floor.is_active:
            room_count_res = await db.execute(
                select(func.count(Room.id)).where(Room.floor_id == floor_id, Room.is_active == True)
            )
            room_count = room_count_res.scalar() or 0
            if room_count > 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f'Cannot deactivate floor "{floor.name}" because {room_count} active rooms lie on it. Move or delete rooms first.',
                )
        floor.is_active = is_active

    await db.commit()
    await db.refresh(floor)
    return floor


async def delete_floor(db: AsyncSession, ctx: UserContext, floor_id: int) -> Dict[str, Any]:
    ensure_authorized(ctx)

    floor = await db.get(Floor, floor_id)
    if not floor or floor.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Floor with ID {floor_id} not found.",
        )

    room_count_res = await db.execute(
        select(func.count(Room.id)).where(Room.floor_id == floor_id, Room.is_active == True)
    )
    room_count = room_count_res.scalar() or 0
    if room_count > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f'Cannot delete floor "{floor.name}" because {room_count} active rooms lie on it. Move or delete rooms first.',
        )

    floor.is_active = False
    await db.commit()
    return {
        "status": "success",
        "message": f'Floor "{floor.name}" removed successfully.',
    }


async def reorder_floors(
    db: AsyncSession,
    ctx: UserContext,
    building_id: int,
    floor_ids_bottom_to_top: List[int],
) -> List[Floor]:
    ensure_authorized(ctx)
    if not floor_ids_bottom_to_top:
        return []

    res = await db.execute(
        select(Floor).where(
            Floor.id.in_(floor_ids_bottom_to_top),
            Floor.client_id == ctx.client_id,
            Floor.building_id == building_id,
            Floor.outlet_id == ctx.outlet_id,
            Floor.is_active == True,
        )
    )
    floors_map = {f.id: f for f in res.scalars().all()}
    if len(floors_map) != len(floor_ids_bottom_to_top):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="One or more floor IDs are invalid or do not belong to this building.",
        )

    for idx, fid in enumerate(floor_ids_bottom_to_top):
        f = floors_map[fid]
        f.floor_number = -(10000 + idx * 10 + f.id)
    await db.flush()

    ordered_floors = []
    for idx, fid in enumerate(floor_ids_bottom_to_top):
        f = floors_map[fid]
        f.floor_number = idx + 1
        ordered_floors.append(f)

    await db.commit()
    return ordered_floors


async def list_floors(
    db: AsyncSession,
    ctx: UserContext,
    building_id: Optional[int] = None,
    is_active: bool = True,
) -> List[Dict[str, Any]]:
    ensure_authorized(ctx)

    query = (
        select(
            Floor,
            func.count(Room.id).filter(Room.is_active == True).label("room_count"),
            Building.name.label("building_name"),
        )
        .outerjoin(Room, Floor.id == Room.floor_id)
        .outerjoin(Building, Floor.building_id == Building.id)
        .where(Floor.client_id == ctx.client_id, Floor.outlet_id == ctx.outlet_id, Floor.is_active == is_active)
    )

    if building_id is not None:
        query = query.where(Floor.building_id == building_id)

    query = query.group_by(Floor.id, Building.name).order_by(Floor.floor_number.asc())
    res = await db.execute(query)
    rows = res.all()
    return [{"floor": f, "room_count": count, "building_name": b_name or "Main Tower"} for f, count, b_name in rows]


async def get_floor_by_id(db: AsyncSession, ctx: UserContext, floor_id: int) -> Floor:
    ensure_authorized(ctx)
    floor = await db.get(Floor, floor_id)
    if not floor or floor.client_id != int(ctx.client_id) or floor.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Floor with ID {floor_id} not found.",
        )
    return floor

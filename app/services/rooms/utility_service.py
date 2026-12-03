from typing import Optional, List, Dict, Any, Union
from decimal import Decimal
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from fastapi import HTTPException, status

from app.models import Floor, Building, Utility
from app.core.context import UserContext
from .common import VALID_UTILITY_STATUSES, ensure_authorized


async def create_utility(
    db: AsyncSession,
    ctx: UserContext,
    building_id: int,
    name: str,
    utility_type: str,
    floor_id: Optional[int] = None,
    status: str = "OPEN",
    capacity: Optional[int] = None,
    operating_hours: Optional[str] = None,
    is_bookable: bool = False,
    rental_price: Optional[float] = None,
    amenities: Optional[List[str]] = None,
) -> Utility:
    ensure_authorized(ctx)
    clean_name = name.strip()
    if not clean_name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Utility name is required.")

    building = await db.get(Building, building_id)
    if not building or building.outlet_id != int(ctx.outlet_id) or not building.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Building ID {building_id} not found.",
        )

    if floor_id is not None:
        floor = await db.get(Floor, floor_id)
        if not floor or floor.outlet_id != int(ctx.outlet_id) or not floor.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Floor ID {floor_id} not found.",
            )

    s_upper = status.upper() if status else "OPEN"
    if s_upper not in VALID_UTILITY_STATUSES:
        s_upper = "OPEN"

    amenities_str = ",".join([a.strip() for a in amenities if a.strip()]) if amenities else None
    r_price = Decimal(str(rental_price)) if rental_price is not None else None

    utility = Utility(
        client_id=ctx.client_id,
        outlet_id=ctx.outlet_id,
        building_id=building_id,
        floor_id=floor_id,
        name=clean_name,
        utility_type=utility_type.strip().upper(),
        status=s_upper,
        capacity=capacity,
        operating_hours=operating_hours.strip() if operating_hours else None,
        is_bookable=is_bookable,
        rental_price=r_price,
        amenities=amenities_str,
        is_active=True,
    )
    db.add(utility)
    await db.commit()
    await db.refresh(utility)
    return utility


async def update_utility(
    db: AsyncSession,
    ctx: UserContext,
    utility_id: int,
    name: Optional[str] = None,
    utility_type: Optional[str] = None,
    building_id: Optional[int] = None,
    floor_id: Optional[Union[int, None]] = "UNSET",
    status_val: Optional[str] = None,
    capacity: Optional[int] = None,
    operating_hours: Optional[str] = None,
    is_bookable: Optional[bool] = None,
    rental_price: Optional[float] = None,
    amenities: Optional[List[str]] = None,
    is_active: Optional[bool] = None,
) -> Utility:
    ensure_authorized(ctx)

    u = await db.get(Utility, utility_id)
    if not u or u.client_id != int(ctx.client_id) or u.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Utility with ID {utility_id} not found.",
        )

    if name is not None:
        u.name = name.strip()

    if utility_type is not None:
        u.utility_type = utility_type.strip().upper()

    if building_id is not None:
        b = await db.get(Building, building_id)
        if not b or b.client_id != int(ctx.client_id) or b.outlet_id != int(ctx.outlet_id) or not b.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Building ID {building_id} not found.",
            )
        u.building_id = building_id

    if floor_id != "UNSET":
        if floor_id is None:
            u.floor_id = None
        else:
            f = await db.get(Floor, int(floor_id))
            if not f or f.client_id != int(ctx.client_id) or f.outlet_id != int(ctx.outlet_id) or not f.is_active:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Floor ID {floor_id} not found.",
                )
            u.floor_id = int(floor_id)

    if status_val is not None:
        s_upper = status_val.upper()
        if s_upper not in VALID_UTILITY_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Status must be one of: {list(VALID_UTILITY_STATUSES)}",
            )
        u.status = s_upper

    if capacity is not None:
        u.capacity = capacity

    if operating_hours is not None:
        u.operating_hours = operating_hours.strip() if operating_hours else None

    if is_bookable is not None:
        u.is_bookable = is_bookable

    if rental_price is not None:
        u.rental_price = Decimal(str(rental_price)) if rental_price is not None else None

    if amenities is not None:
        u.amenities = ",".join([a.strip() for a in amenities if a.strip()]) if amenities else None

    if is_active is not None:
        u.is_active = is_active

    await db.commit()
    await db.refresh(u)
    return u


async def update_utility_status(db: AsyncSession, ctx: UserContext, utility_id: int, status_val: str) -> Utility:
    ensure_authorized(ctx)
    s_upper = status_val.upper()
    if s_upper not in VALID_UTILITY_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Status must be one of: {list(VALID_UTILITY_STATUSES)}",
        )

    u = await db.get(Utility, utility_id)
    if not u or u.client_id != int(ctx.client_id) or u.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Utility with ID {utility_id} not found.",
        )

    u.status = s_upper
    await db.commit()
    await db.refresh(u)
    return u


async def delete_utility(db: AsyncSession, ctx: UserContext, utility_id: int) -> Dict[str, Any]:
    ensure_authorized(ctx)
    u = await db.get(Utility, utility_id)
    if not u or u.client_id != int(ctx.client_id) or u.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Utility with ID {utility_id} not found.",
        )

    u.is_active = False
    await db.commit()
    return {"status": "success", "message": f'Utility "{u.name}" removed successfully.'}


async def list_utilities(
    db: AsyncSession,
    ctx: UserContext,
    building_id: Optional[int] = None,
    floor_id: Optional[int] = None,
    is_active: bool = True,
) -> List[Utility]:
    ensure_authorized(ctx)
    query = (
        select(Utility)
        .where(Utility.client_id == ctx.client_id, Utility.outlet_id == ctx.outlet_id, Utility.is_active == is_active)
        .order_by(
            Utility.building_id.asc(),
            Utility.floor_id.asc().nullsfirst(),
            Utility.name.asc(),
        )
    )
    if building_id is not None:
        query = query.where(Utility.building_id == building_id)
    if floor_id is not None:
        query = query.where(Utility.floor_id == floor_id)

    res = await db.execute(query)
    return list(res.scalars().all())

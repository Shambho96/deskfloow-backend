from typing import Optional, List, Dict, Any
from decimal import Decimal
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from fastapi import HTTPException, status

from app.models import RoomCategory, Room
from app.core.context import UserContext
from .common import ensure_authorized


async def create_room_category(
    db: AsyncSession,
    ctx: UserContext,
    name: str,
    base_price: float,
    code: Optional[str] = None,
    max_adults: int = 2,
    max_children: int = 1,
    base_adults: int = 2,
    max_extra_beds: int = 0,
    extra_adult_charge: float = 0.0,
    extra_child_charge: float = 0.0,
    amenities: Optional[List[str]] = None,
    hourly_rate: Optional[float] = None,
) -> RoomCategory:
    ensure_authorized(ctx)

    clean_name = name.strip()
    existing = await db.execute(
        select(RoomCategory).where(
            RoomCategory.outlet_id == ctx.outlet_id,
            RoomCategory.name.ilike(clean_name),
            RoomCategory.is_active == True,
        )
    )
    if existing.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f'Room category "{clean_name}" already exists in this hotel property.',
        )

    amenities_str = ",".join([a.strip() for a in amenities if a.strip()]) if amenities else ""

    if base_price < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Base price cannot be negative.",
        )
    if hourly_rate is not None and hourly_rate < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Hourly rate cannot be negative.",
        )

    new_cat = RoomCategory(
        client_id=ctx.client_id,
        outlet_id=ctx.outlet_id,
        name=clean_name,
        code=code.strip().upper() if code else None,
        base_price=Decimal(str(base_price)),
        hourly_rate=Decimal(str(hourly_rate)) if hourly_rate is not None else None,
        max_adults=max_adults,
        max_children=max_children,
        base_adults=base_adults,
        max_extra_beds=max_extra_beds,
        extra_adult_charge=Decimal(str(extra_adult_charge)),
        extra_child_charge=Decimal(str(extra_child_charge)),
        amenities=amenities_str,
        is_active=True,
    )
    db.add(new_cat)
    await db.commit()
    await db.refresh(new_cat)
    return new_cat


async def update_room_category(
    db: AsyncSession,
    ctx: UserContext,
    category_id: int,
    name: Optional[str] = None,
    code: Optional[str] = None,
    base_price: Optional[float] = None,
    max_adults: Optional[int] = None,
    max_children: Optional[int] = None,
    base_adults: Optional[int] = None,
    max_extra_beds: Optional[int] = None,
    extra_adult_charge: Optional[float] = None,
    extra_child_charge: Optional[float] = None,
    amenities: Optional[List[str]] = None,
    is_active: Optional[bool] = None,
    hourly_rate: Optional[float] = None,
) -> RoomCategory:
    ensure_authorized(ctx)

    cat = await db.get(RoomCategory, category_id)
    if not cat or cat.client_id != int(ctx.client_id) or cat.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Room category with ID {category_id} not found.",
        )

    if name is not None:
        clean_name = name.strip()
        existing = await db.execute(
            select(RoomCategory).where(
                RoomCategory.client_id == ctx.client_id,
                RoomCategory.outlet_id == ctx.outlet_id,
                RoomCategory.name.ilike(clean_name),
                RoomCategory.id != category_id,
                RoomCategory.is_active == True,
            )
        )
        if existing.scalars().first():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f'Room category "{clean_name}" is already in use.',
            )
        cat.name = clean_name

    if code is not None:
        cat.code = code.strip().upper() if code else None
    if base_price is not None:
        if base_price < 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Base price cannot be negative.",
            )
        cat.base_price = Decimal(str(base_price))
    if hourly_rate is not None:
        if hourly_rate < 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Hourly rate cannot be negative.",
            )
        cat.hourly_rate = Decimal(str(hourly_rate))
    if max_adults is not None:
        cat.max_adults = max_adults
    if max_children is not None:
        cat.max_children = max_children
    if base_adults is not None:
        cat.base_adults = base_adults
    if max_extra_beds is not None:
        cat.max_extra_beds = max_extra_beds
    if extra_adult_charge is not None:
        cat.extra_adult_charge = Decimal(str(extra_adult_charge))
    if extra_child_charge is not None:
        cat.extra_child_charge = Decimal(str(extra_child_charge))
    if amenities is not None:
        cat.amenities = ",".join([a.strip() for a in amenities if a.strip()])
    if is_active is not None:
        if not is_active and cat.is_active:
            await _assert_category_can_deactivate(db, int(ctx.outlet_id), cat)
        cat.is_active = is_active

    await db.commit()
    await db.refresh(cat)
    return cat


async def _assert_category_can_deactivate(db: AsyncSession, outlet_id: int, cat: RoomCategory) -> None:
    room_count_res = await db.execute(
        select(func.count(Room.id)).where(Room.category_id == cat.id, Room.is_active == True)
    )
    room_count = room_count_res.scalar() or 0
    if room_count > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f'Cannot delete category "{cat.name}" because {room_count} active room(s) belong to it. Reassign rooms first.',
        )
    from app.models.reservation import Reservation

    active_res = (
        await db.execute(
            select(Reservation.id)
            .where(
                Reservation.outlet_id == outlet_id,
                Reservation.category_id == cat.id,
                Reservation.status.in_(("RESERVED", "CHECKED_IN")),
            )
            .limit(1)
        )
    ).first()
    if active_res:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Cannot deactivate category "{cat.name}" while active reservations exist on it.',
        )


async def delete_room_category(db: AsyncSession, ctx: UserContext, category_id: int) -> Dict[str, Any]:
    ensure_authorized(ctx)

    cat = await db.get(RoomCategory, category_id)
    if not cat or cat.client_id != int(ctx.client_id) or cat.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Room category with ID {category_id} not found.",
        )

    await _assert_category_can_deactivate(db, int(ctx.outlet_id), cat)

    cat.is_active = False
    await db.commit()
    return {
        "status": "success",
        "message": f'Room category "{cat.name}" removed successfully.',
    }


async def list_room_categories(db: AsyncSession, ctx: UserContext, is_active: bool = True) -> List[Dict[str, Any]]:
    ensure_authorized(ctx)

    query = (
        select(
            RoomCategory,
            func.count(Room.id).filter(Room.is_active == True).label("room_count"),
        )
        .outerjoin(Room, RoomCategory.id == Room.category_id)
        .where(
            RoomCategory.client_id == ctx.client_id,
            RoomCategory.outlet_id == ctx.outlet_id,
            RoomCategory.is_active == is_active,
        )
        .group_by(RoomCategory.id)
        .order_by(RoomCategory.name.asc())
    )
    res = await db.execute(query)
    rows = res.all()
    return [{"category": c, "room_count": count} for c, count in rows]


async def get_room_category_by_id(db: AsyncSession, ctx: UserContext, category_id: int) -> RoomCategory:
    ensure_authorized(ctx)
    cat = await db.get(RoomCategory, category_id)
    if not cat or cat.client_id != int(ctx.client_id) or cat.outlet_id != int(ctx.outlet_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Room category with ID {category_id} not found.",
        )
    return cat

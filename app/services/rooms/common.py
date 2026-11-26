from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.models import Building
from app.core.context import UserContext

VALID_ROOM_STATUSES = ("AVAILABLE", "OCCUPIED", "CLEANING", "MAINTENANCE")
VALID_UTILITY_STATUSES = ("OPEN", "CLOSED", "CLEANING", "MAINTENANCE")
VALID_BUILDING_TYPES = (
    "HOTEL_TOWER",
    "VILLAS",
    "RESORT_WING",
    "OUTDOOR_GROUNDS",
    "FACILITY_BLOCK",
    "OTHER",
)


def ensure_authorized(ctx: UserContext):
    if ctx.role not in ("OWNER", "MANAGER"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Owners and Managers have access to hotel layout and room operations.",
        )


async def _get_or_create_default_building(db: AsyncSession, ctx: UserContext) -> Building:
    result = await db.execute(
        select(Building)
        .where(Building.outlet_id == ctx.outlet_id, Building.is_active == True)
        .order_by(Building.display_order.asc(), Building.id.asc())
    )
    b = result.scalars().first()
    if not b:
        b = Building(
            client_id=ctx.client_id,
            outlet_id=ctx.outlet_id,
            name="Main Tower",
            code="MT",
            building_type="HOTEL_TOWER",
            display_order=1,
            is_active=True,
        )
        db.add(b)
        await db.commit()
        await db.refresh(b)
    return b

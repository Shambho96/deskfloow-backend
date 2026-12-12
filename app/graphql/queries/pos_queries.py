import strawberry
from strawberry.types import Info

from app.db.session import AsyncSessionLocal
from app.graphql.helpers import get_auth_context
from app.graphql.types.pos_types import (
    PosFloorGql,
    PosFloorPlanGql,
    PosMenuCatalogGql,
    PosMenuCategoryGql,
    PosMenuItemGql,
    PosTableGql,
)
from app.services.pos_menu_service import get_pos_menu
from app.services.pos_table_service import get_pos_floor_plan


def _to_cat_gql(c) -> PosMenuCategoryGql:
    return PosMenuCategoryGql(
        id=int(c.id),
        outlet_id=int(c.outlet_id),
        name=c.name,
        icon=c.icon,
        display_order=int(c.display_order),
        is_active=bool(c.is_active),
    )


def _to_item_gql(i, cat_name: str | None = None) -> PosMenuItemGql:
    return PosMenuItemGql(
        id=int(i.id),
        outlet_id=int(i.outlet_id),
        category_id=int(i.category_id),
        category_name=cat_name,
        name=i.name,
        description=i.description or "",
        price=float(i.price),
        tax_rate=float(i.tax_rate),
        item_type=i.item_type,
        station=i.station,
        prep_time_minutes=int(i.prep_time_minutes),
        is_available=bool(i.is_available),
        image_url=i.image_url,
        display_order=int(i.display_order),
        is_active=bool(i.is_active),
    )


def _to_floor_gql(f) -> PosFloorGql:
    return PosFloorGql(
        id=int(f.id),
        outlet_id=int(f.outlet_id),
        name=f.name,
        description=f.description or "",
        display_order=int(f.display_order),
        is_active=bool(f.is_active),
    )


def _to_table_gql(t, section_name: str = "") -> PosTableGql:
    return PosTableGql(
        id=int(t.id),
        outlet_id=int(t.outlet_id),
        floor_id=int(t.floor_id),
        section_name=section_name,
        table_number=t.table_number,
        capacity=int(t.capacity),
        status=t.status,
        current_order_id=int(t.current_order_id) if t.current_order_id is not None else None,
        current_order_number=t.current_order_number,
        seated_guests=int(t.seated_guests) if t.seated_guests is not None else None,
        time_seated=t.time_seated.isoformat() if t.time_seated is not None else None,
        active_total=float(t.active_total or 0),
        display_order=int(t.display_order),
        is_active=bool(t.is_active),
    )


@strawberry.type
class PosQuery:
    @strawberry.field
    async def pos_menu(self, info: Info, include_inactive: bool = False) -> PosMenuCatalogGql:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as db:
            data = await get_pos_menu(db, int(ctx.outlet_id), include_inactive=include_inactive)
            cat_names = data["category_names"]
            return PosMenuCatalogGql(
                categories=[_to_cat_gql(c) for c in data["categories"]],
                items=[_to_item_gql(i, cat_names.get(int(i.category_id))) for i in data["items"]],
            )

    @strawberry.field
    async def pos_floor_plan(self, info: Info, include_inactive: bool = False) -> PosFloorPlanGql:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as db:
            data = await get_pos_floor_plan(db, int(ctx.outlet_id), include_inactive=include_inactive)
            floor_names = data["floor_names"]
            return PosFloorPlanGql(
                floors=[_to_floor_gql(f) for f in data["floors"]],
                tables=[_to_table_gql(t, floor_names.get(int(t.floor_id), "")) for t in data["tables"]],
            )

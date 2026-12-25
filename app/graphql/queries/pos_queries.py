from typing import List, Optional

import strawberry
from strawberry.types import Info

from app.core.rate_limit import public_token_rate_limiter
from app.db.session import AsyncSessionLocal
from app.graphql.helpers import get_auth_context
from app.graphql.types.pos_types import (
    GuestQrMenuGql,
    PosFloorGql,
    PosFloorPlanGql,
    PosKotTicketGql,
    PosMenuCatalogGql,
    PosMenuCategoryGql,
    PosMenuItemGql,
    PosOrderGql,
    PosOrderHistoryPageGql,
    PosOrderHistorySummaryGql,
    PosOrderItemGql,
    PosTableGql,
)
from app.services.pos_guest_qr_service import get_guest_qr_menu
from app.services.pos_menu_service import get_pos_menu
from app.services.pos_order_service import get_pos_kots, get_pos_order_history, get_pos_orders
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


def _to_order_item_gql(it) -> PosOrderItemGql:
    return PosOrderItemGql(
        id=int(it.id),
        order_id=int(it.order_id),
        menu_item_id=int(it.menu_item_id) if it.menu_item_id is not None else None,
        item_name=it.item_name,
        quantity=int(it.quantity),
        unit_price=float(it.unit_price),
        tax_rate=float(it.tax_rate),
        total_amount=float(it.total_amount),
        special_instructions=it.special_instructions,
        item_type=it.item_type,
        station=it.station,
        status=it.status,
        kot_number=it.kot_number,
    )


def _to_order_gql(o) -> PosOrderGql:
    return PosOrderGql(
        id=int(o.id),
        order_number=o.order_number,
        channel=o.channel,
        status=o.status,
        created_at=o.created_at.isoformat(),
        table_id=int(o.table_id) if o.table_id is not None else None,
        table_number=o.table_number,
        reservation_id=int(o.reservation_id) if o.reservation_id is not None else None,
        room_number=o.room_number,
        guest_name=o.guest_name,
        guest_phone=o.guest_phone,
        guest_tags=list(o.guest_tags or []),
        seated_guests=int(o.seated_guests) if o.seated_guests is not None else None,
        server_name=o.server_name,
        items=[_to_order_item_gql(it) for it in (o.items or [])],
        subtotal=float(o.subtotal),
        tax_amount=float(o.tax_amount),
        discount_amount=float(o.discount_amount),
        grand_total=float(o.grand_total),
        payment_status=o.payment_status,
        payment_method=o.payment_method,
        folio_id=int(o.folio_id) if o.folio_id is not None else None,
        settled_at=o.settled_at.isoformat() if o.settled_at is not None else None,
        guest_received_at=o.guest_received_at.isoformat() if o.guest_received_at is not None else None,
        notes=o.notes,
    )


def _to_kot_gql(k) -> PosKotTicketGql:
    return PosKotTicketGql(
        id=int(k.id),
        kot_number=k.kot_number,
        order_id=int(k.order_id),
        order_number=k.order_number,
        order_channel=k.order_channel,
        station=k.station,
        status=k.status,
        created_at=k.created_at.isoformat(),
        table_number=k.table_number,
        room_number=k.room_number,
        guest_name=k.guest_name,
        guest_tags=list(k.guest_tags or []),
        items=[_to_order_item_gql(it) for it in (k.items or [])],
        notes=k.notes,
        dispatched_at=k.dispatched_at.isoformat() if k.dispatched_at is not None else None,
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

    @strawberry.field
    async def pos_orders(self, info: Info, include_settled: bool = False) -> List[PosOrderGql]:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as db:
            rows = await get_pos_orders(db, int(ctx.outlet_id), include_settled=include_settled)
            return [_to_order_gql(o) for o in rows]

    @strawberry.field
    async def pos_order_history(
        self,
        info: Info,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        channel: Optional[str] = None,
        status: Optional[str] = None,
        payment_method: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> PosOrderHistoryPageGql:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as db:
            res = await get_pos_order_history(
                db=db,
                outlet_id=int(ctx.outlet_id),
                from_date=from_date,
                to_date=to_date,
                channel=channel,
                status=status,
                payment_method=payment_method,
                search=search,
                limit=limit,
                offset=offset,
            )
            s = res["summary"]
            return PosOrderHistoryPageGql(
                orders=[_to_order_gql(o) for o in res["orders"]],
                total_count=res["total_count"],
                has_more=res["has_more"],
                summary=PosOrderHistorySummaryGql(
                    total_orders=s["total_orders"],
                    total_revenue=s["total_revenue"],
                    room_folio_total=s["room_folio_total"],
                    direct_paid_total=s["direct_paid_total"],
                    unpaid_amount=s["unpaid_amount"],
                ),
            )

    @strawberry.field
    async def pos_kots(self, info: Info, include_dispatched: bool = False) -> List[PosKotTicketGql]:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as db:
            rows = await get_pos_kots(db, int(ctx.outlet_id), include_dispatched=include_dispatched)
            return [_to_kot_gql(k) for k in rows]

    @strawberry.field
    async def guest_qr_menu(self, info: Info, token: str) -> GuestQrMenuGql:
        await public_token_rate_limiter(info.context.request)
        async with AsyncSessionLocal() as db:
            data = await get_guest_qr_menu(db, token)
            cat_names = data["category_names"]
            return GuestQrMenuGql(
                outlet_id=data["outlet_id"],
                reservation_id=data["reservation_id"],
                room_number=data["room_number"],
                guest_name=data["guest_name"],
                categories=[_to_cat_gql(c) for c in data["categories"]],
                items=[_to_item_gql(i, cat_names.get(int(i.category_id))) for i in data["items"]],
                active_orders=[_to_order_gql(o) for o in data["active_orders"]],
            )

from typing import List, Optional

import strawberry
from strawberry.types import Info

from app.core.rate_limit import public_token_rate_limiter
from app.db.session import AsyncSessionLocal
from app.graphql.helpers import get_auth_context, require_admin_role
from app.graphql.queries.pos_queries import (
    _to_cat_gql,
    _to_floor_gql,
    _to_item_gql,
    _to_kot_gql,
    _to_order_gql,
    _to_table_gql,
)
from app.graphql.types.pos_types import (
    FirePosOrderInput,
    PosFloorGql,
    PosFloorInput,
    PosKotTicketGql,
    PosMenuCategoryGql,
    PosMenuCategoryInput,
    PosMenuItemGql,
    PosMenuItemInput,
    PosOrderGql,
    PosOrderLineInput,
    PosTableGql,
    PosTableInput,
    PresignedImageUploadGql,
    SettlePosOrderInput,
)
from sqlalchemy import select
from app.models.reservation import Reservation
from app.services.pos_guest_qr_service import (
    confirm_guest_qr_order_received,
    ensure_pos_order_token,
    place_guest_qr_order,
)
from app.services.pos_menu_service import (
    delete_pos_category,
    delete_pos_menu_item,
    toggle_pos_menu_item_availability,
    upsert_pos_category,
    upsert_pos_menu_item,
)
from app.services.pos_order_service import fire_pos_order, settle_pos_order, update_pos_kot_status
from app.services.pos_table_service import (
    delete_pos_floor,
    delete_pos_table,
    update_pos_table_status,
    upsert_pos_floor,
    upsert_pos_table,
)
from app.services.s3_service import create_pos_menu_image_upload_url


@strawberry.type
class PosMutation:
    @strawberry.mutation
    async def create_pos_menu_image_upload_url(
        self,
        info: Info,
        filename: str,
        content_type: str,
        content_length: Optional[int] = None,
    ) -> PresignedImageUploadGql:
        ctx = get_auth_context(info)
        require_admin_role(ctx)
        res = create_pos_menu_image_upload_url(
            outlet_id=int(ctx.outlet_id),
            filename=filename,
            content_type=content_type,
            content_length=content_length,
        )
        return PresignedImageUploadGql(
            upload_url=res["upload_url"],
            public_url=res["public_url"],
            object_key=res["object_key"],
        )

    @strawberry.mutation
    async def upsert_pos_category(
        self,
        info: Info,
        input: PosMenuCategoryInput,
    ) -> PosMenuCategoryGql:
        ctx = get_auth_context(info)
        require_admin_role(ctx)
        async with AsyncSessionLocal() as db:
            cat = await upsert_pos_category(
                db=db,
                outlet_id=int(ctx.outlet_id),
                name=input.name,
                icon=input.icon,
                display_order=input.display_order,
                is_active=input.is_active,
                category_id=input.id,
            )
            return _to_cat_gql(cat)

    @strawberry.mutation
    async def delete_pos_category(self, info: Info, category_id: int) -> bool:
        ctx = get_auth_context(info)
        require_admin_role(ctx)
        async with AsyncSessionLocal() as db:
            return await delete_pos_category(db, int(ctx.outlet_id), int(category_id))

    @strawberry.mutation
    async def upsert_pos_menu_item(
        self,
        info: Info,
        input: PosMenuItemInput,
    ) -> PosMenuItemGql:
        ctx = get_auth_context(info)
        require_admin_role(ctx)
        async with AsyncSessionLocal() as db:
            item = await upsert_pos_menu_item(
                db=db,
                outlet_id=int(ctx.outlet_id),
                category_id=int(input.category_id),
                name=input.name,
                price=float(input.price),
                description=input.description,
                tax_rate=float(input.tax_rate),
                item_type=input.item_type,
                station=input.station,
                prep_time_minutes=int(input.prep_time_minutes),
                is_available=bool(input.is_available),
                image_url=input.image_url,
                display_order=input.display_order,
                item_id=input.id,
            )
            return _to_item_gql(item)

    @strawberry.mutation
    async def toggle_pos_menu_item_availability(
        self,
        info: Info,
        item_id: int,
        is_available: bool,
    ) -> PosMenuItemGql:
        ctx = get_auth_context(info)
        require_admin_role(ctx)
        async with AsyncSessionLocal() as db:
            item = await toggle_pos_menu_item_availability(
                db=db,
                outlet_id=int(ctx.outlet_id),
                item_id=int(item_id),
                is_available=bool(is_available),
            )
            return _to_item_gql(item)

    @strawberry.mutation
    async def delete_pos_menu_item(self, info: Info, item_id: int) -> bool:
        ctx = get_auth_context(info)
        require_admin_role(ctx)
        async with AsyncSessionLocal() as db:
            return await delete_pos_menu_item(db, int(ctx.outlet_id), int(item_id))

    @strawberry.mutation
    async def upsert_pos_floor(self, info: Info, input: PosFloorInput) -> PosFloorGql:
        ctx = get_auth_context(info)
        require_admin_role(ctx)
        async with AsyncSessionLocal() as db:
            floor = await upsert_pos_floor(
                db=db,
                outlet_id=int(ctx.outlet_id),
                name=input.name,
                description=input.description,
                display_order=input.display_order,
                is_active=input.is_active,
                floor_id=input.id,
            )
            return _to_floor_gql(floor)

    @strawberry.mutation
    async def delete_pos_floor(self, info: Info, floor_id: int) -> bool:
        ctx = get_auth_context(info)
        require_admin_role(ctx)
        async with AsyncSessionLocal() as db:
            return await delete_pos_floor(db, int(ctx.outlet_id), int(floor_id))

    @strawberry.mutation
    async def upsert_pos_table(self, info: Info, input: PosTableInput) -> PosTableGql:
        ctx = get_auth_context(info)
        require_admin_role(ctx)
        async with AsyncSessionLocal() as db:
            tbl = await upsert_pos_table(
                db=db,
                outlet_id=int(ctx.outlet_id),
                floor_id=int(input.floor_id),
                table_number=input.table_number,
                capacity=int(input.capacity),
                display_order=input.display_order,
                table_id=input.id,
            )
            return _to_table_gql(tbl)

    @strawberry.mutation
    async def update_pos_table_status(
        self,
        info: Info,
        table_id: int,
        status: str,
        seated_guests: Optional[int] = None,
    ) -> PosTableGql:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as db:
            tbl = await update_pos_table_status(
                db=db,
                outlet_id=int(ctx.outlet_id),
                table_id=int(table_id),
                status=status,
                seated_guests=seated_guests,
            )
            return _to_table_gql(tbl)

    @strawberry.mutation
    async def delete_pos_table(self, info: Info, table_id: int) -> bool:
        ctx = get_auth_context(info)
        require_admin_role(ctx)
        async with AsyncSessionLocal() as db:
            return await delete_pos_table(db, int(ctx.outlet_id), int(table_id))

    @strawberry.mutation
    async def fire_pos_order(self, info: Info, input: FirePosOrderInput) -> PosOrderGql:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as db:
            order = await fire_pos_order(
                db=db,
                outlet_id=int(ctx.outlet_id),
                channel=input.channel,
                items=[
                    {"menu_item_id": it.menu_item_id, "quantity": it.quantity, "notes": it.notes} for it in input.items
                ],
                table_id=input.table_id,
                reservation_id=input.reservation_id,
                room_number=input.room_number,
                guest_name=input.guest_name,
                guest_phone=input.guest_phone,
                seated_guests=input.seated_guests,
                notes=input.notes,
                server_user_id=int(ctx.user_id),
                server_name=ctx.name or ctx.email or "POS Staff",
            )
            return _to_order_gql(order)

    @strawberry.mutation
    async def update_pos_kot_status(self, info: Info, kot_id: int, status: str) -> PosKotTicketGql:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as db:
            kot = await update_pos_kot_status(db, int(ctx.outlet_id), int(kot_id), status)
            return _to_kot_gql(kot)

    @strawberry.mutation
    async def settle_pos_order(self, info: Info, input: SettlePosOrderInput) -> PosOrderGql:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as db:
            order = await settle_pos_order(
                db=db,
                outlet_id=int(ctx.outlet_id),
                order_id=int(input.order_id),
                payment_method=input.payment_method,
                user_id=int(ctx.user_id),
                reference_number=input.reference_number,
                discount_amount=float(input.discount_amount),
            )
            return _to_order_gql(order)

    @strawberry.mutation
    async def place_guest_qr_order(
        self,
        info: Info,
        token: str,
        items: List[PosOrderLineInput],
        notes: Optional[str] = None,
    ) -> PosOrderGql:
        await public_token_rate_limiter(info.context.request)
        async with AsyncSessionLocal() as db:
            order = await place_guest_qr_order(
                db=db,
                token=token,
                items=[{"menu_item_id": it.menu_item_id, "quantity": it.quantity, "notes": it.notes} for it in items],
                notes=notes,
            )
            return _to_order_gql(order)

    @strawberry.mutation
    async def confirm_guest_qr_order_received(
        self,
        info: Info,
        token: str,
        order_id: int,
    ) -> PosOrderGql:
        await public_token_rate_limiter(info.context.request)
        async with AsyncSessionLocal() as db:
            order = await confirm_guest_qr_order_received(db=db, token=token, order_id=int(order_id))
            return _to_order_gql(order)

    @strawberry.mutation
    async def ensure_guest_order_token(self, info: Info, reservation_id: int) -> str:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as db:
            res = (
                await db.execute(
                    select(Reservation).where(
                        Reservation.id == reservation_id,
                        Reservation.outlet_id == int(ctx.outlet_id),
                    )
                )
            ).scalar_one_or_none()
            if not res:
                raise ValueError("Reservation not found.")
            if res.status != "CHECKED_IN":
                raise ValueError("Room service self-order link is only available for checked-in reservations.")
            tok = await ensure_pos_order_token(db, res)
            await db.commit()
            return tok

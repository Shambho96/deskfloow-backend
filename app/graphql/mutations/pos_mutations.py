from typing import Optional

import strawberry
from strawberry.types import Info

from app.db.session import AsyncSessionLocal
from app.graphql.helpers import get_auth_context
from app.graphql.queries.pos_queries import _to_cat_gql, _to_floor_gql, _to_item_gql, _to_table_gql
from app.graphql.types.pos_types import (
    PosFloorGql,
    PosFloorInput,
    PosMenuCategoryGql,
    PosMenuCategoryInput,
    PosMenuItemGql,
    PosMenuItemInput,
    PosTableGql,
    PosTableInput,
    PresignedImageUploadGql,
)
from app.services.pos_menu_service import (
    delete_pos_category,
    delete_pos_menu_item,
    toggle_pos_menu_item_availability,
    upsert_pos_category,
    upsert_pos_menu_item,
)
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
    ) -> PresignedImageUploadGql:
        ctx = get_auth_context(info)
        res = create_pos_menu_image_upload_url(
            outlet_id=int(ctx.outlet_id),
            filename=filename,
            content_type=content_type,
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
        async with AsyncSessionLocal() as db:
            return await delete_pos_category(db, int(ctx.outlet_id), int(category_id))

    @strawberry.mutation
    async def upsert_pos_menu_item(
        self,
        info: Info,
        input: PosMenuItemInput,
    ) -> PosMenuItemGql:
        ctx = get_auth_context(info)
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
        async with AsyncSessionLocal() as db:
            return await delete_pos_menu_item(db, int(ctx.outlet_id), int(item_id))

    @strawberry.mutation
    async def upsert_pos_floor(self, info: Info, input: PosFloorInput) -> PosFloorGql:
        ctx = get_auth_context(info)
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
        async with AsyncSessionLocal() as db:
            return await delete_pos_floor(db, int(ctx.outlet_id), int(floor_id))

    @strawberry.mutation
    async def upsert_pos_table(self, info: Info, input: PosTableInput) -> PosTableGql:
        ctx = get_auth_context(info)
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
        async with AsyncSessionLocal() as db:
            return await delete_pos_table(db, int(ctx.outlet_id), int(table_id))

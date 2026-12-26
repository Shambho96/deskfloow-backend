from decimal import Decimal
from typing import Any, Dict, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pos import PosMenuCategory, PosMenuItem
from app.services.s3_service import delete_s3_object_by_url

VALID_ITEM_TYPES = {"VEG", "NON_VEG", "EGG", "BEVERAGE", "ALCOHOL"}
VALID_STATIONS = {"KITCHEN", "BAR", "BAKERY", "PANTRY"}


async def get_pos_menu(
    db: AsyncSession,
    outlet_id: int,
    include_inactive: bool = False,
) -> Dict[str, Any]:
    cat_stmt = select(PosMenuCategory).where(PosMenuCategory.outlet_id == outlet_id)
    item_stmt = select(PosMenuItem).where(PosMenuItem.outlet_id == outlet_id)
    if not include_inactive:
        cat_stmt = cat_stmt.where(PosMenuCategory.is_active)
        item_stmt = item_stmt.where(PosMenuItem.is_active)

    categories = (
        (await db.execute(cat_stmt.order_by(PosMenuCategory.display_order, PosMenuCategory.id))).scalars().all()
    )
    items = (await db.execute(item_stmt.order_by(PosMenuItem.display_order, PosMenuItem.id))).scalars().all()
    cat_name_map = {int(c.id): c.name for c in categories}
    return {
        "categories": list(categories),
        "items": list(items),
        "category_names": cat_name_map,
    }


async def upsert_pos_category(
    db: AsyncSession,
    outlet_id: int,
    name: str,
    icon: str = "utensils",
    display_order: Optional[int] = None,
    is_active: bool = True,
    category_id: Optional[int] = None,
) -> PosMenuCategory:
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("Category name is required.")

    if category_id is not None:
        cat = (
            await db.execute(
                select(PosMenuCategory).where(
                    PosMenuCategory.id == category_id,
                    PosMenuCategory.outlet_id == outlet_id,
                )
            )
        ).scalar_one_or_none()
        if not cat:
            raise ValueError("Category not found for this outlet.")
        cat.name = clean_name
        cat.icon = (icon or "utensils").strip()[:32]
        if display_order is not None:
            cat.display_order = max(1, int(display_order))
        cat.is_active = bool(is_active)
    else:
        if display_order is None:
            max_order = (
                await db.execute(
                    select(func.coalesce(func.max(PosMenuCategory.display_order), 0)).where(
                        PosMenuCategory.outlet_id == outlet_id
                    )
                )
            ).scalar_one()
            display_order = int(max_order or 0) + 1
        cat = PosMenuCategory(
            outlet_id=outlet_id,
            name=clean_name,
            icon=(icon or "utensils").strip()[:32],
            display_order=max(1, int(display_order)),
            is_active=bool(is_active),
        )
        db.add(cat)

    await db.commit()
    await db.refresh(cat)
    return cat


async def delete_pos_category(
    db: AsyncSession,
    outlet_id: int,
    category_id: int,
) -> bool:
    cat = (
        await db.execute(
            select(PosMenuCategory).where(
                PosMenuCategory.id == category_id,
                PosMenuCategory.outlet_id == outlet_id,
            )
        )
    ).scalar_one_or_none()
    if not cat:
        raise ValueError("Category not found for this outlet.")

    cat.is_active = False
    items = (
        (
            await db.execute(
                select(PosMenuItem).where(
                    PosMenuItem.outlet_id == outlet_id,
                    PosMenuItem.category_id == category_id,
                    PosMenuItem.is_active,
                )
            )
        )
        .scalars()
        .all()
    )
    for item in items:
        item.is_active = False

    await db.commit()
    return True


async def upsert_pos_menu_item(
    db: AsyncSession,
    outlet_id: int,
    category_id: int,
    name: str,
    price: float,
    description: str = "",
    tax_rate: float = 5.0,
    item_type: str = "VEG",
    station: str = "KITCHEN",
    prep_time_minutes: int = 15,
    is_available: bool = True,
    image_url: Optional[str] = None,
    display_order: Optional[int] = None,
    item_id: Optional[int] = None,
) -> PosMenuItem:
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("Menu item name is required.")
    if price < 0:
        raise ValueError("Price cannot be negative.")
    if tax_rate < 0 or tax_rate > 100:
        raise ValueError("Tax rate must be between 0 and 100.")

    norm_type = (item_type or "VEG").strip().upper()
    if norm_type not in VALID_ITEM_TYPES:
        raise ValueError(f"Invalid item type: {norm_type}")

    norm_station = (station or "KITCHEN").strip().upper()
    if norm_station not in VALID_STATIONS:
        raise ValueError(f"Invalid station: {norm_station}")

    cat = (
        await db.execute(
            select(PosMenuCategory).where(
                PosMenuCategory.id == category_id,
                PosMenuCategory.outlet_id == outlet_id,
                PosMenuCategory.is_active,
            )
        )
    ).scalar_one_or_none()
    if not cat:
        raise ValueError("Selected category not found for this outlet.")

    clean_image_url = image_url.strip() if isinstance(image_url, str) and image_url.strip() else None

    if item_id is not None:
        item = (
            await db.execute(
                select(PosMenuItem).where(
                    PosMenuItem.id == item_id,
                    PosMenuItem.outlet_id == outlet_id,
                )
            )
        ).scalar_one_or_none()
        if not item:
            raise ValueError("Menu item not found for this outlet.")

        old_image = item.image_url
        item.category_id = int(category_id)
        item.name = clean_name
        item.description = (description or "").strip()
        item.price = Decimal(str(round(price, 2)))
        item.tax_rate = Decimal(str(round(tax_rate, 2)))
        item.item_type = norm_type
        item.station = norm_station
        item.prep_time_minutes = max(1, int(prep_time_minutes))
        item.is_available = bool(is_available)
        item.image_url = clean_image_url
        item.is_active = True
        if display_order is not None:
            item.display_order = max(1, int(display_order))
        await db.commit()
        await db.refresh(item)
        if old_image and old_image != clean_image_url:
            delete_s3_object_by_url(old_image, outlet_id=outlet_id)
        return item

    if display_order is None:
        max_order = (
            await db.execute(
                select(func.coalesce(func.max(PosMenuItem.display_order), 0)).where(
                    PosMenuItem.outlet_id == outlet_id,
                    PosMenuItem.category_id == category_id,
                )
            )
        ).scalar_one()
        display_order = int(max_order or 0) + 1

    item = PosMenuItem(
        outlet_id=outlet_id,
        category_id=int(category_id),
        name=clean_name,
        description=(description or "").strip(),
        price=Decimal(str(round(price, 2))),
        tax_rate=Decimal(str(round(tax_rate, 2))),
        item_type=norm_type,
        station=norm_station,
        prep_time_minutes=max(1, int(prep_time_minutes)),
        is_available=bool(is_available),
        image_url=clean_image_url,
        display_order=max(1, int(display_order)),
        is_active=True,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item


async def toggle_pos_menu_item_availability(
    db: AsyncSession,
    outlet_id: int,
    item_id: int,
    is_available: bool,
) -> PosMenuItem:
    item = (
        await db.execute(
            select(PosMenuItem).where(
                PosMenuItem.id == item_id,
                PosMenuItem.outlet_id == outlet_id,
                PosMenuItem.is_active,
            )
        )
    ).scalar_one_or_none()
    if not item:
        raise ValueError("Menu item not found for this outlet.")

    item.is_available = bool(is_available)
    await db.commit()
    await db.refresh(item)
    return item


async def delete_pos_menu_item(
    db: AsyncSession,
    outlet_id: int,
    item_id: int,
) -> bool:
    item = (
        await db.execute(
            select(PosMenuItem).where(
                PosMenuItem.id == item_id,
                PosMenuItem.outlet_id == outlet_id,
            )
        )
    ).scalar_one_or_none()
    if not item:
        raise ValueError("Menu item not found for this outlet.")

    old_image = item.image_url
    item.is_active = False
    await db.commit()
    if old_image:
        delete_s3_object_by_url(old_image, outlet_id=outlet_id)
    return True

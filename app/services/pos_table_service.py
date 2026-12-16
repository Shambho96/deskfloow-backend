from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pos import PosFloor, PosTable

VALID_TABLE_STATUSES = {"VACANT", "OCCUPIED", "BILLING", "CLEANING"}


async def get_pos_floor_plan(
    db: AsyncSession,
    outlet_id: int,
    include_inactive: bool = False,
) -> Dict[str, Any]:
    floor_stmt = select(PosFloor).where(PosFloor.outlet_id == outlet_id)
    table_stmt = select(PosTable).where(PosTable.outlet_id == outlet_id)
    if not include_inactive:
        floor_stmt = floor_stmt.where(PosFloor.is_active)
        table_stmt = table_stmt.where(PosTable.is_active)

    floors = (await db.execute(floor_stmt.order_by(PosFloor.display_order, PosFloor.id))).scalars().all()
    tables = (await db.execute(table_stmt.order_by(PosTable.display_order, PosTable.id))).scalars().all()
    floor_name_map = {int(f.id): f.name for f in floors}
    return {
        "floors": list(floors),
        "tables": list(tables),
        "floor_names": floor_name_map,
    }


async def upsert_pos_floor(
    db: AsyncSession,
    outlet_id: int,
    name: str,
    description: str = "",
    display_order: Optional[int] = None,
    is_active: bool = True,
    floor_id: Optional[int] = None,
) -> PosFloor:
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("Floor / section name is required.")

    dup_stmt = select(PosFloor).where(
        PosFloor.outlet_id == outlet_id,
        func.lower(PosFloor.name) == clean_name.lower(),
        PosFloor.is_active,
    )
    if floor_id is not None:
        dup_stmt = dup_stmt.where(PosFloor.id != floor_id)
    if (await db.execute(dup_stmt)).scalar_one_or_none() is not None:
        raise ValueError(f"Floor '{clean_name}' already exists for this outlet.")

    if floor_id is not None:
        floor = (
            await db.execute(
                select(PosFloor).where(
                    PosFloor.id == floor_id,
                    PosFloor.outlet_id == outlet_id,
                )
            )
        ).scalar_one_or_none()
        if not floor:
            raise ValueError("Floor not found for this outlet.")
        floor.name = clean_name
        floor.description = (description or "").strip()
        if display_order is not None:
            floor.display_order = max(1, int(display_order))
        floor.is_active = bool(is_active)
    else:
        if display_order is None:
            max_order = (
                await db.execute(
                    select(func.coalesce(func.max(PosFloor.display_order), 0)).where(PosFloor.outlet_id == outlet_id)
                )
            ).scalar_one()
            display_order = int(max_order or 0) + 1
        floor = PosFloor(
            outlet_id=outlet_id,
            name=clean_name,
            description=(description or "").strip(),
            display_order=max(1, int(display_order)),
            is_active=bool(is_active),
        )
        db.add(floor)

    await db.commit()
    await db.refresh(floor)
    return floor


async def delete_pos_floor(
    db: AsyncSession,
    outlet_id: int,
    floor_id: int,
) -> bool:
    floor = (
        await db.execute(
            select(PosFloor).where(
                PosFloor.id == floor_id,
                PosFloor.outlet_id == outlet_id,
            )
        )
    ).scalar_one_or_none()
    if not floor:
        raise ValueError("Floor not found for this outlet.")

    tables = (
        (
            await db.execute(
                select(PosTable).where(
                    PosTable.outlet_id == outlet_id,
                    PosTable.floor_id == floor_id,
                    PosTable.is_active,
                )
            )
        )
        .scalars()
        .all()
    )
    busy = [t.table_number for t in tables if t.status in ("OCCUPIED", "BILLING")]
    if busy:
        raise ValueError(f"Cannot delete floor while tables {', '.join(busy)} are occupied or billing.")

    floor.is_active = False
    for tbl in tables:
        tbl.is_active = False

    await db.commit()
    return True


async def upsert_pos_table(
    db: AsyncSession,
    outlet_id: int,
    floor_id: int,
    table_number: str,
    capacity: int = 4,
    display_order: Optional[int] = None,
    table_id: Optional[int] = None,
) -> PosTable:
    clean_num = (table_number or "").strip()
    if not clean_num:
        raise ValueError("Table number / label is required.")
    if capacity < 1 or capacity > 50:
        raise ValueError("Table capacity must be between 1 and 50.")

    floor = (
        await db.execute(
            select(PosFloor).where(
                PosFloor.id == floor_id,
                PosFloor.outlet_id == outlet_id,
                PosFloor.is_active,
            )
        )
    ).scalar_one_or_none()
    if not floor:
        raise ValueError("Selected floor / section not found for this outlet.")

    dup_stmt = select(PosTable).where(
        PosTable.outlet_id == outlet_id,
        func.lower(PosTable.table_number) == clean_num.lower(),
        PosTable.is_active,
    )
    if table_id is not None:
        dup_stmt = dup_stmt.where(PosTable.id != table_id)
    if (await db.execute(dup_stmt)).scalar_one_or_none() is not None:
        raise ValueError(f"Table '{clean_num}' already exists for this outlet.")

    if table_id is not None:
        tbl = (
            await db.execute(
                select(PosTable).where(
                    PosTable.id == table_id,
                    PosTable.outlet_id == outlet_id,
                )
            )
        ).scalar_one_or_none()
        if not tbl:
            raise ValueError("Table not found for this outlet.")
        tbl.floor_id = int(floor_id)
        tbl.table_number = clean_num
        tbl.capacity = int(capacity)
        tbl.is_active = True
        if display_order is not None:
            tbl.display_order = max(1, int(display_order))
    else:
        if display_order is None:
            max_order = (
                await db.execute(
                    select(func.coalesce(func.max(PosTable.display_order), 0)).where(
                        PosTable.outlet_id == outlet_id,
                        PosTable.floor_id == floor_id,
                    )
                )
            ).scalar_one()
            display_order = int(max_order or 0) + 1
        tbl = PosTable(
            outlet_id=outlet_id,
            floor_id=int(floor_id),
            table_number=clean_num,
            capacity=int(capacity),
            status="VACANT",
            active_total=Decimal("0.00"),
            display_order=max(1, int(display_order)),
            is_active=True,
        )
        db.add(tbl)

    await db.commit()
    await db.refresh(tbl)
    return tbl


async def update_pos_table_status(
    db: AsyncSession,
    outlet_id: int,
    table_id: int,
    status: str,
    seated_guests: Optional[int] = None,
) -> PosTable:
    norm_status = (status or "").strip().upper()
    if norm_status not in VALID_TABLE_STATUSES:
        raise ValueError(f"Invalid table status: {norm_status}")

    tbl = (
        await db.execute(
            select(PosTable).where(
                PosTable.id == table_id,
                PosTable.outlet_id == outlet_id,
                PosTable.is_active,
            )
        )
    ).scalar_one_or_none()
    if not tbl:
        raise ValueError("Table not found for this outlet.")

    tbl.status = norm_status
    if norm_status == "VACANT":
        tbl.current_order_id = None
        tbl.current_order_number = None
        tbl.seated_guests = None
        tbl.time_seated = None
        tbl.active_total = Decimal("0.00")
    elif norm_status == "OCCUPIED":
        if tbl.time_seated is None:
            tbl.time_seated = datetime.now(timezone.utc)
        if seated_guests is not None:
            tbl.seated_guests = max(1, int(seated_guests))

    await db.commit()
    await db.refresh(tbl)
    return tbl


async def delete_pos_table(
    db: AsyncSession,
    outlet_id: int,
    table_id: int,
) -> bool:
    tbl = (
        await db.execute(
            select(PosTable).where(
                PosTable.id == table_id,
                PosTable.outlet_id == outlet_id,
            )
        )
    ).scalar_one_or_none()
    if not tbl:
        raise ValueError("Table not found for this outlet.")
    if tbl.status in ("OCCUPIED", "BILLING"):
        raise ValueError(f"Cannot delete table '{tbl.table_number}' while {tbl.status}.")

    tbl.is_active = False
    await db.commit()
    return True

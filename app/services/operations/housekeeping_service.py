from datetime import datetime
from typing import Optional
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.housekeeping import HousekeepingTask
from app.models.room import Room


async def update_housekeeping_task(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    task_id: int,
    new_status: str,
    user_id: Optional[int],
) -> HousekeepingTask:
    """Updates cleaning task status. When marked COMPLETED/INSPECTED, releases room to AVAILABLE."""
    stmt = (
        select(HousekeepingTask)
        .options(selectinload(HousekeepingTask.room))
        .where(HousekeepingTask.id == task_id)
        .with_for_update()
    )
    task = (await session.execute(stmt)).scalars().first()
    if not task or task.client_id != client_id or task.outlet_id != outlet_id:
        raise ValueError("Task not found.")

    task.status = new_status
    if new_status == "IN_PROGRESS":
        task.started_at = datetime.utcnow()
    elif new_status in ["COMPLETED", "INSPECTED"]:
        task.completed_at = datetime.utcnow()
        if new_status == "INSPECTED":
            task.inspected_by_user_id = user_id
        # Lock room row before releasing CLEANING -> AVAILABLE so concurrent check-in is never overwritten
        if task.room_id:
            room_stmt = select(Room).where(Room.id == task.room_id).with_for_update()
            room = (await session.execute(room_stmt)).scalars().first()
            if room and room.status == "CLEANING":
                room.status = "AVAILABLE"

    await session.commit()
    return task

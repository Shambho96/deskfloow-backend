from datetime import datetime
from typing import Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.housekeeping import HousekeepingTask


async def update_housekeeping_task(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    task_id: int,
    new_status: str,
    user_id: Optional[int],
) -> HousekeepingTask:
    """Updates cleaning task status. When marked COMPLETED/INSPECTED, releases room to AVAILABLE."""
    task = await session.get(HousekeepingTask, task_id, options=[selectinload(HousekeepingTask.room)])
    if not task or task.client_id != client_id or task.outlet_id != outlet_id:
        raise ValueError("Task not found.")

    task.status = new_status
    if new_status == "IN_PROGRESS":
        task.started_at = datetime.utcnow()
    elif new_status in ["COMPLETED", "INSPECTED"]:
        task.completed_at = datetime.utcnow()
        if new_status == "INSPECTED":
            task.inspected_by_user_id = user_id
        # Release room back to AVAILABLE (Clean)
        if task.room and task.room.status == "CLEANING":
            task.room.status = "AVAILABLE"

    await session.commit()
    return task

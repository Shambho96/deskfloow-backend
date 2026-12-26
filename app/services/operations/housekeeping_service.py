from typing import Optional
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.audit_log import OperationalAuditLog
from app.models.housekeeping import HousekeepingTask, MaintenanceTicket
from app.models.reservation import Reservation
from app.models.room import Room
from app.services.operations.common import BookingError, ROOM_BLOCKED_STATUSES, utc_now

VALID_TASK_STATUSES = ("PENDING", "IN_PROGRESS", "COMPLETED", "INSPECTED")


async def _room_has_checked_in_guest(session: AsyncSession, outlet_id: int, room_id: int) -> bool:
    row = (
        await session.execute(
            select(Reservation.id)
            .where(
                Reservation.outlet_id == outlet_id,
                Reservation.room_id == room_id,
                Reservation.status == "CHECKED_IN",
            )
            .limit(1)
        )
    ).first()
    return row is not None


async def mark_room_for_cleaning(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    room_id: int,
    user_id: Optional[int],
    reason: Optional[str] = None,
    task_type: str = "DEPARTURE_CLEAN",
) -> HousekeepingTask:
    """Reverts a vacant/ready room back to CLEANING status and dispatches a housekeeping task.
    Strictly blocked while a guest is still CHECKED_IN or if the room is under maintenance."""
    room = (
        (
            await session.execute(
                select(Room)
                .where(
                    Room.id == room_id, Room.client_id == client_id, Room.outlet_id == outlet_id, Room.is_active == True
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .first()
    )
    if not room:
        raise BookingError("Room not found or inactive.", "ROOM_NOT_FOUND")
    if room.status in ROOM_BLOCKED_STATUSES:
        raise BookingError(
            f"Room #{room.room_number} is currently under maintenance ({room.status}).", "ROOM_MAINTENANCE"
        )
    t_type = (task_type or "DEPARTURE_CLEAN").upper()
    is_stayover = t_type in ("STAYOVER_CLEAN", "TURNDOWN", "DND")
    if not is_stayover and (room.status == "OCCUPIED" or await _room_has_checked_in_guest(session, outlet_id, room.id)):
        raise BookingError(
            f"Room #{room.room_number} has a checked-in guest. Check out the guest first before sending the room for cleaning.",
            "ROOM_OCCUPIED",
        )

    prev_status = room.status
    if not is_stayover:
        room.status = "CLEANING"
    clean_reason = (reason or "").strip() or (
        "Daily stay-over cleaning" if is_stayover else "Reverted to cleaning process from Room Board"
    )

    existing = (
        (
            await session.execute(
                select(HousekeepingTask)
                .where(
                    HousekeepingTask.client_id == client_id,
                    HousekeepingTask.outlet_id == outlet_id,
                    HousekeepingTask.room_id == room.id,
                    HousekeepingTask.status.in_(["PENDING", "IN_PROGRESS"]),
                )
                .order_by(HousekeepingTask.id.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )

    if existing:
        if reason and reason.strip():
            existing.notes = clean_reason
        task = existing
    else:
        task = HousekeepingTask(
            client_id=client_id,
            outlet_id=outlet_id,
            room_id=room.id,
            task_type=t_type,
            priority="HIGH",
            status="PENDING",
            room_status_before="DIRTY",
            room_status_after="CLEAN",
            notes=clean_reason,
        )
        session.add(task)

    session.add(
        OperationalAuditLog(
            client_id=client_id,
            outlet_id=outlet_id,
            action="MARK_ROOM_CLEANING",
            entity_type="ROOM",
            entity_id=room.id,
            old_state={"status": prev_status},
            new_state={"status": "CLEANING", "room_number": room.room_number},
            notes=clean_reason,
            performed_by_user_id=user_id,
        )
    )
    task.room = room
    await session.commit()
    return task


async def update_housekeeping_task(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    task_id: int,
    new_status: str,
    user_id: Optional[int],
    notes: Optional[str] = None,
) -> HousekeepingTask:
    """Updates cleaning task status (and notes). COMPLETED/INSPECTED releases a CLEANING room to AVAILABLE."""
    status = (new_status or "").upper()
    if status not in VALID_TASK_STATUSES:
        raise BookingError(f"Invalid housekeeping status {new_status}.", "INVALID_STATUS")
    stmt = (
        select(HousekeepingTask)
        .options(selectinload(HousekeepingTask.room))
        .where(HousekeepingTask.id == task_id)
        .with_for_update()
    )
    task = (await session.execute(stmt)).scalars().first()
    if not task or task.client_id != client_id or task.outlet_id != outlet_id:
        raise BookingError("Task not found.", "TASK_NOT_FOUND")

    if task.room_id and task.task_type not in ("STAYOVER_CLEAN", "TURNDOWN", "DND"):
        if await _room_has_checked_in_guest(session, outlet_id, task.room_id):
            raise BookingError(
                "Guest is still checked in. Room cannot be cleaned until the guest checks out.",
                "ROOM_OCCUPIED",
            )

    task.status = status
    if notes is not None:
        task.notes = notes.strip() or task.notes
    if status == "IN_PROGRESS":
        task.started_at = utc_now()
    elif status in ("COMPLETED", "INSPECTED"):
        task.completed_at = utc_now()
        if status == "INSPECTED":
            task.inspected_by_user_id = user_id
        if task.room_id:
            other_active_task = (
                await session.execute(
                    select(HousekeepingTask.id)
                    .where(
                        HousekeepingTask.client_id == client_id,
                        HousekeepingTask.outlet_id == outlet_id,
                        HousekeepingTask.room_id == task.room_id,
                        HousekeepingTask.id != task.id,
                        HousekeepingTask.status.in_(["PENDING", "IN_PROGRESS"]),
                    )
                    .limit(1)
                )
            ).first()
            if not other_active_task:
                room = (
                    (
                        await session.execute(
                            select(Room)
                            .where(Room.id == task.room_id)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    )
                    .scalars()
                    .first()
                )
                if room and room.status == "CLEANING" and task.task_type not in ("STAYOVER_CLEAN", "TURNDOWN", "DND"):
                    active_ooo = (
                        await session.execute(
                            select(MaintenanceTicket.id)
                            .where(
                                MaintenanceTicket.client_id == client_id,
                                MaintenanceTicket.outlet_id == outlet_id,
                                MaintenanceTicket.room_id == task.room_id,
                                MaintenanceTicket.is_room_ooo.is_(True),
                                MaintenanceTicket.status.notin_(["RESOLVED", "CANCELLED"]),
                            )
                            .limit(1)
                        )
                    ).first()
                    if active_ooo:
                        room.status = "MAINTENANCE"
                    else:
                        room.status = "AVAILABLE"

    await session.commit()
    return task

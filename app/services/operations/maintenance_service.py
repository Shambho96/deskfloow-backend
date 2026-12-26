"""Maintenance Ticket CRUD & Date-Range OOO Room Blocking Service."""

from datetime import date
from typing import List, Optional

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.housekeeping import MaintenanceTicket
from app.models.reservation import Reservation
from app.models.room import Room
from app.services.operations.common import (
    ACTIVE_STAY_STATUSES,
    BookingError,
    business_today,
    utc_now,
)

VALID_SEVERITIES = ("CRITICAL", "MAJOR", "MINOR")
VALID_TICKET_STATUSES = ("OPEN", "IN_PROGRESS", "RESOLVED", "CANCELLED")


async def list_maintenance_tickets(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    status_filter: Optional[str] = None,
    room_id: Optional[int] = None,
) -> List[MaintenanceTicket]:
    stmt = (
        select(MaintenanceTicket)
        .options(selectinload(MaintenanceTicket.room))
        .where(MaintenanceTicket.client_id == client_id, MaintenanceTicket.outlet_id == outlet_id)
    )
    if status_filter and status_filter.upper() != "ALL":
        stmt = stmt.where(MaintenanceTicket.status == status_filter.upper())
    if room_id is not None:
        stmt = stmt.where(MaintenanceTicket.room_id == room_id)
    stmt = stmt.order_by(MaintenanceTicket.id.desc())
    return list((await session.execute(stmt)).scalars().all())


async def create_maintenance_ticket(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    user_id: Optional[int],
    room_id: int,
    issue_title: str,
    description: Optional[str] = None,
    severity: str = "MINOR",
    is_room_ooo: bool = True,
    blocked_from_date: Optional[date] = None,
    blocked_to_date: Optional[date] = None,
) -> MaintenanceTicket:
    title = (issue_title or "").strip()
    if not title:
        raise BookingError("Issue title is required.", "INVALID_INPUT")

    sev = (severity or "MINOR").upper()
    if sev not in VALID_SEVERITIES:
        raise BookingError(f"Invalid severity {severity}.", "INVALID_SEVERITY")

    room = (
        (
            await session.execute(
                select(Room).where(Room.id == room_id, Room.outlet_id == outlet_id, Room.client_id == client_id)
            )
        )
        .scalars()
        .first()
    )
    if not room:
        raise BookingError("Room not found for this outlet.", "ROOM_NOT_FOUND")

    today_d = business_today()
    if is_room_ooo:
        from_d = blocked_from_date or today_d
        to_d = blocked_to_date or from_d
        if to_d < from_d:
            raise BookingError("Blocked end date cannot be before start date.", "INVALID_DATES")

        # Check overlapping active reservations (including same-day hourly stays)
        conflict = (
            await session.execute(
                select(Reservation.reservation_code)
                .where(
                    Reservation.outlet_id == outlet_id,
                    Reservation.room_id == room_id,
                    Reservation.status.in_(ACTIVE_STAY_STATUSES),
                    Reservation.check_in_date <= to_d,
                    or_(
                        Reservation.check_out_date > from_d,
                        and_(
                            Reservation.check_in_date == Reservation.check_out_date,
                            Reservation.check_in_date >= from_d,
                        ),
                    ),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if conflict:
            raise BookingError(
                f"Cannot block Room #{room.room_number} ({from_d} to {to_d}): overlaps active booking {conflict}.",
                "MAINTENANCE_CONFLICT",
            )
    else:
        from_d = blocked_from_date
        to_d = blocked_to_date

    ticket = MaintenanceTicket(
        client_id=client_id,
        outlet_id=outlet_id,
        room_id=room_id,
        issue_title=title[:200],
        description=(description or "").strip() or None,
        severity=sev,
        status="OPEN",
        is_room_ooo=bool(is_room_ooo),
        blocked_from_date=from_d,
        blocked_to_date=to_d,
        reported_by_user_id=user_id,
    )
    session.add(ticket)

    if is_room_ooo and from_d is not None and to_d is not None and from_d <= today_d <= to_d:
        if room.status == "AVAILABLE":
            room.status = "MAINTENANCE"

    await session.commit()
    await session.refresh(ticket)
    return (
        await session.execute(
            select(MaintenanceTicket)
            .options(selectinload(MaintenanceTicket.room))
            .where(MaintenanceTicket.id == ticket.id)
        )
    ).scalar_one()


async def resolve_maintenance_ticket(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    ticket_id: int,
    user_id: Optional[int],
    resolution_status: str = "RESOLVED",
) -> MaintenanceTicket:
    st = (resolution_status or "RESOLVED").upper()
    if st not in ("RESOLVED", "CANCELLED", "IN_PROGRESS"):
        raise BookingError(f"Unsupported ticket status {resolution_status}.", "INVALID_STATUS")

    ticket = (
        (
            await session.execute(
                select(MaintenanceTicket)
                .options(selectinload(MaintenanceTicket.room))
                .where(
                    MaintenanceTicket.id == ticket_id,
                    MaintenanceTicket.client_id == client_id,
                    MaintenanceTicket.outlet_id == outlet_id,
                )
            )
        )
        .scalars()
        .first()
    )
    if not ticket:
        raise BookingError("Maintenance ticket not found.", "TICKET_NOT_FOUND")

    ticket.status = st
    if st in ("RESOLVED", "CANCELLED"):
        ticket.resolved_by_user_id = user_id
        ticket.resolved_at = utc_now()

        if ticket.room_id:
            today_d = business_today()
            other_ooo = (
                await session.execute(
                    select(MaintenanceTicket.id)
                    .where(
                        MaintenanceTicket.outlet_id == outlet_id,
                        MaintenanceTicket.room_id == ticket.room_id,
                        MaintenanceTicket.id != ticket.id,
                        MaintenanceTicket.is_room_ooo.is_(True),
                        MaintenanceTicket.status.notin_(["RESOLVED", "CANCELLED"]),
                        MaintenanceTicket.blocked_from_date <= today_d,
                        or_(
                            MaintenanceTicket.blocked_to_date.is_(None),
                            MaintenanceTicket.blocked_to_date >= today_d,
                        ),
                    )
                    .limit(1)
                )
            ).first()
            if not other_ooo and ticket.room and ticket.room.status == "MAINTENANCE":
                ticket.room.status = "AVAILABLE"

    await session.commit()
    return (
        await session.execute(
            select(MaintenanceTicket)
            .options(selectinload(MaintenanceTicket.room))
            .where(MaintenanceTicket.id == ticket.id)
        )
    ).scalar_one()

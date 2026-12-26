import strawberry
from datetime import datetime, date
from typing import Optional, List
from strawberry.types import Info
from sqlalchemy import select, or_, and_
from sqlalchemy.orm import selectinload

from app.db.session import AsyncSessionLocal
from app.graphql.helpers import get_auth_context, parse_iso_date, require_iso_date, booking_errors
from app.models.folio import GuestFolio
from app.models.guest import Guest
from app.models.reservation import Reservation
from app.models.audit_log import OperationalAuditLog
from app.models.user import User
from app.services.operations.common import business_today
from app.services.operations_service import (
    get_operations_board,
    get_operations_kanban,
    get_operations_tape_chart,
    get_housekeeping_board,
    get_reservations_list,
    get_reservations_page,
    get_category_availability,
    get_available_rooms,
    get_room_change_quote,
    refund_due,
)
from app.graphql.types.operations_types import (
    OperationsBoardPayload,
    OperationsBoardRoomType,
    OccupancySummaryType,
    OperationsKanbanPayload,
    OperationsTapeChartPayload,
    HousekeepingBoardPayload,
    HousekeepingTaskType,
    MaintenanceTicketType,
    ReservationGuestType,
    CategoryRateOverrideType,
    NightAuditRecordType,
    NightAuditPreviewType,
    GroupBookingType,
    GuestFolioType,
    FolioLineItemType,
    FolioPaymentType,
    ReservationType,
    GuestType,
    CategoryAvailabilityType,
    ReservationsPagePayload,
    BookingSourceEnum,
    ReservationStatusEnum,
    AvailableRoomType,
    RoomChangeQuoteType,
    ReservationAuditEntryType,
)
from app.graphql.types.room_types import BuildingPayloadType


def map_guest(
    g,
    last_booking_source: Optional[str] = None,
    special_requests: Optional[List[str]] = None,
) -> GuestType:
    reqs = list(special_requests) if special_requests else []
    if not reqs and hasattr(g, "tags") and g.tags:
        if isinstance(g.tags, list):
            reqs = [str(t) for t in g.tags]
    if hasattr(g, "special_preferences") and g.special_preferences and g.special_preferences not in reqs:
        reqs.append(g.special_preferences)

    dob_str = None
    if hasattr(g, "date_of_birth") and g.date_of_birth:
        dob_str = g.date_of_birth.isoformat() if hasattr(g.date_of_birth, "isoformat") else str(g.date_of_birth)

    return GuestType(
        id=int(g.id),
        first_name=g.first_name,
        last_name=g.last_name,
        phone=g.phone,
        email=g.email,
        id_type=g.id_type,
        id_number=g.id_number,
        vip_status=g.vip_status,
        nationality=g.nationality,
        booking_source=last_booking_source,
        special_requests=reqs,
        date_of_birth=dob_str,
        city=getattr(g, "city", None),
        state=getattr(g, "state", None),
        purpose_of_visit=getattr(g, "purpose_of_visit", None),
        is_blacklisted=bool(getattr(g, "is_blacklisted", False)),
        blacklist_reason=getattr(g, "blacklist_reason", None),
    )


_UNSET = object()


def map_reservation(res, room_number_override: object = _UNSET) -> ReservationType:
    paid = float(res.paid_amount)
    total = float(res.grand_total)
    resolved_room_num = (
        room_number_override if room_number_override is not _UNSET else (res.room.room_number if res.room else None)
    )
    return ReservationType(
        id=int(res.id),
        reservation_code=res.reservation_code,
        room_id=int(res.room_id) if res.room_id else None,
        room_number=resolved_room_num,
        category_id=int(res.category_id),
        category_name=res.category.name if res.category else "Standard",
        check_in_date=res.check_in_date.isoformat(),
        check_out_date=res.check_out_date.isoformat(),
        check_in_time=res.check_in_time.strftime("%H:%M") if getattr(res, "check_in_time", None) else "12:00",
        check_out_time=res.check_out_time.strftime("%H:%M") if getattr(res, "check_out_time", None) else "11:00",
        is_hourly_booking=bool(getattr(res, "is_hourly_booking", False)),
        booked_hours=getattr(res, "booked_hours", None),
        actual_check_in_time=res.actual_check_in_time.isoformat() if res.actual_check_in_time else None,
        actual_check_out_time=res.actual_check_out_time.isoformat() if res.actual_check_out_time else None,
        eta=res.eta,
        status=ReservationStatusEnum(res.status),
        booking_source=BookingSourceEnum(res.booking_source),
        purpose_of_visit=getattr(res, "purpose_of_visit", None),
        adults_count=int(res.adults_count),
        children_count=int(res.children_count),
        special_requests=[str(t) for t in (res.special_requests or [])]
        if isinstance(res.special_requests, list)
        else [],
        reservation_notes=getattr(res, "reservation_notes", None),
        rate_per_night=float(res.rate_per_night),
        total_room_charges=float(res.total_room_charges),
        tax_amount=float(res.tax_amount),
        grand_total=total,
        paid_amount=paid,
        balance_due=max(0.0, total - paid),
        guest=map_guest(res.guest),
        is_overstay=res.status == "CHECKED_IN" and res.check_out_date < business_today(),
        cancellation_reason=res.cancellation_reason,
        cancelled_at=res.cancelled_at.isoformat() if getattr(res, "cancelled_at", None) else None,
        cancellation_fee=float(res.cancellation_fee) if getattr(res, "cancellation_fee", None) is not None else None,
        refund_amount=float(res.refund_amount) if getattr(res, "refund_amount", None) is not None else None,
        refund_status=getattr(res, "refund_status", None),
        cancellation_policy_applied=getattr(res, "cancellation_policy_applied", None),
        registration_token=getattr(res, "registration_token", None),
        pos_order_token=getattr(res, "pos_order_token", None),
        registration_completed_at=(
            res.registration_completed_at.isoformat() if getattr(res, "registration_completed_at", None) else None
        ),
        is_profile_complete=bool(
            getattr(res, "registration_completed_at", None)
            or (res.guest and getattr(res.guest, "id_type", None) and getattr(res.guest, "id_number", None))
        ),
        meal_plan_id=int(res.meal_plan_id) if getattr(res, "meal_plan_id", None) else None,
        meal_charges_total=float(getattr(res, "meal_charges_total", 0) or 0),
        is_shared_booking=bool(getattr(res, "is_shared_booking", False)),
        ota_booking_ref=getattr(res, "ota_booking_ref", None),
        ota_commission_pct=(
            float(res.ota_commission_pct) if getattr(res, "ota_commission_pct", None) is not None else None
        ),
        is_prepaid_by_ota=bool(getattr(res, "is_prepaid_by_ota", False)),
        guest_name_snapshot=getattr(res, "guest_name_snapshot", None),
        group_id=int(res.group_id) if getattr(res, "group_id", None) else None,
    )


def map_folio(folio) -> GuestFolioType:
    items = [
        FolioLineItemType(
            id=int(i.id),
            charge_category=i.charge_category,
            description=i.description,
            unit_price=float(i.unit_price),
            quantity=int(i.quantity),
            tax_rate=float(i.tax_rate),
            tax_amount=float(i.tax_amount),
            total_amount=float(i.total_amount),
            posted_at=i.posted_at.isoformat(),
        )
        for i in folio.line_items
    ]
    payments = [
        FolioPaymentType(
            id=int(p.id),
            amount=float(p.amount),
            payment_method=p.payment_method,
            transaction_ref=p.transaction_ref,
            status=p.status,
            receipt_number=p.receipt_number,
            payment_date=p.payment_date.isoformat(),
        )
        for p in sorted(folio.payments, key=lambda x: (x.payment_date, x.id))
    ]
    return GuestFolioType(
        id=int(folio.id),
        folio_number=folio.folio_number,
        reservation_id=int(folio.reservation_id),
        status=folio.status,
        subtotal=float(folio.subtotal),
        tax_total=float(folio.tax_total),
        grand_total=float(folio.grand_total),
        paid_amount=float(folio.paid_amount),
        balance_due=float(folio.balance_due),
        refund_due=float(refund_due(folio)),
        discount_amount=float(folio.discount_amount or 0),
        discount_reason=getattr(folio, "discount_reason", None),
        folio_type=getattr(folio, "folio_type", "PERSONAL") or "PERSONAL",
        company_name=getattr(folio, "company_name", None),
        company_gstin=getattr(folio, "company_gstin", None),
        line_items=items,
        payments=payments,
    )


@strawberry.type
class OperationsQuery:
    @strawberry.field
    @booking_errors
    async def operations_board(
        self,
        info: Info,
        date_str: str,
        building_id: Optional[int] = None,
        floor_id: Optional[int] = None,
        status_filter: Optional[str] = None,
        search: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> OperationsBoardPayload:
        """Fetch daily operations board grouped by building and floor."""
        ctx = get_auth_context(info)
        target_date = require_iso_date(date_str, "date_str")

        async with AsyncSessionLocal() as session:
            raw = await get_operations_board(
                session,
                client_id=ctx.client_id,
                outlet_id=ctx.outlet_id,
                target_date=target_date,
                building_id=building_id,
                floor_id=floor_id,
                status_filter=status_filter,
                search=search,
                limit=limit,
                offset=offset,
            )

            buildings = [
                BuildingPayloadType(
                    id=int(b.id),
                    name=b.name,
                    code=b.code,
                    building_type=b.building_type,
                    display_order=b.display_order,
                    is_active=b.is_active,
                )
                for b in raw["buildings"]
            ]

            rooms = [
                OperationsBoardRoomType(
                    id=int(r["room"].id),
                    room_number=r["room"].room_number,
                    floor_id=int(r["floor_id"]),
                    building_id=int(r["building_id"]) if r["building_id"] else None,
                    category_name=r["category_name"],
                    effective_price=float(r["effective_price"]),
                    computed_status=r["computed_status"],
                    room_status=r["room"].status,
                    active_reservation=map_reservation(
                        r["active_reservation"], room_number_override=r["room"].room_number
                    )
                    if r["active_reservation"]
                    else None,
                    active_reservations=[
                        map_reservation(ar, room_number_override=r["room"].room_number)
                        for ar in r.get("active_reservations", [])
                    ],
                    is_shared_room=bool(getattr(r["room"], "is_shared_room", False)),
                    bed_capacity=int(getattr(r["room"], "bed_capacity", 1) or 1),
                    active_occupancy_count=int(r.get("active_occupancy_count", 0)),
                    floor_number=r["room"].floor.floor_number if r["room"].floor else None,
                    floor_name=r["room"].floor.name if r["room"].floor else None,
                )
                for r in raw["rooms_data"]
            ]

            summary = OccupancySummaryType(**raw["summary"])

            return OperationsBoardPayload(
                date=raw["date"],
                summary=summary,
                buildings=buildings,
                rooms=rooms,
                filtered_total_count=raw.get("filtered_total_count"),
            )

    @strawberry.field
    @booking_errors
    async def operations_kanban(self, info: Info, date_str: str) -> OperationsKanbanPayload:
        """Fetch Kanban daily operational movements."""
        ctx = get_auth_context(info)
        target_date = require_iso_date(date_str, "date_str")

        async with AsyncSessionLocal() as session:
            raw = await get_operations_kanban(session, ctx.client_id, ctx.outlet_id, target_date)
            return OperationsKanbanPayload(
                arrivals=[map_reservation(r) for r in raw["arrivals"]],
                in_house=[map_reservation(r) for r in raw["in_house"]],
                departures=[map_reservation(r) for r in raw["departures"]],
                settled=[map_reservation(r) for r in raw["settled"]],
            )

    @strawberry.field
    async def operations_tape_chart(
        self, info: Info, start_date_str: str, days_count: int = 7
    ) -> OperationsTapeChartPayload:
        """Fetch 7-day multi-room tape chart window."""
        ctx = get_auth_context(info)
        start_date = parse_iso_date(start_date_str, "start_date_str") or datetime.utcnow().date()
        safe_days = max(1, min(60, int(days_count or 7)))

        async with AsyncSessionLocal() as session:
            raw = await get_operations_tape_chart(session, ctx.client_id, ctx.outlet_id, start_date, safe_days)

            rooms = [
                OperationsBoardRoomType(
                    id=int(rm.id),
                    room_number=rm.room_number,
                    floor_id=int(rm.floor_id),
                    floor_number=rm.floor.floor_number if rm.floor else None,
                    floor_name=rm.floor.name if rm.floor else None,
                    building_id=int(rm.floor.building_id) if rm.floor and rm.floor.building_id else None,
                    category_name=rm.category.name if rm.category else "Standard",
                    effective_price=float(rm.custom_price)
                    if rm.custom_price is not None
                    else (float(rm.category.base_price) if rm.category else 0.0),
                    computed_status=rm.status,
                    room_status=rm.status,
                    active_reservation=None,
                )
                for rm in raw["rooms"]
            ]

            room_num_by_id = {int(rm.id): rm.room_number for rm in raw["rooms"]}
            reservations = [
                map_reservation(
                    r,
                    room_number_override=room_num_by_id.get(int(r.room_id)) if r.room_id else None,
                )
                for r in raw["reservations"]
            ]

            return OperationsTapeChartPayload(
                start_date=raw["start_date"],
                days_count=raw["days_count"],
                rooms=rooms,
                reservations=reservations,
            )

    @strawberry.field
    async def housekeeping_board(
        self,
        info: Info,
        floor_id: Optional[int] = None,
        status_filter: Optional[str] = None,
        date_str: Optional[str] = None,
    ) -> HousekeepingBoardPayload:
        """Fetch rooms organized by cleaning & maintenance status with floor, status & date filters."""
        ctx = get_auth_context(info)
        target_date = parse_iso_date(date_str, "date_str") if date_str else None

        async with AsyncSessionLocal() as session:
            raw = await get_housekeeping_board(
                session,
                ctx.client_id,
                ctx.outlet_id,
                floor_id=floor_id,
                status_filter=status_filter,
                target_date=target_date,
            )
            arrival_by_room = raw.get("arrival_by_room") or {}
            tasks = [
                HousekeepingTaskType(
                    id=int(t.id),
                    room_id=int(t.room_id),
                    room_number=t.room.room_number if t.room else "Unknown",
                    task_type=t.task_type,
                    priority=t.priority,
                    status=t.status,
                    notes=t.notes,
                    started_at=t.started_at.isoformat() if t.started_at else None,
                    completed_at=t.completed_at.isoformat() if t.completed_at else None,
                    room_status=t.room.status if t.room else None,
                    has_arrival_today=int(t.room_id) in arrival_by_room,
                    arrival_guest_name=arrival_by_room.get(int(t.room_id)),
                )
                for t in raw["active_tasks"]
            ]

            return HousekeepingBoardPayload(
                dirty_count=raw["dirty_count"],
                clean_count=raw["clean_count"],
                occupied_count=raw["occupied_count"],
                ooo_count=raw["ooo_count"],
                tasks=tasks,
            )

    @strawberry.field
    async def guest_folio(self, info: Info, reservation_id: int) -> Optional[GuestFolioType]:
        """Fetch active guest billing folio with itemized charges and receipts."""
        ctx = get_auth_context(info)

        async with AsyncSessionLocal() as session:
            stmt = (
                select(GuestFolio)
                .where(
                    GuestFolio.client_id == ctx.client_id,
                    GuestFolio.outlet_id == ctx.outlet_id,
                    GuestFolio.reservation_id == reservation_id,
                )
                .options(
                    selectinload(GuestFolio.line_items),
                    selectinload(GuestFolio.payments),
                )
            )
            result = await session.execute(stmt)
            folio = result.scalars().first()

            if not folio:
                return None

            return map_folio(folio)

    @strawberry.field
    async def lookup_guest_by_phone(self, info: Info, phone: str) -> Optional[GuestType]:
        """Look up existing guest profile by phone number within the client."""
        ctx = get_auth_context(info)
        clean_phone = phone.strip()
        if not clean_phone:
            return None

        digits_only = "".join(filter(str.isdigit, clean_phone))

        async with AsyncSessionLocal() as session:
            # 1. Exact match with reservations eagerly loaded
            stmt = (
                select(Guest)
                .where(Guest.client_id == ctx.client_id, Guest.phone == clean_phone)
                .options(selectinload(Guest.reservations))
                .order_by(Guest.id.desc())
            )
            result = await session.execute(stmt)
            guest = result.scalars().first()

            # 2. Suffix match on last 10 digits
            if not guest and len(digits_only) >= 10:
                last_10 = digits_only[-10:]
                stmt2 = (
                    select(Guest)
                    .where(
                        Guest.client_id == ctx.client_id,
                        Guest.phone.like(f"%{last_10}%"),
                    )
                    .options(selectinload(Guest.reservations))
                    .order_by(Guest.id.desc())
                )
                result2 = await session.execute(stmt2)
                guest = result2.scalars().first()

            if not guest:
                return None

            last_booking_source: Optional[str] = None
            special_reqs: List[str] = []
            if hasattr(guest, "tags") and isinstance(guest.tags, list):
                special_reqs.extend([str(t) for t in guest.tags])
            if (
                hasattr(guest, "special_preferences")
                and guest.special_preferences
                and guest.special_preferences not in special_reqs
            ):
                special_reqs.append(guest.special_preferences)

            if guest.reservations:
                # Latest reservation
                sorted_res = sorted(guest.reservations, key=lambda r: r.id, reverse=True)
                latest_res = sorted_res[0]
                last_booking_source = latest_res.booking_source
                if latest_res.special_requests and isinstance(latest_res.special_requests, list):
                    for req in latest_res.special_requests:
                        if req not in special_reqs:
                            special_reqs.append(str(req))

            return map_guest(
                guest,
                last_booking_source=last_booking_source,
                special_requests=special_reqs,
            )

    @strawberry.field
    async def operations_reservations(
        self,
        info: Info,
        date_str: Optional[str] = None,
        status_filter: Optional[str] = None,
        booking_source: Optional[str] = None,
        unassigned_only: bool = False,
        limit: int = 150,
    ) -> List[ReservationType]:
        """Returns property reservations for the PMS Reservation List & Room Allotment view."""
        ctx = get_auth_context(info)
        target_date = parse_iso_date(date_str, "date_str")
        safe_limit = max(1, min(300, int(limit or 150)))
        async with AsyncSessionLocal() as session:
            items = await get_reservations_list(
                session,
                client_id=ctx.client_id,
                outlet_id=ctx.outlet_id,
                target_date=target_date,
                status_filter=status_filter,
                booking_source=booking_source,
                unassigned_only=unassigned_only,
                limit=safe_limit,
            )
            return [map_reservation(r) for r in items]

    @strawberry.field
    @booking_errors
    async def category_availability(
        self,
        info: Info,
        check_in_date: str,
        check_out_date: str,
        check_in_time: Optional[str] = None,
        check_out_time: Optional[str] = None,
    ) -> List[CategoryAvailabilityType]:
        """Returns live category-level available room counts for the given date/time window."""
        ctx = get_auth_context(info)
        c_in = require_iso_date(check_in_date, "check_in_date")
        c_out = require_iso_date(check_out_date, "check_out_date")
        if c_out < c_in:
            raise ValueError("Check-out date cannot be before check-in date.")
        async with AsyncSessionLocal() as session:
            rows = await get_category_availability(
                session,
                client_id=ctx.client_id,
                outlet_id=ctx.outlet_id,
                check_in=c_in,
                check_out=c_out,
                check_in_time=check_in_time,
                check_out_time=check_out_time,
            )
            return [CategoryAvailabilityType(**row) for row in rows]

    @strawberry.field
    async def operations_reservations_page(
        self,
        info: Info,
        date_str: Optional[str] = None,
        status_filter: Optional[str] = None,
        booking_source: Optional[str] = None,
        search: Optional[str] = None,
        page: int = 1,
        page_size: int = 10,
    ) -> ReservationsPagePayload:
        """Returns paginated property reservations plus date-scoped KPI totals."""
        ctx = get_auth_context(info)
        target_date = parse_iso_date(date_str, "date_str")
        async with AsyncSessionLocal() as session:
            data = await get_reservations_page(
                session,
                client_id=ctx.client_id,
                outlet_id=ctx.outlet_id,
                target_date=target_date,
                status_filter=status_filter,
                booking_source=booking_source,
                search=search,
                page=page,
                page_size=page_size,
            )
            return ReservationsPagePayload(
                items=[map_reservation(r) for r in data["items"]],
                total_count=data["total_count"],
                page=data["page"],
                page_size=data["page_size"],
                total_pages=data["total_pages"],
                all_count=data["all_count"],
                unassigned_count=data["unassigned_count"],
                arriving_today_count=data["arriving_today_count"],
                checked_in_count=data["checked_in_count"],
                overstay_count=data["overstay_count"],
            )

    @strawberry.field
    @booking_errors
    async def available_rooms(
        self,
        info: Info,
        check_in_date: str,
        check_out_date: str,
        category_id: Optional[int] = None,
        exclude_reservation_id: Optional[int] = None,
        is_shared_booking: Optional[bool] = False,
        check_in_time: Optional[str] = None,
        check_out_time: Optional[str] = None,
    ) -> List[AvailableRoomType]:
        """Authoritative per-room availability for the complete stay window (date + time + buffer)."""
        ctx = get_auth_context(info)
        c_in = require_iso_date(check_in_date, "check_in_date")
        c_out = require_iso_date(check_out_date, "check_out_date")
        if c_out < c_in:
            raise ValueError("Check-out date cannot be before check-in date.")
        async with AsyncSessionLocal() as session:
            rows = await get_available_rooms(
                session,
                ctx.client_id,
                ctx.outlet_id,
                c_in,
                c_out,
                category_id,
                exclude_reservation_id,
                is_shared_booking=bool(is_shared_booking),
                check_in_time=check_in_time,
                check_out_time=check_out_time,
            )
            return [AvailableRoomType(**r) for r in rows]

    @strawberry.field
    @booking_errors
    async def room_change_quote(self, info: Info, reservation_id: int, new_room_id: int) -> RoomChangeQuoteType:
        """Price impact preview for moving a reservation to another room (category upgrade/downgrade)."""
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            q = await get_room_change_quote(session, ctx.client_id, ctx.outlet_id, reservation_id, new_room_id)
            return RoomChangeQuoteType(
                **{
                    k: (
                        float(v) if k in ("current_rate", "new_rate", "current_total", "new_total", "difference") else v
                    )
                    for k, v in q.items()
                }
            )

    @strawberry.field
    async def reservation_history(self, info: Info, reservation_id: int) -> List[ReservationAuditEntryType]:
        """Chronological audit trail for one reservation (and its folio payments)."""
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            res = await session.get(Reservation, reservation_id)
            if not res or res.client_id != ctx.client_id or res.outlet_id != ctx.outlet_id:
                return []
            folio_ids = (
                (await session.execute(select(GuestFolio.id).where(GuestFolio.reservation_id == reservation_id)))
                .scalars()
                .all()
            )
            stmt = (
                select(OperationalAuditLog, User.name)
                .outerjoin(User, User.id == OperationalAuditLog.performed_by_user_id)
                .where(
                    OperationalAuditLog.outlet_id == ctx.outlet_id,
                    or_(
                        and_(
                            OperationalAuditLog.entity_type == "RESERVATION",
                            OperationalAuditLog.entity_id == reservation_id,
                        ),
                        and_(
                            OperationalAuditLog.entity_type == "FOLIO",
                            OperationalAuditLog.entity_id.in_(folio_ids or [-1]),
                        ),
                    ),
                )
                .order_by(OperationalAuditLog.created_at, OperationalAuditLog.id)
            )
            rows = (await session.execute(stmt)).all()
            return [
                ReservationAuditEntryType(
                    id=int(log.id),
                    action=log.action,
                    notes=log.notes,
                    old_state=log.old_state,
                    new_state=log.new_state,
                    performed_by_user_id=int(log.performed_by_user_id) if log.performed_by_user_id else None,
                    performed_by_name=name,
                    created_at=log.created_at.isoformat() if log.created_at else "",
                )
                for log, name in rows
            ]

    @strawberry.field
    async def maintenance_tickets(
        self,
        info: Info,
        status: Optional[str] = None,
        room_id: Optional[int] = None,
    ) -> List[MaintenanceTicketType]:
        from app.services.operations.maintenance_service import list_maintenance_tickets

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            tickets = await list_maintenance_tickets(session, ctx.client_id, ctx.outlet_id, status, room_id)
            return [
                MaintenanceTicketType(
                    id=int(t.id),
                    room_id=int(t.room_id),
                    room_number=t.room.room_number if t.room else str(t.room_id),
                    issue_title=t.issue_title,
                    description=t.description,
                    severity=t.severity,
                    status=t.status,
                    is_room_ooo=bool(t.is_room_ooo),
                    blocked_from_date=t.blocked_from_date.isoformat() if t.blocked_from_date else None,
                    blocked_to_date=t.blocked_to_date.isoformat() if t.blocked_to_date else None,
                )
                for t in tickets
            ]

    @strawberry.field
    async def waitlist_matches(
        self,
        info: Info,
        category_id: int,
        check_in_date: str,
        check_out_date: str,
    ) -> List[ReservationType]:
        from app.services.operations.pms_extensions_service import find_waitlist_matches

        ctx = get_auth_context(info)
        ci = date.fromisoformat(check_in_date)
        co = date.fromisoformat(check_out_date)
        async with AsyncSessionLocal() as session:
            rows = await find_waitlist_matches(session, ctx.client_id, ctx.outlet_id, category_id, ci, co)
            return [map_reservation(r) for r in rows]

    @strawberry.field
    async def reservation_guests(self, info: Info, reservation_id: int) -> List[ReservationGuestType]:
        from app.services.operations.pms_extensions_service import list_reservation_guests

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            rows = await list_reservation_guests(session, ctx.client_id, ctx.outlet_id, reservation_id)
            return [
                ReservationGuestType(
                    id=int(g.id),
                    reservation_id=int(g.reservation_id),
                    full_name=g.full_name,
                    phone=g.phone,
                    is_primary=bool(g.is_primary),
                    id_type=g.id_type,
                    id_number=g.id_number,
                    nationality=g.nationality,
                    passport_number=g.passport_number,
                    visa_number=g.visa_number,
                )
                for g in rows
            ]

    @strawberry.field
    async def category_rate_overrides(
        self,
        info: Info,
        from_date: str,
        to_date: str,
        category_id: Optional[int] = None,
    ) -> List[CategoryRateOverrideType]:
        from app.services.operations.pms_extensions_service import list_category_rate_overrides

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            rows = await list_category_rate_overrides(
                session,
                ctx.client_id,
                ctx.outlet_id,
                date.fromisoformat(from_date),
                date.fromisoformat(to_date),
                category_id,
            )
            return [
                CategoryRateOverrideType(
                    id=int(r.id),
                    category_id=int(r.category_id),
                    rate_date=r.rate_date.isoformat(),
                    rate=float(r.rate),
                )
                for r in rows
            ]

    @strawberry.field
    async def night_audit_preview(self, info: Info, audit_date: str) -> NightAuditPreviewType:
        from app.services.operations.pms_extensions_service import preview_night_audit

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            data = await preview_night_audit(session, ctx.client_id, ctx.outlet_id, date.fromisoformat(audit_date))
            return NightAuditPreviewType(
                audit_date=data["audit_date"],
                is_closed=data["is_closed"],
                total_rooms=data["total_rooms"],
                occupied_rooms=data["occupied_rooms"],
                occupancy_pct=data["occupancy_pct"],
                room_revenue=data["room_revenue"],
                pos_revenue=data.get("pos_revenue", 0.0),
                tax_revenue=data.get("tax_revenue", 0.0),
                adr=data["adr"],
                revpar=data["revpar"],
                open_pos_count=data["open_pos_count"],
                no_show_candidates=[map_reservation(r) for r in data["no_show_candidates"]],
                overstays=[map_reservation(r) for r in data["overstays"]],
                pending_folio_balances=[map_reservation(r) for r in data.get("pending_folio_balances", [])],
                cash_collected=data.get("cash_collected", 0.0),
                card_collected=data.get("card_collected", 0.0),
                upi_collected=data.get("upi_collected", 0.0),
                bank_transfer_collected=data.get("bank_transfer_collected", 0.0),
                refunds_issued=data.get("refunds_issued", 0.0),
                total_payments=data.get("total_payments", 0.0),
            )

    @strawberry.field
    async def night_audit_history(self, info: Info, limit: int = 30) -> List[NightAuditRecordType]:
        from app.services.operations.pms_extensions_service import list_night_audits

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            rows = await list_night_audits(session, ctx.client_id, ctx.outlet_id, limit)
            return [
                NightAuditRecordType(
                    id=int(a.id),
                    audit_date=a.audit_date.isoformat(),
                    status=a.status,
                    occupied_rooms=int(a.occupied_rooms),
                    total_rooms=int(a.total_rooms),
                    occupancy_pct=float(a.occupancy_pct),
                    room_revenue=float(a.room_revenue),
                    pos_revenue=float(a.pos_revenue or 0),
                    tax_revenue=float(a.tax_revenue or 0),
                    payments_collected=float(a.payments_collected or 0),
                    payment_breakdown=a.payment_breakdown or {},
                    adr=float(a.adr),
                    revpar=float(a.revpar),
                    no_shows_marked=int(a.no_shows_marked),
                    overstays_extended=int(a.overstays_extended),
                    notes=a.notes,
                    completed_at=a.completed_at.isoformat() if a.completed_at else None,
                )
                for a in rows
            ]

    @strawberry.field
    async def group_bookings(self, info: Info) -> List[GroupBookingType]:
        from app.services.operations.pms_extensions_service import list_group_bookings

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            rows = await list_group_bookings(session, ctx.client_id, ctx.outlet_id)
            return [
                GroupBookingType(
                    id=int(r["group"].id),
                    group_code=r["group"].group_code,
                    group_name=r["group"].group_name,
                    status=r["group"].status,
                    notes=r["group"].notes,
                    leader_name=r.get("leader_name"),
                    leader_phone=r.get("leader_phone"),
                    check_in_date=r.get("check_in_date"),
                    check_out_date=r.get("check_out_date"),
                    room_count=r["room_count"],
                    grand_total=r["grand_total"],
                    paid_amount=r["paid_amount"],
                    balance_due=r["balance_due"],
                    reservations=[map_reservation(res) for res in r["reservations"]],
                )
                for r in rows
            ]

    @strawberry.field
    async def check_duplicate_bookings(
        self,
        info: Info,
        phone: str,
        check_in_date: str,
        check_out_date: str,
    ) -> List[ReservationType]:
        from app.services.operations.pms_extensions_service import check_duplicate_bookings as svc_dups

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            rows = await svc_dups(
                session,
                ctx.client_id,
                ctx.outlet_id,
                phone,
                date.fromisoformat(check_in_date),
                date.fromisoformat(check_out_date),
            )
            return [map_reservation(r) for r in rows]

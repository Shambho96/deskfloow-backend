import strawberry
from typing import Optional, List
from strawberry.types import Info

from app.db.session import AsyncSessionLocal
from app.graphql.helpers import get_auth_context, require_iso_date, booking_errors
from app.services.operations_service import (
    create_reservation as svc_create_reservation,
    check_in_guest as svc_check_in_guest,
    check_out_guest as svc_check_out_guest,
    revert_check_out as svc_revert_check_out,
    settle_folio_payment as svc_settle_folio_payment,
    update_housekeeping_task as svc_update_housekeeping_task,
    mark_room_for_cleaning as svc_mark_room_for_cleaning,
    reassign_room as svc_reassign_room,
    update_reservation_tags_notes as svc_update_reservation_tags_notes,
    update_reservation as svc_update_reservation,
    cancel_reservation as svc_cancel_reservation,
    mark_no_show as svc_mark_no_show,
)
from app.services.operations.folio_service import add_folio_charge as svc_add_folio_charge
from app.graphql.types.operations_types import (
    ReservationType,
    FolioLineItemType,
    FolioPaymentType,
    HousekeepingTaskType,
    CreateReservationInput,
    UpdateReservationInput,
    SettlePaymentInput,
    AddFolioChargeInput,
    CancelReservationInput,
    MarkNoShowInput,
)
from app.graphql.queries.operations_queries import map_reservation


def _task_type(task) -> HousekeepingTaskType:
    return HousekeepingTaskType(
        id=int(task.id),
        room_id=int(task.room_id),
        room_number=task.room.room_number if task.room else "Unknown",
        task_type=task.task_type,
        priority=task.priority,
        status=task.status,
        notes=task.notes,
        started_at=task.started_at.isoformat() if task.started_at else None,
        completed_at=task.completed_at.isoformat() if task.completed_at else None,
    )


@strawberry.type
class OperationsMutation:
    @strawberry.mutation
    @booking_errors
    async def create_reservation(self, info: Info, input: CreateReservationInput) -> ReservationType:
        """Creates ONE single-room reservation (optionally with atomic instant check-in)."""
        ctx = get_auth_context(info)
        data = {
            "category_id": input.category_id,
            "room_id": input.room_id,
            "check_in_date": require_iso_date(input.check_in_date, "check_in_date"),
            "check_out_date": require_iso_date(input.check_out_date, "check_out_date"),
            "check_in_time": input.check_in_time,
            "check_out_time": input.check_out_time,
            "guest_first_name": input.guest_first_name,
            "guest_last_name": input.guest_last_name,
            "guest_phone": input.guest_phone,
            "guest_email": input.guest_email,
            "id_type": input.id_type,
            "id_number": input.id_number,
            "special_requests": input.special_requests or [],
            "reservation_notes": input.reservation_notes,
            "booking_source": input.booking_source.value if input.booking_source else "WALKIN",
            "adults_count": input.adults_count if input.adults_count is not None else 1,
            "children_count": input.children_count if input.children_count is not None else 0,
            "rate_per_night": input.rate_per_night,
            "advance_payment": input.advance_payment or 0.0,
            "payment_method": input.payment_method.value if input.payment_method else "CASH",
            "eta": input.eta,
            "idempotency_key": input.idempotency_key,
            "purpose_of_visit": input.purpose_of_visit,
            "date_of_birth": input.date_of_birth,
            "city": input.city,
            "state": input.state,
            "instant_check_in": bool(input.instant_check_in),
            "blacklist_override_reason": input.blacklist_override_reason,
            "meal_plan_id": input.meal_plan_id,
            "is_shared_booking": bool(input.is_shared_booking),
        }
        async with AsyncSessionLocal() as session:
            res = await svc_create_reservation(
                session,
                client_id=ctx.client_id,
                outlet_id=ctx.outlet_id,
                user_id=ctx.user_id,
                data=data,
                actor_role=ctx.role,
            )
            return map_reservation(res)

    @strawberry.mutation
    @booking_errors
    async def check_in_guest(
        self,
        info: Info,
        reservation_id: int,
        room_id: Optional[int] = None,
        blacklist_override_reason: Optional[str] = None,
    ) -> ReservationType:
        """Check-in; a ready room (not CLEANING/MAINTENANCE/OCCUPIED) must be assigned."""
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            res = await svc_check_in_guest(
                session,
                client_id=ctx.client_id,
                outlet_id=ctx.outlet_id,
                reservation_id=reservation_id,
                user_id=ctx.user_id,
                room_id=room_id,
                actor_role=ctx.role,
                blacklist_override_reason=blacklist_override_reason,
            )
            return map_reservation(res)

    @strawberry.mutation
    @booking_errors
    async def check_out_guest(self, info: Info, reservation_id: int) -> ReservationType:
        """Check-out; early departures are charged only for nights stayed. Does not require payment."""
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            res = await svc_check_out_guest(
                session,
                client_id=ctx.client_id,
                outlet_id=ctx.outlet_id,
                reservation_id=reservation_id,
                user_id=ctx.user_id,
            )
            return map_reservation(res)

    @strawberry.mutation
    @booking_errors
    async def revert_check_out(self, info: Info, reservation_id: int, reason: Optional[str] = None) -> ReservationType:
        """Reverts a CHECKED_OUT reservation back to CHECKED_IN (In-House) and restores room to OCCUPIED."""
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            res = await svc_revert_check_out(
                session,
                client_id=ctx.client_id,
                outlet_id=ctx.outlet_id,
                reservation_id=reservation_id,
                user_id=ctx.user_id,
                reason=reason,
            )
            return map_reservation(res)

    @strawberry.mutation
    @booking_errors
    async def settle_folio_payment(self, info: Info, input: SettlePaymentInput) -> FolioPaymentType:
        """Records a manually collected payment (method + amount). Never checks the guest out."""
        ctx = get_auth_context(info)
        data = {
            "folio_id": input.folio_id,
            "amount": input.amount,
            "payment_method": input.payment_method.value,
            "idempotency_key": input.idempotency_key,
        }
        async with AsyncSessionLocal() as session:
            p = await svc_settle_folio_payment(
                session, client_id=ctx.client_id, outlet_id=ctx.outlet_id, user_id=ctx.user_id, data=data
            )
            return FolioPaymentType(
                id=int(p.id),
                amount=float(p.amount),
                payment_method=p.payment_method,
                transaction_ref=p.transaction_ref,
                status=p.status,
                receipt_number=p.receipt_number,
                payment_date=p.payment_date.isoformat(),
            )

    @strawberry.mutation
    @booking_errors
    async def add_folio_charge(self, info: Info, input: AddFolioChargeInput) -> FolioLineItemType:
        """Posts an itemized POS / ancillary charge onto an active guest folio and recalculates balance."""
        ctx = get_auth_context(info)
        data = {
            "folio_id": input.folio_id,
            "charge_category": input.charge_category,
            "description": input.description,
            "unit_price": input.unit_price,
            "quantity": input.quantity,
            "tax_rate": input.tax_rate,
            "service_ref_id": input.service_ref_id,
        }
        async with AsyncSessionLocal() as session:
            item = await svc_add_folio_charge(
                session, client_id=ctx.client_id, outlet_id=ctx.outlet_id, user_id=ctx.user_id, data=data
            )
            return FolioLineItemType(
                id=int(item.id),
                charge_category=item.charge_category,
                description=item.description,
                unit_price=float(item.unit_price),
                quantity=int(item.quantity),
                tax_rate=float(item.tax_rate),
                tax_amount=float(item.tax_amount),
                total_amount=float(item.total_amount),
                posted_at=item.posted_at.isoformat(),
            )

    @strawberry.mutation
    @booking_errors
    async def update_housekeeping_task(
        self, info: Info, task_id: int, status: str, notes: Optional[str] = None
    ) -> HousekeepingTaskType:
        """Updates cleaning task status/notes. COMPLETED/INSPECTED releases the room to AVAILABLE."""
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            task = await svc_update_housekeeping_task(
                session,
                client_id=ctx.client_id,
                outlet_id=ctx.outlet_id,
                task_id=task_id,
                new_status=status,
                user_id=ctx.user_id,
                notes=notes,
            )
            return _task_type(task)

    @strawberry.mutation
    @booking_errors
    async def mark_room_for_cleaning(
        self, info: Info, room_id: int, reason: Optional[str] = None
    ) -> HousekeepingTaskType:
        """Reverts a vacant room back to CLEANING status and dispatches a housekeeping task (blocked while occupied)."""
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            task = await svc_mark_room_for_cleaning(
                session,
                client_id=ctx.client_id,
                outlet_id=ctx.outlet_id,
                room_id=room_id,
                user_id=ctx.user_id,
                reason=reason,
            )
            return _task_type(task)

    @strawberry.mutation
    @booking_errors
    async def reassign_room(
        self, info: Info, reservation_id: int, new_room_id: int, confirm_price_change: Optional[bool] = False
    ) -> ReservationType:
        """Moves a reservation to another room. Category changes require explicit price confirmation."""
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            res = await svc_reassign_room(
                session,
                client_id=ctx.client_id,
                outlet_id=ctx.outlet_id,
                reservation_id=reservation_id,
                new_room_id=new_room_id,
                user_id=ctx.user_id,
                confirm_price_change=bool(confirm_price_change),
            )
            return map_reservation(res)

    @strawberry.mutation
    @booking_errors
    async def update_reservation_tags_notes(
        self,
        info: Info,
        reservation_id: int,
        special_requests: Optional[List[str]] = None,
        reservation_notes: Optional[str] = None,
    ) -> ReservationType:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            res = await svc_update_reservation_tags_notes(
                session,
                client_id=ctx.client_id,
                outlet_id=ctx.outlet_id,
                reservation_id=reservation_id,
                special_requests=special_requests,
                reservation_notes=reservation_notes,
                user_id=ctx.user_id,
            )
            return map_reservation(res)

    @strawberry.mutation
    @booking_errors
    async def update_reservation(self, info: Info, input: UpdateReservationInput) -> ReservationType:
        """Updates reservation details. Negotiated rates are preserved unless explicitly changed/confirmed."""
        ctx = get_auth_context(info)
        data = {}
        if input.category_id is not None:
            data["category_id"] = input.category_id
        if input.room_id is not None:
            data["room_id"] = input.room_id
        if input.clear_room:
            data["clear_room"] = True
        if input.check_in_date is not None:
            data["check_in_date"] = require_iso_date(input.check_in_date, "check_in_date")
        if input.check_out_date is not None:
            data["check_out_date"] = require_iso_date(input.check_out_date, "check_out_date")
        for field in (
            "guest_first_name",
            "guest_last_name",
            "guest_phone",
            "guest_email",
            "id_type",
            "id_number",
            "date_of_birth",
            "city",
            "state",
            "purpose_of_visit",
            "adults_count",
            "children_count",
            "is_shared_booking",
            "check_in_time",
            "check_out_time",
            "eta",
            "rate_per_night",
            "special_requests",
            "reservation_notes",
            "blacklist_override_reason",
        ):
            val = getattr(input, field)
            if val is not None:
                data[field] = val
        if input.booking_source is not None:
            data["booking_source"] = input.booking_source.value
        if input.confirm_price_change:
            data["confirm_price_change"] = True

        async with AsyncSessionLocal() as session:
            res = await svc_update_reservation(
                session,
                client_id=ctx.client_id,
                outlet_id=ctx.outlet_id,
                reservation_id=input.reservation_id,
                user_id=ctx.user_id,
                data=data,
                actor_role=ctx.role,
            )
            return map_reservation(res)

    @strawberry.mutation
    @booking_errors
    async def cancel_reservation(self, info: Info, input: CancelReservationInput) -> ReservationType:
        """Cancels a RESERVED booking, releases inventory and records the refund calculation (no online refund)."""
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            res = await svc_cancel_reservation(
                session,
                ctx.client_id,
                ctx.outlet_id,
                input.reservation_id,
                ctx.user_id,
                ctx.role,
                input.reason,
                input.retained_amount,
            )
            return map_reservation(res)

    @strawberry.mutation
    @booking_errors
    async def mark_no_show(self, info: Info, input: MarkNoShowInput) -> ReservationType:
        """Marks an unarrived RESERVED booking as NO_SHOW (distinct from cancellation) and releases inventory."""
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            res = await svc_mark_no_show(
                session,
                ctx.client_id,
                ctx.outlet_id,
                input.reservation_id,
                ctx.user_id,
                ctx.role,
                input.reason,
                input.retained_amount,
            )
            return map_reservation(res)

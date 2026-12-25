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
    GuestFolioType,
    FolioLineItemType,
    FolioPaymentType,
    HousekeepingTaskType,
    CreateReservationInput,
    UpdateReservationInput,
    SettlePaymentInput,
    AddFolioChargeInput,
    CancelReservationInput,
    MarkNoShowInput,
    BookingSourceEnum,
    PaymentMethodEnum,
    MaintenanceTicketType,
    ReservationGuestType,
    CategoryRateOverrideType,
    NightAuditRecordType,
    GroupBookingType,
    GroupRoomInput,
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
            "is_waitlisted": bool(input.is_waitlisted),
            "ota_booking_ref": input.ota_booking_ref,
            "ota_commission_pct": input.ota_commission_pct,
            "is_prepaid_by_ota": bool(input.is_prepaid_by_ota),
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

    @strawberry.mutation
    @booking_errors
    async def create_maintenance_ticket(
        self,
        info: Info,
        room_id: int,
        issue_title: str,
        description: Optional[str] = None,
        severity: str = "MINOR",
        is_room_ooo: bool = True,
        blocked_from_date: Optional[str] = None,
        blocked_to_date: Optional[str] = None,
    ) -> MaintenanceTicketType:
        from app.services.operations.maintenance_service import create_maintenance_ticket as svc_create_ticket

        ctx = get_auth_context(info)
        from_d = require_iso_date(blocked_from_date, "blocked_from_date") if blocked_from_date else None
        to_d = require_iso_date(blocked_to_date, "blocked_to_date") if blocked_to_date else None
        async with AsyncSessionLocal() as session:
            t = await svc_create_ticket(
                session,
                ctx.client_id,
                ctx.outlet_id,
                ctx.user_id,
                room_id,
                issue_title,
                description,
                severity,
                is_room_ooo,
                from_d,
                to_d,
            )
            return MaintenanceTicketType(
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

    @strawberry.mutation
    @booking_errors
    async def resolve_maintenance_ticket(
        self,
        info: Info,
        ticket_id: int,
        resolution_status: str = "RESOLVED",
    ) -> MaintenanceTicketType:
        from app.services.operations.maintenance_service import resolve_maintenance_ticket as svc_resolve_ticket

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            t = await svc_resolve_ticket(
                session, ctx.client_id, ctx.outlet_id, ticket_id, ctx.user_id, resolution_status
            )
            return MaintenanceTicketType(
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

    @strawberry.mutation
    @booking_errors
    async def promote_waitlist_reservation(
        self,
        info: Info,
        reservation_id: int,
        room_id: Optional[int] = None,
    ) -> ReservationType:
        from app.services.operations.pms_extensions_service import promote_waitlisted_reservation

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            res = await promote_waitlisted_reservation(
                session, ctx.client_id, ctx.outlet_id, reservation_id, ctx.user_id, room_id
            )
            return map_reservation(res)

    @strawberry.mutation
    @booking_errors
    async def add_reservation_guest(
        self,
        info: Info,
        reservation_id: int,
        full_name: str,
        phone: Optional[str] = None,
        id_type: Optional[str] = None,
        id_number: Optional[str] = None,
        nationality: Optional[str] = "Indian",
        passport_number: Optional[str] = None,
        visa_number: Optional[str] = None,
    ) -> ReservationGuestType:
        from app.services.operations.pms_extensions_service import add_reservation_guest as svc_add_guest

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            g = await svc_add_guest(
                session,
                ctx.client_id,
                ctx.outlet_id,
                reservation_id,
                {
                    "full_name": full_name,
                    "phone": phone,
                    "id_type": id_type,
                    "id_number": id_number,
                    "nationality": nationality,
                    "passport_number": passport_number,
                    "visa_number": visa_number,
                },
            )
            return ReservationGuestType(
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

    @strawberry.mutation
    @booking_errors
    async def remove_reservation_guest(self, info: Info, guest_record_id: int) -> bool:
        from app.services.operations.pms_extensions_service import remove_reservation_guest as svc_rm_guest

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            return await svc_rm_guest(session, ctx.client_id, ctx.outlet_id, guest_record_id)

    @strawberry.mutation
    @booking_errors
    async def apply_folio_discount(
        self,
        info: Info,
        folio_id: int,
        discount_type: str,
        value: float,
        reason: str,
    ) -> GuestFolioType:
        from decimal import Decimal
        from app.services.operations.pms_extensions_service import apply_folio_discount as svc_discount
        from app.graphql.queries.operations_queries import map_folio

        ctx = get_auth_context(info)
        if not ctx.is_manager:
            raise ValueError("Only managers or owners can apply folio discounts.")
        async with AsyncSessionLocal() as session:
            folio = await svc_discount(
                session, ctx.client_id, ctx.outlet_id, ctx.user_id, folio_id, discount_type, Decimal(str(value)), reason
            )
            return map_folio(folio)

    @strawberry.mutation
    @booking_errors
    async def record_folio_refund(
        self,
        info: Info,
        folio_id: int,
        amount: float,
        payment_method: PaymentMethodEnum,
        reason: str,
    ) -> FolioPaymentType:
        from decimal import Decimal
        from app.services.operations.pms_extensions_service import record_folio_refund as svc_refund

        ctx = get_auth_context(info)
        if not ctx.is_manager:
            raise ValueError("Only managers or owners can record refunds.")
        async with AsyncSessionLocal() as session:
            p = await svc_refund(
                session,
                ctx.client_id,
                ctx.outlet_id,
                ctx.user_id,
                folio_id,
                Decimal(str(amount)),
                payment_method.value,
                reason,
            )
            return FolioPaymentType(
                id=int(p.id),
                amount=float(p.amount),
                payment_method=p.payment_method,
                transaction_ref=p.transaction_ref,
                status=p.status,
                receipt_number=p.receipt_number,
                payment_date=p.payment_date.isoformat() if p.payment_date else "",
            )

    @strawberry.mutation
    @booking_errors
    async def update_folio_company_billing(
        self,
        info: Info,
        folio_id: int,
        folio_type: str,
        company_name: Optional[str] = None,
        company_gstin: Optional[str] = None,
    ) -> GuestFolioType:
        from app.services.operations.pms_extensions_service import update_folio_company_billing as svc_company
        from app.graphql.queries.operations_queries import map_folio

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            folio = await svc_company(
                session, ctx.client_id, ctx.outlet_id, folio_id, folio_type, company_name, company_gstin
            )
            return map_folio(folio)

    @strawberry.mutation
    @booking_errors
    async def upsert_category_rate_overrides(
        self,
        info: Info,
        category_id: int,
        from_date: str,
        to_date: str,
        rate: float,
        days_of_week: Optional[List[int]] = None,
    ) -> List[CategoryRateOverrideType]:
        from decimal import Decimal
        from app.services.operations.pms_extensions_service import upsert_category_rate_overrides as svc_rates

        ctx = get_auth_context(info)
        if not ctx.is_manager:
            raise ValueError("Only managers or owners can update dynamic rates.")
        async with AsyncSessionLocal() as session:
            rows = await svc_rates(
                session,
                ctx.client_id,
                ctx.outlet_id,
                category_id,
                require_iso_date(from_date, "from_date"),
                require_iso_date(to_date, "to_date"),
                Decimal(str(rate)),
                days_of_week=days_of_week,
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

    @strawberry.mutation
    @booking_errors
    async def delete_category_rate_overrides(
        self,
        info: Info,
        category_id: int,
        from_date: str,
        to_date: str,
        days_of_week: Optional[List[int]] = None,
    ) -> int:
        from app.services.operations.pms_extensions_service import delete_category_rate_overrides as svc_del_rates

        ctx = get_auth_context(info)
        if not ctx.is_manager:
            raise ValueError("Only managers or owners can update dynamic rates.")
        async with AsyncSessionLocal() as session:
            return await svc_del_rates(
                session,
                ctx.client_id,
                ctx.outlet_id,
                category_id,
                require_iso_date(from_date, "from_date"),
                require_iso_date(to_date, "to_date"),
                days_of_week=days_of_week,
            )

    @strawberry.mutation
    @booking_errors
    async def run_night_audit(
        self,
        info: Info,
        audit_date: str,
        mark_no_show_ids: Optional[List[int]] = None,
        extend_overstay_ids: Optional[List[int]] = None,
        notes: Optional[str] = None,
        void_no_show_balance: bool = False,
    ) -> NightAuditRecordType:
        from app.services.operations.pms_extensions_service import run_night_audit as svc_night_audit

        ctx = get_auth_context(info)
        if not ctx.is_manager:
            raise ValueError("Only managers or owners can run Night Audit.")
        async with AsyncSessionLocal() as session:
            a = await svc_night_audit(
                session,
                ctx.client_id,
                ctx.outlet_id,
                ctx.user_id,
                require_iso_date(audit_date, "audit_date"),
                mark_no_show_ids,
                extend_overstay_ids,
                notes,
                void_no_show_balance=void_no_show_balance,
            )
            return NightAuditRecordType(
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

    @strawberry.mutation
    @booking_errors
    async def create_group_booking(
        self,
        info: Info,
        group_name: str,
        leader_first_name: str,
        leader_phone: str,
        check_in_date: str,
        check_out_date: str,
        rooms: List[GroupRoomInput],
        leader_last_name: Optional[str] = None,
        leader_email: Optional[str] = None,
        booking_source: BookingSourceEnum = BookingSourceEnum.DIRECT,
        advance_payment: float = 0.0,
        payment_method: PaymentMethodEnum = PaymentMethodEnum.CASH,
        notes: Optional[str] = None,
        instant_check_in: bool = False,
    ) -> GroupBookingType:
        from decimal import Decimal
        from app.services.operations.pms_extensions_service import create_group_booking as svc_create_group
        from app.graphql.queries.operations_queries import map_reservation

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            res = await svc_create_group(
                session,
                ctx.client_id,
                ctx.outlet_id,
                ctx.user_id,
                {
                    "group_name": group_name,
                    "leader_first_name": leader_first_name,
                    "leader_last_name": leader_last_name,
                    "leader_phone": leader_phone,
                    "leader_email": leader_email,
                    "check_in_date": require_iso_date(check_in_date, "check_in_date"),
                    "check_out_date": require_iso_date(check_out_date, "check_out_date"),
                    "booking_source": booking_source.value,
                    "advance_payment": Decimal(str(advance_payment)),
                    "payment_method": payment_method.value,
                    "notes": notes,
                    "instant_check_in": instant_check_in,
                    "rooms": [
                        {
                            "category_id": rm.category_id,
                            "room_id": rm.room_id,
                            "adults_count": rm.adults_count,
                            "children_count": rm.children_count,
                            "rate_per_night": rm.rate_per_night,
                            "guest_first_name": rm.guest_first_name,
                            "guest_last_name": rm.guest_last_name,
                        }
                        for rm in rooms
                    ],
                },
                actor_role=ctx.role,
            )
            g = res["group"]
            leader = res.get("leader")
            rlist = res["reservations"]
            grand_total = sum(float(r.grand_total or 0) for r in rlist)
            paid_total = sum(float(r.paid_amount or 0) for r in rlist)
            return GroupBookingType(
                id=int(g.id),
                group_code=g.group_code,
                group_name=g.group_name,
                status=g.status,
                notes=g.notes,
                leader_name=f"{leader.first_name} {leader.last_name}".strip() if leader else None,
                leader_phone=leader.phone if leader else None,
                check_in_date=check_in_date,
                check_out_date=check_out_date,
                room_count=len(rlist),
                grand_total=grand_total,
                paid_amount=paid_total,
                balance_due=max(0.0, grand_total - paid_total),
                reservations=[map_reservation(r) for r in rlist],
            )

    @strawberry.mutation
    @booking_errors
    async def group_bulk_check_in(self, info: Info, group_id: int) -> GroupBookingType:
        from app.services.operations.pms_extensions_service import group_bulk_check_in as svc_grp_ci
        from app.graphql.queries.operations_queries import map_reservation

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            r = await svc_grp_ci(session, ctx.client_id, ctx.outlet_id, group_id, ctx.user_id, actor_role=ctx.role)
            return GroupBookingType(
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

    @strawberry.mutation
    @booking_errors
    async def group_bulk_check_out(self, info: Info, group_id: int) -> GroupBookingType:
        from app.services.operations.pms_extensions_service import group_bulk_check_out as svc_grp_co
        from app.graphql.queries.operations_queries import map_reservation

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            r = await svc_grp_co(session, ctx.client_id, ctx.outlet_id, group_id, ctx.user_id)
            return GroupBookingType(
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

    @strawberry.mutation
    @booking_errors
    async def settle_group_payment(
        self,
        info: Info,
        group_id: int,
        amount: float,
        payment_method: PaymentMethodEnum = PaymentMethodEnum.CASH,
    ) -> GroupBookingType:
        from decimal import Decimal
        from app.services.operations.pms_extensions_service import settle_group_payment as svc_grp_pay
        from app.graphql.queries.operations_queries import map_reservation

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            r = await svc_grp_pay(
                session,
                ctx.client_id,
                ctx.outlet_id,
                group_id,
                ctx.user_id,
                Decimal(str(amount)),
                payment_method.value,
            )
            return GroupBookingType(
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

    @strawberry.mutation
    @booking_errors
    async def cancel_group_booking(
        self,
        info: Info,
        group_id: int,
        reason: str,
    ) -> GroupBookingType:
        from app.services.operations.pms_extensions_service import cancel_group_booking as svc_grp_cancel
        from app.graphql.queries.operations_queries import map_reservation

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            r = await svc_grp_cancel(session, ctx.client_id, ctx.outlet_id, group_id, ctx.user_id, ctx.role, reason)
            return GroupBookingType(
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

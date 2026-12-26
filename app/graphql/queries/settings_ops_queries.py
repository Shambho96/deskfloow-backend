from datetime import date, datetime, timezone
from typing import Dict, List, Tuple

import strawberry
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from strawberry.types import Info

from app.core.rate_limit import public_token_rate_limiter
from app.db.session import AsyncSessionLocal
from app.graphql.helpers import get_auth_context
from app.graphql.types.settings_ops_types import (
    BudgetItemGql,
    BudgetMatrixGql,
    BudgetMonthRowGql,
    MealPlanGql,
    MealPlanRuleGql,
    MealPlansConfigGql,
    MealTypeGql,
    OutletBookingPolicyGql,
    OutletTaxRuleGql,
    OutletTaxSettingsGql,
    PublicGuestRegistrationGql,
    StandardReportResultGql,
    TaxConfigGql,
)
from app.models.budget import HotelBudget
from app.models.meal_plan import MealPlan, MealPlanRule, MealType
from app.models.outlet import Outlet
from app.models.reservation import Reservation
from app.models.room_category import RoomCategory
from app.routers.budget_router import (
    FISCAL_MONTHS,
    SYSTEM_COVERS_ITEMS,
    SYSTEM_MARKET_ITEMS,
    SYSTEM_REVENUE_ITEMS,
    _compute_actuals_by_year_month,
    _norm_dim,
)
from app.services.standard_reports_service import run_standard_report
from app.services.tax_service import get_or_init_outlet_tax_config


async def fetch_meal_plans_config(outlet_id: int) -> MealPlansConfigGql:
    async with AsyncSessionLocal() as db:
        mtypes = (
            (
                await db.execute(
                    select(MealType)
                    .where(MealType.outlet_id == outlet_id, MealType.is_active.is_(True))
                    .order_by(MealType.id)
                )
            )
            .scalars()
            .all()
        )
        mplans = (
            (
                await db.execute(
                    select(MealPlan)
                    .where(MealPlan.outlet_id == outlet_id, MealPlan.is_active.is_(True))
                    .order_by(MealPlan.id)
                )
            )
            .scalars()
            .all()
        )
        mrules = (
            (
                await db.execute(
                    select(MealPlanRule)
                    .where(MealPlanRule.outlet_id == outlet_id, MealPlanRule.is_active.is_(True))
                    .order_by(MealPlanRule.id)
                )
            )
            .scalars()
            .all()
        )
        plan_by_id = {p.id: p.code for p in mplans}
        type_by_id = {t.id: t.code for t in mtypes}
        return MealPlansConfigGql(
            meal_types=[
                MealTypeGql(
                    id=int(t.id),
                    code=t.code,
                    name=t.name,
                    default_charge_category=t.default_charge_category,
                )
                for t in mtypes
            ],
            meal_plans=[
                MealPlanGql(
                    id=int(p.id),
                    code=p.code,
                    name=p.name,
                    description=p.description,
                )
                for p in mplans
            ],
            rules=[
                MealPlanRuleGql(
                    id=int(r.id),
                    meal_plan_code=plan_by_id.get(r.meal_plan_id, ""),
                    meal_type_code=type_by_id.get(r.meal_type_id, ""),
                    valid_from=r.valid_from.isoformat() if r.valid_from else None,
                    valid_to=r.valid_to.isoformat() if r.valid_to else None,
                    charge_category=r.charge_category,
                    adult_rate=float(r.adult_rate),
                    youth_rate=float(r.youth_rate),
                    child_rate=float(r.child_rate),
                    post_next_day=r.post_next_day,
                    per_room=r.per_room,
                    is_percentage=r.is_percentage,
                    post_once=r.post_once,
                    currency=r.currency,
                )
                for r in mrules
                if r.meal_plan_id in plan_by_id and r.meal_type_id in type_by_id
            ],
        )


async def fetch_public_guest_registration(token: str) -> PublicGuestRegistrationGql:
    cleaned = (token or "").strip()
    if not cleaned:
        raise ValueError("Invalid registration link.")
    async with AsyncSessionLocal() as db:
        res = (
            await db.execute(
                select(Reservation)
                .options(
                    selectinload(Reservation.guest),
                    selectinload(Reservation.room),
                    selectinload(Reservation.category),
                )
                .where(Reservation.registration_token == cleaned)
            )
        ).scalar_one_or_none()
        if not res:
            raise ValueError("Registration link not found.")
        if res.status in ("CANCELLED", "NO_SHOW", "CHECKED_OUT"):
            raise ValueError("This reservation is no longer active.")
        if res.registration_token_expires_at and res.registration_token_expires_at < datetime.now(timezone.utc):
            raise ValueError("This registration link has expired.")

        outlet = (await db.execute(select(Outlet).where(Outlet.id == res.outlet_id))).scalar_one_or_none()
        hotel_name = outlet.name if outlet else "Hotel"
        guest = res.guest
        return PublicGuestRegistrationGql(
            reservation_code=res.reservation_code,
            hotel_name=hotel_name,
            check_in_date=res.check_in_date.isoformat(),
            check_out_date=res.check_out_date.isoformat(),
            room_number=res.room.room_number if res.room else None,
            category_name=res.category.name if res.category else "Standard",
            first_name=guest.first_name,
            last_name=guest.last_name,
            phone=guest.phone,
            email=guest.email,
            date_of_birth=guest.date_of_birth.isoformat() if guest.date_of_birth else None,
            gender=guest.gender,
            address_line1=guest.address_line1,
            city=guest.city,
            state=guest.state,
            postal_code=guest.postal_code,
            nationality=guest.nationality or "Indian",
            purpose_of_visit=res.purpose_of_visit or guest.purpose_of_visit,
            id_type=guest.id_type,
            id_number=guest.id_number,
            special_preferences=guest.special_preferences,
            is_completed=bool(res.registration_completed_at),
            completed_at=res.registration_completed_at.isoformat() if res.registration_completed_at else None,
        )


@strawberry.type
class SettingsOpsQuery:
    @strawberry.field
    async def meal_plans_config(self, info: Info) -> MealPlansConfigGql:
        ctx = get_auth_context(info)
        return await fetch_meal_plans_config(int(ctx.outlet_id))

    @strawberry.field
    async def outlet_tax_config(self, info: Info) -> TaxConfigGql:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as db:
            settings, rules = await get_or_init_outlet_tax_config(db, int(ctx.client_id), int(ctx.outlet_id))
            return TaxConfigGql(
                settings=OutletTaxSettingsGql(
                    gstin=settings.gstin,
                    legal_name=settings.legal_name,
                    state_name=settings.state_name,
                    is_specified_premises=settings.is_specified_premises,
                    show_cgst_sgst_split=settings.show_cgst_sgst_split,
                    is_tax_inclusive=settings.is_tax_inclusive,
                ),
                rules=[
                    OutletTaxRuleGql(
                        id=int(r.id),
                        charge_category=r.charge_category,
                        min_amount=float(r.min_amount) if r.min_amount is not None else None,
                        max_amount=float(r.max_amount) if r.max_amount is not None else None,
                        gst_rate=float(r.gst_rate),
                        sac_code=r.sac_code,
                        description=r.description,
                        is_active=r.is_active,
                    )
                    for r in rules
                ],
            )

    @strawberry.field
    async def budget_items(self, info: Info, dimension: str = "REVENUE") -> List[BudgetItemGql]:
        ctx = get_auth_context(info)
        dim = _norm_dim(dimension)
        outlet_id = int(ctx.outlet_id)
        items: List[BudgetItemGql] = []
        async with AsyncSessionLocal() as db:
            if dim == "REVENUE":
                items.extend(BudgetItemGql(code=code, label=label) for code, label in SYSTEM_REVENUE_ITEMS)
            elif dim == "MARKET_SEGMENT":
                items.extend(BudgetItemGql(code=code, label=label) for code, label in SYSTEM_MARKET_ITEMS)
            elif dim == "COVERS":
                items.extend(BudgetItemGql(code=code, label=label) for code, label in SYSTEM_COVERS_ITEMS)
            elif dim == "OCCUPANCY":
                items.append(BudgetItemGql(code="ALL_ROOMS", label="Total Hotel Occupancy (Room Nights)"))
                cats = (
                    (
                        await db.execute(
                            select(RoomCategory)
                            .where(RoomCategory.outlet_id == outlet_id, RoomCategory.is_active.is_(True))
                            .order_by(RoomCategory.id)
                        )
                    )
                    .scalars()
                    .all()
                )
                for cat in cats:
                    items.append(BudgetItemGql(code=f"CAT_{cat.id}", label=f"{cat.name} (Room Nights)"))
        return items

    @strawberry.field
    async def budget_matrix(
        self,
        info: Info,
        dimension: str = "REVENUE",
        item_key: str = "ROOM_CHARGE",
        fiscal_year: int = 2026,
    ) -> BudgetMatrixGql:
        ctx = get_auth_context(info)
        dim = _norm_dim(dimension)
        outlet_id = int(ctx.outlet_id)
        years = [fiscal_year - 1, fiscal_year, fiscal_year + 1]
        async with AsyncSessionLocal() as db:
            budget_rows = (
                (
                    await db.execute(
                        select(HotelBudget).where(
                            HotelBudget.outlet_id == outlet_id,
                            HotelBudget.dimension == dim,
                            HotelBudget.item_key == item_key,
                            HotelBudget.fiscal_year.in_(years),
                        )
                    )
                )
                .scalars()
                .all()
            )
            budget_map: Dict[Tuple[int, int], float] = {
                (int(b.fiscal_year), int(b.month)): float(b.budget_amount) for b in budget_rows
            }
            start_date = date(fiscal_year - 1, 4, 1)
            end_date = date(fiscal_year + 1, 4, 1)
            actual_map = await _compute_actuals_by_year_month(db, outlet_id, dim, item_key, start_date, end_date)
            rows = [
                BudgetMonthRowGql(
                    month=mo,
                    month_name=mo_name,
                    calendar_year=fiscal_year + yr_offset,
                    last_year_budget=budget_map.get((fiscal_year - 1, mo), 0.0),
                    last_year_actual=actual_map.get((fiscal_year - 1 + yr_offset, mo), 0.0),
                    current_year_budget=budget_map.get((fiscal_year, mo), 0.0),
                    current_year_actual=actual_map.get((fiscal_year + yr_offset, mo), 0.0),
                    next_year_budget=budget_map.get((fiscal_year + 1, mo), 0.0),
                )
                for mo, mo_name, yr_offset in FISCAL_MONTHS
            ]
            return BudgetMatrixGql(
                dimension=dim,
                item_key=item_key,
                fiscal_year=fiscal_year,
                rows=rows,
            )

    @strawberry.field
    async def public_guest_registration(self, info: Info, token: str) -> PublicGuestRegistrationGql:
        await public_token_rate_limiter(info.context.request)
        return await fetch_public_guest_registration(token)

    @strawberry.field
    async def run_standard_report(
        self,
        info: Info,
        report_code: str,
        from_date: str,
        to_date: str,
        include_rates: bool = True,
    ) -> StandardReportResultGql:
        ctx = get_auth_context(info)
        try:
            start = date.fromisoformat(from_date.strip()[:10])
        except ValueError:
            start = date.today()
        try:
            end = date.fromisoformat(to_date.strip()[:10])
        except ValueError:
            end = start
        if end < start:
            end = start
        async with AsyncSessionLocal() as db:
            res = await run_standard_report(
                db=db,
                outlet_id=int(ctx.outlet_id),
                report_code=report_code,
                from_date=start,
                to_date=end,
                include_rates=include_rates,
            )
            return StandardReportResultGql(
                report_code=res["report_code"],
                columns=res["columns"],
                rows=res["rows"],
                summary=res["summary"],
            )

    @strawberry.field
    async def outlet_booking_policy(self, info: Info) -> OutletBookingPolicyGql:
        from app.models.outlet import Outlet
        from app.services.operations.reservation_service import get_outlet_booking_policy

        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as db:
            ci_t, co_t, buf = await get_outlet_booking_policy(db, int(ctx.outlet_id))
            outlet = (await db.execute(select(Outlet).where(Outlet.id == int(ctx.outlet_id)))).scalar_one_or_none()
            return OutletBookingPolicyGql(
                default_check_in_time=ci_t.strftime("%H:%M"),
                default_check_out_time=co_t.strftime("%H:%M"),
                turnover_buffer_minutes=buf,
                early_checkin_grace_mins=int(getattr(outlet, "early_checkin_grace_mins", 60) or 60) if outlet else 60,
                early_checkin_fee=float(getattr(outlet, "early_checkin_fee", 0) or 0) if outlet else 0.0,
                late_checkout_grace_mins=int(getattr(outlet, "late_checkout_grace_mins", 60) or 60) if outlet else 60,
                late_checkout_fee=float(getattr(outlet, "late_checkout_fee", 0) or 0) if outlet else 0.0,
                free_cancel_hours_before=int(getattr(outlet, "free_cancel_hours_before", 24) or 24) if outlet else 24,
                cancel_penalty_type=str(getattr(outlet, "cancel_penalty_type", "NONE") or "NONE") if outlet else "NONE",
                cancel_penalty_value=float(getattr(outlet, "cancel_penalty_value", 0) or 0) if outlet else 0.0,
            )

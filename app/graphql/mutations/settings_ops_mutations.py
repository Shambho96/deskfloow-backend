from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Dict, List, Optional

import strawberry
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import selectinload
from strawberry.types import Info

from app.core.rate_limit import public_token_rate_limiter
from app.db.session import AsyncSessionLocal
from app.graphql.helpers import get_auth_context
from app.graphql.queries.settings_ops_queries import (
    fetch_meal_plans_config,
    fetch_public_guest_registration,
)
from app.graphql.types.settings_ops_types import (
    MealPlansConfigGql,
    OutletBookingPolicyGql,
    OutletTaxRuleGql,
    OutletTaxSettingsGql,
    PublicGuestRegistrationGql,
    PublicGuestRegistrationInput,
    SaveBudgetsInput,
    SyncMealPlansInput,
    TaxConfigGql,
    UpdateTaxConfigInput,
)
from app.models.budget import HotelBudget
from app.models.meal_plan import MealPlan, MealPlanRule, MealType
from app.models.reservation import Reservation
from app.models.tax import OutletTaxRule
from app.services.tax_service import get_or_init_outlet_tax_config, seed_default_tax_rules

VALID_BUDGET_DIMENSIONS = {"OCCUPANCY", "REVENUE", "MARKET_SEGMENT", "COVERS"}


def _norm_dim(dimension: str) -> str:
    d = (dimension or "REVENUE").strip().upper()
    if d not in VALID_BUDGET_DIMENSIONS:
        raise ValueError(f"Invalid budget dimension: {dimension}")
    return d


def _parse_optional_date(raw: Optional[str]) -> Optional[date]:
    if not raw or not raw.strip():
        return None
    return date.fromisoformat(raw.strip()[:10])


@strawberry.type
class SettingsOpsMutation:
    @strawberry.mutation
    async def sync_meal_plans(self, info: Info, input: SyncMealPlansInput) -> MealPlansConfigGql:
        ctx = get_auth_context(info)
        if not ctx.is_manager:
            raise ValueError("Only managers or owners can configure meal plans.")
        client_id = int(ctx.client_id)
        outlet_id = int(ctx.outlet_id)

        async with AsyncSessionLocal() as db:
            existing_types = {
                t.code: t
                for t in (await db.execute(select(MealType).where(MealType.outlet_id == outlet_id))).scalars().all()
            }
            keep_type_codes = set()
            type_map: Dict[str, MealType] = {}
            for mt_in in input.meal_types:
                code = mt_in.code.strip().upper().replace(" ", "_")
                keep_type_codes.add(code)
                obj = existing_types.get(code)
                if obj:
                    obj.name = mt_in.name.strip()
                    obj.default_charge_category = mt_in.default_charge_category.strip().upper()
                    obj.is_active = True
                else:
                    obj = MealType(
                        client_id=client_id,
                        outlet_id=outlet_id,
                        code=code,
                        name=mt_in.name.strip(),
                        default_charge_category=mt_in.default_charge_category.strip().upper(),
                        is_active=True,
                    )
                    db.add(obj)
                type_map[code] = obj

            for code, obj in existing_types.items():
                if code not in keep_type_codes:
                    obj.is_active = False

            existing_plans = {
                p.code: p
                for p in (await db.execute(select(MealPlan).where(MealPlan.outlet_id == outlet_id))).scalars().all()
            }
            keep_plan_codes = set()
            plan_map: Dict[str, MealPlan] = {}
            for mp_in in input.meal_plans:
                code = mp_in.code.strip().upper().replace(" ", "_")
                keep_plan_codes.add(code)
                obj = existing_plans.get(code)
                if obj:
                    obj.name = mp_in.name.strip()
                    obj.description = (mp_in.description or "").strip() or None
                    obj.is_active = True
                else:
                    obj = MealPlan(
                        client_id=client_id,
                        outlet_id=outlet_id,
                        code=code,
                        name=mp_in.name.strip(),
                        description=(mp_in.description or "").strip() or None,
                        is_active=True,
                    )
                    db.add(obj)
                plan_map[code] = obj

            for code, obj in existing_plans.items():
                if code not in keep_plan_codes:
                    obj.is_active = False

            await db.flush()

            await db.execute(delete(MealPlanRule).where(MealPlanRule.outlet_id == outlet_id))
            for r_in in input.rules:
                mp = plan_map.get(r_in.meal_plan_code.strip().upper().replace(" ", "_"))
                mt = type_map.get(r_in.meal_type_code.strip().upper().replace(" ", "_"))
                if not mp or not mt:
                    continue
                db.add(
                    MealPlanRule(
                        client_id=client_id,
                        outlet_id=outlet_id,
                        meal_plan_id=mp.id,
                        meal_type_id=mt.id,
                        valid_from=_parse_optional_date(r_in.valid_from),
                        valid_to=_parse_optional_date(r_in.valid_to),
                        charge_category=r_in.charge_category.strip().upper(),
                        adult_rate=Decimal(str(round(r_in.adult_rate, 2))),
                        youth_rate=Decimal(str(round(r_in.youth_rate, 2))),
                        child_rate=Decimal(str(round(r_in.child_rate, 2))),
                        post_next_day=r_in.post_next_day,
                        per_room=r_in.per_room,
                        is_percentage=r_in.is_percentage,
                        post_once=r_in.post_once,
                        currency=r_in.currency.strip().upper() or "INR",
                        is_active=True,
                    )
                )

            await db.commit()

        return await fetch_meal_plans_config(outlet_id)

    @strawberry.mutation
    async def update_outlet_tax_config(self, info: Info, input: UpdateTaxConfigInput) -> TaxConfigGql:
        ctx = get_auth_context(info)
        if not ctx.is_manager:
            raise ValueError("Only managers or owners can update GST & tax rules.")
        client_id = int(ctx.client_id)
        outlet_id = int(ctx.outlet_id)

        async with AsyncSessionLocal() as db:
            settings, _ = await get_or_init_outlet_tax_config(db, client_id, outlet_id)
            settings.gstin = (input.gstin or "").strip().upper() or None
            settings.legal_name = (input.legal_name or "").strip() or None
            settings.state_name = (input.state_name or "").strip() or None
            settings.is_specified_premises = input.is_specified_premises
            settings.show_cgst_sgst_split = input.show_cgst_sgst_split
            settings.is_tax_inclusive = input.is_tax_inclusive

            await db.execute(delete(OutletTaxRule).where(OutletTaxRule.outlet_id == outlet_id))
            new_rules: List[OutletTaxRule] = []
            seen_slabs = set()
            for item in input.rules:
                if item.gst_rate < 0 or item.gst_rate > 50:
                    raise ValueError(f"GST rate ({item.gst_rate}%) must be between 0% and 50%.")
                cat_upper = item.charge_category.strip().upper()
                min_amt = Decimal(str(item.min_amount)) if item.min_amount is not None else None
                max_amt = Decimal(str(item.max_amount)) if item.max_amount is not None else None
                if min_amt is not None and max_amt is not None and max_amt < min_amt:
                    raise ValueError(f"Tax slab max amount ({max_amt}) cannot be less than min amount ({min_amt}).")
                slab_key = (cat_upper, min_amt, max_amt)
                if slab_key in seen_slabs:
                    raise ValueError(f"Duplicate tax slab for {cat_upper} ({min_amt} - {max_amt}).")
                seen_slabs.add(slab_key)
                rule = OutletTaxRule(
                    client_id=client_id,
                    outlet_id=outlet_id,
                    charge_category=cat_upper,
                    min_amount=min_amt,
                    max_amount=max_amt,
                    gst_rate=Decimal(str(round(item.gst_rate, 2))),
                    sac_code=(item.sac_code or "").strip() or None,
                    description=(item.description or "").strip() or None,
                    is_active=item.is_active,
                )
                db.add(rule)
                new_rules.append(rule)

            await db.commit()
            for r in new_rules:
                await db.refresh(r)
            await db.refresh(settings)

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
                    for r in new_rules
                ],
            )

    @strawberry.mutation
    async def reset_outlet_tax_defaults(self, info: Info) -> TaxConfigGql:
        ctx = get_auth_context(info)
        if not ctx.is_manager:
            raise ValueError("Only managers or owners can reset GST & tax rules.")
        client_id = int(ctx.client_id)
        outlet_id = int(ctx.outlet_id)

        async with AsyncSessionLocal() as db:
            settings, _ = await get_or_init_outlet_tax_config(db, client_id, outlet_id)
            rules = await seed_default_tax_rules(db, client_id, outlet_id, settings.is_specified_premises)
            await db.commit()
            for r in rules:
                await db.refresh(r)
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

    @strawberry.mutation
    async def save_budgets(self, info: Info, input: SaveBudgetsInput) -> bool:
        ctx = get_auth_context(info)
        if not ctx.is_manager:
            raise ValueError("Only managers or owners can save budgets.")
        dim = _norm_dim(input.dimension)
        outlet_id = int(ctx.outlet_id)
        client_id = int(ctx.client_id)
        user_id = int(ctx.user_id) if ctx.user_id else None
        now = datetime.now(timezone.utc)

        async with AsyncSessionLocal() as db:
            for cell in input.cells:
                if cell.month < 1 or cell.month > 12:
                    raise ValueError(f"Invalid budget month: {cell.month}. Must be between 1 and 12.")
                if cell.amount < 0:
                    raise ValueError("Budget amount cannot be negative.")
                stmt = pg_insert(HotelBudget).values(
                    client_id=client_id,
                    outlet_id=outlet_id,
                    fiscal_year=cell.fiscal_year,
                    dimension=dim,
                    item_key=input.item_key,
                    month=cell.month,
                    budget_amount=Decimal(str(round(cell.amount, 2))),
                    updated_by_user_id=user_id,
                    updated_at=now,
                )
                stmt = stmt.on_conflict_do_update(
                    constraint="uq_hotel_budget_cell",
                    set_={
                        "budget_amount": stmt.excluded.budget_amount,
                        "updated_by_user_id": stmt.excluded.updated_by_user_id,
                        "updated_at": stmt.excluded.updated_at,
                    },
                )
                await db.execute(stmt)
            await db.commit()
        return True

    @strawberry.mutation
    async def submit_public_guest_registration(
        self, info: Info, token: str, input: PublicGuestRegistrationInput
    ) -> PublicGuestRegistrationGql:
        await public_token_rate_limiter(info.context.request)
        cleaned = (token or "").strip()
        if not cleaned:
            raise ValueError("Invalid registration link.")

        async with AsyncSessionLocal() as db:
            res = (
                await db.execute(
                    select(Reservation)
                    .options(selectinload(Reservation.guest))
                    .where(Reservation.registration_token == cleaned)
                )
            ).scalar_one_or_none()
            if not res:
                raise ValueError("Registration link not found.")
            if res.status in ("CANCELLED", "NO_SHOW", "CHECKED_OUT"):
                raise ValueError("This reservation is no longer active.")
            if res.registration_token_expires_at and res.registration_token_expires_at < datetime.now(timezone.utc):
                raise ValueError("This registration link has expired.")

            guest = res.guest
            if input.first_name and input.first_name.strip():
                guest.first_name = input.first_name.strip()
            if input.last_name and input.last_name.strip():
                guest.last_name = input.last_name.strip()
            if input.email is not None:
                guest.email = input.email.strip() or None
            if input.date_of_birth:
                try:
                    guest.date_of_birth = date.fromisoformat(input.date_of_birth.strip()[:10])
                except ValueError as exc:
                    raise ValueError("Invalid date of birth format (expected YYYY-MM-DD).") from exc
            if input.gender is not None:
                guest.gender = input.gender.strip().upper() or None
            if input.address_line1 is not None:
                guest.address_line1 = input.address_line1.strip() or None
            if input.city is not None:
                guest.city = input.city.strip() or None
            if input.state is not None:
                guest.state = input.state.strip() or None
            if input.postal_code is not None:
                guest.postal_code = input.postal_code.strip() or None
            if input.nationality and input.nationality.strip():
                guest.nationality = input.nationality.strip()
            if input.purpose_of_visit is not None:
                pv = input.purpose_of_visit.strip().upper() or None
                guest.purpose_of_visit = pv
                res.purpose_of_visit = pv
            if input.id_type is not None:
                guest.id_type = input.id_type.strip().upper() or None
            if input.id_number is not None:
                guest.id_number = input.id_number.strip() or None
            if input.special_preferences is not None:
                guest.special_preferences = input.special_preferences.strip() or None

            res.registration_completed_at = datetime.now(timezone.utc)
            await db.commit()

        return await fetch_public_guest_registration(token)

    @strawberry.mutation
    async def update_outlet_booking_policy(
        self,
        info: Info,
        default_check_in_time: str,
        default_check_out_time: str,
        turnover_buffer_minutes: int,
        early_checkin_grace_mins: Optional[int] = None,
        early_checkin_fee: Optional[float] = None,
        late_checkout_grace_mins: Optional[int] = None,
        late_checkout_fee: Optional[float] = None,
        free_cancel_hours_before: Optional[int] = None,
        cancel_penalty_type: Optional[str] = None,
        cancel_penalty_value: Optional[float] = None,
    ) -> OutletBookingPolicyGql:
        from decimal import Decimal
        from app.models.outlet import Outlet
        from app.services.operations.reservation_service import _parse_time_str

        ctx = get_auth_context(info)
        if not ctx.is_manager:
            raise ValueError("Only managers or owners can update booking time and buffer settings.")
        if not (default_check_in_time or "").strip() or not (default_check_out_time or "").strip():
            raise ValueError("Check-in and check-out times are required (HH:MM).")
        ci_t = _parse_time_str(default_check_in_time, None)
        co_t = _parse_time_str(default_check_out_time, None)
        if ci_t is None or co_t is None:
            raise ValueError("Invalid check-in or check-out time format (expected HH:MM).")
        if cancel_penalty_type is not None:
            norm_penalty = cancel_penalty_type.strip().upper()
            if norm_penalty not in ("NONE", "ONE_NIGHT", "PERCENT", "FIXED"):
                raise ValueError("Invalid cancellation penalty type. Must be NONE, ONE_NIGHT, PERCENT, or FIXED.")
            cancel_penalty_type = norm_penalty
        buf = max(0, min(720, int(turnover_buffer_minutes)))
        async with AsyncSessionLocal() as db:
            outlet = (await db.execute(select(Outlet).where(Outlet.id == int(ctx.outlet_id)))).scalar_one_or_none()
            if not outlet:
                raise ValueError("Outlet not found.")
            outlet.default_check_in_time = ci_t
            outlet.default_check_out_time = co_t
            outlet.turnover_buffer_minutes = buf
            if early_checkin_grace_mins is not None:
                outlet.early_checkin_grace_mins = max(0, int(early_checkin_grace_mins))
            if early_checkin_fee is not None:
                outlet.early_checkin_fee = Decimal(str(max(0.0, early_checkin_fee)))
            if late_checkout_grace_mins is not None:
                outlet.late_checkout_grace_mins = max(0, int(late_checkout_grace_mins))
            if late_checkout_fee is not None:
                outlet.late_checkout_fee = Decimal(str(max(0.0, late_checkout_fee)))
            if free_cancel_hours_before is not None:
                outlet.free_cancel_hours_before = max(0, int(free_cancel_hours_before))
            if cancel_penalty_type is not None:
                outlet.cancel_penalty_type = cancel_penalty_type.upper()
            if cancel_penalty_value is not None:
                outlet.cancel_penalty_value = Decimal(str(max(0.0, cancel_penalty_value)))
            await db.commit()
            await db.refresh(outlet)
        from app.core.redis_client import cache_delete

        await cache_delete(f"outlet:{int(ctx.outlet_id)}:booking_policy")
        return OutletBookingPolicyGql(
            default_check_in_time=ci_t.strftime("%H:%M"),
            default_check_out_time=co_t.strftime("%H:%M"),
            turnover_buffer_minutes=buf,
            early_checkin_grace_mins=int(outlet.early_checkin_grace_mins),
            early_checkin_fee=float(outlet.early_checkin_fee),
            late_checkout_grace_mins=int(outlet.late_checkout_grace_mins),
            late_checkout_fee=float(outlet.late_checkout_fee),
            free_cancel_hours_before=int(outlet.free_cancel_hours_before),
            cancel_penalty_type=str(outlet.cancel_penalty_type),
            cancel_penalty_value=float(outlet.cancel_penalty_value),
        )

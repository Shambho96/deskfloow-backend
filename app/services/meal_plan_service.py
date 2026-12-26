from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.meal_plan import MealPlan, MealPlanRule
from app.services.tax_service import is_outlet_tax_inclusive, resolve_gst_rate


def _money(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def calculate_meal_plan_charges(
    session: AsyncSession,
    outlet_id: int,
    meal_plan_id: int,
    check_in: date,
    check_out: date,
    adults: int,
    children: int,
    room_rate_per_night: Decimal,
) -> Tuple[Optional[str], List[Dict[str, Any]], Decimal, Decimal, Decimal]:
    """Computes itemized meal plan charges + GST for a stay.

    Returns (plan_name, line_items, total_sub, total_tax, total_grand).
    """
    plan = (
        await session.execute(
            select(MealPlan)
            .options(selectinload(MealPlan.rules).selectinload(MealPlanRule.meal_type))
            .where(
                MealPlan.id == meal_plan_id,
                MealPlan.outlet_id == outlet_id,
                MealPlan.is_active == True,
            )
        )
    ).scalar_one_or_none()

    if not plan:
        return None, [], Decimal("0.00"), Decimal("0.00"), Decimal("0.00")

    nights = max(1, (check_out - check_in).days)
    tax_inclusive = await is_outlet_tax_inclusive(session, outlet_id)
    line_items: List[Dict[str, Any]] = []
    total_sub = Decimal("0.00")
    total_tax = Decimal("0.00")

    for rule in plan.rules:
        if not rule.is_active:
            continue
        if rule.valid_from and check_in < rule.valid_from:
            continue
        if rule.valid_to and check_in > rule.valid_to:
            continue

        adult_rate = _money(rule.adult_rate)
        child_rate = _money(rule.child_rate)
        if rule.is_percentage:
            adult_rate = _money(room_rate_per_night * adult_rate / Decimal("100"))
            child_rate = _money(room_rate_per_night * child_rate / Decimal("100"))

        if rule.per_room:
            per_night_charge = adult_rate
        else:
            per_night_charge = _money(adult_rate * max(1, adults) + child_rate * max(0, children))

        if per_night_charge <= Decimal("0.00"):
            continue

        qty = 1 if rule.post_once else nights
        gross_sub = _money(per_night_charge * qty)
        gst_rate = await resolve_gst_rate(session, outlet_id, rule.charge_category, per_night_charge)
        if tax_inclusive and gst_rate > Decimal("0.00"):
            line_sub = _money(gross_sub * Decimal("100") / (Decimal("100") + gst_rate))
            line_tax = _money(gross_sub - line_sub)
            line_total = gross_sub
        else:
            line_sub = gross_sub
            line_tax = _money(line_sub * gst_rate / Decimal("100"))
            line_total = _money(line_sub + line_tax)

        meal_label = rule.meal_type.name if rule.meal_type else "Meal"
        line_items.append(
            {
                "charge_category": rule.charge_category,
                "description": f"{plan.code} · {meal_label} ({qty} {'stay' if rule.post_once else 'night' + ('s' if qty != 1 else '')})",
                "unit_price": per_night_charge,
                "quantity": qty,
                "tax_rate": gst_rate,
                "tax_amount": line_tax,
                "total_amount": line_total,
            }
        )
        total_sub += line_sub
        total_tax += line_tax

    total_sub = _money(total_sub)
    total_tax = _money(total_tax)
    return plan.name, line_items, total_sub, total_tax, _money(total_sub + total_tax)

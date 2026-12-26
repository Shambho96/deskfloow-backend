from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tax import OutletTaxRule, OutletTaxSettings


def money(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


DEFAULT_GOVT_TAX_RULES: List[Dict[str, Any]] = [
    {
        "charge_category": "ROOM_CHARGE",
        "min_amount": Decimal("0.00"),
        "max_amount": Decimal("7500.00"),
        "gst_rate": Decimal("5.00"),
        "sac_code": "996311",
        "description": "Accommodation up to ₹7,500/night",
    },
    {
        "charge_category": "ROOM_CHARGE",
        "min_amount": Decimal("7500.01"),
        "max_amount": None,
        "gst_rate": Decimal("18.00"),
        "sac_code": "996311",
        "description": "Accommodation above ₹7,500/night",
    },
    {
        "charge_category": "FOOD_BEVERAGE",
        "min_amount": None,
        "max_amount": None,
        "gst_rate": Decimal("5.00"),
        "sac_code": "996331",
        "description": "Restaurant & in-room dining (18% if Specified Premises)",
    },
    {
        "charge_category": "LAUNDRY",
        "min_amount": None,
        "max_amount": None,
        "gst_rate": Decimal("18.00"),
        "sac_code": "999712",
        "description": "Laundry & dry cleaning services",
    },
    {
        "charge_category": "SPA",
        "min_amount": None,
        "max_amount": None,
        "gst_rate": Decimal("18.00"),
        "sac_code": "999722",
        "description": "Spa & wellness services",
    },
    {
        "charge_category": "MINIBAR",
        "min_amount": None,
        "max_amount": None,
        "gst_rate": Decimal("18.00"),
        "sac_code": "996331",
        "description": "Minibar & packaged beverages",
    },
    {
        "charge_category": "MISC",
        "min_amount": None,
        "max_amount": None,
        "gst_rate": Decimal("18.00"),
        "sac_code": "999799",
        "description": "Miscellaneous & extra guest services",
    },
]


async def seed_default_tax_rules(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    is_specified_premises: bool = False,
) -> List[OutletTaxRule]:
    await session.execute(delete(OutletTaxRule).where(OutletTaxRule.outlet_id == outlet_id))
    created: List[OutletTaxRule] = []
    for row in DEFAULT_GOVT_TAX_RULES:
        rate = row["gst_rate"]
        if row["charge_category"] == "FOOD_BEVERAGE" and is_specified_premises:
            rate = Decimal("18.00")
        rule = OutletTaxRule(
            client_id=client_id,
            outlet_id=outlet_id,
            charge_category=row["charge_category"],
            min_amount=row["min_amount"],
            max_amount=row["max_amount"],
            gst_rate=rate,
            sac_code=row["sac_code"],
            description=row["description"],
            is_active=True,
        )
        session.add(rule)
        created.append(rule)
    await session.flush()
    return created


async def get_or_init_outlet_tax_config(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
) -> Tuple[OutletTaxSettings, List[OutletTaxRule]]:
    settings = (
        await session.execute(select(OutletTaxSettings).where(OutletTaxSettings.outlet_id == outlet_id))
    ).scalar_one_or_none()

    if not settings:
        settings = OutletTaxSettings(
            client_id=client_id,
            outlet_id=outlet_id,
            is_specified_premises=False,
            show_cgst_sgst_split=True,
            is_tax_inclusive=False,
        )
        session.add(settings)
        await session.flush()
        rules = await seed_default_tax_rules(session, client_id, outlet_id, False)
        await session.commit()
        return settings, rules

    rules = (
        (
            await session.execute(
                select(OutletTaxRule)
                .where(OutletTaxRule.outlet_id == outlet_id, OutletTaxRule.is_active == True)
                .order_by(OutletTaxRule.charge_category, OutletTaxRule.min_amount.nullsfirst(), OutletTaxRule.id)
            )
        )
        .scalars()
        .all()
    )

    if not rules:
        rules = await seed_default_tax_rules(session, client_id, outlet_id, settings.is_specified_premises)
        await session.commit()

    return settings, list(rules)


def _match_rule_rate(rules: List[OutletTaxRule], amount: Optional[Decimal]) -> Optional[Decimal]:
    for rule in rules:
        if amount is None:
            return Decimal(str(rule.gst_rate))
        min_ok = rule.min_amount is None or amount >= Decimal(str(rule.min_amount))
        max_ok = rule.max_amount is None or amount <= Decimal(str(rule.max_amount))
        if min_ok and max_ok:
            return Decimal(str(rule.gst_rate))
    return None


async def resolve_gst_rate(
    session: AsyncSession,
    outlet_id: int,
    charge_category: str,
    unit_amount: Optional[Any] = None,
) -> Decimal:
    cat = (charge_category or "MISC").strip().upper()
    if cat == "OTHER":
        cat = "MISC"
    amt = money(unit_amount) if unit_amount is not None else None

    rules = (
        (
            await session.execute(
                select(OutletTaxRule)
                .where(
                    OutletTaxRule.outlet_id == outlet_id,
                    OutletTaxRule.charge_category == cat,
                    OutletTaxRule.is_active == True,
                )
                .order_by(OutletTaxRule.min_amount.nullsfirst(), OutletTaxRule.id)
            )
        )
        .scalars()
        .all()
    )

    if rules:
        matched = _match_rule_rate(list(rules), amt)
        if matched is not None:
            return matched
        return Decimal(str(rules[0].gst_rate))

    # Fallback to Govt default if outlet hasn't initialized rules yet
    if cat == "ROOM_CHARGE":
        if amt is not None and amt > Decimal("7500.00"):
            return Decimal("18.00")
        return Decimal("5.00")
    if cat == "FOOD_BEVERAGE":
        settings = (
            await session.execute(select(OutletTaxSettings).where(OutletTaxSettings.outlet_id == outlet_id))
        ).scalar_one_or_none()
        return Decimal("18.00") if (settings and settings.is_specified_premises) else Decimal("5.00")
    return Decimal("18.00")


async def is_outlet_tax_inclusive(session: AsyncSession, outlet_id: int) -> bool:
    """Returns True when the outlet has enabled tax-inclusive pricing."""
    val = (
        await session.execute(
            select(OutletTaxSettings.is_tax_inclusive).where(OutletTaxSettings.outlet_id == outlet_id)
        )
    ).scalar_one_or_none()
    return bool(val)


async def compute_room_charges_for_outlet(
    session: AsyncSession,
    outlet_id: int,
    rate_per_night: Any,
    nights: int,
    is_hourly: bool = False,
) -> Tuple[Decimal, Decimal, Decimal, Decimal]:
    """Resolves outlet-configured GST slab and returns (total_room_charges, tax_rate, tax_amount, grand_total)."""
    rate = money(rate_per_night)
    total = money(rate * nights)
    # Under Indian GST, accommodation slab is based on the single-day room tariff (so hourly stays check max(rate, total))
    slab_basis = max(rate, total) if is_hourly else rate
    tax_rate = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", slab_basis)
    if await is_outlet_tax_inclusive(session, outlet_id):
        base = money(total * Decimal("100") / (Decimal("100") + tax_rate)) if tax_rate > 0 else total
        tax = money(total - base)
        return base, tax_rate, tax, total
    tax = money(total * tax_rate / Decimal("100"))
    return total, tax_rate, tax, money(total + tax)

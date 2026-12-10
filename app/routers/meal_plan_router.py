from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import UserContext
from app.core.dependencies import get_current_user_context
from app.db.session import get_db
from app.models.meal_plan import MealPlan, MealPlanRule, MealType

router = APIRouter(prefix="/api/v1/meal-plans", tags=["Meal Plans & Pricing"])


class MealTypeOut(BaseModel):
    id: int
    code: str
    name: str
    defaultChargeCategory: str


class MealPlanOut(BaseModel):
    id: int
    code: str
    name: str
    description: Optional[str] = None


class MealPlanRuleOut(BaseModel):
    id: int
    mealPlanCode: str
    mealTypeCode: str
    validFrom: Optional[str] = None
    validTo: Optional[str] = None
    chargeCategory: str
    adultRate: float
    youthRate: float
    childRate: float
    postNextDay: bool
    perRoom: bool
    isPercentage: bool
    postOnce: bool
    currency: str


class MealPlansConfigResponse(BaseModel):
    mealTypes: List[MealTypeOut]
    mealPlans: List[MealPlanOut]
    rules: List[MealPlanRuleOut]


class MealTypeIn(BaseModel):
    code: str = Field(min_length=1, max_length=30)
    name: str = Field(min_length=1, max_length=100)
    defaultChargeCategory: str = "FOOD_BEVERAGE"


class MealPlanIn(BaseModel):
    code: str = Field(min_length=1, max_length=30)
    name: str = Field(min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=255)


class MealPlanRuleIn(BaseModel):
    mealPlanCode: str
    mealTypeCode: str
    validFrom: Optional[str] = None
    validTo: Optional[str] = None
    chargeCategory: str = "FOOD_BEVERAGE"
    adultRate: float = Field(ge=0, default=0)
    youthRate: float = Field(ge=0, default=0)
    childRate: float = Field(ge=0, default=0)
    postNextDay: bool = False
    perRoom: bool = False
    isPercentage: bool = False
    postOnce: bool = False
    currency: str = "INR"


class SyncMealPlansRequest(BaseModel):
    mealTypes: List[MealTypeIn]
    mealPlans: List[MealPlanIn]
    rules: List[MealPlanRuleIn]


def _parse_optional_date(raw: Optional[str]) -> Optional[date]:
    if not raw or not raw.strip():
        return None
    return date.fromisoformat(raw.strip()[:10])


async def _serialize_outlet_meal_plans(db: AsyncSession, outlet_id: int) -> MealPlansConfigResponse:
    mtypes = (
        (
            await db.execute(
                select(MealType)
                .where(MealType.outlet_id == outlet_id, MealType.is_active == True)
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
                .where(MealPlan.outlet_id == outlet_id, MealPlan.is_active == True)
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
                .where(MealPlanRule.outlet_id == outlet_id, MealPlanRule.is_active == True)
                .order_by(MealPlanRule.id)
            )
        )
        .scalars()
        .all()
    )

    plan_by_id = {p.id: p.code for p in mplans}
    type_by_id = {t.id: t.code for t in mtypes}

    return MealPlansConfigResponse(
        mealTypes=[
            MealTypeOut(
                id=int(t.id),
                code=t.code,
                name=t.name,
                defaultChargeCategory=t.default_charge_category,
            )
            for t in mtypes
        ],
        mealPlans=[
            MealPlanOut(
                id=int(p.id),
                code=p.code,
                name=p.name,
                description=p.description,
            )
            for p in mplans
        ],
        rules=[
            MealPlanRuleOut(
                id=int(r.id),
                mealPlanCode=plan_by_id.get(r.meal_plan_id, ""),
                mealTypeCode=type_by_id.get(r.meal_type_id, ""),
                validFrom=r.valid_from.isoformat() if r.valid_from else None,
                validTo=r.valid_to.isoformat() if r.valid_to else None,
                chargeCategory=r.charge_category,
                adultRate=float(r.adult_rate),
                youthRate=float(r.youth_rate),
                childRate=float(r.child_rate),
                postNextDay=r.post_next_day,
                perRoom=r.per_room,
                isPercentage=r.is_percentage,
                postOnce=r.post_once,
                currency=r.currency,
            )
            for r in mrules
            if r.meal_plan_id in plan_by_id and r.meal_type_id in type_by_id
        ],
    )


@router.get("", response_model=MealPlansConfigResponse)
async def get_meal_plans_config(
    ctx: UserContext = Depends(get_current_user_context),
    db: AsyncSession = Depends(get_db),
):
    return await _serialize_outlet_meal_plans(db, int(ctx.outlet_id))


@router.put("/sync", response_model=MealPlansConfigResponse)
async def sync_meal_plans_config(
    payload: SyncMealPlansRequest,
    ctx: UserContext = Depends(get_current_user_context),
    db: AsyncSession = Depends(get_db),
):
    if not ctx.is_manager:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only managers or owners can configure meal plans.",
        )

    client_id = int(ctx.client_id)
    outlet_id = int(ctx.outlet_id)

    # 1. Upsert MealTypes
    existing_types = {
        t.code: t for t in (await db.execute(select(MealType).where(MealType.outlet_id == outlet_id))).scalars().all()
    }
    keep_type_codes = set()
    type_map: Dict[str, MealType] = {}
    for mt_in in payload.mealTypes:
        code = mt_in.code.strip().upper().replace(" ", "_")
        keep_type_codes.add(code)
        obj = existing_types.get(code)
        if obj:
            obj.name = mt_in.name.strip()
            obj.default_charge_category = mt_in.defaultChargeCategory.strip().upper()
            obj.is_active = True
        else:
            obj = MealType(
                client_id=client_id,
                outlet_id=outlet_id,
                code=code,
                name=mt_in.name.strip(),
                default_charge_category=mt_in.defaultChargeCategory.strip().upper(),
                is_active=True,
            )
            db.add(obj)
        type_map[code] = obj

    for code, obj in existing_types.items():
        if code not in keep_type_codes:
            obj.is_active = False

    # 2. Upsert MealPlans
    existing_plans = {
        p.code: p for p in (await db.execute(select(MealPlan).where(MealPlan.outlet_id == outlet_id))).scalars().all()
    }
    keep_plan_codes = set()
    plan_map: Dict[str, MealPlan] = {}
    for mp_in in payload.mealPlans:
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

    # 3. Replace active MealPlanRules for this outlet
    await db.execute(delete(MealPlanRule).where(MealPlanRule.outlet_id == outlet_id))
    for r_in in payload.rules:
        plan_code = r_in.mealPlanCode.strip().upper().replace(" ", "_")
        type_code = r_in.mealTypeCode.strip().upper().replace(" ", "_")
        mp = plan_map.get(plan_code)
        mt = type_map.get(type_code)
        if not mp or not mt:
            continue
        db.add(
            MealPlanRule(
                client_id=client_id,
                outlet_id=outlet_id,
                meal_plan_id=mp.id,
                meal_type_id=mt.id,
                valid_from=_parse_optional_date(r_in.validFrom),
                valid_to=_parse_optional_date(r_in.validTo),
                charge_category=r_in.chargeCategory.strip().upper(),
                adult_rate=Decimal(str(round(r_in.adultRate, 2))),
                youth_rate=Decimal(str(round(r_in.youthRate, 2))),
                child_rate=Decimal(str(round(r_in.childRate, 2))),
                post_next_day=r_in.postNextDay,
                per_room=r_in.perRoom,
                is_percentage=r_in.isPercentage,
                post_once=r_in.postOnce,
                currency=r_in.currency.strip().upper() or "INR",
                is_active=True,
            )
        )

    await db.commit()
    return await _serialize_outlet_meal_plans(db, outlet_id)

from decimal import Decimal
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import UserContext
from app.core.dependencies import get_current_user_context
from app.db.session import get_db
from app.models.tax import OutletTaxRule
from app.services.tax_service import get_or_init_outlet_tax_config, seed_default_tax_rules

router = APIRouter(prefix="/api/v1/tax-rules", tags=["Taxes & GST"])


class OutletTaxSettingsOut(BaseModel):
    gstin: Optional[str] = None
    legalName: Optional[str] = None
    stateName: Optional[str] = None
    isSpecifiedPremises: bool = False
    showCgstSgstSplit: bool = True
    isTaxInclusive: bool = False


class OutletTaxRuleOut(BaseModel):
    id: int
    chargeCategory: str
    minAmount: Optional[float] = None
    maxAmount: Optional[float] = None
    gstRate: float
    sacCode: Optional[str] = None
    description: Optional[str] = None
    isActive: bool = True


class TaxConfigResponse(BaseModel):
    settings: OutletTaxSettingsOut
    rules: List[OutletTaxRuleOut]


class TaxRuleInput(BaseModel):
    chargeCategory: str
    minAmount: Optional[float] = None
    maxAmount: Optional[float] = None
    gstRate: float = Field(ge=0, le=50)
    sacCode: Optional[str] = Field(default=None, max_length=20)
    description: Optional[str] = Field(default=None, max_length=160)
    isActive: bool = True


class UpdateTaxConfigRequest(BaseModel):
    gstin: Optional[str] = Field(default=None, max_length=20)
    legalName: Optional[str] = Field(default=None, max_length=200)
    stateName: Optional[str] = Field(default=None, max_length=100)
    isSpecifiedPremises: bool = False
    showCgstSgstSplit: bool = True
    isTaxInclusive: bool = False
    rules: List[TaxRuleInput]


def _serialize(settings, rules: List[OutletTaxRule]) -> TaxConfigResponse:
    return TaxConfigResponse(
        settings=OutletTaxSettingsOut(
            gstin=settings.gstin,
            legalName=settings.legal_name,
            stateName=settings.state_name,
            isSpecifiedPremises=settings.is_specified_premises,
            showCgstSgstSplit=settings.show_cgst_sgst_split,
            isTaxInclusive=settings.is_tax_inclusive,
        ),
        rules=[
            OutletTaxRuleOut(
                id=int(r.id),
                chargeCategory=r.charge_category,
                minAmount=float(r.min_amount) if r.min_amount is not None else None,
                maxAmount=float(r.max_amount) if r.max_amount is not None else None,
                gstRate=float(r.gst_rate),
                sacCode=r.sac_code,
                description=r.description,
                isActive=r.is_active,
            )
            for r in rules
        ],
    )


@router.get("", response_model=TaxConfigResponse)
async def get_outlet_tax_config(
    ctx: UserContext = Depends(get_current_user_context),
    db: AsyncSession = Depends(get_db),
):
    settings, rules = await get_or_init_outlet_tax_config(db, int(ctx.client_id), int(ctx.outlet_id))
    return _serialize(settings, rules)


@router.put("", response_model=TaxConfigResponse)
async def update_outlet_tax_config(
    payload: UpdateTaxConfigRequest,
    ctx: UserContext = Depends(get_current_user_context),
    db: AsyncSession = Depends(get_db),
):
    if not ctx.is_manager:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only managers or owners can update GST & tax rules.",
        )

    client_id = int(ctx.client_id)
    outlet_id = int(ctx.outlet_id)
    settings, _ = await get_or_init_outlet_tax_config(db, client_id, outlet_id)

    settings.gstin = (payload.gstin or "").strip().upper() or None
    settings.legal_name = (payload.legalName or "").strip() or None
    settings.state_name = (payload.stateName or "").strip() or None
    settings.is_specified_premises = payload.isSpecifiedPremises
    settings.show_cgst_sgst_split = payload.showCgstSgstSplit
    settings.is_tax_inclusive = payload.isTaxInclusive

    await db.execute(delete(OutletTaxRule).where(OutletTaxRule.outlet_id == outlet_id))
    new_rules: List[OutletTaxRule] = []
    for item in payload.rules:
        rule = OutletTaxRule(
            client_id=client_id,
            outlet_id=outlet_id,
            charge_category=item.chargeCategory.strip().upper(),
            min_amount=Decimal(str(item.minAmount)) if item.minAmount is not None else None,
            max_amount=Decimal(str(item.maxAmount)) if item.maxAmount is not None else None,
            gst_rate=Decimal(str(round(item.gstRate, 2))),
            sac_code=(item.sacCode or "").strip() or None,
            description=(item.description or "").strip() or None,
            is_active=item.isActive,
        )
        db.add(rule)
        new_rules.append(rule)

    await db.commit()
    for r in new_rules:
        await db.refresh(r)
    await db.refresh(settings)
    return _serialize(settings, new_rules)


@router.post("/reset-govt-defaults", response_model=TaxConfigResponse)
async def reset_to_govt_defaults(
    ctx: UserContext = Depends(get_current_user_context),
    db: AsyncSession = Depends(get_db),
):
    if not ctx.is_manager:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only managers or owners can reset GST & tax rules.",
        )

    client_id = int(ctx.client_id)
    outlet_id = int(ctx.outlet_id)
    settings, _ = await get_or_init_outlet_tax_config(db, client_id, outlet_id)
    rules = await seed_default_tax_rules(db, client_id, outlet_id, settings.is_specified_premises)
    await db.commit()
    for r in rules:
        await db.refresh(r)
    return _serialize(settings, rules)

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import and_, extract, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import UserContext
from app.core.dependencies import get_current_user_context
from app.db.session import get_db
from app.models.budget import HotelBudget
from app.models.folio import FolioLineItem
from app.models.reservation import Reservation
from app.models.room_category import RoomCategory

router = APIRouter(prefix="/api/v1/budgets", tags=["Hotel Budgets"])

VALID_DIMENSIONS = {"OCCUPANCY", "REVENUE", "MARKET_SEGMENT", "COVERS"}

FISCAL_MONTHS: List[Tuple[int, str, int]] = [
    # (calendar_month, label, year_offset_from_fiscal_year)
    (4, "April", 0),
    (5, "May", 0),
    (6, "June", 0),
    (7, "July", 0),
    (8, "August", 0),
    (9, "September", 0),
    (10, "October", 0),
    (11, "November", 0),
    (12, "December", 0),
    (1, "January", 1),
    (2, "February", 1),
    (3, "March", 1),
]

SYSTEM_REVENUE_ITEMS = [
    ("ROOM_CHARGE", "Room Tariff & Stay"),
    ("FOOD_BEVERAGE", "Food & Beverage"),
    ("LAUNDRY", "Laundry & Dry Cleaning"),
    ("MINIBAR", "Minibar & In-Room"),
    ("SPA", "Spa & Wellness"),
    ("MISC", "Miscellaneous & Extras"),
]

SYSTEM_MARKET_ITEMS = [
    ("WALKIN", "Walk-In"),
    ("WEBSITE", "Website Direct"),
    ("DIRECT", "Direct Phone / Desk"),
    ("WHATSAPP", "WhatsApp Booking"),
    ("OTHER", "Other / OTA"),
]

SYSTEM_COVERS_ITEMS = [
    ("ALL_COVERS", "Total Guest Covers"),
    ("BREAKFAST", "Breakfast Covers"),
    ("LUNCH", "Lunch Covers"),
    ("DINNER", "Dinner Covers"),
]


class BudgetItemOut(BaseModel):
    code: str
    label: str


class BudgetMonthRowOut(BaseModel):
    month: int
    monthName: str
    calendarYear: int
    lastYearBudget: float = 0.0
    lastYearActual: float = 0.0
    currentYearBudget: float = 0.0
    currentYearActual: float = 0.0
    nextYearBudget: float = 0.0


class BudgetMatrixResponse(BaseModel):
    dimension: str
    itemKey: str
    fiscalYear: int
    rows: List[BudgetMonthRowOut]


class BudgetCellInput(BaseModel):
    fiscalYear: int
    month: int = Field(ge=1, le=12)
    amount: float = Field(ge=0)


class SaveBudgetsRequest(BaseModel):
    dimension: str
    itemKey: str
    cells: List[BudgetCellInput]


def _norm_dim(dimension: str) -> str:
    d = (dimension or "REVENUE").strip().upper()
    if d not in VALID_DIMENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid budget dimension: {dimension}",
        )
    return d


@router.get("/items", response_model=List[BudgetItemOut])
async def get_budget_items(
    dimension: str = Query("REVENUE"),
    ctx: UserContext = Depends(get_current_user_context),
    db: AsyncSession = Depends(get_db),
):
    dim = _norm_dim(dimension)
    outlet_id = int(ctx.outlet_id)
    items: List[BudgetItemOut] = []

    if dim == "REVENUE":
        items.extend(BudgetItemOut(code=code, label=label) for code, label in SYSTEM_REVENUE_ITEMS)
    elif dim == "MARKET_SEGMENT":
        items.extend(BudgetItemOut(code=code, label=label) for code, label in SYSTEM_MARKET_ITEMS)
    elif dim == "COVERS":
        items.extend(BudgetItemOut(code=code, label=label) for code, label in SYSTEM_COVERS_ITEMS)
    elif dim == "OCCUPANCY":
        items.append(BudgetItemOut(code="ALL_ROOMS", label="Total Hotel Occupancy (Room Nights)"))
        cats = (
            (
                await db.execute(
                    select(RoomCategory)
                    .where(RoomCategory.outlet_id == outlet_id, RoomCategory.is_active == True)
                    .order_by(RoomCategory.id)
                )
            )
            .scalars()
            .all()
        )
        for cat in cats:
            items.append(
                BudgetItemOut(
                    code=f"CAT_{cat.id}",
                    label=f"{cat.name} (Room Nights)",
                )
            )

    return items


async def _compute_actuals_by_year_month(
    db: AsyncSession,
    outlet_id: int,
    dim: str,
    item_key: str,
    start_date: date,
    end_date: date,
) -> Dict[Tuple[int, int], float]:
    """Computes live actuals keyed by (calendar_year, calendar_month)."""
    actuals: Dict[Tuple[int, int], float] = {}

    if dim == "REVENUE":
        stmt = (
            select(
                extract("year", FolioLineItem.posted_at).label("yr"),
                extract("month", FolioLineItem.posted_at).label("mo"),
                func.coalesce(func.sum(FolioLineItem.total_amount), 0).label("amt"),
            )
            .where(
                FolioLineItem.outlet_id == outlet_id,
                FolioLineItem.charge_category == item_key,
                FolioLineItem.posted_at >= datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc),
                FolioLineItem.posted_at < datetime.combine(end_date, datetime.min.time(), tzinfo=timezone.utc),
            )
            .group_by("yr", "mo")
        )
        for yr, mo, amt in (await db.execute(stmt)).all():
            actuals[(int(yr), int(mo))] = float(amt or 0)

    elif dim == "MARKET_SEGMENT":
        stmt = (
            select(
                extract("year", Reservation.check_in_date).label("yr"),
                extract("month", Reservation.check_in_date).label("mo"),
                func.coalesce(func.sum(Reservation.total_room_charges), 0).label("amt"),
            )
            .where(
                Reservation.outlet_id == outlet_id,
                Reservation.booking_source == item_key,
                Reservation.status.in_(["CHECKED_IN", "CHECKED_OUT"]),
                Reservation.check_in_date >= start_date,
                Reservation.check_in_date < end_date,
            )
            .group_by("yr", "mo")
        )
        for yr, mo, amt in (await db.execute(stmt)).all():
            actuals[(int(yr), int(mo))] = float(amt or 0)

    elif dim == "OCCUPANCY":
        stmt = select(
            Reservation.check_in_date,
            Reservation.check_out_date,
            Reservation.category_id,
        ).where(
            Reservation.outlet_id == outlet_id,
            Reservation.status.in_(["CHECKED_IN", "CHECKED_OUT"]),
            Reservation.check_in_date < end_date,
            Reservation.check_out_date > start_date,
        )
        if item_key.startswith("CAT_"):
            try:
                cat_id = int(item_key.split("_", 1)[1])
                stmt = stmt.where(Reservation.category_id == cat_id)
            except ValueError:
                return actuals
        elif item_key != "ALL_ROOMS":
            return actuals

        for ci, co, _ in (await db.execute(stmt)).all():
            curr = max(ci, start_date)
            stop = min(co, end_date)
            while curr < stop:
                key = (curr.year, curr.month)
                actuals[key] = actuals.get(key, 0.0) + 1.0
                curr = date.fromordinal(curr.toordinal() + 1)

    elif dim == "COVERS" and item_key == "ALL_COVERS":
        stmt = (
            select(
                extract("year", Reservation.check_in_date).label("yr"),
                extract("month", Reservation.check_in_date).label("mo"),
                func.coalesce(func.sum(Reservation.adults_count + Reservation.children_count), 0).label("cnt"),
            )
            .where(
                Reservation.outlet_id == outlet_id,
                Reservation.status.in_(["CHECKED_IN", "CHECKED_OUT"]),
                Reservation.check_in_date >= start_date,
                Reservation.check_in_date < end_date,
            )
            .group_by("yr", "mo")
        )
        for yr, mo, cnt in (await db.execute(stmt)).all():
            actuals[(int(yr), int(mo))] = float(cnt or 0)

    return actuals


@router.get("/matrix", response_model=BudgetMatrixResponse)
async def get_budget_matrix(
    dimension: str = Query("REVENUE"),
    item_key: str = Query("ROOM_CHARGE"),
    fiscal_year: int = Query(2026),
    ctx: UserContext = Depends(get_current_user_context),
    db: AsyncSession = Depends(get_db),
):
    dim = _norm_dim(dimension)
    outlet_id = int(ctx.outlet_id)
    years = [fiscal_year - 1, fiscal_year, fiscal_year + 1]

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

    rows: List[BudgetMonthRowOut] = []
    for mo, mo_name, yr_offset in FISCAL_MONTHS:
        rows.append(
            BudgetMonthRowOut(
                month=mo,
                monthName=mo_name,
                calendarYear=fiscal_year + yr_offset,
                lastYearBudget=budget_map.get((fiscal_year - 1, mo), 0.0),
                lastYearActual=actual_map.get((fiscal_year - 1 + yr_offset, mo), 0.0),
                currentYearBudget=budget_map.get((fiscal_year, mo), 0.0),
                currentYearActual=actual_map.get((fiscal_year + yr_offset, mo), 0.0),
                nextYearBudget=budget_map.get((fiscal_year + 1, mo), 0.0),
            )
        )

    return BudgetMatrixResponse(
        dimension=dim,
        itemKey=item_key,
        fiscalYear=fiscal_year,
        rows=rows,
    )


@router.post("/save")
async def save_budgets(
    payload: SaveBudgetsRequest,
    ctx: UserContext = Depends(get_current_user_context),
    db: AsyncSession = Depends(get_db),
):
    if not ctx.is_manager:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only managers or owners can save budgets.",
        )
    dim = _norm_dim(payload.dimension)
    outlet_id = int(ctx.outlet_id)
    client_id = int(ctx.client_id)
    user_id = int(ctx.user_id) if ctx.user_id else None
    now = datetime.now(timezone.utc)

    for cell in payload.cells:
        stmt = pg_insert(HotelBudget).values(
            client_id=client_id,
            outlet_id=outlet_id,
            fiscal_year=cell.fiscalYear,
            dimension=dim,
            item_key=payload.itemKey,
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
    return {"status": "saved", "count": len(payload.cells)}

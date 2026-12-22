from typing import List, Optional

import strawberry

# ─── Meal Plans ────────────────────────────────────────────────────────────────


@strawberry.type
class MealTypeGql:
    id: int
    code: str
    name: str
    default_charge_category: str


@strawberry.type
class MealPlanGql:
    id: int
    code: str
    name: str
    description: Optional[str] = None


@strawberry.type
class MealPlanRuleGql:
    id: int
    meal_plan_code: str
    meal_type_code: str
    valid_from: Optional[str] = None
    valid_to: Optional[str] = None
    charge_category: str
    adult_rate: float
    youth_rate: float
    child_rate: float
    post_next_day: bool
    per_room: bool
    is_percentage: bool
    post_once: bool
    currency: str


@strawberry.type
class MealPlansConfigGql:
    meal_types: List[MealTypeGql]
    meal_plans: List[MealPlanGql]
    rules: List[MealPlanRuleGql]


@strawberry.input
class MealTypeInput:
    code: str
    name: str
    default_charge_category: str = "FOOD_BEVERAGE"


@strawberry.input
class MealPlanInput:
    code: str
    name: str
    description: Optional[str] = None


@strawberry.input
class MealPlanRuleInput:
    meal_plan_code: str
    meal_type_code: str
    valid_from: Optional[str] = None
    valid_to: Optional[str] = None
    charge_category: str = "FOOD_BEVERAGE"
    adult_rate: float = 0.0
    youth_rate: float = 0.0
    child_rate: float = 0.0
    post_next_day: bool = False
    per_room: bool = False
    is_percentage: bool = False
    post_once: bool = False
    currency: str = "INR"


@strawberry.input
class SyncMealPlansInput:
    meal_types: List[MealTypeInput]
    meal_plans: List[MealPlanInput]
    rules: List[MealPlanRuleInput]


# ─── Taxes & GST ───────────────────────────────────────────────────────────────


@strawberry.type
class OutletTaxSettingsGql:
    gstin: Optional[str] = None
    legal_name: Optional[str] = None
    state_name: Optional[str] = None
    is_specified_premises: bool = False
    show_cgst_sgst_split: bool = True
    is_tax_inclusive: bool = False


@strawberry.type
class OutletTaxRuleGql:
    id: int
    charge_category: str
    min_amount: Optional[float] = None
    max_amount: Optional[float] = None
    gst_rate: float
    sac_code: Optional[str] = None
    description: Optional[str] = None
    is_active: bool = True


@strawberry.type
class TaxConfigGql:
    settings: OutletTaxSettingsGql
    rules: List[OutletTaxRuleGql]


@strawberry.input
class TaxRuleInput:
    charge_category: str
    min_amount: Optional[float] = None
    max_amount: Optional[float] = None
    gst_rate: float
    sac_code: Optional[str] = None
    description: Optional[str] = None
    is_active: bool = True


@strawberry.input
class UpdateTaxConfigInput:
    gstin: Optional[str] = None
    legal_name: Optional[str] = None
    state_name: Optional[str] = None
    is_specified_premises: bool = False
    show_cgst_sgst_split: bool = True
    is_tax_inclusive: bool = False
    rules: List[TaxRuleInput]


# ─── Budgets & Forecasting ─────────────────────────────────────────────────────


@strawberry.type
class BudgetItemGql:
    code: str
    label: str


@strawberry.type
class BudgetMonthRowGql:
    month: int
    month_name: str
    calendar_year: int
    last_year_budget: float = 0.0
    last_year_actual: float = 0.0
    current_year_budget: float = 0.0
    current_year_actual: float = 0.0
    next_year_budget: float = 0.0


@strawberry.type
class BudgetMatrixGql:
    dimension: str
    item_key: str
    fiscal_year: int
    rows: List[BudgetMonthRowGql]


@strawberry.input
class BudgetCellInput:
    fiscal_year: int
    month: int
    amount: float


@strawberry.input
class SaveBudgetsInput:
    dimension: str
    item_key: str
    cells: List[BudgetCellInput]


# ─── Public Guest Registration ────────────────────────────────────────────────


@strawberry.type
class PublicGuestRegistrationGql:
    reservation_code: str
    hotel_name: str
    check_in_date: str
    check_out_date: str
    room_number: Optional[str] = None
    category_name: str
    first_name: str
    last_name: str
    phone: str
    email: Optional[str] = None
    date_of_birth: Optional[str] = None
    gender: Optional[str] = None
    address_line1: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    postal_code: Optional[str] = None
    nationality: str = "Indian"
    purpose_of_visit: Optional[str] = None
    id_type: Optional[str] = None
    id_number: Optional[str] = None
    special_preferences: Optional[str] = None
    is_completed: bool = False
    completed_at: Optional[str] = None


@strawberry.input
class PublicGuestRegistrationInput:
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    email: Optional[str] = None
    date_of_birth: Optional[str] = None
    gender: Optional[str] = None
    address_line1: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    postal_code: Optional[str] = None
    nationality: Optional[str] = None
    purpose_of_visit: Optional[str] = None
    id_type: Optional[str] = None
    id_number: Optional[str] = None
    special_preferences: Optional[str] = None


@strawberry.type
class StandardReportResultGql:
    report_code: str
    columns: List[str]
    rows: List[List[str]]
    summary: List[str]


@strawberry.type
class OutletBookingPolicyGql:
    default_check_in_time: str
    default_check_out_time: str
    turnover_buffer_minutes: int
    early_checkin_grace_mins: int = 60
    early_checkin_fee: float = 0.0
    late_checkout_grace_mins: int = 60
    late_checkout_fee: float = 0.0
    free_cancel_hours_before: int = 24
    cancel_penalty_type: str = "NONE"
    cancel_penalty_value: float = 0.0

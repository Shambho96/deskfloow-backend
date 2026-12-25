import strawberry
from app.graphql.types.reporting_types import JSON
from enum import Enum
from typing import Optional, List
from datetime import date

from app.graphql.types.room_types import BuildingPayloadType


@strawberry.enum
class BookingSourceEnum(str, Enum):
    WALKIN = "WALKIN"
    DIRECT = "DIRECT"
    WHATSAPP = "WHATSAPP"
    WEBSITE = "WEBSITE"
    OTHER = "OTHER"
    BOOKING_COM = "BOOKING_COM"
    MMT = "MMT"
    GOIBIBO = "GOIBIBO"
    AGODA = "AGODA"
    AIRBNB = "AIRBNB"


@strawberry.enum
class ReservationStatusEnum(str, Enum):
    RESERVED = "RESERVED"
    CHECKED_IN = "CHECKED_IN"
    CHECKED_OUT = "CHECKED_OUT"
    CANCELLED = "CANCELLED"
    NO_SHOW = "NO_SHOW"
    WAITLISTED = "WAITLISTED"


@strawberry.enum
class PaymentMethodEnum(str, Enum):
    CASH = "CASH"
    CREDIT_CARD = "CREDIT_CARD"
    DEBIT_CARD = "DEBIT_CARD"
    UPI_QR = "UPI_QR"
    BANK_TRANSFER = "BANK_TRANSFER"


@strawberry.type
class GuestType:
    id: int
    first_name: str
    last_name: str
    phone: str
    email: Optional[str] = None
    id_type: Optional[str] = None
    id_number: Optional[str] = None
    vip_status: str = "STANDARD"
    nationality: str = "Indian"
    booking_source: Optional[str] = None
    special_requests: List[str] = strawberry.field(default_factory=list)
    date_of_birth: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    purpose_of_visit: Optional[str] = None
    is_blacklisted: bool = False
    blacklist_reason: Optional[str] = None

    @strawberry.field
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()


@strawberry.type
class FolioLineItemType:
    id: int
    charge_category: str
    description: str
    unit_price: float
    quantity: int
    tax_rate: float
    tax_amount: float
    total_amount: float
    posted_at: str


@strawberry.type
class FolioPaymentType:
    id: int
    amount: float
    payment_method: str
    transaction_ref: Optional[str] = None
    status: str
    receipt_number: Optional[str] = None
    payment_date: str


@strawberry.type
class GuestFolioType:
    id: int
    folio_number: str
    reservation_id: int
    status: str
    subtotal: float
    tax_total: float
    grand_total: float
    paid_amount: float
    balance_due: float
    refund_due: float = 0.0
    discount_amount: float = 0.0
    discount_reason: Optional[str] = None
    folio_type: str = "PERSONAL"
    company_name: Optional[str] = None
    company_gstin: Optional[str] = None
    line_items: List[FolioLineItemType]
    payments: List[FolioPaymentType]


@strawberry.type
class ReservationType:
    id: int
    reservation_code: str
    room_id: Optional[int] = None
    room_number: Optional[str] = None
    category_id: int
    category_name: str
    check_in_date: str
    check_out_date: str
    check_in_time: str = "12:00"
    check_out_time: str = "11:00"
    is_hourly_booking: bool = False
    booked_hours: Optional[int] = None
    actual_check_in_time: Optional[str] = None
    actual_check_out_time: Optional[str] = None
    eta: Optional[str] = None
    status: ReservationStatusEnum
    booking_source: BookingSourceEnum
    purpose_of_visit: Optional[str] = None
    adults_count: int
    children_count: int
    special_requests: List[str] = strawberry.field(default_factory=list)
    reservation_notes: Optional[str] = None
    rate_per_night: float
    total_room_charges: float
    tax_amount: float
    grand_total: float
    paid_amount: float
    balance_due: float
    guest: GuestType
    is_overstay: bool = False
    cancellation_reason: Optional[str] = None
    cancelled_at: Optional[str] = None
    cancellation_fee: Optional[float] = None
    refund_amount: Optional[float] = None
    refund_status: Optional[str] = None
    cancellation_policy_applied: Optional[str] = None
    registration_token: Optional[str] = None
    pos_order_token: Optional[str] = None
    registration_completed_at: Optional[str] = None
    is_profile_complete: bool = False
    meal_plan_id: Optional[int] = None
    meal_charges_total: float = 0.0
    is_shared_booking: bool = False
    ota_booking_ref: Optional[str] = None
    ota_commission_pct: Optional[float] = None
    is_prepaid_by_ota: bool = False
    guest_name_snapshot: Optional[str] = None
    group_id: Optional[int] = None


@strawberry.type
class AvailableRoomType:
    room_id: int
    room_number: str
    category_id: Optional[int] = None
    category_name: str
    floor_id: int
    room_status: str
    effective_price: float
    is_available: bool
    is_ready: bool
    reason: str
    is_shared_room: bool = False
    bed_capacity: int = 1
    active_occupancy_count: int = 0
    floor_number: Optional[int] = None
    floor_name: Optional[str] = None


@strawberry.type
class RoomChangeQuoteType:
    reservation_id: int
    target_room_id: int
    target_room_number: str
    current_category_id: int
    current_category_name: str
    target_category_id: int
    target_category_name: str
    category_changed: bool
    nights: int
    current_rate: float
    new_rate: float
    current_total: float
    new_total: float
    difference: float
    requires_confirmation: bool
    past_nights: int = 0
    remaining_nights: int = 0
    is_hourly: bool = False


@strawberry.type
class ReservationAuditEntryType:
    id: int
    action: str
    notes: Optional[str] = None
    old_state: Optional[JSON] = None
    new_state: Optional[JSON] = None
    performed_by_user_id: Optional[int] = None
    performed_by_name: Optional[str] = None
    created_at: str


@strawberry.type
class OperationsBoardRoomType:
    id: int
    room_number: str
    floor_id: int
    building_id: Optional[int] = None
    category_name: str
    effective_price: float
    computed_status: str  # AVAILABLE, RESERVED, OCCUPIED, OOO
    room_status: Optional[str] = None  # Physical room status: AVAILABLE, OCCUPIED, CLEANING, MAINTENANCE
    active_reservation: Optional[ReservationType] = None
    active_reservations: List[ReservationType] = strawberry.field(default_factory=list)
    is_shared_room: bool = False
    bed_capacity: int = 1
    active_occupancy_count: int = 0
    floor_number: Optional[int] = None
    floor_name: Optional[str] = None


@strawberry.type
class OccupancySummaryType:
    total_rooms: int
    available_rooms: int
    reserved_rooms: int
    occupied_rooms: int
    ooo_rooms: int
    booked_count: int
    occupancy_percentage: float
    cleaning_rooms: int = 0


@strawberry.type
class OperationsBoardPayload:
    date: str
    summary: OccupancySummaryType
    buildings: List[BuildingPayloadType]
    rooms: List[OperationsBoardRoomType]
    filtered_total_count: Optional[int] = None


@strawberry.type
class OperationsKanbanPayload:
    arrivals: List[ReservationType]
    in_house: List[ReservationType]
    departures: List[ReservationType]
    settled: List[ReservationType]


@strawberry.type
class OperationsTapeChartPayload:
    start_date: str
    days_count: int
    rooms: List[OperationsBoardRoomType]
    reservations: List[ReservationType]


@strawberry.type
class HousekeepingTaskType:
    id: int
    room_id: int
    room_number: str
    task_type: str
    priority: str
    status: str
    notes: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    room_status: Optional[str] = None
    has_arrival_today: bool = False
    arrival_guest_name: Optional[str] = None


@strawberry.type
class HousekeepingBoardPayload:
    dirty_count: int
    clean_count: int
    occupied_count: int
    ooo_count: int
    tasks: List[HousekeepingTaskType]


@strawberry.type
class CategoryAvailabilityType:
    category_id: int
    category_name: str
    base_price: float
    hourly_rate: Optional[float] = None
    total_rooms: int
    booked_count: int
    available_count: int


@strawberry.type
class ReservationsPagePayload:
    items: List[ReservationType]
    total_count: int
    page: int
    page_size: int
    total_pages: int
    all_count: int
    unassigned_count: int
    arriving_today_count: int
    checked_in_count: int
    overstay_count: int = 0


# ==============================================================================
# INPUTS
# ==============================================================================


@strawberry.input
class CreateReservationInput:
    category_id: int
    check_in_date: str  # YYYY-MM-DD
    check_out_date: str  # YYYY-MM-DD
    check_in_time: Optional[str] = None  # HH:MM
    check_out_time: Optional[str] = None  # HH:MM
    room_id: Optional[int] = None
    guest_first_name: str
    guest_last_name: str
    guest_phone: str
    guest_email: Optional[str] = None
    id_type: Optional[str] = None
    id_number: Optional[str] = None
    special_requests: Optional[List[str]] = None
    reservation_notes: Optional[str] = None
    booking_source: Optional[BookingSourceEnum] = BookingSourceEnum.WALKIN
    adults_count: Optional[int] = 1
    children_count: Optional[int] = 0
    rate_per_night: Optional[float] = None
    advance_payment: Optional[float] = 0.0
    payment_method: Optional[PaymentMethodEnum] = PaymentMethodEnum.CASH
    transaction_ref: Optional[str] = None
    eta: Optional[str] = None
    idempotency_key: Optional[str] = None
    purpose_of_visit: Optional[str] = None
    date_of_birth: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    instant_check_in: Optional[bool] = False
    blacklist_override_reason: Optional[str] = None
    meal_plan_id: Optional[int] = None
    is_shared_booking: Optional[bool] = False
    is_waitlisted: Optional[bool] = False
    ota_booking_ref: Optional[str] = None
    ota_commission_pct: Optional[float] = None
    is_prepaid_by_ota: Optional[bool] = False


@strawberry.input
class SettlePaymentInput:
    folio_id: int
    amount: float
    payment_method: PaymentMethodEnum
    transaction_ref: Optional[str] = None
    idempotency_key: Optional[str] = None


@strawberry.input
class AddFolioChargeInput:
    folio_id: int
    charge_category: str = "FOOD_BEVERAGE"
    description: str
    unit_price: float
    quantity: int = 1
    tax_rate: Optional[float] = 5.0
    service_ref_id: Optional[str] = None


@strawberry.input
class UpdateReservationInput:
    reservation_id: int
    category_id: Optional[int] = None
    room_id: Optional[int] = None
    clear_room: Optional[bool] = False
    check_in_date: Optional[str] = None  # YYYY-MM-DD
    check_out_date: Optional[str] = None  # YYYY-MM-DD
    check_in_time: Optional[str] = None  # HH:MM
    check_out_time: Optional[str] = None  # HH:MM
    guest_first_name: Optional[str] = None
    guest_last_name: Optional[str] = None
    guest_phone: Optional[str] = None
    guest_email: Optional[str] = None
    id_type: Optional[str] = None
    id_number: Optional[str] = None
    date_of_birth: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    purpose_of_visit: Optional[str] = None
    booking_source: Optional[BookingSourceEnum] = None
    adults_count: Optional[int] = None
    children_count: Optional[int] = None
    is_shared_booking: Optional[bool] = None
    eta: Optional[str] = None
    rate_per_night: Optional[float] = None
    special_requests: Optional[List[str]] = None
    reservation_notes: Optional[str] = None
    confirm_price_change: Optional[bool] = False
    blacklist_override_reason: Optional[str] = None


@strawberry.input
class CancelReservationInput:
    reservation_id: int
    reason: str
    retained_amount: Optional[float] = None


@strawberry.input
class MarkNoShowInput:
    reservation_id: int
    reason: Optional[str] = None
    retained_amount: Optional[float] = None


@strawberry.type
class MaintenanceTicketType:
    id: int
    room_id: int
    room_number: str
    issue_title: str
    description: Optional[str] = None
    severity: str
    status: str
    is_room_ooo: bool
    blocked_from_date: Optional[str] = None
    blocked_to_date: Optional[str] = None


@strawberry.type
class ReservationGuestType:
    id: int
    reservation_id: int
    full_name: str
    phone: Optional[str] = None
    is_primary: bool
    id_type: Optional[str] = None
    id_number: Optional[str] = None
    nationality: Optional[str] = None
    passport_number: Optional[str] = None
    visa_number: Optional[str] = None


@strawberry.type
class CategoryRateOverrideType:
    id: int
    category_id: int
    rate_date: str
    rate: float


@strawberry.type
class NightAuditRecordType:
    id: int
    audit_date: str
    status: str
    occupied_rooms: int
    total_rooms: int
    occupancy_pct: float
    room_revenue: float
    pos_revenue: float = 0.0
    tax_revenue: float = 0.0
    payments_collected: float = 0.0
    payment_breakdown: Optional[JSON] = None
    adr: float
    revpar: float
    no_shows_marked: int
    overstays_extended: int
    notes: Optional[str] = None
    completed_at: Optional[str] = None


@strawberry.type
class NightAuditPreviewType:
    audit_date: str
    is_closed: bool
    total_rooms: int
    occupied_rooms: int
    occupancy_pct: float
    room_revenue: float
    pos_revenue: float = 0.0
    tax_revenue: float = 0.0
    adr: float
    revpar: float
    open_pos_count: int
    no_show_candidates: List[ReservationType]
    overstays: List[ReservationType]
    pending_folio_balances: List[ReservationType] = strawberry.field(default_factory=list)
    cash_collected: float = 0.0
    card_collected: float = 0.0
    upi_collected: float = 0.0
    bank_transfer_collected: float = 0.0
    refunds_issued: float = 0.0
    total_payments: float = 0.0


@strawberry.input
class GroupRoomInput:
    category_id: int
    room_id: Optional[int] = None
    adults_count: int = 2
    children_count: int = 0
    rate_per_night: Optional[float] = None
    guest_first_name: Optional[str] = None
    guest_last_name: Optional[str] = None


@strawberry.type
class GroupBookingType:
    id: int
    group_code: str
    group_name: str
    status: str
    notes: Optional[str] = None
    leader_name: Optional[str] = None
    leader_phone: Optional[str] = None
    check_in_date: Optional[str] = None
    check_out_date: Optional[str] = None
    room_count: int
    grand_total: float
    paid_amount: float
    balance_due: float
    reservations: List[ReservationType]

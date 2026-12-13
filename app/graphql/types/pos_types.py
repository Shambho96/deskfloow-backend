from typing import List, Optional

import strawberry


@strawberry.type
class PosMenuCategoryGql:
    id: int
    outlet_id: int
    name: str
    icon: str
    display_order: int
    is_active: bool


@strawberry.type
class PosMenuItemGql:
    id: int
    outlet_id: int
    category_id: int
    category_name: Optional[str]
    name: str
    description: str
    price: float
    tax_rate: float
    item_type: str
    station: str
    prep_time_minutes: int
    is_available: bool
    image_url: Optional[str]
    display_order: int
    is_active: bool


@strawberry.type
class PosMenuCatalogGql:
    categories: List[PosMenuCategoryGql]
    items: List[PosMenuItemGql]


@strawberry.type
class PresignedImageUploadGql:
    upload_url: str
    public_url: str
    object_key: str


@strawberry.input
class PosMenuCategoryInput:
    id: Optional[int] = None
    name: str
    icon: str = "utensils"
    display_order: Optional[int] = None
    is_active: bool = True


@strawberry.input
class PosMenuItemInput:
    id: Optional[int] = None
    category_id: int
    name: str
    description: str = ""
    price: float
    tax_rate: float = 5.0
    item_type: str = "VEG"
    station: str = "KITCHEN"
    prep_time_minutes: int = 15
    is_available: bool = True
    image_url: Optional[str] = None
    display_order: Optional[int] = None


@strawberry.type
class PosFloorGql:
    id: int
    outlet_id: int
    name: str
    description: str
    display_order: int
    is_active: bool


@strawberry.type
class PosTableGql:
    id: int
    outlet_id: int
    floor_id: int
    section_name: str
    table_number: str
    capacity: int
    status: str
    current_order_id: Optional[int]
    current_order_number: Optional[str]
    seated_guests: Optional[int]
    time_seated: Optional[str]
    active_total: float
    display_order: int
    is_active: bool


@strawberry.type
class PosFloorPlanGql:
    floors: List[PosFloorGql]
    tables: List[PosTableGql]


@strawberry.input
class PosFloorInput:
    id: Optional[int] = None
    name: str
    description: str = ""
    display_order: Optional[int] = None
    is_active: bool = True


@strawberry.input
class PosTableInput:
    id: Optional[int] = None
    floor_id: int
    table_number: str
    capacity: int = 4
    display_order: Optional[int] = None


@strawberry.type
class PosOrderItemGql:
    id: int
    order_id: int
    menu_item_id: Optional[int]
    item_name: str
    quantity: int
    unit_price: float
    tax_rate: float
    total_amount: float
    special_instructions: Optional[str]
    item_type: str
    station: str
    status: str
    kot_number: Optional[str]


@strawberry.type
class PosOrderGql:
    id: int
    order_number: str
    channel: str
    status: str
    created_at: str
    table_id: Optional[int]
    table_number: Optional[str]
    reservation_id: Optional[int]
    room_number: Optional[str]
    guest_name: str
    guest_phone: Optional[str]
    guest_tags: List[str]
    seated_guests: Optional[int]
    server_name: Optional[str]
    items: List[PosOrderItemGql]
    subtotal: float
    tax_amount: float
    discount_amount: float
    grand_total: float
    payment_status: str
    payment_method: Optional[str]
    folio_id: Optional[int]
    settled_at: Optional[str]
    guest_received_at: Optional[str]
    notes: Optional[str]


@strawberry.type
class PosKotTicketGql:
    id: int
    kot_number: str
    order_id: int
    order_number: str
    order_channel: str
    station: str
    status: str
    created_at: str
    table_number: Optional[str]
    room_number: Optional[str]
    guest_name: Optional[str]
    guest_tags: List[str]
    items: List[PosOrderItemGql]
    notes: Optional[str]
    dispatched_at: Optional[str]


@strawberry.type
class GuestQrMenuGql:
    outlet_id: int
    reservation_id: int
    room_number: str
    guest_name: str
    categories: List[PosMenuCategoryGql]
    items: List[PosMenuItemGql]
    active_orders: List[PosOrderGql]


@strawberry.input
class PosOrderLineInput:
    menu_item_id: int
    quantity: int = 1
    notes: Optional[str] = None


@strawberry.input
class FirePosOrderInput:
    channel: str = "DINE_IN"
    items: List[PosOrderLineInput]
    table_id: Optional[int] = None
    reservation_id: Optional[int] = None
    room_number: Optional[str] = None
    guest_name: Optional[str] = None
    guest_phone: Optional[str] = None
    seated_guests: Optional[int] = None
    notes: Optional[str] = None


@strawberry.input
class SettlePosOrderInput:
    order_id: int
    payment_method: str
    reference_number: Optional[str] = None
    discount_amount: float = 0.0


@strawberry.type
class PosOrderHistorySummaryGql:
    total_orders: int
    total_revenue: float
    room_folio_total: float
    direct_paid_total: float
    unpaid_amount: float


@strawberry.type
class PosOrderHistoryPageGql:
    orders: List[PosOrderGql]
    total_count: int
    has_more: bool
    summary: PosOrderHistorySummaryGql

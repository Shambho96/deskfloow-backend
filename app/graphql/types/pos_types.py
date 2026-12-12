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

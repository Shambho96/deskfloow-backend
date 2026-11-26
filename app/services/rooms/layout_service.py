from typing import Dict, Any, List
from sqlalchemy.ext.asyncio import AsyncSession
from app.models import Utility
from app.core.context import UserContext
from .common import ensure_authorized
from .building_service import list_buildings
from .floor_service import list_floors
from .room_unit_service import list_rooms
from .utility_service import list_utilities


async def get_campus_layout(db: AsyncSession, ctx: UserContext) -> Dict[str, Any]:
    ensure_authorized(ctx)

    buildings_list = await list_buildings(db, ctx, is_active=True)
    all_floors = await list_floors(db, ctx, is_active=True)
    all_rooms = await list_rooms(db, ctx, is_active=True)
    all_utilities = await list_utilities(db, ctx, is_active=True)

    rooms_by_floor: Dict[int, List[Dict[str, Any]]] = {}
    for r_item in all_rooms:
        fid = r_item["room"].floor_id
        if fid not in rooms_by_floor:
            rooms_by_floor[fid] = []
        rooms_by_floor[fid].append(r_item)

    utils_by_floor: Dict[int, List[Utility]] = {}
    utils_by_building: Dict[int, List[Utility]] = {}
    for u in all_utilities:
        if u.floor_id is not None:
            if u.floor_id not in utils_by_floor:
                utils_by_floor[u.floor_id] = []
            utils_by_floor[u.floor_id].append(u)
        else:
            bid = u.building_id
            if bid not in utils_by_building:
                utils_by_building[bid] = []
            utils_by_building[bid].append(u)

    floors_by_building: Dict[int, List[Dict[str, Any]]] = {}
    for f_item in all_floors:
        f = f_item["floor"]
        bid = f.building_id
        if bid not in floors_by_building:
            floors_by_building[bid] = []
        floors_by_building[bid].append(f_item)

    total_rooms = len(all_rooms)
    available_rooms = sum(1 for r in all_rooms if r["room"].status == "AVAILABLE")
    occupied_rooms = sum(1 for r in all_rooms if r["room"].status == "OCCUPIED")
    cleaning_rooms = sum(1 for r in all_rooms if r["room"].status == "CLEANING")
    maintenance_rooms = sum(1 for r in all_rooms if r["room"].status == "MAINTENANCE")

    campus_buildings = []
    for b_data in buildings_list:
        b = b_data["building"]
        b_floors_raw = floors_by_building.get(b.id, [])
        b_floors_raw.sort(key=lambda x: x["floor"].floor_number)

        b_floors = []
        for f_data in b_floors_raw:
            f = f_data["floor"]
            b_floors.append(
                {
                    "floor": f,
                    "room_count": len(rooms_by_floor.get(f.id, [])),
                    "rooms": rooms_by_floor.get(f.id, []),
                    "utilities": utils_by_floor.get(f.id, []),
                }
            )

        campus_buildings.append(
            {
                "building": b,
                "total_floors": len(b_floors),
                "total_rooms": b_data["room_count"],
                "floors": b_floors,
                "utilities": utils_by_building.get(b.id, []),
            }
        )

    return {
        "status": "success",
        "total_buildings": len(campus_buildings),
        "total_floors": len(all_floors),
        "total_rooms": total_rooms,
        "available_rooms": available_rooms,
        "occupied_rooms": occupied_rooms,
        "cleaning_rooms": cleaning_rooms,
        "maintenance_rooms": maintenance_rooms,
        "total_utilities": len(all_utilities),
        "buildings": campus_buildings,
    }


async def get_hotel_layout(db: AsyncSession, ctx: UserContext) -> Dict[str, Any]:
    ensure_authorized(ctx)

    floors_data = await list_floors(db, ctx, is_active=True)
    all_rooms_data = await list_rooms(db, ctx, is_active=True)

    rooms_by_floor: Dict[int, List[Dict[str, Any]]] = {}
    for r_data in all_rooms_data:
        fid = r_data["room"].floor_id
        if fid not in rooms_by_floor:
            rooms_by_floor[fid] = []
        rooms_by_floor[fid].append(r_data)

    total_rooms = len(all_rooms_data)
    available_rooms = sum(1 for r in all_rooms_data if r["room"].status == "AVAILABLE")
    occupied_rooms = sum(1 for r in all_rooms_data if r["room"].status == "OCCUPIED")
    cleaning_rooms = sum(1 for r in all_rooms_data if r["room"].status == "CLEANING")
    maintenance_rooms = sum(1 for r in all_rooms_data if r["room"].status == "MAINTENANCE")

    layout_floors = []
    for f_item in floors_data:
        f = f_item["floor"]
        layout_floors.append(
            {
                "floor": f,
                "room_count": f_item["room_count"],
                "rooms": rooms_by_floor.get(f.id, []),
            }
        )

    return {
        "status": "success",
        "total_floors": len(floors_data),
        "total_rooms": total_rooms,
        "available_rooms": available_rooms,
        "occupied_rooms": occupied_rooms,
        "cleaning_rooms": cleaning_rooms,
        "maintenance_rooms": maintenance_rooms,
        "floors": layout_floors,
    }

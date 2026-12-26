"""Idempotent Room & Category Seeder for Pune Outlet.

Usage (from HRM-backend/):
    python -m app.seeds.seed_pune_rooms
    python -m app.seeds.seed_pune_rooms --outlet-id <ID>
"""

from __future__ import annotations

import argparse
import asyncio
import json
from decimal import Decimal
from typing import Dict, Optional

from sqlalchemy import select

from app.db.session import AsyncSessionLocal, engine
from app.models.building import Building
from app.models.floor import Floor
from app.models.outlet import Outlet
from app.models.room import Room
from app.models.room_category import RoomCategory


CATEGORIES = [
    {
        "name": "Standard Room",
        "code": "STD",
        "base_price": Decimal("2400.00"),
        "hourly_rate": Decimal("250.00"),
        "max_adults": 2,
        "max_children": 1,
        "amenities": ["Wi-Fi", "AC", "TV", "Tea/Coffee Maker"],
    },
    {
        "name": "Deluxe Room",
        "code": "DLX",
        "base_price": Decimal("3500.00"),
        "hourly_rate": Decimal("350.00"),
        "max_adults": 2,
        "max_children": 2,
        "amenities": ["Wi-Fi", "AC", "Smart TV", "Mini Fridge", "Work Desk"],
    },
    {
        "name": "Executive Suite",
        "code": "EXE",
        "base_price": Decimal("5200.00"),
        "hourly_rate": Decimal("500.00"),
        "max_adults": 3,
        "max_children": 2,
        "amenities": ["Wi-Fi", "AC", "Smart TV", "Balcony", "Breakfast Included"],
    },
    {
        "name": "Shared Dormitory",
        "code": "DORM",
        "base_price": Decimal("1000.00"),
        "hourly_rate": Decimal("150.00"),
        "max_adults": 1,
        "max_children": 0,
        "amenities": ["Wi-Fi", "AC", "Locker", "Reading Light"],
    },
]


async def seed_pune(outlet_id: Optional[int] = None) -> None:
    async with AsyncSessionLocal() as db:
        if outlet_id is not None:
            outlet = (await db.execute(select(Outlet).where(Outlet.id == outlet_id))).scalar_one_or_none()
        else:
            outlet = (
                (await db.execute(select(Outlet).where(Outlet.city.ilike("%pune%")).order_by(Outlet.id)))
                .scalars()
                .first()
            )

        if not outlet:
            raise RuntimeError("Pune outlet not found. Pass --outlet-id <ID> explicitly.")

        cid = int(outlet.client_id)
        oid = int(outlet.id)
        print(f"[INFO] Seeding rooms for Outlet #{oid}: {outlet.name} ({outlet.city})")

        building = (
            await db.execute(select(Building).where(Building.outlet_id == oid, Building.name == "Main Tower"))
        ).scalar_one_or_none()
        if not building:
            building = Building(client_id=cid, outlet_id=oid, name="Main Tower", code="T1")
            db.add(building)
            await db.flush()

        floors: Dict[int, Floor] = {}
        for fnum, fname in [(1, "First Floor"), (2, "Second Floor")]:
            fl = (
                await db.execute(select(Floor).where(Floor.outlet_id == oid, Floor.floor_number == fnum))
            ).scalar_one_or_none()
            if not fl:
                fl = Floor(client_id=cid, outlet_id=oid, building_id=building.id, floor_number=fnum, name=fname)
                db.add(fl)
                await db.flush()
            floors[fnum] = fl

        cat_map: Dict[str, RoomCategory] = {}
        for cdata in CATEGORIES:
            cat = (
                await db.execute(
                    select(RoomCategory).where(RoomCategory.outlet_id == oid, RoomCategory.code == cdata["code"])
                )
            ).scalar_one_or_none()
            if not cat:
                cat = RoomCategory(
                    client_id=cid,
                    outlet_id=oid,
                    name=cdata["name"],
                    code=cdata["code"],
                    base_price=cdata["base_price"],
                    hourly_rate=cdata["hourly_rate"],
                    max_adults=cdata["max_adults"],
                    max_children=cdata["max_children"],
                    amenities=json.dumps(cdata["amenities"]),
                    is_active=True,
                )
                db.add(cat)
                await db.flush()
            cat_map[cdata["code"]] = cat

        room_specs = [
            # Floor 1: 101-108 Standard/Deluxe + 109-110 Shared Dorm (3 beds each)
            ("101", 1, "STD", False, 1),
            ("102", 1, "STD", False, 1),
            ("103", 1, "STD", False, 1),
            ("104", 1, "STD", False, 1),
            ("105", 1, "DLX", False, 1),
            ("106", 1, "DLX", False, 1),
            ("107", 1, "DLX", False, 1),
            ("108", 1, "DLX", False, 1),
            ("109", 1, "DORM", True, 3),
            ("110", 1, "DORM", True, 3),
            # Floor 2: 201-210 Deluxe/Executive
            ("201", 2, "DLX", False, 1),
            ("202", 2, "DLX", False, 1),
            ("203", 2, "DLX", False, 1),
            ("204", 2, "DLX", False, 1),
            ("205", 2, "DLX", False, 1),
            ("206", 2, "EXE", False, 1),
            ("207", 2, "EXE", False, 1),
            ("208", 2, "EXE", False, 1),
            ("209", 2, "EXE", False, 1),
            ("210", 2, "EXE", False, 1),
        ]

        created = 0
        for rnum, fnum, code, is_shared, beds in room_specs:
            existing = (
                await db.execute(select(Room).where(Room.outlet_id == oid, Room.room_number == rnum))
            ).scalar_one_or_none()
            if not existing:
                db.add(
                    Room(
                        client_id=cid,
                        outlet_id=oid,
                        floor_id=floors[fnum].id,
                        category_id=cat_map[code].id,
                        room_number=rnum,
                        status="AVAILABLE",
                        is_shared_room=is_shared,
                        bed_capacity=beds,
                        is_active=True,
                    )
                )
                created += 1

        await db.commit()
        print(f"[DONE] Created {created} new rooms (20 total configured) for Pune Outlet #{oid}.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed rooms for Pune outlet")
    parser.add_argument("--outlet-id", type=int, default=None, help="Optional Pune Outlet ID")
    args = parser.parse_args()
    asyncio.run(seed_pune(args.outlet_id))
    asyncio.run(engine.dispose())


if __name__ == "__main__":
    main()

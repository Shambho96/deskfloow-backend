"""Shared seed data + helpers for Booking module tests (SQLite and PostgreSQL suites)."""

from datetime import date, timedelta
from decimal import Decimal

from app.db.base import Base
from app.db.session import engine, AsyncSessionLocal
from app.models import Client, Outlet, User, UserClientOutletMapping
from app.models.floor import Floor
from app.models.room import Room
from app.models.room_category import RoomCategory
from app.core.security import hash_password

CLIENT_ID = 1
OUTLET_ID = 101
OTHER_OUTLET_ID = 102
OWNER_ID = 1001
MANAGER_ID = 1002
DELUXE = 11
SUITE = 12
OTHER_CAT = 13
R101, R102, R103, R201, R901 = 1101, 1102, 1103, 1201, 1901
GOOD_PHONE = "+919812345601"
GOOD_PHONE_2 = "+919812345602"


def today() -> date:
    return date.today()


def d(offset: int) -> date:
    return today() + timedelta(days=offset)


async def reset_and_seed(extra_ddl=None):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
        for stmt in extra_ddl or []:
            await conn.exec_driver_sql(stmt)
    async with AsyncSessionLocal() as s:
        s.add(Client(id=CLIENT_ID, name="Test Hotel Group", is_active=True))
        s.add_all(
            [
                Outlet(id=OUTLET_ID, client_id=CLIENT_ID, name="Main Property", city="Pune", phone="+912000000001"),
                Outlet(
                    id=OTHER_OUTLET_ID, client_id=CLIENT_ID, name="Second Property", city="Goa", phone="+912000000002"
                ),
            ]
        )
        await s.flush()
        s.add_all(
            [
                User(
                    id=OWNER_ID,
                    client_id=CLIENT_ID,
                    name="Owner",
                    email="owner@test.com",
                    password_hash=hash_password("Owner@123"),
                    role="OWNER",
                    can_login=True,
                    is_active=True,
                ),
                User(
                    id=MANAGER_ID,
                    client_id=CLIENT_ID,
                    name="Manager",
                    email="manager@test.com",
                    password_hash=hash_password("Manager@123"),
                    role="MANAGER",
                    can_login=True,
                    is_active=True,
                ),
            ]
        )
        await s.flush()
        s.add_all(
            [
                UserClientOutletMapping(
                    id=1, user_id=OWNER_ID, client_id=CLIENT_ID, outlet_id=OUTLET_ID, is_primary=True
                ),
                UserClientOutletMapping(
                    id=2, user_id=MANAGER_ID, client_id=CLIENT_ID, outlet_id=OUTLET_ID, is_primary=True
                ),
            ]
        )
        s.add_all(
            [
                Floor(id=1, client_id=CLIENT_ID, outlet_id=OUTLET_ID, floor_number=1, name="Ground"),
                Floor(id=2, client_id=CLIENT_ID, outlet_id=OTHER_OUTLET_ID, floor_number=1, name="Ground B"),
            ]
        )
        s.add_all(
            [
                RoomCategory(
                    id=DELUXE,
                    client_id=CLIENT_ID,
                    outlet_id=OUTLET_ID,
                    name="Deluxe",
                    base_price=Decimal("3000.00"),
                    max_adults=2,
                    max_children=1,
                    is_active=True,
                ),
                RoomCategory(
                    id=SUITE,
                    client_id=CLIENT_ID,
                    outlet_id=OUTLET_ID,
                    name="Suite",
                    base_price=Decimal("8000.00"),
                    max_adults=3,
                    max_children=2,
                    is_active=True,
                ),
                RoomCategory(
                    id=OTHER_CAT,
                    client_id=CLIENT_ID,
                    outlet_id=OTHER_OUTLET_ID,
                    name="Other",
                    base_price=Decimal("2000.00"),
                    max_adults=2,
                    max_children=1,
                    is_active=True,
                ),
            ]
        )
        await s.flush()
        s.add_all(
            [
                Room(
                    id=R101,
                    client_id=CLIENT_ID,
                    outlet_id=OUTLET_ID,
                    floor_id=1,
                    category_id=DELUXE,
                    room_number="101",
                    status="AVAILABLE",
                ),
                Room(
                    id=R102,
                    client_id=CLIENT_ID,
                    outlet_id=OUTLET_ID,
                    floor_id=1,
                    category_id=DELUXE,
                    room_number="102",
                    status="AVAILABLE",
                ),
                Room(
                    id=R103,
                    client_id=CLIENT_ID,
                    outlet_id=OUTLET_ID,
                    floor_id=1,
                    category_id=DELUXE,
                    room_number="103",
                    status="AVAILABLE",
                    custom_price=Decimal("3500.00"),
                ),
                Room(
                    id=R201,
                    client_id=CLIENT_ID,
                    outlet_id=OUTLET_ID,
                    floor_id=1,
                    category_id=SUITE,
                    room_number="201",
                    status="AVAILABLE",
                ),
                Room(
                    id=R901,
                    client_id=CLIENT_ID,
                    outlet_id=OTHER_OUTLET_ID,
                    floor_id=2,
                    category_id=OTHER_CAT,
                    room_number="901",
                    status="AVAILABLE",
                ),
            ]
        )
        await s.commit()


def booking_data(**overrides):
    data = {
        "category_id": DELUXE,
        "room_id": None,
        "check_in_date": d(1),
        "check_out_date": d(3),
        "guest_first_name": "Asha",
        "guest_last_name": "Patil",
        "guest_phone": GOOD_PHONE,
        "special_requests": [],
        "booking_source": "DIRECT",
        "adults_count": 2,
        "children_count": 0,
        "advance_payment": 0,
        "payment_method": "CASH",
    }
    data.update(overrides)
    return data


async def call(fn, *args, **kwargs):
    async with AsyncSessionLocal() as s:
        return await fn(s, *args, **kwargs)

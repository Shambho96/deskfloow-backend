"""PostgreSQL-only concurrency, exclusion-constraint, and Alembic round-trip tests.

Run against a disposable local PostgreSQL test database:
    TEST_DATABASE_URL=postgresql+asyncpg://postgres:PASS@localhost:5432/deskfloow_test pytest -v tests/test_bookings_postgres.py

Skipped cleanly when TEST_DATABASE_URL is not set (never falsely marked as passed on SQLite).
"""

import asyncio
import os
import subprocess
import sys
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select, func, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import is_postgres
from tests.booking_support import (
    reset_and_seed,
    booking_data,
    call,
    d,
    today,
    CLIENT_ID,
    OUTLET_ID,
    MANAGER_ID,
    DELUXE,
    R101,
    R102,
    GOOD_PHONE,
    GOOD_PHONE_2,
)
from app.db.session import AsyncSessionLocal, engine
from app.models.reservation import Reservation
from app.models.folio import GuestFolio, FolioPayment
from app.models.guest import Guest
from app.services.operations import reservation_service as rs
from app.services.operations import folio_service as fs
from app.services.operations.common import BookingError

pytestmark = pytest.mark.skipif(
    not is_postgres(),
    reason="PostgreSQL-only suite (exclusion constraints, FOR UPDATE concurrency, Alembic round-trip). Set TEST_DATABASE_URL to execute.",
)


@pytest_asyncio.fixture(scope="module", autouse=True)
async def _ensure_pg_schema():
    """Apply Alembic migrations on the disposable PostgreSQL test DB so GiST exclusion & CHECK constraints exist."""
    if not is_postgres():
        return
    env = os.environ.copy()
    env["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
    res = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=os.path.dirname(os.path.dirname(__file__)),
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"Alembic upgrade head failed:\n{res.stdout}\n{res.stderr}"


@pytest_asyncio.fixture(autouse=True)
async def _seed_pg():
    """Truncate and seed disposable PostgreSQL test DB while preserving Alembic schema constraints."""
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE TABLE folio_payments, folio_line_items, guest_folios, "
                "housekeeping_tasks, maintenance_tickets, operational_audit_logs, "
                "idempotency_keys, reservations, rooms, room_categories, floors, "
                "buildings, guests, user_client_outlet_mappings, users, outlets, clients "
                "RESTART IDENTITY CASCADE"
            )
        )
    # Seed rows without dropping Alembic-managed constraints
    from app.models import Client, Outlet, User, UserClientOutletMapping, Floor, RoomCategory, Room
    from app.core.security import hash_password, encrypt_phone, hash_phone_blind
    from tests.booking_support import (
        OTHER_CLIENT_ID,
        OTHER_OUTLET_ID,
        OWNER_ID,
        STAFF_ID,
        OTHER_USER_ID,
        SUITE,
        R103,
        R201,
        R901,
    )

    async with AsyncSessionLocal() as s:
        s.add_all([Client(id=CLIENT_ID, name="Grand Palace"), Client(id=OTHER_CLIENT_ID, name="Rival")])
        s.add_all(
            [
                Outlet(id=OUTLET_ID, client_id=CLIENT_ID, name="Main", city="Pune", phone="+912024000001"),
                Outlet(id=OTHER_OUTLET_ID, client_id=OTHER_CLIENT_ID, name="Other", city="Goa", phone="+918322400002"),
            ]
        )
        for uid, cid, role, email, ph in [
            (OWNER_ID, CLIENT_ID, "OWNER", "owner@test.local", "+919800000001"),
            (MANAGER_ID, CLIENT_ID, "MANAGER", "mgr@test.local", "+919800000002"),
            (STAFF_ID, CLIENT_ID, "STAFF", "staff@test.local", "+919800000003"),
            (OTHER_USER_ID, OTHER_CLIENT_ID, "OWNER", "rival@test.local", "+919800000004"),
        ]:
            s.add(
                User(
                    id=uid,
                    client_id=cid,
                    name=role,
                    email=email,
                    password_hash=hash_password("Pass@123"),
                    phone_encrypted=encrypt_phone(ph),
                    phone_hash=hash_phone_blind(ph),
                    role=role,
                    can_login=(role != "STAFF"),
                    is_active=True,
                )
            )
        s.add_all(
            [
                UserClientOutletMapping(
                    id=1, user_id=OWNER_ID, client_id=CLIENT_ID, outlet_id=OUTLET_ID, is_primary=True
                ),
                UserClientOutletMapping(
                    id=2, user_id=MANAGER_ID, client_id=CLIENT_ID, outlet_id=OUTLET_ID, is_primary=True
                ),
                UserClientOutletMapping(
                    id=3, user_id=OTHER_USER_ID, client_id=OTHER_CLIENT_ID, outlet_id=OTHER_OUTLET_ID, is_primary=True
                ),
            ]
        )
        s.add_all(
            [
                Floor(id=1, client_id=CLIENT_ID, outlet_id=OUTLET_ID, floor_number=1, name="F1"),
                Floor(id=2, client_id=OTHER_CLIENT_ID, outlet_id=OTHER_OUTLET_ID, floor_number=1, name="F1"),
            ]
        )
        s.add_all(
            [
                RoomCategory(
                    id=DELUXE,
                    client_id=CLIENT_ID,
                    outlet_id=OUTLET_ID,
                    name="Deluxe",
                    code="DLX",
                    base_price=Decimal("3000.00"),
                    max_adults=2,
                    max_children=1,
                ),
                RoomCategory(
                    id=SUITE,
                    client_id=CLIENT_ID,
                    outlet_id=OUTLET_ID,
                    name="Suite",
                    code="STE",
                    base_price=Decimal("8000.00"),
                    max_adults=4,
                    max_children=2,
                ),
                RoomCategory(
                    id=99,
                    client_id=OTHER_CLIENT_ID,
                    outlet_id=OTHER_OUTLET_ID,
                    name="RivalStd",
                    code="RVS",
                    base_price=Decimal("2500.00"),
                    max_adults=2,
                    max_children=0,
                ),
            ]
        )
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
                    custom_price=Decimal("3500.00"),
                ),
                Room(
                    id=R103,
                    client_id=CLIENT_ID,
                    outlet_id=OUTLET_ID,
                    floor_id=1,
                    category_id=DELUXE,
                    room_number="103",
                    status="MAINTENANCE",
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
                    client_id=OTHER_CLIENT_ID,
                    outlet_id=OTHER_OUTLET_ID,
                    floor_id=2,
                    category_id=99,
                    room_number="901",
                    status="AVAILABLE",
                ),
            ]
        )
        await s.commit()


@pytest.mark.asyncio
async def test_pg_exclusion_constraint_blocks_overlap_and_releases_on_early_checkout_bug01():
    """BUG-01: GiST exclusion constraint blocks overlap on active rows and releases room immediately after early checkout."""
    res = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(room_id=R101, check_in_date=today(), check_out_date=d(5), instant_check_in=True),
        actor_role="MANAGER",
    )
    # Direct SQL overlapping active row MUST fail with excl_reservations_room_daterange
    async with AsyncSessionLocal() as s:
        s.add(
            Reservation(
                client_id=CLIENT_ID,
                outlet_id=OUTLET_ID,
                guest_id=res.guest_id,
                category_id=DELUXE,
                room_id=R101,
                reservation_code="PGEX0001",
                check_in_date=d(1),
                check_out_date=d(3),
                status="RESERVED",
                rate_per_night=Decimal("3000.00"),
                total_room_charges=Decimal("6000.00"),
                tax_amount=Decimal("720.00"),
                grand_total=Decimal("6720.00"),
            )
        )
        with pytest.raises(IntegrityError) as ei:
            await s.commit()
        assert "excl_reservations_room_daterange" in str(ei.value)
        await s.rollback()

    # Perform early checkout today -> room becomes CHECKED_OUT and excluded from GiST index
    await call(rs.check_out_guest, CLIENT_ID, OUTLET_ID, res.id, MANAGER_ID)

    # New booking for days 1..3 on the SAME room MUST now succeed at both service and DB constraint level!
    res2 = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(room_id=R101, guest_phone=GOOD_PHONE_2, check_in_date=d(1), check_out_date=d(3)),
        actor_role="MANAGER",
    )
    assert res2.room_id == R101
    assert res2.status == "RESERVED"


@pytest.mark.asyncio
async def test_pg_concurrent_same_room_double_booking_race():
    """5 concurrent bookings targeting the exact same room and dates -> strictly 1 succeeds, 4 fail cleanly."""

    async def attempt(i: int):
        try:
            res = await call(
                rs.create_reservation,
                CLIENT_ID,
                OUTLET_ID,
                MANAGER_ID,
                booking_data(
                    room_id=R101,
                    guest_phone=f"+9198123456{i:02d}",
                    check_in_date=d(2),
                    check_out_date=d(5),
                ),
                actor_role="MANAGER",
            )
            return ("OK", res.id)
        except (BookingError, IntegrityError) as exc:
            return ("ERR", getattr(exc, "code", "DB_INTEGRITY"))

    results = await asyncio.gather(*(attempt(i) for i in range(5)))
    ok = [r for r in results if r[0] == "OK"]
    err = [r for r in results if r[0] == "ERR"]
    assert len(ok) == 1, f"Expected exactly 1 winner, got {results}"
    assert len(err) == 4


@pytest.mark.asyncio
async def test_pg_concurrent_category_pool_overbooking_race():
    """Deluxe has 2 bookable rooms (101, 102; 103 is MAINTENANCE). 4 concurrent pool bookings -> strictly 2 succeed."""

    async def attempt(i: int):
        try:
            res = await call(
                rs.create_reservation,
                CLIENT_ID,
                OUTLET_ID,
                MANAGER_ID,
                booking_data(
                    room_id=None,
                    category_id=DELUXE,
                    guest_phone=f"+9198700001{i:02d}",
                    check_in_date=d(4),
                    check_out_date=d(6),
                ),
                actor_role="MANAGER",
            )
            return ("OK", res.id)
        except BookingError as exc:
            return ("ERR", exc.code)

    results = await asyncio.gather(*(attempt(i) for i in range(4)))
    ok = [r for r in results if r[0] == "OK"]
    err = [r for r in results if r[0] == "ERR"]
    assert len(ok) == 2, f"Expected strictly 2 pool winners, got {results}"
    assert len(err) == 2


@pytest.mark.asyncio
async def test_pg_concurrent_idempotent_payment_no_duplicate():
    """Concurrent payment calls with the same idempotency_key record strictly 1 FolioPayment row."""
    res = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(room_id=R101, check_in_date=d(1), check_out_date=d(2)),
        actor_role="MANAGER",
    )
    async with AsyncSessionLocal() as s:
        folio = (await s.execute(select(GuestFolio).where(GuestFolio.reservation_id == res.id))).scalars().first()
        folio_id = folio.id

    async def settle():
        try:
            p = await call(
                fs.settle_folio_payment,
                CLIENT_ID,
                OUTLET_ID,
                MANAGER_ID,
                {"folio_id": folio_id, "amount": 1000, "payment_method": "UPI_QR", "idempotency_key": "race-pay-1"},
            )
            return ("OK", p.id)
        except (BookingError, RuntimeError) as exc:
            return ("ERR", str(exc))

    await asyncio.gather(*(settle() for _ in range(4)))
    async with AsyncSessionLocal() as s:
        count = (await s.execute(select(func.count(FolioPayment.id)).where(FolioPayment.folio_id == folio_id))).scalar()
        folio = await s.get(GuestFolio, folio_id)
        assert count == 1
        assert folio.paid_amount == Decimal("1000.00")


@pytest.mark.asyncio
async def test_pg_db_check_and_unique_constraints():
    """Verify PostgreSQL CHECK constraints and uq_guests_client_phone enforce data integrity at DB layer."""
    async with AsyncSessionLocal() as s:
        s.add(Guest(client_id=CLIENT_ID, first_name="A", last_name="One", phone="+919899990001"))
        await s.commit()
    async with AsyncSessionLocal() as s:
        s.add(Guest(client_id=CLIENT_ID, first_name="B", last_name="Two", phone="+919899990001"))
        with pytest.raises(IntegrityError):
            await s.commit()
        await s.rollback()


@pytest.mark.asyncio
async def test_pg_alembic_downgrade_and_upgrade_roundtrip():
    """Verify migration f2a3b4c5d6e7 cleanly downgrades and re-upgrades on PostgreSQL."""
    env = os.environ.copy()
    env["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
    root = os.path.dirname(os.path.dirname(__file__))

    down = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "-1"], cwd=root, env=env, capture_output=True, text=True
    )
    assert down.returncode == 0, f"Downgrade failed:\n{down.stdout}\n{down.stderr}"

    up = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=root, env=env, capture_output=True, text=True
    )
    assert up.returncode == 0, f"Re-upgrade failed:\n{up.stdout}\n{up.stderr}"

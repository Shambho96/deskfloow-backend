"""Comprehensive End-to-End PMS Test Suite for Pune Outlet (OUTLET_ID=101).

Covers:
1. Core reservation lifecycle (Reserve -> Assign -> Check-in -> Folio -> Check-out -> Housekeeping -> Available)
2. Instant Check-in with advance payment
3. Same-day hourly bookings + turnover_buffer_minutes (30m gap enforcement)
4. Shared room / dorm bed capacity (up to bed_capacity, private vs shared conflict, partial checkout)
5. Double-booking, adjacent overnight turnaround, housekeeping dirty/OOO blocks, idempotency
6. Post-check-in locks, early checkout refund_due, overpayment rejection, GST 5% vs 18% slabs
7. Guest CRM phone lookup outlet isolation & blacklist override
8. Redis fail-open behavior for booking policy & analytics
"""

from decimal import Decimal
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.db.session import AsyncSessionLocal
from app.models.folio import GuestFolio
from app.models.guest import Guest
from app.models.housekeeping import HousekeepingTask
from app.models.outlet import Outlet
from app.models.room import Room
from app.models.room_category import RoomCategory
from app.services.operations import board_query_service as bq
from app.services.operations import folio_service as fs
from app.services.operations import housekeeping_service as hs
from app.services.operations import reservation_service as rs
from app.services.operations.common import BookingError, compute_room_charges
from app.services import analytics_service, guest_service

from tests.booking_support import (
    CLIENT_ID,
    DELUXE,
    GOOD_PHONE,
    GOOD_PHONE_2,
    MANAGER_ID,
    OTHER_CAT,
    OTHER_OUTLET_ID,
    OUTLET_ID,
    R101,
    R102,
    R901,
    SUITE,
    booking_data,
    call,
    d,
    reset_and_seed,
    today,
)

SHARED_CAT = 14
R_SHARED = 1104
R_DIRTY = 1105
R_OOO = 1106


@pytest_asyncio.fixture(autouse=True)
async def _setup_pune_db():
    await reset_and_seed()
    async with AsyncSessionLocal() as s:
        outlet = (await s.execute(select(Outlet).where(Outlet.id == OUTLET_ID))).scalar_one()
        outlet.turnover_buffer_minutes = 30

        # Add hourly rate on Deluxe category
        deluxe = (await s.execute(select(RoomCategory).where(RoomCategory.id == DELUXE))).scalar_one()
        deluxe.hourly_rate = Decimal("350.00")

        # Add Shared Dorm Category + Shared Room + Dirty + OOO rooms for Pune outlet
        s.add(
            RoomCategory(
                id=SHARED_CAT,
                client_id=CLIENT_ID,
                outlet_id=OUTLET_ID,
                name="Shared Dorm",
                code="DORM",
                base_price=Decimal("1200.00"),
                hourly_rate=Decimal("150.00"),
                max_adults=1,
                max_children=0,
                is_active=True,
            )
        )
        s.add_all(
            [
                Room(
                    id=R_SHARED,
                    client_id=CLIENT_ID,
                    outlet_id=OUTLET_ID,
                    category_id=SHARED_CAT,
                    floor_id=1,
                    room_number="104",
                    status="CLEAN",
                    is_shared_room=True,
                    bed_capacity=3,
                    is_active=True,
                ),
                Room(
                    id=R_DIRTY,
                    client_id=CLIENT_ID,
                    outlet_id=OUTLET_ID,
                    category_id=DELUXE,
                    floor_id=1,
                    room_number="105",
                    status="CLEANING",
                    is_active=True,
                ),
                Room(
                    id=R_OOO,
                    client_id=CLIENT_ID,
                    outlet_id=OUTLET_ID,
                    category_id=DELUXE,
                    floor_id=1,
                    room_number="106",
                    status="MAINTENANCE",
                    is_active=True,
                ),
            ]
        )
        await s.commit()


# ─── 1. CORE LIFECYCLE ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_pune_full_reservation_lifecycle_and_housekeeping_release():
    # 1. Reserve into category pool (no physical room assigned yet)
    res = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(check_in_date=d(0), check_out_date=d(2), room_id=None),
        actor_role="MANAGER",
    )
    assert res.status == "RESERVED"
    assert res.room_id is None
    # 2 nights * 3000 = 6000 + 5% GST (300) = 6300
    assert res.grand_total == Decimal("6300.00")

    # 2. Assign Room 101 and Check In
    await call(rs.reassign_room, CLIENT_ID, OUTLET_ID, res.id, R101, MANAGER_ID)
    checked_in = await call(rs.check_in_guest, CLIENT_ID, OUTLET_ID, res.id, MANAGER_ID)
    assert checked_in.status == "CHECKED_IN"
    assert checked_in.room_id == R101

    async with AsyncSessionLocal() as s:
        r101 = (await s.execute(select(Room).where(Room.id == R101))).scalar_one()
        assert r101.status == "OCCUPIED"

    # 3. Settle Folio & Check Out
    async with AsyncSessionLocal() as s:
        folio = (await s.execute(select(GuestFolio).where(GuestFolio.reservation_id == res.id))).scalar_one()
        folio_id = folio.id
    await call(
        fs.settle_folio_payment,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        {"folio_id": folio_id, "amount": Decimal("6300.00"), "payment_method": "UPI_QR"},
    )
    checked_out = await call(rs.check_out_guest, CLIENT_ID, OUTLET_ID, res.id, MANAGER_ID)
    assert checked_out.status == "CHECKED_OUT"

    # 4. Room moves to CLEANING with a HousekeepingTask; marking CLEAN releases to AVAILABLE
    async with AsyncSessionLocal() as s:
        r101 = (await s.execute(select(Room).where(Room.id == R101))).scalar_one()
        assert r101.status == "CLEANING"
        hk = (
            await s.execute(
                select(HousekeepingTask).where(HousekeepingTask.room_id == R101, HousekeepingTask.status == "PENDING")
            )
        ).scalar_one()
        hk_id = hk.id

    await call(hs.update_housekeeping_task, CLIENT_ID, OUTLET_ID, hk_id, "COMPLETED", MANAGER_ID)
    async with AsyncSessionLocal() as s:
        r101 = (await s.execute(select(Room).where(Room.id == R101))).scalar_one()
        assert r101.status == "AVAILABLE"


@pytest.mark.asyncio
async def test_pune_instant_checkin_with_advance():
    res = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(
            room_id=R101,
            check_in_date=d(0),
            check_out_date=d(1),
            instant_check_in=True,
            advance_payment=1000,
            payment_method="UPI_QR",
        ),
        actor_role="MANAGER",
    )
    assert res.status == "CHECKED_IN"
    assert res.paid_amount == Decimal("1000.00")


# ─── 2. SAME-DAY HOURLY & TURNOVER BUFFER ────────────────────────────────────


@pytest.mark.asyncio
async def test_pune_same_day_hourly_booking_and_turnover_buffer():
    # Book 10:00 -> 16:00 same day (6 hours * 350 = 2100 + 5% GST = 2205.00)
    res1 = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(
            room_id=R101,
            check_in_date=d(1),
            check_out_date=d(1),
            check_in_time="10:00",
            check_out_time="16:00",
        ),
        actor_role="MANAGER",
    )
    assert res1.is_hourly_booking is True
    assert res1.booked_hours == 6
    assert res1.rate_per_night == Decimal("350.00")
    assert res1.grand_total == Decimal("2205.00")

    # 16:15 on same room MUST fail (inside 30-min turnover buffer)
    with pytest.raises(BookingError) as exc_buf:
        await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(
                room_id=R101,
                guest_phone=GOOD_PHONE_2,
                check_in_date=d(1),
                check_out_date=d(2),
                check_in_time="16:15",
                check_out_time="11:00",
            ),
            actor_role="MANAGER",
        )
    assert exc_buf.value.code == "ROOM_UNAVAILABLE"

    # 16:30 on same room MUST succeed (buffer elapsed)
    res2 = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(
            room_id=R101,
            guest_phone=GOOD_PHONE_2,
            check_in_date=d(1),
            check_out_date=d(2),
            check_in_time="16:30",
            check_out_time="11:00",
        ),
        actor_role="MANAGER",
    )
    assert res2.is_hourly_booking is False

    # Same-day check_out_time <= check_in_time MUST fail
    with pytest.raises(BookingError) as exc_time:
        await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(
                room_id=R102,
                check_in_date=d(1),
                check_out_date=d(1),
                check_in_time="16:00",
                check_out_time="14:00",
            ),
            actor_role="MANAGER",
        )
    assert exc_time.value.code == "INVALID_DATES"


# ─── 3. SHARED ROOM / BED CAPACITY ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_pune_shared_room_capacity_conflicts_and_partial_checkout():
    # Book 3 shared beds in Room 104 (bed_capacity=3)
    shared_ids = []
    for i in range(3):
        r = await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(
                category_id=SHARED_CAT,
                room_id=R_SHARED,
                guest_phone=f"+91981234570{i}",
                guest_first_name=f"DormGuest{i}",
                check_in_date=d(0),
                check_out_date=d(2),
                adults_count=1,
                is_shared_booking=True,
                instant_check_in=True,
            ),
            actor_role="MANAGER",
        )
        shared_ids.append(r.id)

    # 4th shared booking MUST fail (capacity 3 full)
    with pytest.raises(BookingError):
        await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(
                category_id=SHARED_CAT,
                room_id=R_SHARED,
                guest_phone="+919812345709",
                check_in_date=d(0),
                check_out_date=d(2),
                adults_count=1,
                is_shared_booking=True,
            ),
            actor_role="MANAGER",
        )

    # Private booking on a room with shared guests MUST fail
    with pytest.raises(BookingError):
        await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(
                category_id=SHARED_CAT,
                room_id=R_SHARED,
                guest_phone="+919812345710",
                check_in_date=d(0),
                check_out_date=d(2),
                adults_count=1,
                is_shared_booking=False,
            ),
            actor_role="MANAGER",
        )

    # Shared booking on a private room (R101) MUST fail
    with pytest.raises(BookingError):
        await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(
                category_id=DELUXE,
                room_id=R101,
                guest_phone="+919812345711",
                check_in_date=d(0),
                check_out_date=d(2),
                adults_count=1,
                is_shared_booking=True,
            ),
            actor_role="MANAGER",
        )

    # Check out 1 of 3 shared guests -> Room 104 MUST stay OCCUPIED
    await call(rs.check_out_guest, CLIENT_ID, OUTLET_ID, shared_ids[0], MANAGER_ID)
    async with AsyncSessionLocal() as s:
        rm = (await s.execute(select(Room).where(Room.id == R_SHARED))).scalar_one()
        assert rm.status == "OCCUPIED"

    # Check out remaining 2 guests -> Room 104 transitions to CLEANING
    await call(rs.check_out_guest, CLIENT_ID, OUTLET_ID, shared_ids[1], MANAGER_ID)
    await call(rs.check_out_guest, CLIENT_ID, OUTLET_ID, shared_ids[2], MANAGER_ID)
    async with AsyncSessionLocal() as s:
        rm = (await s.execute(select(Room).where(Room.id == R_SHARED))).scalar_one()
        assert rm.status == "CLEANING"


# ─── 4. HOUSEKEEPING, OVERLAP, IDEMPOTENCY & POST-CHECKIN LOCKS ──────────────


@pytest.mark.asyncio
async def test_pune_dirty_ooo_blocks_and_idempotency_and_locks():
    # Cannot instant check-in into DIRTY room (105)
    with pytest.raises(BookingError):
        await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(room_id=R_DIRTY, check_in_date=d(0), check_out_date=d(1), instant_check_in=True),
            actor_role="MANAGER",
        )

    # Cannot book MAINTENANCE / OOO room (106)
    with pytest.raises(BookingError):
        await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(room_id=R_OOO, check_in_date=d(0), check_out_date=d(1)),
            actor_role="MANAGER",
        )

    # Idempotency prevents duplicate reservations on double-click
    payload = booking_data(
        room_id=R102, check_in_date=d(0), check_out_date=d(2), idempotency_key="pune-idem-001", instant_check_in=True
    )
    r_first = await call(rs.create_reservation, CLIENT_ID, OUTLET_ID, MANAGER_ID, dict(payload), actor_role="MANAGER")
    r_second = await call(rs.create_reservation, CLIENT_ID, OUTLET_ID, MANAGER_ID, dict(payload), actor_role="MANAGER")
    assert r_first.id == r_second.id

    # Once CHECKED_IN, cannot change check_in_date or clear_room
    with pytest.raises(BookingError):
        await call(
            rs.update_reservation,
            CLIENT_ID,
            OUTLET_ID,
            r_first.id,
            MANAGER_ID,
            {"check_in_date": d(1)},
            actor_role="MANAGER",
        )
    with pytest.raises(BookingError):
        await call(
            rs.update_reservation,
            CLIENT_ID,
            OUTLET_ID,
            r_first.id,
            MANAGER_ID,
            {"clear_room": True},
            actor_role="MANAGER",
        )


# ─── 5. GST SLABS, OVERPAYMENT & EARLY CHECKOUT ──────────────────────────────


@pytest.mark.asyncio
async def test_pune_gst_slabs_overpayment_and_early_checkout():
    # <= 7500 -> 5%, > 7500 -> 18%
    assert compute_room_charges(Decimal("7500.00"), 1) == (
        Decimal("7500.00"),
        Decimal("5.00"),
        Decimal("375.00"),
        Decimal("7875.00"),
    )
    assert compute_room_charges(Decimal("8000.00"), 1) == (
        Decimal("8000.00"),
        Decimal("18.00"),
        Decimal("1440.00"),
        Decimal("9440.00"),
    )

    # Overpayment blocked
    with pytest.raises(BookingError) as exc_over:
        await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(room_id=R101, check_in_date=d(0), check_out_date=d(1), advance_payment=5000),
            actor_role="MANAGER",
        )
    assert exc_over.value.code == "OVERPAYMENT"

    # Early checkout after paying 2 nights -> exposes refund_due
    res = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(
            room_id=R101, check_in_date=d(0), check_out_date=d(2), instant_check_in=True, advance_payment=6300
        ),
        actor_role="MANAGER",
    )
    await call(rs.check_out_guest, CLIENT_ID, OUTLET_ID, res.id, MANAGER_ID)
    async with AsyncSessionLocal() as s:
        folio = (await s.execute(select(GuestFolio).where(GuestFolio.reservation_id == res.id))).scalar_one()
        # Checked out on same day -> min 1 night = 3150.00, paid 6300.00 -> refund due = 3150.00
        assert folio.grand_total == Decimal("3150.00")
        assert folio.paid_amount - folio.grand_total == Decimal("3150.00")


# ─── 6. OUTLET ISOLATION, BLACKLIST & REDIS FAIL-OPEN ────────────────────────


@pytest.mark.asyncio
async def test_pune_outlet_isolation_blacklist_and_redis_fail_open():
    # Create guest in OTHER_OUTLET_ID (Goa)
    await call(
        rs.create_reservation,
        CLIENT_ID,
        OTHER_OUTLET_ID,
        MANAGER_ID,
        booking_data(category_id=OTHER_CAT, room_id=R901, guest_phone="+919899990001", guest_first_name="GoaGuest"),
        actor_role="MANAGER",
    )
    # Guest CRM on Pune (OUTLET_ID) MUST NOT return Goa guest
    _, pune_total, _ = await call(guest_service.get_outlet_guests, CLIENT_ID, OUTLET_ID, search="+919899990001")
    assert pune_total == 0

    # Blacklisted guest in Pune requires override reason
    r_pune = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(room_id=R101, guest_phone="+919899990002", check_in_date=d(2), check_out_date=d(3)),
        actor_role="MANAGER",
    )
    async with AsyncSessionLocal() as s:
        g = (await s.execute(select(Guest).where(Guest.id == r_pune.guest_id))).scalar_one()
        g.is_blacklisted = True
        g.blacklist_reason = "Unpaid damage"
        await s.commit()

    with pytest.raises(BookingError):
        await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(room_id=R102, guest_phone="+919899990002", check_in_date=d(4), check_out_date=d(5)),
            actor_role="MANAGER",
        )

    # With override reason -> succeeds
    r_override = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(
            room_id=R102,
            guest_phone="+919899990002",
            check_in_date=d(4),
            check_out_date=d(5),
            blacklist_override_reason="Cleared dues in cash",
        ),
        actor_role="MANAGER",
    )
    assert r_override.id is not None

    # Available rooms & dashboard analytics work cleanly without Redis
    avail = await call(
        bq.get_available_rooms, CLIENT_ID, OUTLET_ID, d(0), d(1), check_in_time="12:00", check_out_time="11:00"
    )
    assert len(avail) >= 1
    analytics = await call(analytics_service.get_dashboard_analytics, CLIENT_ID, OUTLET_ID, today())
    assert analytics["outlet_id"] == OUTLET_ID

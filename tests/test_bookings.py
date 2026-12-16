"""Booking module regression + business-rule tests (service layer + GraphQL). Runs on SQLite by default and on
PostgreSQL when TEST_DATABASE_URL is set (see tests/conftest.py)."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select, func

from app.db.session import AsyncSessionLocal
from app.models.reservation import Reservation
from app.models.folio import GuestFolio, FolioPayment
from app.models.guest import Guest
from app.models.room import Room
from app.models.housekeeping import HousekeepingTask, MaintenanceTicket
from app.models.audit_log import OperationalAuditLog
from app.models.idempotency import IdempotencyKey
from app.services.operations import common
from app.services.operations.common import BookingError, compute_room_charges, validate_guest_phone
from app.services.operations import reservation_service as rs
from app.services.operations import folio_service as fs
from app.services.operations import housekeeping_service as hs
from app.services.operations import board_query_service as bq
from app.services import idempotency_service as idem
from app.graphql.queries.operations_queries import map_reservation

from tests.booking_support import (
    reset_and_seed,
    booking_data,
    call,
    d,
    today,
    CLIENT_ID,
    OUTLET_ID,
    OTHER_OUTLET_ID,
    OWNER_ID,
    MANAGER_ID,
    DELUXE,
    SUITE,
    R101,
    R102,
    R103,
    R201,
    R901,
    GOOD_PHONE,
    GOOD_PHONE_2,
)


@pytest_asyncio.fixture(autouse=True)
async def seeded():
    await reset_and_seed()


async def create(role="MANAGER", **kw):
    return await call(rs.create_reservation, CLIENT_ID, OUTLET_ID, MANAGER_ID, booking_data(**kw), actor_role=role)


async def folio_of(res_id):
    async with AsyncSessionLocal() as s:
        return (await s.execute(select(GuestFolio).where(GuestFolio.reservation_id == res_id))).scalars().first()


async def room(room_id):
    async with AsyncSessionLocal() as s:
        return await s.get(Room, room_id)


async def set_room_status(room_id, status):
    async with AsyncSessionLocal() as s:
        r = await s.get(Room, room_id)
        r.status = status
        await s.commit()


async def audit_actions(res_id):
    async with AsyncSessionLocal() as s:
        return [
            a
            for (a,) in (
                await s.execute(
                    select(OperationalAuditLog.action)
                    .where(OperationalAuditLog.entity_id == res_id)
                    .order_by(OperationalAuditLog.id)
                )
            ).all()
        ]


async def expect_error(code, coro):
    with pytest.raises(BookingError) as ei:
        await coro
    assert ei.value.code == code, f"expected {code}, got {ei.value.code}: {ei.value}"
    return ei.value


async def check_in(res_id, room_id=None, role="MANAGER", override=None):
    return await call(rs.check_in_guest, CLIENT_ID, OUTLET_ID, res_id, MANAGER_ID, room_id, role, override)


async def check_out(res_id):
    return await call(rs.check_out_guest, CLIENT_ID, OUTLET_ID, res_id, MANAGER_ID)


async def pay(folio_id, amount, method="CASH", key=None):
    return await call(
        fs.settle_folio_payment,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        {"folio_id": folio_id, "amount": amount, "payment_method": method, "idempotency_key": key},
    )


async def backdate(res_id, ci, co):
    async with AsyncSessionLocal() as s:
        r = await s.get(Reservation, res_id)
        r.check_in_date, r.check_out_date = ci, co
        await s.commit()


# ---------------------------------------------------------------- unit: phone / money / codes
@pytest.mark.parametrize("phone", ["+919812345601", "+14155552671", "98123 45601"])
def test_valid_phones_accepted(phone):
    assert validate_guest_phone(phone) == phone.strip()


@pytest.mark.parametrize(
    "phone,code",
    [
        ("", "PHONE_REQUIRED"),
        (None, "PHONE_REQUIRED"),
        ("   ", "PHONE_REQUIRED"),
        ("abc123", "PHONE_INVALID"),
        ("12345", "PHONE_INVALID"),
        ("+91 99000 00000", "PHONE_PLACEHOLDER"),
        ("0000000000", "PHONE_PLACEHOLDER"),
        ("+911111111111", "PHONE_PLACEHOLDER"),
    ],
)
def test_invalid_phones_rejected(phone, code):
    with pytest.raises(BookingError) as ei:
        validate_guest_phone(phone)
    assert ei.value.code == code


def test_gst_slabs_and_half_up_rounding():
    assert compute_room_charges(Decimal("7499.99"), 1) == (
        Decimal("7499.99"),
        Decimal("12.00"),
        Decimal("900.00"),
        Decimal("8399.99"),
    )
    total, rate, tax, grand = compute_room_charges(Decimal("7500.00"), 2)
    assert (total, rate, tax, grand) == (Decimal("15000.00"), Decimal("18.00"), Decimal("2700.00"), Decimal("17700.00"))
    # 7500.25 * 18% = 1350.045 -> HALF_UP 1350.05 (banker's rounding would give 1350.04)
    assert compute_room_charges(Decimal("7500.25"), 1)[2] == Decimal("1350.05")
    assert compute_room_charges(Decimal("1999"), 1)[2] == Decimal("239.88")


def test_reference_codes_are_unique_and_well_formed():
    codes = {common.generate_random_code("RES") for _ in range(5000)}
    assert len(codes) == 5000
    assert all(c.startswith(f"RES-{common.utc_now().year}-") and len(c.split("-")[2]) == 8 for c in codes)


async def test_generate_unique_code_retries_on_collision(monkeypatch):
    first = await create()
    seq = iter([first.reservation_code, "RES-2099-ZZZZZZZZ"])
    monkeypatch.setattr(common, "generate_random_code", lambda prefix, length=8: next(seq))
    async with AsyncSessionLocal() as s:
        code = await common.generate_unique_code(
            s, Reservation.reservation_code, Reservation.outlet_id, OUTLET_ID, "RES"
        )
    assert code == "RES-2099-ZZZZZZZZ"


# ---------------------------------------------------------------- create
async def test_create_category_pool_booking():
    res = await create()
    assert res.status == "RESERVED" and res.room_id is None
    assert res.rate_per_night == Decimal("3000.00") and res.grand_total == Decimal("6720.00")
    f = await folio_of(res.id)
    assert f.status == "OPEN" and f.balance_due == Decimal("6720.00")
    assert "CREATE_RESERVATION" in await audit_actions(res.id)


async def test_create_uses_room_custom_price_bug08():
    res = await create(room_id=R103)
    assert res.rate_per_night == Decimal("3500.00")


async def test_explicit_negotiated_rate_honoured():
    res = await create(rate_per_night=2500)
    assert res.rate_per_night == Decimal("2500.00")


async def test_create_rejects_missing_phone_bug16():
    await expect_error("PHONE_REQUIRED", create(guest_phone=""))


async def test_create_rejects_placeholder_phone_bug16():
    await expect_error("PHONE_PLACEHOLDER", create(guest_phone="+91 99000 00000"))


async def test_create_rejects_bad_dates():
    await expect_error("INVALID_DATES", create(check_in_date=d(3), check_out_date=d(3)))
    await expect_error("INVALID_DATES", create(check_in_date=d(3), check_out_date=d(1)))


@pytest.mark.parametrize(
    "adults,children,code",
    [
        (0, 0, "INVALID_GUEST_COUNT"),
        (1, -1, "INVALID_GUEST_COUNT"),
        (3, 0, "OCCUPANCY_EXCEEDED"),
        (2, 2, "OCCUPANCY_EXCEEDED"),
    ],
)
async def test_create_validates_guest_counts_and_capacity(adults, children, code):
    await expect_error(code, create(adults_count=adults, children_count=children))


async def test_advance_cannot_exceed_total_bug10():
    await expect_error("OVERPAYMENT", create(advance_payment=999999))


async def test_advance_cannot_be_negative_bug10():
    await expect_error("INVALID_AMOUNT", create(advance_payment=-5))


async def test_full_advance_settles_folio_bug10():
    res = await create(advance_payment=6720)
    f = await folio_of(res.id)
    assert f.status == "SETTLED" and f.balance_due == 0 and res.paid_amount == Decimal("6720.00")


async def test_partial_advance_keeps_folio_open():
    res = await create(advance_payment=1000, payment_method="UPI_QR")
    f = await folio_of(res.id)
    assert f.status == "OPEN" and f.balance_due == Decimal("5720.00")


async def test_invalid_payment_method_rejected():
    await expect_error("INVALID_PAYMENT_METHOD", create(advance_payment=100, payment_method="BITCOIN"))


async def test_room_category_mismatch_rejected():
    await expect_error("ROOM_CATEGORY_MISMATCH", create(room_id=R201))


async def test_overlapping_room_booking_rejected():
    await create(room_id=R101, check_in_date=d(10), check_out_date=d(13))
    await expect_error(
        "ROOM_UNAVAILABLE", create(room_id=R101, check_in_date=d(12), check_out_date=d(15), guest_phone=GOOD_PHONE_2)
    )
    await expect_error(
        "ROOM_UNAVAILABLE", create(room_id=R101, check_in_date=d(9), check_out_date=d(16), guest_phone=GOOD_PHONE_2)
    )


async def test_back_to_back_turnover_allowed():
    await create(room_id=R101, check_in_date=d(10), check_out_date=d(13))
    res = await create(room_id=R101, check_in_date=d(13), check_out_date=d(15), guest_phone=GOOD_PHONE_2)
    assert res.room_id == R101


async def test_category_sold_out_rejected():
    for i in range(3):
        await create(check_in_date=d(20), check_out_date=d(22), guest_phone=f"+91981234560{i + 3}")
    await expect_error("CATEGORY_SOLD_OUT", create(check_in_date=d(21), check_out_date=d(23)))


async def test_maintenance_room_rejected():
    await set_room_status(R102, "MAINTENANCE")
    await expect_error("ROOM_MAINTENANCE", create(room_id=R102))


async def test_maintenance_ticket_window_blocks_room_and_category():
    async with AsyncSessionLocal() as s:
        s.add(
            MaintenanceTicket(
                client_id=CLIENT_ID,
                outlet_id=OUTLET_ID,
                room_id=R101,
                issue_title="Leak",
                is_room_ooo=True,
                status="OPEN",
                blocked_from_date=d(30),
                blocked_to_date=d(32),
            )
        )
        await s.commit()
    await expect_error("ROOM_MAINTENANCE", create(room_id=R101, check_in_date=d(31), check_out_date=d(33)))
    ok = await create(room_id=R101, check_in_date=d(33), check_out_date=d(34))
    assert ok.room_id == R101
    async with AsyncSessionLocal() as s:
        avail = {c["category_id"]: c for c in await bq.get_category_availability(s, CLIENT_ID, OUTLET_ID, d(30), d(31))}
    assert avail[DELUXE]["available_count"] == 2


async def test_two_bookings_same_guest_are_independent_one_room_each():
    a = await create(room_id=R101)
    b = await create(room_id=R102)
    assert a.guest_id == b.guest_id and a.id != b.id
    fa, fb = await folio_of(a.id), await folio_of(b.id)
    assert fa.id != fb.id


# ---------------------------------------------------------------- instant check-in / idempotency
async def test_instant_check_in_is_atomic_bug12():
    res = await create(check_in_date=today(), check_out_date=d(1), instant_check_in=True)
    assert res.status == "CHECKED_IN" and res.room_id is not None and res.actual_check_in_time is not None
    assert (await room(res.room_id)).status == "OCCUPIED"


async def test_instant_check_in_skips_dirty_rooms():
    await set_room_status(R101, "CLEANING")
    res = await create(check_in_date=today(), check_out_date=d(1), instant_check_in=True)
    assert res.room_id != R101


async def test_instant_check_in_without_ready_room_rolls_back():
    for r in (R101, R102, R103):
        await set_room_status(r, "CLEANING")
    await expect_error("NO_READY_ROOM", create(check_in_date=today(), check_out_date=d(1), instant_check_in=True))
    async with AsyncSessionLocal() as s:
        assert (await s.execute(select(func.count(Reservation.id)))).scalar() == 0


async def test_idempotent_replay_returns_same_booking_with_category_bug06():
    a = await create(idempotency_key="key-1")
    b = await create(idempotency_key="key-1")
    assert a.id == b.id
    assert map_reservation(b).category_name == "Deluxe"
    async with AsyncSessionLocal() as s:
        assert (await s.execute(select(func.count(Reservation.id)))).scalar() == 1


async def test_idempotency_key_reuse_with_different_payload_rejected():
    await create(idempotency_key="key-2")
    with pytest.raises(ValueError):
        await create(idempotency_key="key-2", check_out_date=d(5))


async def test_expired_idempotency_record_handles_aware_and_naive_risk07():
    async with AsyncSessionLocal() as s:
        s.add(
            IdempotencyKey(
                client_id=CLIENT_ID,
                outlet_id=OUTLET_ID,
                idempotency_key="old",
                endpoint="x",
                request_hash="h",
                status="COMPLETED",
                expires_at=datetime.now(timezone.utc) - timedelta(days=3),
            )
        )
        await s.commit()
    async with AsyncSessionLocal() as s:
        saved, is_new = await idem.check_or_lock_idempotency(s, CLIENT_ID, OUTLET_ID, "old", "x", "payload")
        assert is_new is True
    async with AsyncSessionLocal() as s:
        removed = await idem.purge_expired_idempotency_keys(s)
    assert removed == 1


# ---------------------------------------------------------------- check-in
async def test_check_in_requires_room():
    res = await create(check_in_date=today(), check_out_date=d(1))
    await expect_error("ROOM_REQUIRED", check_in(res.id))


async def test_check_in_into_dirty_room_rejected_bug11():
    res = await create(check_in_date=today(), check_out_date=d(1))
    await set_room_status(R101, "CLEANING")
    await expect_error("ROOM_NOT_READY", check_in(res.id, R101))


async def test_check_in_into_other_category_rejected():
    res = await create(check_in_date=today(), check_out_date=d(1))
    await expect_error("ROOM_CATEGORY_MISMATCH", check_in(res.id, R201))


async def test_check_in_twice_is_idempotent_bug06():
    res = await create(check_in_date=today(), check_out_date=d(1))
    await check_in(res.id, R101)
    again = await check_in(res.id, R101)
    assert again.status == "CHECKED_IN" and map_reservation(again).category_name == "Deluxe"


async def test_checkout_requires_checked_in():
    res = await create()
    await expect_error("INVALID_STATUS", check_out(res.id))


# ---------------------------------------------------------------- check-out / early checkout / housekeeping
async def test_checkout_dispatches_housekeeping_and_releases_after_cleaning_bug20():
    res = await create(check_in_date=today(), check_out_date=d(1), room_id=R101, advance_payment=3360)
    await check_in(res.id)
    out = await check_out(res.id)
    assert out.status == "CHECKED_OUT"
    assert (await room(R101)).status == "CLEANING"
    assert (await folio_of(res.id)).status == "SETTLED"
    async with AsyncSessionLocal() as s:
        task = (await s.execute(select(HousekeepingTask).where(HousekeepingTask.room_id == R101))).scalars().first()
    await call(hs.update_housekeeping_task, CLIENT_ID, OUTLET_ID, task.id, "IN_PROGRESS", MANAGER_ID, "Started by Ravi")
    assert (await room(R101)).status == "CLEANING"
    done = await call(
        hs.update_housekeeping_task, CLIENT_ID, OUTLET_ID, task.id, "COMPLETED", MANAGER_ID, "Linen changed"
    )
    assert done.notes == "Linen changed"
    assert (await room(R101)).status == "AVAILABLE"


async def test_early_checkout_charges_only_nights_stayed_policy1():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(4))
    await check_in(res.id)
    await backdate(res.id, d(-2), d(2))  # guest arrived 2 nights ago, booked 4 nights, leaves today
    out = await check_out(res.id)
    assert out.check_in_date == d(-2) and out.check_out_date == d(2)  # scheduled dates preserved
    assert out.total_room_charges == Decimal("6000.00") and out.grand_total == Decimal("6720.00")
    f = await folio_of(res.id)
    assert f.grand_total == Decimal("6720.00") and f.balance_due == Decimal("6720.00")
    assert "EARLY_CHECKOUT_ADJUSTMENT" in await audit_actions(res.id)


async def test_early_checkout_overpayment_produces_refund_due_policy1():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(4), advance_payment=13440)
    await check_in(res.id)
    await backdate(res.id, d(-1), d(3))
    await check_out(res.id)
    f = await folio_of(res.id)
    assert f.grand_total == Decimal("3360.00")
    assert rs.refund_due(f) == Decimal("10080.00")


async def test_room_released_after_early_checkout_bug01():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(4))
    await check_in(res.id)
    await backdate(res.id, d(-1), d(3))
    await check_out(res.id)
    await call(hs.update_housekeeping_task, CLIENT_ID, OUTLET_ID, (await _task_id(R101)), "COMPLETED", MANAGER_ID)
    nxt = await create(room_id=R101, check_in_date=d(1), check_out_date=d(2), guest_phone=GOOD_PHONE_2)
    assert nxt.room_id == R101


async def _task_id(room_id):
    async with AsyncSessionLocal() as s:
        return (
            (await s.execute(select(HousekeepingTask.id).where(HousekeepingTask.room_id == room_id))).scalars().first()
        )


# ---------------------------------------------------------------- manual payments (BUG-04)
async def test_partial_then_full_payment_settles_and_keeps_history():
    res = await create()
    f = await folio_of(res.id)
    await pay(f.id, 1000, "UPI_QR")
    await pay(f.id, 2000, "DEBIT_CARD")
    p3 = await pay(f.id, 3720, "BANK_TRANSFER")
    assert p3.payment_method == "BANK_TRANSFER"
    f = await folio_of(res.id)
    assert f.status == "SETTLED" and f.balance_due == 0
    async with AsyncSessionLocal() as s:
        n = (await s.execute(select(func.count(FolioPayment.id)).where(FolioPayment.folio_id == f.id))).scalar()
        r = await s.get(Reservation, res.id)
    assert n == 3 and r.paid_amount == Decimal("6720.00") and r.status == "RESERVED"


async def test_payment_overpayment_rejected():
    res = await create()
    await expect_error("OVERPAYMENT", pay((await folio_of(res.id)).id, 7000))


@pytest.mark.parametrize("amount", [0, -10])
async def test_payment_must_be_positive(amount):
    res = await create()
    await expect_error("INVALID_AMOUNT", pay((await folio_of(res.id)).id, amount))


async def test_payment_invalid_method_rejected():
    res = await create()
    await expect_error("INVALID_PAYMENT_METHOD", pay((await folio_of(res.id)).id, 100, "PAYPAL"))


async def test_payment_after_checkout_with_balance_allowed():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(1))
    await check_in(res.id)
    await check_out(res.id)
    f = await folio_of(res.id)
    assert f.status == "OPEN"
    await pay(f.id, 3360)
    assert (await folio_of(res.id)).status == "SETTLED"


async def test_payment_idempotent_replay_no_duplicate():
    res = await create()
    f = await folio_of(res.id)
    a = await pay(f.id, 500, key="pay-1")
    b = await pay(f.id, 500, key="pay-1")
    assert a.id == b.id
    assert (await folio_of(res.id)).paid_amount == Decimal("500.00")


# ---------------------------------------------------------------- room change / upgrade confirmation (policy 2, BUG-09)
async def test_reassign_same_category_keeps_negotiated_rate():
    res = await create(room_id=R101, rate_per_night=2500)
    moved = await call(rs.reassign_room, CLIENT_ID, OUTLET_ID, res.id, R103, MANAGER_ID)
    assert moved.room_id == R103 and moved.rate_per_night == Decimal("2500.00")


async def test_upgrade_requires_price_confirmation_policy2():
    res = await create(room_id=R101)
    await expect_error(
        "PRICE_CONFIRMATION_REQUIRED", call(rs.reassign_room, CLIENT_ID, OUTLET_ID, res.id, R201, MANAGER_ID)
    )
    async with AsyncSessionLocal() as s:
        r = await s.get(Reservation, res.id)
    assert r.room_id == R101 and r.category_id == DELUXE and r.rate_per_night == Decimal("3000.00")


async def test_confirmed_upgrade_reprices_folio_and_audits_policy2():
    res = await create(room_id=R101)
    up = await call(rs.reassign_room, CLIENT_ID, OUTLET_ID, res.id, R201, MANAGER_ID, True)
    assert up.category_id == SUITE and up.rate_per_night == Decimal("8000.00")
    assert up.grand_total == Decimal("18880.00")  # 16000 + 18% GST
    assert (await folio_of(res.id)).grand_total == Decimal("18880.00")
    async with AsyncSessionLocal() as s:
        log = (
            (
                await s.execute(
                    select(OperationalAuditLog).where(
                        OperationalAuditLog.entity_id == res.id, OperationalAuditLog.action == "ROOM_REASSIGN"
                    )
                )
            )
            .scalars()
            .first()
        )
    assert log.new_state["price_confirmation"]["confirmed_by_user_id"] == MANAGER_ID
    assert log.old_state["category_id"] == DELUXE


async def test_room_change_quote_numbers():
    res = await create(room_id=R101)
    async with AsyncSessionLocal() as s:
        q = await rs.get_room_change_quote(s, CLIENT_ID, OUTLET_ID, res.id, R201)
    assert q["requires_confirmation"] and q["difference"] == Decimal("12160.00")


async def test_in_house_move_creates_housekeeping_for_vacated_room_bug09():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(2))
    await check_in(res.id)
    await call(rs.reassign_room, CLIENT_ID, OUTLET_ID, res.id, R102, MANAGER_ID)
    assert (await room(R101)).status == "CLEANING" and (await room(R102)).status == "OCCUPIED"
    assert await _task_id(R101) is not None


async def test_in_house_move_into_dirty_room_rejected_bug09():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(2))
    await check_in(res.id)
    await set_room_status(R102, "CLEANING")
    await expect_error("ROOM_NOT_READY", call(rs.reassign_room, CLIENT_ID, OUTLET_ID, res.id, R102, MANAGER_ID))


# ---------------------------------------------------------------- edit (BUG-07 / BUG-17 / RISK-05)
async def upd(res_id, **data):
    return await call(rs.update_reservation, CLIENT_ID, OUTLET_ID, res_id, MANAGER_ID, data, actor_role="MANAGER")


async def test_edit_notes_preserves_negotiated_rate_bug07():
    res = await create(rate_per_night=2200)
    out = await upd(res.id, reservation_notes="Late arrival")
    assert out.rate_per_night == Decimal("2200.00") and out.reservation_notes == "Late arrival"


async def test_extend_stay_recalculates_and_reopens_folio():
    res = await create(advance_payment=6720)
    out = await upd(res.id, check_out_date=d(5))
    f = await folio_of(res.id)
    assert out.grand_total == Decimal("13440.00") and f.status == "OPEN" and f.balance_due == Decimal("6720.00")


async def test_shortened_stay_exposes_refund_due():
    res = await create(check_out_date=d(5), advance_payment=13440)
    await upd(res.id, check_out_date=d(2))
    f = await folio_of(res.id)
    assert f.balance_due == 0 and rs.refund_due(f) == Decimal("10080.00") and f.status == "OPEN"


async def test_checkin_date_locked_after_checkin_bug17():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(2))
    await check_in(res.id)
    await expect_error("CHECKIN_DATE_LOCKED", upd(res.id, check_in_date=d(1)))


async def test_terminal_reservations_not_editable_bug17():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(1))
    await check_in(res.id)
    await check_out(res.id)
    await expect_error("INVALID_STATUS", upd(res.id, reservation_notes="x"))
    await expect_error(
        "INVALID_STATUS", call(rs.update_reservation_tags_notes, CLIENT_ID, OUTLET_ID, res.id, ["VIP"], None)
    )


async def test_edit_category_change_requires_confirmation():
    res = await create()
    await expect_error("PRICE_CONFIRMATION_REQUIRED", upd(res.id, category_id=SUITE, adults_count=2))
    out = await upd(res.id, category_id=SUITE, confirm_price_change=True)
    assert out.category_id == SUITE and out.rate_per_night == Decimal("8000.00")


async def test_phone_change_relinks_guest_without_rewriting_history_risk05():
    res = await create()
    old_guest_id = res.guest_id
    out = await upd(res.id, guest_phone=GOOD_PHONE_2, guest_first_name="Ravi")
    assert out.guest_id != old_guest_id
    async with AsyncSessionLocal() as s:
        old = await s.get(Guest, old_guest_id)
    assert old.phone == GOOD_PHONE and old.first_name == "Asha"


async def test_edit_rejects_placeholder_phone():
    res = await create()
    await expect_error("PHONE_PLACEHOLDER", upd(res.id, guest_phone="9900000000"))


# ---------------------------------------------------------------- blacklist (policy 3)
async def blacklist(phone=GOOD_PHONE):
    async with AsyncSessionLocal() as s:
        s.add(
            Guest(
                client_id=CLIENT_ID,
                outlet_id=OUTLET_ID,
                first_name="Bad",
                last_name="Actor",
                phone=phone,
                tags=[],
                notes=[],
                is_blacklisted=True,
                blacklist_reason="Damaged property",
            )
        )
        await s.commit()


async def test_blacklisted_guest_requires_override():
    await blacklist()
    await expect_error("GUEST_BLACKLISTED", create())


async def test_blacklisted_guest_unauthorized_role_cannot_override():
    await blacklist()
    await expect_error("BLACKLIST_OVERRIDE_FORBIDDEN", create(role="STAFF", blacklist_override_reason="Known guest"))


async def test_blacklisted_guest_authorized_override_is_audited():
    await blacklist()
    res = await create(role="OWNER", blacklist_override_reason="GM approved after deposit")
    assert "BLACKLIST_OVERRIDE" in await audit_actions(res.id)


async def test_checkin_of_newly_blacklisted_guest_requires_override():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(1))
    async with AsyncSessionLocal() as s:
        g = await s.get(Guest, res.guest_id)
        g.is_blacklisted = True
        await s.commit()
    await expect_error("GUEST_BLACKLISTED", check_in(res.id))
    out = await check_in(res.id, override="Manager verified ID")
    assert out.status == "CHECKED_IN"


# ---------------------------------------------------------------- cancellation / no-show (policy 5)
async def cancel(res_id, reason="Guest changed plans", retained=None, role="MANAGER"):
    return await call(rs.cancel_reservation, CLIENT_ID, OUTLET_ID, res_id, MANAGER_ID, role, reason, retained)


async def test_cancel_requires_reason():
    res = await create()
    await expect_error("REASON_REQUIRED", cancel(res.id, reason="  "))


async def test_cancel_unpaid_voids_folio_and_releases_room():
    res = await create(room_id=R101)
    out = await cancel(res.id)
    assert out.status == "CANCELLED" and out.refund_status == "NOT_APPLICABLE"
    assert (await folio_of(res.id)).status == "VOID"
    again = await create(room_id=R101, guest_phone=GOOD_PHONE_2)
    assert again.room_id == R101


async def test_cancel_paid_without_policy_requires_staff_amount():
    res = await create(advance_payment=2000)
    await expect_error("CANCELLATION_POLICY_REQUIRED", cancel(res.id))


async def test_cancel_paid_records_refund_calculation_once():
    res = await create(advance_payment=2000)
    out = await cancel(res.id, retained=500)
    assert out.cancellation_fee == Decimal("500.00") and out.refund_amount == Decimal("1500.00")
    assert out.refund_status == "PENDING_MANUAL_REFUND" and out.cancellation_policy_applied
    await expect_error("INVALID_STATUS", cancel(res.id, retained=0))
    async with AsyncSessionLocal() as s:
        n = (await s.execute(select(func.count(FolioPayment.id)))).scalar()
    assert n == 1  # original payment history preserved, no automatic refund transaction


async def test_cancel_retained_amount_bounds():
    res = await create(advance_payment=2000)
    await expect_error("INVALID_AMOUNT", cancel(res.id, retained=2500))


async def test_cannot_cancel_checked_in_guest():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(1))
    await check_in(res.id)
    await expect_error("INVALID_STATUS", cancel(res.id))


async def test_cancel_requires_authorized_role():
    res = await create()
    await expect_error("FORBIDDEN", cancel(res.id, role="STAFF"))


async def test_no_show_before_arrival_date_rejected():
    res = await create(check_in_date=d(2), check_out_date=d(3))
    await expect_error("NO_SHOW_TOO_EARLY", call(rs.mark_no_show, CLIENT_ID, OUTLET_ID, res.id, MANAGER_ID, "MANAGER"))


async def test_no_show_is_distinct_and_releases_room():
    res = await create(room_id=R101, check_in_date=d(1), check_out_date=d(3))
    await backdate(res.id, d(-1), d(1))
    out = await call(rs.mark_no_show, CLIENT_ID, OUTLET_ID, res.id, MANAGER_ID, "MANAGER")
    assert out.status == "NO_SHOW" and out.cancellation_reason == "No-show"
    nxt = await create(room_id=R101, check_in_date=today(), check_out_date=d(1), guest_phone=GOOD_PHONE_2)
    assert nxt.room_id == R101


async def test_payment_on_cancelled_reservation_rejected():
    res = await create(advance_payment=1000)
    await cancel(res.id, retained=1000)
    await expect_error("INVALID_STATUS", pay((await folio_of(res.id)).id, 10))


# ---------------------------------------------------------------- availability & board (BUG-02/03/13)
async def test_available_rooms_covers_full_stay_bug02():
    await create(room_id=R101, check_in_date=d(9), check_out_date=d(10))
    async with AsyncSessionLocal() as s:
        rows = {r["room_id"]: r for r in await bq.get_available_rooms(s, CLIENT_ID, OUTLET_ID, d(1), d(11), DELUXE)}
    assert rows[R101]["is_available"] is False and rows[R102]["is_available"] is True
    assert rows[R103]["effective_price"] == 3500.0


async def test_available_rooms_excludes_own_reservation_bug03():
    res = await create(room_id=R101)
    async with AsyncSessionLocal() as s:
        rows = {
            r["room_id"]: r
            for r in await bq.get_available_rooms(
                s, CLIENT_ID, OUTLET_ID, res.check_in_date, res.check_out_date, None, res.id
            )
        }
    assert rows[R101]["is_available"] is True


async def test_available_rooms_same_day_marks_dirty_room_not_ready():
    await set_room_status(R101, "CLEANING")
    async with AsyncSessionLocal() as s:
        rows = {r["room_id"]: r for r in await bq.get_available_rooms(s, CLIENT_ID, OUTLET_ID, today(), d(1))}
    assert rows[R101]["is_available"] is False and rows[R101]["reason"] == "Needs cleaning"


async def test_overstay_visible_on_board_and_kanban_bug13():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(1))
    await check_in(res.id)
    await backdate(res.id, d(-3), d(-1))
    async with AsyncSessionLocal() as s:
        board = await bq.get_operations_board(s, CLIENT_ID, OUTLET_ID, today())
        kanban = await bq.get_operations_kanban(s, CLIENT_ID, OUTLET_ID, today())
    r101 = next(r for r in board["rooms_data"] if r["room"].id == R101)
    assert r101["computed_status"] == "OCCUPIED"
    assert any(r.id == res.id for r in kanban["in_house"]) and any(r.id == res.id for r in kanban["departures"])
    assert map_reservation(r101["active_reservation"]).is_overstay is True


async def test_tenant_isolation_cross_outlet():
    res = await create()
    await expect_error(
        "RESERVATION_NOT_FOUND", call(rs.check_in_guest, CLIENT_ID, OTHER_OUTLET_ID, res.id, MANAGER_ID, R901)
    )
    async with AsyncSessionLocal() as s:
        assert await rs.validate_room_availability(s, OUTLET_ID, R101, d(1), d(2)) is True
    await expect_error("ROOM_NOT_FOUND", create(room_id=R901))


# ---------------------------------------------------------------- GraphQL layer
@pytest_asyncio.fixture
async def gql():
    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.post("/api/v1/auth/login", json={"email": "manager@test.com", "password": "Manager@123"})
        assert r.status_code == 200, r.text
        ac.cookies.update(r.cookies)

        async def run(query, variables=None):
            resp = await ac.post("/graphql", json={"query": query, "variables": variables or {}})
            assert resp.status_code == 200
            return resp.json()

        yield run


CREATE_M = """mutation($input: CreateReservationInput!) { createReservation(input: $input) {
  id status roomId categoryName grandTotal balanceDue isOverstay guest { phone isBlacklisted } } }"""


def gql_input(**kw):
    base = {
        "categoryId": DELUXE,
        "checkInDate": d(1).isoformat(),
        "checkOutDate": d(3).isoformat(),
        "guestFirstName": "Asha",
        "guestLastName": "Patil",
        "guestPhone": GOOD_PHONE,
        "adultsCount": 2,
    }
    base.update(kw)
    return base


async def test_graphql_create_and_clean_error_codes_risk08(gql):
    ok = await gql(CREATE_M, {"input": gql_input()})
    assert "errors" not in ok, ok
    assert ok["data"]["createReservation"]["categoryName"] == "Deluxe"
    bad = await gql(CREATE_M, {"input": gql_input(guestPhone="+91 99000 00000")})
    assert bad["errors"][0]["extensions"]["code"] == "PHONE_PLACEHOLDER"
    bad_date = await gql(CREATE_M, {"input": gql_input(checkInDate="05-12-2026")})
    assert "YYYY-MM-DD" in bad_date["errors"][0]["message"]


async def test_graphql_one_room_per_reservation_schema(gql):
    out = await gql(CREATE_M, {"input": gql_input(roomIds=[R101, R102])})
    assert "errors" in out  # multi-room input does not exist


async def test_graphql_payment_and_folio_flow(gql):
    created = await gql(CREATE_M, {"input": gql_input()})
    res_id = created["data"]["createReservation"]["id"]
    folio = await gql(
        "query($id:Int!){ guestFolio(reservationId:$id){ id balanceDue refundDue payments{ id } } }", {"id": res_id}
    )
    fid = folio["data"]["guestFolio"]["id"]
    paid = await gql(
        """mutation($i:SettlePaymentInput!){ settleFolioPayment(input:$i){ id amount paymentMethod } }""",
        {"i": {"folioId": fid, "amount": 1000, "paymentMethod": "UPI_QR"}},
    )
    assert "errors" not in paid, paid
    after = await gql(
        "query($id:Int!){ guestFolio(reservationId:$id){ balanceDue status payments{ amount paymentMethod } } }",
        {"id": res_id},
    )
    assert after["data"]["guestFolio"]["balanceDue"] == 5720.0
    assert after["data"]["guestFolio"]["payments"][0]["paymentMethod"] == "UPI_QR"
    hist = await gql("query($id:Int!){ reservationHistory(reservationId:$id){ action } }", {"id": res_id})
    actions = [h["action"] for h in hist["data"]["reservationHistory"]]
    assert "CREATE_RESERVATION" in actions and "SETTLE_PAYMENT" in actions


async def test_graphql_available_rooms_and_cancel(gql):
    rooms = await gql(
        "query($a:String!,$b:String!){ availableRooms(checkInDate:$a, checkOutDate:$b){ roomId isAvailable reason effectivePrice } }",
        {"a": d(1).isoformat(), "b": d(3).isoformat()},
    )
    assert "errors" not in rooms, rooms
    assert len(rooms["data"]["availableRooms"]) == 4
    created = await gql(CREATE_M, {"input": gql_input()})
    rid = created["data"]["createReservation"]["id"]
    out = await gql(
        "mutation($i:CancelReservationInput!){ cancelReservation(input:$i){ status refundStatus } }",
        {"i": {"reservationId": rid, "reason": "Plans changed"}},
    )
    assert out["data"]["cancelReservation"]["status"] == "CANCELLED"


async def test_graphql_requires_authentication():
    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post("/graphql", json={"query": CREATE_M, "variables": {"input": gql_input()}})
    assert "Authentication required" in resp.json()["errors"][0]["message"]


async def test_revert_check_out_restores_in_house_room_and_clears_cleaning():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(2), instant_check_in=True)
    assert res.status == "CHECKED_IN"
    async with AsyncSessionLocal() as s:
        assert (await s.get(Room, R101)).status == "OCCUPIED"

    # Check out -> room becomes CLEANING + pending departure housekeeping task created
    checked_out = await check_out(res.id)
    assert checked_out.status == "CHECKED_OUT"
    async with AsyncSessionLocal() as s:
        assert (await s.get(Room, R101)).status == "CLEANING"
        hk_before = (
            (
                await s.execute(
                    select(HousekeepingTask).where(
                        HousekeepingTask.room_id == R101, HousekeepingTask.status == "PENDING"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(hk_before) == 1

    # Revert check-out back to In-House -> room returns to OCCUPIED, tariff restored, pending cleaning cleared
    reverted = await call(rs.revert_check_out, CLIENT_ID, OUTLET_ID, res.id, MANAGER_ID, "Guest extended stay")
    assert reverted.status == "CHECKED_IN"
    assert reverted.actual_check_out_time is None
    assert common.money(reverted.grand_total) == common.money(res.grand_total)
    async with AsyncSessionLocal() as s:
        assert (await s.get(Room, R101)).status == "OCCUPIED"
        hk_after = (
            (
                await s.execute(
                    select(HousekeepingTask).where(
                        HousekeepingTask.room_id == R101, HousekeepingTask.status == "PENDING"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(hk_after) == 0


async def test_revert_check_out_blocked_when_room_reoccupied():
    res1 = await create(room_id=R101, check_in_date=today(), check_out_date=d(1), instant_check_in=True)
    await check_out(res1.id)
    await set_room_status(R101, "AVAILABLE")
    # Another guest checks into R101
    await create(
        room_id=R101, check_in_date=today(), check_out_date=d(1), guest_phone=GOOD_PHONE_2, instant_check_in=True
    )
    await expect_error(
        "ROOM_UNAVAILABLE",
        call(rs.revert_check_out, CLIENT_ID, OUTLET_ID, res1.id, MANAGER_ID),
    )


async def test_occupied_room_hidden_from_cleaning_and_room_board_revert_to_cleaning():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(1), instant_check_in=True)
    assert res.status == "CHECKED_IN"

    # Occupied room cannot be sent to cleaning until guest checks out
    await expect_error("ROOM_OCCUPIED", call(hs.mark_room_for_cleaning, CLIENT_ID, OUTLET_ID, R101, MANAGER_ID))

    # Even if a stale PENDING task exists on an occupied room, Housekeeping Hub hides it until check-out
    async with AsyncSessionLocal() as s:
        s.add(
            HousekeepingTask(
                client_id=CLIENT_ID,
                outlet_id=OUTLET_ID,
                room_id=R101,
                task_type="STAYOVER_CLEAN",
                priority="NORMAL",
                status="PENDING",
                room_status_before="DIRTY",
                room_status_after="CLEAN",
            )
        )
        await s.commit()
    async with AsyncSessionLocal() as s:
        hk_occupied = await bq.get_housekeeping_board(s, CLIENT_ID, OUTLET_ID, target_date=today())
    assert all(t.room_id != R101 for t in hk_occupied["active_tasks"])

    # After check-out, room appears in Housekeeping Hub PENDING filter
    await check_out(res.id)
    async with AsyncSessionLocal() as s:
        hk_pending = await bq.get_housekeeping_board(
            s, CLIENT_ID, OUTLET_ID, status_filter="PENDING", target_date=today()
        )
    r101_tasks = [t for t in hk_pending["active_tasks"] if t.room_id == R101]
    assert len(r101_tasks) >= 1

    # Complete cleaning -> room becomes AVAILABLE and shows under COMPLETED status filter
    await call(hs.update_housekeeping_task, CLIENT_ID, OUTLET_ID, r101_tasks[0].id, "COMPLETED", MANAGER_ID)
    async with AsyncSessionLocal() as s:
        assert (await s.get(Room, R101)).status == "AVAILABLE"
        hk_completed = await bq.get_housekeeping_board(
            s, CLIENT_ID, OUTLET_ID, status_filter="COMPLETED", target_date=today()
        )
    assert any(t.id == r101_tasks[0].id for t in hk_completed["active_tasks"])

    # Revert vacant room back to cleaning from Room Board -> room becomes CLEANING & new PENDING task appears
    reverted_task = await call(hs.mark_room_for_cleaning, CLIENT_ID, OUTLET_ID, R101, MANAGER_ID, "Reclean bathroom")
    assert reverted_task.status == "PENDING"
    async with AsyncSessionLocal() as s:
        assert (await s.get(Room, R101)).status == "CLEANING"
        hk_after = await bq.get_housekeeping_board(
            s, CLIENT_ID, OUTLET_ID, status_filter="PENDING", target_date=today()
        )
    assert any(t.id == reverted_task.id for t in hk_after["active_tasks"])

    # Inspecting an older COMPLETED task must NOT release the room while the newer PENDING task is still active
    await call(hs.update_housekeeping_task, CLIENT_ID, OUTLET_ID, r101_tasks[0].id, "INSPECTED", MANAGER_ID)
    async with AsyncSessionLocal() as s:
        assert (await s.get(Room, R101)).status == "CLEANING"


async def test_edit_in_house_reservation_allows_own_occupied_room():
    res1 = await create(room_id=R101, check_in_date=today(), check_out_date=d(1), instant_check_in=True)
    await create(
        room_id=R102, check_in_date=today(), check_out_date=d(1), guest_phone=GOOD_PHONE_2, instant_check_in=True
    )

    # Extending res1 in its own room R101 must show R101 as available ("Current Room") while R102 stays occupied
    async with AsyncSessionLocal() as s:
        rows = {
            r["room_id"]: r
            for r in await bq.get_available_rooms(
                s, CLIENT_ID, OUTLET_ID, today(), d(4), exclude_reservation_id=res1.id
            )
        }
    assert rows[R101]["is_available"] is True
    assert rows[R101]["is_ready"] is True
    assert rows[R101]["reason"] == "Current Room"
    assert rows[R102]["is_available"] is False

    # Saving the extended checkout date succeeds without self-conflict
    updated = await call(rs.update_reservation, CLIENT_ID, OUTLET_ID, res1.id, MANAGER_ID, {"check_out_date": d(4)})
    assert updated.check_out_date == d(4)
    assert updated.room_id == R101


async def test_reservations_page_overstay_filter_returns_only_overstays():
    overstay_res = await create(room_id=R101, check_in_date=today(), check_out_date=d(1), instant_check_in=True)
    await backdate(overstay_res.id, d(-3), d(-1))
    normal_res = await create(
        room_id=R102, check_in_date=today(), check_out_date=d(2), guest_phone=GOOD_PHONE_2, instant_check_in=True
    )

    async with AsyncSessionLocal() as s:
        page = await bq.get_reservations_page(s, CLIENT_ID, OUTLET_ID, target_date=today(), status_filter="OVERSTAY")
    assert page["overstay_count"] == 1
    assert page["total_count"] == 1
    assert [r.id for r in page["items"]] == [overstay_res.id]
    assert normal_res.id not in [r.id for r in page["items"]]


async def test_housekeeping_carries_uncleaned_rooms_to_next_days_until_cleaned():
    res = await create(room_id=R101, check_in_date=today(), check_out_date=d(1), instant_check_in=True)
    await check_out(res.id)

    # Uncleaned room (PENDING) shows on today, tomorrow, and future days — but NOT on yesterday
    async with AsyncSessionLocal() as s:
        hk_prev = await bq.get_housekeeping_board(s, CLIENT_ID, OUTLET_ID, target_date=d(-1))
        hk_today = await bq.get_housekeeping_board(s, CLIENT_ID, OUTLET_ID, target_date=today())
        hk_next1 = await bq.get_housekeeping_board(s, CLIENT_ID, OUTLET_ID, target_date=d(1))
        hk_next3 = await bq.get_housekeeping_board(s, CLIENT_ID, OUTLET_ID, target_date=d(3))
    assert all(t.room_id != R101 for t in hk_prev["active_tasks"])
    r101_tasks = [t for t in hk_today["active_tasks"] if t.room_id == R101]
    assert len(r101_tasks) == 1
    assert any(t.id == r101_tasks[0].id for t in hk_next1["active_tasks"])
    assert any(t.id == r101_tasks[0].id for t in hk_next3["active_tasks"])
    assert hk_next1["dirty_count"] >= 1
    assert hk_next3["dirty_count"] >= 1

    # Still carries forward while IN_PROGRESS
    await call(hs.update_housekeeping_task, CLIENT_ID, OUTLET_ID, r101_tasks[0].id, "IN_PROGRESS", MANAGER_ID)
    async with AsyncSessionLocal() as s:
        hk_inprog_next = await bq.get_housekeeping_board(s, CLIENT_ID, OUTLET_ID, target_date=d(2))
    assert any(t.id == r101_tasks[0].id and t.status == "IN_PROGRESS" for t in hk_inprog_next["active_tasks"])

    # Once marked COMPLETED (cleaned), it disappears from next days while staying visible on today
    await call(hs.update_housekeeping_task, CLIENT_ID, OUTLET_ID, r101_tasks[0].id, "COMPLETED", MANAGER_ID)
    async with AsyncSessionLocal() as s:
        hk_done_today = await bq.get_housekeeping_board(
            s, CLIENT_ID, OUTLET_ID, status_filter="COMPLETED", target_date=today()
        )
        hk_done_next1 = await bq.get_housekeeping_board(s, CLIENT_ID, OUTLET_ID, target_date=d(1))
        hk_done_next3 = await bq.get_housekeeping_board(s, CLIENT_ID, OUTLET_ID, target_date=d(3))
    assert any(t.id == r101_tasks[0].id for t in hk_done_today["active_tasks"])
    assert all(t.id != r101_tasks[0].id for t in hk_done_next1["active_tasks"])
    assert all(t.id != r101_tasks[0].id for t in hk_done_next3["active_tasks"])
    assert hk_done_next1["dirty_count"] == 0
    assert hk_done_next3["dirty_count"] == 0

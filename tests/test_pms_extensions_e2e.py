"""End-to-End Test Suite for Real-World PMS Extensions:
- Date-range OOO Maintenance Tickets (create, conflict check, future-only block, resolve)
- Waitlisted Guests (create when sold out, guards, match on cancel, promote to RESERVED)
- Accompanying Guests (MISSING-05)
- Folio Discounts & Refunds (MISSING-06, 07)
- Stay-Over Cleaning on OCCUPIED rooms (MISSING-09)
- Extra-Adult Pricing (MISSING-02), Dynamic Rate Calendar (MISSING-03), Night Audit (MISSING-11)
- Front-desk unpaid cancel permission (MISSING-16)
"""

from decimal import Decimal
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.db.session import AsyncSessionLocal
from app.models.folio import GuestFolio
from app.models.room import Room
from app.models.room_category import RoomCategory
from app.services.operations import housekeeping_service as hs
from app.services.operations import maintenance_service as ms
from app.services.operations import pms_extensions_service as px
from app.services.operations import reservation_service as rs
from app.services.operations.common import BookingError

from tests.booking_support import (
    CLIENT_ID,
    DELUXE,
    GOOD_PHONE,
    GOOD_PHONE_2,
    MANAGER_ID,
    OUTLET_ID,
    R101,
    R102,
    R103,
    SUITE,
    booking_data,
    call,
    d,
    reset_and_seed,
)


@pytest_asyncio.fixture(autouse=True)
async def _setup_db():
    await reset_and_seed()


@pytest.mark.asyncio
async def test_maintenance_date_range_ooo_blocks_only_target_dates():
    # Schedule future OOO on Room 101 for d(5)..d(8)
    ticket = await call(
        ms.create_maintenance_ticket,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        R101,
        "Bathroom tile repair",
        severity="MAJOR",
        is_room_ooo=True,
        blocked_from_date=d(5),
        blocked_to_date=d(8),
    )
    assert ticket.status == "OPEN"

    # Room 101 stays AVAILABLE today and can be booked for d(0)..d(3)
    res_before = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(room_id=R101, check_in_date=d(0), check_out_date=d(3)),
        actor_role="MANAGER",
    )
    assert res_before.id is not None

    # Booking overlapping d(5)..d(8) MUST fail
    with pytest.raises(BookingError) as exc_ooo:
        await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(room_id=R101, guest_phone=GOOD_PHONE_2, check_in_date=d(4), check_out_date=d(6)),
            actor_role="MANAGER",
        )
    assert exc_ooo.value.code == "ROOM_MAINTENANCE"

    # Creating another OOO ticket overlapping d(0)..d(3) reservation MUST fail
    with pytest.raises(BookingError) as exc_conflict:
        await call(
            ms.create_maintenance_ticket,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            R101,
            "Overlapping repair",
            is_room_ooo=True,
            blocked_from_date=d(1),
            blocked_to_date=d(2),
        )
    assert exc_conflict.value.code == "MAINTENANCE_CONFLICT"

    # Resolving ticket frees d(5)..d(8) for booking
    resolved = await call(ms.resolve_maintenance_ticket, CLIENT_ID, OUTLET_ID, ticket.id, MANAGER_ID, "RESOLVED")
    assert resolved.status == "RESOLVED"
    res_after = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(room_id=R101, guest_phone=GOOD_PHONE_2, check_in_date=d(5), check_out_date=d(7)),
        actor_role="MANAGER",
    )
    assert res_after.id is not None


@pytest.mark.asyncio
async def test_waitlist_full_lifecycle_and_edge_cases():
    # Sell out Suite (only 1 room: R201) for d(1)..d(3)
    res1 = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(category_id=SUITE, room_id=R103 if False else None, check_in_date=d(1), check_out_date=d(3)),
        actor_role="MANAGER",
    )
    assert res1.status == "RESERVED"

    # Normal booking now fails (sold out)
    with pytest.raises(BookingError) as exc_sold:
        await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(category_id=SUITE, guest_phone=GOOD_PHONE_2, check_in_date=d(1), check_out_date=d(3)),
            actor_role="MANAGER",
        )
    assert exc_sold.value.code == "CATEGORY_SOLD_OUT"

    # Waitlist + instant_check_in MUST fail
    with pytest.raises(BookingError):
        await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(
                category_id=SUITE,
                guest_phone=GOOD_PHONE_2,
                check_in_date=d(1),
                check_out_date=d(3),
                is_waitlisted=True,
                instant_check_in=True,
            ),
            actor_role="MANAGER",
        )

    # Waitlist + advance payment MUST fail
    with pytest.raises(BookingError):
        await call(
            rs.create_reservation,
            CLIENT_ID,
            OUTLET_ID,
            MANAGER_ID,
            booking_data(
                category_id=SUITE,
                guest_phone=GOOD_PHONE_2,
                check_in_date=d(1),
                check_out_date=d(3),
                is_waitlisted=True,
                advance_payment=500,
            ),
            actor_role="MANAGER",
        )

    # Valid waitlist booking succeeds
    wl = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(
            category_id=SUITE,
            guest_phone=GOOD_PHONE_2,
            guest_first_name="WaitlistVIP",
            check_in_date=d(1),
            check_out_date=d(3),
            is_waitlisted=True,
        ),
        actor_role="MANAGER",
    )
    assert wl.status == "WAITLISTED"
    assert wl.room_id is None

    # Promote while still sold out MUST fail
    with pytest.raises(BookingError) as exc_promo:
        await call(px.promote_waitlisted_reservation, CLIENT_ID, OUTLET_ID, wl.id, MANAGER_ID)
    assert exc_promo.value.code == "CATEGORY_SOLD_OUT"

    # Unpaid reservation cancelled by RECEPTIONIST role (MISSING-16)
    await call(rs.cancel_reservation, CLIENT_ID, OUTLET_ID, res1.id, MANAGER_ID, "RECEPTIONIST", "Guest changed plans")

    # Waitlist match finder detects wl
    matches = await call(px.find_waitlist_matches, CLIENT_ID, OUTLET_ID, SUITE, d(1), d(3))
    assert len(matches) == 1 and matches[0].id == wl.id

    # Promote succeeds now!
    promoted = await call(px.promote_waitlisted_reservation, CLIENT_ID, OUTLET_ID, wl.id, MANAGER_ID)
    assert promoted.status == "RESERVED"


@pytest.mark.asyncio
async def test_accompanying_guests_discounts_refunds_stayover_extra_bed_and_night_audit():
    # Configure extra adult charge on Deluxe
    async with AsyncSessionLocal() as s:
        cat = (await s.execute(select(RoomCategory).where(RoomCategory.id == DELUXE))).scalar_one()
        cat.max_adults = 3
        cat.base_adults = 2
        cat.extra_adult_charge = Decimal("800.00")
        await s.commit()

    # 3 adults on Deluxe -> 3000 + 800 = 3800/night
    res = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(
            category_id=DELUXE,
            room_id=R101,
            check_in_date=d(0),
            check_out_date=d(2),
            adults_count=3,
            instant_check_in=True,
            advance_payment=7980,
            payment_method="UPI_QR",
        ),
        actor_role="MANAGER",
    )
    assert res.rate_per_night == Decimal("3800.00")

    # Accompanying guest (MISSING-05)
    co = await call(
        px.add_reservation_guest,
        CLIENT_ID,
        OUTLET_ID,
        res.id,
        {"full_name": "Meera Patil", "id_type": "Aadhaar", "id_number": "1234-5678-9012"},
    )
    assert co.full_name == "Meera Patil"

    # Stay-over clean on OCCUPIED room (MISSING-09)
    hk_task = await call(hs.mark_room_for_cleaning, CLIENT_ID, OUTLET_ID, R101, MANAGER_ID, task_type="STAYOVER_CLEAN")
    await call(hs.update_housekeeping_task, CLIENT_ID, OUTLET_ID, hk_task.id, "COMPLETED", MANAGER_ID)
    async with AsyncSessionLocal() as s:
        rm = (await s.execute(select(Room).where(Room.id == R101))).scalar_one()
        assert rm.status == "OCCUPIED"

    # Apply Folio Discount + Issue Refund so folio closes cleanly (MISSING-06, 07)
    async with AsyncSessionLocal() as s:
        folio = (await s.execute(select(GuestFolio).where(GuestFolio.reservation_id == res.id))).scalar_one()
        fid = folio.id
    discounted = await call(
        px.apply_folio_discount, CLIENT_ID, OUTLET_ID, MANAGER_ID, fid, "AMOUNT", Decimal("500.00"), "VIP courtesy"
    )
    assert discounted.discount_amount == Decimal("500.00")
    refundable = discounted.paid_amount - discounted.grand_total
    assert refundable > Decimal("0.00")
    refund_rec = await call(
        px.record_folio_refund, CLIENT_ID, OUTLET_ID, MANAGER_ID, fid, refundable, "UPI_QR", "Early settlement refund"
    )
    assert refund_rec.status == "REFUNDED"

    # Night Audit preview & run (MISSING-11)
    preview = await call(px.preview_night_audit, CLIENT_ID, OUTLET_ID, d(0))
    assert preview["occupied_rooms"] == 1
    audit = await call(px.run_night_audit, CLIENT_ID, OUTLET_ID, MANAGER_ID, d(0), notes="All checked")
    assert audit.status == "COMPLETED"


@pytest.mark.asyncio
async def test_graphql_end_to_end_with_edge_cases():
    """Executes the exact frontend GraphQL queries & mutations end-to-end against Strawberry schema."""
    from types import SimpleNamespace
    from app.core.context import UserContext
    from app.graphql.schema import schema

    ctx = SimpleNamespace(
        user=UserContext(
            user_id=MANAGER_ID,
            client_id=CLIENT_ID,
            outlet_id=OUTLET_ID,
            role="MANAGER",
            allowed_outlets=[OUTLET_ID],
        )
    )

    async def gql(query: str, variables: dict | None = None):
        res = await schema.execute(query, variable_values=variables or {}, context_value=ctx)
        return res

    # 1. OperationsBoard with guestNameSnapshot & OTA fields
    board_res = await gql(
        """
        query GetOperationsBoard($dateStr: String!) {
          operationsBoard(dateStr: $dateStr) {
            date
            rooms {
              id
              roomNumber
              activeReservation {
                id
                reservationCode
                otaBookingRef
                otaCommissionPct
                isPrepaidByOta
                guestNameSnapshot
              }
            }
          }
        }
        """,
        {"dateStr": d(0).isoformat()},
    )
    assert board_res.errors is None, board_res.errors
    assert len(board_res.data["operationsBoard"]["rooms"]) >= 1

    # 2. Maintenance Ticket GraphQL CRUD + overlap conflict edge case
    ooo_res = await gql(
        """
        mutation CreateMaintenanceTicket(
          $roomId: Int!, $issueTitle: String!, $severity: String, $blockedFromDate: String, $blockedToDate: String
        ) {
          createMaintenanceTicket(
            roomId: $roomId, issueTitle: $issueTitle, severity: $severity,
            blockedFromDate: $blockedFromDate, blockedToDate: $blockedToDate
          ) {
            id roomId roomNumber issueTitle severity status isRoomOoo blockedFromDate blockedToDate
          }
        }
        """,
        {
            "roomId": R102,
            "issueTitle": "Plumbing leak",
            "severity": "MAJOR",
            "blockedFromDate": d(4).isoformat(),
            "blockedToDate": d(6).isoformat(),
        },
    )
    assert ooo_res.errors is None, ooo_res.errors
    ticket_id = ooo_res.data["createMaintenanceTicket"]["id"]

    list_ooo = await gql(
        """
        query GetMaintenanceTickets($status: String, $roomId: Int) {
          maintenanceTickets(status: $status, roomId: $roomId) {
            id roomId roomNumber issueTitle status isRoomOoo blockedFromDate blockedToDate
          }
        }
        """,
        {"status": "OPEN", "roomId": R102},
    )
    assert list_ooo.errors is None, list_ooo.errors
    assert len(list_ooo.data["maintenanceTickets"]) == 1

    # 3. Waitlist via GraphQL: sell out Suite (R201), reject advance on waitlist, create waitlist, cancel, promote
    r_suite = await gql(
        """
        mutation CreateRes($input: CreateReservationInput!) {
          createReservation(input: $input) { id reservationCode status roomId otaBookingRef guestNameSnapshot }
        }
        """,
        {
            "input": {
                "categoryId": SUITE,
                "checkInDate": d(1).isoformat(),
                "checkOutDate": d(3).isoformat(),
                "guestFirstName": "Aarav",
                "guestLastName": "Mehta",
                "guestPhone": GOOD_PHONE,
                "bookingSource": "MMT",
                "otaBookingRef": "MMT-9911",
                "otaCommissionPct": 18.0,
                "isPrepaidByOta": True,
                "adultsCount": 2,
                "childrenCount": 0,
            }
        },
    )
    assert r_suite.errors is None, r_suite.errors
    suite_res_id = r_suite.data["createReservation"]["id"]
    assert r_suite.data["createReservation"]["otaBookingRef"] == "MMT-9911"

    # Edge case: Waitlist + advancePayment > 0 must error
    bad_wl = await gql(
        """
        mutation CreateRes($input: CreateReservationInput!) {
          createReservation(input: $input) { id status }
        }
        """,
        {
            "input": {
                "categoryId": SUITE,
                "checkInDate": d(1).isoformat(),
                "checkOutDate": d(3).isoformat(),
                "guestFirstName": "BadWL",
                "guestLastName": "Guest",
                "guestPhone": GOOD_PHONE_2,
                "isWaitlisted": True,
                "advancePayment": 500,
                "adultsCount": 1,
                "childrenCount": 0,
            }
        },
    )
    assert bad_wl.errors is not None

    # Valid Waitlist creation
    good_wl = await gql(
        """
        mutation CreateRes($input: CreateReservationInput!) {
          createReservation(input: $input) { id status roomId }
        }
        """,
        {
            "input": {
                "categoryId": SUITE,
                "checkInDate": d(1).isoformat(),
                "checkOutDate": d(3).isoformat(),
                "guestFirstName": "GoodWL",
                "guestLastName": "Guest",
                "guestPhone": GOOD_PHONE_2,
                "isWaitlisted": True,
                "adultsCount": 1,
                "childrenCount": 0,
            }
        },
    )
    assert good_wl.errors is None, good_wl.errors
    wl_id = good_wl.data["createReservation"]["id"]
    assert good_wl.data["createReservation"]["status"] == "WAITLISTED"

    # Promote while sold out must error
    promo_fail = await gql(
        """
        mutation Promote($id: Int!) { promoteWaitlistReservation(reservationId: $id) { id status } }
        """,
        {"id": wl_id},
    )
    assert promo_fail.errors is not None

    # Cancel suite_res_id then promote wl_id
    cancel_res = await gql(
        """
        mutation Cancel($id: Int!) { cancelReservation(input: { reservationId: $id, reason: "Guest cancelled" }) { id status } }
        """,
        {"id": suite_res_id},
    )
    assert cancel_res.errors is None, cancel_res.errors

    promo_ok = await gql(
        """
        mutation Promote($id: Int!) { promoteWaitlistReservation(reservationId: $id) { id status } }
        """,
        {"id": wl_id},
    )
    assert promo_ok.errors is None, promo_ok.errors
    assert promo_ok.data["promoteWaitlistReservation"]["status"] == "RESERVED"

    # 4. Accompanying Guests GraphQL CRUD
    add_cg = await gql(
        """
        mutation AddCG($reservationId: Int!, $fullName: String!, $idType: String, $idNumber: String) {
          addReservationGuest(reservationId: $reservationId, fullName: $fullName, idType: $idType, idNumber: $idNumber) {
            id fullName idType idNumber isPrimary
          }
        }
        """,
        {"reservationId": wl_id, "fullName": "Neha Sharma", "idType": "Aadhaar", "idNumber": "9999-8888-7777"},
    )
    assert add_cg.errors is None, add_cg.errors
    cg_id = add_cg.data["addReservationGuest"]["id"]

    list_cg = await gql(
        """
        query GetCG($reservationId: Int!) {
          reservationGuests(reservationId: $reservationId) { id fullName idType idNumber }
        }
        """,
        {"reservationId": wl_id},
    )
    assert list_cg.errors is None, list_cg.errors
    assert len(list_cg.data["reservationGuests"]) == 1

    rm_cg = await gql(
        """
        mutation RmCG($guestRecordId: Int!) { removeReservationGuest(guestRecordId: $guestRecordId) }
        """,
        {"guestRecordId": cg_id},
    )
    assert rm_cg.errors is None and rm_cg.data["removeReservationGuest"] is True

    # 5. Folio Discount, Company Billing, Refund + Edge Cases
    folio_q = await gql(
        """
        query GetFolio($reservationId: Int!) {
          guestFolio(reservationId: $reservationId) {
            id subtotal grandTotal paidAmount balanceDue refundDue discountAmount discountReason companyName companyGstin folioType
          }
        }
        """,
        {"reservationId": wl_id},
    )
    assert folio_q.errors is None, folio_q.errors
    fid = folio_q.data["guestFolio"]["id"]
    grand_before = folio_q.data["guestFolio"]["grandTotal"]

    # Pay full amount first
    pay_res = await gql(
        """
        mutation Pay($folioId: Int!, $amount: Float!) {
          settleFolioPayment(input: { folioId: $folioId, amount: $amount, paymentMethod: UPI_QR }) { id status }
        }
        """,
        {"folioId": fid, "amount": grand_before},
    )
    assert pay_res.errors is None, pay_res.errors

    # Discount > subtotal must fail
    bad_disc = await gql(
        """
        mutation Disc($folioId: Int!, $value: Float!) {
          applyFolioDiscount(folioId: $folioId, discountType: "AMOUNT", value: $value, reason: "Too big") { id }
        }
        """,
        {"folioId": fid, "value": 999999.0},
    )
    assert bad_disc.errors is not None

    # Valid discount creates refundable balance
    good_disc = await gql(
        """
        mutation Disc($folioId: Int!) {
          applyFolioDiscount(folioId: $folioId, discountType: "AMOUNT", value: 500, reason: "Courtesy") {
            id discountAmount discountReason refundDue status
          }
        }
        """,
        {"folioId": fid},
    )
    assert good_disc.errors is None, good_disc.errors
    refund_due = good_disc.data["applyFolioDiscount"]["refundDue"]
    assert refund_due > 0

    # Refund > refundDue must fail
    bad_ref = await gql(
        """
        mutation Ref($folioId: Int!, $amount: Float!) {
          recordFolioRefund(folioId: $folioId, amount: $amount, paymentMethod: UPI_QR, reason: "Over") { id }
        }
        """,
        {"folioId": fid, "amount": refund_due + 100},
    )
    assert bad_ref.errors is not None

    # Valid refund + Company GSTIN
    good_ref = await gql(
        """
        mutation Ref($folioId: Int!, $amount: Float!) {
          recordFolioRefund(folioId: $folioId, amount: $amount, paymentMethod: UPI_QR, reason: "Settlement") {
            id status amount
          }
        }
        """,
        {"folioId": fid, "amount": refund_due},
    )
    assert good_ref.errors is None, good_ref.errors
    assert good_ref.data["recordFolioRefund"]["status"] == "REFUNDED"

    comp_res = await gql(
        """
        mutation Comp($folioId: Int!) {
          updateFolioCompanyBilling(folioId: $folioId, folioType: "COMPANY", companyName: "Infosys", companyGstin: "29AABCI1681G1Z0") {
            id companyName companyGstin folioType
          }
        }
        """,
        {"folioId": fid},
    )
    assert comp_res.errors is None, comp_res.errors
    assert comp_res.data["updateFolioCompanyBilling"]["companyName"] == "Infosys"

    # 6. Resolve Maintenance Ticket
    res_ooo = await gql(
        """
        mutation Resolve($ticketId: Int!) {
          resolveMaintenanceTicket(ticketId: $ticketId, resolutionStatus: "RESOLVED") { id status isRoomOoo }
        }
        """,
        {"ticketId": ticket_id},
    )
    assert res_ooo.errors is None, res_ooo.errors
    assert res_ooo.data["resolveMaintenanceTicket"]["status"] == "RESOLVED"

    # 7. Night Audit Preview, Run, History, Double-Run Guard
    na_prev = await gql(
        """
        query Prev($auditDate: String!) {
          nightAuditPreview(auditDate: $auditDate) {
            auditDate isClosed totalRooms occupiedRooms occupancyPct roomRevenue adr revpar openPosCount
            noShowCandidates { id reservationCode roomNumber guest { id fullName } }
            overstays { id reservationCode roomNumber guest { id fullName } }
          }
        }
        """,
        {"auditDate": d(0).isoformat()},
    )
    assert na_prev.errors is None, na_prev.errors
    assert na_prev.data["nightAuditPreview"]["isClosed"] is False

    na_run = await gql(
        """
        mutation Run($auditDate: String!) {
          runNightAudit(auditDate: $auditDate, notes: "E2E Night Audit") {
            id auditDate status occupiedRooms totalRooms roomRevenue adr revpar notes
          }
        }
        """,
        {"auditDate": d(0).isoformat()},
    )
    assert na_run.errors is None, na_run.errors
    assert na_run.data["runNightAudit"]["status"] == "COMPLETED"

    # Double-run for same date must fail
    na_dup = await gql(
        """
        mutation Run($auditDate: String!) { runNightAudit(auditDate: $auditDate) { id } }
        """,
        {"auditDate": d(0).isoformat()},
    )
    assert na_dup.errors is not None

    na_hist = await gql(
        """
        query Hist { nightAuditHistory(limit: 5) { id auditDate status } }
        """
    )
    assert na_hist.errors is None, na_hist.errors
    assert len(na_hist.data["nightAuditHistory"]) == 1


@pytest.mark.asyncio
async def test_group_booking_dynamic_rates_auto_fees_cancel_policy_and_duplicate_check():
    """Tests MISSING-01, 03, 04, 12, 15 end-to-end via GraphQL & services."""
    from types import SimpleNamespace
    from datetime import time as dt_time
    from app.core.context import UserContext
    from app.graphql.schema import schema
    from app.models.outlet import Outlet

    ctx = SimpleNamespace(
        user=UserContext(
            user_id=MANAGER_ID,
            client_id=CLIENT_ID,
            outlet_id=OUTLET_ID,
            role="MANAGER",
            allowed_outlets=[OUTLET_ID],
        )
    )

    async def gql(query: str, variables: dict | None = None):
        return await schema.execute(query, variable_values=variables or {}, context_value=ctx)

    # 1. Dynamic Rate Calendar (MISSING-03): override d(2) to 5500 on Deluxe (base 3000)
    up_rc = await gql(
        """
        mutation Up($catId: Int!, $from: String!, $to: String!, $rate: Float!) {
          upsertCategoryRateOverrides(categoryId: $catId, fromDate: $from, toDate: $to, rate: $rate) {
            id rateDate rate
          }
        }
        """,
        {"catId": DELUXE, "from": d(2).isoformat(), "to": d(2).isoformat(), "rate": 5500.0},
    )
    assert up_rc.errors is None, up_rc.errors

    # Book d(1)..d(3) (2 nights: d(1)=3000 + d(2)=5500 => avg 4250/nt, total 8500 + 5% GST = 8925)
    r_dyn = await gql(
        """
        mutation CreateRes($input: CreateReservationInput!) {
          createReservation(input: $input) { id reservationCode ratePerNight totalRoomCharges grandTotal }
        }
        """,
        {
            "input": {
                "categoryId": DELUXE,
                "checkInDate": d(1).isoformat(),
                "checkOutDate": d(3).isoformat(),
                "guestFirstName": "DynGuest",
                "guestLastName": "Test",
                "guestPhone": GOOD_PHONE,
                "adultsCount": 2,
                "childrenCount": 0,
            }
        },
    )
    assert r_dyn.errors is None, r_dyn.errors
    assert r_dyn.data["createReservation"]["totalRoomCharges"] == 8500.0

    # 2. Duplicate Booking Check (MISSING-15)
    dup = await gql(
        """
        query Dup($phone: String!, $ci: String!, $co: String!) {
          checkDuplicateBookings(phone: $phone, checkInDate: $ci, checkOutDate: $co) { id reservationCode }
        }
        """,
        {"phone": GOOD_PHONE, "ci": d(1).isoformat(), "co": d(3).isoformat()},
    )
    assert dup.errors is None, dup.errors
    assert len(dup.data["checkDuplicateBookings"]) == 1

    # 3. Group Booking (MISSING-01): 2 Deluxe rooms for d(5)..d(7) with combined ₹5000 advance
    grp = await gql(
        """
        mutation Grp(
          $name: String!, $fn: String!, $ph: String!, $ci: String!, $co: String!, $rooms: [GroupRoomInput!]!, $adv: Float
        ) {
          createGroupBooking(
            groupName: $name, leaderFirstName: $fn, leaderPhone: $ph,
            checkInDate: $ci, checkOutDate: $co, rooms: $rooms, advancePayment: $adv
          ) {
            id groupCode groupName roomCount grandTotal paidAmount balanceDue
          }
        }
        """,
        {
            "name": "Sharma Wedding",
            "fn": "Rajesh",
            "ph": GOOD_PHONE_2,
            "ci": d(5).isoformat(),
            "co": d(7).isoformat(),
            "rooms": [
                {"categoryId": DELUXE, "adultsCount": 2, "childrenCount": 0},
                {"categoryId": DELUXE, "adultsCount": 2, "childrenCount": 0},
            ],
            "adv": 5000.0,
        },
    )
    assert grp.errors is None, grp.errors
    assert grp.data["createGroupBooking"]["roomCount"] == 2
    assert grp.data["createGroupBooking"]["paidAmount"] == 5000.0

    # 4. Automated Cancellation Policy Engine (MISSING-12): configure ONE_NIGHT penalty within 24h
    async with AsyncSessionLocal() as s:
        outlet = (await s.execute(select(Outlet).where(Outlet.id == OUTLET_ID))).scalar_one()
        outlet.free_cancel_hours_before = 24
        outlet.cancel_penalty_type = "ONE_NIGHT"
        outlet.default_check_in_time = dt_time(12, 0)
        await s.commit()

    # Book today with ₹4000 advance and cancel without retained_amount -> policy retains 1 night (3000)
    r_pol = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(category_id=DELUXE, check_in_date=d(0), check_out_date=d(2), advance_payment=4000),
        actor_role="MANAGER",
    )
    cancelled_pol = await call(
        rs.cancel_reservation,
        CLIENT_ID,
        OUTLET_ID,
        r_pol.id,
        MANAGER_ID,
        "MANAGER",
        "Auto policy cancel",
    )
    assert cancelled_pol.cancellation_policy_applied == "POLICY_ONE_NIGHT"
    assert cancelled_pol.cancellation_fee == Decimal("3000.00")
    assert cancelled_pol.refund_amount == Decimal("1000.00")


@pytest.mark.asyncio
async def test_dynamic_rates_exact_rounding_mixed_gst_days_of_week_and_updates():
    """Tests date-range rates: days_of_week filter, reset, zero rounding drift, per-night GST slabs, and date extensions."""
    from types import SimpleNamespace
    from app.core.context import UserContext
    from app.graphql.schema import schema
    from app.models.pms_extensions import ReservationNightlyRate

    ctx = SimpleNamespace(
        user=UserContext(
            user_id=MANAGER_ID,
            client_id=CLIENT_ID,
            outlet_id=OUTLET_ID,
            role="MANAGER",
            allowed_outlets=[OUTLET_ID],
        )
    )

    async def gql(query: str, variables: dict | None = None):
        return await schema.execute(query, variable_values=variables or {}, context_value=ctx)

    # 1. days_of_week filter: override only the weekday of d(3) inside d(1)..d(5)
    target_wd = d(3).weekday()
    up_wd = await gql(
        """
        mutation Up($catId: Int!, $from: String!, $to: String!, $rate: Float!, $days: [Int!]) {
          upsertCategoryRateOverrides(categoryId: $catId, fromDate: $from, toDate: $to, rate: $rate, daysOfWeek: $days) {
            id rateDate rate
          }
        }
        """,
        {"catId": DELUXE, "from": d(1).isoformat(), "to": d(5).isoformat(), "rate": 5500.0, "days": [target_wd]},
    )
    assert up_wd.errors is None, up_wd.errors
    assert len(up_wd.data["upsertCategoryRateOverrides"]) == 1
    assert up_wd.data["upsertCategoryRateOverrides"][0]["rateDate"] == d(3).isoformat()

    # 2. 3-night stay d(1)..d(4): 3000 + 3000 + 5500 = 11500.00 exact (no 3833.33*3 = 11499.99 drift!)
    r_3n = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(category_id=DELUXE, check_in_date=d(1), check_out_date=d(4)),
        actor_role="MANAGER",
    )
    assert r_3n.total_room_charges == Decimal("11500.00")
    assert r_3n.tax_amount == Decimal("575.00")
    assert r_3n.grand_total == Decimal("12075.00")

    # 3. Extend stay to d(5) after setting d(4) to 8000 (18% GST slab!)
    await call(px.upsert_category_rate_overrides, CLIENT_ID, OUTLET_ID, DELUXE, d(4), d(4), Decimal("8000.00"))
    r_ext = await call(
        rs.update_reservation,
        CLIENT_ID,
        OUTLET_ID,
        r_3n.id,
        MANAGER_ID,
        {"check_out_date": d(5)},
        actor_role="MANAGER",
    )
    # Nights: 3000 (5%=150) + 3000 (5%=150) + 5500 (5%=275) + 8000 (18%=1440) => sub=19500, tax=2015, grand=21515
    assert r_ext.total_room_charges == Decimal("19500.00")
    assert r_ext.tax_amount == Decimal("2015.00")
    assert r_ext.grand_total == Decimal("21515.00")

    async with AsyncSessionLocal() as s:
        nr_rows = (
            (await s.execute(select(ReservationNightlyRate).where(ReservationNightlyRate.reservation_id == r_3n.id)))
            .scalars()
            .all()
        )
        assert len(nr_rows) == 4

    # 4. Delete / reset override range back to base rate
    del_res = await gql(
        """
        mutation Del($catId: Int!, $from: String!, $to: String!) {
          deleteCategoryRateOverrides(categoryId: $catId, fromDate: $from, toDate: $to)
        }
        """,
        {"catId": DELUXE, "from": d(1).isoformat(), "to": d(5).isoformat()},
    )
    assert del_res.errors is None, del_res.errors
    assert del_res.data["deleteCategoryRateOverrides"] == 2


@pytest.mark.asyncio
async def test_night_audit_real_revenue_payments_validation_and_overstay_extension():
    """Tests Night Audit with dynamic nightly rate, ancillary folio charge, payment breakdown, refunds, no-shows & overstays."""
    from types import SimpleNamespace
    from app.core.context import UserContext
    from app.graphql.schema import schema
    from app.services.operations import folio_service as fs

    ctx = SimpleNamespace(
        user=UserContext(
            user_id=MANAGER_ID,
            client_id=CLIENT_ID,
            outlet_id=OUTLET_ID,
            role="MANAGER",
            allowed_outlets=[OUTLET_ID],
        )
    )

    async def gql(query: str, variables: dict | None = None):
        return await schema.execute(query, variable_values=variables or {}, context_value=ctx)

    # Override today's Deluxe rate to 4500 and tomorrow to 5000
    await call(px.upsert_category_rate_overrides, CLIENT_ID, OUTLET_ID, DELUXE, d(0), d(0), Decimal("4500.00"))
    await call(px.upsert_category_rate_overrides, CLIENT_ID, OUTLET_ID, DELUXE, d(1), d(1), Decimal("5000.00"))

    # Checked-in guest staying d(0)..d(2) (today=4500, tomorrow=5000 => avg 4750, but today's room revenue MUST be 4500!)
    in_house = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(
            category_id=DELUXE,
            room_id=R101,
            check_in_date=d(0),
            check_out_date=d(2),
            instant_check_in=True,
            advance_payment=2000,
            payment_method="UPI_QR",
        ),
        actor_role="MANAGER",
    )

    # Post an ancillary F&B charge of ₹500 (+5% GST = ₹525) onto folio today
    async with AsyncSessionLocal() as s:
        folio = (await s.execute(select(GuestFolio).where(GuestFolio.reservation_id == in_house.id))).scalar_one()
        fid = folio.id
    await call(
        fs.add_folio_charge,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        {
            "folio_id": fid,
            "charge_category": "FOOD_BEVERAGE",
            "description": "Dinner",
            "unit_price": 500,
            "quantity": 1,
        },
    )

    # Pending arrival (No-Show candidate) with ₹1000 paid via CASH
    ns_res = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(
            category_id=DELUXE,
            room_id=R102,
            guest_phone=GOOD_PHONE_2,
            check_in_date=d(0),
            check_out_date=d(1),
            advance_payment=1000,
            payment_method="CASH",
        ),
        actor_role="MANAGER",
    )

    # Future audit date MUST be rejected
    fut_audit = await gql(
        """mutation Run($dt: String!) { runNightAudit(auditDate: $dt) { id } }""",
        {"dt": d(2).isoformat()},
    )
    assert fut_audit.errors is not None

    # Preview verifies exact nightly rate (4500, NOT avg 4750), POS revenue (500), and payment breakdown (CASH 1000 + UPI 2000)
    prev = await call(px.preview_night_audit, CLIENT_ID, OUTLET_ID, d(0))
    assert prev["room_revenue"] == 4500.0
    assert prev["pos_revenue"] == 500.0
    assert prev["tax_revenue"] == 250.0  # 5% of 4500 (225) + 5% of 500 (25)
    assert prev["cash_collected"] == 1000.0
    assert prev["upi_collected"] == 2000.0
    assert prev["total_payments"] == 3000.0
    assert len(prev["no_show_candidates"]) == 1

    # Marking paid no-show WITHOUT cancel policy & voidNoShowBalance=False fails BEFORE mutating anything
    fail_ns = await gql(
        """mutation Run($dt: String!, $ns: [Int!]) { runNightAudit(auditDate: $dt, markNoShowIds: $ns) { id } }""",
        {"dt": d(0).isoformat(), "ns": [ns_res.id]},
    )
    assert fail_ns.errors is not None

    # Now run Night Audit with voidNoShowBalance=True -> succeeds and persists real financials!
    ok_audit = await gql(
        """
        mutation Run($dt: String!, $ns: [Int!]) {
          runNightAudit(auditDate: $dt, markNoShowIds: $ns, voidNoShowBalance: true, notes: "Clean close") {
            id auditDate status roomRevenue posRevenue taxRevenue paymentsCollected paymentBreakdown noShowsMarked
          }
        }
        """,
        {"dt": d(0).isoformat(), "ns": [ns_res.id]},
    )
    assert ok_audit.errors is None, ok_audit.errors
    rec = ok_audit.data["runNightAudit"]
    assert rec["roomRevenue"] == 4500.0
    assert rec["posRevenue"] == 500.0
    assert rec["taxRevenue"] == 250.0
    assert rec["paymentsCollected"] == 3000.0
    assert rec["noShowsMarked"] == 1
    assert rec["paymentBreakdown"]["CASH"] == 1000.0
    assert rec["paymentBreakdown"]["UPI_QR"] == 2000.0


@pytest.mark.asyncio
async def test_group_booking_atomicity_mixed_categories_bulk_ops_and_group_payment():
    """Tests atomic group creation rollback, overpayment guard, mixed categories + dynamic rates, bulk check-in/out & payment."""
    from types import SimpleNamespace
    from app.core.context import UserContext
    from app.graphql.schema import schema
    from app.models.pms_extensions import GroupBooking
    from app.models.reservation import Reservation

    ctx = SimpleNamespace(
        user=UserContext(
            user_id=MANAGER_ID,
            client_id=CLIENT_ID,
            outlet_id=OUTLET_ID,
            role="MANAGER",
            allowed_outlets=[OUTLET_ID],
        )
    )

    async def gql(query: str, variables: dict | None = None):
        return await schema.execute(query, variable_values=variables or {}, context_value=ctx)

    # 1. Atomicity test: Deluxe only has 3 rooms (R101, R102, R103). Requesting 4 MUST fail cleanly with 0 orphans!
    too_many = await gql(
        """
        mutation Grp($ci: String!, $co: String!, $rooms: [GroupRoomInput!]!) {
          createGroupBooking(
            groupName: "Too Big", leaderFirstName: "Vikram", leaderPhone: "9823100111",
            checkInDate: $ci, checkOutDate: $co, rooms: $rooms
          ) { id }
        }
        """,
        {
            "ci": d(0).isoformat(),
            "co": d(2).isoformat(),
            "rooms": [{"categoryId": DELUXE} for _ in range(4)],
        },
    )
    assert too_many.errors is not None
    async with AsyncSessionLocal() as s:
        assert len((await s.execute(select(GroupBooking))).scalars().all()) == 0
        assert len((await s.execute(select(Reservation))).scalars().all()) == 0

    # 2. Overpayment guard: advance > total MUST roll back cleanly with 0 orphan rows!
    overpay = await gql(
        """
        mutation Grp($ci: String!, $co: String!, $rooms: [GroupRoomInput!]!) {
          createGroupBooking(
            groupName: "Overpay", leaderFirstName: "Vikram", leaderPhone: "9823100111",
            checkInDate: $ci, checkOutDate: $co, rooms: $rooms, advancePayment: 999999
          ) { id }
        }
        """,
        {
            "ci": d(0).isoformat(),
            "co": d(1).isoformat(),
            "rooms": [{"categoryId": DELUXE}],
        },
    )
    assert overpay.errors is not None
    async with AsyncSessionLocal() as s:
        assert len((await s.execute(select(GroupBooking))).scalars().all()) == 0
        assert len((await s.execute(select(Reservation))).scalars().all()) == 0

    # 3. Mixed category group (2 Deluxe @ 3000 +5% = 6300 + 1 Suite @ 8000 +18% = 9440 => 15740) with ₹4000 advance
    created = await gql(
        """
        mutation Grp($ci: String!, $co: String!, $rooms: [GroupRoomInput!]!) {
          createGroupBooking(
            groupName: "Patil Family", leaderFirstName: "Suresh", leaderPhone: "9823100222",
            checkInDate: $ci, checkOutDate: $co, rooms: $rooms, advancePayment: 4000, paymentMethod: UPI_QR
          ) {
            id groupCode status roomCount grandTotal paidAmount balanceDue
            reservations { id status roomNumber }
          }
        }
        """,
        {
            "ci": d(0).isoformat(),
            "co": d(1).isoformat(),
            "rooms": [
                {"categoryId": DELUXE, "adultsCount": 2},
                {"categoryId": DELUXE, "adultsCount": 2},
                {"categoryId": SUITE, "adultsCount": 2},
            ],
        },
    )
    assert created.errors is None, created.errors
    gdata = created.data["createGroupBooking"]
    gid = gdata["id"]
    assert gdata["roomCount"] == 3
    assert gdata["grandTotal"] == 15740.0
    assert gdata["paidAmount"] == 4000.0
    assert gdata["balanceDue"] == 11740.0

    # 4. Bulk Check-In all 3 rooms
    bci = await gql(
        """
        mutation CI($gid: Int!) {
          groupBulkCheckIn(groupId: $gid) { id status reservations { id status roomNumber } }
        }
        """,
        {"gid": gid},
    )
    assert bci.errors is None, bci.errors
    assert all(r["status"] == "CHECKED_IN" and r["roomNumber"] for r in bci.data["groupBulkCheckIn"]["reservations"])

    # 5. Settle remaining ₹11740 across the group in one lump sum
    pay = await gql(
        """
        mutation Pay($gid: Int!) {
          settleGroupPayment(groupId: $gid, amount: 11740, paymentMethod: CASH) {
            id paidAmount balanceDue
          }
        }
        """,
        {"gid": gid},
    )
    assert pay.errors is None, pay.errors
    assert pay.data["settleGroupPayment"]["paidAmount"] == 15740.0
    assert pay.data["settleGroupPayment"]["balanceDue"] == 0.0

    # 6. Bulk Check-Out all 3 rooms -> group transitions to COMPLETED
    bco = await gql(
        """
        mutation CO($gid: Int!) {
          groupBulkCheckOut(groupId: $gid) { id status reservations { id status } }
        }
        """,
        {"gid": gid},
    )
    assert bco.errors is None, bco.errors
    assert bco.data["groupBulkCheckOut"]["status"] == "COMPLETED"
    assert all(r["status"] == "CHECKED_OUT" for r in bco.data["groupBulkCheckOut"]["reservations"])

    # 7. Cancel Group test (separate future group)
    fut_grp = await gql(
        """
        mutation Grp($ci: String!, $co: String!, $rooms: [GroupRoomInput!]!) {
          createGroupBooking(
            groupName: "Cancel Me", leaderFirstName: "Rohan", leaderPhone: "9823100333",
            checkInDate: $ci, checkOutDate: $co, rooms: $rooms
          ) { id }
        }
        """,
        {
            "ci": d(3).isoformat(),
            "co": d(4).isoformat(),
            "rooms": [{"categoryId": DELUXE}, {"categoryId": DELUXE}],
        },
    )
    assert fut_grp.errors is None, fut_grp.errors
    fut_gid = fut_grp.data["createGroupBooking"]["id"]
    can_grp = await gql(
        """
        mutation Can($gid: Int!) {
          cancelGroupBooking(groupId: $gid, reason: "Event postponed") { id status reservations { status } }
        }
        """,
        {"gid": fut_gid},
    )
    assert can_grp.errors is None, can_grp.errors
    assert can_grp.data["cancelGroupBooking"]["status"] == "CANCELLED"
    assert all(r["status"] == "CANCELLED" for r in can_grp.data["cancelGroupBooking"]["reservations"])


@pytest.mark.asyncio
async def test_cross_module_dynamic_rates_revert_upgrade_tax_inclusive_and_night_audit():
    """Hidden clauses: early checkout + revert checkout preserves exact dynamic rates, room upgrade clears stale nightly rates, tax-inclusive mixed slabs."""
    from app.models.tax import OutletTaxSettings

    # Night 1 (today) = 3000 (5% GST = 150), Night 2 (tomorrow) = 8000 (18% GST = 1440) => total 11000 + 1590 = 12590
    await call(px.upsert_category_rate_overrides, CLIENT_ID, OUTLET_ID, DELUXE, d(1), d(1), Decimal("8000.00"))
    res = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(
            category_id=DELUXE,
            room_id=R101,
            check_in_date=d(0),
            check_out_date=d(2),
            instant_check_in=True,
        ),
        actor_role="MANAGER",
    )
    assert res.total_room_charges == Decimal("11000.00")
    assert res.tax_amount == Decimal("1590.00")
    assert res.grand_total == Decimal("12590.00")

    # Early checkout today -> must bill ONLY Night 1 (3000 + 150 = 3150, NOT avg 5500!)
    co = await call(rs.check_out_guest, CLIENT_ID, OUTLET_ID, res.id, MANAGER_ID)
    assert co.total_room_charges == Decimal("3000.00")
    assert co.grand_total == Decimal("3150.00")

    # Revert checkout -> must restore FULL dynamic rates (11000 + 1590 = 12590, NOT 2 * 3000 = 6000!)
    rev = await call(rs.revert_check_out, CLIENT_ID, OUTLET_ID, res.id, MANAGER_ID, "Guest staying full stay")
    assert rev.total_room_charges == Decimal("11000.00")
    assert rev.tax_amount == Decimal("1590.00")
    assert rev.grand_total == Decimal("12590.00")

    # Upgrade to Suite (R201, base 8000) -> clears stale Deluxe ReservationNightlyRate rows so Night Audit sees 8000!
    from tests.booking_support import R201

    upg = await call(rs.reassign_room, CLIENT_ID, OUTLET_ID, res.id, R201, MANAGER_ID, confirm_price_change=True)
    assert upg.category_id == SUITE
    prev = await call(px.preview_night_audit, CLIENT_ID, OUTLET_ID, d(0))
    assert prev["room_revenue"] == 8000.0

    # Tax-inclusive outlet with mixed GST slabs (5000 @ 5% + 9000 @ 18% => exact grand_total 14000.00)
    async with AsyncSessionLocal() as s:
        ts = (
            await s.execute(select(OutletTaxSettings).where(OutletTaxSettings.outlet_id == OUTLET_ID))
        ).scalar_one_or_none()
        if ts:
            ts.is_tax_inclusive = True
        else:
            s.add(OutletTaxSettings(client_id=CLIENT_ID, outlet_id=OUTLET_ID, is_tax_inclusive=True))
        await s.commit()

    await call(px.upsert_category_rate_overrides, CLIENT_ID, OUTLET_ID, DELUXE, d(3), d(3), Decimal("5000.00"))
    await call(px.upsert_category_rate_overrides, CLIENT_ID, OUTLET_ID, DELUXE, d(4), d(4), Decimal("9000.00"))
    r_inc = await call(
        rs.create_reservation,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        booking_data(category_id=DELUXE, guest_phone=GOOD_PHONE_2, check_in_date=d(3), check_out_date=d(5)),
        actor_role="MANAGER",
    )
    assert r_inc.grand_total == Decimal("14000.00")
    assert r_inc.total_room_charges + r_inc.tax_amount == Decimal("14000.00")


@pytest.mark.asyncio
async def test_cross_module_groups_housekeeping_pos_refunds_policy_and_security_rbac():
    """Tests Group<->Housekeeping, Night Audit<->POS/Refunds/NoDoubleCount, Cancel Policy on Groups, RBAC & Cross-Outlet IDOR."""
    from types import SimpleNamespace
    from datetime import time as dt_time
    from app.core.context import UserContext
    from app.graphql.schema import schema
    from app.models.guest import Guest
    from app.models.housekeeping import HousekeepingTask
    from app.models.outlet import Outlet
    from app.models.pos import PosOrder
    from app.services.operations import folio_service as fs

    mgr_ctx = SimpleNamespace(
        user=UserContext(
            user_id=MANAGER_ID, client_id=CLIENT_ID, outlet_id=OUTLET_ID, role="MANAGER", allowed_outlets=[OUTLET_ID]
        )
    )
    rec_ctx = SimpleNamespace(
        user=UserContext(
            user_id=MANAGER_ID,
            client_id=CLIENT_ID,
            outlet_id=OUTLET_ID,
            role="RECEPTIONIST",
            allowed_outlets=[OUTLET_ID],
        )
    )
    other_outlet_ctx = SimpleNamespace(
        user=UserContext(
            user_id=MANAGER_ID, client_id=CLIENT_ID, outlet_id=99999, role="MANAGER", allowed_outlets=[99999]
        )
    )

    async def gql(query: str, variables: dict | None = None, ctx=mgr_ctx):
        return await schema.execute(query, variable_values=variables or {}, context_value=ctx)

    # 1. Future group rejects instant_check_in AND rejects groupBulkCheckIn before check-in date
    bad_instant = await gql(
        """
        mutation Grp($ci: String!, $co: String!, $rooms: [GroupRoomInput!]!) {
          createGroupBooking(
            groupName: "FutureInstant", leaderFirstName: "Aman", leaderPhone: "9823100444",
            checkInDate: $ci, checkOutDate: $co, rooms: $rooms, instantCheckIn: true
          ) { id }
        }
        """,
        {"ci": d(2).isoformat(), "co": d(4).isoformat(), "rooms": [{"categoryId": DELUXE}]},
    )
    assert bad_instant.errors is not None

    fut_grp = await gql(
        """
        mutation Grp($ci: String!, $co: String!, $rooms: [GroupRoomInput!]!) {
          createGroupBooking(
            groupName: "FutureGrp", leaderFirstName: "Aman", leaderPhone: "9823100444",
            checkInDate: $ci, checkOutDate: $co, rooms: $rooms
          ) { id }
        }
        """,
        {"ci": d(2).isoformat(), "co": d(4).isoformat(), "rooms": [{"categoryId": DELUXE}]},
    )
    assert fut_grp.errors is None, fut_grp.errors
    fut_gid = fut_grp.data["createGroupBooking"]["id"]

    early_bci = await gql("""mutation CI($gid: Int!) { groupBulkCheckIn(groupId: $gid) { id } }""", {"gid": fut_gid})
    assert early_bci.errors is not None

    # 2. Duplicate explicit room_id inside same group MUST be rejected
    dup_rm = await gql(
        """
        mutation Grp($ci: String!, $co: String!, $rooms: [GroupRoomInput!]!) {
          createGroupBooking(
            groupName: "DupRm", leaderFirstName: "Aman", leaderPhone: "9823100444",
            checkInDate: $ci, checkOutDate: $co, rooms: $rooms
          ) { id }
        }
        """,
        {
            "ci": d(0).isoformat(),
            "co": d(1).isoformat(),
            "rooms": [{"categoryId": DELUXE, "roomId": R101}, {"categoryId": DELUXE, "roomId": R101}],
        },
    )
    assert dup_rm.errors is not None

    # 3. Group instant check-in -> bulk checkout creates DEPARTURE_CLEAN housekeeping tasks for EVERY room
    grp_today = await gql(
        """
        mutation Grp($ci: String!, $co: String!, $rooms: [GroupRoomInput!]!) {
          createGroupBooking(
            groupName: "HK Test Group", leaderFirstName: "Kiran", leaderPhone: "9823100555",
            checkInDate: $ci, checkOutDate: $co, rooms: $rooms, advancePayment: 5000, paymentMethod: UPI_QR, instantCheckIn: true
          ) { id reservations { id roomId status } }
        }
        """,
        {
            "ci": d(0).isoformat(),
            "co": d(1).isoformat(),
            "rooms": [{"categoryId": DELUXE}, {"categoryId": DELUXE}],
        },
    )
    assert grp_today.errors is None, grp_today.errors
    today_gid = grp_today.data["createGroupBooking"]["id"]
    today_res = grp_today.data["createGroupBooking"]["reservations"]
    assert all(r["status"] == "CHECKED_IN" and r["roomId"] is not None for r in today_res)

    # Apply discount + refund on first room folio AND add standalone + folio-posted POS orders to verify Night Audit net math
    res0_id = today_res[0]["id"]
    async with AsyncSessionLocal() as s:
        f0 = (await s.execute(select(GuestFolio).where(GuestFolio.reservation_id == res0_id))).scalar_one()
        f0_id = f0.id
        # Standalone PAID POS order (folio_id=None) -> SHOULD be counted in pos_revenue & tax_revenue
        s.add(
            PosOrder(
                outlet_id=OUTLET_ID,
                order_number="POS-STANDALONE-1",
                status="CLOSED",
                subtotal=Decimal("400.00"),
                tax_amount=Decimal("20.00"),
                grand_total=Decimal("420.00"),
                payment_status="PAID",
                payment_method="CASH",
                folio_id=None,
            )
        )
        # Folio-linked PAID POS order (folio_id=f0_id) -> must NOT be double counted with FolioLineItem!
        s.add(
            PosOrder(
                outlet_id=OUTLET_ID,
                order_number="POS-FOLIO-1",
                status="CLOSED",
                subtotal=Decimal("600.00"),
                tax_amount=Decimal("30.00"),
                grand_total=Decimal("630.00"),
                payment_status="PAID",
                payment_method="ROOM_CHARGE",
                folio_id=f0_id,
            )
        )
        await s.commit()

    await call(
        fs.add_folio_charge,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        {
            "folio_id": f0_id,
            "charge_category": "FOOD_BEVERAGE",
            "description": "Room Service",
            "unit_price": 600,
            "quantity": 1,
        },
    )
    # Apply ₹500 discount on f0 (paid=3150, new grand=3150+630-500=3280 -> still owes 130; pay 130 then apply extra 200 discount & refund 200)
    await call(
        px.apply_folio_discount, CLIENT_ID, OUTLET_ID, MANAGER_ID, f0_id, "AMOUNT", Decimal("1000.00"), "Group discount"
    )
    # f0: room 3150 + fb 630 - disc 1000 = 2780; paid = 3150 => refundable = 370
    await call(
        px.record_folio_refund,
        CLIENT_ID,
        OUTLET_ID,
        MANAGER_ID,
        f0_id,
        Decimal("370.00"),
        "UPI_QR",
        "Group discount refund",
    )

    prev = await call(px.preview_night_audit, CLIENT_ID, OUTLET_ID, d(0))
    # pos_revenue = 400 (standalone) + 600 (folio line item, NOT double-counted with POS-FOLIO-1!) = 1000.0
    assert prev["pos_revenue"] == 1000.0
    assert prev["upi_collected"] == 5000.0
    assert prev["refunds_issued"] == 370.0
    assert prev["total_payments"] == 4630.0

    # Bulk Check-Out -> both rooms become CLEANING with DEPARTURE_CLEAN tasks in Housekeeping
    bco = await gql(
        """mutation CO($gid: Int!) { groupBulkCheckOut(groupId: $gid) { id status } }""", {"gid": today_gid}
    )
    assert bco.errors is None, bco.errors
    assert bco.data["groupBulkCheckOut"]["status"] == "COMPLETED"
    async with AsyncSessionLocal() as s:
        rids = [r["roomId"] for r in today_res]
        rms = (await s.execute(select(Room).where(Room.id.in_(rids)))).scalars().all()
        assert all(rm.status == "CLEANING" for rm in rms)
        tasks = (
            (
                await s.execute(
                    select(HousekeepingTask).where(
                        HousekeepingTask.room_id.in_(rids),
                        HousekeepingTask.task_type == "DEPARTURE_CLEAN",
                        HousekeepingTask.status == "PENDING",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(tasks) == 2

    # 4. Security & RBAC: RECEPTIONIST cannot mutate rates, run Night Audit, or cancel paid group
    rec_rate = await gql(
        """mutation Up($c: Int!, $f: String!, $t: String!, $r: Float!) { upsertCategoryRateOverrides(categoryId: $c, fromDate: $f, toDate: $t, rate: $r) { id } }""",
        {"c": DELUXE, "f": d(1).isoformat(), "t": d(2).isoformat(), "r": 4000.0},
        ctx=rec_ctx,
    )
    assert rec_rate.errors is not None
    rec_del_rate = await gql(
        """mutation Del($c: Int!, $f: String!, $t: String!) { deleteCategoryRateOverrides(categoryId: $c, fromDate: $f, toDate: $t) }""",
        {"c": DELUXE, "f": d(1).isoformat(), "t": d(2).isoformat()},
        ctx=rec_ctx,
    )
    assert rec_del_rate.errors is not None
    rec_audit = await gql(
        """mutation Run($dt: String!) { runNightAudit(auditDate: $dt) { id } }""",
        {"dt": d(0).isoformat()},
        ctx=rec_ctx,
    )
    assert rec_audit.errors is not None

    # 5. Cross-Outlet IDOR: Outlet 99999 CANNOT see or touch Outlet 101's group or category rates
    idor_grps = await gql("""query { groupBookings { id } }""", ctx=other_outlet_ctx)
    assert idor_grps.errors is None and idor_grps.data["groupBookings"] == []
    idor_pay = await gql(
        """mutation Pay($gid: Int!) { settleGroupPayment(groupId: $gid, amount: 100, paymentMethod: CASH) { id } }""",
        {"gid": fut_gid},
        ctx=other_outlet_ctx,
    )
    assert idor_pay.errors is not None
    idor_cancel = await gql(
        """mutation Can($gid: Int!) { cancelGroupBooking(groupId: $gid, reason: "IDOR") { id } }""",
        {"gid": fut_gid},
        ctx=other_outlet_ctx,
    )
    assert idor_cancel.errors is not None

    # 6. Cancellation Policy honored on paid group cancellation + Blacklist blocked for RECEPTIONIST
    async with AsyncSessionLocal() as s:
        outlet = (await s.execute(select(Outlet).where(Outlet.id == OUTLET_ID))).scalar_one()
        outlet.free_cancel_hours_before = 72
        outlet.cancel_penalty_type = "ONE_NIGHT"
        outlet.default_check_in_time = dt_time(12, 0)
        # Blacklist guest 9823100444
        g_bl = (await s.execute(select(Guest).where(Guest.phone.endswith("9823100444")))).scalar_one()
        g_bl.is_blacklisted = True
        g_bl.blacklist_reason = "Unpaid damages"
        await s.commit()

    bl_grp = await gql(
        """
        mutation Grp($ci: String!, $co: String!, $rooms: [GroupRoomInput!]!) {
          createGroupBooking(
            groupName: "BlacklistedGrp", leaderFirstName: "Aman", leaderPhone: "9823100444",
            checkInDate: $ci, checkOutDate: $co, rooms: $rooms
          ) { id }
        }
        """,
        {"ci": d(5).isoformat(), "co": d(6).isoformat(), "rooms": [{"categoryId": DELUXE}]},
        ctx=rec_ctx,
    )
    assert bl_grp.errors is not None

    # Paid group within 72h cancel window -> ONE_NIGHT policy retains 3000 (NOT waived to 0!)
    pol_grp = await gql(
        """
        mutation Grp($ci: String!, $co: String!, $rooms: [GroupRoomInput!]!) {
          createGroupBooking(
            groupName: "PolicyGrp", leaderFirstName: "Meena", leaderPhone: "9823100666",
            checkInDate: $ci, checkOutDate: $co, rooms: $rooms, advancePayment: 4000
          ) { id }
        }
        """,
        {"ci": d(1).isoformat(), "co": d(3).isoformat(), "rooms": [{"categoryId": DELUXE}]},
    )
    assert pol_grp.errors is None, pol_grp.errors
    pol_gid = pol_grp.data["createGroupBooking"]["id"]
    # Receptionist cannot cancel paid group
    rec_can = await gql(
        """mutation Can($gid: Int!) { cancelGroupBooking(groupId: $gid, reason: "Try") { id } }""",
        {"gid": pol_gid},
        ctx=rec_ctx,
    )
    assert rec_can.errors is not None
    # Manager cancels -> ONE_NIGHT policy retains 3000, refund 1000
    mgr_can = await gql(
        """
        mutation Can($gid: Int!) {
          cancelGroupBooking(groupId: $gid, reason: "Plans changed") {
            id status reservations { cancellationFee refundAmount cancellationPolicyApplied }
          }
        }
        """,
        {"gid": pol_gid},
    )
    assert mgr_can.errors is None, mgr_can.errors
    r_can = mgr_can.data["cancelGroupBooking"]["reservations"][0]
    assert r_can["cancellationPolicyApplied"] == "POLICY_ONE_NIGHT"
    assert r_can["cancellationFee"] == 3000.0
    assert r_can["refundAmount"] == 1000.0

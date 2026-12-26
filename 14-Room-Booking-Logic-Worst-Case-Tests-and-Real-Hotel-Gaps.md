# DeskFloow PMS & Rooms — Complete Booking Logic, Worst-Case Failing Tests & Missing Real-Hotel Cases

> **Scope:** Deep code audit of `deskfloow-backend` (Reservations, Rooms, Categories, Folio/Payments, Meal Plans, Tax, Housekeeping, Maintenance, Live PostgreSQL Constraints) and `DeskFlow` frontend validation.
>
> **Written in simple, practical hotel language** with real step-by-step examples for every single case.

---

## 1. Executive Summary (Read This First)

If you put this PMS into a busy real-world hotel today:

| Severity | Count | What Breaks in Real Life |
| --- | :---: | --- |
| **CRITICAL (Hard DB Crashes)** | **2** | **Same-day hourly bookings** and **2nd bed in a shared/dorm room** literally **crash PostgreSQL** because old DB constraints were never updated. |
| **HIGH (Wrong Bills / Blocked Bookings / Overbooking)** | **14** | Same-day afternoon bookings blocked while morning guest is still inside; overstay guests stay extra nights **for free**; mid-stay room upgrades charge Suite rate for past Standard nights; hourly room-change resets bill to **₹0**; meal plans never recalculate on stay changes; room-board hides same-day hourly stays; maintenance blocks missed by sweep-line. |
| **MISSING REAL-HOTEL FEATURES** | **16** | No multi-room/group bookings, no extra-bed/extra-person charges, no weekend/day-wise rates, no early check-in / late checkout fees, no stay-over daily housekeeping, no accompanying guest IDs (legal requirement in India), no refundable security deposit or refund recording, no folio discount API, no Night Audit, no maintenance ticket API. |

---

## 2. How Our Current Room Booking Logic Works (Every Case Explained Simply)

Before looking at what fails, here is **exact logic our code currently uses** across all booking flows.

### Case A: Standard Overnight Booking (`create_reservation`)
*File: `app/services/operations/reservation_service.py`*
1. **Dates & Times:** Takes `check_in_date`, `check_out_date`, and optional `check_in_time` / `check_out_time`. If times are omitted, it reads the hotel's default policy from `outlets` (default: check-in **12:00**, check-out **11:00**, turnover cleaning buffer **30 minutes**).
2. **Database Locking (Prevents Double-Booking):** Locks rows in strict order: `RoomCategory` (`FOR UPDATE`) → `Room` (`FOR UPDATE`) → overlapping `Reservation` rows (`FOR UPDATE`).
3. **Time-Window + Buffer Check:** Two bookings overlap if `[start1, end1 + buffer)` touches `[start2, end2 + buffer)`.
   - *Example:* Guest A checks out at 11:00 AM with a 30-min buffer → Room is blocked until **11:30 AM**. Guest B can book starting at **11:30 AM or later**.
4. **Two Booking Modes:**
   - **Specific Room (`room_id` provided):** Checks that exact room is active, not in `MAINTENANCE`/`OOO`, has no maintenance ticket overlapping those dates, belongs to `category_id`, and has no overlapping booking.
   - **Category Pool (`room_id` is empty):** Only checks that at least 1 room in that category is free at every moment during the stay. A physical room is assigned later (at check-in or via Assign Room).
5. **Guest Rules:**
   - Phone is mandatory, 8–15 digits, placeholder numbers (`9900000000`, `1234567890`, `9999999999`, etc.) are blocked.
   - Looks up guest by `(client_id, phone)`. Creates new guest or updates existing guest details.
   - If guest is **blacklisted**, only `OWNER` or `MANAGER` can override, and they must type an override reason.
   - Guest count must satisfy `1 <= adults <= category.max_adults` and `0 <= children <= category.max_children`.
6. **Pricing & Folio:**
   - Nightly rate priority: `explicit rate_per_night` → `room.custom_price` → `category.base_price`.
   - GST resolved from `outlet_tax_rules` (fallback: **5%** if rate ≤ ₹7,500; **18%** if rate > ₹7,500).
   - Optional `meal_plan_id` calculates meal charges + GST and adds them as separate line items on the folio.
   - Creates 1 `Reservation` + 1 `GuestFolio` + `ROOM_CHARGE` line item + meal line items + optional `FolioPayment` (if `advance_payment > 0`).
   - Advance cannot exceed `grand_total`. If `advance == grand_total`, folio immediately becomes `SETTLED`.

### Case B: Walk-In Instant Check-In (`instant_check_in = True`)
*File: `app/services/operations/reservation_service.py`*
- Everything in Case A happens in one atomic transaction, PLUS:
  - If no `room_id` was selected, `_pick_ready_room()` picks the first clean `AVAILABLE` room in that category.
  - Room must be `AVAILABLE` (or `OCCUPIED` if it's a shared room with free beds).
  - Sets `reservation.status = "CHECKED_IN"`, `room.status = "OCCUPIED"`, and deletes any pending housekeeping tasks for that room.

### Case C: Same-Day Hourly / Day-Use Booking
*File: `app/services/operations/reservation_service.py` (`_compute_stay_units`)*
- Triggered when `check_in_date == check_out_date` and `check_out_time > check_in_time`.
- Calculates `booked_hours = max(1, ceil(hours))`, sets `is_hourly_booking = True`.
- Default hourly rate = `category.hourly_rate` if set, otherwise `base_price / 12`.
- *(Note: Currently crashes at DB insert — see **Failure #1** below!)*

### Case D: Shared Room / Dorm / Bed-by-Bed Booking
*File: `app/services/operations/reservation_service.py` & `app/services/rooms/room_unit_service.py`*
- A room can be configured with `is_shared_room = True` and `bed_capacity >= 2`.
- A **private** booking (`is_shared_booking = False`) locks the entire room — nobody else can share it.
- A **shared** booking (`is_shared_booking = True`) can share the room with other shared bookings as long as peak concurrent stays < `bed_capacity`, and no private booking overlaps.
- On check-out, `_vacate_room_if_empty` keeps the room `OCCUPIED` if another guest is still `CHECKED_IN`; only sets `CLEANING` when the last guest leaves.
- *(Note: Currently crashes at DB insert for Bed #2 — see **Failure #2** below!)*

### Case E: Check-In, Check-Out, Early Check-Out & Revert Check-Out
*File: `app/services/operations/reservation_service.py`*
- **Check-In:** Only `RESERVED` reservations. Requires a physical room that is `AVAILABLE` (not `CLEANING`/`MAINTENANCE`/`OCCUPIED`, except shared rooms). Sets `CHECKED_IN` + `OCCUPIED`.
- **Check-Out:** Only `CHECKED_IN` reservations. Does **not** require full payment (guest can pay later).
  - If guest leaves **early** (`today < check_out_date`), room charges are recalculated to `max(1, today - check_in_date)` nights. If guest already overpaid, folio stays `OPEN` and `refund_due = paid - grand_total`.
  - Room becomes `CLEANING` and a `DEPARTURE_CLEAN` housekeeping task is created.
- **Revert Check-Out:** Moves `CHECKED_OUT` back to `CHECKED_IN`, restores `OCCUPIED`, deletes pending `DEPARTURE_CLEAN`, and restores full scheduled nights if early check-out had reduced them.

### Case F: Room Change & Upgrade/Downgrade (`reassign_room`)
*File: `app/services/operations/reservation_service.py`*
- Same category move → keeps the guest's existing negotiated rate.
- Different category move → computes quote using target category/room rate, requires `confirm_price_change = True` if rate changes, validates new category occupancy & availability, recalculates room tariff, and if guest is `CHECKED_IN`, marks old room `CLEANING` and new room `OCCUPIED`.

### Case G: Cancellation & No-Show (`cancel_reservation` / `mark_no_show`)
*File: `app/services/operations/reservation_service.py`*
- Only `OWNER` or `MANAGER`, only on `RESERVED` bookings.
- `CANCELLED` requires a text reason. `NO_SHOW` is allowed only on or after `check_in_date`.
- If advance was paid, manager must enter `retained_amount` (`0 <= retained <= paid`); the rest is saved as `refund_amount` with `refund_status = "PENDING_MANUAL_REFUND"`.
- Folio becomes `VOID` (if ₹0 paid) or `CANCELLED` (if advance paid).

### Case H: Housekeeping, Maintenance & Room Management
*Files: `housekeeping_service.py`, `room_unit_service.py`, `folio_service.py`*
- Completing a housekeeping task (`COMPLETED` / `INSPECTED`) releases a `CLEANING` room back to `AVAILABLE`.
- Creating or completing a housekeeping task is **blocked** while any guest is `CHECKED_IN` in that room.
- `FolioPayment` only accepts positive manual amounts (`amount > 0`, `amount <= balance_due`) via `CASH`, `UPI_QR`, `CREDIT_CARD`, `DEBIT_CARD`, `BANK_TRANSFER`.

---

## 3. Worst-Case Test Cases Where Our Actual Code FAILS Right Now

Every failure below is **100% verified directly from the code and live PostgreSQL database**.

---

### FAIL-01 (CRITICAL CRASH): Same-Day Hourly / Day-Use Room Booking Crashes PostgreSQL
*Code: `app/models/reservation.py:126` & live DB constraint `chk_reservation_dates`*

- **What happens in a real hotel:**
  A traveler has a 6-hour train layover in Kolhapur. At **10:00 AM on Dec 20**, they walk into the hotel and ask for a room for **4 hours (10:00 AM to 2:00 PM on Dec 20)**.
- **What our code does:**
  1. Python `_compute_stay_units()` sees `check_in_date == check_out_date` (`2026-12-20 == 2026-12-20`), sets `is_hourly_booking = True`, `booked_hours = 4`, and calculates the hourly bill.
  2. Python tries to `INSERT` into PostgreSQL `reservations`.
  3. **BOOM — PostgreSQL crashes with `CheckViolationError`!** Because the database still has an old rule:
     ```sql
     CHECK (check_out_date > check_in_date)
     ```
     Since `2026-12-20 > 2026-12-20` is **FALSE**, **every single same-day hourly booking fails with a 500 server error!**
- **How to fix:**
  Change the DB constraint to `CHECK (check_out_date > check_in_date OR (check_out_date = check_in_date AND check_out_time > check_in_time))`.

---

### FAIL-02 (CRITICAL CRASH): Booking Bed #2 in a Shared / Dorm Room Crashes PostgreSQL
*Code: `alembic/versions/2026_12_05_2330-f2a3b4c5d6e7_booking_integrity_fixes.py:72-83` & live DB constraint `excl_reservations_room_daterange`*

- **What happens in a real hotel / hostel:**
  Room `201` is configured as a **4-bed shared dorm room** (`is_shared_room = True`, `bed_capacity = 4`).
  - **Guest A (Rahul)** books Bed 1 in Room `201` for **Dec 20 → Dec 22** (`is_shared_booking = True`). Succeeds!
  - **Guest B (Amit)** arrives 10 minutes later and books Bed 2 in Room `201` for **Dec 20 → Dec 22** (`is_shared_booking = True`).
- **What our code does:**
  1. Python `validate_room_availability()` checks peak overlap (`1 < 4`) and says **"OK! 3 beds left!"**
  2. Python inserts Guest B's reservation into PostgreSQL.
  3. **BOOM — PostgreSQL crashes with `ExclusionViolationError`!** Because the live DB exclusion constraint is:
     ```sql
     EXCLUDE USING gist (room_id WITH =, daterange(check_in_date, check_out_date, '[)') WITH &&)
     WHERE (room_id IS NOT NULL AND status IN ('RESERVED', 'CHECKED_IN'))
     ```
     It forbids **ANY** two active bookings in the same `room_id` on overlapping dates — completely ignoring `is_shared_booking = TRUE`!
- **How to fix:**
  Update the exclusion constraint to `WHERE (room_id IS NOT NULL AND status IN ('RESERVED', 'CHECKED_IN') AND is_shared_booking = FALSE)` (and use a timestamp range with buffer for private bookings so same-day turnover is also safely guarded).

---

### FAIL-03 (HIGH): Cannot Reserve Room #101 for Today Afternoon While Morning Guest Is Checking Out at 11 AM
*Code: `app/services/operations/reservation_service.py:884-885`, `1564`; `board_query_service.py:1087`*

- **What happens in a real hotel:**
  - **Guest A** is currently `CHECKED_IN` inside Room `101` and is checking out **today (Dec 20) at 11:00 AM**.
  - At **9:00 AM**, **Guest B** calls and asks to reserve Room `101` for **today (Dec 20) at 2:00 PM → Dec 22** (`instant_check_in = False` — Guest B is NOT arriving now, just reserving for 2 PM!).
- **What our code does:**
  1. Time overlap check passes (`11:00 AM + 30 min buffer = 11:30 AM < 2:00 PM`).
  2. Then line 884 runs:
     ```python
     if instant or check_in <= business_today():
         _assert_room_ready(room, allow_shared_occupied=is_shared_booking)
     ```
  3. Because `check_in == today` and Room `101` is currently `OCCUPIED` (or `CLEANING` at 11:15 AM), **our system rejects the 2:00 PM reservation with `ROOM_NOT_READY`!**
  4. Same bug happens in `get_available_rooms` — Room `101` is falsely marked **Unavailable** for afternoon reservations all morning until housekeeping finishes cleaning!
- **How to fix:**
  Only require `_assert_room_ready(room)` when the guest is **physically checking in right now** (`instant_check_in = True` or inside `check_in_guest` or in-house `reassign_room`), NOT when creating a `RESERVED` booking for later today.

---

### FAIL-04 (HIGH): Overstaying Guest Stays Extra Nights for FREE on Check-Out!
*Code: `app/services/operations/reservation_service.py:1301-1315`*

- **What happens in a real hotel:**
  - **Guest A** booked Room `101` for **2 nights (Dec 18 → Dec 20)** at ₹3,000/night (Total ₹6,300).
  - Guest A does **not** check out on Dec 20. They keep staying on Dec 20 night and Dec 21 night, and finally come to reception to check out on **Dec 22** (4 nights actually stayed!).
- **What our code does:**
  Look at `check_out_guest()` lines 1301–1305:
  ```python
  stayed_nights = max(1, (actual_date - res.check_in_date).days)
  if actual_date < res.check_out_date and stayed_nights < scheduled_nights:
      _apply_room_pricing(res, folio, money(res.rate_per_night), stayed_nights)
  ```
  It ONLY adjusts the bill when the guest leaves **EARLY**. When `actual_date > res.check_out_date` (**4 nights > 2 nights**), it does **NOTHING**!
  - **Result:** Guest checks out paying only **2 nights (₹6,300)** instead of **4 nights (₹12,600)**. **The hotel loses ₹6,300 immediately!**
- **How to fix:**
  On check-out, if `actual_date > res.check_out_date` (or `actual_check_out_time` is significantly past `check_out_time`), either automatically charge the extra stayed nights (or block check-out until staff confirms overstay/late-checkout charges).

---

### FAIL-05 (HIGH): Overstaying Guest Allows Another Guest to Double-Book Their Occupied Room!
*Code: `app/services/operations/reservation_service.py:274-293`*

- **What happens in a real hotel:**
  - **Guest A** booked Room `101` for **Dec 18 → Dec 20**, is still `CHECKED_IN`, and has NOT checked out yet on **Dec 21** (overstaying).
  - On Dec 21, **Guest B** books Room `101` for **Dec 22 → Dec 24** (or books a category-pool room for Dec 21).
- **What our code does:**
  `validate_room_availability()` only compares against `Reservation.check_out_date` (`Dec 20`). Because `Dec 20` is before `Dec 22`, it assumes Room `101` will be empty even though Guest A is **still physically checked in past their departure date** and nobody knows when they will leave!
- **How to fix:**
  For any `CHECKED_IN` reservation where `check_out_date < business_today()`, treat its effective occupancy end date as at least `business_today() + 1` (or warn/block assigning that room until the overstay is resolved).

---

### FAIL-06 (HIGH): Upgrading or Changing Room on an Hourly Booking Sets the Guest's Bill to ₹0.00!
*Code: `app/services/operations/reservation_service.py:1472-1480` (`quote_room_change`)*

- **What happens in a real hotel:**
  - Guest books a Standard room for **5 hours today (10:00 AM → 3:00 PM)** at ₹300/hr (Total ₹1,575).
  - AC is weak, so reception moves them to a Deluxe room (different category) using `reassign_room`.
- **What our code does:**
  Look at line 1473:
  ```python
  nights = (res.check_out_date - res.check_in_date).days
  ```
  For a same-day hourly booking, `Dec 20 - Dec 20 = 0`!!
  - `compute_room_charges(new_rate, 0)` → **`total_room_charges = ₹0.00`, `tax = ₹0.00`, `grand_total = ₹0.00`!**
  - **Result:** The guest's entire room bill gets wiped to **₹0.00 (FREE)**!
- **How to fix:**
  In `quote_room_change` and `reassign_room`, check `res.is_hourly_booking` and use `res.booked_hours` + hourly rate instead of `(check_out_date - check_in_date).days`.

---

### FAIL-07 (HIGH): Mid-Stay Room Upgrade Overcharges Guest for Past Nights in the Cheaper Room!
*Code: `app/services/operations/reservation_service.py:1472-1495`, `1568-1575`*

- **What happens in a real hotel:**
  - Guest stays **4 nights (Dec 20 → Dec 24)**.
  - Nights 1 & 2: Guest sleeps in a **Standard Room (₹3,000/night)**.
  - On Day 3 morning, Guest asks to upgrade to a **Suite (₹6,000/night)** for the remaining 2 nights.
  - Fair hotel bill: `(2 × ₹3,000) + (2 × ₹6,000) = ₹18,000 + GST`.
- **What our code does:**
  `reassign_room()` recalculates **ALL 4 nights** at the new Suite rate: `4 × ₹6,000 = ₹24,000 + GST`!
  - **Result:** Guest is overcharged **₹6,000 + GST** for 2 nights they never slept in the Suite! (And if downgraded from Suite to Standard on Day 3, the hotel loses ₹6,000 for 2 nights already slept in the Suite!)
- **How to fix:**
  Split the room tariff into date-segmented line items (e.g., `Dec 20–22: Standard @ ₹3,000` + `Dec 22–24: Suite @ ₹6,000`) when moving an in-house guest mid-stay.

---

### FAIL-08 (HIGH): Meal Plan Charges Are NEVER Updated When Stay Is Extended, Shortened, Checked Out Early, or Guest Count Changes!
*Code: `app/services/operations/reservation_service.py:1303-1315`, `1825-1840`*

- **What happens in a real hotel:**
  - A couple (2 adults) books **2 nights** with **MAP Meal Plan** (Breakfast + Dinner = ₹1,000/adult/night = ₹4,000 + GST).
  - **Scenario A (Extension):** Guest loves the hotel and extends stay from **2 nights to 5 nights** via `update_reservation`.
    - Our code updates the Room Charge from 2 nights → 5 nights, **but leaves Meal Plan stuck at 2 nights!** Hotel feeds them for 3 days **for free (loses ₹6,000+)**!
  - **Scenario B (Early Check-Out):** Guest booked 5 nights with Meal Plan, leaves after 2 nights.
    - `check_out_guest()` reduces Room Charge to 2 nights, **but still charges all 5 nights of meals!** Guest argues at checkout because they're billed for 3 days of food they won't eat!
  - **Scenario C (Extra Adult Added):** Reception edits reservation from 1 adult → 2 adults. Meal plan stays charged for 1 adult!
- **How to fix:**
  Whenever `check_in_date`, `check_out_date`, `adults_count`, `children_count`, or `rate_per_night` changes (or on early check-out), recalculate and update meal plan line items on the folio.

---

### FAIL-09 (HIGH): Early Check-Out Ignores Hotel's Custom GST Tax Rules!
*Code: `app/services/operations/reservation_service.py:553`, `1307`*

- **What happens in a real hotel:**
  - Hotel configures a custom tax rule in `outlet_tax_rules` (e.g., 12% GST or custom slab).
  - Guest checks out 1 day early.
- **What our code does:**
  `check_out_guest()` calls `_apply_room_pricing(res, folio, rate, stayed_nights)` **WITHOUT passing `tax_rate_override`**!
  `_apply_room_pricing` falls back to hardcoded `calculate_gst_tax_rate()` (5% / 18%) instead of calling `resolve_gst_rate()` from the hotel's configured `outlet_tax_rules`! Same bug inside `revert_check_out()` line 1441!
- **How to fix:**
  Always resolve `tax_rate = await resolve_gst_rate(session, outlet_id, "ROOM_CHARGE", rate)` before calling `_apply_room_pricing`.

---

### FAIL-10 (HIGH): Changing an Existing Booking From Overnight to Same-Day Hourly Charges ₹3,000 PER HOUR!
*Code: `app/services/operations/reservation_service.py:1739`, `1825-1834`*

- **What happens in a real hotel:**
  - Guest booked Room `101` for Dec 20 → Dec 21 at **₹3,000/night**.
  - Guest calls and says: *"Plans changed, I only need it for 4 hours on Dec 20 (10 AM to 2 PM)."*
  - Staff edits `check_out_date` to Dec 20 (`10:00 → 14:00`) without manually typing a new `rate_per_night`.
- **What our code does:**
  Because `category_changed` is `False` and `explicit_rate` is `None`, line 1739 keeps `rate = res.rate_per_night` (`₹3,000`).
  Then line 1827 multiplies `₹3,000 × 4 hours = ₹12,000 + GST`!
  - **Result:** A 4-hour short stay costs **4× more than a full night!** (₹12,000 instead of ₹1,000!).
- **How to fix:**
  Detect `was_hourly != is_hourly` in `update_reservation` and automatically switch to hourly rate (or nightly rate) when switching stay mode (with confirmation).

---

### FAIL-11 (HIGH): Same-Day Hourly Bookings Completely Disappear From the Room Operations Board!
*Code: `app/services/operations/board_query_service.py:72-96`*

- **What happens in a real hotel:**
  - Room `101` is booked for **today (Dec 20), 2:00 PM → 6:00 PM** (`RESERVED`, hourly booking).
  - Reception opens the **Room Reservation Board** for Dec 20.
- **What our code does:**
  The Room Board SQL filter checks:
  ```python
  Reservation.check_in_date <= target_date,
  Reservation.check_out_date > target_date,
  ```
  For a same-day booking (`2026-12-20` to `2026-12-20`), `check_out_date > target_date` is **FALSE**!
  - **Result:** Room `101` looks completely **GREEN / AVAILABLE** on the Operations Board even though it's booked from 2 PM to 6 PM! Staff see an empty green card and try to sell it to walk-ins!
- **How to fix:**
  Include `and_(Reservation.check_in_date == target_date, Reservation.check_out_date == target_date)` in the board query.

---

### FAIL-12 (HIGH): Maintenance Block in the Middle of a Multi-Day Booking Is SILENTLY IGNORED by Category Availability!
*Code: `app/services/operations/reservation_service.py:390-395`*

- **What happens in a real hotel:**
  - Category "Suite" has **only 1 room** (Suite 401).
  - Suite 401 has a scheduled **Maintenance Ticket (AC Repair)** on **Dec 23** (`blocked_from_date = Dec 23`, `blocked_to_date = Dec 23`).
  - There are **0 reservations** on Dec 21–25.
  - A guest books a **Category Pool** reservation for Suite from **Dec 21 → Dec 25** (5 days, which crosses Dec 23!).
- **What our code does:**
  Look at `validate_category_availability()` line 390:
  ```python
  check_points = sorted({req_s} | {max(req_s, min(req_e, s)) for _, s, e, _ in overlapping_intervals})
  ```
  Because there are **0 overlapping reservations**, `check_points` ONLY contains `[Dec 21 12:00]`!
  - On Dec 21, Suite 401 is NOT blocked (`blocked_ids = empty`).
  - **Dec 23 is NEVER CHECKED!**
  - **Result:** The system confirms the booking even though the hotel's ONLY Suite is under AC repair on Dec 23!
- **How to fix:**
  Add every maintenance ticket's `blocked_from_date` (clamped into `[req_s, req_e)`) into `check_points`!

---

### FAIL-13 (HIGH): Revert Check-Out Never Checks Future Reservations (Creates Double-Booking!) & Fails on Shared Rooms
*Code: `app/services/operations/reservation_service.py:1395-1464`*

- **Scenario A (Double-Booking):**
  - Guest A booked Room `101` for **Dec 18 → Dec 25**, checked out early on **Dec 20**.
  - Because Room `101` became free, **Guest B** reserved Room `101` for **Dec 22 → Dec 25** (`RESERVED`).
  - Later on Dec 20, reception accidentally clicks **Revert Check-Out** on Guest A.
  - `revert_check_out` ONLY checks if someone is currently `CHECKED_IN` right now (Guest B is `RESERVED`, not `CHECKED_IN`) — it **never calls `validate_room_availability()`!**
  - **Result:** Guest A's `Dec 18 → Dec 25` collides with Guest B's `Dec 22 → Dec 25` (causing either a Postgres crash or a double-booked room!).
- **Scenario B (Shared Room Blocked):**
  - In a 4-bed dorm with Guest A and Guest B checked in, staff checks out Guest A by mistake and clicks **Revert Check-Out**.
  - Line 1425 checks `if other_in_house or room.status == "OCCUPIED": raise BookingError(...)` without checking `room.is_shared_room`.
  - **Result:** Revert Check-Out is **completely impossible** in a shared room if even 1 other bed is occupied!

---

### FAIL-14 (MEDIUM): Reception Can Book Rooms in the PAST (Yesterday / Last Year)!
*Code: `app/services/operations/reservation_service.py:826-831`*

- **What happens in a real hotel:**
  - Receptionist mistypes check-in date as `2025-12-20` (or yesterday) instead of today `2026-12-20`, with check-out `2025-12-22`.
- **What our code does:**
  `_compute_stay_units` only checks `end_dt > start_dt`. It **never checks `check_in_date >= business_today()`**!
  - **Result:** System creates an active `RESERVED` booking in the past, corrupts historical revenue/booking stats, and leaves a zombie reservation.

---

### FAIL-15 (MEDIUM): Deleting a Room or Changing Room Status/Category Breaks Active Reservations!
*Code: `app/services/rooms/room_unit_service.py:224-239`, `338-358`, `371-390`*

- **Test Case A (`delete_room`):** Room `101` is `AVAILABLE` today, so it's NOT `OCCUPIED`, **but it has 5 upcoming `RESERVED` bookings next week.** Manager clicks Delete Room `101`.
  - `delete_room` ONLY checks `if room.status == "OCCUPIED"`! It sets `is_active = False`!
  - **Result:** All 5 future guests now point to a deleted/inactive room and crash on check-in or edit!
- **Test Case B (`update_room_status`):** Room `101` currently has a `CHECKED_IN` guest (`OCCUPIED`). Manager toggles room status directly to `AVAILABLE` via `update_room_status`.
  - No check for active `CHECKED_IN` reservations! Another walk-in guest gets checked into the same occupied room!
- **Test Case C (`update_room` category change):** Room `101` is moved from "Deluxe" to "Suite" while it has active `RESERVED` bookings in "Deluxe". Category inventory math immediately breaks.

---

### FAIL-16 (MEDIUM): Tax-Inclusive Flag Ignored, Hourly Rate Can't Be Set, & Shared Room Inventory Miscounted
*Files: `tax_service.py`, `category_service.py`, `board_query_service.py:850-904`, `reservation_service.py:409-419`*

1. **`is_tax_inclusive` is ignored:** Manager turns ON "Tax Inclusive Pricing" in GST Settings (e.g., ₹3,000 should already include GST). System STILL adds 5% GST on top (charges ₹3,150 instead of ₹3,000)!
2. **`hourly_rate` has no UI/API to configure:** `RoomCategory.hourly_rate` exists in the DB, but `create_room_category` and `update_room_category` do **not** accept `hourly_rate` — hotels are forced into `base_price / 12` forever.
3. **Hourly GST slab legal issue:** A guest books a luxury room for 5 hours at ₹2,000/hr = **₹10,000** for the day. Because `compute_room_charges_for_outlet` checks the slab against the *hourly* rate (`₹2,000 <= ₹7,500`), it charges **5% GST** instead of **18% GST** (under Indian GST, accommodation slab is based on the daily room tariff).
4. **Shared room category availability miscount:**
   - `get_category_availability()` ignores `bed_capacity` — a 6-bed dorm with 1 bed booked shows **0 available (SOLD OUT)** on the booking dropdown!
   - `validate_category_availability()` subtracts unassigned *private* reservations as `1 bed` instead of `all beds in a room`, allowing shared bookings to oversell a room already promised to an unassigned private booking!

---

## 4. Real-World Hotel Booking Scenarios Completely MISSING in Our Code

These happen **every single day** in real Indian & international hotels — and our PMS currently has **no way** to handle them properly.

---

### MISSING-01: Multi-Room / Group / Wedding / Family Booking Under ONE Reservation
- **Real Hotel Example:**
  Mr. Sharma books **5 rooms** for his daughter's wedding (3 Deluxe + 2 Suites) from Dec 20–22. He wants **one booking code** (`GRP-2026-...`), **one combined advance payment** of ₹50,000, and **one single GST invoice** for all 5 rooms.
- **What happens in DeskFloow today:**
  Reception must create **5 completely separate reservations**, split his ₹50,000 payment manually across 5 folios, and hand him 5 separate bills. If he cancels 1 room or extends all 5 rooms, staff must edit 5 bookings one by one.
- **What we should add:**
  A `GroupBooking` / parent booking link + **Master Folio** option where room charges from linked rooms route to one combined invoice.

---

### MISSING-02: Extra Bed / Extra Adult / Extra Child Charges
- **Real Hotel Example:**
  A Deluxe room costs ₹3,000/night for 2 adults (`max_adults = 2`). A family of **3 adults** arrives and asks for **1 extra mattress** (hotel charges +₹800/night extra bed).
- **What happens in DeskFloow today:**
  1. Entering `3 adults` gets **hard-blocked** (`OCCUPANCY_EXCEEDED: allows at most 2 adults`).
  2. Even if `max_adults = 3`, the room costs the exact same ₹3,000 whether 1, 2, or 3 adults stay — there is no automatic extra-person/extra-bed tariff! Staff has to manually hack `rate_per_night` or post manual `OTHER` folio charges every day.
- **What we should add:**
  `base_adults`, `max_extra_beds`, `extra_adult_charge`, `extra_child_charge` on `RoomCategory`, automatically added to stay pricing.

---

### MISSING-03: Day-by-Day / Weekend / Festival Dynamic Pricing (Rate Calendar)
- **Real Hotel Example:**
  - Thursday (Dec 24): ₹3,000/night
  - Friday (Dec 25 — Christmas): ₹5,500/night
  - Saturday (Dec 26 — Weekend): ₹5,500/night
  A guest books **Dec 24 → Dec 27 (3 nights)**. Total room charge must be `3,000 + 5,500 + 5,500 = ₹14,000`.
- **What happens in DeskFloow today:**
  `Reservation` only has ONE single flat `rate_per_night` number! It is **mathematically impossible** to charge ₹3,000 on Thursday and ₹5,500 on Friday/Saturday in one booking.
- **What we should add:**
  A `reservation_nightly_rates` table (per-night rate breakdown) + optional seasonal/weekend rate calendar.

---

### MISSING-04: Early Check-In Fee & Late Check-Out Fee (Half-Day Charges)
- **Real Hotel Example:**
  - Standard check-in is **12:00 PM**; guest arrives at **6:00 AM** and wants the room immediately → hotel charges **₹1,000 early check-in fee**.
  - Standard check-out is **11:00 AM**; guest leaves at **4:00 PM** → hotel charges **50% late check-out fee (₹1,500)**.
- **What happens in DeskFloow today:**
  Reception can check them in at 6 AM or check them out at 4 PM with **zero warning and zero fee**. Unless the receptionist remembers to manually add an `OTHER` charge on the folio, the hotel loses early/late check-in revenue every day.
- **What we should add:**
  Configurable Early Check-In / Late Check-Out grace period & slab fees on `Outlet`, prompted automatically during check-in / check-out.

---

### MISSING-05: Accompanying Guests & Mandatory Government ID Collection (Indian Legal Requirement!)
- **Real Hotel Example:**
  A husband and wife (or 3 friends) check into Room `101`. Under Indian police/hotel regulations (and **Form C** for foreign tourists), the hotel is **legally required** to record the **name and Aadhaar/Passport ID of EVERY adult guest** staying in the room.
- **What happens in DeskFloow today:**
  `Reservation` only has ONE `guest_id`! There is **nowhere** to store the 2nd or 3rd guest's name, phone, or ID proof.
- **What we should add:**
  A `reservation_guests` join table (primary guest + accompanying guests with individual ID type/number/photo & foreign C-Form fields).

---

### MISSING-06: Security / Caution Deposit & Actual Refund Recording
- **Real Hotel Example:**
  1. Room bill is ₹3,150. Hotel takes ₹3,150 room rent + **₹2,000 refundable cash security deposit** (for minibar/key/damages). At checkout, hotel returns ₹2,000 cash.
  2. Guest paid ₹10,000 advance, checked out 2 days early (new total ₹6,300), so hotel refunds **₹3,700 via UPI**.
- **What happens in DeskFloow today:**
  1. Cannot collect a security deposit above `grand_total` (`OVERPAYMENT: Advance payment cannot exceed booking total`).
  2. Cannot record the ₹3,700 refund in `FolioPayment` because DB enforces `CHECK (amount > 0)`.
  3. Because the refund can never be recorded, `paid_amount (₹10,000) != grand_total (₹6,300)` — **the guest's folio stays stuck in `OPEN` status FOREVER** even after the hotel already returned the money!
- **What we should add:**
  Separate `SECURITY_DEPOSIT` hold/release tracking, AND a `REFUND` payment type (or `record_folio_refund` mutation) that records refund method/reference and closes the folio cleanly to `SETTLED`.

---

### MISSING-07: Folio Discounts & Complimentary Stays (DB Column Exists, No API!)
- **Real Hotel Example:**
  - VIP returning guest gets a **10% discount** or manager waives **₹500** because the hot water was delayed.
  - Travel blogger / owner's relative gets a **Complimentary (100% free)** stay with audit trail.
- **What happens in DeskFloow today:**
  `GuestFolio.discount_amount` exists in the database and math, **but there is NO GraphQL mutation or API to apply a discount!** Staff can only edit the room rate directly (which hides the discount from revenue reports and GST invoice line items).
- **What we should add:**
  `apply_folio_discount(folio_id, amount_or_percent, reason)` mutation restricted to `MANAGER`/`OWNER` with full audit logging.

---

### MISSING-08: Split Billing / Split Folios (Company Pays Room, Guest Pays Food & Spa)
- **Real Hotel Example:**
  A corporate executive stays 3 nights. Their company (**Infosys**) pays **Room + Breakfast + GST** (needs a B2B GST invoice with Infosys GSTIN). The guest personally pays **Bar + Laundry + Spa** on their personal credit card.
- **What happens in DeskFloow today:**
  Every reservation has only ONE primary folio (`_primary_folio`). All charges get mixed into one bill — impossible to print two clean invoices or bill a company GSTIN separately.
- **What we should add:**
  Multi-folio routing (Folio A: Company/Room, Folio B: Guest/Incidentals) + B2B Company GSTIN & Bill-to-Company (BTC) ledger.

---

### MISSING-09: Stay-Over Daily Housekeeping While Guest Is Checked In!
*Code: `app/services/operations/housekeeping_service.py:61`, `148`*
- **Real Hotel Example:**
  A guest stays for **5 nights**. Every morning at 10 AM, while the guest goes out for sightseeing (still `CHECKED_IN`), housekeeping cleans the room, changes towels, and refills water bottles (**Stay-Over Clean**).
- **What happens in DeskFloow today:**
  `mark_room_for_cleaning` and `update_housekeeping_task` **HARD-BLOCK** creating or completing ANY housekeeping task while a guest is `CHECKED_IN` (`ROOM_OCCUPIED: Check out the guest first before sending the room for cleaning`)!
- **What we should add:**
  Support `STAYOVER_CLEAN` / `DND` (Do Not Disturb) task types on `OCCUPIED` rooms without changing `room.status` away from `OCCUPIED`.

---

### MISSING-10: Maintenance Ticket API Missing (Cannot Schedule Future Room Repair Blocks!)
- **Real Hotel Example:**
  Room `104` needs bathroom tiling from **Dec 25 → Dec 28**. Today is Dec 20, so the hotel wants to keep selling Room `104` on **Dec 20–24** and **Dec 29+**, while blocking only **Dec 25–28**.
- **What happens in DeskFloow today:**
  The `MaintenanceTicket` table and availability checks exist in the backend, **but there is NO API/mutation to create, edit, or close a `MaintenanceTicket`!** Staff can only flip `room.status = MAINTENANCE`, which blocks the room for **ALL dates immediately** (even Dec 20–24!).
- **What we should add:**
  CRUD mutations for `MaintenanceTicket` (with check that no active reservations overlap the maintenance dates before blocking).

---

### MISSING-11: Automated Night Audit (End-of-Day Closing, Auto-No-Show, Daily Posting)
- **Real Hotel Example:**
  At **12:00 AM / 2:00 AM**, real hotel PMS runs **Night Audit**:
  1. Flags all `RESERVED` guests who never arrived today (No-Show list).
  2. Flags all `CHECKED_IN` guests whose checkout was today (Overstays) and posts their extra night charge.
  3. Posts daily room revenue for each night stayed (proper hotel accrual accounting).
  4. Locks yesterday's financial records so staff cannot tamper with closed cash/revenue figures.
- **What happens in DeskFloow today:**
  None of this exists. Full 5-night room revenue is dumped onto the folio on Day 1 at booking creation; unarrived rooms stay stuck as `RESERVED` indefinitely; past folios can be edited freely.

---

### MISSING-12: Cancellation Policy Engine (Automated Rules Instead of Guesswork)
- **Real Hotel Example:**
  Hotel policy: *Free cancellation up to 24 hours before check-in; 1 night charge within 24 hours; 100% non-refundable for Special Deal bookings.*
- **What happens in DeskFloow today:**
  Every cancellation with advance payment returns `NO_POLICY_CONFIGURED:STAFF_DETERMINED`, forcing a manager to manually calculate and type the retained amount every single time.

---

### MISSING-13: OTA Channel Support (Booking.com / MakeMyTrip / Agoda / Goibibo) & Commissions
- **Real Hotel Example:**
  70% of hotel bookings in India come from **MakeMyTrip, Goibibo, Booking.com, Agoda, Airbnb** — often with OTA booking IDs, 15–20% commission, and prepaid virtual cards / "Pay at Hotel" flags.
- **What happens in DeskFloow today:**
  `VALID_BOOKING_SOURCES` only allows `("WALKIN", "DIRECT", "WHATSAPP", "WEBSITE", "OTHER")`. No OTA booking reference, no commission tracking, no prepaid-by-OTA vs pay-at-hotel distinction.

---

### MISSING-14: Waitlist & Controlled Overbooking
- **Real Hotel Example:**
  All 10 Deluxe rooms are booked for Saturday, but 2 bookings haven't paid advance yet and might cancel. A VIP calls — reception wants to put them on a **Waitlist** and get notified the second a room cancels.
- **What happens in DeskFloow today:**
  Only hard rejection (`CATEGORY_SOLD_OUT`). No `WAITLISTED` reservation status.

---

### MISSING-15: Duplicate Booking Warning & Safe Multi-Booking Name Handling
- **Real Hotel Example:**
  1. Receptionist clicks "Book" twice (or guest calls twice) → same phone books 2 rooms for the exact same dates by accident.
  2. Mr. Patel uses his own phone number to book Room 101 for himself ("Rajesh Patel") and Room 102 for his father ("Suresh Patel").
- **What happens in DeskFloow today:**
  1. No duplicate warning if `idempotency_key` differs.
  2. Because guests are keyed uniquely by `(client_id, phone)`, editing the guest name on Room 102 to "Suresh Patel" **silently overwrites Rajesh Patel's name on Room 101 too!**

---

### MISSING-16: Front-Desk Role Permissions for Operational Tasks (Cancel / No-Show)
- **Real Hotel Example:**
  Night shift receptionist at 11:30 PM needs to mark an unarrived unpaid walk-in hold as `NO_SHOW` so they can sell the room to a walk-in guest standing in front of them.
- **What happens in DeskFloow today:**
  `CANCELLATION_ROLES = ("OWNER", "MANAGER")` completely blocks receptionists from cancelling or marking no-show even on unpaid `RESERVED` holds, forcing them to wake up a manager at midnight!

---

## 5. Priority Fix Roadmap (What to Fix First Before Going Live)

### P0 — Fix Immediately (Otherwise App Crashes in Production)
1. **Fix PostgreSQL `chk_reservation_dates`** to allow same-day hourly bookings (`check_out_date = check_in_date AND check_out_time > check_in_time`).
2. **Fix PostgreSQL `excl_reservations_room_daterange`** to ignore `is_shared_booking = TRUE` so 2nd+ shared room beds don't crash Postgres.
3. **Fix same-day afternoon reservation block** (`reservation_service.py:884` & `board_query_service.py:1087`): only enforce `_assert_room_ready` on actual check-in, not future-today reservations.
4. **Fix `quote_room_change` for hourly bookings** so moving an hourly booking doesn't wipe the bill to ₹0.
5. **Fix `board_query_service.py`** so same-day hourly bookings appear on the Room Reservation Board.

### P1 — Fix Before Real Hotel Launch (Prevents Revenue Loss & Double-Bookings)
6. **Charge overstay nights on `check_out_guest`** (and block double-booking rooms still physically occupied by overstaying guests).
7. **Recalculate meal plan charges** on `update_reservation` and early `check_out_guest`.
8. **Use `resolve_gst_rate()`** inside `check_out_guest` and `revert_check_out`, and implement `is_tax_inclusive` math.
9. **Fix `validate_category_availability` sweep-line** to include maintenance ticket start dates and fix unassigned private vs shared slot math.
10. **Fix `revert_check_out`** to re-validate future availability and support shared rooms.
11. **Block past-date bookings** (`check_in_date < business_today()`), and block `delete_room` / `update_room_status` when active `RESERVED`/`CHECKED_IN` bookings exist.
12. **Switch rate properly** when editing a booking between overnight and hourly, and add `hourly_rate` to category create/update APIs.

### P2 — Essential Real-Hotel Features to Build Next
13. **Accompanying guests + ID records** (`reservation_guests` — legally required in India).
14. **Mid-stay room change split pricing** (keep past nights at old rate, charge remaining nights at new rate).
15. **Security deposit + Refund recording** (so overpaid folios can close cleanly).
16. **Stay-over daily housekeeping** (`STAYOVER_CLEAN` allowed on `OCCUPIED` rooms).
17. **MaintenanceTicket CRUD API** + **Folio Discount API** + **Extra Bed / Extra Adult pricing** + **Multi-Room / Group bookings**.

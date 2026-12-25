# DeskFloow PMS — Section 4 Extensions QA & E2E Testing Guide (All 16 Items)

This guide documents all **16 real-world hotel PMS features** from `14-Room-Booking-Logic-Worst-Case-Tests-and-Real-Hotel-Gaps.md` (`MISSING-01` through `MISSING-16`), their implementation status, and step-by-step manual & automated test cases.

---

## 1. Implementation Status Matrix (Section 4: `MISSING-01` to `MISSING-16`)

| ID | Feature | DB / Alembic | Backend Service & GraphQL | Frontend UI | Automated Tests |
| --- | --- | :---: | :---: | :---: | --- |
| **MISSING-01** | Multi-Room / Group Bookings (`GRP-...`, combined advance) | ✅ | ✅ | ✅ (`OperationsPage` → **Group**) | Pytest + GraphQL |
| **MISSING-02** | Extra Bed / Extra Adult & Child Pricing | ✅ | ✅ | ✅ (`CreateCategoryModal`) | Pytest |
| **MISSING-03** | Dynamic Rate Calendar (`category_rate_overrides` + per-night sum) | ✅ | ✅ | ✅ (`OperationsPage` → **Rates**) | Pytest + GraphQL |
| **MISSING-04** | Early Check-In & Late Check-Out Auto-Fees | ✅ | ✅ | ✅ (`Settings` → Property Profile) | Pytest |
| **MISSING-05** | Accompanying Guests & Compliance IDs | ✅ | ✅ | ✅ (`ReservationDetailsModal`) | Pytest + GraphQL + Chrome |
| **MISSING-06** | Folio Refund Recording (Overpayment Settlement) | ✅ | ✅ | ✅ (`FolioModal`) | Pytest + GraphQL + Chrome |
| **MISSING-07** | Folio Discounts (`AMOUNT` / `PERCENT` + Audit) | ✅ | ✅ | ✅ (`FolioModal`) | Pytest + GraphQL + Chrome |
| **MISSING-08** | B2B Company Billing & GSTIN on Folio | ✅ | ✅ | ✅ (`FolioModal`) | Pytest + GraphQL + Chrome |
| **MISSING-09** | Stay-Over Daily Housekeeping (`STAYOVER_CLEAN` / `DND`) | ✅ | ✅ | ✅ (`HousekeepingHub`) | Pytest |
| **MISSING-10** | Date-Range Room OOO Maintenance Tickets | ✅ | ✅ | ✅ (`HousekeepingHub`) | Pytest + GraphQL + Chrome |
| **MISSING-11** | Night Audit (Preview, Run, History, Double-Run Lock) | ✅ | ✅ | ✅ (`OperationsPage` → **Night Audit**) | Pytest + GraphQL + Chrome |
| **MISSING-12** | Automated Cancellation Policy Engine | ✅ | ✅ | ✅ (`Settings` → Property Profile) | Pytest |
| **MISSING-13** | OTA Channels (`MMT`, `BOOKING_COM`, `GOIBIBO`, `AGODA`, `AIRBNB`) | ✅ | ✅ | ✅ (Filter & Badges) | Pytest + GraphQL |
| **MISSING-14** | Waitlisted Guests (Create, Filter, Promote) | ✅ | ✅ | ✅ (`NewReservationModal` + `ReservationListTab`) | Pytest + GraphQL + Chrome |
| **MISSING-15** | Duplicate Booking Warning & Name Snapshot | ✅ | ✅ | ✅ (`NewReservationModal`) | Pytest + GraphQL |
| **MISSING-16** | Front-Desk Unpaid Cancel / No-Show Permission | ✅ | ✅ | ✅ (`ReservationDetailsModal`) | Pytest |

---

## 2. Step-by-Step Manual QA Test Cases (Browser)

### Test 1: Group / Multi-Room Booking (`MISSING-01`)
1. On **PMS (`/operations`)**, click **Group** in the top-right action bar.
2. Enter **Group Name** = `"Sharma Wedding"`, **Leader Name** = `"Rajesh"`, **Phone** = `"9823100888"`, **Rooms** = `2`, **Advance** = `1000`, and click **Create Group**.
   - **Expected:** Toast `"Created Group GRP-... (2 rooms)."` and 2 linked reservations created with the ₹1,000 advance allocated across their folios.

---

### Test 2: Extra Bed / Extra Adult & Child Pricing (`MISSING-02`)
1. Go to **Rooms → Create Category**, set **Base Price** = `3000`, **Max Adults** = `3`, **Base Adults Included** = `2`, **Extra Adult / Bed (₹)** = `800`, **Extra Child Fee (₹)** = `400`.
2. Create a reservation for **3 Adults** in that category.
   - **Expected:** `ratePerNight` automatically computes `3000 + 800 = ₹3,800/night`.

---

### Test 3: Dynamic Rate Calendar (`MISSING-03`)
1. On **PMS (`/operations`)**, click **Rates** in the top-right action bar.
2. Select a category (e.g., `Deluxe Room`, base ₹3,000), pick a future date range, enter **Rate** = `5500`, and click **Save Rate Override**.
   - **Expected:** Toast `"Updated dynamic rate overrides."` and the overridden date/rate rows display below.
3. Book a stay spanning both a standard night and an overridden night (e.g., `3000 + 5500`).
   - **Expected:** Total room charges equal the exact sum of the nightly rates (`₹8,500` + GST).

---

### Test 4: Early Check-In / Late Check-Out Fees & Cancellation Policy (`MISSING-04`, `12`)
1. Go to **Settings → Property Profile**.
2. Set **Early Check-In Fee (₹)**, **Grace (Mins)**, **Late Check-Out Fee (₹)**, **Grace (Mins)**, **Free Cancel Window (Hours)**, and **Cancel Penalty Rule** (`ONE_NIGHT`, `PERCENT`, or `FIXED`), then click **Save Configuration**.
   - **Expected:**
     - Checking in earlier than `defaultCheckInTime - grace` auto-posts an `EARLY_CHECKIN` folio line item.
     - Checking out later than `defaultCheckOutTime + grace` auto-posts a `LATE_CHECKOUT` folio line item.
     - Cancelling a paid reservation without manual `retainedAmount` automatically applies the configured policy.

---

### Test 5: Date-Range Room OOO Maintenance Block (`MISSING-10`)
1. Go to **PMS → Housekeeping Hub** → click **Schedule OOO Block**.
2. Select **Room 101**, future **From/To Dates**, **Issue** = `"AC compressor service"`, **Severity** = `Major`, click **Confirm OOO Block**.
   - **Expected:** Blocks only the target dates; non-overlapping dates remain bookable. Overlapping active stays are rejected.
3. Click **Resolve & Release** to close the ticket.

---

### Test 6: Waitlisted Guests & Promotion (`MISSING-14`)
1. Open **+ New Booking**, fill guest details, proceed to Step 3, click **Add to Waitlist**.
   - **Expected:** Status `WAITLISTED`, `room_id = null`, `advancePayment = 0`.
2. Filter by **Waitlisted** pill in **Reservations** and click **Promote** once a room is free.
   - **Expected:** Promotes to `RESERVED` (or shows `CATEGORY_SOLD_OUT` if still full).

---

### Test 7: Accompanying Guests, Folio Discount, Refund & Company GSTIN (`MISSING-05`, `06`, `07`, `08`)
1. Open **Reservation Details** → **Accompanying Guests** → **Add Guest ID** → add `"Meera Patil"` (`Aadhaar: 1234-5678-9012`) → remove via trash icon.
2. Open **Folio** → record full payment → click **Apply Discount** (`₹150`) → click **Record Refund (₹150)** → **Confirm Refund** → click **Company / GSTIN** (`Infosys Ltd`, `29AABCI1681G1Z0`).
   - **Expected:** Discount reduces total, refund settles overpayment cleanly to `PAID IN FULL`, and B2B billing displays on folio.

---

### Test 8: Night Audit & Duplicate Booking Warning (`MISSING-11`, `15`)
1. Click **Night Audit** in **PMS** header → verify live `Occupied Rooms`, `No-Shows`, `Overstays`, `Room Revenue / ADR` → run Night Audit (re-running same date is blocked).
2. Open **+ New Booking** with a phone & dates that match an existing active booking → verify the amber **Possible duplicate** warning banner appears.

---

## 3. Automated Test Commands

### Backend + GraphQL E2E Suite (16 Tests)
```powershell
cd d:\HRM\HRM-backend
.\.venv\Scripts\python.exe -m pytest tests\test_syntax_format.py tests\test_pms_e2e_pune.py tests\test_pms_extensions_e2e.py -v
```

### Frontend Typecheck, Lint & Build
```powershell
cd d:\HRM\HRM-frontend
npm run check
npm run build
```

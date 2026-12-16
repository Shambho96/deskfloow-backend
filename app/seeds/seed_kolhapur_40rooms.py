"""Idempotent Realistic Seeder for Kolhapur (1 Building, 2 Floors, 40 Rooms + Bookings + POS/KDS).

Usage (from HRM-backend/):
    python -m app.seeds.seed_kolhapur_40rooms --outlet-id 1 --dry-run
    python -m app.seeds.seed_kolhapur_40rooms --outlet-id 1
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import secrets
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update

if os.environ.get("DEBUG", "").lower() not in ("", "true", "false", "1", "0"):
    os.environ.pop("DEBUG", None)

from app.db.session import AsyncSessionLocal, engine  # noqa: E402
from app.models.building import Building  # noqa: E402
from app.models.floor import Floor  # noqa: E402
from app.models.folio import FolioLineItem, FolioPayment, GuestFolio  # noqa: E402
from app.models.guest import Guest  # noqa: E402
from app.models.hotel_config import HotelGuestTag, HotelSpecialRequest  # noqa: E402
from app.models.housekeeping import HousekeepingTask  # noqa: E402
from app.models.loyalty import LoyaltyTier  # noqa: E402
from app.models.outlet import Outlet  # noqa: E402
from app.models.pos import (  # noqa: E402
    PosFloor,
    PosKotTicket,
    PosMenuCategory,
    PosMenuItem,
    PosOrder,
    PosOrderItem,
    PosPayment,
    PosTable,
)
from app.models.reservation import Reservation  # noqa: E402
from app.models.room import Room  # noqa: E402
from app.models.room_category import RoomCategory  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.operations.common import compute_room_charges, money  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
RNG_SEED = 20261214
PREFIX = "KLP40"

CATEGORY_SPECS = [
    ("Standard Room", "STD", Decimal("2200.00"), 2, 1, ["Wi-Fi", "AC", "TV", "Tea/Coffee Maker"]),
    ("Deluxe Room", "DLX", Decimal("3200.00"), 2, 2, ["Wi-Fi", "AC", "Smart TV", "Mini Fridge", "Work Desk"]),
    ("Executive Room", "EXE", Decimal("4500.00"), 3, 2, ["Wi-Fi", "AC", "Smart TV", "Balcony", "Breakfast Included"]),
    ("Junior Suite", "JST", Decimal("6500.00"), 4, 2, ["Wi-Fi", "AC", "Living Area", "Bathtub", "King Bed"]),
]

MALE_FIRST_NAMES = [
    "Aarav",
    "Rohan",
    "Vikram",
    "Aditya",
    "Siddharth",
    "Karan",
    "Rahul",
    "Nikhil",
    "Sandeep",
    "Omkar",
    "Pranav",
    "Yash",
    "Akshay",
    "Deepak",
    "Harsh",
    "Tejas",
    "Kunal",
    "Amit",
    "Rajesh",
    "Varun",
    "Manish",
    "Saurabh",
    "Chetan",
    "Abhishek",
    "Nitin",
]
FEMALE_FIRST_NAMES = [
    "Sneha",
    "Priya",
    "Neha",
    "Pooja",
    "Ananya",
    "Meera",
    "Divya",
    "Kavita",
    "Shruti",
    "Rutuja",
    "Swati",
    "Komal",
    "Prajakta",
    "Madhuri",
    "Gauri",
    "Sonali",
    "Pallavi",
    "Riya",
    "Nandini",
    "Isha",
    "Tanvi",
    "Aishwarya",
    "Sayali",
    "Mayuri",
    "Ashwini",
]
SURNAMES = [
    "Kulkarni",
    "Deshmukh",
    "Patil",
    "Joshi",
    "Sawant",
    "Chavan",
    "Shinde",
    "Jadhav",
    "More",
    "Gokhale",
    "Bhosale",
    "Nair",
    "Verma",
    "Iyer",
    "Mehta",
    "Pawar",
    "Bansal",
    "Rao",
    "Salunkhe",
    "Mane",
]


def build_500_guest_specs(rng: random.Random) -> List[Tuple[str, str]]:
    """Build 500 distinct (full_name, gender) pairs deterministically."""
    combos: List[Tuple[str, str]] = []
    for fname in MALE_FIRST_NAMES:
        for sname in SURNAMES:
            combos.append((f"{fname} {sname}", "M"))
    for fname in FEMALE_FIRST_NAMES:
        for sname in SURNAMES:
            combos.append((f"{fname} {sname}", "F"))
    rng.shuffle(combos)
    return combos[:500]


BOOKING_SOURCES = ["WALKIN", "DIRECT", "WEBSITE", "WHATSAPP", "OTHER"]
FOLIO_PAYMENT_METHODS = ["UPI_QR", "CREDIT_CARD", "DEBIT_CARD", "CASH", "BANK_TRANSFER"]
POS_PAYMENT_METHODS = ["UPI", "CARD", "CASH"]

SPECIAL_REQUEST_SPECS = [
    ("EARLY_CHECKIN", "Early Check-in", "ARRIVAL", False, Decimal("0.00"), "clock"),
    ("LATE_CHECKOUT", "Late Checkout (up to 3 PM)", "DEPARTURE", True, Decimal("500.00"), "clock"),
    ("EXTRA_BED", "Extra Bed / Mattress", "ROOM", True, Decimal("800.00"), "bed"),
    ("AIRPORT_PICKUP", "Kolhapur Airport Pickup", "TRANSPORT", True, Decimal("1200.00"), "car"),
]

GUEST_TAG_SPECS = [
    ("VIP", "#7c3aed", "STATUS", "High-priority VIP guest"),
    ("Corporate", "#2563eb", "SEGMENT", "Corporate / business traveler"),
    ("Returning Guest", "#059669", "LOYALTY", "Repeat guest at Kolhapur"),
]

LOYALTY_TIER_SPECS = [
    ("STANDARD", "Standard", Decimal("0.00"), 0, Decimal("0.00"), "#64748b", ["Free Wi-Fi"]),
    ("SILVER", "Silver", Decimal("15000.00"), 3, Decimal("5.00"), "#94a3b8", ["5% Room Discount", "Early Check-in"]),
    ("GOLD", "Gold", Decimal("40000.00"), 7, Decimal("10.00"), "#eab308", ["10% Room Discount", "Late Checkout"]),
    (
        "PLATINUM",
        "Platinum",
        Decimal("100000.00"),
        15,
        Decimal("15.00"),
        "#8b5cf6",
        ["15% Room Discount", "Complimentary Breakfast"],
    ),
]

MENU_SPECS = [
    (
        "Breakfast",
        "sunrise",
        [
            (
                "Classic Omelette & Pancake Platter",
                "Fluffy 3-egg omelette with buttermilk pancakes.",
                Decimal("290.00"),
                "NON_VEG",
                "KITCHEN",
                15,
                "https://images.unsplash.com/photo-1525351484163-7529414344d8?auto=format&fit=crop&w=800&q=80",
            ),
            (
                "Masala Dosa & Sambar",
                "Crispy golden dosa with potato masala & coconut chutney.",
                Decimal("150.00"),
                "VEG",
                "KITCHEN",
                15,
                "https://upload.wikimedia.org/wikipedia/commons/4/43/Masala_dosa_01.jpg",
            ),
            (
                "Avocado Poached Egg Toast",
                "Sourdough toast topped with smashed avocado and poached egg.",
                Decimal("400.00"),
                "NON_VEG",
                "KITCHEN",
                20,
                "https://images.unsplash.com/photo-1588137378633-dea1336ce1e2?auto=format&fit=crop&w=800&q=80",
            ),
            (
                "Fluffy Blueberry Pancakes",
                "Stack of warm pancakes with fresh blueberries & maple syrup.",
                Decimal("200.00"),
                "VEG",
                "KITCHEN",
                15,
                "https://images.unsplash.com/photo-1567620905732-2d1ec7ab7445?auto=format&fit=crop&w=800&q=80",
            ),
        ],
    ),
    (
        "Main Course",
        "utensils",
        [
            (
                "Butter Chicken & Garlic Naan",
                "Rich tomato-butter gravy served with 2 garlic naans.",
                Decimal("600.00"),
                "NON_VEG",
                "KITCHEN",
                25,
                "https://www.themealdb.com/images/media/meals/wuxrtu1483564410.jpg",
            ),
            (
                "Paneer Tikka Masala Platter",
                "Char-grilled cottage cheese in spiced makhani gravy.",
                Decimal("500.00"),
                "VEG",
                "KITCHEN",
                20,
                "https://www.themealdb.com/images/media/meals/xxpqsy1511452222.jpg",
            ),
            (
                "Hyderabadi Chicken Dum Biryani",
                "Fragrant basmati rice slow-cooked with spiced chicken & raita.",
                Decimal("700.00"),
                "NON_VEG",
                "KITCHEN",
                30,
                "https://upload.wikimedia.org/wikipedia/commons/9/9d/Indian_biryani.jpg",
            ),
            (
                "Dal Makhani & Jeera Rice",
                "24-hour simmered black lentils with cumin-tempered rice.",
                Decimal("450.00"),
                "VEG",
                "KITCHEN",
                20,
                "https://www.themealdb.com/images/media/meals/wyxwsp1486979827.jpg",
            ),
        ],
    ),
    (
        "Starters & Snacks",
        "flame",
        [
            (
                "Kolhapuri Paneer Tikka",
                "Smoky marinated paneer skewers with mint chutney.",
                Decimal("340.00"),
                "VEG",
                "KITCHEN",
                15,
                "https://upload.wikimedia.org/wikipedia/commons/f/f2/Paneer_tikka.jpg",
            ),
            (
                "Crispy Chicken Lollipop",
                "Spiced wok-tossed chicken wings with schezwan dip.",
                Decimal("380.00"),
                "NON_VEG",
                "KITCHEN",
                18,
                "https://www.themealdb.com/images/media/meals/xvsurr1511719182.jpg",
            ),
            (
                "Veg Club Sandwich",
                "Triple-decker grilled sandwich with fries & coleslaw.",
                Decimal("240.00"),
                "VEG",
                "KITCHEN",
                12,
                "https://upload.wikimedia.org/wikipedia/commons/4/4f/Club_sandwich.png",
            ),
            (
                "Peri-Peri French Fries",
                "Crisp golden fries dusted with peri-peri seasoning.",
                Decimal("180.00"),
                "VEG",
                "KITCHEN",
                10,
                "https://images.unsplash.com/photo-1576107232684-1279f390859f?auto=format&fit=crop&w=800&q=80",
            ),
        ],
    ),
    (
        "Beverages",
        "coffee",
        [
            (
                "South Indian Filter Coffee",
                "Authentic brass-dabara frothy filter coffee.",
                Decimal("110.00"),
                "VEG",
                "BAR",
                5,
                "https://images.unsplash.com/photo-1509042239860-f550ce710b93?auto=format&fit=crop&w=800&q=80",
            ),
            (
                "Kolhapuri Masala Chai",
                "Freshly brewed spiced milk tea with ginger & cardamom.",
                Decimal("90.00"),
                "VEG",
                "BAR",
                5,
                "https://images.unsplash.com/photo-1576092768241-dec231879fc3?auto=format&fit=crop&w=800&q=80",
            ),
            (
                "Fresh Lime Soda",
                "Chilled sparkling lime cooler (sweet / salted).",
                Decimal("120.00"),
                "VEG",
                "BAR",
                5,
                "https://images.unsplash.com/photo-1588625154565-0095dd17e483?auto=format&fit=crop&w=800&q=80",
            ),
            (
                "Mango Lassi",
                "Creamy Alphonso mango yogurt smoothie.",
                Decimal("160.00"),
                "VEG",
                "BAR",
                8,
                "https://upload.wikimedia.org/wikipedia/commons/7/7b/Tasty_Mango_lassi_picture.JPG",
            ),
        ],
    ),
]


def ist_today() -> date:
    return datetime.now(IST).date()


def ist_dt(d: date, hour: int = 12, minute: int = 0) -> datetime:
    return datetime.combine(d, time(hour, minute), tzinfo=IST).astimezone(timezone.utc)


def _category_for_room(room_num: int) -> str:
    pos = room_num % 100
    if pos <= 8:
        return "Standard Room"
    if pos <= 14:
        return "Deluxe Room"
    if pos <= 18:
        return "Executive Room"
    return "Junior Suite"


async def seed_rooms_and_infra(db, cid: int, oid: int) -> Tuple[Dict[str, RoomCategory], List[Room], Counter]:
    stats: Counter = Counter()

    # Repair any invalid Room.status from prior runs ('DIRTY' -> 'CLEANING')
    await db.execute(update(Room).where(Room.outlet_id == oid, Room.status == "DIRTY").values(status="CLEANING"))

    existing_cats = {
        c.name: c for c in (await db.scalars(select(RoomCategory).where(RoomCategory.outlet_id == oid))).all()
    }
    cats_by_name: Dict[str, RoomCategory] = {}
    for name, code, price, max_a, max_c, amenities in CATEGORY_SPECS:
        cat = existing_cats.get(name)
        if not cat:
            cat = RoomCategory(
                client_id=cid,
                outlet_id=oid,
                name=name,
                code=code,
                base_price=price,
                max_adults=max_a,
                max_children=max_c,
                amenities=", ".join(amenities),
                is_active=True,
            )
            db.add(cat)
            stats["categories_created"] += 1
        cats_by_name[name] = cat
    await db.flush()

    bldg = await db.scalar(select(Building).where(Building.outlet_id == oid, Building.name == "Main Tower"))
    if not bldg:
        bldg = Building(
            client_id=cid,
            outlet_id=oid,
            name="Main Tower",
            code="MT",
            building_type="HOTEL_TOWER",
            display_order=1,
            is_active=True,
        )
        db.add(bldg)
        await db.flush()
        stats["buildings_created"] += 1

    existing_floors = {
        f.floor_number: f for f in (await db.scalars(select(Floor).where(Floor.building_id == bldg.id))).all()
    }
    floors: Dict[int, Floor] = {}
    for fnum, fname in [(1, "First Floor"), (2, "Second Floor")]:
        fl = existing_floors.get(fnum)
        if not fl:
            fl = Floor(
                client_id=cid,
                outlet_id=oid,
                building_id=bldg.id,
                floor_number=fnum,
                name=fname,
                is_active=True,
            )
            db.add(fl)
            stats["floors_created"] += 1
        floors[fnum] = fl
    await db.flush()

    existing_rooms = {r.room_number: r for r in (await db.scalars(select(Room).where(Room.outlet_id == oid))).all()}
    rooms: List[Room] = []
    for fnum in (1, 2):
        fl = floors[fnum]
        for idx in range(1, 21):
            rnum = fnum * 100 + idx
            rstr = str(rnum)
            rm = existing_rooms.get(rstr)
            if not rm:
                cat = cats_by_name[_category_for_room(rnum)]
                rm = Room(
                    client_id=cid,
                    outlet_id=oid,
                    floor_id=fl.id,
                    category_id=cat.id,
                    room_number=rstr,
                    status="AVAILABLE",
                    is_active=True,
                )
                db.add(rm)
                stats["rooms_created"] += 1
            rooms.append(rm)
    await db.flush()

    # Seed HotelSpecialRequest, HotelGuestTag, LoyaltyTier if missing
    existing_reqs = {
        r.code
        for r in (await db.scalars(select(HotelSpecialRequest).where(HotelSpecialRequest.outlet_id == oid))).all()
    }
    for order, (code, label, category, chargeable, price, icon) in enumerate(SPECIAL_REQUEST_SPECS, start=1):
        if code not in existing_reqs:
            db.add(
                HotelSpecialRequest(
                    client_id=cid,
                    outlet_id=oid,
                    code=code,
                    label=label,
                    category=category,
                    is_chargeable=chargeable,
                    price=price,
                    icon=icon,
                    display_order=order,
                    is_active=True,
                )
            )
    existing_tags = {
        t.name for t in (await db.scalars(select(HotelGuestTag).where(HotelGuestTag.outlet_id == oid))).all()
    }
    for order, (tname, color, cat, desc) in enumerate(GUEST_TAG_SPECS, start=1):
        if tname not in existing_tags:
            db.add(
                HotelGuestTag(
                    client_id=cid,
                    outlet_id=oid,
                    name=tname,
                    color=color,
                    category=cat,
                    description=desc,
                    display_order=order,
                    is_active=True,
                )
            )
    existing_tiers = {
        t.tier_code for t in (await db.scalars(select(LoyaltyTier).where(LoyaltyTier.outlet_id == oid))).all()
    }
    for order, (tcode, tname, min_sp, min_st, disc, color, perks) in enumerate(LOYALTY_TIER_SPECS, start=1):
        if tcode not in existing_tiers:
            db.add(
                LoyaltyTier(
                    client_id=cid,
                    outlet_id=oid,
                    tier_code=tcode,
                    name=tname,
                    min_spend=min_sp,
                    min_stays=min_st,
                    discount_percent=disc,
                    badge_color=color,
                    perks=perks,
                    display_order=order,
                    is_active=True,
                )
            )
    await db.flush()
    return cats_by_name, rooms, stats


async def seed_guests(db, rng: random.Random, cid: int, oid: int) -> Tuple[List[Guest], int]:
    existing = {g.email: g for g in (await db.scalars(select(Guest).where(Guest.outlet_id == oid))).all() if g.email}
    guest_specs = build_500_guest_specs(rng)
    guests: List[Guest] = []
    new_guests: List[Guest] = []
    for idx, (full_name, gender) in enumerate(guest_specs, start=1):
        first_name, last_name = full_name.split(" ", 1)
        email = f"{full_name.lower().replace(' ', '.')}.{idx}.{oid}@guest.demo"
        g = existing.get(email)
        if not g:
            phone = f"+919823{100000 + idx:06d}"
            vip = "VIP" if idx % 10 == 0 else ("GOLD" if idx % 6 == 0 else ("SILVER" if idx % 4 == 0 else "STANDARD"))
            tags = (
                ["VIP"]
                if idx % 10 == 0
                else (["Corporate"] if idx % 6 == 0 else (["Returning Guest"] if idx % 4 == 0 else []))
            )
            g = Guest(
                client_id=cid,
                outlet_id=oid,
                first_name=first_name,
                last_name=last_name,
                phone=phone,
                email=email,
                gender="MALE" if gender == "M" else "FEMALE",
                nationality="Indian",
                vip_status=vip,
                tags=tags,
                notes=[],
            )
            new_guests.append(g)
        guests.append(g)
    if new_guests:
        db.add_all(new_guests)
        await db.flush()
    return guests, len(new_guests)


async def seed_reservations_and_folios(
    db,
    rng: random.Random,
    cid: int,
    oid: int,
    actor: User,
    cats_by_name: Dict[str, RoomCategory],
    rooms: List[Room],
    guests: List[Guest],
    today: date,
) -> Tuple[List[Reservation], Counter]:
    stats: Counter = Counter()
    # Normalize any legacy enum values in existing rows
    await db.execute(
        update(Reservation)
        .where(Reservation.outlet_id == oid, Reservation.booking_source == "OTA")
        .values(booking_source="WEBSITE")
    )
    await db.execute(
        update(FolioPayment)
        .where(FolioPayment.outlet_id == oid, FolioPayment.payment_method == "UPI")
        .values(payment_method="UPI_QR")
    )
    await db.execute(
        update(FolioPayment)
        .where(FolioPayment.outlet_id == oid, FolioPayment.payment_method == "CARD")
        .values(payment_method="CREDIT_CARD")
    )

    existing_codes = {
        r for r in (await db.scalars(select(Reservation.reservation_code).where(Reservation.outlet_id == oid))).all()
    }
    cat_by_id = {c.id: c for c in cats_by_name.values()}

    # Track occupied room ranges so we never double-book a room
    booked_ranges: Dict[int, List[Tuple[date, date]]] = {r.id: [] for r in rooms}
    inhouse_reservations: List[Reservation] = []

    def is_free(room_id: int, ci: date, co: date) -> bool:
        return all(co <= ex_ci or ci >= ex_co for ex_ci, ex_co in booked_ranges[room_id])

    def pick_room(ci: date, co: date) -> Optional[Room]:
        shuffled = rooms[:]
        rng.shuffle(shuffled)
        for rm in shuffled:
            if is_free(rm.id, ci, co):
                booked_ranges[rm.id].append((ci, co))
                return rm
        return None

    # Build ~445 reservations across last 2 months (-60d..-1d), in-house (today), and upcoming (+1d..+30d)
    plan: List[Tuple[str, date, date]] = []
    # 320 historical CHECKED_OUT stays (last month + earlier this month)
    for _ in range(320):
        offset = rng.randint(-60, -2)
        nights = rng.randint(1, 3)
        ci = today + timedelta(days=offset)
        co = min(ci + timedelta(days=nights), today)
        if co <= ci:
            co = ci + timedelta(days=1)
        if co > today:
            ci = today - timedelta(days=nights)
            co = today
        plan.append(("CHECKED_OUT", ci, co))

    # 26 currently CHECKED_IN (in-house) stays
    for _ in range(26):
        ci = today - timedelta(days=rng.randint(0, 3))
        co = today + timedelta(days=rng.randint(1, 4))
        plan.append(("CHECKED_IN", ci, co))

    # 65 upcoming RESERVED stays (this month & next 30 days)
    for _ in range(65):
        ci = today + timedelta(days=rng.randint(1, 30))
        co = ci + timedelta(days=rng.randint(1, 4))
        plan.append(("RESERVED", ci, co))

    # 24 CANCELLED & 12 NO_SHOW across last month & this month
    for _ in range(24):
        ci = today + timedelta(days=rng.randint(-55, 15))
        plan.append(("CANCELLED", ci, ci + timedelta(days=rng.randint(1, 3))))
    for _ in range(12):
        ci = today - timedelta(days=rng.randint(2, 50))
        plan.append(("NO_SHOW", ci, ci + timedelta(days=rng.randint(1, 2))))

    inhouse_folios: Dict[int, GuestFolio] = {}
    for seq, (status, ci, co) in enumerate(plan, start=1):
        code = f"{PREFIX}-{seq:04d}"
        if code in existing_codes:
            continue

        rm = pick_room(ci, co) if status not in ("CANCELLED",) else None
        if status in ("CHECKED_IN", "CHECKED_OUT") and rm is None:
            continue

        cat = cat_by_id[rm.category_id] if rm else rng.choice(list(cats_by_name.values()))
        guest = rng.choice(guests)
        source = rng.choice(BOOKING_SOURCES)
        nights = max(1, (co - ci).days)
        rate = cat.base_price
        room_sub, gst_rate, room_tax, room_grand = compute_room_charges(rate, nights)

        note = f"{source} booking"

        paid_amt = Decimal("0.00")
        folio_status = "OPEN"
        if status == "CHECKED_OUT":
            paid_amt = room_grand
            folio_status = "SETTLED"
        elif status == "CHECKED_IN" and rng.random() < 0.5:
            paid_amt = money(room_grand * Decimal("0.50"))

        res = Reservation(
            reservation_code=code,
            client_id=cid,
            outlet_id=oid,
            guest_id=guest.id,
            room_id=rm.id if rm else None,
            category_id=cat.id,
            check_in_date=ci,
            check_out_date=co,
            actual_check_in_time=ist_dt(ci, 13, rng.randint(0, 45))
            if status in ("CHECKED_IN", "CHECKED_OUT")
            else None,
            actual_check_out_time=ist_dt(co, 11, rng.randint(0, 30)) if status == "CHECKED_OUT" else None,
            status=status,
            booking_source=source,
            adults_count=rng.randint(1, min(2, cat.max_adults)),
            children_count=rng.randint(0, min(1, cat.max_children)),
            special_requests=[],
            reservation_notes=note,
            rate_per_night=rate,
            total_room_charges=room_sub,
            tax_amount=room_tax,
            grand_total=room_grand,
            paid_amount=paid_amt,
            registration_token=secrets.token_urlsafe(24) if status == "CHECKED_IN" else None,
            pos_order_token=secrets.token_urlsafe(24) if status == "CHECKED_IN" else None,
            idempotency_key=f"klp40-res-{seq:04d}",
        )
        db.add(res)

        if status == "CHECKED_IN" and rm is not None:
            rm.status = "OCCUPIED"
            inhouse_reservations.append(res)

        if status in ("CHECKED_IN", "CHECKED_OUT", "RESERVED"):
            folio = GuestFolio(
                folio_number=f"FOL-{PREFIX}-{seq:04d}",
                client_id=cid,
                outlet_id=oid,
                reservation=res,
                guest_id=guest.id,
                status=folio_status,
                subtotal=room_sub,
                discount_amount=Decimal("0.00"),
                tax_total=room_tax,
                grand_total=room_grand,
                paid_amount=paid_amt,
                balance_due=max(Decimal("0.00"), room_grand - paid_amt),
                closed_at=res.actual_check_out_time if folio_status == "SETTLED" else None,
                closed_by_user_id=actor.id if folio_status == "SETTLED" else None,
            )
            db.add(folio)
            if status == "CHECKED_IN":
                inhouse_folios[id(res)] = folio

            db.add(
                FolioLineItem(
                    client_id=cid,
                    outlet_id=oid,
                    folio=folio,
                    charge_category="ROOM_CHARGE",
                    description=f"{cat.name} — {nights} Night(s) @ ₹{rate}/night",
                    unit_price=rate,
                    quantity=nights,
                    tax_rate=gst_rate,
                    tax_amount=room_tax,
                    total_amount=room_grand,
                    posted_by_user_id=actor.id,
                    posted_at=ist_dt(min(ci, today), 14, 0),
                )
            )
            if paid_amt > Decimal("0.00"):
                db.add(
                    FolioPayment(
                        client_id=cid,
                        outlet_id=oid,
                        folio=folio,
                        amount=paid_amt,
                        payment_method=rng.choice(FOLIO_PAYMENT_METHODS),
                        status="SUCCESS",
                        receipt_number=f"RCP-{PREFIX}-{seq:04d}",
                        idempotency_key=f"klp40-pay-{seq:04d}",
                        received_by_user_id=actor.id,
                        payment_date=ist_dt(min(co, today), 11, 15),
                    )
                )

        stats[f"res_{status.lower()}"] += 1

    await db.flush()

    # Seed housekeeping tasks on a few available rooms using valid RoomStatusEnum ('CLEANING')
    for rm in rooms[:6]:
        if rm.status == "AVAILABLE" and rng.random() < 0.5:
            rm.status = "CLEANING"
            db.add(
                HousekeepingTask(
                    client_id=cid,
                    outlet_id=oid,
                    room_id=rm.id,
                    task_type="DEPARTURE_CLEAN",
                    status="PENDING",
                    priority="HIGH",
                    notes="Seeded post-checkout turnover clean",
                )
            )
            stats["hk_tasks_created"] += 1

    await db.flush()
    return inhouse_reservations, stats


async def seed_pos_data(
    db,
    rng: random.Random,
    cid: int,
    oid: int,
    actor: User,
    inhouse_reservations: List[Reservation],
    guests: List[Guest],
    rooms: List[Room],
    today: date,
) -> Counter:
    stats: Counter = Counter()

    # 1. POS Menu Categories & Items
    # Repair any invalid Room.status from prior runs ('DIRTY' -> 'CLEANING')
    await db.execute(update(Room).where(Room.outlet_id == oid, Room.status == "DIRTY").values(status="CLEANING"))

    existing_cats = {
        c.name: c for c in (await db.scalars(select(PosMenuCategory).where(PosMenuCategory.outlet_id == oid))).all()
    }
    existing_items = {
        i.name: i for i in (await db.scalars(select(PosMenuItem).where(PosMenuItem.outlet_id == oid))).all()
    }
    menu_items: List[PosMenuItem] = []

    for c_order, (cname, icon, items_spec) in enumerate(MENU_SPECS, start=1):
        cat = existing_cats.get(cname)
        if not cat:
            cat = PosMenuCategory(outlet_id=oid, name=cname, icon=icon, display_order=c_order, is_active=True)
            db.add(cat)
            await db.flush()
            stats["pos_categories_created"] += 1
        for i_order, (iname, desc, price, itype, station, prep, img_url) in enumerate(items_spec, start=1):
            item = existing_items.get(iname)
            if not item:
                item = PosMenuItem(
                    outlet_id=oid,
                    category_id=cat.id,
                    name=iname,
                    description=desc,
                    price=price,
                    tax_rate=Decimal("5.00"),
                    item_type=itype,
                    station=station,
                    prep_time_minutes=prep,
                    is_available=True,
                    image_url=img_url,
                    display_order=i_order,
                    is_active=True,
                )
                db.add(item)
                stats["pos_items_created"] += 1
            elif not item.image_url or (item.image_url != img_url and "themealdb.com" in item.image_url):
                item.image_url = img_url
                stats["pos_items_images_updated"] += 1
            menu_items.append(item)
    await db.flush()

    # 2. POS Floor & 12 Tables
    pos_floor = await db.scalar(select(PosFloor).where(PosFloor.outlet_id == oid, PosFloor.name == "Main Dining Hall"))
    if not pos_floor:
        pos_floor = PosFloor(
            outlet_id=oid,
            name="Main Dining Hall",
            description="Ground floor multi-cuisine dining & coffee lounge",
            display_order=1,
            is_active=True,
        )
        db.add(pos_floor)
        await db.flush()
        stats["pos_floors_created"] += 1

    existing_tables = {
        t.table_number: t for t in (await db.scalars(select(PosTable).where(PosTable.outlet_id == oid))).all()
    }
    pos_tables: List[PosTable] = []
    for idx in range(1, 13):
        tnum = f"T-{idx:02d}"
        tbl = existing_tables.get(tnum)
        if not tbl:
            tbl = PosTable(
                outlet_id=oid,
                floor_id=pos_floor.id,
                table_number=tnum,
                capacity=4 if idx <= 8 else (2 if idx <= 10 else 6),
                status="VACANT",
                display_order=idx,
                is_active=True,
            )
            db.add(tbl)
            stats["pos_tables_created"] += 1
        pos_tables.append(tbl)
    await db.flush()

    # 3. POS Orders & KOTs (55 historical across last 45 days + 6 live today)
    existing_orders = {
        o for o in (await db.scalars(select(PosOrder.order_number).where(PosOrder.outlet_id == oid))).all()
    }
    room_by_id = {r.id: r for r in rooms}
    guest_by_id = {g.id: g for g in guests}

    # 290 historical settled orders across last 60 days (batched ORM objects)
    active_tables_to_link: List[Tuple[PosTable, PosOrder, datetime, Decimal]] = []

    def add_pos_order_batched(
        seq: int,
        order_dt: datetime,
        channel: str,
        order_status: str,
        kot_status: str,
        is_paid: bool,
        res: Optional[Reservation] = None,
        table: Optional[PosTable] = None,
        guest_received: bool = False,
        folio_map: Optional[Dict[int, int]] = None,
    ) -> None:
        ord_num = f"ORD-{PREFIX}-{seq:04d}"
        if ord_num in existing_orders:
            return
        picked = rng.sample(menu_items, k=rng.randint(2, 4))
        sub = Decimal("0.00")
        tax_tot = Decimal("0.00")
        item_rows = []
        for mi in picked:
            qty = rng.randint(1, 3)
            line_sub = money(mi.price * qty)
            line_tax = money(line_sub * (mi.tax_rate / Decimal("100")))
            sub += line_sub
            tax_tot += line_tax
            item_rows.append((mi, qty, line_sub + line_tax, line_tax))
        grand = money(sub + tax_tot)

        g_obj = guest_by_id[res.guest_id] if res else rng.choice(guests)
        g_name = f"{g_obj.first_name} {g_obj.last_name}"
        rm_num = room_by_id[res.room_id].room_number if (res and res.room_id in room_by_id) else None

        pay_method = None
        folio_id = None
        if is_paid:
            pay_method = "ROOM_CHARGE" if (res and rng.random() < 0.7) else rng.choice(POS_PAYMENT_METHODS)
            if pay_method == "ROOM_CHARGE" and res and folio_map:
                folio_id = folio_map.get(res.id)

        ord_obj = PosOrder(
            outlet_id=oid,
            order_number=ord_num,
            channel=channel,
            status=order_status,
            table_id=table.id if table else None,
            table_number=table.table_number if table else None,
            reservation_id=res.id if res else None,
            room_number=rm_num,
            guest_name=g_name,
            seated_guests=rng.randint(2, 4) if table else None,
            server_user_id=actor.id,
            server_name=actor.name,
            subtotal=sub,
            tax_amount=tax_tot,
            discount_amount=Decimal("0.00"),
            grand_total=grand,
            payment_status="PAID" if is_paid else "UNPAID",
            payment_method=pay_method,
            folio_id=folio_id,
            settled_at=order_dt + timedelta(minutes=35) if is_paid else None,
            guest_received_at=order_dt + timedelta(minutes=30) if guest_received else None,
            created_at=order_dt,
            updated_at=order_dt,
        )
        db.add(ord_obj)

        kot_num = f"KOT-{PREFIX}-{seq:04d}"
        kot = PosKotTicket(
            outlet_id=oid,
            kot_number=kot_num,
            order=ord_obj,
            order_number=ord_num,
            order_channel=channel,
            station="KITCHEN",
            status=kot_status,
            table_number=table.table_number if table else None,
            room_number=rm_num,
            guest_name=g_name,
            dispatched_at=order_dt + timedelta(minutes=18) if kot_status in ("ON_THE_WAY", "SERVED") else None,
            created_at=order_dt,
        )
        db.add(kot)

        for mi, qty, line_tot, line_tax in item_rows:
            db.add(
                PosOrderItem(
                    order=ord_obj,
                    kot=kot,
                    menu_item_id=mi.id,
                    item_name=mi.name,
                    quantity=qty,
                    unit_price=mi.price,
                    tax_rate=mi.tax_rate,
                    tax_amount=line_tax,
                    total_amount=line_tot,
                    item_type=mi.item_type,
                    station=mi.station,
                    status="SERVED" if kot_status == "SERVED" else "PREPARING",
                    kot_number=kot_num,
                )
            )

        if is_paid and pay_method:
            db.add(
                PosPayment(
                    outlet_id=oid,
                    order=ord_obj,
                    payment_method=pay_method,
                    amount=grand,
                    received_by_user_id=actor.id,
                    paid_at=order_dt + timedelta(minutes=35),
                )
            )
            if folio_id:
                db.add(
                    FolioLineItem(
                        client_id=cid,
                        outlet_id=oid,
                        folio_id=folio_id,
                        charge_category="FOOD_BEVERAGE",
                        description=f"POS Order {ord_num} ({channel})",
                        unit_price=sub,
                        quantity=1,
                        tax_rate=Decimal("5.00"),
                        tax_amount=tax_tot,
                        total_amount=grand,
                        posted_by_user_id=actor.id,
                        posted_at=order_dt + timedelta(minutes=35),
                    )
                )

        if table and not is_paid:
            active_tables_to_link.append((table, ord_obj, order_dt, grand))

        stats["pos_orders_created"] += 1

    folio_map: Dict[int, int] = {}
    if inhouse_reservations:
        res_ids = [r.id for r in inhouse_reservations]
        for fl in (await db.scalars(select(GuestFolio).where(GuestFolio.reservation_id.in_(res_ids)))).all():
            folio_map[fl.reservation_id] = fl.id

    for seq in range(1, 291):
        d = today - timedelta(days=rng.randint(1, 60))
        dt = ist_dt(d, rng.choice([8, 9, 13, 14, 17, 20, 21, 22]), rng.randint(0, 55))
        ch = rng.choice(["DINE_IN", "DINE_IN", "ROOM_SERVICE", "GUEST_QR", "TAKEAWAY"])
        res = (
            rng.choice(inhouse_reservations) if (ch in ("ROOM_SERVICE", "GUEST_QR") and inhouse_reservations) else None
        )
        tbl = rng.choice(pos_tables) if ch == "DINE_IN" else None
        add_pos_order_batched(
            seq, dt, ch, "SERVED", "SERVED", True, res=res, table=tbl, guest_received=True, folio_map=folio_map
        )

    now_ist = datetime.now(IST)
    if inhouse_reservations:
        add_pos_order_batched(
            291,
            (now_ist - timedelta(minutes=4)).astimezone(timezone.utc),
            "GUEST_QR",
            "NEW",
            "NEW",
            False,
            res=inhouse_reservations[0],
        )
        add_pos_order_batched(
            292,
            (now_ist - timedelta(minutes=12)).astimezone(timezone.utc),
            "ROOM_SERVICE",
            "ON_THE_WAY",
            "ON_THE_WAY",
            False,
            res=inhouse_reservations[-1],
        )
    add_pos_order_batched(
        293,
        (now_ist - timedelta(minutes=22)).astimezone(timezone.utc),
        "DINE_IN",
        "PREPARING",
        "PREPARING",
        False,
        table=pos_tables[1],
    )
    add_pos_order_batched(
        294,
        (now_ist - timedelta(minutes=30)).astimezone(timezone.utc),
        "DINE_IN",
        "READY",
        "READY",
        False,
        table=pos_tables[4],
    )
    add_pos_order_batched(
        295,
        (now_ist - timedelta(hours=3)).astimezone(timezone.utc),
        "DINE_IN",
        "SERVED",
        "SERVED",
        True,
        table=pos_tables[0],
        guest_received=True,
    )
    add_pos_order_batched(
        296,
        (now_ist - timedelta(hours=2)).astimezone(timezone.utc),
        "TAKEAWAY",
        "SERVED",
        "SERVED",
        True,
        guest_received=True,
    )

    await db.flush()
    for tbl, ord_obj, order_dt, grand in active_tables_to_link:
        tbl.status = "OCCUPIED"
        tbl.current_order_id = ord_obj.id
        tbl.current_order_number = ord_obj.order_number
        tbl.seated_guests = ord_obj.seated_guests
        tbl.time_seated = order_dt
        tbl.active_total = grand

    await db.flush()
    return stats


async def run_seed(outlet_id: int, dry_run: bool) -> None:
    rng = random.Random(RNG_SEED)
    today = ist_today()

    async with AsyncSessionLocal() as db:
        try:
            outlet = await db.get(Outlet, outlet_id)
            if not outlet:
                raise ValueError(f"Outlet id={outlet_id} not found.")
            actor = await db.scalar(
                select(User).where(User.client_id == outlet.client_id, User.is_active.is_(True)).order_by(User.id)
            )
            if not actor:
                raise ValueError(f"No active user found for client_id={outlet.client_id}.")

            cats_by_name, rooms, room_stats = await seed_rooms_and_infra(db, outlet.client_id, outlet.id)
            guests, guests_created = await seed_guests(db, rng, outlet.client_id, outlet.id)
            room_stats["guests_created"] = guests_created
            inhouse_res, res_stats = await seed_reservations_and_folios(
                db, rng, outlet.client_id, outlet.id, actor, cats_by_name, rooms, guests, today
            )
            pos_stats = await seed_pos_data(
                db, rng, outlet.client_id, outlet.id, actor, inhouse_res, guests, rooms, today
            )

            if dry_run:
                await db.rollback()
                print(f"[DRY RUN] Rolled back for Outlet '{outlet.name}' (id={outlet.id}).")
            else:
                await db.commit()
                print(f"[SUCCESS] Seeded Outlet '{outlet.name}' (id={outlet.id}, client_id={outlet.client_id}).")

            combined = room_stats + res_stats + pos_stats
            for k, v in sorted(combined.items()):
                print(f"  {k}: {v}")
        except Exception:
            await db.rollback()
            raise


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed Kolhapur 1-building, 2-floor, 40-room dataset + bookings + POS.")
    parser.add_argument("--outlet-id", type=int, required=True, help="Target outlet ID (e.g. 1).")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without committing.")
    args = parser.parse_args()

    async def _runner() -> None:
        try:
            await run_seed(args.outlet_id, args.dry_run)
        finally:
            await engine.dispose()

    asyncio.run(_runner())


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)

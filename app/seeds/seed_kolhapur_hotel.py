"""Idempotent Realistic Demo Seeder for Kolhapur Hotel (Tag: Kolhapur).

Usage (from deskfloow-backend/):
    python -m app.seeds.seed_kolhapur_hotel --dry-run
    python -m app.seeds.seed_kolhapur_hotel
    python -m app.seeds.seed_kolhapur_hotel --outlet-id 2 --dry-run
    python -m app.seeds.seed_kolhapur_hotel --outlet-id 2
    python -m app.seeds.seed_kolhapur_hotel --outlet-id 2 --validate
    python -m app.seeds.seed_kolhapur_hotel --cleanup

Design & Safety Guarantees:
- Default mode targets ONLY the dedicated demo tenant (`Client.name == "Kolhapur Grand Hotel [Kolhapur]"`).
- `--outlet-id <N>` mode safely seeds into an existing outlet (e.g. `Taj - Kolhapur`, `outlet_id=2`)
  while 100% preserving its existing client, outlet, users, buildings, floors, rooms, guests, and reservations.
- NEVER modifies, truncates, or deletes any unrelated hotel/client/outlet data.
- 100% idempotent: deterministic keys/codes allow safe re-runs with zero duplicate records.
- Uses DeskFloow's production GST calculation (`compute_room_charges`), valid enums, and strictly 1 room per booking.
- Manual payments ONLY (no payment gateway or simulated online transactions).
- Rolling dynamic dates anchored to `Asia/Kolkata` business date: [today - 90d .. today + 180d].
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import random
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

# Ensure Windows env DEBUG=WARN doesn't break pydantic boolean parsing when invoked directly
if os.environ.get("DEBUG", "").lower() not in ("", "true", "false", "1", "0"):
    os.environ.pop("DEBUG", None)

from app.core.security import encrypt_phone, hash_password, hash_phone_blind
from app.db.session import AsyncSessionLocal, engine
from app.models.audit_log import OperationalAuditLog
from app.models.building import Building
from app.models.client import Client
from app.models.floor import Floor
from app.models.folio import FolioLineItem, FolioPayment, GuestFolio
from app.models.guest import Guest
from app.models.hotel_config import HotelGuestTag, HotelSpecialRequest
from app.models.housekeeping import HousekeepingTask, MaintenanceTicket
from app.models.loyalty import LoyaltyTier
from app.models.mapping import UserClientOutletMapping
from app.models.outlet import Outlet
from app.models.reservation import Reservation
from app.models.room import Room
from app.models.room_category import RoomCategory
from app.models.user import User
from app.models.utility import Utility
from app.services.operations.common import compute_room_charges, money

# ---------------------------------------------------------------------------
# Stable Demo Hotel Identity (Tag: Kolhapur)
# ---------------------------------------------------------------------------
HOTEL_TAG = "Kolhapur"
CLIENT_NAME = "Kolhapur Grand Hotel [Kolhapur]"
OUTLET_NAME = "Kolhapur Grand Hotel"
OUTLET_CITY = "Kolhapur"
OUTLET_PHONE = "+912312650100"
DEMO_PASSWORD = "Kolhapur@123"
SEED_PREFIX = "KLP"
IST = ZoneInfo("Asia/Kolkata")
RNG_SEED = 20261206  # Deterministic realistic dataset


def ist_today() -> date:
    return datetime.now(IST).date()


def ist_dt(d: date, hour: int = 12, minute: int = 0) -> datetime:
    base = datetime.combine(d, time(0, 0), tzinfo=IST) + timedelta(hours=hour, minutes=minute)
    return base.astimezone(timezone.utc)


def stable_code(prefix: str, seq: int) -> str:
    digest = hashlib.sha256(f"{HOTEL_TAG}:{prefix}:{seq}".encode()).hexdigest()[:4].upper()
    return f"{prefix}-{seq:04d}{digest[:2]}"


# ---------------------------------------------------------------------------
# Static Hotel Blueprint Definitions
# ---------------------------------------------------------------------------
STAFF_SPECS = [
    # Management (can_login=True)
    ("Prataprao Deshmukh", "owner@kolhapurgrand.demo", "+919400100001", "OWNER", True, "Hotel Owner"),
    ("Snehal Kulkarni", "manager@kolhapurgrand.demo", "+919400100002", "MANAGER", True, "Front Office Manager"),
    ("Meenakshi Jadhav", "hk.manager@kolhapurgrand.demo", "+919400100003", "MANAGER", True, "Housekeeping Manager"),
    # Housekeeping Supervisors (STAFF, can_login=False)
    ("Suresh Chavan", "suresh.sup@kolhapurgrand.demo", "+919400100004", "STAFF", False, "Housekeeping Supervisor"),
    ("Vandana Shinde", "vandana.sup@kolhapurgrand.demo", "+919400100005", "STAFF", False, "Housekeeping Supervisor"),
    # Room Attendants / Cleaners
    ("Ramesh Kamble", "ramesh.hk@kolhapurgrand.demo", "+919400100006", "STAFF", False, "Room Attendant"),
    ("Kavita Pawar", "kavita.hk@kolhapurgrand.demo", "+919400100007", "STAFF", False, "Room Attendant"),
    ("Santosh More", "santosh.hk@kolhapurgrand.demo", "+919400100008", "STAFF", False, "Room Attendant"),
    ("Sunita Salunkhe", "sunita.hk@kolhapurgrand.demo", "+919400100009", "STAFF", False, "Cleaning Staff"),
    ("Mahesh Sawant", "mahesh.hk@kolhapurgrand.demo", "+919400100010", "STAFF", False, "Cleaning Staff"),
    ("Deepa Bhosale", "deepa.hk@kolhapurgrand.demo", "+919400100011", "STAFF", False, "Inspector"),
    # Maintenance Technicians
    ("Nitin Gaikwad", "nitin.maint@kolhapurgrand.demo", "+919400100012", "STAFF", False, "HVAC & Electrical Tech"),
    ("Prashant Desai", "prashant.maint@kolhapurgrand.demo", "+919400100013", "STAFF", False, "Plumbing Technician"),
    ("Amol Mane", "amol.maint@kolhapurgrand.demo", "+919400100014", "STAFF", False, "General Maintenance"),
]

# 3 Buildings x 2 Wings = 6 Building/Wing entries, 20 Floors, 92 Rooms
BUILDING_SPECS = [
    {
        "name": "Main Building — East Wing",
        "code": "MB-E",
        "building_type": "HOTEL_TOWER",
        "order": 1,
        "floors": [
            (0, "Ground Floor (East)", [101, 102, 103, 104, 105]),
            (1, "First Floor (East)", [106, 107, 108, 109, 110]),
            (2, "Second Floor (East)", [111, 112, 113, 114, 115]),
        ],
    },
    {
        "name": "Main Building — West Wing",
        "code": "MB-W",
        "building_type": "WING",
        "order": 2,
        "floors": [
            (0, "Ground Floor (West)", [116, 117, 118, 119, 120]),
            (1, "First Floor (West)", [121, 122, 123, 124, 125]),
            (2, "Second Floor (West)", [126, 127, 128, 129, 130]),
        ],
    },
    {
        "name": "Garden Wing Building — Garden Wing",
        "code": "GW-G",
        "building_type": "VILLAS",
        "order": 3,
        "floors": [
            (0, "Ground Floor (Garden)", [201, 202, 203, 204, 205]),
            (1, "First Floor (Garden)", [206, 207, 208, 209, 210]),
            (2, "Second Floor (Garden)", [211, 212, 213, 214, 215]),
        ],
    },
    {
        "name": "Garden Wing Building — Pool Wing",
        "code": "GW-P",
        "building_type": "WING",
        "order": 4,
        "floors": [
            (0, "Ground Floor (Pool)", [216, 217, 218, 219, 220]),
            (1, "First Floor (Pool)", [221, 222, 223, 224, 225]),
            (2, "Second Floor (Pool)", [226, 227, 228, 229, 230]),
        ],
    },
    {
        "name": "Executive Tower — North Wing",
        "code": "ET-N",
        "building_type": "HOTEL_TOWER",
        "order": 5,
        "floors": [
            (1, "First Floor (North)", [301, 302, 303, 304]),
            (2, "Second Floor (North)", [305, 306, 307, 308]),
            (3, "Third Floor (North)", [309, 310, 311, 312]),
            (4, "Fourth Floor (North)", [313, 314, 315, 316]),
        ],
    },
    {
        "name": "Executive Tower — South Wing",
        "code": "ET-S",
        "building_type": "HOTEL_TOWER",
        "order": 6,
        "floors": [
            (1, "First Floor (South)", [317, 318, 319, 320]),
            (2, "Second Floor (South)", [321, 322, 323, 324]),
            (3, "Third Floor (South)", [325, 326, 327, 328]),
            (4, "Fourth Floor (South)", [329, 330, 331, 332]),
        ],
    },
]

CATEGORY_SPECS = [
    ("Standard Single", "STD-S", Decimal("1500.00"), 1, 0, "Wi-Fi, Air Conditioning, LED TV, Work Desk, Room Service"),
    (
        "Standard Double",
        "STD-D",
        Decimal("2000.00"),
        2,
        1,
        "Wi-Fi, Air Conditioning, Smart TV, Tea/Coffee Maker, Room Service",
    ),
    (
        "Deluxe Room",
        "DLX",
        Decimal("2800.00"),
        2,
        1,
        "Wi-Fi, Air Conditioning, Smart TV, Breakfast Included, Mini Fridge, Room Service",
    ),
    (
        "Super Deluxe Room",
        "SDLX",
        Decimal("3500.00"),
        2,
        2,
        "Wi-Fi, Air Conditioning, Smart TV, Breakfast, Balcony, Bathtub, Laundry Service",
    ),
    (
        "Premium Room",
        "PRM",
        Decimal("4200.00"),
        3,
        1,
        "Wi-Fi, AC, 50-inch Smart TV, Breakfast, Pool Access, Gym Access, Espresso Machine",
    ),
    (
        "Executive Room",
        "EXEC",
        Decimal("5000.00"),
        3,
        1,
        "High-Speed Wi-Fi, AC, Smart TV, Executive Lounge, Breakfast, Express Laundry, Work Station",
    ),
    (
        "Family Room",
        "FAM",
        Decimal("5500.00"),
        4,
        2,
        "Wi-Fi, Dual AC, 2 Queen Beds, Breakfast, Kids Welcome Kit, Balcony, Parking",
    ),
    (
        "Junior Suite",
        "JSTE",
        Decimal("7000.00"),
        3,
        2,
        "Wi-Fi, AC, Living Area, Breakfast, Pool & Gym Access, Minibar, Rain Shower",
    ),
    (
        "Presidential Suite",
        "PSTE",
        Decimal("12000.00"),
        4,
        2,
        "Wi-Fi, AC, Master Living & Dining, Private Jacuzzi, Butler Service, Airport Transfer, All-Day Lounge",
    ),
]

UTILITY_SPECS = [
    (
        "Panchganga Infinity Pool",
        "POOL",
        "OPEN",
        "Garden Wing Building — Pool Wing",
        0,
        45,
        "06:00 AM - 09:30 PM",
        False,
        None,
        "Towel Service, Poolside Cafe, Lifeguard",
    ),
    (
        "Sahyadri Wellness Spa & Gym",
        "GYM",
        "OPEN",
        "Garden Wing Building — Garden Wing",
        0,
        25,
        "05:30 AM - 10:00 PM",
        False,
        None,
        "Cardio Zone, Steam Room, Ayurvedic Massage",
    ),
    (
        "Chhatrapati Maharaja Banquet Hall",
        "BANQUET",
        "OPEN",
        "Main Building — East Wing",
        0,
        350,
        "08:00 AM - 11:30 PM",
        True,
        Decimal("45000.00"),
        "Stage Lighting, Audio System, Catering Kitchen, Valet",
    ),
    (
        "Kolhapur Executive Conference Suite",
        "CONFERENCE",
        "OPEN",
        "Executive Tower — North Wing",
        1,
        60,
        "07:00 AM - 09:00 PM",
        True,
        Decimal("18000.00"),
        "4K Projector, High-Speed Fiber, Video Conferencing, Tea Bar",
    ),
    (
        "Rankala Sky Lounge",
        "LOUNGE",
        "CLEANING",
        "Executive Tower — South Wing",
        4,
        80,
        "05:00 PM - 11:30 PM",
        False,
        None,
        "Panoramic City View, Live Music, Mocktail Bar",
    ),
    (
        "Basement Valet Parking",
        "PARKING",
        "OPEN",
        "Main Building — West Wing",
        0,
        120,
        "24 Hours",
        False,
        None,
        "EV Charging, CCTV Security, 24x7 Valet",
    ),
]

SPECIAL_REQUEST_SPECS = [
    ("EXTRA_BED", "Extra Bed", "ROOM", True, Decimal("800.00"), "BedDouble", 1),
    ("BABY_COT", "Baby Cot", "ROOM", False, Decimal("0.00"), "Baby", 2),
    ("AIRPORT_PICKUP", "Kolhapur Airport Pickup", "AMENITY", True, Decimal("1200.00"), "Car", 3),
    ("EARLY_CHECKIN", "Early Check-In Request", "TIMING", False, Decimal("0.00"), "Clock", 4),
    ("LATE_CHECKOUT", "Late Checkout (upto 3 PM)", "TIMING", True, Decimal("500.00"), "Clock", 5),
    ("EXTRA_TOWELS", "Extra Towels & Pillows", "ROOM", False, Decimal("0.00"), "Sparkles", 6),
    ("ROOM_DECOR", "Anniversary / Birthday Decor", "SPECIAL", True, Decimal("2500.00"), "PartyPopper", 7),
    ("DIETARY_VEG", "Pure Veg / Jain Breakfast", "DINING", False, Decimal("0.00"), "Utensils", 8),
]

GUEST_TAG_SPECS = [
    ("VIP", "amber", "PROFILE", "High-priority VIP guest"),
    ("Corporate", "blue", "BILLING", "Corporate GST billing account"),
    ("Returning Guest", "emerald", "PROFILE", "Frequent visitor to Kolhapur Grand"),
    ("High Floor", "primary", "PREFERENCE", "Prefers upper floors"),
    ("Non-Smoking", "slate", "PREFERENCE", "Strictly non-smoking room"),
    ("Quiet Room", "primary", "PREFERENCE", "Away from elevator / lobby"),
    ("Near Elevator", "slate", "PREFERENCE", "Easy elevator access requested"),
    ("Watchlist", "rose", "PROFILE", "Requires front-office manager review"),
]

LOYALTY_TIER_SPECS = [
    (
        "BRONZE",
        "Bronze Member",
        Decimal("0.00"),
        0,
        Decimal("0.00"),
        "slate",
        ["Complimentary Wi-Fi", "Welcome Drink"],
        1,
    ),
    (
        "SILVER",
        "Silver Member",
        Decimal("15000.00"),
        2,
        Decimal("5.00"),
        "blue",
        ["5% Room Discount", "Late Checkout (1 PM)", "Priority Check-In"],
        2,
    ),
    (
        "GOLD",
        "Gold Member",
        Decimal("40000.00"),
        5,
        Decimal("10.00"),
        "amber",
        ["10% Room Discount", "Complimentary Breakfast", "Free Room Upgrade (Subject to Availability)"],
        3,
    ),
    (
        "PLATINUM",
        "Platinum Elite",
        Decimal("85000.00"),
        10,
        Decimal("15.00"),
        "primary",
        ["15% Room Discount", "Airport Transfer", "Executive Lounge Access", "Guaranteed Early Check-In"],
        4,
    ),
]

FIRST_NAMES_M = [
    "Aarav",
    "Vivaan",
    "Aditya",
    "Rohan",
    "Siddharth",
    "Pranav",
    "Nikhil",
    "Omkar",
    "Kunal",
    "Sagar",
    "Rajesh",
    "Vikram",
    "Amit",
    "Sandeep",
    "Deepak",
    "Harsh",
    "Yash",
    "Tejas",
    "Akshay",
    "Mandar",
    "Girish",
    "Chetan",
    "Abhishek",
    "Mayur",
    "Tushar",
    "Swapnil",
    "Shubham",
    "Aniket",
    "Varun",
    "Karan",
    "Arjun",
    "Dev",
    "Rishi",
    "Manish",
    "Pankaj",
    "Milind",
    "Sameer",
    "Ashish",
    "Hemant",
    "Gaurav",
]
FIRST_NAMES_F = [
    "Priya",
    "Ananya",
    "Neha",
    "Pooja",
    "Sneha",
    "Aditi",
    "Rutuja",
    "Sayali",
    "Pallavi",
    "Shruti",
    "Meera",
    "Kavya",
    "Divya",
    "Swati",
    "Komal",
    "Gauri",
    "Madhuri",
    "Sonali",
    "Prajakta",
    "Tejal",
    "Aishwarya",
    "Nandini",
    "Roshni",
    "Smita",
    "Archana",
    "Vaishali",
    "Rupali",
    "Shweta",
    "Bhakti",
    "Tanvi",
    "Elena",
    "Sophia",
    "Clara",
    "Hannah",
    "Maya",
    "Zara",
    "Diya",
    "Isha",
    "Rhea",
    "Nisha",
]
LAST_NAMES = [
    "Patil",
    "Kulkarni",
    "Deshmukh",
    "Joshi",
    "Jadhav",
    "Desai",
    "Shinde",
    "Pawar",
    "Chavan",
    "More",
    "Kamble",
    "Sawant",
    "Bhosale",
    "Salunkhe",
    "Gaikwad",
    "Mane",
    "Gokhale",
    "Apte",
    "Bhat",
    "Mehta",
    "Shah",
    "Sharma",
    "Verma",
    "Nair",
    "Iyer",
    "Reddy",
    "Rao",
    "Gupta",
    "Agarwal",
    "Kapoor",
    "Malhotra",
    "Khanna",
    "Bansal",
    "Chopra",
    "Sinha",
    "Das",
    "Bose",
    "Menon",
    "Pillai",
    "Kamat",
]
CITY_STATE_PAIRS = [
    ("Pune", "Maharashtra", "411001"),
    ("Mumbai", "Maharashtra", "400001"),
    ("Kolhapur", "Maharashtra", "416001"),
    ("Sangli", "Maharashtra", "416416"),
    ("Satara", "Maharashtra", "415001"),
    ("Nashik", "Maharashtra", "422001"),
    ("Nagpur", "Maharashtra", "440001"),
    ("Belagavi", "Karnataka", "590001"),
    ("Bengaluru", "Karnataka", "560001"),
    ("Panaji", "Goa", "403001"),
    ("Hyderabad", "Telangana", "500001"),
    ("Ahmedabad", "Gujarat", "380001"),
    ("Surat", "Gujarat", "395001"),
    ("New Delhi", "Delhi", "110001"),
    ("Chennai", "Tamil Nadu", "600001"),
]
INTL_ORIGINS = [
    ("London", "England", "SW1A", "United Kingdom", "British"),
    ("Munich", "Bavaria", "80331", "Germany", "German"),
    ("Singapore", "Central", "018956", "Singapore", "Singaporean"),
    ("Dubai", "Dubai", "00000", "UAE", "Emirati"),
    ("San Jose", "California", "95113", "USA", "American"),
    ("Tokyo", "Kanto", "100-0001", "Japan", "Japanese"),
    ("Sydney", "NSW", "2000", "Australia", "Australian"),
    ("Paris", "Ile-de-France", "75001", "France", "French"),
]
COMPANIES = [
    ("Sahyadri Precision Castings Pvt Ltd", "27DEMO01001A1Z5"),
    ("Panchganga Agro Foods Ltd", "27DEMO02002B1Z6"),
    ("Deccan Auto Components", "27DEMO03003C1Z7"),
    ("Western Ghat Logistics", "27DEMO04004D1Z8"),
    ("Kolhapur Textile Exports", "27DEMO05005E1Z9"),
    ("Apex IT Consulting Pune", "27DEMO06006F1Z1"),
    ("Konkan Pharma Solutions", "27DEMO07007G1Z2"),
    ("Bharat Infra Developers", "27DEMO08008H1Z3"),
]

PREFERENCES_POOL = [
    "High floor, extra pillows",
    "Quiet room away from elevator, non-smoking",
    "Early morning tea at 6:30 AM, firm mattress",
    "Pure vegetarian breakfast, extra bath towels",
    "Pool-facing room preferred, late checkout when possible",
    "Work desk near power outlet, high-speed Wi-Fi",
    "Near elevator for senior citizen guest",
    "Feather-free hypoallergenic pillows",
]

MAINTENANCE_ISSUES = [
    ("Air Conditioning", "Split AC cooling low — gas top-up and filter service required"),
    ("Plumbing", "Bathroom mixer tap dripping slowly — cartridge replacement needed"),
    ("Electrical", "Bedside reading lamp switch loose — faceplate replacement"),
    ("Television", "Smart TV HDMI port intermittent — set-top box cable swap"),
    ("Internet", "In-room Wi-Fi access point signal weak — PoE port reset"),
    ("Furniture", "Wardrobe soft-close hinge misaligned — carpentry adjustment"),
    ("Bathroom", "Rain shower pressure uneven — descaling maintenance"),
    ("General Repairs", "Balcony sliding door track stiff — roller lubrication"),
]


def _category_for_room_number(num: int) -> str:
    """Deterministic realistic room-category assignment across all 92 rooms & all 9 categories."""
    # Main Building (101-130): Standard Single (10), Standard Double (12), Deluxe (8)
    if 101 <= num <= 110:
        return "Standard Single"
    if 111 <= num <= 122:
        return "Standard Double"
    if 123 <= num <= 130:
        return "Deluxe Room"
    # Garden Wing Building (201-230): Deluxe (8), Super Deluxe (14), Family (8)
    if 201 <= num <= 208:
        return "Deluxe Room"
    if 209 <= num <= 222:
        return "Super Deluxe Room"
    if 223 <= num <= 230:
        return "Family Room"
    # Executive Tower (301-332): Premium (12), Executive (10), Junior Suite (6), Presidential Suite (4)
    if 301 <= num <= 312:
        return "Premium Room"
    if 313 <= num <= 322:
        return "Executive Room"
    if 323 <= num <= 328:
        return "Junior Suite"
    return "Presidential Suite"


CUSTOM_ROOM_OVERRIDES: Dict[int, Tuple[str, Decimal, str]] = {
    125: ("Heritage Corner Deluxe", Decimal("3100.00"), "Corner Windows, Temple View"),
    130: ("Main Wing Signature Deluxe", Decimal("3200.00"), "Extra Balcony, Espresso Maker"),
    210: ("Garden Gazebo Super Deluxe", Decimal("3850.00"), "Private Garden Sit-Out, Hammock"),
    218: ("Poolside Cabana Super Deluxe", Decimal("4000.00"), "Direct Pool Access, Sun Loungers"),
    225: ("Garden Family Interconnecting", Decimal("5900.00"), "Garden Patio, Kids Play Corner"),
    230: ("Poolside Family Suite", Decimal("6100.00"), "Pool View Balcony, Mini Pantry"),
    305: ("Tower Panorama Premium", Decimal("4600.00"), "Rankala Lake View, Rain Shower"),
    315: ("Executive Corner Studio", Decimal("5400.00"), "Dual Work Desk, Nespresso Bar"),
    325: ("Mahalaxmi View Junior Suite", Decimal("7400.00"), "City Panorama, Walk-In Closet"),
    328: ("Sahyadri Terrace Junior Suite", Decimal("7600.00"), "Private Terrace, Soaking Tub"),
    329: ("Royal Kolhapuri Presidential", Decimal("13500.00"), "Private Jacuzzi, Butler Pantry, Dining for 6"),
    332: ("Grand Penthouse Suite", Decimal("15000.00"), "360 Sky Terrace, Private Bar, Chauffeur Service"),
}


# ---------------------------------------------------------------------------
# Seeder Implementation
# ---------------------------------------------------------------------------
async def find_demo_tenant(session: AsyncSession) -> Tuple[Optional[Client], Optional[Outlet]]:
    client = (await session.execute(select(Client).where(Client.name == CLIENT_NAME))).scalars().first()
    if not client:
        return None, None
    outlet = (
        (await session.execute(select(Outlet).where(Outlet.client_id == client.id, Outlet.city == OUTLET_CITY)))
        .scalars()
        .first()
    )
    return client, outlet


async def cleanup_kolhapur_hotel(session: AsyncSession) -> Dict[str, int]:
    """Deletes ONLY the Kolhapur Grand Hotel [Kolhapur] demo tenant and its scoped rows."""
    client, outlet = await find_demo_tenant(session)
    if not client:
        print("[CLEANUP] Demo hotel 'Kolhapur Grand Hotel [Kolhapur]' not found. Nothing deleted.")
        return {"deleted_clients": 0}

    cid = client.id
    deleted: Dict[str, int] = {}
    # Delete in FK-safe order (reservations/folios have RESTRICT FKs to guests & rooms)
    for model, name in [
        (OperationalAuditLog, "operational_audit_logs"),
        (FolioPayment, "folio_payments"),
        (FolioLineItem, "folio_line_items"),
        (GuestFolio, "guest_folios"),
        (Reservation, "reservations"),
        (HousekeepingTask, "housekeeping_tasks"),
        (MaintenanceTicket, "maintenance_tickets"),
        (Utility, "utilities"),
        (Room, "rooms"),
        (Floor, "floors"),
        (Building, "buildings"),
        (RoomCategory, "room_categories"),
        (Guest, "guests"),
        (HotelSpecialRequest, "hotel_special_requests"),
        (HotelGuestTag, "hotel_guest_tags"),
        (LoyaltyTier, "loyalty_tiers"),
        (UserClientOutletMapping, "user_client_outlet_mapping"),
        (User, "users"),
        (Outlet, "outlets"),
    ]:
        res = await session.execute(delete(model).where(model.client_id == cid))
        deleted[name] = int(res.rowcount or 0)

    res = await session.execute(delete(Client).where(Client.id == cid))
    deleted["clients"] = int(res.rowcount or 0)
    await session.commit()
    print(f"[CLEANUP] Removed ONLY demo tenant '{CLIENT_NAME}' (client_id={cid}): {deleted}")
    return deleted


async def resolve_target_tenant(
    session: AsyncSession, outlet_id: Optional[int] = None
) -> Tuple[Optional[Client], Optional[Outlet]]:
    if outlet_id is not None:
        outlet = (await session.execute(select(Outlet).where(Outlet.id == outlet_id))).scalars().first()
        if not outlet:
            return None, None
        client = (await session.execute(select(Client).where(Client.id == outlet.client_id))).scalars().first()
        return client, outlet
    return await find_demo_tenant(session)


async def cleanup_seeded_outlet_data(session: AsyncSession, outlet_id: int) -> Dict[str, int]:
    """Safely removes ONLY KLP-seeded demo records from an existing outlet, preserving all pre-existing user data."""
    client, outlet = await resolve_target_tenant(session, outlet_id=outlet_id)
    if not client or not outlet:
        print(f"[CLEANUP] Outlet id={outlet_id} not found. Nothing deleted.")
        return {"deleted": 0}

    cid, oid = client.id, outlet.id
    deleted: Dict[str, int] = {}

    seeded_res_ids = list(
        (
            await session.execute(
                select(Reservation.id).where(
                    Reservation.outlet_id == oid,
                    Reservation.idempotency_key.like("klp-res-%"),
                )
            )
        )
        .scalars()
        .all()
    )
    seeded_folio_ids = list(
        (
            await session.execute(
                select(GuestFolio.id).where(
                    GuestFolio.outlet_id == oid,
                    GuestFolio.reservation_id.in_(seeded_res_ids) if seeded_res_ids else text("false"),
                )
            )
        )
        .scalars()
        .all()
    )
    seeded_bldg_ids = list(
        (
            await session.execute(
                select(Building.id).where(
                    Building.outlet_id == oid,
                    Building.name.in_([b["name"] for b in BUILDING_SPECS]),
                )
            )
        )
        .scalars()
        .all()
    )
    seeded_floor_ids = list(
        (
            await session.execute(
                select(Floor.id).where(
                    Floor.outlet_id == oid,
                    Floor.building_id.in_(seeded_bldg_ids) if seeded_bldg_ids else text("false"),
                )
            )
        )
        .scalars()
        .all()
    )
    seeded_room_ids = list(
        (
            await session.execute(
                select(Room.id).where(
                    Room.outlet_id == oid,
                    Room.floor_id.in_(seeded_floor_ids) if seeded_floor_ids else text("false"),
                )
            )
        )
        .scalars()
        .all()
    )
    seeded_staff_emails = [s[1] for s in STAFF_SPECS]
    seeded_user_ids = list(
        (await session.execute(select(User.id).where(User.client_id == cid, User.email.in_(seeded_staff_emails))))
        .scalars()
        .all()
    )

    if seeded_res_ids:
        r = await session.execute(
            delete(OperationalAuditLog).where(
                OperationalAuditLog.outlet_id == oid,
                OperationalAuditLog.entity_type == "RESERVATION",
                OperationalAuditLog.entity_id.in_(seeded_res_ids),
            )
        )
        deleted["audit_logs_res"] = int(r.rowcount or 0)
    r = await session.execute(
        delete(OperationalAuditLog).where(
            OperationalAuditLog.outlet_id == oid,
            OperationalAuditLog.action == "HOUSEKEEPING_BATCH_ASSIGN",
        )
    )
    deleted["audit_logs_hk"] = int(r.rowcount or 0)

    if seeded_folio_ids:
        r = await session.execute(delete(FolioPayment).where(FolioPayment.folio_id.in_(seeded_folio_ids)))
        deleted["folio_payments"] = int(r.rowcount or 0)
        r = await session.execute(delete(FolioLineItem).where(FolioLineItem.folio_id.in_(seeded_folio_ids)))
        deleted["folio_line_items"] = int(r.rowcount or 0)
        r = await session.execute(delete(GuestFolio).where(GuestFolio.id.in_(seeded_folio_ids)))
        deleted["guest_folios"] = int(r.rowcount or 0)
    if seeded_res_ids:
        r = await session.execute(delete(Reservation).where(Reservation.id.in_(seeded_res_ids)))
        deleted["reservations"] = int(r.rowcount or 0)
    if seeded_room_ids:
        r = await session.execute(delete(HousekeepingTask).where(HousekeepingTask.room_id.in_(seeded_room_ids)))
        deleted["housekeeping_tasks"] = int(r.rowcount or 0)
        r = await session.execute(delete(MaintenanceTicket).where(MaintenanceTicket.room_id.in_(seeded_room_ids)))
        deleted["maintenance_tickets"] = int(r.rowcount or 0)
    r = await session.execute(
        delete(Utility).where(Utility.outlet_id == oid, Utility.name.in_([u[0] for u in UTILITY_SPECS]))
    )
    deleted["utilities"] = int(r.rowcount or 0)
    if seeded_room_ids:
        r = await session.execute(delete(Room).where(Room.id.in_(seeded_room_ids)))
        deleted["rooms"] = int(r.rowcount or 0)
    if seeded_floor_ids:
        r = await session.execute(delete(Floor).where(Floor.id.in_(seeded_floor_ids)))
        deleted["floors"] = int(r.rowcount or 0)
    if seeded_bldg_ids:
        r = await session.execute(delete(Building).where(Building.id.in_(seeded_bldg_ids)))
        deleted["buildings"] = int(r.rowcount or 0)
    r = await session.execute(
        delete(RoomCategory).where(RoomCategory.outlet_id == oid, RoomCategory.name.in_([c[0] for c in CATEGORY_SPECS]))
    )
    deleted["room_categories"] = int(r.rowcount or 0)
    r = await session.execute(
        delete(Guest).where(Guest.client_id == cid, Guest.outlet_id == oid, Guest.phone.like("+91940100%"))
    )
    deleted["guests"] = int(r.rowcount or 0)
    if seeded_user_ids:
        r = await session.execute(
            delete(UserClientOutletMapping).where(UserClientOutletMapping.user_id.in_(seeded_user_ids))
        )
        deleted["mappings"] = int(r.rowcount or 0)
        r = await session.execute(delete(User).where(User.id.in_(seeded_user_ids)))
        deleted["users"] = int(r.rowcount or 0)

    await session.commit()
    print(f"[CLEANUP] Removed ONLY KLP-seeded demo data from outlet '{outlet.name}' (outlet_id={oid}): {deleted}")
    return deleted


async def seed_kolhapur_hotel(dry_run: bool = False, outlet_id: Optional[int] = None) -> Dict[str, Any]:
    today = ist_today()
    range_start = today - timedelta(days=90)
    range_end = today + timedelta(days=180)
    rng = random.Random(RNG_SEED)

    stats: Dict[str, Counter] = defaultdict(Counter)

    async with AsyncSessionLocal() as session:
        if outlet_id is not None:
            existing_client, existing_outlet = await resolve_target_tenant(session, outlet_id=outlet_id)
            if not existing_client or not existing_outlet:
                raise ValueError(f"Target outlet_id={outlet_id} not found in database.")
        else:
            existing_client, existing_outlet = await find_demo_tenant(session)

        if existing_client and existing_outlet:
            existing_klp_res_count = (
                await session.execute(
                    select(func.count(Reservation.id)).where(
                        Reservation.outlet_id == existing_outlet.id,
                        Reservation.idempotency_key.like("klp-res-%"),
                    )
                )
            ).scalar() or 0
            if existing_klp_res_count >= 300:
                print(
                    f"[IDEMPOTENT] Outlet '{existing_outlet.name}' (client_id={existing_client.id}, "
                    f"outlet_id={existing_outlet.id}) is already seeded with {existing_klp_res_count} KLP reservations. "
                    "Skipping duplicate creation (0 new rows created)."
                )
                return {
                    "mode": "dry_run" if dry_run else "idempotent_skip",
                    "client_id": existing_client.id,
                    "outlet_id": existing_outlet.id,
                    "outlet_name": existing_outlet.name,
                    "existing_seeded_reservations": existing_klp_res_count,
                }

        # 1. Client & Outlet
        if existing_client:
            client = existing_client
            stats["clients"]["skipped"] += 1
        else:
            client = Client(name=CLIENT_NAME, is_active=True)
            session.add(client)
            await session.flush()
            stats["clients"]["created"] += 1

        if existing_outlet:
            outlet = existing_outlet
            stats["outlets"]["skipped"] += 1
        else:
            outlet = Outlet(
                client_id=client.id,
                name=OUTLET_NAME,
                city=OUTLET_CITY,
                phone=OUTLET_PHONE,
                is_active=True,
            )
            session.add(outlet)
            await session.flush()
            stats["outlets"]["created"] += 1

        cid, oid = client.id, outlet.id
        hotel_display_name = outlet.name

        # 2. Staff & Users (when targeting an existing outlet, reuse its existing OWNER instead of creating a duplicate OWNER)
        active_staff_specs = [s for s in STAFF_SPECS if s[3] != "OWNER"] if outlet_id is not None else list(STAFF_SPECS)
        existing_users = {
            u.email: u
            for u in (await session.execute(select(User).where(User.email.in_([s[1] for s in active_staff_specs]))))
            .scalars()
            .all()
        }
        users_by_email: Dict[str, User] = {}
        pw_hash = hash_password(DEMO_PASSWORD)
        new_users: List[User] = []
        for full_name, email, phone, role, can_login, _title in active_staff_specs:
            u = existing_users.get(email)
            if u:
                stats["users"]["skipped"] += 1
            else:
                u = User(
                    client_id=cid,
                    name=full_name,
                    email=email,
                    password_hash=pw_hash,
                    phone_encrypted=encrypt_phone(phone),
                    phone_hash=hash_phone_blind(phone),
                    role=role,
                    can_login=can_login,
                    is_active=True,
                )
                new_users.append(u)
                stats["users"]["created"] += 1
            users_by_email[email] = u
        if new_users:
            session.add_all(new_users)
            await session.flush()

        existing_mapped_ids = set(
            (
                await session.execute(
                    select(UserClientOutletMapping.user_id).where(UserClientOutletMapping.outlet_id == oid)
                )
            )
            .scalars()
            .all()
        )
        new_mappings = [
            UserClientOutletMapping(user_id=u.id, client_id=cid, outlet_id=oid, is_primary=True)
            for u in users_by_email.values()
            if u.id not in existing_mapped_ids
        ]
        if new_mappings:
            session.add_all(new_mappings)
            stats["mappings"]["created"] += len(new_mappings)
            await session.flush()

        if outlet_id is not None:
            owner_user = (
                await session.execute(
                    select(User).where(User.client_id == cid, User.role == "OWNER").order_by(User.id.asc())
                )
            ).scalars().first() or users_by_email["manager@kolhapurgrand.demo"]
        else:
            owner_user = users_by_email["owner@kolhapurgrand.demo"]
        fo_manager = users_by_email["manager@kolhapurgrand.demo"]
        hk_manager = users_by_email["hk.manager@kolhapurgrand.demo"]
        hk_supervisors = [
            users_by_email["suresh.sup@kolhapurgrand.demo"],
            users_by_email["vandana.sup@kolhapurgrand.demo"],
        ]
        hk_attendants = [
            users_by_email[e]
            for e in [
                "ramesh.hk@kolhapurgrand.demo",
                "kavita.hk@kolhapurgrand.demo",
                "santosh.hk@kolhapurgrand.demo",
                "sunita.hk@kolhapurgrand.demo",
                "mahesh.hk@kolhapurgrand.demo",
                "deepa.hk@kolhapurgrand.demo",
            ]
        ]
        maint_techs = [
            users_by_email[e]
            for e in [
                "nitin.maint@kolhapurgrand.demo",
                "prashant.maint@kolhapurgrand.demo",
                "amol.maint@kolhapurgrand.demo",
            ]
        ]
        front_desk_actors = [owner_user, fo_manager]

        # 3. Room Categories (9 — batch flush)
        existing_cats = {
            c.name: c
            for c in (await session.execute(select(RoomCategory).where(RoomCategory.outlet_id == oid))).scalars().all()
        }
        categories_by_name: Dict[str, RoomCategory] = {}
        new_cats: List[RoomCategory] = []
        for name, code, price, max_a, max_c, amenities in CATEGORY_SPECS:
            cat = existing_cats.get(name)
            if cat:
                stats["room_categories"]["skipped"] += 1
            else:
                cat = RoomCategory(
                    client_id=cid,
                    outlet_id=oid,
                    name=name,
                    code=code,
                    base_price=price,
                    max_adults=max_a,
                    max_children=max_c,
                    amenities=amenities,
                    is_active=True,
                )
                new_cats.append(cat)
                stats["room_categories"]["created"] += 1
            categories_by_name[name] = cat
        if new_cats:
            session.add_all(new_cats)
            await session.flush()

        # 4. Buildings / Wings (6), Floors (20), Rooms (92) — 3 batched flushes!
        existing_bldgs = {
            b.name: b
            for b in (await session.execute(select(Building).where(Building.outlet_id == oid))).scalars().all()
        }
        buildings_by_name: Dict[str, Building] = {}
        new_bldgs: List[Building] = []
        for bspec in BUILDING_SPECS:
            b = existing_bldgs.get(bspec["name"])
            if b:
                stats["buildings"]["skipped"] += 1
            else:
                b = Building(
                    client_id=cid,
                    outlet_id=oid,
                    name=bspec["name"],
                    code=bspec["code"],
                    building_type=bspec["building_type"],
                    display_order=bspec["order"],
                    is_active=True,
                )
                new_bldgs.append(b)
                stats["buildings"]["created"] += 1
            buildings_by_name[bspec["name"]] = b
        if new_bldgs:
            session.add_all(new_bldgs)
            await session.flush()

        existing_floors = {
            (fl.building_id, fl.floor_number): fl
            for fl in (await session.execute(select(Floor).where(Floor.outlet_id == oid))).scalars().all()
        }
        floors_by_bldg_num: Dict[Tuple[str, int], Floor] = {}
        new_floors: List[Floor] = []
        for bspec in BUILDING_SPECS:
            b = buildings_by_name[bspec["name"]]
            for fnum, fname, _room_nums in bspec["floors"]:
                fl = existing_floors.get((b.id, fnum))
                if fl:
                    stats["floors"]["skipped"] += 1
                else:
                    fl = Floor(
                        client_id=cid,
                        outlet_id=oid,
                        building_id=b.id,
                        floor_number=fnum,
                        name=fname,
                        is_active=True,
                    )
                    new_floors.append(fl)
                    stats["floors"]["created"] += 1
                floors_by_bldg_num[(bspec["name"], fnum)] = fl
        if new_floors:
            session.add_all(new_floors)
            await session.flush()

        existing_rooms = {
            r.room_number: r for r in (await session.execute(select(Room).where(Room.outlet_id == oid))).scalars().all()
        }
        rooms_by_num: Dict[int, Room] = {}
        all_rooms: List[Room] = []
        new_rooms: List[Room] = []
        used_room_numbers: Set[str] = set()
        for bspec in BUILDING_SPECS:
            for fnum, _fname, room_nums in bspec["floors"]:
                fl = floors_by_bldg_num[(bspec["name"], fnum)]
                for rnum in room_nums:
                    # Preserve any pre-existing room on another floor (e.g. Room 201 in Main Tower) by picking a safe non-colliding room number
                    candidate_num = rnum
                    while True:
                        rstr = str(candidate_num)
                        ex = existing_rooms.get(rstr)
                        if rstr in used_room_numbers:
                            candidate_num += 30
                            continue
                        if ex is not None and ex.floor_id != fl.id:
                            candidate_num += 30
                            continue
                        break
                    used_room_numbers.add(rstr)
                    rm = existing_rooms.get(rstr)
                    if rm:
                        stats["rooms"]["skipped"] += 1
                    else:
                        cat_name = _category_for_room_number(rnum)
                        cat = categories_by_name[cat_name]
                        custom_name, custom_price, custom_amen = CUSTOM_ROOM_OVERRIDES.get(rnum, (None, None, None))
                        rm = Room(
                            client_id=cid,
                            outlet_id=oid,
                            floor_id=fl.id,
                            category_id=cat.id,
                            room_number=rstr,
                            status="AVAILABLE",
                            is_active=True,
                            custom_name=custom_name,
                            custom_price=custom_price,
                            custom_amenities=custom_amen,
                        )
                        new_rooms.append(rm)
                        stats["rooms"]["created"] += 1
                    rooms_by_num[rnum] = rm
                    all_rooms.append(rm)
        if new_rooms:
            session.add_all(new_rooms)
            await session.flush()

        # 5. Campus Utilities / Facilities (6 — batch)
        existing_utils = {
            u.name for u in (await session.execute(select(Utility).where(Utility.outlet_id == oid))).scalars().all()
        }
        for uname, utype, ustatus, bname, fnum, cap, hours, bookable, rprice, uamen in UTILITY_SPECS:
            if uname in existing_utils:
                stats["utilities"]["skipped"] += 1
            else:
                b = buildings_by_name[bname]
                fl = floors_by_bldg_num.get((bname, fnum))
                session.add(
                    Utility(
                        client_id=cid,
                        outlet_id=oid,
                        building_id=b.id,
                        floor_id=fl.id if fl else None,
                        name=uname,
                        utility_type=utype,
                        status=ustatus,
                        capacity=cap,
                        operating_hours=hours,
                        is_bookable=bookable,
                        rental_price=rprice,
                        amenities=uamen,
                        is_active=True,
                    )
                )
                stats["utilities"]["created"] += 1

        # 6. Hotel Special Requests (8), Guest Tags (8), Loyalty Tiers (4) — batch
        existing_reqs = {
            r.code
            for r in (await session.execute(select(HotelSpecialRequest).where(HotelSpecialRequest.outlet_id == oid)))
            .scalars()
            .all()
        }
        for code, label, category, chargeable, price, icon, order in SPECIAL_REQUEST_SPECS:
            if code not in existing_reqs:
                session.add(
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
                stats["hotel_special_requests"]["created"] += 1

        existing_tags = {
            t.name
            for t in (await session.execute(select(HotelGuestTag).where(HotelGuestTag.outlet_id == oid)))
            .scalars()
            .all()
        }
        for idx_t, (name, color, category, desc) in enumerate(GUEST_TAG_SPECS, start=1):
            if name not in existing_tags:
                session.add(
                    HotelGuestTag(
                        client_id=cid,
                        outlet_id=oid,
                        name=name,
                        color=color,
                        category=category,
                        description=desc,
                        display_order=idx_t,
                        is_active=True,
                    )
                )
                stats["hotel_guest_tags"]["created"] += 1

        existing_tiers = {
            t.tier_code
            for t in (await session.execute(select(LoyaltyTier).where(LoyaltyTier.outlet_id == oid))).scalars().all()
        }
        for tcode, tname, min_sp, min_st, disc, color, perks, order in LOYALTY_TIER_SPECS:
            if tcode not in existing_tiers:
                session.add(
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
                stats["loyalty_tiers"]["created"] += 1

        # 7. Synthetic Guests (160 — single batch lookup + single flush!)
        existing_guests_by_phone = {
            g.phone: g for g in (await session.execute(select(Guest).where(Guest.client_id == cid))).scalars().all()
        }
        guests: List[Guest] = []
        blacklisted_guests: List[Guest] = []
        new_guests: List[Guest] = []
        blacklist_reasons = [
            "Unsettled minibar & room damage invoice from 2025 stay",
            "Repeated smoking in non-smoking suite despite warnings",
            "Disruptive behavior reported by night front desk",
            "Chargeback dispute on prior corporate event deposit",
            "Unauthorized late stay without front-office authorization",
        ]
        id_types = ["Aadhaar", "Passport", "Driving License", "Voter ID", "PAN"]
        purposes = ["BUSINESS", "LEISURE", "FAMILY", "EVENT", "TRANSIT"]

        for i in range(1, 161):
            phone = f"+91940100{i:04d}"
            g = existing_guests_by_phone.get(phone)
            if g:
                stats["guests"]["skipped"] += 1
                guests.append(g)
                if g.is_blacklisted:
                    blacklisted_guests.append(g)
                continue

            is_female = i % 2 == 0
            fname = (
                FIRST_NAMES_F[(i // 2) % len(FIRST_NAMES_F)]
                if is_female
                else FIRST_NAMES_M[(i // 2) % len(FIRST_NAMES_M)]
            )
            lname = LAST_NAMES[(i * 7 + 3) % len(LAST_NAMES)]
            gender = "FEMALE" if is_female else "MALE"
            is_intl = 141 <= i <= 155
            is_bl = 156 <= i <= 160
            is_corp = 31 <= i <= 65
            is_vip = 1 <= i <= 20

            if is_intl:
                city, state, postal, country, nationality = INTL_ORIGINS[(i - 141) % len(INTL_ORIGINS)]
                id_type = "Passport"
                id_num = f"DEMO-PP-{i:06d}"
            else:
                city, state, postal = CITY_STATE_PAIRS[i % len(CITY_STATE_PAIRS)]
                country, nationality = "India", "Indian"
                id_type = id_types[i % len(id_types)]
                id_num = f"DEMO-{id_type[:3].upper()}-{i:06d}"

            comp_name, comp_gst = COMPANIES[i % len(COMPANIES)] if is_corp else (None, None)
            if is_vip:
                vip_status = "VIP" if i <= 8 else "PLATINUM"
            elif i <= 45:
                vip_status = "GOLD"
            elif i <= 85:
                vip_status = "SILVER"
            else:
                vip_status = "STANDARD"

            tags = []
            if is_vip:
                tags.append("VIP")
            if is_corp:
                tags.append("Corporate")
            if i <= 60:
                tags.append("Returning Guest")
            if i % 3 == 0:
                tags.append("Non-Smoking")
            if i % 4 == 0:
                tags.append("High Floor")
            if is_bl:
                tags = ["Watchlist"]

            dob = date(1968 + (i % 35), (i % 12) + 1, (i % 27) + 1)
            guest_notes = [
                {
                    "id": f"klp-gn-{i:04d}",
                    "author_name": fo_manager.name,
                    "text": (
                        f"Demo watchlist note: {blacklist_reasons[i - 156]}"
                        if is_bl
                        else f"Prefers {PREFERENCES_POOL[i % len(PREFERENCES_POOL)].lower()}."
                    ),
                    "outlet_id": int(oid),
                    "created_at": ist_dt(today - timedelta(days=30 + (i % 60)), 11, 0).isoformat(),
                }
            ]

            g = Guest(
                client_id=cid,
                outlet_id=oid,
                first_name=fname,
                last_name=lname,
                phone=phone,
                email=f"{fname.lower()}.{lname.lower()}.{i}@kolhapurgrand.demo",
                date_of_birth=dob,
                gender=gender,
                address_line1=f"{10 + i}, Shahupuri Road, Sector {(i % 9) + 1}",
                city=city,
                state=state,
                postal_code=postal,
                country=country,
                company_name=comp_name,
                gst_number=comp_gst,
                id_type=id_type,
                id_number=id_num,
                id_verified=(not is_bl and i % 5 != 0),
                id_document_url=(
                    f"https://demo-docs.tajkolhapur.invalid/kyc/{id_num.lower()}.pdf"
                    if (not is_bl and i % 5 != 0)
                    else None
                ),
                vip_status=vip_status,
                is_blacklisted=is_bl,
                blacklist_reason=blacklist_reasons[i - 156] if is_bl else None,
                nationality=nationality,
                purpose_of_visit="BUSINESS" if is_corp else purposes[i % len(purposes)],
                special_preferences=PREFERENCES_POOL[i % len(PREFERENCES_POOL)],
                tags=tags,
                notes=guest_notes,
            )
            new_guests.append(g)
            guests.append(g)
            if is_bl:
                blacklisted_guests.append(g)
            stats["guests"]["created"] += 1

        if new_guests:
            session.add_all(new_guests)
            await session.flush()

        normal_guests = [g for g in guests if not g.is_blacklisted]

        # 8. Maintenance OOO Room Blocks FIRST (so booking scheduler never assigns an active OOO room!)
        # 4 rooms currently MAINTENANCE (today blocked), plus 20 resolved/open-non-ooo/cancelled tickets across all wings
        room_ooo_windows: Dict[int, List[Tuple[date, date]]] = defaultdict(list)

        maint_specs: List[Tuple[int, str, str, str, str, bool, Optional[date], Optional[date], int]] = [
            # 4 active OOO rooms blocking today
            (
                114,
                "Air Conditioning — Compressor replacement",
                "CRITICAL",
                "IN_PROGRESS",
                "Spare compressor arrived; cooling test scheduled tomorrow.",
                True,
                today - timedelta(days=1),
                today + timedelta(days=2),
                0,
            ),
            (
                212,
                "Plumbing — Concealed shower valve leak",
                "CRITICAL",
                "OPEN",
                "Wall tile access required; room blocked until plumbing seal cures.",
                True,
                today,
                today + timedelta(days=3),
                1,
            ),
            (
                228,
                "Electrical — Main distribution board tripping",
                "MAJOR",
                "IN_PROGRESS",
                "Replacing faulty RCCB breaker and inspecting balcony circuit.",
                True,
                today - timedelta(days=2),
                today + timedelta(days=1),
                0,
            ),
            (
                319,
                "Furniture — Sliding glass balcony door track bent",
                "MAJOR",
                "OPEN",
                "Aluminum track fabrication ordered from vendor.",
                True,
                today,
                today + timedelta(days=4),
                2,
            ),
        ]
        # Add 20 more realistic tickets (RESOLVED, OPEN minor non-OOO, IN_PROGRESS minor, CANCELLED) across all 6 wings
        extra_maint_rooms = [
            102,
            108,
            117,
            121,
            127,
            202,
            206,
            215,
            219,
            224,
            302,
            306,
            310,
            314,
            318,
            322,
            326,
            330,
            105,
            209,
        ]
        extra_statuses = ["RESOLVED"] * 11 + ["OPEN"] * 4 + ["IN_PROGRESS"] * 3 + ["CANCELLED"] * 2
        for idx, rnum in enumerate(extra_maint_rooms):
            issue_cat, issue_desc = MAINTENANCE_ISSUES[idx % len(MAINTENANCE_ISSUES)]
            st = extra_statuses[idx]
            sev = "MINOR" if st in ("OPEN", "IN_PROGRESS") else ("MAJOR" if idx % 3 == 0 else "MINOR")
            b_from = today - timedelta(days=10 + idx * 3) if st == "RESOLVED" else None
            b_to = (b_from + timedelta(days=1)) if b_from else None
            maint_specs.append(
                (
                    rnum,
                    f"{issue_cat} — {issue_desc.split('—')[0].strip()}",
                    sev,
                    st,
                    issue_desc,
                    False,
                    b_from,
                    b_to,
                    idx % len(maint_techs),
                )
            )

        for idx, (rnum, title, sev, st, desc, is_ooo, b_from, b_to, tech_idx) in enumerate(maint_specs, start=1):
            rm = rooms_by_num[rnum]
            tech = maint_techs[tech_idx]
            resolved_at = ist_dt(today - timedelta(days=2 + (idx % 45)), 16, 30) if st == "RESOLVED" else None
            mt = MaintenanceTicket(
                client_id=cid,
                outlet_id=oid,
                room_id=rm.id,
                issue_title=title,
                description=desc,
                severity=sev,
                status=st,
                is_room_ooo=is_ooo,
                blocked_from_date=b_from,
                blocked_to_date=b_to,
                reported_by_user_id=fo_manager.id,
                resolved_by_user_id=tech.id if st == "RESOLVED" else None,
                resolved_at=resolved_at,
            )
            session.add(mt)
            stats["maintenance_tickets"]["created"] += 1
            stats["maintenance_status"][st] += 1
            if is_ooo and b_from and b_to:
                room_ooo_windows[rm.id].append((b_from, b_to))
                rm.status = "MAINTENANCE"

        await session.flush()

        # 9. Collision-Free Reservation Scheduler across [today - 90d .. today + 180d] (Target ~410 reservations)
        # Tracks active room intervals for RESERVED & CHECKED_IN (and non-overlapping historical CHECKED_OUT for realism)
        room_active_intervals: Dict[int, List[Tuple[date, date]]] = defaultdict(list)
        room_past_intervals: Dict[int, List[Tuple[date, date]]] = defaultdict(list)
        # Preload any pre-existing active reservations in this outlet so we can never collide with them
        existing_active_res = (
            await session.execute(
                select(Reservation.room_id, Reservation.check_in_date, Reservation.check_out_date).where(
                    Reservation.outlet_id == oid,
                    Reservation.room_id.is_not(None),
                    Reservation.status.in_(["RESERVED", "CHECKED_IN"]),
                )
            )
        ).all()
        for ex_rid, ex_ci, ex_co in existing_active_res:
            room_active_intervals[int(ex_rid)].append((ex_ci, ex_co))
        cat_by_id: Dict[int, RoomCategory] = {c.id: c for c in categories_by_name.values()}

        def room_is_free(room_id: int, ci: date, co: date, check_past: bool = False) -> bool:
            for b_from, b_to in room_ooo_windows.get(room_id, []):
                if ci <= b_to and co > b_from:
                    return False
            for s, e in room_active_intervals[room_id]:
                if ci < e and co > s:
                    return False
            if check_past:
                for s, e in room_past_intervals[room_id]:
                    if ci < e and co > s:
                        return False
            return True

        def pick_free_room(
            ci: date,
            co: date,
            preferred_cat: Optional[str] = None,
            exclude_room_nums: Optional[Set[int]] = None,
            check_past: bool = True,
        ) -> Optional[Room]:
            candidates = [
                r
                for r in all_rooms
                if (not preferred_cat or cat_by_id[r.category_id].name == preferred_cat)
                and (not exclude_room_nums or int(r.room_number) not in exclude_room_nums)
            ]
            rng.shuffle(candidates)
            for r in candidates:
                if room_is_free(r.id, ci, co, check_past=check_past):
                    return r
            return None

        # Reserve 6 specific clean rooms that will be CHECKED_OUT today -> CLEANING status for Housekeeping Hub
        cleaning_today_room_nums = {104, 118, 204, 220, 304, 321}
        sources = ["WALKIN", "DIRECT", "WHATSAPP", "WEBSITE", "OTHER"]
        source_weights = [26, 28, 18, 20, 8]
        pay_methods = ["CASH", "UPI_QR", "CREDIT_CARD", "DEBIT_CARD", "BANK_TRANSFER"]
        req_labels = [s[1] for s in SPECIAL_REQUEST_SPECS]

        res_seq = 0
        created_reservations: List[Reservation] = []
        pending_audit_specs: List[Tuple[Reservation, str, Optional[dict], Optional[dict], str, int]] = []
        day_coverage: Set[date] = set()

        async def create_booking_bundle(
            *,
            guest: Guest,
            room: Optional[Room],
            category: RoomCategory,
            ci: date,
            co: date,
            status: str,
            source: str,
            payment_mode: str,  # "FULL" | "PARTIAL" | "MULTI" | "UNPAID" | "OVERPAID_EARLY"
            actual_co_date: Optional[date] = None,
            discount_amt: Decimal = Decimal("0.00"),
            add_extras: bool = False,
            cancel_reason: Optional[str] = None,
            cancel_fee: Optional[Decimal] = None,
            upgrade_from_cat: Optional[RoomCategory] = None,
            blacklist_override: Optional[str] = None,
            notes: Optional[str] = None,
        ) -> Reservation:
            nonlocal res_seq
            res_seq += 1
            res_code = stable_code("KLP", res_seq)
            folio_num = stable_code("FOL", res_seq)
            actor = front_desk_actors[res_seq % len(front_desk_actors)]

            rate = money(room.custom_price if (room and room.custom_price is not None) else category.base_price)
            scheduled_nights = (co - ci).days
            billed_nights = scheduled_nights
            if status == "CHECKED_OUT" and actual_co_date and actual_co_date < co:
                billed_nights = max(1, (actual_co_date - ci).days)

            room_sub, gst_rate, room_tax, room_grand = compute_room_charges(rate, billed_nights)
            # Apply discount if any (bounded cleanly)
            disc = min(money(discount_amt), room_sub) if discount_amt > 0 else Decimal("0.00")

            # Optional ancillary F&B / Laundry / Spa line item for rich reporting
            extra_items: List[Tuple[str, str, Decimal, int, Decimal, Decimal, Decimal]] = []
            if add_extras and status in ("CHECKED_IN", "CHECKED_OUT"):
                extra_choices = [
                    ("FOOD_BEVERAGE", "Kolhapuri Thali & Room Dining", Decimal("850.00"), 1, Decimal("5.00")),
                    ("LAUNDRY", "Express Pressing & Dry Cleaning", Decimal("450.00"), 1, Decimal("18.00")),
                    ("SPA", "Sahyadri Wellness Spa Session", Decimal("1800.00"), 1, Decimal("18.00")),
                    ("MINIBAR", "In-Room Minibar Consumption", Decimal("600.00"), 1, Decimal("12.00")),
                ]
                ecat, edesc, eunit, eqty, etax_rate = extra_choices[res_seq % len(extra_choices)]
                esub = money(eunit * eqty)
                etax = money(esub * etax_rate / Decimal("100"))
                extra_items.append((ecat, edesc, eunit, eqty, etax_rate, etax, money(esub + etax)))

            subtotal = money(room_sub + sum(e[2] * e[3] for e in extra_items))
            tax_total = money(room_tax + sum(e[5] for e in extra_items))
            grand_total = money(max(Decimal("0.00"), subtotal + tax_total - disc))

            # Timestamps consistent with lifecycle
            actual_ci_ts = ist_dt(ci, 13 + (res_seq % 4), 15) if status in ("CHECKED_IN", "CHECKED_OUT") else None
            actual_co_ts = ist_dt(actual_co_date or co, 10 + (res_seq % 2), 30) if status == "CHECKED_OUT" else None

            # Determine manual payments
            payments_plan: List[Tuple[Decimal, str, datetime]] = []
            if payment_mode == "OVERPAID_EARLY":
                # Guest paid full original scheduled stay before early checkout!
                _, _, _, orig_grand = compute_room_charges(rate, scheduled_nights)
                pay_amt = orig_grand
                payments_plan.append((pay_amt, pay_methods[res_seq % len(pay_methods)], ist_dt(ci, 13, 0)))
            elif payment_mode == "FULL":
                payments_plan.append(
                    (grand_total, pay_methods[res_seq % len(pay_methods)], ist_dt(min(ci, today), 14, 0))
                )
            elif payment_mode == "MULTI":
                p1 = money(grand_total * Decimal("0.40"))
                p2 = money(grand_total - p1)
                if p1 > 0:
                    payments_plan.append((p1, "UPI_QR", ist_dt(min(ci - timedelta(days=2), today), 11, 20)))
                if p2 > 0:
                    payments_plan.append(
                        (p2, pay_methods[(res_seq + 2) % len(pay_methods)], ist_dt(min(co, today), 10, 10))
                    )
            elif payment_mode == "PARTIAL":
                p1 = money(grand_total * Decimal("0.35"))
                if p1 > 0:
                    payments_plan.append((p1, pay_methods[res_seq % len(pay_methods)], ist_dt(min(ci, today), 15, 0)))
            # UNPAID -> 0 payments

            total_paid = money(sum((p[0] for p in payments_plan), Decimal("0.00")))
            balance_due = money(max(Decimal("0.00"), grand_total - total_paid))

            # Cancellation / No-Show bookkeeping
            cancelled_at = None
            cancelled_by = None
            c_fee = None
            refund_amt = None
            refund_st = None
            policy_applied = None
            folio_status = "SETTLED" if balance_due == Decimal("0.00") else "OPEN"

            if status in ("CANCELLED", "NO_SHOW"):
                cancelled_at = ist_dt(min(ci, today), 18, 0)
                cancelled_by = actor.id
                if total_paid > 0:
                    c_fee = money(cancel_fee if cancel_fee is not None else min(total_paid, rate))
                    refund_amt = money(max(Decimal("0.00"), total_paid - c_fee))
                    refund_st = "PENDING_MANUAL_REFUND" if refund_amt > 0 else "NOT_APPLICABLE"
                    policy_applied = "STAFF_DETERMINED_NO_POLICY"
                    folio_status = "SETTLED"
                    balance_due = Decimal("0.00")
                else:
                    c_fee = Decimal("0.00")
                    refund_amt = Decimal("0.00")
                    refund_st = "NOT_APPLICABLE"
                    policy_applied = "UNPAID_RELEASE"
                    folio_status = "VOID"
                    balance_due = Decimal("0.00")

            adults = min(category.max_adults, 1 if category.max_adults == 1 else (1 + (res_seq % category.max_adults)))
            children = 0 if category.max_children == 0 else (res_seq % (category.max_children + 1))
            sreqs = [req_labels[res_seq % len(req_labels)]] if res_seq % 2 == 0 else []

            res = Reservation(
                reservation_code=res_code,
                client_id=cid,
                outlet_id=oid,
                guest_id=guest.id,
                room_id=room.id if room else None,
                category_id=category.id,
                check_in_date=ci,
                check_out_date=co,
                actual_check_in_time=actual_ci_ts,
                actual_check_out_time=actual_co_ts,
                eta=f"{11 + (res_seq % 8):02d}:00",
                status=status,
                booking_source=source,
                purpose_of_visit=guest.purpose_of_visit or "LEISURE",
                adults_count=adults,
                children_count=children,
                special_requests=sreqs,
                reservation_notes=notes
                or (
                    f"{hotel_display_name} {source.lower()} booking"
                    + (f" — {guest.company_name}" if guest.company_name else "")
                ),
                rate_per_night=rate,
                total_room_charges=room_sub,
                tax_amount=tax_total,
                grand_total=grand_total,
                paid_amount=total_paid,
                cancellation_reason=cancel_reason,
                cancelled_at=cancelled_at,
                cancelled_by_user_id=cancelled_by,
                cancellation_fee=c_fee,
                refund_amount=refund_amt,
                refund_status=refund_st,
                cancellation_policy_applied=policy_applied,
                idempotency_key=f"klp-res-{res_seq:04d}",
            )
            session.add(res)

            # Folio + Line Items + Manual Payments linked via ORM relationships (batched flush!)
            folio = GuestFolio(
                folio_number=folio_num,
                client_id=cid,
                outlet_id=oid,
                reservation=res,
                guest_id=guest.id,
                status=folio_status,
                subtotal=subtotal,
                discount_amount=disc,
                tax_total=tax_total,
                grand_total=grand_total,
                paid_amount=total_paid,
                balance_due=balance_due,
                closed_at=actual_co_ts if folio_status == "SETTLED" else None,
                closed_by_user_id=actor.id if folio_status == "SETTLED" else None,
            )
            session.add(folio)

            session.add(
                FolioLineItem(
                    client_id=cid,
                    outlet_id=oid,
                    folio=folio,
                    charge_category="ROOM_CHARGE",
                    description=f"{category.name} — {billed_nights} Night(s) @ ₹{rate}/night"
                    + (" (Early Checkout Adjusted)" if billed_nights < scheduled_nights else ""),
                    unit_price=rate,
                    quantity=billed_nights,
                    tax_rate=gst_rate,
                    tax_amount=room_tax,
                    total_amount=room_grand,
                    posted_by_user_id=actor.id,
                    posted_at=ist_dt(min(ci, today), 12, 0),
                )
            )
            for ecat, edesc, eunit, eqty, etax_rate, etax, etotal in extra_items:
                session.add(
                    FolioLineItem(
                        client_id=cid,
                        outlet_id=oid,
                        folio=folio,
                        charge_category=ecat,
                        description=edesc,
                        unit_price=eunit,
                        quantity=eqty,
                        tax_rate=etax_rate,
                        tax_amount=etax,
                        total_amount=etotal,
                        posted_by_user_id=actor.id,
                        posted_at=ist_dt(min(ci, today), 20, 0),
                    )
                )

            for p_idx, (p_amt, p_method, p_dt) in enumerate(payments_plan, start=1):
                session.add(
                    FolioPayment(
                        client_id=cid,
                        outlet_id=oid,
                        folio=folio,
                        amount=p_amt,
                        payment_method=p_method,
                        transaction_ref=None,  # Strictly manual payment recording
                        status="SUCCESS",
                        receipt_number=f"RCP-KLP-{res_seq:04d}-{p_idx}",
                        idempotency_key=f"klp-pay-{res_seq:04d}-{p_idx}",
                        received_by_user_id=actor.id,
                        payment_date=p_dt,
                    )
                )
                stats["folio_payments"]["created"] += 1
                stats["payment_methods"][p_method] += 1

            # Collect Audit Trail specs (flushed once after reservations receive DB IDs)
            pending_audit_specs.append(
                (
                    res,
                    "CREATE_RESERVATION",
                    None,
                    {
                        "status": "RESERVED",
                        "room_number": room.room_number if room else None,
                        "grand_total": float(grand_total),
                    },
                    f"Created {source} reservation {res_code}",
                    actor.id,
                )
            )

            if blacklist_override:
                pending_audit_specs.append(
                    (
                        res,
                        "BLACKLIST_OVERRIDE",
                        None,
                        {"actor_role": actor.role, "reason": blacklist_override},
                        f"Authorized {actor.role} blacklist override: {blacklist_override}",
                        actor.id,
                    )
                )

            if upgrade_from_cat:
                pending_audit_specs.append(
                    (
                        res,
                        "ROOM_CATEGORY_CHANGE",
                        {"category": upgrade_from_cat.name, "rate": float(upgrade_from_cat.base_price)},
                        {"category": category.name, "rate": float(rate), "confirmed": True},
                        f"Confirmed upgrade from {upgrade_from_cat.name} to {category.name}",
                        actor.id,
                    )
                )

            if status in ("CHECKED_IN", "CHECKED_OUT"):
                pending_audit_specs.append(
                    (
                        res,
                        "CHECK_IN",
                        {"status": "RESERVED"},
                        {"status": "CHECKED_IN", "room_number": room.room_number if room else None},
                        f"Checked in guest {guest.full_name}",
                        actor.id,
                    )
                )

            if status == "CHECKED_OUT":
                pending_audit_specs.append(
                    (
                        res,
                        "EARLY_CHECKOUT_ADJUSTMENT" if billed_nights < scheduled_nights else "CHECK_OUT",
                        {"scheduled_nights": scheduled_nights},
                        {"billed_nights": billed_nights, "grand_total": float(grand_total), "paid": float(total_paid)},
                        (
                            f"Early checkout billed {billed_nights} of {scheduled_nights} nights"
                            if billed_nights < scheduled_nights
                            else f"Checked out guest {guest.full_name}"
                        ),
                        actor.id,
                    )
                )

            if status in ("CANCELLED", "NO_SHOW"):
                pending_audit_specs.append(
                    (
                        res,
                        "CANCEL_RESERVATION" if status == "CANCELLED" else "MARK_NO_SHOW",
                        {"status": "RESERVED"},
                        {"status": status, "fee": float(c_fee or 0), "refund": float(refund_amt or 0)},
                        cancel_reason or "Guest did not arrive",
                        actor.id,
                    )
                )

            # Register intervals
            if room and status in ("RESERVED", "CHECKED_IN"):
                room_active_intervals[room.id].append((ci, co))
            elif room and status == "CHECKED_OUT":
                room_past_intervals[room.id].append((ci, actual_co_date or co))

            # Mark calendar day coverage
            cur = ci
            while cur < co:
                if range_start <= cur <= range_end:
                    day_coverage.add(cur)
                cur += timedelta(days=1)

            stats["reservations"]["created"] += 1
            stats["reservation_status"][status] += 1
            stats["booking_source"][source] += 1
            stats["folios"]["created"] += 1
            created_reservations.append(res)
            return res

        # --- A. TODAY'S LIVE OPERATIONAL SNAPSHOT ---
        # A1. 3 Overstaying CHECKED_IN guests (check_out_date < today) -> OVERSTAY badge live!
        for idx in range(3):
            ci = today - timedelta(days=3 + idx)
            co = today - timedelta(days=1)
            rm = pick_free_room(ci, today + timedelta(days=1), exclude_room_nums=cleaning_today_room_nums)
            if rm:
                await create_booking_bundle(
                    guest=normal_guests[idx],
                    room=rm,
                    category=cat_by_id[rm.category_id],
                    ci=ci,
                    co=co,
                    status="CHECKED_IN",
                    source="WALKIN" if idx == 0 else "DIRECT",
                    payment_mode="PARTIAL",
                    add_extras=True,
                    notes="Guest extended stay informally — front desk overstay follow-up pending",
                )
                rm.status = "OCCUPIED"
                # Keep interval blocking today too so no arrival gets assigned to an overstaying room
                room_active_intervals[rm.id].append((ci, today + timedelta(days=1)))

        # A2. 25 Active In-House CHECKED_IN guests (includes 5 departing today, 3 upgrades, 1 blacklisted override, 1 multi-room 3-booking guest!)
        multi_room_guest = normal_guests[10]  # Books 3 separate single-room reservations (Policy 6!)
        for idx in range(25):
            if idx < 3:
                g = multi_room_guest
                ci, co = today - timedelta(days=1), today + timedelta(days=2)
                note = f"Family group room {idx + 1} of 3 (independent single-room reservation)"
                bl_override = None
            elif idx == 3:
                g = blacklisted_guests[0]
                ci, co = today - timedelta(days=1), today + timedelta(days=1)
                note = "Blacklisted guest allowed with GM authorization and full advance deposit"
                bl_override = "GM approved check-in after settling prior 2025 invoice + full deposit"
            else:
                g = normal_guests[12 + idx]
                ci = today - timedelta(days=rng.randint(0, 3))
                co = today + timedelta(days=0 if idx < 9 else rng.randint(1, 4))
                if co <= ci:
                    co = ci + timedelta(days=1)
                note = None
                bl_override = None

            rm = pick_free_room(ci, co, exclude_room_nums=cleaning_today_room_nums)
            if rm:
                cat = cat_by_id[rm.category_id]
                up_from = (
                    categories_by_name["Deluxe Room"] if (idx in (5, 11, 17) and cat.name != "Deluxe Room") else None
                )
                pmode = (
                    "FULL"
                    if idx in (3, 4, 8, 12)
                    else ("MULTI" if idx % 5 == 0 else ("PARTIAL" if idx % 2 == 0 else "UNPAID"))
                )
                await create_booking_bundle(
                    guest=g,
                    room=rm,
                    category=cat,
                    ci=ci,
                    co=co,
                    status="CHECKED_IN",
                    source=rng.choices(sources, weights=source_weights)[0],
                    payment_mode=pmode,
                    discount_amt=Decimal("500.00") if idx % 6 == 0 else Decimal("0.00"),
                    add_extras=(idx % 2 == 0),
                    upgrade_from_cat=up_from,
                    blacklist_override=bl_override,
                    notes=note,
                )
                rm.status = "OCCUPIED"

        # A3. 6 Today's Checked-Out stays (including 2 Early Checkouts with Refund Due!) -> rooms set to CLEANING!
        for idx, rnum in enumerate(sorted(cleaning_today_room_nums)):
            rm = rooms_by_num[rnum]
            ci = today - timedelta(days=2 + (idx % 3))
            is_early = idx < 2
            co = today + timedelta(days=2) if is_early else today
            await create_booking_bundle(
                guest=normal_guests[45 + idx],
                room=rm,
                category=cat_by_id[rm.category_id],
                ci=ci,
                co=co,
                status="CHECKED_OUT",
                source=rng.choices(sources, weights=source_weights)[0],
                payment_mode="OVERPAID_EARLY" if is_early else ("PARTIAL" if idx == 5 else "FULL"),
                actual_co_date=today if is_early else None,
                add_extras=True,
                notes="Early departure — room released and folio recalculated"
                if is_early
                else "Checked out today; room sent to housekeeping",
            )
            rm.status = "CLEANING"

        # A4. 12 Today's Expected Arrivals (RESERVED): 9 room-assigned + 3 category-pool unassigned!
        for idx in range(12):
            ci = today
            co = today + timedelta(days=rng.randint(1, 3))
            unassigned = idx >= 9
            rm = None if unassigned else pick_free_room(ci, co, exclude_room_nums=cleaning_today_room_nums)
            cat = cat_by_id[rm.category_id] if rm else list(categories_by_name.values())[idx % len(CATEGORY_SPECS)]
            await create_booking_bundle(
                guest=normal_guests[55 + idx],
                room=rm,
                category=cat,
                ci=ci,
                co=co,
                status="RESERVED",
                source=rng.choices(sources, weights=source_weights)[0],
                payment_mode="PARTIAL" if idx % 2 == 0 else ("FULL" if idx % 3 == 0 else "UNPAID"),
                notes="Category pool arrival — assign ready room at check-in" if unassigned else None,
            )

        # --- B. PAST 90 DAYS COVERAGE (every single day covered, realistic occupancy & statuses) ---
        # Guarantees >= 1 booking starting or spanning every single day in [today - 90 .. today - 1]
        for day_offset in range(-90, 0):
            ci = today + timedelta(days=day_offset)
            # Weekend Fri/Sat/Sun higher volume (2-3 bookings/day), weekdays 1-2
            count = 3 if ci.weekday() in (4, 5) else (2 if day_offset % 2 == 0 else 1)
            for k in range(count):
                nights = rng.randint(1, min(4, max(1, (today - ci).days)))
                co = ci + timedelta(days=nights)
                if co > today:
                    co = today
                if co <= ci:
                    continue

                rm = pick_free_room(ci, co, exclude_room_nums=cleaning_today_room_nums, check_past=True)
                if not rm:
                    continue
                g = normal_guests[(abs(day_offset) * 3 + k) % len(normal_guests)]
                roll = rng.random()
                if roll < 0.10:
                    # CANCELLED (mix of unpaid and paid with refund calculation)
                    paid_cancel = res_seq % 2 == 0
                    await create_booking_bundle(
                        guest=g,
                        room=rm,
                        category=cat_by_id[rm.category_id],
                        ci=ci,
                        co=co,
                        status="CANCELLED",
                        source=rng.choices(sources, weights=source_weights)[0],
                        payment_mode="PARTIAL" if paid_cancel else "UNPAID",
                        cancel_reason=rng.choice(
                            [
                                "Guest travel plans rescheduled",
                                "Corporate meeting postponed",
                                "Flight delay — cancelled prior to arrival",
                                "Family emergency",
                            ]
                        ),
                        cancel_fee=Decimal("500.00") if paid_cancel else Decimal("0.00"),
                    )
                elif roll < 0.16:
                    # NO_SHOW (distinct from cancellation)
                    await create_booking_bundle(
                        guest=g,
                        room=rm,
                        category=cat_by_id[rm.category_id],
                        ci=ci,
                        co=co,
                        status="NO_SHOW",
                        source=rng.choices(sources, weights=source_weights)[0],
                        payment_mode="PARTIAL" if res_seq % 3 == 0 else "UNPAID",
                        cancel_reason="Guest did not arrive by midnight cutoff",
                        cancel_fee=None,  # retains up to 1 night if paid
                    )
                else:
                    # CHECKED_OUT (includes early checkouts, unpaid post-checkout balances, upgrades, discounts)
                    early = nights >= 3 and res_seq % 11 == 0
                    actual_co = ci + timedelta(days=1) if early else None
                    if early:
                        pmode = "OVERPAID_EARLY"
                    elif res_seq % 17 == 0:
                        pmode = "PARTIAL"  # Checked out with outstanding corporate/follow-up balance
                    elif res_seq % 4 == 0:
                        pmode = "MULTI"
                    else:
                        pmode = "FULL"
                    await create_booking_bundle(
                        guest=g,
                        room=rm,
                        category=cat_by_id[rm.category_id],
                        ci=ci,
                        co=co,
                        status="CHECKED_OUT",
                        source=rng.choices(sources, weights=source_weights)[0],
                        payment_mode=pmode,
                        actual_co_date=actual_co,
                        discount_amt=Decimal("300.00") if res_seq % 9 == 0 else Decimal("0.00"),
                        add_extras=(res_seq % 3 == 0),
                    )

        # --- C. NEXT 180 DAYS COVERAGE (every single day covered + high-demand weekend cluster) ---
        for day_offset in range(1, 181):
            ci = today + timedelta(days=day_offset)
            # Near-term (next 14 days): 2-3 bookings/day; mid/far-term: 1-2 bookings/day (higher on weekends)
            if day_offset <= 14:
                count = 3 if ci.weekday() in (4, 5) else 2
            elif day_offset <= 60:
                count = 2 if ci.weekday() in (4, 5, 6) else 1
            else:
                count = 2 if ci.weekday() == 5 else 1

            for k in range(count):
                nights = rng.randint(1, 4)
                co = ci + timedelta(days=nights)
                unassigned = day_offset > 5 and k == 0 and day_offset % 5 == 0
                rm = None if unassigned else pick_free_room(ci, co, check_past=False)
                if not unassigned and not rm:
                    continue
                cat = (
                    cat_by_id[rm.category_id]
                    if rm
                    else list(categories_by_name.values())[day_offset % len(CATEGORY_SPECS)]
                )
                g = normal_guests[(day_offset * 5 + k) % len(normal_guests)]

                # ~8% future cancellations
                if day_offset > 3 and k == count - 1 and day_offset % 13 == 0:
                    paid_c = day_offset % 2 == 0
                    await create_booking_bundle(
                        guest=g,
                        room=rm,
                        category=cat,
                        ci=ci,
                        co=co,
                        status="CANCELLED",
                        source=rng.choices(sources, weights=source_weights)[0],
                        payment_mode="PARTIAL" if paid_c else "UNPAID",
                        cancel_reason="Advance booking cancelled by guest",
                        cancel_fee=Decimal("0.00") if paid_c else Decimal("0.00"),
                    )
                else:
                    pmode = (
                        "FULL" if (day_offset + k) % 4 == 0 else ("PARTIAL" if (day_offset + k) % 2 == 0 else "UNPAID")
                    )
                    await create_booking_bundle(
                        guest=g,
                        room=rm,
                        category=cat,
                        ci=ci,
                        co=co,
                        status="RESERVED",
                        source=rng.choices(sources, weights=source_weights)[0],
                        payment_mode=pmode,
                        discount_amt=Decimal("400.00") if day_offset % 12 == 0 else Decimal("0.00"),
                    )

        # Guarantee zero uncovered calendar dates across [range_start .. range_end]
        missing_days = []
        d_cur = range_start
        while d_cur <= range_end:
            if d_cur not in day_coverage:
                missing_days.append(d_cur)
            d_cur += timedelta(days=1)

        for md in missing_days:
            rm = pick_free_room(md, md + timedelta(days=1), check_past=(md < today))
            if rm:
                st = "CHECKED_OUT" if md < today else "RESERVED"
                await create_booking_bundle(
                    guest=normal_guests[md.toordinal() % len(normal_guests)],
                    room=rm,
                    category=cat_by_id[rm.category_id],
                    ci=md,
                    co=md + timedelta(days=1),
                    status=st,
                    source="DIRECT",
                    payment_mode="FULL" if st == "CHECKED_OUT" else "PARTIAL",
                )

        # Flush all batched reservations, folios, line items, and payments in one round-trip, then attach audit logs!
        await session.flush()
        for res_obj, action_name, old_st, new_st, note_txt, actor_id in pending_audit_specs:
            session.add(
                OperationalAuditLog(
                    client_id=cid,
                    outlet_id=oid,
                    action=action_name,
                    entity_type="RESERVATION",
                    entity_id=res_obj.id,
                    old_state=old_st,
                    new_state=new_st,
                    notes=note_txt,
                    performed_by_user_id=actor_id,
                )
            )
            stats["audit_logs"]["created"] += 1

        # 10. Housekeeping Tasks (~180 tasks across ALL 6 wings, 20 floors, 92 rooms, ALL 4 statuses & 5 task types)
        # 10a. Active tasks for the 6 CLEANING rooms (3 PENDING, 3 IN_PROGRESS)
        for idx, rnum in enumerate(sorted(cleaning_today_room_nums)):
            rm = rooms_by_num[rnum]
            st = "PENDING" if idx < 3 else "IN_PROGRESS"
            attendant = hk_attendants[idx % len(hk_attendants)]
            session.add(
                HousekeepingTask(
                    client_id=cid,
                    outlet_id=oid,
                    room_id=rm.id,
                    assigned_to_user_id=attendant.id,
                    task_type="DEPARTURE_CLEAN",
                    priority="URGENT_ARRIVAL" if idx < 2 else "HIGH",
                    status=st,
                    room_status_before="DIRTY",
                    room_status_after="CLEAN",
                    started_at=ist_dt(today, 11, 15 + idx * 10) if st == "IN_PROGRESS" else None,
                    completed_at=None,
                    inspected_by_user_id=None,
                    notes=f"Checkout turnover for Room {rnum} — fresh linens & bathroom sanitization",
                )
            )
            stats["housekeeping_tasks"]["created"] += 1
            stats["housekeeping_status"][st] += 1

        # 10b. Active STAYOVER_CLEAN / TURNDOWN tasks for 18 OCCUPIED rooms (10 PENDING, 8 IN_PROGRESS)
        occupied_rooms = [r for r in all_rooms if r.status == "OCCUPIED"]
        for idx, rm in enumerate(occupied_rooms[:18]):
            st = "PENDING" if idx < 10 else "IN_PROGRESS"
            attendant = hk_attendants[(idx + 2) % len(hk_attendants)]
            ttype = "STAYOVER_CLEAN" if idx % 3 != 0 else "TURNDOWN"
            session.add(
                HousekeepingTask(
                    client_id=cid,
                    outlet_id=oid,
                    room_id=rm.id,
                    assigned_to_user_id=attendant.id,
                    task_type=ttype,
                    priority="HIGH" if idx % 4 == 0 else "NORMAL",
                    status=st,
                    room_status_before="OCCUPIED",
                    room_status_after="CLEAN",
                    started_at=ist_dt(today, 10, 30 + (idx % 4) * 10) if st == "IN_PROGRESS" else None,
                    completed_at=None,
                    inspected_by_user_id=None,
                    notes=f"In-house {ttype.lower().replace('_', ' ')} service",
                )
            )
            stats["housekeeping_tasks"]["created"] += 1
            stats["housekeeping_status"][st] += 1

        # 10c. Active VIP / INSPECTION / DEEP_CLEAN tasks for 12 AVAILABLE rooms (6 PENDING, 6 IN_PROGRESS)
        available_rooms = [r for r in all_rooms if r.status == "AVAILABLE"]
        for idx, rm in enumerate(available_rooms[:12]):
            st = "PENDING" if idx < 6 else "IN_PROGRESS"
            attendant = hk_attendants[(idx + 1) % len(hk_attendants)]
            ttype = ["INSPECTION", "DEEP_CLEAN", "TURNDOWN"][idx % 3]
            session.add(
                HousekeepingTask(
                    client_id=cid,
                    outlet_id=oid,
                    room_id=rm.id,
                    assigned_to_user_id=attendant.id,
                    task_type=ttype,
                    priority="HIGH" if ttype == "INSPECTION" else "LOW",
                    status=st,
                    room_status_before="CLEAN",
                    room_status_after="INSPECTED",
                    started_at=ist_dt(today, 9, 45 + idx * 5) if st == "IN_PROGRESS" else None,
                    completed_at=None,
                    inspected_by_user_id=None,
                    notes=f"Pre-arrival {ttype.lower().replace('_', ' ')} quality check",
                )
            )
            stats["housekeeping_tasks"]["created"] += 1
            stats["housekeeping_status"][st] += 1

        # 10d. 150 Historical COMPLETED (75) and INSPECTED (75) tasks across all 92 rooms & all 6 wings
        task_types_hist = ["DEPARTURE_CLEAN", "STAYOVER_CLEAN", "DEEP_CLEAN", "TURNDOWN", "INSPECTION"]
        priorities_hist = ["URGENT_ARRIVAL", "HIGH", "NORMAL", "LOW"]
        for idx in range(150):
            rm = all_rooms[idx % len(all_rooms)]
            st = "COMPLETED" if idx % 2 == 0 else "INSPECTED"
            attendant = hk_attendants[idx % len(hk_attendants)]
            supervisor = hk_supervisors[idx % len(hk_supervisors)] if st == "INSPECTED" else None
            days_ago = 1 + (idx % 60)
            start_ts = ist_dt(today - timedelta(days=days_ago), 10 + (idx % 5), 10)
            end_ts = start_ts + timedelta(minutes=35 + (idx % 30))
            ttype = task_types_hist[idx % len(task_types_hist)]
            session.add(
                HousekeepingTask(
                    client_id=cid,
                    outlet_id=oid,
                    room_id=rm.id,
                    assigned_to_user_id=attendant.id,
                    task_type=ttype,
                    priority=priorities_hist[idx % len(priorities_hist)],
                    status=st,
                    room_status_before="DIRTY",
                    room_status_after="INSPECTED" if st == "INSPECTED" else "CLEAN",
                    started_at=start_ts,
                    completed_at=end_ts,
                    inspected_by_user_id=supervisor.id if supervisor else None,
                    notes=f"Completed {ttype.lower().replace('_', ' ')} — supervisor verified"
                    if supervisor
                    else f"Completed {ttype.lower().replace('_', ' ')}",
                )
            )
            stats["housekeeping_tasks"]["created"] += 1
            stats["housekeeping_status"][st] += 1

        # Audit entries for housekeeping & maintenance activity
        session.add(
            OperationalAuditLog(
                client_id=cid,
                outlet_id=oid,
                action="HOUSEKEEPING_BATCH_ASSIGN",
                entity_type="HOUSEKEEPING",
                entity_id=oid,
                new_state={
                    "tasks_seeded": stats["housekeeping_tasks"]["created"],
                    "staff_count": len(hk_attendants) + len(hk_supervisors),
                },
                notes=f"{hotel_display_name} daily housekeeping shift assignments initialized",
                performed_by_user_id=hk_manager.id,
            )
        )
        stats["audit_logs"]["created"] += 1

        summary = {
            "mode": "dry_run" if dry_run else "seeded",
            "hotel_tag": HOTEL_TAG,
            "client_id": cid,
            "outlet_id": oid,
            "outlet_name": hotel_display_name,
            "date_range": f"{range_start.isoformat()} -> {range_end.isoformat()} ({(range_end - range_start).days + 1} days)",
            "days_covered": len(day_coverage),
            "counts": {k: dict(v) for k, v in stats.items()},
            "room_status_live": dict(Counter(r.status for r in all_rooms)),
        }

        if dry_run:
            await session.rollback()
            print("[DRY-RUN] Simulation succeeded and rolled back cleanly. Zero rows written.")
        else:
            await session.commit()
            print(f"[SEEDED] {hotel_display_name} committed cleanly (client_id={cid}, outlet_id={oid}).")

        return summary


# ---------------------------------------------------------------------------
# Comprehensive Validation Audit (--validate)
# ---------------------------------------------------------------------------
async def validate_kolhapur_hotel(outlet_id: Optional[int] = None) -> Dict[str, Any]:
    today = ist_today()
    range_start = today - timedelta(days=90)
    range_end = today + timedelta(days=180)
    issues: List[str] = []

    async with AsyncSessionLocal() as session:
        client, outlet = await resolve_target_tenant(session, outlet_id=outlet_id)
        if not client or not outlet:
            return {"valid": False, "issues": ["Target Kolhapur hotel/outlet not found. Run seed first."]}

        cid, oid = client.id, outlet.id
        seeded_bldg_ids = set(
            (
                await session.execute(
                    select(Building.id).where(
                        Building.outlet_id == oid,
                        Building.name.in_([b["name"] for b in BUILDING_SPECS]),
                    )
                )
            )
            .scalars()
            .all()
        )
        seeded_floor_ids = set(
            (
                await session.execute(
                    select(Floor.id).where(
                        Floor.outlet_id == oid,
                        Floor.building_id.in_(seeded_bldg_ids) if seeded_bldg_ids else text("false"),
                    )
                )
            )
            .scalars()
            .all()
        )

        # 1. Counts
        counts: Dict[str, int] = {}
        for model, key in [
            (Building, "buildings_wings"),
            (Floor, "floors"),
            (RoomCategory, "room_categories"),
            (Room, "rooms"),
            (Utility, "utilities"),
            (Guest, "guests"),
            (Reservation, "reservations"),
            (GuestFolio, "folios"),
            (FolioLineItem, "folio_line_items"),
            (FolioPayment, "folio_payments"),
            (HousekeepingTask, "housekeeping_tasks"),
            (MaintenanceTicket, "maintenance_tickets"),
            (HotelSpecialRequest, "special_requests"),
            (HotelGuestTag, "guest_tags"),
            (LoyaltyTier, "loyalty_tiers"),
            (OperationalAuditLog, "audit_logs"),
        ]:
            counts[key] = int(
                (await session.execute(select(func.count(model.id)).where(model.outlet_id == oid))).scalar() or 0
            )
        counts["users"] = int(
            (await session.execute(select(func.count(User.id)).where(User.client_id == cid))).scalar() or 0
        )

        # 2. Overlapping active reservations check
        overlap_sql = text("""
            SELECT count(*) FROM reservations a
            JOIN reservations b ON a.room_id = b.room_id AND a.id < b.id
             AND daterange(a.check_in_date, a.check_out_date, '[)') && daterange(b.check_in_date, b.check_out_date, '[)')
            WHERE a.outlet_id = :oid AND a.room_id IS NOT NULL
              AND a.status IN ('RESERVED','CHECKED_IN')
              AND b.status IN ('RESERVED','CHECKED_IN')
        """)
        overlaps = int((await session.execute(overlap_sql, {"oid": oid})).scalar() or 0)
        if overlaps:
            issues.append(f"Overlapping active room reservations: {overlaps}")

        # 3. Duplicate reservation codes or room numbers
        dup_codes = int(
            (
                await session.execute(
                    text(
                        "SELECT count(*) FROM (SELECT reservation_code FROM reservations WHERE outlet_id=:oid GROUP BY 1 HAVING count(*)>1) x"
                    ),
                    {"oid": oid},
                )
            ).scalar()
            or 0
        )
        if dup_codes:
            issues.append(f"Duplicate reservation codes: {dup_codes}")

        # 4. Calendar coverage across [today - 90 .. today + 180]
        res_rows = (await session.execute(select(Reservation).where(Reservation.outlet_id == oid))).scalars().all()
        covered: Set[date] = set()
        status_counts = Counter()
        source_counts = Counter()
        past_res = today_res = future_res = 0
        for r in res_rows:
            status_counts[r.status] += 1
            source_counts[r.booking_source] += 1
            if r.check_out_date <= today and r.status != "CHECKED_IN":
                past_res += 1
            elif r.check_in_date <= today and (r.check_out_date > today or r.status == "CHECKED_IN"):
                today_res += 1
            else:
                future_res += 1
            cur = max(r.check_in_date, range_start)
            end = min(r.check_out_date, range_end + timedelta(days=1))
            while cur < end:
                covered.add(cur)
                cur += timedelta(days=1)

        total_days = (range_end - range_start).days + 1
        uncovered_days = total_days - len(covered)
        if uncovered_days > 0:
            issues.append(f"Calendar days without booking coverage: {uncovered_days}/{total_days}")

        # 5. Folio & payment reconciliation
        folios = (await session.execute(select(GuestFolio).where(GuestFolio.outlet_id == oid))).scalars().all()
        pay_sums = dict(
            (
                await session.execute(
                    select(FolioPayment.folio_id, func.coalesce(func.sum(FolioPayment.amount), 0))
                    .where(FolioPayment.outlet_id == oid, FolioPayment.status == "SUCCESS")
                    .group_by(FolioPayment.folio_id)
                )
            ).all()
        )
        res_by_id = {r.id: r for r in res_rows}
        folio_mismatches = 0
        fully_paid = partially_paid = unpaid = outstanding = refunds = 0
        for f in folios:
            expected_paid = money(pay_sums.get(f.id, Decimal("0.00")))
            r = res_by_id.get(f.reservation_id)
            if money(f.paid_amount) != expected_paid or (r and money(r.paid_amount) != expected_paid):
                folio_mismatches += 1
            if f.status != "VOID":
                if r and r.status in ("CANCELLED", "NO_SHOW"):
                    if (r.refund_amount or 0) > 0:
                        refunds += 1
                else:
                    expected_bal = money(max(Decimal("0.00"), money(f.grand_total) - expected_paid))
                    if money(f.balance_due) != expected_bal:
                        folio_mismatches += 1
                    if expected_paid > money(f.grand_total):
                        refunds += 1
                    if expected_paid == Decimal("0.00"):
                        unpaid += 1
                    elif expected_bal == Decimal("0.00"):
                        fully_paid += 1
                    else:
                        partially_paid += 1
                    if expected_bal > Decimal("0.00"):
                        outstanding += 1
        if folio_mismatches:
            issues.append(f"Folio/payment math mismatches: {folio_mismatches}")

        # 6. Room status consistency (audit seeded rooms strictly; note any legacy pre-existing rooms separately)
        rooms = (await session.execute(select(Room).where(Room.outlet_id == oid))).scalars().all()
        seeded_room_ids = {rm.id for rm in rooms if rm.floor_id in seeded_floor_ids}
        checked_in_room_ids = {r.room_id for r in res_rows if r.status == "CHECKED_IN" and r.room_id}
        active_ooo_room_ids = set(
            (
                await session.execute(
                    select(MaintenanceTicket.room_id).where(
                        MaintenanceTicket.outlet_id == oid,
                        MaintenanceTicket.is_room_ooo == True,
                        MaintenanceTicket.status.in_(["OPEN", "IN_PROGRESS"]),
                        MaintenanceTicket.blocked_from_date <= today,
                        MaintenanceTicket.blocked_to_date >= today,
                    )
                )
            )
            .scalars()
            .all()
        )
        room_status_counts = Counter()
        status_contradictions = 0
        legacy_room_notes = 0
        for rm in rooms:
            room_status_counts[rm.status] += 1
            is_contradiction = (
                (rm.status == "OCCUPIED" and rm.id not in checked_in_room_ids)
                or (rm.id in checked_in_room_ids and rm.status != "OCCUPIED")
                or (rm.id in active_ooo_room_ids and rm.status != "MAINTENANCE")
                or (rm.status == "MAINTENANCE" and rm.id in checked_in_room_ids)
            )
            if is_contradiction:
                if outlet_id is None or rm.id in seeded_room_ids:
                    status_contradictions += 1
                else:
                    legacy_room_notes += 1
        if status_contradictions:
            issues.append(f"Room status contradictions: {status_contradictions}")

        # 7. Housekeeping consistency (audit seeded rooms strictly; preserve pre-existing tasks untouched)
        hk_tasks = (
            (await session.execute(select(HousekeepingTask).where(HousekeepingTask.outlet_id == oid))).scalars().all()
        )
        hk_status = Counter()
        hk_bad = 0
        for t in hk_tasks:
            hk_status[t.status] += 1
            if outlet_id is not None and t.room_id not in seeded_room_ids:
                continue
            if t.status == "PENDING" and (t.started_at is not None or t.completed_at is not None):
                hk_bad += 1
            if t.status == "IN_PROGRESS" and (t.started_at is None or t.completed_at is not None):
                hk_bad += 1
            if t.status in ("COMPLETED", "INSPECTED") and t.completed_at is None:
                hk_bad += 1
            if t.status == "INSPECTED" and t.inspected_by_user_id is None:
                hk_bad += 1
            if t.assigned_to_user_id is None:
                hk_bad += 1
        if hk_bad:
            issues.append(f"Housekeeping timestamp/assignment inconsistencies: {hk_bad}")

        # 8. Maintenance breakdown
        mt_rows = (
            (await session.execute(select(MaintenanceTicket).where(MaintenanceTicket.outlet_id == oid))).scalars().all()
        )
        mt_status = Counter(m.status for m in mt_rows)

        # 9. Payment method breakdown
        pm_rows = (
            await session.execute(
                select(FolioPayment.payment_method, func.count(FolioPayment.id))
                .where(FolioPayment.outlet_id == oid)
                .group_by(FolioPayment.payment_method)
            )
        ).all()

        return {
            "valid": len(issues) == 0,
            "client_id": cid,
            "outlet_id": oid,
            "outlet_name": outlet.name,
            "issues": issues,
            "legacy_preserved_rooms": len(rooms) - len(seeded_room_ids),
            "legacy_room_status_notes": legacy_room_notes,
            "counts": counts,
            "room_status": dict(room_status_counts),
            "reservation_status": dict(status_counts),
            "booking_source": dict(source_counts),
            "reservation_periods": {"past": past_res, "today_active": today_res, "future": future_res},
            "calendar_coverage": f"{len(covered)}/{total_days} days ({range_start}..{range_end})",
            "financial_breakdown": {
                "fully_paid": fully_paid,
                "partially_paid": partially_paid,
                "unpaid": unpaid,
                "outstanding_folios": outstanding,
                "refund_calculations": refunds,
                "payment_methods": {k: int(v) for k, v in pm_rows},
            },
            "housekeeping_status": dict(hk_status),
            "maintenance_status": dict(mt_status),
        }


async def enrich_kolhapur_outlet(outlet_id: int, dry_run: bool = False) -> Dict[str, Any]:
    """Idempotently enriches KLP-seeded Guests (all fields + cross-dept notes) and active In-House Folios (POS F&B charges).

    NEVER modifies pre-existing non-seeded guests/reservations or any other outlet/client.
    """
    today = ist_today()
    counts = Counter()

    pos_menu_charges = [
        (
            "FOOD_BEVERAGE",
            "POS Room Service: Kolhapuri Veg Thali & Fresh Solkadhi",
            Decimal("540.00"),
            2,
            Decimal("5.00"),
        ),
        (
            "FOOD_BEVERAGE",
            "POS Sahyadri Dining: Kolhapuri Mutton Tambda & Pandhra Rassa + Bhakri",
            Decimal("760.00"),
            2,
            Decimal("5.00"),
        ),
        (
            "FOOD_BEVERAGE",
            "POS Room Service: Kolhapuri Misal Pav & Masala Chai Breakfast",
            Decimal("290.00"),
            2,
            Decimal("5.00"),
        ),
        (
            "FOOD_BEVERAGE",
            "POS Rankala Rooftop: Paneer Tikka Angara, Dal Makhani & Garlic Naan",
            Decimal("1120.00"),
            1,
            Decimal("5.00"),
        ),
        (
            "FOOD_BEVERAGE",
            "POS Poolside Lounge: Filter Coffee, Virgin Mojito & Club Sandwich",
            Decimal("640.00"),
            1,
            Decimal("5.00"),
        ),
        ("MINIBAR", "POS Minibar Refill: Artisanal Snacks & Chilled Beverages", Decimal("450.00"), 1, Decimal("12.00")),
    ]

    async with AsyncSessionLocal() as session:
        client, outlet = await resolve_target_tenant(session, outlet_id=outlet_id)
        if not client or not outlet:
            raise ValueError(f"Outlet id={outlet_id} not found.")
        cid, oid, outlet_name = client.id, outlet.id, outlet.name

        fo_manager = (
            (
                await session.execute(
                    select(User).where(User.client_id == cid, User.email == "manager@kolhapurgrand.demo")
                )
            )
            .scalars()
            .first()
        )
        hk_manager = (
            (
                await session.execute(
                    select(User).where(User.client_id == cid, User.email == "hk.manager@kolhapurgrand.demo")
                )
            )
            .scalars()
            .first()
        )
        actor_id = fo_manager.id if fo_manager else None

        # 1. Enrich KLP-seeded Guests: populate id_document_url + cross-department interconnected notes
        seeded_guests = (
            (
                await session.execute(
                    select(Guest)
                    .where(
                        Guest.client_id == cid,
                        Guest.outlet_id == oid,
                        Guest.phone.like("+91940100%"),
                    )
                    .order_by(Guest.id.asc())
                )
            )
            .scalars()
            .all()
        )

        # Map active in-house room numbers per guest for realistic interconnected notes
        active_res_rows = (
            await session.execute(
                select(Reservation, Room.room_number)
                .join(Room, Room.id == Reservation.room_id, isouter=True)
                .where(
                    Reservation.outlet_id == oid,
                    Reservation.idempotency_key.like("klp-res-%"),
                    Reservation.status == "CHECKED_IN",
                )
                .order_by(Reservation.id.asc())
            )
        ).all()
        active_room_by_guest: Dict[int, str] = {}
        for r_obj, r_num in active_res_rows:
            if r_num:
                active_room_by_guest[int(r_obj.guest_id)] = str(r_num)

        for idx, g in enumerate(seeded_guests, start=1):
            changed = False
            if g.id_verified and not g.id_document_url and g.id_number:
                g.id_document_url = f"https://demo-docs.tajkolhapur.invalid/kyc/{g.id_number.lower()}.pdf"
                counts["guests_kyc_url_added"] += 1
                changed = True

            notes_list = list(g.notes or [])
            existing_note_ids = {n.get("id") for n in notes_list if isinstance(n, dict)}
            in_house_rm = active_room_by_guest.get(int(g.id))

            # Add interconnected POS dining note for in-house & VIP/returning guests
            pos_note_id = f"klp-pos-note-{idx:04d}"
            if (in_house_rm or g.vip_status in ("VIP", "PLATINUM", "GOLD")) and pos_note_id not in existing_note_ids:
                notes_list.append(
                    {
                        "id": pos_note_id,
                        "author_name": "POS Captain (Sahyadri Dining)",
                        "text": (
                            f"Room #{in_house_rm} dining preference: Kolhapuri spice medium, fresh Solkadhi with dinner; room folio billing enabled."
                            if in_house_rm
                            else f"Repeat dining guest at {outlet.name}: prefers Pure Veg / Kolhapuri Thali & morning filter coffee."
                        ),
                        "outlet_id": int(oid),
                        "created_at": ist_dt(today - timedelta(days=idx % 12), 19, 30).isoformat(),
                    }
                )
                counts["guest_pos_notes_added"] += 1
                changed = True

            # Add interconnected Housekeeping note for in-house guests
            hk_note_id = f"klp-hk-note-{idx:04d}"
            if in_house_rm and hk_note_id not in existing_note_ids:
                notes_list.append(
                    {
                        "id": hk_note_id,
                        "author_name": hk_manager.name if hk_manager else "Housekeeping Desk",
                        "text": f"Room #{in_house_rm} stayover note: {g.special_preferences or 'Extra towels and evening turndown requested.'}",
                        "outlet_id": int(oid),
                        "created_at": ist_dt(today, 9, 45).isoformat(),
                    }
                )
                counts["guest_hk_notes_added"] += 1
                changed = True

            if changed:
                g.notes = notes_list

        # 2. Enrich active CHECKED_IN KLP reservations with realistic POS Room Service / Dining charges on their GuestFolio
        checked_in_res_ids = [int(r.id) for r, _ in active_res_rows]
        if checked_in_res_ids:
            folios = (
                (
                    await session.execute(
                        select(GuestFolio).where(
                            GuestFolio.outlet_id == oid,
                            GuestFolio.reservation_id.in_(checked_in_res_ids),
                        )
                    )
                )
                .scalars()
                .all()
            )
            folio_by_res_id = {int(f.reservation_id): f for f in folios}
            folio_ids = [int(f.id) for f in folios]

            existing_pos_refs = set(
                (
                    await session.execute(
                        select(FolioLineItem.service_ref_id).where(
                            FolioLineItem.folio_id.in_(folio_ids) if folio_ids else text("false"),
                            FolioLineItem.service_ref_id.like("POS-ORD-KLP-%"),
                        )
                    )
                )
                .scalars()
                .all()
            )

            for seq_idx, (res_obj, room_num) in enumerate(active_res_rows[:18], start=1):
                folio = folio_by_res_id.get(int(res_obj.id))
                if not folio or folio.status == "VOID":
                    continue
                pos_ref = f"POS-ORD-KLP-{seq_idx:04d}"
                if pos_ref in existing_pos_refs:
                    counts["pos_folio_charges_skipped"] += 1
                    continue

                cat, desc, unit_p, qty, tax_r = pos_menu_charges[(seq_idx - 1) % len(pos_menu_charges)]
                line_sub = money(unit_p * qty)
                line_tax = money(line_sub * tax_r / Decimal("100"))
                line_tot = money(line_sub + line_tax)

                session.add(
                    FolioLineItem(
                        client_id=cid,
                        outlet_id=oid,
                        folio_id=folio.id,
                        charge_category=cat,
                        description=f"{desc} [Room #{room_num} · {pos_ref}]" if room_num else f"{desc} [{pos_ref}]",
                        unit_price=unit_p,
                        quantity=qty,
                        tax_rate=tax_r,
                        tax_amount=line_tax,
                        total_amount=line_tot,
                        service_ref_id=pos_ref,
                        posted_by_user_id=actor_id,
                        posted_at=ist_dt(today, 12 + (seq_idx % 7), 15),
                    )
                )

                folio.subtotal = money(folio.subtotal) + line_sub
                folio.tax_total = money(folio.tax_total) + line_tax
                folio.grand_total = max(
                    Decimal("0.00"), money(folio.subtotal) + money(folio.tax_total) - money(folio.discount_amount)
                )
                folio.balance_due = max(Decimal("0.00"), money(folio.grand_total) - money(folio.paid_amount))
                if folio.balance_due > Decimal("0.00"):
                    folio.status = "OPEN"
                    folio.closed_at = None
                    folio.closed_by_user_id = None

                res_obj.tax_amount = money(folio.tax_total)
                res_obj.grand_total = money(folio.grand_total)

                session.add(
                    OperationalAuditLog(
                        client_id=cid,
                        outlet_id=oid,
                        action="POST_POS_CHARGE",
                        entity_type="FOLIO",
                        entity_id=folio.id,
                        new_state={
                            "service_ref_id": pos_ref,
                            "room_number": room_num,
                            "category": cat,
                            "total_amount": float(line_tot),
                            "balance_due": float(folio.balance_due),
                        },
                        notes=f"Posted POS charge {pos_ref} (₹{line_tot}) to Room #{room_num} folio",
                        performed_by_user_id=actor_id,
                    )
                )
                counts["pos_folio_charges_added"] += 1

        if dry_run:
            await session.rollback()
        else:
            await session.commit()

        return {
            "mode": "enrich_dry_run" if dry_run else "enriched",
            "client_id": cid,
            "outlet_id": oid,
            "outlet_name": outlet_name,
            "counts": dict(counts),
        }


async def _main_async(args: argparse.Namespace) -> int:
    try:
        if args.cleanup:
            async with AsyncSessionLocal() as s:
                if args.outlet_id is not None:
                    await cleanup_seeded_outlet_data(s, outlet_id=args.outlet_id)
                else:
                    await cleanup_kolhapur_hotel(s)
            return 0
        if args.enrich:
            target_oid = args.outlet_id if args.outlet_id is not None else 2
            report = await enrich_kolhapur_outlet(outlet_id=target_oid, dry_run=args.dry_run)
            import json

            print(json.dumps(report, indent=2, default=str))
            return 0
        if args.validate:
            report = await validate_kolhapur_hotel(outlet_id=args.outlet_id)
            import json

            print(json.dumps(report, indent=2, default=str))
            return 0 if report.get("valid") else 1
        summary = await seed_kolhapur_hotel(dry_run=args.dry_run, outlet_id=args.outlet_id)
        import json

        print(json.dumps(summary, indent=2, default=str))
        return 0
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed realistic demo data for Kolhapur Hotel (Tag: Kolhapur).")
    parser.add_argument(
        "--outlet-id",
        type=int,
        default=None,
        help="Seed safely into an existing outlet_id (e.g. 2 for Taj - Kolhapur) while preserving its existing data.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Simulate seeding and roll back without writing.")
    parser.add_argument(
        "--enrich",
        action="store_true",
        help="Idempotently enrich seeded Guests (KYC doc URLs + cross-dept notes) and active In-House Folios (POS charges).",
    )
    parser.add_argument(
        "--validate", action="store_true", help="Run full data integrity audit on the target Kolhapur hotel/outlet."
    )
    parser.add_argument(
        "--cleanup",
        action="store_true",
        help="Delete ONLY the standalone Kolhapur demo tenant (or ONLY KLP-seeded data when --outlet-id is passed).",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_main_async(args)))


if __name__ == "__main__":
    main()

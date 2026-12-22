import re
import secrets
from datetime import datetime, date, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0.00")

# Reservation statuses that hold physical room / category inventory.
ACTIVE_STAY_STATUSES = ("RESERVED", "CHECKED_IN")
TERMINAL_STATUSES = ("CHECKED_OUT", "CANCELLED", "NO_SHOW")
VALID_RESERVATION_STATUSES = ("RESERVED", "CHECKED_IN", "CHECKED_OUT", "CANCELLED", "NO_SHOW", "WAITLISTED")
VALID_BOOKING_SOURCES = (
    "WALKIN",
    "DIRECT",
    "WHATSAPP",
    "WEBSITE",
    "OTHER",
    "BOOKING_COM",
    "MMT",
    "GOIBIBO",
    "AGODA",
    "AIRBNB",
)

# Room statuses (single source of truth). "OOO" is a legacy alias of MAINTENANCE.
ROOM_STATUS_AVAILABLE = "AVAILABLE"
ROOM_STATUS_OCCUPIED = "OCCUPIED"
ROOM_STATUS_CLEANING = "CLEANING"
ROOM_STATUS_MAINTENANCE = "MAINTENANCE"
ROOM_BLOCKED_STATUSES = ("MAINTENANCE", "OOO")
# Rooms that may NOT receive a guest right now (check-in / in-house room move).
ROOM_NOT_READY_STATUSES = ("MAINTENANCE", "OOO", "OCCUPIED", "CLEANING")

# Roles allowed to override a guest blacklist warning (see business decision log).
BLACKLIST_OVERRIDE_ROLES = ("OWNER", "MANAGER")


class BookingError(ValueError):
    """Business-rule violation with a stable machine-readable code."""

    def __init__(self, message: str, code: str = "BOOKING_RULE_VIOLATION"):
        super().__init__(message)
        self.code = code


_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I ambiguity


def generate_random_code(prefix: str, length: int = 8) -> str:
    """Human-readable reference like RES-2026-K7PQ2M9X using a CSPRNG (~1.1e12 combinations)."""
    body = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(length))
    return f"{prefix}-{utc_now().year}-{body}"


async def generate_unique_code(
    session: AsyncSession, column: Any, outlet_column: Any, outlet_id: int, prefix: str, attempts: int = 8
) -> str:
    """Generates a code that does not already exist for the outlet (DB unique constraint is the final guard)."""
    for _ in range(attempts):
        code = generate_random_code(prefix)
        exists = (
            await session.execute(select(column).where(column == code, outlet_column == outlet_id).limit(1))
        ).first()
        if not exists:
            return code
    raise BookingError("Could not generate a unique reference code. Please retry.", "CODE_GENERATION_FAILED")


def utc_now() -> datetime:
    """Timezone-aware UTC timestamp for event times."""
    return datetime.now(timezone.utc)


def business_today() -> date:
    """Hotel business date in the configured property timezone (server local date if unset)."""
    tz_name = settings.PROPERTY_TIMEZONE
    if tz_name:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo(tz_name)).date()
    return date.today()


def to_business_date(ts: datetime) -> date:
    tz_name = settings.PROPERTY_TIMEZONE
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    if tz_name:
        from zoneinfo import ZoneInfo

        return ts.astimezone(ZoneInfo(tz_name)).date()
    return ts.astimezone().date()


def money(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def calculate_gst_tax_rate(nightly_rate: Decimal) -> Decimal:
    """Computes Indian GST default: 5% for <= 7,500/night; 18% for > 7,500/night."""
    if Decimal(str(nightly_rate)) > Decimal("7500.00"):
        return Decimal("18.00")
    return Decimal("5.00")


def compute_room_charges(
    rate_per_night: Any,
    nights: int,
    tax_rate_override: Optional[Decimal] = None,
) -> Tuple[Decimal, Decimal, Decimal, Decimal]:
    """Authoritative tariff math: returns (total_room_charges, tax_rate, tax_amount, grand_total), ROUND_HALF_UP."""
    rate = money(rate_per_night)
    total = money(rate * nights)
    tax_rate = money(tax_rate_override) if tax_rate_override is not None else calculate_gst_tax_rate(rate)
    tax = money(total * tax_rate / Decimal("100"))
    return total, tax_rate, tax, money(total + tax)


_PLACEHOLDER_NATIONAL = {"9900000000", "0000000000", "1234567890", "9999999999", "9876543210"}


def validate_guest_phone(raw: Optional[str]) -> str:
    """Mandatory, structurally valid, non-placeholder phone number. Returns trimmed value."""
    phone = (raw or "").strip()
    if not phone:
        raise BookingError("Guest phone number is required.", "PHONE_REQUIRED")
    if not re.fullmatch(r"\+?[0-9][0-9 ()\-]{5,22}", phone):
        raise BookingError("Guest phone number format is invalid.", "PHONE_INVALID")
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 8 or len(digits) > 15:
        raise BookingError("Guest phone number must contain 8 to 15 digits.", "PHONE_INVALID")
    if len(set(digits)) == 1 or len(set(digits[-10:])) == 1 or digits[-10:] in _PLACEHOLDER_NATIONAL:
        raise BookingError(
            "Placeholder phone numbers are not allowed. Enter the guest's real number.", "PHONE_PLACEHOLDER"
        )
    return phone


async def ensure_target_audience_columns(session: AsyncSession) -> None:
    """Deprecated no-op. Columns are now managed by Alembic migration f2a3b4c5d6e7 (BUG-21)."""
    return None

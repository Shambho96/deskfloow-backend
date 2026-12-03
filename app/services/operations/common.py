import random
import string
from datetime import datetime
from decimal import Decimal
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text


def generate_random_code(prefix: str, length: int = 5) -> str:
    """Generates human-readable reference codes like RES-2026-9281."""
    digits = "".join(random.choices(string.digits, k=length))
    year = datetime.utcnow().year
    return f"{prefix}-{year}-{digits}"


def calculate_gst_tax_rate(nightly_rate: Decimal) -> Decimal:
    """Computes Indian GST: 12% for < 7,500/night; 18% for >= 7,500/night."""
    if nightly_rate >= Decimal("7500.00"):
        return Decimal("18.00")
    return Decimal("12.00")


_target_audience_columns_verified = False


async def ensure_target_audience_columns(session: AsyncSession) -> None:
    """Ensures purpose_of_visit and reservation_notes exist on reservations and guests tables in DB."""
    global _target_audience_columns_verified
    if _target_audience_columns_verified:
        return
    try:
        from app.db.session import engine

        async with engine.begin() as conn:
            await conn.execute(text("ALTER TABLE reservations ADD COLUMN IF NOT EXISTS purpose_of_visit VARCHAR(50);"))
            await conn.execute(text("ALTER TABLE reservations ADD COLUMN IF NOT EXISTS reservation_notes TEXT;"))
            await conn.execute(text("ALTER TABLE guests ADD COLUMN IF NOT EXISTS purpose_of_visit VARCHAR(50);"))
        _target_audience_columns_verified = True
    except Exception:
        pass

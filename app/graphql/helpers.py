from datetime import date, datetime
from typing import List, Optional, Set
from strawberry.types import Info
from app.core.context import UserContext
from app.schemas.user_schemas import UserMemberResponse
from app.graphql.types.user_types import UserType


def get_auth_context(info: Info) -> UserContext:
    """Extracts and verifies authenticated UserContext from GraphQL request info."""
    user = getattr(info.context, "user", None) if info.context else None
    if not user:
        raise Exception("Authentication required. Please log in.")
    return user


def allowed_outlet_set(ctx: UserContext) -> Set[int]:
    """Returns the set of authorized outlet IDs for the current user."""
    outlets = {int(x) for x in (ctx.allowed_outlets or [])}
    if ctx.outlet_id is not None:
        outlets.add(int(ctx.outlet_id))
    return outlets


def resolve_authorized_outlet(ctx: UserContext, outlet_id: Optional[int] = None) -> int:
    """Resolves a single outlet ID and verifies non-owner access."""
    resolved = int(outlet_id) if outlet_id is not None else int(ctx.outlet_id)
    if not ctx.is_owner and resolved not in allowed_outlet_set(ctx):
        raise Exception(f"Unauthorized: You do not have permission for outlet #{resolved}.")
    return resolved


def require_admin_role(ctx: UserContext) -> None:
    """Requires OWNER or MANAGER role for administrative mutations."""
    if str(ctx.role or "").upper() not in ("OWNER", "MANAGER"):
        raise Exception("Unauthorized: Manager or Owner role required.")


def resolve_authorized_outlets(ctx: UserContext, outlet_ids: Optional[List[int]] = None) -> List[int]:
    """Resolves a list of outlet IDs and verifies non-owner access for every ID."""
    resolved = [int(x) for x in outlet_ids] if outlet_ids else ([int(ctx.outlet_id)] if ctx.outlet_id else [])
    if not resolved:
        raise Exception("Outlet context is required.")
    if not ctx.is_owner:
        allowed = allowed_outlet_set(ctx)
        for oid in resolved:
            if oid not in allowed:
                raise Exception(f"Unauthorized: You do not have permission for outlet #{oid}.")
    return resolved


def parse_iso_date(value: Optional[str], field_name: str = "date") -> Optional[date]:
    """Parses a YYYY-MM-DD string safely, raising a clean ValueError on invalid input."""
    if value is None or not str(value).strip():
        return None
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"Invalid {field_name} format '{value}'. Expected YYYY-MM-DD.") from exc


def require_iso_date(value: Optional[str], field_name: str = "date") -> date:
    parsed = parse_iso_date(value, field_name)
    if parsed is None:
        raise ValueError(f"{field_name} is required (YYYY-MM-DD).")
    return parsed


_CONSTRAINT_MESSAGES = {
    "excl_reservations_room_daterange": ("ROOM_UNAVAILABLE", "This room is already booked for the selected dates."),
    "uq_reservation_code_outlet": ("CODE_COLLISION", "Reference code collision. Please retry."),
    "uq_folio_number_outlet": ("CODE_COLLISION", "Reference code collision. Please retry."),
    "uq_reservation_idempotency": ("DUPLICATE_REQUEST", "This booking request was already submitted."),
    "uq_payment_idempotency": ("DUPLICATE_REQUEST", "This payment was already recorded."),
    "uq_guests_client_phone": ("DUPLICATE_PHONE", "Another guest profile already uses this phone number."),
    "chk_reservation_dates": ("INVALID_DATES", "Check-out date must be after check-in date."),
    "chk_reservation_guest_counts": (
        "INVALID_GUEST_COUNT",
        "At least one adult is required and children cannot be negative.",
    ),
    "chk_folio_payment_amount_positive": ("INVALID_AMOUNT", "Payment amount must be greater than zero."),
}


def map_booking_exception(exc: Exception) -> Exception:
    """Translates service / database exceptions into clean GraphQL errors (RISK-08)."""
    from graphql import GraphQLError
    from sqlalchemy.exc import IntegrityError, DBAPIError

    if isinstance(exc, GraphQLError):
        return exc
    code = getattr(exc, "code", None)
    if code:
        return GraphQLError(str(exc), extensions={"code": code})
    if isinstance(exc, (IntegrityError, DBAPIError)):
        text = str(getattr(exc, "orig", exc))
        for name, (c, msg) in _CONSTRAINT_MESSAGES.items():
            if name in text:
                return GraphQLError(msg, extensions={"code": c})
        return GraphQLError(
            "The operation conflicts with existing data. Please refresh and retry.",
            extensions={"code": "DATA_CONFLICT"},
        )
    if isinstance(exc, ValueError):
        return GraphQLError(str(exc), extensions={"code": "VALIDATION_ERROR"})
    return exc


def booking_errors(fn):
    """Resolver decorator applying map_booking_exception."""
    import functools

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - re-raised after mapping
            mapped = map_booking_exception(exc)
            if mapped is exc:
                raise
            raise mapped from exc

    return wrapper


def map_member_to_user_type(res: UserMemberResponse) -> UserType:
    """Maps UserMemberResponse Pydantic model to Strawberry UserType."""
    return UserType(
        id=int(res.id),
        name=res.name,
        email=res.email,
        phone=res.phone or "",
        role=res.role,
        client_id=int(res.client_id),
        can_login=res.can_login,
        is_active=res.is_active,
        assigned_outlet_ids=[int(x) for x in res.assigned_outlet_ids],
        created_at=res.created_at.isoformat() if hasattr(res.created_at, "isoformat") else str(res.created_at),
    )

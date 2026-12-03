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

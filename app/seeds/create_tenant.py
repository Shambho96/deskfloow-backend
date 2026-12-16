"""Bootstrap CLI script to create a Client, Outlet, User, and Primary Mapping.

Usage (from HRM-backend/):
    # Non-interactive with all flags:
    python -m app.seeds.create_tenant \
      --client-name "Taj Hospitality" \
      --outlet-name "Taj - Kolhapur" \
      --city "Kolhapur" \
      --outlet-phone "+912312650100" \
      --user-name "Prasanna Gaikwad" \
      --email "prasanna@tajhotel.com" \
      --password "YourStrongPassword" \
      --role OWNER

    # Interactive mode (prompts for any missing values; password uses hidden input):
    python -m app.seeds.create_tenant
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
from typing import Optional

from sqlalchemy import func, select

# Ensure Windows env DEBUG=WARN doesn't break pydantic boolean parsing when invoked directly
if os.environ.get("DEBUG", "").lower() not in ("", "true", "false", "1", "0"):
    os.environ.pop("DEBUG", None)

from app.core.security import encrypt_phone, hash_password, hash_phone_blind  # noqa: E402
from app.db.session import AsyncSessionLocal, engine  # noqa: E402
from app.models.client import Client  # noqa: E402
from app.models.mapping import UserClientOutletMapping  # noqa: E402
from app.models.outlet import Outlet  # noqa: E402
from app.models.user import User  # noqa: E402

VALID_ROLES = ("OWNER", "MANAGER", "STAFF")


def _prompt_if_missing(value: Optional[str], label: str, required: bool = True) -> str:
    """Prompt interactively when a CLI argument was not supplied."""
    if value is not None and value.strip():
        return value.strip()
    while True:
        entered = input(f"{label}: ").strip()
        if entered or not required:
            return entered
        print(f"  {label} is required.")


def _prompt_password_if_missing(password: Optional[str]) -> str:
    """Read password from CLI flag or securely via getpass."""
    if password is not None:
        if len(password) < 6:
            raise ValueError("Password must be at least 6 characters.")
        return password

    while True:
        pwd = getpass.getpass("User Password (min 6 chars): ")
        if len(pwd) < 6:
            print("  Password must be at least 6 characters.")
            continue
        confirm = getpass.getpass("Confirm Password: ")
        if pwd != confirm:
            print("  Passwords do not match. Try again.")
            continue
        return pwd


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments for tenant bootstrap."""
    parser = argparse.ArgumentParser(
        description="Create a Client, Outlet, User, and UserClientOutletMapping in DeskFloow."
    )
    parser.add_argument("--client-id", type=int, default=None, help="Existing client ID (skips creating a new client).")
    parser.add_argument("--client-name", type=str, default=None, help="Client / organization name.")
    parser.add_argument("--outlet-name", type=str, default=None, help="Outlet / property name.")
    parser.add_argument("--city", type=str, default=None, help="Outlet city.")
    parser.add_argument("--outlet-phone", type=str, default=None, help="Optional outlet phone number.")
    parser.add_argument("--user-name", type=str, default=None, help="User full name.")
    parser.add_argument("--email", type=str, default=None, help="User login email (must be unique for new user).")
    parser.add_argument("--password", type=str, default=None, help="User login password (min 6 chars).")
    parser.add_argument("--user-phone", type=str, default=None, help="Optional user phone for operational WhatsApp.")
    parser.add_argument(
        "--existing-user-email",
        type=str,
        default=None,
        help="Link an existing user (by email) to the new outlet instead of creating a new user.",
    )
    parser.add_argument(
        "--outlet-only",
        action="store_true",
        help="Create only the Client (if new) and Outlet without creating or mapping a user.",
    )
    parser.add_argument(
        "--all-outlets",
        action="store_true",
        help="Map the user to ALL existing outlets under the client (skips --outlet-name/--city).",
    )
    parser.add_argument(
        "--role",
        type=str,
        default="OWNER",
        choices=VALID_ROLES,
        help="User role (default: OWNER).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Validate and simulate without committing to DB.")
    return parser.parse_args()


async def create_tenant(args: argparse.Namespace) -> None:
    """Create Client, Outlet(s), User, and Mapping(s) inside a single atomic transaction."""
    client_name = None if args.client_id else _prompt_if_missing(args.client_name, "Client Name")
    outlet_name = None if args.all_outlets else _prompt_if_missing(args.outlet_name, "Outlet Name")
    city = None if args.all_outlets else _prompt_if_missing(args.city, "City")
    outlet_phone = None
    if not args.all_outlets:
        outlet_phone = (
            args.outlet_phone.strip()
            if args.outlet_phone is not None
            else (_prompt_if_missing(None, "Outlet Phone (optional)", required=False) or None)
        )

    existing_user_email = args.existing_user_email.strip().lower() if args.existing_user_email else None
    create_new_user = not args.outlet_only and existing_user_email is None

    user_name = _prompt_if_missing(args.user_name, "User Full Name") if create_new_user else None
    email = _prompt_if_missing(args.email, "User Email").lower() if create_new_user else None
    if email is not None and "@" not in email:
        raise ValueError(f"Invalid email address: {email}")
    password = _prompt_password_if_missing(args.password) if create_new_user else None
    user_phone = args.user_phone.strip() if args.user_phone else None

    async with AsyncSessionLocal() as db:
        try:
            if create_new_user and email is not None:
                dup_user = await db.scalar(select(User).where(func.lower(User.email) == email))
                if dup_user is not None:
                    raise ValueError(f"A user with email '{email}' already exists (user_id={dup_user.id}).")

            if args.client_id is not None:
                client = await db.get(Client, args.client_id)
                if client is None:
                    raise ValueError(f"Client id={args.client_id} was not found.")
                client_status = "existing"
            else:
                client = await db.scalar(select(Client).where(func.lower(Client.name) == client_name.lower()))
                if client is None:
                    client = Client(name=client_name, is_active=True)
                    db.add(client)
                    await db.flush()
                    client_status = "created"
                else:
                    client_status = "existing"

            target_outlets: list[tuple[Outlet, str]] = []
            if args.all_outlets:
                existing_outlets = list(
                    (await db.scalars(select(Outlet).where(Outlet.client_id == client.id).order_by(Outlet.id))).all()
                )
                if not existing_outlets:
                    raise ValueError(f"No outlets found for client_id={client.id} ('{client.name}').")
                target_outlets = [(o, "existing") for o in existing_outlets]
            else:
                outlet = await db.scalar(
                    select(Outlet).where(
                        Outlet.client_id == client.id,
                        func.lower(Outlet.name) == outlet_name.lower(),
                    )
                )
                if outlet is None:
                    outlet = Outlet(
                        client_id=client.id,
                        name=outlet_name,
                        city=city,
                        phone=outlet_phone,
                        is_active=True,
                    )
                    db.add(outlet)
                    await db.flush()
                    target_outlets = [(outlet, "created")]
                else:
                    target_outlets = [(outlet, "existing")]

            user: Optional[User] = None
            mappings: list[UserClientOutletMapping] = []
            user_status = "skipped"

            if create_new_user and email is not None and user_name is not None and password is not None:
                user = User(
                    client_id=client.id,
                    name=user_name,
                    email=email,
                    password_hash=hash_password(password),
                    phone_encrypted=encrypt_phone(user_phone) if user_phone else None,
                    phone_hash=hash_phone_blind(user_phone) if user_phone else None,
                    role=args.role,
                    is_active=True,
                    can_login=True,
                )
                db.add(user)
                await db.flush()
                user_status = "created"
            elif existing_user_email is not None:
                user = await db.scalar(select(User).where(func.lower(User.email) == existing_user_email))
                if user is None:
                    raise ValueError(f"Existing user '{existing_user_email}' not found.")
                if user.client_id != client.id:
                    raise ValueError(
                        f"User '{existing_user_email}' belongs to client_id={user.client_id}, not {client.id}."
                    )
                user_status = "existing"

            if user is not None:
                has_primary = (
                    await db.scalar(
                        select(UserClientOutletMapping.id).where(
                            UserClientOutletMapping.user_id == user.id,
                            UserClientOutletMapping.is_primary.is_(True),
                        )
                    )
                    is not None
                )
                for idx, (outlet_obj, _) in enumerate(target_outlets):
                    mapping = await db.scalar(
                        select(UserClientOutletMapping).where(
                            UserClientOutletMapping.user_id == user.id,
                            UserClientOutletMapping.outlet_id == outlet_obj.id,
                        )
                    )
                    if mapping is None:
                        make_primary = not has_primary and idx == 0
                        mapping = UserClientOutletMapping(
                            user_id=user.id,
                            client_id=client.id,
                            outlet_id=outlet_obj.id,
                            is_primary=make_primary,
                        )
                        if make_primary:
                            has_primary = True
                        db.add(mapping)
                        await db.flush()
                    mappings.append(mapping)

            if args.dry_run:
                await db.rollback()
                print("[DRY RUN] Rolled back. No changes committed.")
            else:
                await db.commit()
                print("[SUCCESS] Tenant bootstrap committed.")

            lines = [f"  Client  ({client_status}): id={client.id}, name='{client.name}'"]
            for outlet_obj, outlet_status in target_outlets:
                lines.append(
                    f"  Outlet  ({outlet_status}): id={outlet_obj.id}, name='{outlet_obj.name}', city='{outlet_obj.city}'"
                )
            if user is not None:
                lines.append(f"  User    ({user_status}): id={user.id}, email='{user.email}', role='{user.role}'")
                for m in mappings:
                    lines.append(f"  Mapping (active):   id={m.id}, outlet_id={m.outlet_id}, is_primary={m.is_primary}")
            print("\n".join(lines))
        except Exception:
            await db.rollback()
            raise


async def main() -> None:
    args = parse_args()
    try:
        await create_tenant(args)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)

from decimal import Decimal
from typing import Optional, Dict, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.reservation import Reservation
from app.models.folio import GuestFolio, FolioLineItem, FolioPayment
from app.models.audit_log import OperationalAuditLog
from app.services.idempotency_service import check_or_lock_idempotency, finalize_idempotency
from app.services.operations.common import BookingError, ZERO, generate_random_code, money, utc_now

# Manual payment recording only: staff collect money outside the PMS and record method + amount.
VALID_PAYMENT_METHODS = ("CASH", "UPI_QR", "CREDIT_CARD", "DEBIT_CARD", "BANK_TRANSFER")
VALID_CHARGE_CATEGORIES = ("FOOD_BEVERAGE", "MINIBAR", "LAUNDRY", "SPA", "ROOM_CHARGE", "MISC", "OTHER")


async def settle_folio_payment(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    user_id: Optional[int],
    data: Dict[str, Any],
    *,
    _commit: bool = True,
) -> FolioPayment:
    """Records a manually collected payment (partial or full) against an OPEN folio. Never checks the guest out."""
    idempotency_key = data.get("idempotency_key")
    saved, is_new = await check_or_lock_idempotency(
        session, client_id, outlet_id, idempotency_key, "settleFolioPayment", data
    )
    if not is_new and saved is not None and saved.get("payment_id"):
        existing = await session.get(FolioPayment, saved["payment_id"])
        if existing:
            return existing

    method = str(data.get("payment_method") or "").upper()
    if method not in VALID_PAYMENT_METHODS:
        raise BookingError("Select a valid payment method.", "INVALID_PAYMENT_METHOD")
    try:
        amount = money(data["amount"])
    except Exception:
        raise BookingError("Enter a valid payment amount.", "INVALID_AMOUNT")
    if amount <= ZERO:
        raise BookingError("Payment amount must be greater than zero.", "INVALID_AMOUNT")

    # Lock order: Reservation -> Folio
    folio_row = (
        await session.execute(
            select(GuestFolio.reservation_id, GuestFolio.client_id, GuestFolio.outlet_id).where(
                GuestFolio.id == data["folio_id"]
            )
        )
    ).first()
    if not folio_row or folio_row.client_id != client_id or folio_row.outlet_id != outlet_id:
        raise BookingError("Folio not found.", "FOLIO_NOT_FOUND")
    res = (
        (await session.execute(select(Reservation).where(Reservation.id == folio_row.reservation_id).with_for_update()))
        .scalars()
        .first()
    )
    folio = (
        (await session.execute(select(GuestFolio).where(GuestFolio.id == data["folio_id"]).with_for_update()))
        .scalars()
        .first()
    )

    if res and res.status in ("CANCELLED", "NO_SHOW"):
        raise BookingError(f"Cannot record a payment on a {res.status.lower()} reservation.", "INVALID_STATUS")
    if folio.status != "OPEN":
        raise BookingError(f"Folio is {folio.status.lower()}; no payment is due.", "FOLIO_NOT_OPEN")
    balance = max(ZERO, money(folio.grand_total) - money(folio.paid_amount))
    if balance <= ZERO:
        raise BookingError("Folio has no outstanding balance.", "NO_BALANCE_DUE")
    if amount > balance:
        raise BookingError(f"Payment amount (₹{amount}) exceeds remaining balance due (₹{balance}).", "OVERPAYMENT")

    receipt_number = generate_random_code("RCP")
    payment = FolioPayment(
        client_id=client_id,
        outlet_id=outlet_id,
        folio_id=folio.id,
        amount=amount,
        payment_method=method,
        transaction_ref=None,
        receipt_number=receipt_number,
        idempotency_key=idempotency_key,
        received_by_user_id=user_id,
        payment_date=utc_now(),
    )
    session.add(payment)

    folio.paid_amount = money(folio.paid_amount) + amount
    folio.balance_due = max(ZERO, money(folio.grand_total) - money(folio.paid_amount))
    if folio.balance_due == ZERO:
        folio.status = "SETTLED"
        folio.closed_at = utc_now()
        folio.closed_by_user_id = user_id
    if res:
        res.paid_amount = money(res.paid_amount) + amount

    await session.flush()
    await finalize_idempotency(
        session,
        client_id,
        idempotency_key,
        200,
        {"payment_id": payment.id, "receipt_number": receipt_number, "balance_due": float(folio.balance_due)},
    )
    session.add(
        OperationalAuditLog(
            client_id=client_id,
            outlet_id=outlet_id,
            action="SETTLE_PAYMENT",
            entity_type="FOLIO",
            entity_id=folio.id,
            new_state={
                "amount": float(amount),
                "method": method,
                "receipt": receipt_number,
                "balance_due": float(folio.balance_due),
                "reservation_id": folio.reservation_id,
            },
            notes=f"Recorded {method} payment of ₹{amount} (Receipt: {receipt_number})",
            performed_by_user_id=user_id,
        )
    )
    if _commit:
        await session.commit()
    else:
        await session.flush()
    return payment


async def add_folio_charge(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    user_id: Optional[int],
    data: Dict[str, Any],
    *,
    _commit: bool = True,
) -> FolioLineItem:
    """Posts an itemized ancillary or POS charge onto an active guest folio and recalculates totals."""
    category = str(data.get("charge_category") or "FOOD_BEVERAGE").upper()
    if category not in VALID_CHARGE_CATEGORIES:
        raise BookingError("Invalid folio charge category.", "INVALID_CHARGE_CATEGORY")

    description = str(data.get("description") or "").strip()
    if not description:
        raise BookingError("Charge description is required.", "INVALID_DESCRIPTION")

    try:
        unit_price = money(data["unit_price"])
        quantity = int(data.get("quantity") or 1)
        explicit_tax = data.get("tax_rate")
        tax_rate = money(explicit_tax) if explicit_tax is not None else Decimal("5.00")
    except Exception:
        raise BookingError("Enter valid charge amount, quantity, and tax rate.", "INVALID_AMOUNT")

    if unit_price <= ZERO or quantity < 1 or tax_rate < ZERO:
        raise BookingError("Charge price and quantity must be positive.", "INVALID_AMOUNT")

    folio_row = (
        await session.execute(
            select(GuestFolio.reservation_id, GuestFolio.client_id, GuestFolio.outlet_id).where(
                GuestFolio.id == data["folio_id"]
            )
        )
    ).first()
    if not folio_row or folio_row.client_id != client_id or folio_row.outlet_id != outlet_id:
        raise BookingError("Folio not found.", "FOLIO_NOT_FOUND")

    from app.services.tax_service import is_outlet_tax_inclusive, resolve_gst_rate

    if explicit_tax is None:
        tax_rate = await resolve_gst_rate(session, int(folio_row.outlet_id), category, unit_price)
    tax_inclusive = await is_outlet_tax_inclusive(session, int(folio_row.outlet_id))

    res = (
        (await session.execute(select(Reservation).where(Reservation.id == folio_row.reservation_id).with_for_update()))
        .scalars()
        .first()
    )
    folio = (
        (await session.execute(select(GuestFolio).where(GuestFolio.id == data["folio_id"]).with_for_update()))
        .scalars()
        .first()
    )

    if res and res.status in ("CANCELLED", "NO_SHOW"):
        raise BookingError(f"Cannot post charges to a {res.status.lower()} reservation.", "INVALID_STATUS")
    if folio.status in ("VOID", "CANCELLED"):
        raise BookingError(f"Cannot post charges to a {folio.status.lower()} folio.", "FOLIO_VOID")

    gross_sub = money(unit_price * quantity)
    if tax_inclusive and tax_rate > ZERO:
        line_sub = money(gross_sub * Decimal("100") / (Decimal("100") + tax_rate))
        tax_amount = money(gross_sub - line_sub)
        total_amount = gross_sub
    else:
        line_sub = gross_sub
        tax_amount = money(line_sub * tax_rate / Decimal("100"))
        total_amount = money(line_sub + tax_amount)
    service_ref_id = str(data.get("service_ref_id") or "").strip() or None

    item = FolioLineItem(
        client_id=client_id,
        outlet_id=outlet_id,
        folio_id=folio.id,
        charge_category=category,
        description=description,
        unit_price=unit_price,
        quantity=quantity,
        tax_rate=tax_rate,
        tax_amount=tax_amount,
        total_amount=total_amount,
        service_ref_id=service_ref_id,
        posted_by_user_id=user_id,
        posted_at=utc_now(),
    )
    session.add(item)

    folio.subtotal = money(folio.subtotal) + line_sub
    folio.tax_total = money(folio.tax_total) + tax_amount
    folio.grand_total = max(ZERO, money(folio.subtotal) + money(folio.tax_total) - money(folio.discount_amount))
    folio.balance_due = max(ZERO, money(folio.grand_total) - money(folio.paid_amount))
    if folio.balance_due > ZERO:
        folio.status = "OPEN"
        folio.closed_at = None
        folio.closed_by_user_id = None

    if res:
        res.tax_amount = money(folio.tax_total)
        res.grand_total = money(folio.grand_total)

    await session.flush()
    session.add(
        OperationalAuditLog(
            client_id=client_id,
            outlet_id=outlet_id,
            action="POST_POS_CHARGE",
            entity_type="FOLIO",
            entity_id=folio.id,
            new_state={
                "line_item_id": int(item.id),
                "category": category,
                "description": description,
                "total_amount": float(total_amount),
                "service_ref_id": service_ref_id,
                "balance_due": float(folio.balance_due),
            },
            notes=f"Posted {category} charge of ₹{total_amount} ({description})",
            performed_by_user_id=user_id,
        )
    )
    if _commit:
        await session.commit()
    else:
        await session.flush()
    return item

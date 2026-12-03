from decimal import Decimal
from typing import Optional, Dict, Any
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.reservation import Reservation
from app.models.folio import GuestFolio, FolioPayment
from app.models.audit_log import OperationalAuditLog
from app.services.idempotency_service import (
    check_or_lock_idempotency,
    finalize_idempotency,
)
from app.services.operations.common import generate_random_code


async def settle_folio_payment(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    user_id: Optional[int],
    data: Dict[str, Any],
) -> FolioPayment:
    """Records folio payment with idempotency protection and updates balance due."""
    idempotency_key = data.get("idempotency_key")
    saved_response, is_new = await check_or_lock_idempotency(
        session, client_id, outlet_id, idempotency_key, "settleFolioPayment", data
    )
    if not is_new and saved_response is not None:
        p_id = saved_response.get("payment_id")
        existing = await session.get(FolioPayment, p_id)
        if existing:
            return existing

    folio_id = data["folio_id"]
    folio_stmt = select(GuestFolio).where(GuestFolio.id == folio_id).with_for_update()
    folio = (await session.execute(folio_stmt)).scalars().first()
    if not folio or folio.client_id != client_id or folio.outlet_id != outlet_id:
        raise ValueError("Folio not found.")

    if folio.status == "VOID":
        raise ValueError("Cannot record payment on a voided folio.")
    if folio.status == "SETTLED" or folio.balance_due <= Decimal("0.00"):
        raise ValueError("Folio is already settled.")

    amount = Decimal(str(data["amount"]))
    if amount <= Decimal("0.00"):
        raise ValueError("Payment amount must be greater than zero.")
    if amount > folio.balance_due:
        raise ValueError(f"Payment amount (₹{amount}) exceeds remaining balance due (₹{folio.balance_due}).")

    receipt_number = generate_random_code("RCP")

    payment = FolioPayment(
        client_id=client_id,
        outlet_id=outlet_id,
        folio_id=folio.id,
        amount=amount,
        payment_method=data.get("payment_method", "CASH").upper(),
        transaction_ref=data.get("transaction_ref"),
        receipt_number=receipt_number,
        idempotency_key=idempotency_key,
        received_by_user_id=user_id,
    )
    session.add(payment)

    folio.paid_amount += amount
    folio.balance_due = max(Decimal("0.00"), folio.grand_total - folio.paid_amount)
    if folio.balance_due == Decimal("0.00"):
        folio.status = "SETTLED"

    # Update parent reservation paid_amount under row lock
    res_stmt = select(Reservation).where(Reservation.id == folio.reservation_id).with_for_update()
    res = (await session.execute(res_stmt)).scalars().first()
    if res:
        res.paid_amount += amount

    await session.flush()

    await finalize_idempotency(
        session,
        client_id,
        idempotency_key,
        200,
        {
            "payment_id": payment.id,
            "receipt_number": payment.receipt_number,
            "balance_due": float(folio.balance_due),
        },
    )

    audit = OperationalAuditLog(
        client_id=client_id,
        outlet_id=outlet_id,
        action="SETTLE_PAYMENT",
        entity_type="FOLIO",
        entity_id=folio.id,
        notes=f"Recorded {payment.payment_method} payment of ₹{amount} (Receipt: {receipt_number})",
        performed_by_user_id=user_id,
    )
    session.add(audit)
    await session.commit()
    return payment

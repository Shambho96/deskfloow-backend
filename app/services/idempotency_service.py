import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, delete, update
from sqlalchemy.exc import IntegrityError
from app.models.idempotency import IdempotencyKey


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    """SQLite returns naive datetimes; PostgreSQL TIMESTAMPTZ returns aware ones. Normalize to aware UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


async def purge_expired_idempotency_keys(session: AsyncSession) -> int:
    """Deletes expired, completed/failed idempotency records (RISK-07 cleanup). Returns rows removed."""
    result = await session.execute(
        delete(IdempotencyKey).where(
            IdempotencyKey.expires_at < _utc_now(),
            IdempotencyKey.status.in_(["COMPLETED", "FAILED"]),
        )
    )
    await session.commit()
    return int(result.rowcount or 0)


def compute_payload_hash(payload: Any) -> str:
    """Computes a deterministic SHA-256 hash of incoming JSON payload."""
    if isinstance(payload, dict):
        serialized = json.dumps(payload, sort_keys=True, default=str)
    else:
        serialized = str(payload)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


async def check_or_lock_idempotency(
    session: AsyncSession,
    client_id: int,
    outlet_id: int,
    key: Optional[str],
    endpoint: str,
    payload: Any,
) -> Tuple[Optional[dict], bool]:
    """
    Checks if an idempotency key already exists.
    Returns:
        (saved_response_dict, is_new_execution)
    Raises:
        ValueError if request payload hash does not match original request.
        RuntimeError if previous request with same key is currently 'PROCESSING'.
    """
    if not key or not key.strip():
        return None, True

    current_hash = compute_payload_hash(payload)

    stmt = select(IdempotencyKey).where(
        and_(
            IdempotencyKey.client_id == client_id,
            IdempotencyKey.idempotency_key == key.strip(),
        )
    )
    result = await session.execute(stmt)
    record = result.scalars().first()

    if not record:
        # Use savepoint to handle concurrent identical inserts gracefully
        try:
            async with session.begin_nested():
                new_record = IdempotencyKey(
                    client_id=client_id,
                    outlet_id=outlet_id,
                    idempotency_key=key.strip(),
                    endpoint=endpoint,
                    request_hash=current_hash,
                    status="PROCESSING",
                    expires_at=_utc_now() + timedelta(hours=48),
                )
                session.add(new_record)
                await session.flush()
            return None, True
        except IntegrityError:
            result = await session.execute(stmt)
            record = result.scalars().first()
            if not record:
                raise RuntimeError(f"An identical request with key '{key}' is currently being processed. Please wait.")

    if record.expires_at and _aware(record.expires_at) < _utc_now():
        record.endpoint = endpoint
        record.request_hash = current_hash
        record.status = "PROCESSING"
        record.response_body = None
        record.expires_at = _utc_now() + timedelta(hours=48)
        await session.flush()
        return None, True

    # Validate endpoint & payload integrity
    if record.endpoint != endpoint or record.request_hash != current_hash:
        raise ValueError(f"Idempotency Key '{key}' was previously used with a different request payload.")

    if record.status == "PROCESSING":
        raise RuntimeError(f"An identical request with key '{key}' is currently being processed. Please wait.")

    # Return cached response
    return record.response_body, False


async def finalize_idempotency(
    session: AsyncSession,
    client_id: int,
    key: Optional[str],
    response_code: int,
    response_body: dict,
) -> None:
    """Marks the idempotency record as COMPLETED and stores serialized response in a single UPDATE."""
    if not key or not key.strip():
        return

    await session.execute(
        update(IdempotencyKey)
        .where(
            and_(
                IdempotencyKey.client_id == client_id,
                IdempotencyKey.idempotency_key == key.strip(),
            )
        )
        .values(
            status="COMPLETED",
            response_code=response_code,
            response_body=response_body,
        )
    )
    await session.flush()

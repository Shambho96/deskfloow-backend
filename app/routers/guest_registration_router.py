from datetime import date, datetime, timezone
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.rate_limit import public_token_rate_limiter
from app.db.session import get_db
from app.models.reservation import Reservation
from app.models.outlet import Outlet

router = APIRouter(prefix="/public/guest-registration", tags=["Public Guest Registration"])


class PublicGuestRegistrationResponse(BaseModel):
    reservationCode: str
    hotelName: str
    checkInDate: str
    checkOutDate: str
    roomNumber: Optional[str] = None
    categoryName: str
    firstName: str
    lastName: str
    phone: str
    email: Optional[str] = None
    dateOfBirth: Optional[str] = None
    gender: Optional[str] = None
    addressLine1: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    postalCode: Optional[str] = None
    nationality: str = "Indian"
    purposeOfVisit: Optional[str] = None
    idType: Optional[str] = None
    idNumber: Optional[str] = None
    specialPreferences: Optional[str] = None
    isCompleted: bool = False
    completedAt: Optional[str] = None


class PublicGuestRegistrationSubmit(BaseModel):
    firstName: Optional[str] = Field(default=None, max_length=100)
    lastName: Optional[str] = Field(default=None, max_length=100)
    email: Optional[str] = Field(default=None, max_length=255)
    dateOfBirth: Optional[str] = None
    gender: Optional[str] = Field(default=None, max_length=20)
    addressLine1: Optional[str] = Field(default=None, max_length=255)
    city: Optional[str] = Field(default=None, max_length=100)
    state: Optional[str] = Field(default=None, max_length=100)
    postalCode: Optional[str] = Field(default=None, max_length=20)
    nationality: Optional[str] = Field(default=None, max_length=100)
    purposeOfVisit: Optional[str] = Field(default=None, max_length=50)
    idType: Optional[str] = Field(default=None, max_length=50)
    idNumber: Optional[str] = Field(default=None, max_length=100)
    specialPreferences: Optional[str] = None


async def _load_valid_reservation(session: AsyncSession, token: str) -> Reservation:
    cleaned = (token or "").strip()
    if not cleaned:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invalid registration link.")

    stmt = (
        select(Reservation)
        .options(
            selectinload(Reservation.guest),
            selectinload(Reservation.room),
            selectinload(Reservation.category),
        )
        .where(Reservation.registration_token == cleaned)
    )
    res = (await session.execute(stmt)).scalar_one_or_none()
    if not res:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Registration link not found.")

    if res.status in ("CANCELLED", "NO_SHOW", "CHECKED_OUT"):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="This reservation is no longer active.",
        )

    if res.registration_token_expires_at and res.registration_token_expires_at < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="This registration link has expired.",
        )

    return res


def _serialize_registration(res: Reservation, hotel_name: str) -> PublicGuestRegistrationResponse:
    guest = res.guest
    return PublicGuestRegistrationResponse(
        reservationCode=res.reservation_code,
        hotelName=hotel_name,
        checkInDate=res.check_in_date.isoformat(),
        checkOutDate=res.check_out_date.isoformat(),
        roomNumber=res.room.room_number if res.room else None,
        categoryName=res.category.name if res.category else "Standard",
        firstName=guest.first_name,
        lastName=guest.last_name,
        phone=guest.phone,
        email=guest.email,
        dateOfBirth=guest.date_of_birth.isoformat() if guest.date_of_birth else None,
        gender=guest.gender,
        addressLine1=guest.address_line1,
        city=guest.city,
        state=guest.state,
        postalCode=guest.postal_code,
        nationality=guest.nationality or "Indian",
        purposeOfVisit=res.purpose_of_visit or guest.purpose_of_visit,
        idType=guest.id_type,
        idNumber=guest.id_number,
        specialPreferences=guest.special_preferences,
        isCompleted=bool(res.registration_completed_at),
        completedAt=res.registration_completed_at.isoformat() if res.registration_completed_at else None,
    )


@router.get(
    "/{token}", response_model=PublicGuestRegistrationResponse, dependencies=[Depends(public_token_rate_limiter)]
)
async def get_public_guest_registration(
    token: str,
    db: AsyncSession = Depends(get_db),
):
    res = await _load_valid_reservation(db, token)
    outlet = (await db.execute(select(Outlet).where(Outlet.id == res.outlet_id))).scalar_one_or_none()
    hotel_name = outlet.name if outlet else "Hotel"
    return _serialize_registration(res, hotel_name)


@router.post(
    "/{token}", response_model=PublicGuestRegistrationResponse, dependencies=[Depends(public_token_rate_limiter)]
)
async def submit_public_guest_registration(
    token: str,
    payload: PublicGuestRegistrationSubmit,
    db: AsyncSession = Depends(get_db),
):
    res = await _load_valid_reservation(db, token)
    guest = res.guest

    if payload.firstName and payload.firstName.strip():
        guest.first_name = payload.firstName.strip()
    if payload.lastName and payload.lastName.strip():
        guest.last_name = payload.lastName.strip()
    if payload.email is not None:
        guest.email = payload.email.strip() or None
    if payload.dateOfBirth:
        try:
            guest.date_of_birth = date.fromisoformat(payload.dateOfBirth.strip()[:10])
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid date of birth format (expected YYYY-MM-DD).",
            ) from exc
    if payload.gender is not None:
        guest.gender = payload.gender.strip().upper() or None
    if payload.addressLine1 is not None:
        guest.address_line1 = payload.addressLine1.strip() or None
    if payload.city is not None:
        guest.city = payload.city.strip() or None
    if payload.state is not None:
        guest.state = payload.state.strip() or None
    if payload.postalCode is not None:
        guest.postal_code = payload.postalCode.strip() or None
    if payload.nationality and payload.nationality.strip():
        guest.nationality = payload.nationality.strip()
    if payload.purposeOfVisit is not None:
        pv = payload.purposeOfVisit.strip().upper() or None
        guest.purpose_of_visit = pv
        res.purpose_of_visit = pv
    if payload.idType is not None:
        guest.id_type = payload.idType.strip().upper() or None
    if payload.idNumber is not None:
        guest.id_number = payload.idNumber.strip() or None
    if payload.specialPreferences is not None:
        guest.special_preferences = payload.specialPreferences.strip() or None

    res.registration_completed_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(res)
    await db.refresh(guest)

    outlet = (await db.execute(select(Outlet).where(Outlet.id == res.outlet_id))).scalar_one_or_none()
    hotel_name = outlet.name if outlet else "Hotel"
    return _serialize_registration(res, hotel_name)

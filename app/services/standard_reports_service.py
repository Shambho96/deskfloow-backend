from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.folio import FolioLineItem, FolioPayment, GuestFolio
from app.models.guest import Guest
from app.models.housekeeping import HousekeepingTask, MaintenanceTicket
from app.models.meal_plan import MealPlan, MealPlanRule
from app.models.reservation import Reservation
from app.models.room import Room
from app.models.room_category import RoomCategory
from app.models.user import User


def _fmt_money(val: Any) -> str:
    return f"{float(val or 0):,.2f}"


def _dt_bounds(from_d: date, to_d: date) -> Tuple[datetime, datetime]:
    start_dt = datetime.combine(from_d, time.min, tzinfo=timezone.utc)
    end_dt = datetime.combine(to_d + timedelta(days=1), time.min, tzinfo=timezone.utc)
    return start_dt, end_dt


async def run_standard_report(
    db: AsyncSession,
    outlet_id: int,
    report_code: str,
    from_date: date,
    to_date: date,
    include_rates: bool = True,
) -> Dict[str, Any]:
    code = (report_code or "").strip().upper()
    start_dt, end_dt = _dt_bounds(from_date, to_date)
    columns: List[str] = []
    rows: List[List[str]] = []
    summary: List[str] = []

    if code == "IH":
        columns = [
            "Res Code",
            "Room",
            "Guest Name",
            "Phone",
            "Check-In",
            "Check-Out",
            "Pax",
            "Meal Plan",
            *(["Rate/Nt"] if include_rates else []),
            "Balance",
        ]
        res_list = (
            (
                await db.execute(
                    select(Reservation)
                    .options(
                        selectinload(Reservation.guest),
                        selectinload(Reservation.room),
                    )
                    .where(
                        Reservation.outlet_id == outlet_id,
                        Reservation.status == "CHECKED_IN",
                    )
                    .order_by(Reservation.check_in_date)
                )
            )
            .scalars()
            .all()
        )
        plan_ids = {r.meal_plan_id for r in res_list if getattr(r, "meal_plan_id", None)}
        plan_map: Dict[int, str] = {}
        if plan_ids:
            for mp in (await db.execute(select(MealPlan).where(MealPlan.id.in_(plan_ids)))).scalars().all():
                plan_map[mp.id] = mp.code
        total_bal = Decimal("0.00")
        for r in res_list:
            bal = max(Decimal("0.00"), Decimal(str(r.grand_total)) - Decimal(str(r.paid_amount)))
            total_bal += bal
            row = [
                r.reservation_code,
                r.room.room_number if r.room else "Unassigned",
                r.guest.full_name if r.guest else "",
                r.guest.phone if r.guest else "",
                r.check_in_date.isoformat(),
                r.check_out_date.isoformat(),
                f"{r.adults_count}A {r.children_count}C",
                plan_map.get(r.meal_plan_id, "EP") if getattr(r, "meal_plan_id", None) else "EP",
            ]
            if include_rates:
                row.append(_fmt_money(r.rate_per_night))
            row.append(_fmt_money(bal))
            rows.append(row)
        summary = [f"In-House: {len(rows)}", f"Total Balance Due: ₹{_fmt_money(total_bal)}"]

    elif code == "RV01":
        columns = [
            "Res Code",
            "Guest Name",
            "Category",
            "Room",
            "Check-In",
            "Nights",
            "Source",
            *(["Rate/Nt", "Advance"] if include_rates else []),
        ]
        res_list = (
            (
                await db.execute(
                    select(Reservation)
                    .options(
                        selectinload(Reservation.guest),
                        selectinload(Reservation.room),
                        selectinload(Reservation.category),
                    )
                    .where(
                        Reservation.outlet_id == outlet_id,
                        Reservation.status == "RESERVED",
                        Reservation.check_in_date >= from_date,
                        Reservation.check_in_date <= to_date,
                    )
                    .order_by(Reservation.check_in_date)
                )
            )
            .scalars()
            .all()
        )
        for r in res_list:
            nights = max(1, (r.check_out_date - r.check_in_date).days)
            row = [
                r.reservation_code,
                r.guest.full_name if r.guest else "",
                r.category.name if r.category else "",
                r.room.room_number if r.room else "Unassigned",
                r.check_in_date.isoformat(),
                str(nights),
                r.booking_source,
            ]
            if include_rates:
                row.extend([_fmt_money(r.rate_per_night), _fmt_money(r.paid_amount)])
            rows.append(row)
        summary = [f"Expected Arrivals: {len(rows)}"]

    elif code == "RV83":
        columns = ["Res Code", "Room", "Guest Name", "Check-In", "Check-Out", "Status", "Total", "Paid", "Balance Due"]
        res_list = (
            (
                await db.execute(
                    select(Reservation)
                    .options(selectinload(Reservation.guest), selectinload(Reservation.room))
                    .where(
                        Reservation.outlet_id == outlet_id,
                        Reservation.status.in_(["CHECKED_IN", "CHECKED_OUT"]),
                        Reservation.check_out_date >= from_date,
                        Reservation.check_out_date <= to_date,
                    )
                    .order_by(Reservation.check_out_date)
                )
            )
            .scalars()
            .all()
        )
        for r in res_list:
            bal = max(Decimal("0.00"), Decimal(str(r.grand_total)) - Decimal(str(r.paid_amount)))
            rows.append(
                [
                    r.reservation_code,
                    r.room.room_number if r.room else "Unassigned",
                    r.guest.full_name if r.guest else "",
                    r.check_in_date.isoformat(),
                    r.check_out_date.isoformat(),
                    r.status,
                    _fmt_money(r.grand_total),
                    _fmt_money(r.paid_amount),
                    _fmt_money(bal),
                ]
            )
        summary = [f"Departures: {len(rows)}"]

    elif code == "CICOIH":
        columns = [
            "Movement",
            "Res Code",
            "Room",
            "Guest Name",
            "Check-In",
            "Check-Out",
            "Adults",
            "Children",
            "Status",
        ]
        res_list = (
            (
                await db.execute(
                    select(Reservation)
                    .options(selectinload(Reservation.guest), selectinload(Reservation.room))
                    .where(
                        Reservation.outlet_id == outlet_id,
                        Reservation.status.in_(["RESERVED", "CHECKED_IN", "CHECKED_OUT"]),
                        Reservation.check_in_date <= to_date,
                        Reservation.check_out_date >= from_date,
                    )
                    .order_by(Reservation.check_in_date)
                )
            )
            .scalars()
            .all()
        )
        for r in res_list:
            mv = "Check-Out" if r.status == "CHECKED_OUT" else ("In-House" if r.status == "CHECKED_IN" else "Arrival")
            rows.append(
                [
                    mv,
                    r.reservation_code,
                    r.room.room_number if r.room else "Unassigned",
                    r.guest.full_name if r.guest else "",
                    r.check_in_date.isoformat(),
                    r.check_out_date.isoformat(),
                    str(r.adults_count),
                    str(r.children_count),
                    r.status,
                ]
            )
        summary = [f"Total Records: {len(rows)}"]

    elif code == "POLICE":
        columns = [
            "Room",
            "Guest Name",
            "Phone",
            "Nationality",
            "ID Type",
            "ID Number",
            "City/State",
            "Purpose",
            "Check-In",
        ]
        res_list = (
            (
                await db.execute(
                    select(Reservation)
                    .options(selectinload(Reservation.guest), selectinload(Reservation.room))
                    .where(
                        Reservation.outlet_id == outlet_id,
                        Reservation.status.in_(["CHECKED_IN", "CHECKED_OUT"]),
                        Reservation.check_in_date >= from_date,
                        Reservation.check_in_date <= to_date,
                    )
                    .order_by(Reservation.check_in_date)
                )
            )
            .scalars()
            .all()
        )
        for r in res_list:
            g = r.guest
            loc = ", ".join(p for p in [g.city if g else None, g.state if g else None] if p) or "—"
            rows.append(
                [
                    r.room.room_number if r.room else "Unassigned",
                    g.full_name if g else "",
                    g.phone if g else "",
                    g.nationality if g else "Indian",
                    (g.id_type or "Pending") if g else "Pending",
                    (g.id_number or "Pending") if g else "Pending",
                    loc,
                    r.purpose_of_visit or (g.purpose_of_visit if g else "") or "—",
                    r.check_in_date.isoformat(),
                ]
            )
        summary = [f"Registered Guests: {len(rows)}"]

    elif code == "RV01A":
        columns = [
            "Res Code",
            "Created At",
            "Guest Name",
            "Source",
            "Category",
            "Stay Dates",
            *(["Total"] if include_rates else []),
        ]
        res_list = (
            (
                await db.execute(
                    select(Reservation)
                    .options(selectinload(Reservation.guest), selectinload(Reservation.category))
                    .where(
                        Reservation.outlet_id == outlet_id,
                        Reservation.created_at >= start_dt,
                        Reservation.created_at < end_dt,
                    )
                    .order_by(Reservation.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        for r in res_list:
            row = [
                r.reservation_code,
                r.created_at.strftime("%Y-%m-%d %H:%M"),
                r.guest.full_name if r.guest else "",
                r.booking_source,
                r.category.name if r.category else "",
                f"{r.check_in_date.isoformat()} → {r.check_out_date.isoformat()}",
            ]
            if include_rates:
                row.append(_fmt_money(r.grand_total))
            rows.append(row)
        summary = [f"Bookings Created: {len(rows)}"]

    elif code == "RV01E":
        columns = ["Res Code", "Guest Name", "Stay Dates", "Cancelled At", "Reason", "Cancel Fee", "Refund"]
        res_list = (
            (
                await db.execute(
                    select(Reservation)
                    .options(selectinload(Reservation.guest))
                    .where(
                        Reservation.outlet_id == outlet_id,
                        Reservation.status == "CANCELLED",
                        Reservation.check_in_date >= from_date,
                        Reservation.check_in_date <= to_date,
                    )
                    .order_by(Reservation.check_in_date)
                )
            )
            .scalars()
            .all()
        )
        for r in res_list:
            rows.append(
                [
                    r.reservation_code,
                    r.guest.full_name if r.guest else "",
                    f"{r.check_in_date.isoformat()} → {r.check_out_date.isoformat()}",
                    r.cancelled_at.strftime("%Y-%m-%d %H:%M") if r.cancelled_at else "—",
                    r.cancellation_reason or "—",
                    _fmt_money(r.cancellation_fee),
                    _fmt_money(r.refund_amount),
                ]
            )
        summary = [f"Cancelled Bookings: {len(rows)}"]

    elif code == "RV01G":
        columns = ["Res Code", "Guest Name", "Phone", "Expected Check-In", "Category", "Retained Fee"]
        res_list = (
            (
                await db.execute(
                    select(Reservation)
                    .options(selectinload(Reservation.guest), selectinload(Reservation.category))
                    .where(
                        Reservation.outlet_id == outlet_id,
                        Reservation.status == "NO_SHOW",
                        Reservation.check_in_date >= from_date,
                        Reservation.check_in_date <= to_date,
                    )
                )
            )
            .scalars()
            .all()
        )
        for r in res_list:
            rows.append(
                [
                    r.reservation_code,
                    r.guest.full_name if r.guest else "",
                    r.guest.phone if r.guest else "",
                    r.check_in_date.isoformat(),
                    r.category.name if r.category else "",
                    _fmt_money(r.cancellation_fee),
                ]
            )
        summary = [f"No-Shows: {len(rows)}"]

    elif code == "FD96":
        columns = ["Guest Name", "Phone", "VIP Tier", "Total Stays", "Last Stay", "Total Revenue"]
        stmt = (
            select(
                Guest.id,
                Guest.first_name,
                Guest.last_name,
                Guest.phone,
                Guest.vip_status,
                func.count(Reservation.id).label("stays"),
                func.max(Reservation.check_in_date).label("last_stay"),
                func.coalesce(func.sum(Reservation.grand_total), 0).label("rev"),
            )
            .join(Reservation, Reservation.guest_id == Guest.id)
            .where(
                Reservation.outlet_id == outlet_id,
                Reservation.status.in_(["CHECKED_IN", "CHECKED_OUT"]),
            )
            .group_by(Guest.id)
            .having(func.count(Reservation.id) > 1)
            .order_by(func.count(Reservation.id).desc())
        )
        for _, fn, ln, phone, vip, stays, last_stay, rev in (await db.execute(stmt)).all():
            rows.append(
                [
                    f"{fn} {ln}".strip(),
                    phone,
                    vip,
                    str(stays),
                    last_stay.isoformat() if last_stay else "—",
                    _fmt_money(rev),
                ]
            )
        summary = [f"Repeat Guests: {len(rows)}"]

    elif code in ("CS", "FCN02"):
        columns = ["Payment Date", "Receipt #", "Folio #", "Guest Name", "Payment Method", "Amount"]
        stmt = (
            select(FolioPayment, GuestFolio.folio_number, Guest.first_name, Guest.last_name)
            .join(GuestFolio, GuestFolio.id == FolioPayment.folio_id)
            .join(Guest, Guest.id == GuestFolio.guest_id)
            .where(
                FolioPayment.outlet_id == outlet_id,
                FolioPayment.status == "SUCCESS",
                FolioPayment.transaction_type != "REFUND",
                FolioPayment.payment_date >= start_dt,
                FolioPayment.payment_date < end_dt,
            )
            .order_by(FolioPayment.payment_date.desc())
        )
        if code == "CS":
            stmt = stmt.where(FolioPayment.payment_method == "CASH")
        total_amt = Decimal("0.00")
        for pay, fol_num, fn, ln in (await db.execute(stmt)).all():
            total_amt += Decimal(str(pay.amount))
            rows.append(
                [
                    pay.payment_date.strftime("%Y-%m-%d %H:%M"),
                    pay.receipt_number or "—",
                    fol_num,
                    f"{fn} {ln}".strip(),
                    pay.payment_method,
                    _fmt_money(pay.amount),
                ]
            )
        summary = [f"Transactions: {len(rows)}", f"Total Collected: ₹{_fmt_money(total_amt)}"]

    elif code == "FCN01":
        columns = ["Posted At", "Folio #", "Category", "Description", "Qty", "Amount", "Tax", "Total"]
        stmt = (
            select(FolioLineItem, GuestFolio.folio_number)
            .join(GuestFolio, GuestFolio.id == FolioLineItem.folio_id)
            .where(
                FolioLineItem.outlet_id == outlet_id,
                GuestFolio.status.notin_(["VOID", "CANCELLED"]),
                FolioLineItem.posted_at >= start_dt,
                FolioLineItem.posted_at < end_dt,
            )
            .order_by(FolioLineItem.posted_at.desc())
        )
        total_gross = Decimal("0.00")
        for li, fol_num in (await db.execute(stmt)).all():
            total_gross += Decimal(str(li.total_amount))
            net_amt = Decimal(str(li.total_amount)) - Decimal(str(li.tax_amount))
            rows.append(
                [
                    li.posted_at.strftime("%Y-%m-%d %H:%M"),
                    fol_num,
                    li.charge_category,
                    li.description,
                    str(li.quantity),
                    _fmt_money(net_amt),
                    _fmt_money(li.tax_amount),
                    _fmt_money(li.total_amount),
                ]
            )
        summary = [f"Postings: {len(rows)}", f"Gross Total: ₹{_fmt_money(total_gross)}"]

    elif code == "OBL":
        columns = ["Folio #", "Res Code", "Room", "Guest Name", "Status", "Grand Total", "Paid", "Balance Due"]
        stmt = (
            select(GuestFolio, Reservation.reservation_code, Room.room_number, Guest.first_name, Guest.last_name)
            .join(Reservation, Reservation.id == GuestFolio.reservation_id)
            .join(Guest, Guest.id == GuestFolio.guest_id)
            .outerjoin(Room, Room.id == Reservation.room_id)
            .where(
                GuestFolio.outlet_id == outlet_id,
                GuestFolio.balance_due > 0,
                GuestFolio.status.notin_(["VOID", "CANCELLED"]),
            )
            .order_by(GuestFolio.balance_due.desc())
        )
        total_due = Decimal("0.00")
        for fol, res_code, rnum, fn, ln in (await db.execute(stmt)).all():
            total_due += Decimal(str(fol.balance_due))
            rows.append(
                [
                    fol.folio_number,
                    res_code,
                    rnum or "Unassigned",
                    f"{fn} {ln}".strip(),
                    fol.status,
                    _fmt_money(fol.grand_total),
                    _fmt_money(fol.paid_amount),
                    _fmt_money(fol.balance_due),
                ]
            )
        summary = [f"Open Folios: {len(rows)}", f"Total Outstanding: ₹{_fmt_money(total_due)}"]

    elif code in ("GSTR1", "TAX"):
        columns = [
            "Date",
            "Folio #",
            "Guest Name",
            "GSTIN",
            "Category",
            "Taxable Value",
            "GST %",
            "CGST",
            "SGST",
            "Total",
        ]
        stmt = (
            select(FolioLineItem, GuestFolio.folio_number, Guest.first_name, Guest.last_name, Guest.gst_number)
            .join(GuestFolio, GuestFolio.id == FolioLineItem.folio_id)
            .join(Guest, Guest.id == GuestFolio.guest_id)
            .where(
                FolioLineItem.outlet_id == outlet_id,
                GuestFolio.status.notin_(["VOID", "CANCELLED"]),
                FolioLineItem.posted_at >= start_dt,
                FolioLineItem.posted_at < end_dt,
            )
            .order_by(FolioLineItem.posted_at.desc())
        )
        tot_taxable = Decimal("0.00")
        tot_tax = Decimal("0.00")
        for li, fol_num, fn, ln, gstin in (await db.execute(stmt)).all():
            tax = Decimal(str(li.tax_amount))
            taxable = Decimal(str(li.total_amount)) - tax
            half_tax = tax / Decimal("2")
            tot_taxable += taxable
            tot_tax += tax
            rows.append(
                [
                    li.posted_at.strftime("%Y-%m-%d"),
                    fol_num,
                    f"{fn} {ln}".strip(),
                    gstin or "B2C",
                    li.charge_category,
                    _fmt_money(taxable),
                    f"{float(li.tax_rate):.1f}%",
                    _fmt_money(half_tax),
                    _fmt_money(half_tax),
                    _fmt_money(li.total_amount),
                ]
            )
        summary = [f"Taxable: ₹{_fmt_money(tot_taxable)}", f"Total GST: ₹{_fmt_money(tot_tax)}"]

    elif code == "RATV":
        columns = ["Res Code", "Room", "Category", "Rack Rate", "Charged Rate", "Variance", "Guest Name"]
        res_list = (
            (
                await db.execute(
                    select(Reservation)
                    .options(
                        selectinload(Reservation.guest),
                        selectinload(Reservation.room),
                        selectinload(Reservation.category),
                    )
                    .where(
                        Reservation.outlet_id == outlet_id,
                        Reservation.status.in_(["RESERVED", "CHECKED_IN", "CHECKED_OUT"]),
                        Reservation.check_in_date >= from_date,
                        Reservation.check_in_date <= to_date,
                    )
                )
            )
            .scalars()
            .all()
        )
        for r in res_list:
            rack = Decimal(str(r.category.base_price if r.category else r.rate_per_night))
            charged = Decimal(str(r.rate_per_night))
            if rack != charged:
                rows.append(
                    [
                        r.reservation_code,
                        r.room.room_number if r.room else "Unassigned",
                        r.category.name if r.category else "",
                        _fmt_money(rack),
                        _fmt_money(charged),
                        _fmt_money(charged - rack),
                        r.guest.full_name if r.guest else "",
                    ]
                )
        summary = [f"Rate Variances Found: {len(rows)}"]

    elif code == "MFN12":
        columns = ["Metric", "Value"]
        total_rooms = (
            await db.execute(select(func.count(Room.id)).where(Room.outlet_id == outlet_id, Room.is_active.is_(True)))
        ).scalar() or 0
        res_list = (
            (
                await db.execute(
                    select(Reservation).where(
                        Reservation.outlet_id == outlet_id,
                        Reservation.status.in_(["CHECKED_IN", "CHECKED_OUT"]),
                        Reservation.check_in_date <= to_date,
                        Reservation.check_out_date > from_date,
                    )
                )
            )
            .scalars()
            .all()
        )
        days_span = max(1, (to_date - from_date).days + 1)
        room_nights = 0
        room_rev = Decimal("0.00")
        for r in res_list:
            ci = max(r.check_in_date, from_date)
            co = min(r.check_out_date, to_date + timedelta(days=1))
            n = max(0, (co - ci).days)
            room_nights += n
            room_rev += Decimal(str(r.rate_per_night)) * n
        avail_nights = max(1, total_rooms * days_span)
        occ_pct = (room_nights / avail_nights) * 100
        adr = float(room_rev) / max(1, room_nights)
        revpar = float(room_rev) / avail_nights
        collected = (
            await db.execute(
                select(func.coalesce(func.sum(FolioPayment.amount), 0)).where(
                    FolioPayment.outlet_id == outlet_id,
                    FolioPayment.status == "SUCCESS",
                    FolioPayment.transaction_type != "REFUND",
                    FolioPayment.payment_date >= start_dt,
                    FolioPayment.payment_date < end_dt,
                )
            )
        ).scalar() or 0
        rows = [
            ["Total Active Rooms", str(total_rooms)],
            ["Occupied Room Nights", str(room_nights)],
            ["Occupancy %", f"{occ_pct:.1f}%"],
            ["Room Revenue (Excl. Tax)", f"₹{_fmt_money(room_rev)}"],
            ["ADR (Average Daily Rate)", f"₹{_fmt_money(adr)}"],
            ["RevPAR", f"₹{_fmt_money(revpar)}"],
            ["Total Payments Collected", f"₹{_fmt_money(collected)}"],
        ]
        summary = [f"Period: {from_date.isoformat()} → {to_date.isoformat()}"]

    elif code == "ROOMS_ON_BOOKS":
        columns = ["Date", "Total Rooms", "Booked", "Available", "Occupancy %", "Projected Revenue"]
        total_rooms = (
            await db.execute(select(func.count(Room.id)).where(Room.outlet_id == outlet_id, Room.is_active.is_(True)))
        ).scalar() or 0
        res_list = (
            (
                await db.execute(
                    select(Reservation).where(
                        Reservation.outlet_id == outlet_id,
                        Reservation.status.in_(["RESERVED", "CHECKED_IN"]),
                        Reservation.check_in_date <= to_date,
                        Reservation.check_out_date > from_date,
                    )
                )
            )
            .scalars()
            .all()
        )
        curr = from_date
        while curr <= to_date and len(rows) < 62:
            active_today = [r for r in res_list if r.check_in_date <= curr < r.check_out_date]
            booked = len(active_today)
            avail = max(0, total_rooms - booked)
            occ = (booked / max(1, total_rooms)) * 100
            proj_rev = sum((Decimal(str(r.rate_per_night)) for r in active_today), Decimal("0.00"))
            rows.append(
                [
                    curr.isoformat(),
                    str(total_rooms),
                    str(booked),
                    str(avail),
                    f"{occ:.1f}%",
                    _fmt_money(proj_rev),
                ]
            )
            curr += timedelta(days=1)
        summary = [f"Days Forecasted: {len(rows)}"]

    elif code == "MFN08":
        columns = ["Meal Plan", "Meal Type", "Rooms", "Adults", "Children", "Total Pax"]
        res_list = (
            (
                await db.execute(
                    select(Reservation).where(
                        Reservation.outlet_id == outlet_id,
                        Reservation.status.in_(["RESERVED", "CHECKED_IN"]),
                        Reservation.meal_plan_id.isnot(None),
                        Reservation.check_in_date <= to_date,
                        Reservation.check_out_date > from_date,
                    )
                )
            )
            .scalars()
            .all()
        )
        if res_list:
            plan_ids = {r.meal_plan_id for r in res_list if r.meal_plan_id}
            plans = {
                mp.id: mp
                for mp in (
                    await db.execute(
                        select(MealPlan)
                        .options(selectinload(MealPlan.rules).selectinload(MealPlanRule.meal_type))
                        .where(MealPlan.id.in_(plan_ids))
                    )
                )
                .scalars()
                .all()
            }
            agg: Dict[Tuple[str, str], List[int]] = {}
            for r in res_list:
                mp = plans.get(r.meal_plan_id) if r.meal_plan_id else None
                if not mp:
                    continue
                for rule in mp.rules:
                    if not rule.is_active:
                        continue
                    mt_name = rule.meal_type.name if rule.meal_type else "Meal"
                    key = (mp.code, mt_name)
                    cur = agg.setdefault(key, [0, 0, 0])
                    cur[0] += 1
                    cur[1] += r.adults_count
                    cur[2] += r.children_count
            for (pcode, mt_name), (rms, adl, chl) in agg.items():
                rows.append([pcode, mt_name, str(rms), str(adl), str(chl), str(adl + chl)])
        summary = [f"Meal Groups: {len(rows)}"]

    elif code == "MFN06":
        columns = ["Revenue Head", "Transactions", "Net Amount", "Tax", "Gross Total"]
        stmt = (
            select(
                FolioLineItem.charge_category,
                func.count(FolioLineItem.id),
                func.coalesce(func.sum(FolioLineItem.total_amount - FolioLineItem.tax_amount), 0),
                func.coalesce(func.sum(FolioLineItem.tax_amount), 0),
                func.coalesce(func.sum(FolioLineItem.total_amount), 0),
            )
            .join(GuestFolio, GuestFolio.id == FolioLineItem.folio_id)
            .where(
                FolioLineItem.outlet_id == outlet_id,
                GuestFolio.status.notin_(["VOID", "CANCELLED"]),
                FolioLineItem.posted_at >= start_dt,
                FolioLineItem.posted_at < end_dt,
            )
            .group_by(FolioLineItem.charge_category)
        )
        for cat, cnt, net_a, tax_a, gross_a in (await db.execute(stmt)).all():
            rows.append([cat, str(cnt), _fmt_money(net_a), _fmt_money(tax_a), _fmt_money(gross_a)])
        summary = [f"Revenue Heads: {len(rows)}"]

    elif code == "HK02":
        columns = ["Room", "Floor", "Category", "Room Status", "Task Status", "Assigned To", "Notes"]
        rms = (
            (
                await db.execute(
                    select(Room)
                    .options(selectinload(Room.floor), selectinload(Room.category))
                    .where(Room.outlet_id == outlet_id, Room.is_active.is_(True))
                    .order_by(Room.room_number)
                )
            )
            .scalars()
            .all()
        )
        task_rows = (
            await db.execute(
                select(HousekeepingTask, User.name)
                .outerjoin(User, User.id == HousekeepingTask.assigned_to_user_id)
                .where(
                    HousekeepingTask.outlet_id == outlet_id,
                    HousekeepingTask.status.in_(["PENDING", "IN_PROGRESS"]),
                )
                .order_by(HousekeepingTask.id.desc())
            )
        ).all()
        task_by_room: Dict[int, Tuple[HousekeepingTask, Any]] = {}
        for t, assignee_name in task_rows:
            task_by_room.setdefault(t.room_id, (t, assignee_name))
        for rm in rms:
            entry = task_by_room.get(rm.id)
            t = entry[0] if entry else None
            assignee_name = entry[1] if entry else None
            rows.append(
                [
                    rm.room_number,
                    rm.floor.name if rm.floor else str(rm.floor_id),
                    rm.category.name if rm.category else "",
                    rm.status,
                    t.status if t else "—",
                    assignee_name or "Unassigned",
                    t.notes if t and t.notes else "—",
                ]
            )
        summary = [f"Total Rooms: {len(rows)}"]

    elif code == "HK04":
        columns = ["Room", "Category", "Blocked From", "Blocked To", "Reason", "Status"]
        stmt = (
            select(MaintenanceTicket, Room.room_number, RoomCategory.name)
            .join(Room, Room.id == MaintenanceTicket.room_id)
            .outerjoin(RoomCategory, RoomCategory.id == Room.category_id)
            .where(
                MaintenanceTicket.outlet_id == outlet_id,
                MaintenanceTicket.is_room_ooo.is_(True),
            )
            .order_by(MaintenanceTicket.id.desc())
        )
        for mt, rnum, cname in (await db.execute(stmt)).all():
            rows.append(
                [
                    rnum,
                    cname or "",
                    mt.blocked_from_date.isoformat() if mt.blocked_from_date else "—",
                    mt.blocked_to_date.isoformat() if mt.blocked_to_date else "Open",
                    mt.issue_title or mt.description or "Maintenance",
                    mt.status,
                ]
            )
        summary = [f"OOO Tickets: {len(rows)}"]

    elif code == "HK14B":
        columns = ["Room", "Task Type", "Priority", "Assigned Staff", "Status", "Scheduled Date"]
        stmt = (
            select(HousekeepingTask, Room.room_number, User.name)
            .join(Room, Room.id == HousekeepingTask.room_id)
            .outerjoin(User, User.id == HousekeepingTask.assigned_to_user_id)
            .where(
                HousekeepingTask.outlet_id == outlet_id,
                HousekeepingTask.created_at >= start_dt,
                HousekeepingTask.created_at < end_dt,
            )
            .order_by(HousekeepingTask.id.desc())
        )
        for t, rnum, assignee_name in (await db.execute(stmt)).all():
            rows.append(
                [
                    rnum,
                    t.task_type,
                    t.priority,
                    assignee_name or "Unassigned",
                    t.status,
                    t.created_at.strftime("%Y-%m-%d"),
                ]
            )
        summary = [f"Cleaning Tasks: {len(rows)}"]

    elif code in ("POSR01001", "POSR01002", "POSR01006", "POSR01025"):
        columns = ["Date/Time", "Folio #", "Room", "Description", "Qty", "Subtotal", "Tax", "Total"]
        stmt = (
            select(FolioLineItem, GuestFolio.folio_number, Room.room_number)
            .join(GuestFolio, GuestFolio.id == FolioLineItem.folio_id)
            .join(Reservation, Reservation.id == GuestFolio.reservation_id)
            .outerjoin(Room, Room.id == Reservation.room_id)
            .where(
                FolioLineItem.outlet_id == outlet_id,
                GuestFolio.status.notin_(["VOID", "CANCELLED"]),
                FolioLineItem.charge_category == "FOOD_BEVERAGE",
                FolioLineItem.posted_at >= start_dt,
                FolioLineItem.posted_at < end_dt,
            )
            .order_by(FolioLineItem.posted_at.desc())
        )
        tot = Decimal("0.00")
        for li, fol_num, rnum in (await db.execute(stmt)).all():
            tot += Decimal(str(li.total_amount))
            net_amt = Decimal(str(li.total_amount)) - Decimal(str(li.tax_amount))
            rows.append(
                [
                    li.posted_at.strftime("%Y-%m-%d %H:%M"),
                    fol_num,
                    rnum or "Walk-In",
                    li.description,
                    str(li.quantity),
                    _fmt_money(net_amt),
                    _fmt_money(li.tax_amount),
                    _fmt_money(li.total_amount),
                ]
            )
        summary = [f"F&B Postings: {len(rows)}", f"Total F&B: ₹{_fmt_money(tot)}"]

    return {
        "report_code": code,
        "columns": columns,
        "rows": rows,
        "summary": summary,
    }

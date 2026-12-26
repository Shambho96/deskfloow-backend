"""
Reporting Engine Service
Handles query generation, metric aggregation, time grouping, and chart series transformation.
"""

from datetime import date, datetime, timedelta
from typing import Dict, Any, List, Optional, Tuple
from sqlalchemy import select, func, and_, or_
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outlet import Outlet
from app.models.room import Room
from app.models.reservation import Reservation
from app.models.folio import GuestFolio, FolioLineItem, FolioPayment
from app.models.housekeeping import HousekeepingTask, MaintenanceTicket
from app.services.operations.common import business_today


QUALIFYING_STAY_STATUSES = ("RESERVED", "CHECKED_IN", "CHECKED_OUT")

SUMMABLE_METRIC_KEYS = (
    "room_revenue",
    "total_revenue",
    "fb_revenue",
    "other_revenue",
    "tax_collected",
    "cash_collected",
    "upi_collected",
    "card_collected",
    "arrivals_count",
    "departures_count",
    "occupied_rooms",
    "active_bookings",
    "new_guests_count",
    "repeat_guests_count",
    "new_guest_revenue",
    "repeat_guest_revenue",
    "vip_guests_count",
    "corporate_bookings_count",
    "total_guests_in_house",
    "walkin_bookings",
    "direct_bookings",
    "whatsapp_bookings",
    "website_bookings",
    "cancellations_count",
    "no_shows_count",
    "housekeeping_completed_count",
    "ooo_room_nights",
    "maintenance_tickets_opened",
    "maintenance_tickets_resolved",
    "_scheduled_bookings",
    "_los_nights_sum",
    "_los_stays_count",
    "_hk_mins_sum",
    "_hk_timed_count",
)


def _coerce_date(val: Any) -> Optional[date]:
    """Normalizes database DATE/TEXT values across PostgreSQL and SQLite dialects."""
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, str):
        try:
            return date.fromisoformat(val[:10])
        except ValueError:
            return None
    return None


def _empty_day_metrics() -> Dict[str, float]:
    """Initializes zeroed raw counters and derived metric placeholders for a day/bucket."""
    metrics: Dict[str, float] = {k: 0.0 for k in SUMMABLE_METRIC_KEYS}
    metrics.update(
        {
            "occupancy_pct": 0.0,
            "adr": 0.0,
            "revpar": 0.0,
            "room_nights_sold": 0.0,
            "new_guests_pct": 0.0,
            "repeat_guests_pct": 0.0,
            "cancellation_rate_pct": 0.0,
            "avg_length_of_stay": 0.0,
            "avg_cleaning_time_mins": 0.0,
        }
    )
    return metrics


def _compute_rate_metrics(counts: Dict[str, float], total_rooms_count: int, num_days: int) -> Dict[str, float]:
    """Computes ratio, percentage, and weighted average metrics from summed raw counters."""
    possible_rooms = total_rooms_count * max(num_days, 1)
    occupied = counts["occupied_rooms"]
    room_rev = counts["room_revenue"]

    occ_pct = (occupied / possible_rooms * 100.0) if possible_rooms > 0 else 0.0
    adr = (room_rev / occupied) if occupied > 0 else 0.0
    revpar = (room_rev / possible_rooms) if possible_rooms > 0 else 0.0

    new_g = counts["new_guests_count"]
    rep_g = counts["repeat_guests_count"]
    total_guest_checkins = new_g + rep_g
    new_pct = (new_g / total_guest_checkins * 100.0) if total_guest_checkins > 0 else 0.0
    rep_pct = (rep_g / total_guest_checkins * 100.0) if total_guest_checkins > 0 else 0.0

    scheduled = counts["_scheduled_bookings"]
    cancels_total = counts["cancellations_count"] + counts["no_shows_count"]
    cancel_rate = (cancels_total / scheduled * 100.0) if scheduled > 0 else 0.0

    alos = (counts["_los_nights_sum"] / counts["_los_stays_count"]) if counts["_los_stays_count"] > 0 else 0.0
    avg_clean = (counts["_hk_mins_sum"] / counts["_hk_timed_count"]) if counts["_hk_timed_count"] > 0 else 0.0

    return {
        "occupancy_pct": round(min(occ_pct, 100.0), 1),
        "adr": round(adr, 2),
        "revpar": round(revpar, 2),
        "room_nights_sold": round(occupied, 2),
        "new_guests_pct": round(new_pct, 1),
        "repeat_guests_pct": round(rep_pct, 1),
        "cancellation_rate_pct": round(min(cancel_rate, 100.0), 1),
        "avg_length_of_stay": round(alos, 1),
        "avg_cleaning_time_mins": round(avg_clean, 1),
    }


def resolve_date_range(
    preset: str,
    custom_from: Optional[date] = None,
    custom_to: Optional[date] = None,
) -> Tuple[date, date]:
    """Resolves standard date presets into concrete start and end dates."""
    today = business_today()
    p = (preset or "last_30_days").lower()

    if p == "today":
        return today, today
    elif p == "yesterday":
        y = today - timedelta(days=1)
        return y, y
    elif p == "last_7_days":
        return today - timedelta(days=6), today
    elif p == "last_14_days":
        return today - timedelta(days=13), today
    elif p == "last_30_days":
        return today - timedelta(days=29), today
    elif p in ("month_to_date", "this_month"):
        start = today.replace(day=1)
        return start, today
    elif p == "last_month":
        first_this = today.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        start_prev = last_prev.replace(day=1)
        return start_prev, last_prev
    elif p == "last_3_months":
        return today - timedelta(days=90), today
    elif p == "last_6_months":
        return today - timedelta(days=180), today
    elif p == "year_to_date":
        start_year = today.replace(month=1, day=1)
        return start_year, today
    elif p in ("last_1_year", "last_year"):
        return today - timedelta(days=364), today
    elif p == "custom" and custom_from and custom_to:
        if custom_from > custom_to:
            return custom_to, custom_from
        return custom_from, custom_to
    else:
        # Default fallback
        return today - timedelta(days=29), today


async def execute_custom_report(
    session: AsyncSession,
    client_id: int,
    outlet_ids: List[int],
    report_type: str,
    date_from: date,
    date_to: date,
    group_by: str = "daily",
    selected_metrics: Optional[List[str]] = None,
    filters: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Executes a custom report query based on selected metrics and group_by window.
    Strictly isolated by client_id and authorized outlet_ids.
    """
    metrics = selected_metrics if selected_metrics and len(selected_metrics) > 0 else ["room_revenue"]
    filters = filters or {}

    if (date_to - date_from).days > 730:
        raise ValueError("Report date range cannot exceed 730 days (2 years).")

    # Verify outlets
    outlets_res = await session.execute(select(Outlet).where(Outlet.client_id == client_id, Outlet.id.in_(outlet_ids)))
    outlets = outlets_res.scalars().all()
    outlet_names = [o.name for o in outlets] or ["All Selected Outlets"]

    # 1. Total rooms count in selected outlets for occupancy & RevPAR
    rooms_count_res = await session.execute(
        select(func.count(Room.id)).where(
            Room.client_id == client_id,
            Room.outlet_id.in_(outlet_ids),
            Room.is_active.is_(True),
        )
    )
    total_rooms_count = rooms_count_res.scalar() or 1

    # 2. Build time bucket series (Daily, Weekly, or Monthly)
    curr = date_from
    periods: List[Dict[str, Any]] = []

    if group_by == "monthly":
        # Group by year-month
        month_set = set()
        while curr <= date_to:
            m_key = curr.strftime("%Y-%m")
            if m_key not in month_set:
                month_set.add(m_key)
                m_start = max(curr.replace(day=1), date_from)
                if curr.month == 12:
                    next_month_first = curr.replace(year=curr.year + 1, month=1, day=1)
                else:
                    next_month_first = curr.replace(month=curr.month + 1, day=1)
                m_end = min(next_month_first - timedelta(days=1), date_to)

                periods.append(
                    {
                        "key": m_key,
                        "label": curr.strftime("%b '%y"),
                        "date_range": f"{m_start.strftime('%d %b')} – {m_end.strftime('%d %b')}",
                        "start": m_start,
                        "end": m_end,
                    }
                )
            curr += timedelta(days=1)
    elif group_by == "weekly":
        # Group by ISO week (Monday to Sunday)
        curr_week_start = date_from - timedelta(days=date_from.weekday())
        while curr_week_start <= date_to:
            curr_week_end = curr_week_start + timedelta(days=6)
            iso_year, iso_week, _ = curr_week_start.isocalendar()
            w_key = f"{iso_year}-W{iso_week:02d}"

            # Clamped range within selected report bounds
            active_start = max(curr_week_start, date_from)
            active_end = min(curr_week_end, date_to)

            if curr_week_start.month == curr_week_end.month:
                date_range_display = f"{curr_week_start.strftime('%d')} – {curr_week_end.strftime('%d %b')}"
            else:
                date_range_display = f"{curr_week_start.strftime('%d %b')} – {curr_week_end.strftime('%d %b')}"

            if not any(p["key"] == w_key for p in periods):
                periods.append(
                    {
                        "key": w_key,
                        "label": f"Week {iso_week}",
                        "date_range": date_range_display,
                        "start": active_start,
                        "end": active_end,
                    }
                )
            curr_week_start += timedelta(days=7)
    else:
        # Daily
        while curr <= date_to:
            periods.append(
                {
                    "key": curr.isoformat(),
                    "label": curr.strftime("%d %b"),
                    "date": curr,
                }
            )
            curr += timedelta(days=1)

    # 3. Fetch Line Items Revenue by category in range
    line_items_stmt = (
        select(
            func.date(FolioLineItem.posted_at).label("day"),
            FolioLineItem.charge_category,
            func.sum(FolioLineItem.total_amount).label("total"),
            func.sum(FolioLineItem.tax_amount).label("tax"),
        )
        .join(GuestFolio, GuestFolio.id == FolioLineItem.folio_id)
        .where(
            FolioLineItem.client_id == client_id,
            FolioLineItem.outlet_id.in_(outlet_ids),
            GuestFolio.status.notin_(["VOID", "CANCELLED"]),
            func.date(FolioLineItem.posted_at) >= date_from,
            func.date(FolioLineItem.posted_at) <= date_to,
        )
        .group_by(func.date(FolioLineItem.posted_at), FolioLineItem.charge_category)
    )
    line_items_res = await session.execute(line_items_stmt)
    line_items_data = line_items_res.all()

    # 4. Fetch Payments by method in range
    payments_stmt = (
        select(
            func.date(FolioPayment.payment_date).label("day"),
            FolioPayment.payment_method,
            func.sum(FolioPayment.amount).label("total"),
        )
        .where(
            FolioPayment.client_id == client_id,
            FolioPayment.outlet_id.in_(outlet_ids),
            FolioPayment.status == "SUCCESS",
            FolioPayment.transaction_type != "REFUND",
            func.date(FolioPayment.payment_date) >= date_from,
            func.date(FolioPayment.payment_date) <= date_to,
        )
        .group_by(func.date(FolioPayment.payment_date), FolioPayment.payment_method)
    )
    payments_res = await session.execute(payments_stmt)
    payments_data = payments_res.all()

    metrics_set = set(metrics)
    need_guest_history = bool(
        metrics_set
        & {
            "new_guests_count",
            "repeat_guests_count",
            "new_guests_pct",
            "repeat_guests_pct",
            "new_guest_revenue",
            "repeat_guest_revenue",
        }
    )
    need_guest_revenue = bool(metrics_set & {"new_guest_revenue", "repeat_guest_revenue"})
    need_hk = bool(metrics_set & {"housekeeping_completed_count", "avg_cleaning_time_mins"})
    need_maint = bool(metrics_set & {"ooo_room_nights", "maintenance_tickets_opened", "maintenance_tickets_resolved"})
    need_guest_profile = bool(metrics_set & {"vip_guests_count", "corporate_bookings_count"})
    need_res_details = bool(
        metrics_set
        & {
            "new_guests_count",
            "repeat_guests_count",
            "new_guests_pct",
            "repeat_guests_pct",
            "vip_guests_count",
            "corporate_bookings_count",
            "total_guests_in_house",
            "walkin_bookings",
            "direct_bookings",
            "whatsapp_bookings",
            "website_bookings",
            "cancellations_count",
            "no_shows_count",
            "cancellation_rate_pct",
            "avg_length_of_stay",
        }
    )

    # 5. Fetch Reservations in range for Occupancy, ADR, Channels, Guests & Cancellations
    allowed_statuses = (
        list(QUALIFYING_STAY_STATUSES) + ["CANCELLED", "NO_SHOW"]
        if need_res_details
        else list(QUALIFYING_STAY_STATUSES)
    )
    res_stmt = select(Reservation).where(
        Reservation.client_id == client_id,
        Reservation.outlet_id.in_(outlet_ids),
        Reservation.status.in_(allowed_statuses),
        or_(
            and_(Reservation.check_in_date <= date_to, Reservation.check_out_date >= date_from),
            and_(Reservation.check_in_date >= date_from, Reservation.check_in_date <= date_to),
        ),
    )
    if need_guest_profile:
        res_stmt = res_stmt.options(selectinload(Reservation.guest))
    res_rows = (await session.execute(res_stmt)).scalars().all()

    guest_li_rows: List[Any] = []
    if need_guest_revenue:
        guest_li_stmt = (
            select(
                func.date(FolioLineItem.posted_at).label("day"),
                FolioLineItem.total_amount,
                Reservation.id.label("res_id"),
                Reservation.guest_id.label("guest_id"),
                Reservation.check_in_date.label("check_in_date"),
            )
            .join(GuestFolio, FolioLineItem.folio_id == GuestFolio.id)
            .join(Reservation, GuestFolio.reservation_id == Reservation.id)
            .where(
                FolioLineItem.client_id == client_id,
                FolioLineItem.outlet_id.in_(outlet_ids),
                GuestFolio.status.notin_(["VOID", "CANCELLED"]),
                func.date(FolioLineItem.posted_at) >= date_from,
                func.date(FolioLineItem.posted_at) <= date_to,
            )
        )
        guest_li_rows = (await session.execute(guest_li_stmt)).all()

    first_stay_by_guest: Dict[int, Tuple[date, int]] = {}
    if need_guest_history:
        guest_ids = {int(r.guest_id) for r in res_rows if r.guest_id is not None}
        guest_ids.update(int(row.guest_id) for row in guest_li_rows if row.guest_id is not None)
        if guest_ids:
            history_stmt = select(
                Reservation.guest_id,
                Reservation.check_in_date,
                Reservation.id,
            ).where(
                Reservation.client_id == client_id,
                Reservation.guest_id.in_(list(guest_ids)),
                Reservation.status.in_(list(QUALIFYING_STAY_STATUSES)),
            )
            for gid, cin, rid in (await session.execute(history_stmt)).all():
                key = (cin, int(rid))
                prev = first_stay_by_guest.get(int(gid))
                if prev is None or key < prev:
                    first_stay_by_guest[int(gid)] = key

    hk_rows: List[Any] = []
    if need_hk:
        hk_stmt = select(
            HousekeepingTask.completed_at,
            HousekeepingTask.started_at,
            HousekeepingTask.updated_at,
        ).where(
            HousekeepingTask.client_id == client_id,
            HousekeepingTask.outlet_id.in_(outlet_ids),
            HousekeepingTask.status.in_(["COMPLETED", "INSPECTED"]),
            or_(
                and_(
                    HousekeepingTask.completed_at.is_not(None),
                    func.date(HousekeepingTask.completed_at) >= date_from,
                    func.date(HousekeepingTask.completed_at) <= date_to,
                ),
                and_(
                    HousekeepingTask.completed_at.is_(None),
                    func.date(HousekeepingTask.updated_at) >= date_from,
                    func.date(HousekeepingTask.updated_at) <= date_to,
                ),
            ),
        )
        hk_rows = (await session.execute(hk_stmt)).all()

    maint_rows: List[MaintenanceTicket] = []
    if need_maint:
        maint_stmt = select(MaintenanceTicket).where(
            MaintenanceTicket.client_id == client_id,
            MaintenanceTicket.outlet_id.in_(outlet_ids),
            or_(
                and_(
                    func.date(MaintenanceTicket.created_at) >= date_from,
                    func.date(MaintenanceTicket.created_at) <= date_to,
                ),
                and_(
                    MaintenanceTicket.status == "RESOLVED",
                    or_(
                        and_(
                            MaintenanceTicket.resolved_at.is_not(None),
                            func.date(MaintenanceTicket.resolved_at) >= date_from,
                            func.date(MaintenanceTicket.resolved_at) <= date_to,
                        ),
                        and_(
                            MaintenanceTicket.resolved_at.is_(None),
                            func.date(MaintenanceTicket.updated_at) >= date_from,
                            func.date(MaintenanceTicket.updated_at) <= date_to,
                        ),
                    ),
                ),
                and_(
                    MaintenanceTicket.is_room_ooo.is_(True),
                    MaintenanceTicket.blocked_from_date.is_not(None),
                    MaintenanceTicket.blocked_from_date <= date_to,
                    or_(
                        MaintenanceTicket.blocked_to_date.is_(None),
                        MaintenanceTicket.blocked_to_date >= date_from,
                    ),
                ),
            ),
        )
        maint_rows = (await session.execute(maint_stmt)).scalars().all()

    # Map raw data per day across the full date range
    day_metrics: Dict[date, Dict[str, float]] = {}
    curr_d = date_from
    while curr_d <= date_to:
        day_metrics[curr_d] = _empty_day_metrics()
        curr_d += timedelta(days=1)

    # Aggregate line items
    for row in line_items_data:
        d = _coerce_date(row.day)
        if d in day_metrics:
            amt = float(row.total or 0.0)
            tax = float(row.tax or 0.0)
            day_metrics[d]["tax_collected"] += tax
            day_metrics[d]["total_revenue"] += amt

            cat = str(row.charge_category or "").upper()
            if cat == "ROOM_CHARGE":
                day_metrics[d]["room_revenue"] += amt
            elif cat == "FOOD_BEVERAGE":
                day_metrics[d]["fb_revenue"] += amt
            else:
                day_metrics[d]["other_revenue"] += amt

    # Aggregate guest-attributed revenue
    for row in guest_li_rows:
        d = _coerce_date(row.day)
        if d in day_metrics:
            amt = float(row.total_amount or 0.0)
            gid = int(row.guest_id)
            first_key = first_stay_by_guest.get(gid)
            is_new = first_key is None or (row.check_in_date, int(row.res_id)) <= first_key
            if is_new:
                day_metrics[d]["new_guest_revenue"] += amt
            else:
                day_metrics[d]["repeat_guest_revenue"] += amt

    # Aggregate payments
    for row in payments_data:
        d = _coerce_date(row.day)
        if d in day_metrics:
            amt = float(row.total or 0.0)
            method = str(row.payment_method or "").upper()
            if method == "CASH":
                day_metrics[d]["cash_collected"] += amt
            elif method == "UPI_QR":
                day_metrics[d]["upi_collected"] += amt
            elif "CARD" in method:
                day_metrics[d]["card_collected"] += amt

    # Aggregate reservations (occupancy, arrivals, channels, guests, cancellations)
    channel_metric_map = {
        "WALKIN": "walkin_bookings",
        "DIRECT": "direct_bookings",
        "WHATSAPP": "whatsapp_bookings",
        "WEBSITE": "website_bookings",
    }

    for r in res_rows:
        status_u = str(getattr(r, "status", "RESERVED") or "RESERVED").upper()
        cin_d = r.check_in_date
        if cin_d in day_metrics:
            day_metrics[cin_d]["_scheduled_bookings"] += 1.0
            if status_u == "CANCELLED":
                day_metrics[cin_d]["cancellations_count"] += 1.0
                continue
            if status_u == "NO_SHOW":
                day_metrics[cin_d]["no_shows_count"] += 1.0
                continue
        elif status_u not in QUALIFYING_STAY_STATUSES:
            continue

        if cin_d in day_metrics:
            dm = day_metrics[cin_d]
            dm["arrivals_count"] += 1.0

            src_metric = channel_metric_map.get(str(getattr(r, "booking_source", "") or "").upper())
            if src_metric:
                dm[src_metric] += 1.0

            nights = max((r.check_out_date - cin_d).days, 1)
            dm["_los_nights_sum"] += float(nights)
            dm["_los_stays_count"] += 1.0

            if need_guest_profile:
                guest_obj = getattr(r, "guest", None)
                if guest_obj is not None:
                    vip_val = str(getattr(guest_obj, "vip_status", "STANDARD") or "STANDARD").upper()
                    if vip_val != "STANDARD":
                        dm["vip_guests_count"] += 1.0
                    if (getattr(guest_obj, "gst_number", None) or "").strip() or (
                        getattr(guest_obj, "company_name", None) or ""
                    ).strip():
                        dm["corporate_bookings_count"] += 1.0

            if need_guest_history and getattr(r, "guest_id", None) is not None:
                gid = int(r.guest_id)
                first_key = first_stay_by_guest.get(gid)
                is_new = first_key is None or (cin_d, int(r.id)) == first_key
                if is_new:
                    dm["new_guests_count"] += 1.0
                else:
                    dm["repeat_guests_count"] += 1.0

        # Check departures
        if r.check_out_date in day_metrics:
            day_metrics[r.check_out_date]["departures_count"] += 1.0

        # Occupied date range (include date_to and same-day hourly stays)
        pax = float(int(getattr(r, "adults_count", 1) or 0) + int(getattr(r, "children_count", 0) or 0))
        if cin_d == r.check_out_date:
            if cin_d in day_metrics:
                day_metrics[cin_d]["occupied_rooms"] += 1.0
                day_metrics[cin_d]["active_bookings"] += 1.0
                day_metrics[cin_d]["total_guests_in_house"] += pax
        else:
            start_d = max(cin_d, date_from)
            end_d = min(r.check_out_date, date_to + timedelta(days=1))
            curr_d = start_d
            while curr_d < end_d:
                if curr_d in day_metrics:
                    day_metrics[curr_d]["occupied_rooms"] += 1.0
                    day_metrics[curr_d]["active_bookings"] += 1.0
                    day_metrics[curr_d]["total_guests_in_house"] += pax
                curr_d += timedelta(days=1)

    # Aggregate housekeeping tasks
    for row in hk_rows:
        done_dt = row.completed_at or row.updated_at
        if done_dt is None:
            continue
        d = done_dt.date()
        if d in day_metrics:
            day_metrics[d]["housekeeping_completed_count"] += 1.0
            if row.completed_at and row.started_at and row.completed_at >= row.started_at:
                mins = (row.completed_at - row.started_at).total_seconds() / 60.0
                day_metrics[d]["_hk_mins_sum"] += mins
                day_metrics[d]["_hk_timed_count"] += 1.0

    # Aggregate maintenance tickets & OOO room-nights (deduplicated per room+day)
    ooo_room_days = set()
    for ticket in maint_rows:
        opened_d = ticket.created_at.date() if ticket.created_at else None
        if opened_d in day_metrics:
            day_metrics[opened_d]["maintenance_tickets_opened"] += 1.0

        if str(ticket.status or "").upper() == "RESOLVED":
            res_dt = ticket.resolved_at or ticket.updated_at
            res_d = res_dt.date() if res_dt else None
            if res_d in day_metrics:
                day_metrics[res_d]["maintenance_tickets_resolved"] += 1.0

        if (
            ticket.is_room_ooo
            and ticket.blocked_from_date is not None
            and str(ticket.status or "").upper() != "CANCELLED"
        ):
            ooo_end = ticket.blocked_to_date or (ticket.resolved_at.date() if ticket.resolved_at else date_to)
            curr_ooo = max(ticket.blocked_from_date, date_from)
            end_ooo = min(ooo_end, date_to)
            while curr_ooo <= end_ooo:
                if curr_ooo in day_metrics:
                    ooo_room_days.add((int(ticket.room_id), curr_ooo))
                curr_ooo += timedelta(days=1)

    for _, ooo_d in ooo_room_days:
        day_metrics[ooo_d]["ooo_room_nights"] += 1.0

    # Compute derived rates & weighted averages per day
    for _, vals in day_metrics.items():
        vals.update(_compute_rate_metrics(vals, total_rooms_count, num_days=1))

    # 6. Format Final Result Rows according to group_by
    rows: List[Dict[str, Any]] = []
    summary_totals: Dict[str, float] = {m: 0.0 for m in metrics}

    for p in periods:
        if group_by == "daily":
            target_d = p["date"]
            row_vals = day_metrics.get(target_d, {})
            row_item: Dict[str, Any] = {
                "period": p["label"],
                "date": target_d.isoformat(),
            }
            for m in metrics:
                val = round(row_vals.get(m, 0.0), 2)
                row_item[m] = val
                summary_totals[m] += val
        else:
            # Weekly or Monthly bucket: aggregate metrics across all days in range
            start_d = p["start"]
            end_d = p["end"]
            bucket_days = []
            curr_bucket_d = start_d
            while curr_bucket_d <= end_d:
                bucket_days.append(curr_bucket_d)
                curr_bucket_d += timedelta(days=1)

            num_days = max(len(bucket_days), 1)
            sum_metrics: Dict[str, float] = {k: 0.0 for k in SUMMABLE_METRIC_KEYS}

            for bd in bucket_days:
                if bd in day_metrics:
                    d_val = day_metrics[bd]
                    for smk in sum_metrics:
                        sum_metrics[smk] += d_val.get(smk, 0.0)

            bucket_computed = {
                **sum_metrics,
                **_compute_rate_metrics(sum_metrics, total_rooms_count, num_days=num_days),
            }

            row_item: Dict[str, Any] = {
                "period": p["label"],
                "date": start_d.isoformat(),
                "date_range": p.get("date_range", ""),
            }

            for m in metrics:
                val = round(bucket_computed.get(m, 0.0), 2)
                row_item[m] = val
                summary_totals[m] += val

        rows.append(row_item)

    # Round accumulated totals and compute full-period weighted rates for summary
    for m in summary_totals:
        summary_totals[m] = round(summary_totals[m], 2)

    if len(rows) > 0:
        total_days = max((date_to - date_from).days + 1, 1)
        period_counts = {k: sum(v[k] for v in day_metrics.values()) for k in SUMMABLE_METRIC_KEYS}
        period_rates = _compute_rate_metrics(period_counts, total_rooms_count, num_days=total_days)
        for rate_key, rate_val in period_rates.items():
            if rate_key in summary_totals:
                summary_totals[rate_key] = rate_val

    # 7. Build Recharts-ready Chart Series
    # Palette matching theme
    metric_colors = {
        "room_revenue": "#7c3aed",  # Purple
        "total_revenue": "#2563eb",  # Blue
        "fb_revenue": "#f59e0b",  # Amber
        "other_revenue": "#10b981",  # Emerald
        "tax_collected": "#6b7280",  # Zinc
        "cash_collected": "#14b8a6",  # Teal
        "upi_collected": "#8b5cf6",  # Violet
        "card_collected": "#ec4899",  # Pink
        "occupancy_pct": "#06b6d4",  # Cyan
        "adr": "#f97316",  # Orange
        "revpar": "#84cc16",  # Lime
        "arrivals_count": "#3b82f6",  # Sky
        "departures_count": "#ef4444",  # Red
        "active_bookings": "#a855f7",  # Purple
        # Guest & Loyalty
        "new_guests_count": "#22c55e",
        "repeat_guests_count": "#6366f1",
        "new_guests_pct": "#10b981",
        "repeat_guests_pct": "#8b5cf6",
        "new_guest_revenue": "#059669",
        "repeat_guest_revenue": "#4f46e5",
        "vip_guests_count": "#eab308",
        "corporate_bookings_count": "#0ea5e9",
        "total_guests_in_house": "#06b6d4",
        # Channels & Cancellations
        "walkin_bookings": "#f97316",
        "direct_bookings": "#2563eb",
        "whatsapp_bookings": "#16a34a",
        "website_bookings": "#9333ea",
        "cancellations_count": "#e11d48",
        "no_shows_count": "#dc2626",
        "cancellation_rate_pct": "#f43f5e",
        # Stay Behavior & Efficiency
        "avg_length_of_stay": "#0284c7",
        "room_nights_sold": "#7c3aed",
        # Housekeeping & Maintenance
        "housekeeping_completed_count": "#14b8a6",
        "avg_cleaning_time_mins": "#f59e0b",
        "ooo_room_nights": "#991b1b",
        "maintenance_tickets_opened": "#ea580c",
        "maintenance_tickets_resolved": "#15803d",
    }

    metric_labels = {
        "room_revenue": "Room Revenue (₹)",
        "total_revenue": "Total Revenue (₹)",
        "fb_revenue": "F&B Revenue (₹)",
        "other_revenue": "Other Revenue (₹)",
        "tax_collected": "Tax Collected (₹)",
        "cash_collected": "Cash Collected (₹)",
        "upi_collected": "UPI Collected (₹)",
        "card_collected": "Card Collected (₹)",
        "occupancy_pct": "Occupancy (%)",
        "adr": "ADR (₹)",
        "revpar": "RevPAR (₹)",
        "arrivals_count": "Arrivals",
        "departures_count": "Departures",
        "active_bookings": "Bookings",
        # Guest & Loyalty
        "new_guests_count": "New Guests",
        "repeat_guests_count": "Repeat Guests",
        "new_guests_pct": "New Guests (%)",
        "repeat_guests_pct": "Repeat Guests (%)",
        "new_guest_revenue": "New Guest Revenue (₹)",
        "repeat_guest_revenue": "Repeat Guest Revenue (₹)",
        "vip_guests_count": "VIP Guests",
        "corporate_bookings_count": "Corporate / GST Guests",
        "total_guests_in_house": "Total Guests / Pax",
        # Channels & Cancellations
        "walkin_bookings": "Walk-In Bookings",
        "direct_bookings": "Direct Bookings",
        "whatsapp_bookings": "WhatsApp Bookings",
        "website_bookings": "Website Bookings",
        "cancellations_count": "Cancellations",
        "no_shows_count": "No-Shows",
        "cancellation_rate_pct": "Cancellation & No-Show Rate (%)",
        # Stay Behavior & Efficiency
        "avg_length_of_stay": "Avg Length of Stay (nights)",
        "room_nights_sold": "Room Nights Sold",
        # Housekeeping & Maintenance
        "housekeeping_completed_count": "Rooms Cleaned",
        "avg_cleaning_time_mins": "Avg Turnaround (mins)",
        "ooo_room_nights": "OOO Room Nights",
        "maintenance_tickets_opened": "Maintenance Opened",
        "maintenance_tickets_resolved": "Maintenance Resolved",
    }

    chart_series = []
    for m in metrics:
        data_points = []
        for r in rows:
            data_points.append(
                {
                    "label": r["period"],
                    "value": float(r.get(m, 0.0)),
                }
            )
        chart_series.append(
            {
                "name": metric_labels.get(m, m.replace("_", " ").title()),
                "metric_key": m,
                "data": data_points,
                "color": metric_colors.get(m, "#7c3aed"),
            }
        )

    return {
        "meta": {
            "report_type": report_type,
            "total_rows": len(rows),
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "group_by": group_by,
            "outlet_names": outlet_names,
            "summary": summary_totals,
        },
        "rows": rows,
        "chart_series": chart_series,
    }

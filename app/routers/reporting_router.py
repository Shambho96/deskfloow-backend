import csv
import io
import re
from datetime import datetime, date
from typing import Optional, List
from fastapi import APIRouter, Depends, Query, HTTPException, status
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.core.dependencies import get_current_user_context
from app.core.context import UserContext
from app.core.rate_limit import export_rate_limiter
from app.services.reporting_service import execute_custom_report, resolve_date_range

router = APIRouter(prefix="/api/v1/reports", tags=["Reporting Exports"])


def _safe_csv_cell(value: object) -> object:
    """Neutralizes spreadsheet formula injection for string CSV cells."""
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{value}"
    return value


def _build_excel_bytes(
    report_type: str,
    start_d: date,
    end_d: date,
    selected_metrics: List[str],
    rows: list,
    summary: dict,
) -> io.BytesIO:
    """Builds a formatted .xlsx workbook in memory for the custom report."""
    wb = Workbook()
    ws = wb.active
    ws.title = (re.sub(r"[\[\]:*?/\\]", "_", report_type.replace("_", " ").title())[:31]) or "Report"

    headers = ["Period", "Date"] + [m.replace("_", " ").title() for m in selected_metrics]
    col_count = len(headers)

    # Title banner row
    title_text = f"{report_type.replace('_', ' ').title()} ({start_d} to {end_d})"
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=col_count)
    title_cell = ws.cell(row=1, column=1, value=title_text)
    title_cell.font = Font(name="Calibri", size=13, bold=True, color="111827")
    title_cell.alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[1].height = 24

    # Header row
    header_fill = PatternFill(start_color="4F46E5", end_color="4F46E5", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    thin_border = Border(
        left=Side(style="thin", color="E5E7EB"),
        right=Side(style="thin", color="E5E7EB"),
        top=Side(style="thin", color="E5E7EB"),
        bottom=Side(style="thin", color="E5E7EB"),
    )

    for col_idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=2, column=col_idx, value=h)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="right" if col_idx > 2 else "left", vertical="center")
        cell.border = thin_border
    ws.row_dimensions[2].height = 22

    # Data rows
    for row_idx, r in enumerate(rows, start=3):
        ws.cell(row=row_idx, column=1, value=_safe_csv_cell(r.get("period", ""))).border = thin_border
        ws.cell(row=row_idx, column=2, value=_safe_csv_cell(r.get("date", ""))).border = thin_border
        for m_idx, m in enumerate(selected_metrics, start=3):
            raw_val = r.get(m, 0.0)
            num_val = float(raw_val) if isinstance(raw_val, (int, float)) else _safe_csv_cell(raw_val)
            cell = ws.cell(row=row_idx, column=m_idx, value=num_val)
            cell.border = thin_border
            if isinstance(num_val, float):
                cell.number_format = "#,##0.00"
                cell.alignment = Alignment(horizontal="right")

    # Summary row
    sum_row_idx = len(rows) + 3
    sum_fill = PatternFill(start_color="F3F4F6", end_color="F3F4F6", fill_type="solid")
    sum_font = Font(name="Calibri", size=11, bold=True, color="111827")
    for col_idx in range(1, col_count + 1):
        if col_idx == 1:
            val: object = "TOTAL / AVG"
        elif col_idx == 2:
            val = "—"
        else:
            m_key = selected_metrics[col_idx - 3]
            raw_sum = summary.get(m_key, 0.0)
            val = float(raw_sum) if isinstance(raw_sum, (int, float)) else _safe_csv_cell(raw_sum)
        cell = ws.cell(row=sum_row_idx, column=col_idx, value=val)
        cell.fill = sum_fill
        cell.font = sum_font
        cell.border = thin_border
        if isinstance(val, float):
            cell.number_format = "#,##0.00"
            cell.alignment = Alignment(horizontal="right")

    # Auto-fit columns & freeze header
    for col_idx in range(1, col_count + 1):
        col_letter = get_column_letter(col_idx)
        max_len = max(
            (len(str(ws.cell(row=r_i, column=col_idx).value or "")) for r_i in range(2, sum_row_idx + 1)),
            default=12,
        )
        ws.column_dimensions[col_letter].width = max(14, min(36, max_len + 4))
    ws.freeze_panes = "A3"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


@router.get("/export", dependencies=[Depends(export_rate_limiter)])
async def export_report(
    report_type: str = Query("ROOM_REVENUE", description="Report domain/type code"),
    date_preset: str = Query("last_30_days"),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    group_by: str = Query("daily"),
    metrics: Optional[str] = Query(None, description="Comma-separated metric keys"),
    outlet_ids: Optional[str] = Query(None, description="Comma-separated outlet IDs"),
    export_format: str = Query("excel", description="excel, xlsx, csv, or json"),
    ctx: UserContext = Depends(get_current_user_context),
    db: AsyncSession = Depends(get_db),
):
    """
    Exports a custom report directly as a downloadable Excel (.xlsx), CSV, or JSON file.
    """
    # 1. Parse outlets (never fall back to hardcoded outlet [1])
    if outlet_ids:
        try:
            parsed_outlets = list(dict.fromkeys(int(x.strip()) for x in outlet_ids.split(",") if x.strip()))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid outlet_ids parameter.",
            ) from exc
    elif ctx.outlet_id:
        parsed_outlets = [int(ctx.outlet_id)]
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No outlet selected for export.")

    if not parsed_outlets:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No outlet selected for export.")

    # Security check: verify every requested outlet belongs to caller's client (for ALL roles including OWNER)
    from sqlalchemy import select as _select
    from app.models.outlet import Outlet as _Outlet

    owned_outlet_ids = set(
        (
            await db.execute(
                _select(_Outlet.id).where(
                    _Outlet.client_id == int(ctx.client_id),
                    _Outlet.id.in_(parsed_outlets),
                )
            )
        )
        .scalars()
        .all()
    )
    if not ctx.is_owner:
        allowed = set([int(x) for x in ctx.allowed_outlets] + ([int(ctx.outlet_id)] if ctx.outlet_id else []))
        owned_outlet_ids &= allowed

    for oid in parsed_outlets:
        if oid not in owned_outlet_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Unauthorized access to outlet #{oid}",
            )

    # 2. Parse metrics
    if metrics:
        selected_metrics = [m.strip() for m in metrics.split(",") if m.strip()]
    else:
        selected_metrics = ["room_revenue"]

    # 3. Parse dates safely
    try:
        d_from = datetime.strptime(date_from, "%Y-%m-%d").date() if date_from else None
        d_to = datetime.strptime(date_to, "%Y-%m-%d").date() if date_to else None
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid date format. Expected YYYY-MM-DD.",
        ) from exc
    start_d, end_d = resolve_date_range(date_preset, d_from, d_to)

    # 4. Execute report query
    try:
        raw = await execute_custom_report(
            session=db,
            client_id=int(ctx.client_id),
            outlet_ids=parsed_outlets,
            report_type=report_type,
            date_from=start_d,
            date_to=end_d,
            group_by=group_by,
            selected_metrics=selected_metrics,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    rows = raw["rows"]
    summary = raw["meta"]["summary"]

    # 5. Render output
    fmt = export_format.lower()
    if fmt == "json":
        return raw

    safe_report_type = re.sub(r"[^a-zA-Z0-9_-]", "_", report_type.lower())[:40] or "custom"

    if fmt in ("excel", "xlsx"):
        excel_buf = _build_excel_bytes(
            report_type=report_type,
            start_d=start_d,
            end_d=end_d,
            selected_metrics=selected_metrics,
            rows=rows,
            summary=summary,
        )
        filename = f"report_{safe_report_type}_{start_d}_{end_d}.xlsx"
        return StreamingResponse(
            excel_buf,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # Generate CSV
    output = io.StringIO()
    writer = csv.writer(output)

    # Header Row
    headers = ["Period", "Date"] + [_safe_csv_cell(m.replace("_", " ").title()) for m in selected_metrics]
    writer.writerow(headers)

    # Data Rows
    for r in rows:
        row_data = [_safe_csv_cell(r.get("period", "")), _safe_csv_cell(r.get("date", ""))]
        for m in selected_metrics:
            row_data.append(_safe_csv_cell(r.get(m, 0.0)))
        writer.writerow(row_data)

    # Summary Row
    summary_row = ["TOTAL / AVG", "—"]
    for m in selected_metrics:
        summary_row.append(_safe_csv_cell(summary.get(m, 0.0)))
    writer.writerow(summary_row)

    output.seek(0)
    filename = f"report_{safe_report_type}_{start_d}_{end_d}.csv"

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )

"""
Report Automation Service
CRUD operations for scheduled report automations and their execution logs.
"""

from typing import List, Optional
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.report_automation import ReportAutomation, ReportAutomationLog

VALID_FREQUENCIES = {"DAILY", "WEEKLY", "MONTHLY"}


def _validate_frequency(frequency: str) -> str:
    freq = (frequency or "").upper()
    if freq not in VALID_FREQUENCIES:
        raise ValueError(f"Invalid frequency '{frequency}'. Must be one of {sorted(VALID_FREQUENCIES)}.")
    return freq


async def list_automations(
    session: AsyncSession,
    client_id: int,
    outlet_id: Optional[int] = None,
) -> List[ReportAutomation]:
    stmt = (
        select(ReportAutomation)
        .where(ReportAutomation.client_id == client_id)
        .order_by(ReportAutomation.created_at.desc(), ReportAutomation.id.desc())
    )
    if outlet_id is not None:
        stmt = stmt.where(ReportAutomation.outlet_id == outlet_id)

    res = await session.execute(stmt)
    return list(res.scalars().all())


async def get_automation_by_id(
    session: AsyncSession,
    automation_id: int,
    client_id: int,
) -> ReportAutomation:
    res = await session.execute(
        select(ReportAutomation).where(
            ReportAutomation.id == automation_id,
            ReportAutomation.client_id == client_id,
        )
    )
    item = res.scalar_one_or_none()
    if not item:
        raise Exception(f"Report automation #{automation_id} not found.")
    return item


async def create_automation(
    session: AsyncSession,
    client_id: int,
    user_id: int,
    outlet_id: int,
    name: str,
    frequency: str,
    report_type: str,
    selected_metrics: List[str],
    group_by: str = "daily",
    date_range_preset: str = "yesterday",
    export_formats: Optional[List[str]] = None,
    description: Optional[str] = None,
    email_enabled: bool = True,
    email_recipients: Optional[List[str]] = None,
    whatsapp_enabled: bool = False,
    whatsapp_recipients: Optional[List[str]] = None,
) -> ReportAutomation:
    item = ReportAutomation(
        client_id=client_id,
        outlet_id=outlet_id,
        created_by_user_id=user_id,
        name=name.strip(),
        description=description.strip() if description else None,
        frequency=_validate_frequency(frequency),
        report_type=report_type or "ROOM_REVENUE",
        selected_metrics=selected_metrics or ["room_revenue"],
        group_by=group_by or "daily",
        date_range_preset=date_range_preset or "yesterday",
        export_formats=export_formats or ["excel"],
        email_enabled=email_enabled,
        email_recipients=email_recipients or [],
        whatsapp_enabled=whatsapp_enabled,
        whatsapp_recipients=whatsapp_recipients or [],
        is_active=True,
    )
    session.add(item)
    await session.commit()
    await session.refresh(item)
    return item


async def update_automation(
    session: AsyncSession,
    automation_id: int,
    client_id: int,
    name: Optional[str] = None,
    description: Optional[str] = None,
    frequency: Optional[str] = None,
    report_type: Optional[str] = None,
    selected_metrics: Optional[List[str]] = None,
    group_by: Optional[str] = None,
    date_range_preset: Optional[str] = None,
    export_formats: Optional[List[str]] = None,
    email_enabled: Optional[bool] = None,
    email_recipients: Optional[List[str]] = None,
    whatsapp_enabled: Optional[bool] = None,
    whatsapp_recipients: Optional[List[str]] = None,
) -> ReportAutomation:
    item = await get_automation_by_id(session, automation_id, client_id)

    if name is not None:
        item.name = name.strip()
    if description is not None:
        item.description = description.strip() or None
    if frequency is not None:
        item.frequency = _validate_frequency(frequency)
    if report_type is not None:
        item.report_type = report_type
    if selected_metrics is not None:
        item.selected_metrics = selected_metrics
    if group_by is not None:
        item.group_by = group_by
    if date_range_preset is not None:
        item.date_range_preset = date_range_preset
    if export_formats is not None:
        item.export_formats = export_formats
    if email_enabled is not None:
        item.email_enabled = email_enabled
    if email_recipients is not None:
        item.email_recipients = email_recipients
    if whatsapp_enabled is not None:
        item.whatsapp_enabled = whatsapp_enabled
    if whatsapp_recipients is not None:
        item.whatsapp_recipients = whatsapp_recipients

    await session.commit()
    await session.refresh(item)
    return item


async def toggle_automation(
    session: AsyncSession,
    automation_id: int,
    client_id: int,
    is_active: bool,
) -> ReportAutomation:
    item = await get_automation_by_id(session, automation_id, client_id)
    item.is_active = bool(is_active)
    await session.commit()
    await session.refresh(item)
    return item


async def delete_automation(
    session: AsyncSession,
    automation_id: int,
    client_id: int,
) -> bool:
    item = await get_automation_by_id(session, automation_id, client_id)
    await session.delete(item)
    await session.commit()
    return True


async def list_automation_logs(
    session: AsyncSession,
    automation_id: int,
    client_id: int,
    limit: int = 20,
    offset: int = 0,
) -> List[ReportAutomationLog]:
    await get_automation_by_id(session, automation_id, client_id)
    stmt = (
        select(ReportAutomationLog)
        .where(ReportAutomationLog.automation_id == automation_id)
        .order_by(ReportAutomationLog.triggered_at.desc(), ReportAutomationLog.id.desc())
        .limit(limit)
        .offset(offset)
    )
    res = await session.execute(stmt)
    return list(res.scalars().all())

from typing import List, Optional
import strawberry
from strawberry.types import Info

from app.db.session import AsyncSessionLocal
from app.graphql.helpers import allowed_outlet_set, get_auth_context, resolve_authorized_outlet
from app.graphql.types.report_automation_types import (
    ReportAutomationLogType,
    ReportAutomationType,
)
from app.services.report_automation_service import (
    get_automation_by_id,
    list_automation_logs,
    list_automations,
)


def map_automation_to_gql(a) -> ReportAutomationType:
    return ReportAutomationType(
        id=int(a.id),
        client_id=int(a.client_id),
        outlet_id=int(a.outlet_id),
        created_by_user_id=int(a.created_by_user_id),
        name=a.name,
        description=a.description,
        frequency=a.frequency,
        report_type=a.report_type,
        selected_metrics=[str(m) for m in (a.selected_metrics or [])],
        group_by=a.group_by,
        date_range_preset=a.date_range_preset,
        export_formats=[str(f) for f in (a.export_formats or ["excel"])],
        email_enabled=bool(a.email_enabled),
        email_recipients=[str(e) for e in (a.email_recipients or [])],
        whatsapp_enabled=bool(a.whatsapp_enabled),
        whatsapp_recipients=[str(w) for w in (a.whatsapp_recipients or [])],
        is_active=bool(a.is_active),
        last_run_at=a.last_run_at.isoformat() if a.last_run_at else None,
        last_status=a.last_status,
        created_at=a.created_at.isoformat() if hasattr(a.created_at, "isoformat") else str(a.created_at),
        updated_at=a.updated_at.isoformat() if hasattr(a.updated_at, "isoformat") else str(a.updated_at),
    )


def map_log_to_gql(log) -> ReportAutomationLogType:
    return ReportAutomationLogType(
        id=int(log.id),
        automation_id=int(log.automation_id),
        triggered_at=log.triggered_at.isoformat() if log.triggered_at else "",
        completed_at=log.completed_at.isoformat() if log.completed_at else None,
        duration_ms=int(log.duration_ms) if log.duration_ms is not None else None,
        status=log.status,
        channels_dispatched=log.channels_dispatched or {},
        file_urls=[str(u) for u in (log.file_urls or [])],
        error_details=log.error_details,
        created_at=log.created_at.isoformat() if hasattr(log.created_at, "isoformat") else str(log.created_at),
    )


@strawberry.type
class ReportAutomationQuery:
    @strawberry.field
    async def report_automations(
        self,
        info: Info,
        outlet_id: Optional[int] = None,
    ) -> List[ReportAutomationType]:
        ctx = get_auth_context(info)
        resolved_outlet_id = resolve_authorized_outlet(ctx, outlet_id)
        async with AsyncSessionLocal() as session:
            items = await list_automations(
                session=session,
                client_id=int(ctx.client_id),
                outlet_id=resolved_outlet_id,
            )
            return [map_automation_to_gql(a) for a in items]

    @strawberry.field
    async def report_automation(
        self,
        info: Info,
        id: int,
    ) -> ReportAutomationType:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            item = await get_automation_by_id(
                session=session,
                automation_id=id,
                client_id=int(ctx.client_id),
                allowed_outlets=list(allowed_outlet_set(ctx)),
                is_owner=ctx.is_owner,
            )
            return map_automation_to_gql(item)

    @strawberry.field
    async def report_automation_logs(
        self,
        info: Info,
        automation_id: int,
        limit: int = 20,
        offset: int = 0,
    ) -> List[ReportAutomationLogType]:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            logs = await list_automation_logs(
                session=session,
                automation_id=automation_id,
                client_id=int(ctx.client_id),
                limit=limit,
                offset=offset,
                allowed_outlets=list(allowed_outlet_set(ctx)),
                is_owner=ctx.is_owner,
            )
            return [map_log_to_gql(log) for log in logs]

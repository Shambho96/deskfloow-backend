import strawberry
from strawberry.types import Info

from app.db.session import AsyncSessionLocal
from app.graphql.helpers import get_auth_context
from app.graphql.queries.report_automation_queries import map_automation_to_gql
from app.graphql.types.report_automation_types import (
    CreateReportAutomationInput,
    ReportAutomationType,
    UpdateReportAutomationInput,
)
from app.services.report_automation_service import (
    create_automation,
    delete_automation,
    toggle_automation,
    update_automation,
)


@strawberry.type
class ReportAutomationMutation:
    @strawberry.mutation
    async def create_report_automation(
        self,
        info: Info,
        input: CreateReportAutomationInput,
    ) -> ReportAutomationType:
        ctx = get_auth_context(info)
        resolved_outlet_id = int(input.outlet_id) if input.outlet_id is not None else int(ctx.outlet_id or 1)
        async with AsyncSessionLocal() as session:
            item = await create_automation(
                session=session,
                client_id=int(ctx.client_id),
                user_id=int(ctx.user_id),
                outlet_id=resolved_outlet_id,
                name=input.name,
                description=input.description,
                frequency=input.frequency,
                report_type=input.report_type,
                selected_metrics=input.selected_metrics,
                group_by=input.group_by or "daily",
                date_range_preset=input.date_range_preset or "yesterday",
                export_formats=input.export_formats or ["excel"],
                email_enabled=True if input.email_enabled is None else input.email_enabled,
                email_recipients=input.email_recipients or [],
                whatsapp_enabled=False if input.whatsapp_enabled is None else input.whatsapp_enabled,
                whatsapp_recipients=input.whatsapp_recipients or [],
            )
            return map_automation_to_gql(item)

    @strawberry.mutation
    async def update_report_automation(
        self,
        info: Info,
        id: int,
        input: UpdateReportAutomationInput,
    ) -> ReportAutomationType:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            item = await update_automation(
                session=session,
                automation_id=id,
                client_id=int(ctx.client_id),
                name=input.name,
                description=input.description,
                frequency=input.frequency,
                report_type=input.report_type,
                selected_metrics=input.selected_metrics,
                group_by=input.group_by,
                date_range_preset=input.date_range_preset,
                export_formats=input.export_formats,
                email_enabled=input.email_enabled,
                email_recipients=input.email_recipients,
                whatsapp_enabled=input.whatsapp_enabled,
                whatsapp_recipients=input.whatsapp_recipients,
            )
            return map_automation_to_gql(item)

    @strawberry.mutation
    async def toggle_report_automation(
        self,
        info: Info,
        id: int,
        is_active: bool,
    ) -> ReportAutomationType:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            item = await toggle_automation(
                session=session,
                automation_id=id,
                client_id=int(ctx.client_id),
                is_active=is_active,
            )
            return map_automation_to_gql(item)

    @strawberry.mutation
    async def delete_report_automation(
        self,
        info: Info,
        id: int,
    ) -> bool:
        ctx = get_auth_context(info)
        async with AsyncSessionLocal() as session:
            return await delete_automation(
                session=session,
                automation_id=id,
                client_id=int(ctx.client_id),
            )

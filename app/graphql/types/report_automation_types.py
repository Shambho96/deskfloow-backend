from typing import List, Optional
import strawberry
from app.graphql.types.reporting_types import JSON


@strawberry.type
class ReportAutomationType:
    id: int
    client_id: int
    outlet_id: int
    created_by_user_id: int
    name: str
    description: Optional[str]
    frequency: str
    report_type: str
    selected_metrics: List[str]
    group_by: str
    date_range_preset: str
    export_formats: List[str]
    email_enabled: bool
    email_recipients: List[str]
    whatsapp_enabled: bool
    whatsapp_recipients: List[str]
    is_active: bool
    last_run_at: Optional[str] = None
    last_status: Optional[str] = None
    created_at: str
    updated_at: str


@strawberry.type
class ReportAutomationLogType:
    id: int
    automation_id: int
    triggered_at: str
    completed_at: Optional[str] = None
    duration_ms: Optional[int] = None
    status: str
    channels_dispatched: JSON
    file_urls: List[str]
    error_details: Optional[str] = None
    created_at: str


@strawberry.input
class CreateReportAutomationInput:
    name: str
    frequency: str
    report_type: str
    selected_metrics: List[str]
    group_by: Optional[str] = "daily"
    date_range_preset: Optional[str] = "yesterday"
    export_formats: Optional[List[str]] = None
    description: Optional[str] = None
    email_enabled: Optional[bool] = True
    email_recipients: Optional[List[str]] = None
    whatsapp_enabled: Optional[bool] = False
    whatsapp_recipients: Optional[List[str]] = None
    outlet_id: Optional[int] = None


@strawberry.input
class UpdateReportAutomationInput:
    name: Optional[str] = None
    description: Optional[str] = None
    frequency: Optional[str] = None
    report_type: Optional[str] = None
    selected_metrics: Optional[List[str]] = None
    group_by: Optional[str] = None
    date_range_preset: Optional[str] = None
    export_formats: Optional[List[str]] = None
    email_enabled: Optional[bool] = None
    email_recipients: Optional[List[str]] = None
    whatsapp_enabled: Optional[bool] = None
    whatsapp_recipients: Optional[List[str]] = None

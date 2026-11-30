from datetime import datetime
from typing import TYPE_CHECKING, List, Optional

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, BigIntPK

if TYPE_CHECKING:
    from app.models.client import Client
    from app.models.outlet import Outlet
    from app.models.user import User


class ReportAutomation(Base):
    """
    Stores a hotel outlet's scheduled report automation configuration.
    Processed at fixed platform schedules (DAILY 9AM, WEEKLY Mon 9AM, MONTHLY 1st 9AM IST).
    """

    __tablename__ = "report_automations"
    __table_args__ = (
        Index(
            "ix_report_automations_schedule_lookup",
            "client_id",
            "outlet_id",
            "frequency",
            "is_active",
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("clients.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    outlet_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("outlets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by_user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    name: Mapped[str] = mapped_column(String(150), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)

    # Fixed schedule frequency: 'DAILY' | 'WEEKLY' | 'MONTHLY'
    frequency: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    report_type: Mapped[str] = mapped_column(String(50), default="ROOM_REVENUE", nullable=False)
    selected_metrics: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    group_by: Mapped[str] = mapped_column(String(20), default="daily", nullable=False)
    date_range_preset: Mapped[str] = mapped_column(String(50), default="yesterday", nullable=False)
    export_formats: Mapped[list] = mapped_column(JSONB, default=lambda: ["excel"], nullable=False)

    email_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    email_recipients: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    whatsapp_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    whatsapp_recipients: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)

    client: Mapped["Client"] = relationship("Client")
    outlet: Mapped["Outlet"] = relationship("Outlet")
    created_by: Mapped["User"] = relationship("User")
    logs: Mapped[List["ReportAutomationLog"]] = relationship(
        "ReportAutomationLog",
        back_populates="automation",
        cascade="all, delete-orphan",
        order_by="ReportAutomationLog.triggered_at.desc()",
    )


class ReportAutomationLog(Base):
    """Execution history log for each ReportAutomation run by HRM-Crons."""

    __tablename__ = "report_automation_logs"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    automation_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("report_automations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    triggered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # 'RUNNING' | 'SUCCESS' | 'PARTIAL' | 'FAILED'
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    channels_dispatched: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    file_urls: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    error_details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    automation: Mapped["ReportAutomation"] = relationship("ReportAutomation", back_populates="logs")

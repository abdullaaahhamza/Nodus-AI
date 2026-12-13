"""Agent workflow runs, per-node execution logs, and human approvals."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType, TenantScoped, Timestamps, UUIDPk


class AgentWorkflow(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "agent_workflows"

    workflow_type: Mapped[str] = mapped_column(String(40))
    idempotency_key: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(25), default="running")
    location_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("stock_locations.id"))
    started_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    state: Mapped[dict] = mapped_column(JSONType, default=dict)  # last checkpoint
    steps_executed: Mapped[int] = mapped_column(Integer, default=0)
    max_steps: Mapped[int] = mapped_column(Integer, default=20)
    error: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("organization_id", "idempotency_key"),
        CheckConstraint(
            "status in ('running','awaiting_approval','completed','failed','rejected','no_action')",
            name="status",
        ),
    )


class AgentExecutionLog(UUIDPk, Base):
    __tablename__ = "agent_execution_logs"

    workflow_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_workflows.id", ondelete="CASCADE"), index=True)
    agent: Mapped[str] = mapped_column(String(60))
    node: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(20))
    input_summary: Mapped[dict] = mapped_column(JSONType, default=dict)
    output_summary: Mapped[dict] = mapped_column(JSONType, default=dict)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class HumanApproval(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "human_approvals"

    workflow_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_workflows.id"))
    subject_type: Mapped[str] = mapped_column(String(40))  # purchase_order | stock_adjustment
    subject_id: Mapped[str] = mapped_column(String(64))
    required_permission: Mapped[str] = mapped_column(String(60))
    summary: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (CheckConstraint("status in ('pending','approved','rejected','expired')", name="status"),)

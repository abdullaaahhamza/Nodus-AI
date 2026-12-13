"""In-app notifications with dedupe keys; delivery to email/SMS goes through channel adapters."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType, TenantScoped, Timestamps, UUIDPk


class Notification(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "notifications"

    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    permission_audience: Mapped[str | None] = mapped_column(String(60))  # broadcast to holders
    event_type: Mapped[str] = mapped_column(String(40))
    severity: Mapped[str] = mapped_column(String(10), default="info")
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    link: Mapped[str | None] = mapped_column(String(300))
    data: Mapped[dict] = mapped_column(JSONType, default=dict)
    dedupe_key: Mapped[str] = mapped_column(String(160))
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    channels: Mapped[dict] = mapped_column(JSONType, default=dict)  # {"email": "sent"|"failed"|...}

    __table_args__ = (
        UniqueConstraint("organization_id", "dedupe_key"),
        Index("ix_notif_org_created", "organization_id", "created_at"),
    )

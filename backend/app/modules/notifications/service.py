"""Notification creation with de-duplication. In-app delivery is the row itself; email/SMS/WhatsApp go
through channel adapters (console simulation until credentials are configured)."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.notifications.models import Notification


def notify(
    db: Session,
    org_id: uuid.UUID,
    *,
    event_type: str,
    title: str,
    body: str,
    dedupe_key: str,
    severity: str = "info",
    user_id: uuid.UUID | None = None,
    permission_audience: str | None = None,
    link: str | None = None,
    data: dict | None = None,
) -> Notification | None:
    existing = db.execute(
        select(Notification.id).where(Notification.organization_id == org_id, Notification.dedupe_key == dedupe_key)
    ).first()
    if existing:
        return None
    n = Notification(
        organization_id=org_id,
        user_id=user_id,
        permission_audience=permission_audience,
        event_type=event_type,
        severity=severity,
        title=title[:200],
        body=body,
        link=link,
        data=data or {},
        dedupe_key=dedupe_key[:160],
        channels={"in_app": "delivered"},
    )
    db.add(n)
    db.flush()
    return n

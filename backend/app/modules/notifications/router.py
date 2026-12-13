from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_auth_context
from app.core.errors import NotFound
from app.core.pagination import Page, PageParams, paginate
from app.core.security import utcnow
from app.db.session import get_db
from app.modules.notifications.models import Notification

router = APIRouter(prefix="/notifications", tags=["notifications"])


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    event_type: str
    severity: str
    title: str
    body: str
    link: str | None
    is_read: bool
    created_at: datetime


def _visible(ctx: AuthContext):
    perms = ctx.all_permissions()
    return (Notification.organization_id == ctx.org_id) & or_(
        Notification.user_id == ctx.user_id,
        (Notification.user_id.is_(None)) & (Notification.permission_audience.in_(perms)),
    )


@router.get("", response_model=Page[NotificationOut])
def list_notifications(
    params: PageParams = Depends(),
    unread_only: bool = False,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    stmt = select(Notification).where(_visible(ctx))
    if unread_only:
        stmt = stmt.where(Notification.is_read.is_(False))
    rows, total = paginate(db, stmt.order_by(Notification.created_at.desc()), params)
    return Page(items=rows, total=total, page=params.page, page_size=params.page_size)


@router.post("/{notification_id}/read", response_model=NotificationOut)
def mark_read(notification_id: uuid.UUID, ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)):
    n = db.execute(select(Notification).where(Notification.id == notification_id, _visible(ctx))).scalar_one_or_none()
    if n is None:
        raise NotFound("Notification not found")
    n.is_read, n.read_at = True, utcnow()
    db.commit()
    return n

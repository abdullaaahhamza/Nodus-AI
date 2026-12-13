"""Audit trail writer. Call inside the same transaction as the change being audited."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from app.modules.identity.models import AuditLog

if TYPE_CHECKING:
    from app.api.deps import AuthContext


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def record(
    db: Session,
    *,
    action: str,
    entity_type: str,
    entity_id: Any = None,
    ctx: AuthContext | None = None,
    org_id: uuid.UUID | None = None,
    actor_user_id: uuid.UUID | None = None,
    actor_type: str = "user",
    changes: dict | None = None,
    note: str | None = None,
) -> None:
    db.add(
        AuditLog(
            organization_id=ctx.org_id if ctx else org_id,
            actor_user_id=ctx.user_id if ctx else actor_user_id,
            actor_type=actor_type,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            changes=_jsonable(changes or {}),
            ip_address=ctx.ip if ctx else None,
            request_id=ctx.request_id if ctx else None,
            note=note,
        )
    )

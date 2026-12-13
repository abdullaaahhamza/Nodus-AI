"""Authentication context and permission dependencies. Every protected route goes through here; the
frontend's role checks are only cosmetic."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.errors import Forbidden, Unauthorized
from app.core.logging import org_id_var, user_id_var
from app.core.security import decode_access_token, utcnow
from app.db.session import get_db
from app.modules.identity.models import AuthSession, User

bearer = HTTPBearer(auto_error=False)


@dataclass
class AuthContext:
    user: User
    org_id: uuid.UUID
    session_id: uuid.UUID
    org_permissions: set[str] = field(default_factory=set)  # from org-wide role assignments
    location_permissions: dict[uuid.UUID, set[str]] = field(default_factory=dict)
    ip: str | None = None
    request_id: str | None = None

    @property
    def user_id(self) -> uuid.UUID:
        return self.user.id

    def all_permissions(self) -> set[str]:
        perms = set(self.org_permissions)
        for p in self.location_permissions.values():
            perms |= p
        return perms

    def has(self, permission: str, location_id: uuid.UUID | None = None) -> bool:
        if permission in self.org_permissions:
            return True
        if location_id is None:
            return False
        return permission in self.location_permissions.get(location_id, set())

    def has_anywhere(self, permission: str) -> bool:
        return permission in self.all_permissions()

    def require(self, permission: str, location_id: uuid.UUID | None = None) -> None:
        if not self.has(permission, location_id):
            scope = f" at location {location_id}" if location_id else ""
            raise Forbidden(f"Missing permission '{permission}'{scope}", code="permission_denied")

    def locations_for(self, permission: str) -> set[uuid.UUID] | None:
        """None = every location in the org; otherwise the explicit set the user may act on."""
        if permission in self.org_permissions:
            return None
        return {loc for loc, perms in self.location_permissions.items() if permission in perms}


def build_context(db: Session, user: User, session_id: uuid.UUID) -> AuthContext:
    if user.organization_id is None:
        raise Forbidden("Platform administrators cannot access tenant business endpoints")
    ctx = AuthContext(user=user, org_id=user.organization_id, session_id=session_id)
    for assignment in user.role_assignments:
        codes = assignment.role.permission_codes
        if assignment.location_id is None:
            ctx.org_permissions |= codes
        else:
            ctx.location_permissions.setdefault(assignment.location_id, set()).update(codes)
    return ctx


def get_auth_context(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> AuthContext:
    if creds is None or creds.scheme.lower() != "bearer":
        raise Unauthorized("Missing bearer token")
    try:
        payload = decode_access_token(creds.credentials)
    except jwt.ExpiredSignatureError as exc:
        raise Unauthorized("Access token expired", code="token_expired") from exc
    except jwt.InvalidTokenError as exc:
        raise Unauthorized("Invalid access token") from exc

    session = db.get(AuthSession, uuid.UUID(payload["sid"]))
    if session is None or session.revoked_at is not None or _aware(session.expires_at) < utcnow():
        raise Unauthorized("Session is no longer valid", code="session_revoked")
    user = db.execute(select(User).where(User.id == uuid.UUID(payload["sub"]))).scalar_one_or_none()
    if user is None or user.status != "active":
        raise Unauthorized("Account is not active", code="account_inactive")

    ctx = build_context(db, user, session.id)
    ctx.ip = request.client.host if request.client else None
    ctx.request_id = getattr(request.state, "request_id", None)
    org_id_var.set(str(ctx.org_id))
    user_id_var.set(str(user.id))
    if db.get_bind().dialect.name == "postgresql":
        # Feeds the row-level-security policies (migration 0002). Session-scoped so it survives the route's own
        # commits; get_db resets it when the request ends.
        db.execute(text("SELECT set_config('app.current_org', :org, false)"), {"org": str(ctx.org_id)})
    return ctx


def require(permission: str) -> Callable[..., AuthContext]:
    """Route-level gate: the user must hold the permission somewhere (org-wide or at some location).
    Services then apply location-level checks for the specific location being touched."""

    async def _dep(ctx: AuthContext = Depends(get_auth_context)) -> AuthContext:
        # async (no I/O here) so the log context below is set in the request's own context and is inherited by
        # the route; values set inside the threadpooled get_auth_context do not propagate.
        org_id_var.set(str(ctx.org_id))
        user_id_var.set(str(ctx.user.id))
        if not ctx.has_anywhere(permission):
            raise Forbidden(f"Missing permission '{permission}'", code="permission_denied")
        return ctx

    return _dep


def _aware(dt):  # noqa: ANN001, ANN202 - SQLite returns naive datetimes
    from datetime import UTC

    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)

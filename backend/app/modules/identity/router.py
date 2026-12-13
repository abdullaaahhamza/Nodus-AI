from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_auth_context, require
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.pagination import Page, PageParams, paginate
from app.core.ratelimit import limiter
from app.db.session import get_db
from app.modules.identity import service
from app.modules.identity.models import AuditLog, LoginHistory, Permission, Role, User
from app.modules.identity.schemas import (
    AcceptInviteRequest,
    AuditLogOut,
    ForgotPasswordRequest,
    InviteUserRequest,
    LoginHistoryOut,
    LoginRequest,
    MeOut,
    MfaEnableRequest,
    PermissionOut,
    RefreshRequest,
    RegisterRequest,
    ResetPasswordRequest,
    RoleAssignmentOut,
    RoleIn,
    RoleOut,
    TokenPair,
    UpdateUserRolesRequest,
    UserOut,
    VerifyEmailRequest,
)
from app.modules.organization.models import Organization

auth_router = APIRouter(prefix="/auth", tags=["auth"])
users_router = APIRouter(tags=["users & roles"])


def _client(request: Request) -> tuple[str | None, str | None]:
    return (request.client.host if request.client else None, request.headers.get("user-agent"))


def user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        phone=user.phone,
        status=user.status,
        email_verified=user.email_verified_at is not None,
        mfa_enabled=bool(user.mfa_secret),
        last_login_at=user.last_login_at,
        roles=[
            RoleAssignmentOut(role_code=a.role.code, role_name=a.role.name, location_id=a.location_id)
            for a in user.role_assignments
        ],
    )


def role_out(role: Role) -> RoleOut:
    return RoleOut(
        id=role.id,
        code=role.code,
        name=role.name,
        description=role.description,
        is_system=role.is_system,
        permissions=sorted(role.permission_codes),
    )


class Message(BaseModel):
    message: str


# ------------------------------------------------------------------ auth


@auth_router.post("/register", response_model=TokenPair, status_code=status.HTTP_201_CREATED)
def register(data: RegisterRequest, request: Request, db: Session = Depends(get_db)):
    ip, ua = _client(request)
    limiter.hit(f"register:{ip}", 5)
    _org, user = service.register_organization(db, data)
    tokens = service._issue_tokens(db, user, ip, ua)
    db.commit()
    return tokens


@auth_router.post("/login", response_model=TokenPair)
def login(data: LoginRequest, request: Request, db: Session = Depends(get_db)):
    ip, ua = _client(request)
    limiter.hit(f"login:{ip}:{data.email.lower()}", get_settings().login_rate_limit_per_minute)
    try:
        tokens = service.login(db, data, ip, ua)
    except AppError:
        db.commit()  # persist login history + lockout counters
        raise
    db.commit()
    return tokens


@auth_router.post("/refresh", response_model=TokenPair)
def refresh(data: RefreshRequest, request: Request, db: Session = Depends(get_db)):
    ip, ua = _client(request)
    try:
        tokens = service.refresh(db, data.refresh_token, ip, ua)
    except AppError:
        db.commit()  # persist reuse-detection revocation
        raise
    db.commit()
    return tokens


@auth_router.post("/logout", response_model=Message)
def logout(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)):
    service.logout(db, ctx)
    db.commit()
    return Message(message="Logged out")


@auth_router.post("/forgot-password", response_model=Message)
def forgot_password(data: ForgotPasswordRequest, request: Request, db: Session = Depends(get_db)):
    ip, _ = _client(request)
    limiter.hit(f"forgot:{ip}", 5)
    service.forgot_password(db, data.email)
    db.commit()
    return Message(message="If an account exists for that email, a reset link has been sent.")


@auth_router.post("/reset-password", response_model=Message)
def reset_password(data: ResetPasswordRequest, db: Session = Depends(get_db)):
    service.reset_password(db, data.token, data.new_password)
    db.commit()
    return Message(message="Password updated. Please sign in again.")


@auth_router.post("/verify-email", response_model=Message)
def verify_email(data: VerifyEmailRequest, db: Session = Depends(get_db)):
    service.verify_email(db, data.token)
    db.commit()
    return Message(message="Email verified")


@auth_router.post("/accept-invite", response_model=Message)
def accept_invite(data: AcceptInviteRequest, db: Session = Depends(get_db)):
    service.accept_invite(db, data.token, data.password)
    db.commit()
    return Message(message="Account activated. You can now sign in.")


@auth_router.get("/me", response_model=MeOut)
def me(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)):
    org = db.get(Organization, ctx.org_id)
    base = user_out(ctx.user).model_dump()
    return MeOut(
        **base,
        organization_id=ctx.org_id,
        organization_name=org.name if org else "",
        permissions=sorted(ctx.org_permissions),
        location_permissions={str(k): sorted(v) for k, v in ctx.location_permissions.items()},
    )


class MfaSetupOut(BaseModel):
    secret: str
    otpauth_uri: str


class MfaEnableIn(MfaEnableRequest):
    secret: str


@auth_router.post("/mfa/setup", response_model=MfaSetupOut)
def mfa_setup(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)):
    out = service.mfa_setup(db, ctx)
    db.commit()
    return out


@auth_router.post("/mfa/enable", response_model=Message)
def mfa_enable(data: MfaEnableIn, ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)):
    service.mfa_enable(db, ctx, data.secret, data.code)
    db.commit()
    return Message(message="Two-factor authentication enabled")


# ------------------------------------------------------------------ users & roles


@users_router.get("/users", response_model=Page[UserOut])
def list_users(
    params: PageParams = Depends(),
    q: str | None = None,
    ctx: AuthContext = Depends(require("user:read")),
    db: Session = Depends(get_db),
):
    stmt = select(User).where(User.organization_id == ctx.org_id)
    if q:
        stmt = stmt.where(User.full_name.ilike(f"%{q}%") | User.email.ilike(f"%{q}%"))
    rows, total = paginate(
        db,
        stmt.order_by(User.full_name),
        params,
        {"name": User.full_name, "email": User.email, "last_login": User.last_login_at},
    )
    return Page(items=[user_out(u) for u in rows], total=total, page=params.page, page_size=params.page_size)


@users_router.post("/users", response_model=UserOut, status_code=201)
def invite_user(
    data: InviteUserRequest, ctx: AuthContext = Depends(require("user:manage")), db: Session = Depends(get_db)
):
    ctx.require("user:manage")
    user = service.invite_user(db, ctx, data)
    db.commit()
    return user_out(user)


@users_router.put("/users/{user_id}/roles", response_model=UserOut)
def update_roles(
    user_id: uuid.UUID,
    data: UpdateUserRolesRequest,
    ctx: AuthContext = Depends(require("user:manage")),
    db: Session = Depends(get_db),
):
    ctx.require("user:manage")
    user = service.set_user_roles(db, ctx, user_id, data.roles)
    db.commit()
    return user_out(user)


class StatusIn(BaseModel):
    status: str


@users_router.post("/users/{user_id}/status", response_model=UserOut)
def set_status(
    user_id: uuid.UUID,
    data: StatusIn,
    ctx: AuthContext = Depends(require("user:manage")),
    db: Session = Depends(get_db),
):
    ctx.require("user:manage")
    user = service.set_user_status(db, ctx, user_id, data.status)
    db.commit()
    return user_out(user)


@users_router.get("/users/{user_id}/login-history", response_model=list[LoginHistoryOut])
def login_history(user_id: uuid.UUID, ctx: AuthContext = Depends(require("user:read")), db: Session = Depends(get_db)):
    service.get_org_user(db, ctx, user_id)
    rows = (
        db.execute(
            select(LoginHistory)
            .where(LoginHistory.user_id == user_id)
            .order_by(LoginHistory.created_at.desc())
            .limit(100)
        )
        .scalars()
        .all()
    )
    return rows


@users_router.get("/roles", response_model=list[RoleOut])
def list_roles(ctx: AuthContext = Depends(require("user:read")), db: Session = Depends(get_db)):
    roles = db.execute(select(Role).where(Role.organization_id == ctx.org_id).order_by(Role.name)).scalars()
    return [role_out(r) for r in roles]


@users_router.post("/roles", response_model=RoleOut, status_code=201)
def create_role(data: RoleIn, ctx: AuthContext = Depends(require("role:manage")), db: Session = Depends(get_db)):
    ctx.require("role:manage")
    role = service.create_role(db, ctx, data)
    db.commit()
    return role_out(role)


@users_router.get("/permissions", response_model=list[PermissionOut])
def list_permissions(ctx: AuthContext = Depends(require("user:read")), db: Session = Depends(get_db)):
    return [
        PermissionOut(code=p.code, description=p.description)
        for p in db.execute(select(Permission).order_by(Permission.code)).scalars()
    ]


@users_router.get("/audit-logs", response_model=Page[AuditLogOut])
def audit_logs(
    params: PageParams = Depends(),
    entity_type: str | None = None,
    action: str | None = None,
    ctx: AuthContext = Depends(require("audit:read")),
    db: Session = Depends(get_db),
):
    ctx.require("audit:read")
    stmt = select(AuditLog).where(AuditLog.organization_id == ctx.org_id)
    if entity_type:
        stmt = stmt.where(AuditLog.entity_type == entity_type)
    if action:
        stmt = stmt.where(AuditLog.action.startswith(action))
    rows, total = paginate(db, stmt.order_by(AuditLog.created_at.desc()), params)
    return Page(items=rows, total=total, page=params.page, page_size=params.page_size)

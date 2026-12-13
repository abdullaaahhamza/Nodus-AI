"""Authentication, onboarding, users and roles."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, _aware
from app.core import totp
from app.core.config import get_settings
from app.core.errors import BusinessRuleViolation, Conflict, Forbidden, NotFound, Unauthorized
from app.core.security import (
    create_access_token,
    hash_password,
    hash_token,
    needs_rehash,
    new_opaque_token,
    utcnow,
    verify_password,
)
from app.integrations.email import send_email
from app.modules.identity import audit
from app.modules.identity.models import (
    AuthSession,
    LoginHistory,
    OneTimeToken,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
)
from app.modules.identity.permissions import PERMISSIONS, SYSTEM_ROLES
from app.modules.identity.schemas import (
    InviteUserRequest,
    LoginRequest,
    RegisterRequest,
    RoleAssignmentIn,
    RoleIn,
    TokenPair,
)
from app.modules.organization.models import (
    Organization,
    OrganizationSubscription,
    StockLocation,
    SubscriptionPlan,
)

MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 15
TRIAL_DAYS = 14


# ---------------------------------------------------------------- bootstrap


def ensure_permissions(db: Session) -> None:
    existing = {p.code for p in db.execute(select(Permission)).scalars()}
    for code, description in PERMISSIONS.items():
        if code not in existing:
            db.add(Permission(code=code, description=description))
    db.flush()


def ensure_plans(db: Session) -> None:
    from decimal import Decimal

    plans = {
        "starter": (
            "Starter",
            Decimal("1499"),
            1,
            5,
            ["inventory", "medicines", "sales", "purchases", "standard_reports"],
        ),
        "professional": (
            "Professional",
            Decimal("3999"),
            3,
            20,
            [
                "inventory",
                "medicines",
                "sales",
                "purchases",
                "standard_reports",
                "forecasting",
                "expiry_intelligence",
                "supplier_analytics",
                "assistant",
                "advanced_reports",
            ],
        ),
        "enterprise": (
            "Enterprise",
            Decimal("12999"),
            100,
            1000,
            [
                "inventory",
                "medicines",
                "sales",
                "purchases",
                "standard_reports",
                "forecasting",
                "expiry_intelligence",
                "supplier_analytics",
                "assistant",
                "advanced_reports",
                "multi_branch",
                "multi_warehouse",
                "agents",
                "optimization",
                "custom_integrations",
            ],
        ),
    }
    existing = {p.code for p in db.execute(select(SubscriptionPlan)).scalars()}
    for code, (name, price, branches, users, features) in plans.items():
        if code not in existing:
            db.add(
                SubscriptionPlan(
                    code=code,
                    name=name,
                    monthly_price_inr=price,
                    max_branches=branches,
                    max_users=users,
                    features=features,
                )
            )
    db.flush()


def seed_system_roles(db: Session, org_id: uuid.UUID) -> dict[str, Role]:
    roles: dict[str, Role] = {}
    for code, (name, description, perms) in SYSTEM_ROLES.items():
        role = Role(organization_id=org_id, code=code, name=name, description=description, is_system=True)
        role.permissions = [RolePermission(permission_code=p) for p in sorted(perms)]
        db.add(role)
        roles[code] = role
    db.flush()
    return roles


# ---------------------------------------------------------------- registration & login


def register_organization(db: Session, data: RegisterRequest) -> tuple[Organization, User]:
    email = data.email.lower()
    if db.execute(select(User.id).where(User.email == email)).first():
        raise Conflict("An account with this email already exists", code="email_taken")
    ensure_permissions(db)
    ensure_plans(db)

    org = Organization(
        name=data.organization_name,
        org_type=data.organization_type,
        gstin=data.gstin,
        settings={"expiry_alert_days": get_settings().expiry_alert_days},
    )
    db.add(org)
    db.flush()
    branch = StockLocation(
        organization_id=org.id,
        kind="branch",
        code=data.branch_code,
        name=data.branch_name,
        state=data.state,
        state_code=data.state_code,
        gstin=data.gstin,
    )
    db.add(branch)
    roles = seed_system_roles(db, org.id)

    user = User(
        organization_id=org.id,
        email=email,
        full_name=data.full_name,
        phone=data.phone,
        password_hash=hash_password(data.password),
        status="active",
    )
    db.add(user)
    db.flush()
    db.add(UserRole(user_id=user.id, role_id=roles["org_owner"].id, location_id=None))

    trial_plan = db.execute(select(SubscriptionPlan).where(SubscriptionPlan.code == "professional")).scalar_one()
    now = utcnow()
    db.add(
        OrganizationSubscription(
            organization_id=org.id,
            plan_id=trial_plan.id,
            status="trialing",
            current_period_start=now,
            current_period_end=now + timedelta(days=TRIAL_DAYS),
        )
    )
    audit.record(
        db,
        action="organization.registered",
        entity_type="organization",
        entity_id=org.id,
        org_id=org.id,
        actor_user_id=user.id,
        changes={"name": org.name},
    )
    _send_verification(db, user)
    db.flush()
    return org, user


def _issue_one_time_token(db: Session, user: User, purpose: str, minutes: int) -> str:
    token = new_opaque_token()
    db.add(
        OneTimeToken(
            user_id=user.id,
            purpose=purpose,
            token_hash=hash_token(token),
            expires_at=utcnow() + timedelta(minutes=minutes),
        )
    )
    return token


def _consume_one_time_token(db: Session, token: str, purpose: str) -> User:
    row = db.execute(
        select(OneTimeToken).where(OneTimeToken.token_hash == hash_token(token), OneTimeToken.purpose == purpose)
    ).scalar_one_or_none()
    if row is None or row.used_at is not None or _aware(row.expires_at) < utcnow():
        raise BusinessRuleViolation("This link is invalid or has expired", code="invalid_token")
    row.used_at = utcnow()
    user = db.get(User, row.user_id)
    assert user is not None
    return user


def _send_verification(db: Session, user: User) -> None:
    token = _issue_one_time_token(db, user, "email_verification", 60 * 24)
    link = f"{get_settings().frontend_url}/verify-email?token={token}"
    send_email(user.email, "Verify your Nodus AI email", f"Hello {user.full_name},\n\nVerify: {link}\n")


def verify_email(db: Session, token: str) -> None:
    user = _consume_one_time_token(db, token, "email_verification")
    user.email_verified_at = utcnow()


def _record_login(
    db: Session, email: str, user: User | None, success: bool, reason: str | None, ip: str | None, ua: str | None
) -> None:
    db.add(
        LoginHistory(
            user_id=user.id if user else None,
            email_attempted=email,
            success=success,
            failure_reason=reason,
            ip_address=ip,
            user_agent=(ua or "")[:300],
        )
    )


def _issue_tokens(db: Session, user: User, ip: str | None, ua: str | None) -> TokenPair:
    settings = get_settings()
    refresh = new_opaque_token()
    session = AuthSession(
        user_id=user.id,
        refresh_token_hash=hash_token(refresh),
        ip_address=ip,
        user_agent=(ua or "")[:300],
        expires_at=utcnow() + timedelta(days=settings.refresh_token_days),
    )
    db.add(session)
    db.flush()
    access = create_access_token(user_id=user.id, org_id=user.organization_id, session_id=session.id)
    return TokenPair(access_token=access, refresh_token=refresh, expires_in=settings.access_token_minutes * 60)


def login(db: Session, data: LoginRequest, ip: str | None, ua: str | None) -> TokenPair:
    """Commits login-history rows even on failure (the caller commits after an exception too)."""
    email = data.email.lower()
    user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    generic = Unauthorized("Incorrect email or password", code="invalid_credentials")

    if user is None or user.password_hash is None:
        hash_password("timing-equaliser-not-a-real-password")  # keep response time uniform
        _record_login(db, email, None, False, "unknown_user", ip, ua)
        raise generic
    if user.locked_until and _aware(user.locked_until) > utcnow():
        _record_login(db, email, user, False, "locked", ip, ua)
        raise Unauthorized(
            "Account temporarily locked after repeated failures. Try again later.", code="account_locked"
        )
    if not verify_password(data.password, user.password_hash):
        user.failed_login_count += 1
        if user.failed_login_count >= MAX_FAILED_LOGINS:
            user.locked_until = utcnow() + timedelta(minutes=LOCKOUT_MINUTES)
            user.failed_login_count = 0
        _record_login(db, email, user, False, "bad_password", ip, ua)
        raise generic
    if user.status != "active":
        _record_login(db, email, user, False, f"status_{user.status}", ip, ua)
        raise Unauthorized("This account is not active", code="account_inactive")
    if user.mfa_secret:
        if not data.otp:
            raise Unauthorized("Enter the 6-digit code from your authenticator app", code="mfa_required")
        if not totp.verify(user.mfa_secret, data.otp):
            _record_login(db, email, user, False, "bad_otp", ip, ua)
            raise Unauthorized("Invalid authentication code", code="invalid_otp")

    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(data.password)
    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = utcnow()
    _record_login(db, email, user, True, None, ip, ua)
    return _issue_tokens(db, user, ip, ua)


def refresh(db: Session, refresh_token: str, ip: str | None, ua: str | None) -> TokenPair:
    token_hash = hash_token(refresh_token)
    session = db.execute(select(AuthSession).where(AuthSession.refresh_token_hash == token_hash)).scalar_one_or_none()
    if session is None:
        # Reuse of an already-rotated token => likely theft. Revoke the session it belonged to.
        stolen = db.execute(
            select(AuthSession).where(AuthSession.previous_token_hash == token_hash)
        ).scalar_one_or_none()
        if stolen and stolen.revoked_at is None:
            stolen.revoked_at, stolen.revoked_reason = utcnow(), "refresh_token_reuse"
        raise Unauthorized("Invalid refresh token", code="invalid_refresh")
    if session.revoked_at is not None or _aware(session.expires_at) < utcnow():
        raise Unauthorized("Session expired", code="session_revoked")
    user = db.get(User, session.user_id)
    if user is None or user.status != "active":
        raise Unauthorized("Account is not active", code="account_inactive")
    new_refresh = new_opaque_token()
    session.previous_token_hash = token_hash
    session.refresh_token_hash = hash_token(new_refresh)
    settings = get_settings()
    access = create_access_token(user_id=user.id, org_id=user.organization_id, session_id=session.id)
    return TokenPair(access_token=access, refresh_token=new_refresh, expires_in=settings.access_token_minutes * 60)


def logout(db: Session, ctx: AuthContext) -> None:
    session = db.get(AuthSession, ctx.session_id)
    if session and session.revoked_at is None:
        session.revoked_at, session.revoked_reason = utcnow(), "logout"


def revoke_all_sessions(db: Session, user_id: uuid.UUID, reason: str) -> None:
    for s in db.execute(
        select(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
    ).scalars():
        s.revoked_at, s.revoked_reason = utcnow(), reason


def forgot_password(db: Session, email: str) -> None:
    """Always succeeds from the caller's point of view (no account enumeration)."""
    user = db.execute(select(User).where(User.email == email.lower())).scalar_one_or_none()
    if user is None or user.status not in ("active", "invited"):
        return
    token = _issue_one_time_token(db, user, "password_reset", get_settings().password_reset_minutes)
    link = f"{get_settings().frontend_url}/reset-password?token={token}"
    send_email(
        user.email,
        "Reset your Nodus AI password",
        f"Hello {user.full_name},\n\nReset your password: {link}\n\nThe link expires in "
        f"{get_settings().password_reset_minutes} minutes. Ignore this email if you did not ask.\n",
    )


def reset_password(db: Session, token: str, new_password: str) -> None:
    user = _consume_one_time_token(db, token, "password_reset")
    user.password_hash = hash_password(new_password)
    user.failed_login_count, user.locked_until = 0, None
    revoke_all_sessions(db, user.id, "password_reset")
    audit.record(
        db,
        action="user.password_reset",
        entity_type="user",
        entity_id=user.id,
        org_id=user.organization_id,
        actor_user_id=user.id,
    )


def mfa_setup(db: Session, ctx: AuthContext) -> dict:
    secret = totp.new_secret()
    # Stored as pending until confirmed with a valid code (see mfa_enable).
    token = OneTimeToken(
        user_id=ctx.user_id,
        purpose="mfa_setup",
        token_hash=hash_token("mfa:" + secret),
        expires_at=utcnow() + timedelta(minutes=10),
    )
    db.add(token)
    return {"secret": secret, "otpauth_uri": totp.provisioning_uri(secret, ctx.user.email)}


def mfa_enable(db: Session, ctx: AuthContext, secret: str, code: str) -> None:
    row = db.execute(
        select(OneTimeToken).where(
            OneTimeToken.token_hash == hash_token("mfa:" + secret), OneTimeToken.user_id == ctx.user_id
        )
    ).scalar_one_or_none()
    if row is None or row.used_at or _aware(row.expires_at) < utcnow():
        raise BusinessRuleViolation("MFA setup expired; start again", code="mfa_setup_expired")
    if not totp.verify(secret, code):
        raise BusinessRuleViolation("Invalid code", code="invalid_otp")
    row.used_at = utcnow()
    ctx.user.mfa_secret = secret
    audit.record(db, ctx=ctx, action="user.mfa_enabled", entity_type="user", entity_id=ctx.user_id)


# ---------------------------------------------------------------- users & roles


def _resolve_assignments(
    db: Session, ctx: AuthContext, items: list[RoleAssignmentIn]
) -> list[tuple[Role, uuid.UUID | None]]:
    out = []
    for item in items:
        role = db.execute(
            select(Role).where(Role.organization_id == ctx.org_id, Role.code == item.role_code)
        ).scalar_one_or_none()
        if role is None:
            raise NotFound(f"Role '{item.role_code}' not found")
        if item.location_id is not None:
            loc = db.get(StockLocation, item.location_id)
            if loc is None or loc.organization_id != ctx.org_id:
                raise NotFound("Location not found")
        # Privilege-escalation guard: you cannot grant permissions you do not hold yourself.
        missing = role.permission_codes - ctx.all_permissions()
        if missing:
            raise Forbidden(f"You cannot grant role '{role.code}': it includes permissions you lack")
        if role.code == "org_owner" and not ctx.has("subscription:manage"):
            raise Forbidden("Only an organisation owner can grant the owner role")
        out.append((role, item.location_id))
    return out


def invite_user(db: Session, ctx: AuthContext, data: InviteUserRequest) -> User:
    email = data.email.lower()
    if db.execute(select(User.id).where(User.email == email)).first():
        raise Conflict("A user with this email already exists", code="email_taken")
    _enforce_user_limit(db, ctx.org_id)
    assignments = _resolve_assignments(db, ctx, data.roles)
    from app.core.india import normalize_phone

    user = User(
        organization_id=ctx.org_id,
        email=email,
        full_name=data.full_name,
        phone=normalize_phone(data.phone) if data.phone else None,
        status="invited",
    )
    db.add(user)
    db.flush()
    for role, loc in assignments:
        db.add(UserRole(user_id=user.id, role_id=role.id, location_id=loc, granted_by=ctx.user_id))
    token = _issue_one_time_token(db, user, "invitation", 60 * 72)
    send_email(
        email,
        "You're invited to Nodus AI",
        f"{ctx.user.full_name} invited you. Accept: {get_settings().frontend_url}/accept-invite?token={token}\n",
    )
    audit.record(
        db,
        ctx=ctx,
        action="user.invited",
        entity_type="user",
        entity_id=user.id,
        changes={"email": email, "roles": [(r.code, str(loc) if loc else None) for r, loc in assignments]},
    )
    db.flush()
    db.refresh(user)
    return user


def accept_invite(db: Session, token: str, password: str) -> None:
    user = _consume_one_time_token(db, token, "invitation")
    if user.status != "invited":
        raise BusinessRuleViolation("Invitation already used", code="invalid_token")
    user.password_hash = hash_password(password)
    user.status = "active"
    user.email_verified_at = utcnow()


def _enforce_user_limit(db: Session, org_id: uuid.UUID) -> None:
    from sqlalchemy import func

    sub = (
        db.execute(
            select(OrganizationSubscription)
            .where(OrganizationSubscription.organization_id == org_id)
            .order_by(OrganizationSubscription.created_at.desc())
        )
        .scalars()
        .first()
    )
    if sub is None:
        return
    count = db.execute(
        select(func.count())
        .select_from(User)
        .where(User.organization_id == org_id, User.status.in_(("active", "invited")))
    ).scalar_one()
    if count >= sub.plan.max_users:
        raise BusinessRuleViolation(
            f"Your plan allows {sub.plan.max_users} users. Upgrade to add more.", code="plan_limit"
        )


def get_org_user(db: Session, ctx: AuthContext, user_id: uuid.UUID) -> User:
    user = db.get(User, user_id)
    if user is None or user.organization_id != ctx.org_id:
        raise NotFound("User not found")
    return user


def set_user_status(db: Session, ctx: AuthContext, user_id: uuid.UUID, status: str) -> User:
    user = get_org_user(db, ctx, user_id)
    if user.id == ctx.user_id:
        raise BusinessRuleViolation("You cannot change your own account status")
    if status not in ("active", "suspended", "deactivated"):
        raise BusinessRuleViolation("Invalid status")
    old = user.status
    user.status = status
    if status != "active":
        revoke_all_sessions(db, user.id, f"account_{status}")
    audit.record(
        db,
        ctx=ctx,
        action="user.status_changed",
        entity_type="user",
        entity_id=user.id,
        changes={"from": old, "to": status},
    )
    return user


def set_user_roles(db: Session, ctx: AuthContext, user_id: uuid.UUID, items: list[RoleAssignmentIn]) -> User:
    user = get_org_user(db, ctx, user_id)
    if user.id == ctx.user_id:
        raise BusinessRuleViolation("You cannot change your own roles")
    assignments = _resolve_assignments(db, ctx, items)
    user.role_assignments.clear()
    db.flush()
    for role, loc in assignments:
        user.role_assignments.append(UserRole(role_id=role.id, location_id=loc, granted_by=ctx.user_id))
    db.flush()
    db.refresh(user)
    audit.record(
        db,
        ctx=ctx,
        action="user.roles_changed",
        entity_type="user",
        entity_id=user.id,
        changes={"roles": [(i.role_code, str(i.location_id) if i.location_id else None) for i in items]},
    )
    return user


def create_role(db: Session, ctx: AuthContext, data: RoleIn) -> Role:
    unknown = set(data.permissions) - set(PERMISSIONS)
    if unknown:
        raise BusinessRuleViolation(f"Unknown permissions: {sorted(unknown)}")
    if set(data.permissions) - ctx.all_permissions():
        raise Forbidden("A custom role cannot include permissions you do not hold")
    if db.execute(select(Role.id).where(Role.organization_id == ctx.org_id, Role.code == data.code)).first():
        raise Conflict("A role with this code exists")
    role = Role(
        organization_id=ctx.org_id, code=data.code, name=data.name, description=data.description, is_system=False
    )
    role.permissions = [RolePermission(permission_code=p) for p in sorted(set(data.permissions))]
    db.add(role)
    db.flush()
    audit.record(
        db,
        ctx=ctx,
        action="role.created",
        entity_type="role",
        entity_id=role.id,
        changes={"code": data.code, "permissions": sorted(data.permissions)},
    )
    return role


def now() -> datetime:
    return datetime.now(UTC)

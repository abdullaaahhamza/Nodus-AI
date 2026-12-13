from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.india import is_valid_gstin, normalize_phone


def _strong_password(value: str) -> str:
    if len(value) < 10:
        raise ValueError("Password must be at least 10 characters")
    classes = sum(bool(re.search(p, value)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^A-Za-z0-9]"))
    if classes < 3:
        raise ValueError("Use at least three of: lowercase, uppercase, digits, symbols")
    return value


Password = Annotated[str, AfterValidator(_strong_password)]


class RegisterRequest(BaseModel):
    organization_name: str = Field(min_length=2, max_length=200)
    organization_type: str = Field(default="retail_pharmacy")
    gstin: str | None = None
    full_name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    phone: str | None = None
    password: Password
    branch_name: str = Field(default="Main Branch", max_length=200)
    branch_code: str = Field(default="MAIN", pattern=r"^[A-Z0-9\-]{2,20}$")
    state: str | None = None
    state_code: str | None = Field(default=None, pattern=r"^[0-9]{2}$")

    @field_validator("gstin")
    @classmethod
    def _gstin(cls, v: str | None) -> str | None:
        if v and not is_valid_gstin(v):
            raise ValueError("Invalid GSTIN (format or checksum)")
        return v.upper() if v else v

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        return normalize_phone(v) if v else v


class LoginRequest(BaseModel):
    email: EmailStr
    password: str
    otp: str | None = Field(default=None, pattern=r"^[0-9]{6}$")


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"  # noqa: S105 - OAuth token type, not a secret
    expires_in: int


class RefreshRequest(BaseModel):
    refresh_token: str


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: Password


class AcceptInviteRequest(BaseModel):
    token: str
    password: Password


class VerifyEmailRequest(BaseModel):
    token: str


class MfaEnableRequest(BaseModel):
    code: str = Field(pattern=r"^[0-9]{6}$")


class RoleAssignmentIn(BaseModel):
    role_code: str
    location_id: uuid.UUID | None = None


class InviteUserRequest(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=2, max_length=150)
    phone: str | None = None
    roles: list[RoleAssignmentIn] = Field(min_length=1)


class UpdateUserRolesRequest(BaseModel):
    roles: list[RoleAssignmentIn]


class RoleAssignmentOut(BaseModel):
    role_code: str
    role_name: str
    location_id: uuid.UUID | None


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str
    phone: str | None
    status: str
    email_verified: bool
    mfa_enabled: bool
    last_login_at: datetime | None
    roles: list[RoleAssignmentOut]


class MeOut(UserOut):
    organization_id: uuid.UUID
    organization_name: str
    permissions: list[str]
    location_permissions: dict[str, list[str]]


class RoleIn(BaseModel):
    code: str = Field(pattern=r"^[a-z][a-z0-9_]{2,49}$")
    name: str = Field(min_length=2, max_length=100)
    description: str | None = None
    permissions: list[str]


class RoleOut(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    description: str | None
    is_system: bool
    permissions: list[str]


class PermissionOut(BaseModel):
    code: str
    description: str


class LoginHistoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email_attempted: str
    success: bool
    failure_reason: str | None
    ip_address: str | None
    user_agent: str | None
    created_at: datetime


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor_user_id: uuid.UUID | None
    actor_type: str
    action: str
    entity_type: str
    entity_id: str | None
    changes: dict
    ip_address: str | None
    created_at: datetime
    note: str | None

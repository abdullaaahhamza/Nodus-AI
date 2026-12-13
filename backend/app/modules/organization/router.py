"""Organisation profile, branches, warehouses and subscription."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require
from app.core.errors import BusinessRuleViolation, Conflict, NotFound
from app.core.india import is_valid_gstin, is_valid_pincode, normalize_phone
from app.db.session import get_db
from app.modules.identity import audit
from app.modules.organization.models import Organization, OrganizationSubscription, StockLocation

router = APIRouter(tags=["organization"])


class OrganizationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    legal_name: str | None
    gstin: str | None
    org_type: str
    timezone: str
    currency: str
    status: str
    is_demo: bool
    settings: dict


class OrganizationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    legal_name: str | None = None
    gstin: str | None = None
    timezone: str | None = None
    expiry_alert_days: list[int] | None = None
    adjustment_approval_threshold_inr: float | None = Field(default=None, ge=0)

    @field_validator("gstin")
    @classmethod
    def _g(cls, v: str | None) -> str | None:
        if v and not is_valid_gstin(v):
            raise ValueError("Invalid GSTIN")
        return v.upper() if v else v


class LocationIn(BaseModel):
    kind: Literal["branch", "warehouse"]
    code: str = Field(pattern=r"^[A-Z0-9\-]{2,20}$")
    name: str = Field(min_length=2, max_length=200)
    parent_branch_id: uuid.UUID | None = None
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    state: str | None = None
    state_code: str | None = Field(default=None, pattern=r"^[0-9]{2}$")
    pincode: str | None = None
    phone: str | None = None
    gstin: str | None = None
    drug_licence_number: str | None = None
    drug_licence_valid_until: date | None = None

    @field_validator("pincode")
    @classmethod
    def _pin(cls, v: str | None) -> str | None:
        if v and not is_valid_pincode(v):
            raise ValueError("Invalid PIN code")
        return v

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        return normalize_phone(v) if v else v

    @field_validator("gstin")
    @classmethod
    def _gstin(cls, v: str | None) -> str | None:
        if v and not is_valid_gstin(v):
            raise ValueError("Invalid GSTIN")
        return v.upper() if v else v


class LocationUpdate(BaseModel):
    name: str | None = None
    address_line1: str | None = None
    city: str | None = None
    state: str | None = None
    state_code: str | None = Field(default=None, pattern=r"^[0-9]{2}$")
    pincode: str | None = None
    phone: str | None = None
    drug_licence_number: str | None = None
    drug_licence_valid_until: date | None = None
    is_active: bool | None = None


class LocationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    kind: str
    code: str
    name: str
    parent_branch_id: uuid.UUID | None
    address_line1: str | None
    city: str | None
    state: str | None
    state_code: str | None
    pincode: str | None
    phone: str | None
    gstin: str | None
    drug_licence_number: str | None
    drug_licence_valid_until: date | None
    is_active: bool


class SubscriptionOut(BaseModel):
    plan_code: str
    plan_name: str
    status: str
    monthly_price_inr: Decimal
    current_period_end: datetime
    features: list[str]
    max_branches: int
    max_users: int
    branches_used: int
    billing_provider: str


def get_location(db: Session, ctx: AuthContext, location_id: uuid.UUID) -> StockLocation:
    loc = db.get(StockLocation, location_id)
    if loc is None or loc.organization_id != ctx.org_id:
        raise NotFound("Location not found")
    return loc


def current_subscription(db: Session, org_id: uuid.UUID) -> OrganizationSubscription | None:
    return (
        db.execute(
            select(OrganizationSubscription)
            .where(OrganizationSubscription.organization_id == org_id)
            .order_by(OrganizationSubscription.created_at.desc())
        )
        .scalars()
        .first()
    )


def has_feature(db: Session, org_id: uuid.UUID, feature: str) -> bool:
    sub = current_subscription(db, org_id)
    return bool(sub and sub.status in ("trialing", "active") and feature in sub.plan.features)


@router.get("/organizations/current", response_model=OrganizationOut)
def get_org(ctx: AuthContext = Depends(require("org:read")), db: Session = Depends(get_db)):
    return db.get(Organization, ctx.org_id)


@router.patch("/organizations/current", response_model=OrganizationOut)
def update_org(
    data: OrganizationUpdate, ctx: AuthContext = Depends(require("org:manage")), db: Session = Depends(get_db)
):
    ctx.require("org:manage")
    org = db.get(Organization, ctx.org_id)
    changes = data.model_dump(exclude_none=True)
    settings = dict(org.settings or {})
    for key in ("expiry_alert_days", "adjustment_approval_threshold_inr"):
        if key in changes:
            settings[key] = changes.pop(key)
    org.settings = settings
    for key, value in changes.items():
        setattr(org, key, value)
    audit.record(
        db,
        ctx=ctx,
        action="organization.updated",
        entity_type="organization",
        entity_id=org.id,
        changes=data.model_dump(exclude_none=True),
    )
    db.commit()
    return org


@router.get("/locations", response_model=list[LocationOut])
def list_locations(
    kind: Literal["branch", "warehouse"] | None = None,
    include_inactive: bool = False,
    ctx: AuthContext = Depends(require("location:read")),
    db: Session = Depends(get_db),
):
    stmt = select(StockLocation).where(StockLocation.organization_id == ctx.org_id)
    if kind:
        stmt = stmt.where(StockLocation.kind == kind)
    if not include_inactive:
        stmt = stmt.where(StockLocation.is_active.is_(True))
    allowed = ctx.locations_for("location:read")
    if allowed is not None:
        stmt = stmt.where(StockLocation.id.in_(allowed))
    return db.execute(stmt.order_by(StockLocation.kind, StockLocation.name)).scalars().all()


@router.get("/branches", response_model=list[LocationOut])
def list_branches(ctx: AuthContext = Depends(require("location:read")), db: Session = Depends(get_db)):
    return list_locations("branch", False, ctx, db)


@router.get("/warehouses", response_model=list[LocationOut])
def list_warehouses(ctx: AuthContext = Depends(require("location:read")), db: Session = Depends(get_db)):
    return list_locations("warehouse", False, ctx, db)


@router.post("/locations", response_model=LocationOut, status_code=201)
def create_location(
    data: LocationIn, ctx: AuthContext = Depends(require("location:manage")), db: Session = Depends(get_db)
):
    ctx.require("location:manage")
    if db.execute(
        select(StockLocation.id).where(StockLocation.organization_id == ctx.org_id, StockLocation.code == data.code)
    ).first():
        raise Conflict("A location with this code already exists")
    if data.parent_branch_id:
        get_location(db, ctx, data.parent_branch_id)
    sub = current_subscription(db, ctx.org_id)
    if sub:
        if data.kind == "warehouse" and "multi_warehouse" not in sub.plan.features:
            raise BusinessRuleViolation("Warehouses require the Enterprise plan", code="plan_limit")
        used = db.execute(
            select(func.count())
            .select_from(StockLocation)
            .where(
                StockLocation.organization_id == ctx.org_id,
                StockLocation.kind == "branch",
                StockLocation.is_active.is_(True),
            )
        ).scalar_one()
        if data.kind == "branch" and used >= sub.plan.max_branches:
            raise BusinessRuleViolation(f"Your plan allows {sub.plan.max_branches} branches", code="plan_limit")
    loc = StockLocation(organization_id=ctx.org_id, **data.model_dump())
    db.add(loc)
    db.flush()
    audit.record(
        db, ctx=ctx, action="location.created", entity_type="location", entity_id=loc.id, changes=data.model_dump()
    )
    db.commit()
    return loc


@router.patch("/locations/{location_id}", response_model=LocationOut)
def update_location(
    location_id: uuid.UUID,
    data: LocationUpdate,
    ctx: AuthContext = Depends(require("location:manage")),
    db: Session = Depends(get_db),
):
    ctx.require("location:manage", location_id)
    loc = get_location(db, ctx, location_id)
    changes = data.model_dump(exclude_unset=True)
    for key, value in changes.items():
        setattr(loc, key, value)
    audit.record(db, ctx=ctx, action="location.updated", entity_type="location", entity_id=loc.id, changes=changes)
    db.commit()
    return loc


@router.get("/subscription", response_model=SubscriptionOut)
def get_subscription(ctx: AuthContext = Depends(require("org:read")), db: Session = Depends(get_db)):
    sub = current_subscription(db, ctx.org_id)
    if sub is None:
        raise NotFound("No subscription")
    used = db.execute(
        select(func.count())
        .select_from(StockLocation)
        .where(StockLocation.organization_id == ctx.org_id, StockLocation.kind == "branch")
    ).scalar_one()
    return SubscriptionOut(
        plan_code=sub.plan.code,
        plan_name=sub.plan.name,
        status=sub.status,
        monthly_price_inr=sub.plan.monthly_price_inr,
        current_period_end=sub.current_period_end,
        features=sub.plan.features,
        max_branches=sub.plan.max_branches,
        max_users=sub.plan.max_users,
        branches_used=used,
        billing_provider=sub.billing_provider,
    )

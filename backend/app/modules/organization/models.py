"""Organisations (tenants), stock locations (branches + warehouses) and subscriptions."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, JSONType, TenantScoped, Timestamps, UUIDPk


class Organization(UUIDPk, Timestamps, Base):
    __tablename__ = "organizations"

    name: Mapped[str] = mapped_column(String(200))
    legal_name: Mapped[str | None] = mapped_column(String(250))
    gstin: Mapped[str | None] = mapped_column(String(15))
    org_type: Mapped[str] = mapped_column(String(30), default="retail_pharmacy")
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    status: Mapped[str] = mapped_column(String(20), default="active")
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    settings: Mapped[dict] = mapped_column(JSONType, default=dict)

    locations: Mapped[list[StockLocation]] = relationship(back_populates="organization")

    __table_args__ = (
        CheckConstraint(
            "org_type in ('retail_pharmacy','pharmacy_chain','hospital_pharmacy','distributor','wholesaler')",
            name="org_type",
        ),
        CheckConstraint("status in ('active','suspended','closed')", name="status"),
    )


class StockLocation(UUIDPk, Timestamps, TenantScoped, Base):
    """A branch (can sell) or a warehouse (stores only). Unified so inventory has one location key."""

    __tablename__ = "stock_locations"

    kind: Mapped[str] = mapped_column(String(12))
    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(200))
    parent_branch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("stock_locations.id"))
    address_line1: Mapped[str | None] = mapped_column(String(250))
    address_line2: Mapped[str | None] = mapped_column(String(250))
    city: Mapped[str | None] = mapped_column(String(100))
    state: Mapped[str | None] = mapped_column(String(100))
    state_code: Mapped[str | None] = mapped_column(String(2))
    pincode: Mapped[str | None] = mapped_column(String(6))
    phone: Mapped[str | None] = mapped_column(String(15))
    gstin: Mapped[str | None] = mapped_column(String(15))
    drug_licence_number: Mapped[str | None] = mapped_column(String(80))
    drug_licence_valid_until: Mapped[date | None] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    settings: Mapped[dict] = mapped_column(JSONType, default=dict)

    organization: Mapped[Organization] = relationship(back_populates="locations")

    __table_args__ = (
        UniqueConstraint("organization_id", "code"),
        CheckConstraint("kind in ('branch','warehouse')", name="kind"),
    )


class SubscriptionPlan(UUIDPk, Timestamps, Base):
    __tablename__ = "subscription_plans"

    code: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    monthly_price_inr: Mapped[Decimal]
    max_branches: Mapped[int] = mapped_column(Integer)
    max_users: Mapped[int] = mapped_column(Integer)
    features: Mapped[list] = mapped_column(JSONType, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class OrganizationSubscription(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "organization_subscriptions"

    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("subscription_plans.id"))
    status: Mapped[str] = mapped_column(String(20), default="trialing")
    current_period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    current_period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    billing_provider: Mapped[str] = mapped_column(String(30), default="manual")
    external_ref: Mapped[str | None] = mapped_column(String(120))

    plan: Mapped[SubscriptionPlan] = relationship()

    __table_args__ = (
        CheckConstraint("status in ('trialing','active','past_due','cancelled','expired')", name="status"),
    )

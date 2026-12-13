"""Customers, sales invoices, batch allocations, payments and returns. Financial rows are never updated
after posting except for status transitions (cancel/return), which are audited."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Qty, Rate, TenantScoped, Timestamps, UUIDPk


class Customer(UUIDPk, Timestamps, TenantScoped, Base):
    """Minimal customer record (DPDP Act 2023: data minimisation). No diagnosis or clinical fields."""

    __tablename__ = "customers"

    name: Mapped[str] = mapped_column(String(150))
    phone: Mapped[str | None] = mapped_column(String(15))
    gstin: Mapped[str | None] = mapped_column(String(15))  # B2B buyers only
    marketing_consent: Mapped[bool] = mapped_column(Boolean, default=False)
    consent_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    credit_allowed: Mapped[bool] = mapped_column(Boolean, default=False)

    __table_args__ = (UniqueConstraint("organization_id", "phone"),)


class Sale(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "sales"

    invoice_number: Mapped[str] = mapped_column(String(50))
    location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_locations.id"))
    customer_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("customers.id"))
    sold_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    status: Mapped[str] = mapped_column(String(25), default="completed")
    prescription_reference: Mapped[str | None] = mapped_column(String(120))
    doctor_name: Mapped[str | None] = mapped_column(String(150))
    subtotal: Mapped[Decimal]  # taxable value after discounts
    discount_total: Mapped[Decimal]
    cgst_total: Mapped[Decimal]
    sgst_total: Mapped[Decimal]
    igst_total: Mapped[Decimal]
    round_off: Mapped[Decimal]
    grand_total: Mapped[Decimal]
    amount_paid: Mapped[Decimal]
    payment_status: Mapped[str] = mapped_column(String(20), default="paid")
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    cancelled_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(Text)

    items: Mapped[list[SaleItem]] = relationship(cascade="all, delete-orphan", lazy="selectin")
    payments: Mapped[list[Payment]] = relationship(cascade="all, delete-orphan", lazy="selectin")

    __table_args__ = (
        UniqueConstraint("organization_id", "invoice_number"),
        CheckConstraint("status in ('completed','cancelled','partially_returned','returned')", name="status"),
        CheckConstraint("payment_status in ('paid','partial','credit')", name="payment_status"),
        Index("ix_sales_org_loc_sold", "organization_id", "location_id", "sold_at"),
    )


class SaleItem(UUIDPk, Base):
    __tablename__ = "sale_items"

    sale_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sales.id", ondelete="CASCADE"), index=True)
    medicine_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicines.id"), index=True)
    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicine_batches.id"))
    quantity: Mapped[Decimal] = mapped_column(Qty)
    quantity_returned: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
    unit_price: Mapped[Decimal]  # GST-inclusive selling price per unit
    mrp: Mapped[Decimal]
    discount_amount: Mapped[Decimal]
    taxable_value: Mapped[Decimal]
    gst_rate: Mapped[Decimal] = mapped_column(Rate)
    tax_amount: Mapped[Decimal]
    line_total: Mapped[Decimal]
    unit_cost: Mapped[Decimal]  # batch purchase price, for margin reporting

    __table_args__ = (
        CheckConstraint("quantity > 0", name="qty_pos"),
        CheckConstraint("quantity_returned >= 0 AND quantity_returned <= quantity", name="returned"),
    )


class Payment(UUIDPk, Base):
    __tablename__ = "payments"

    sale_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sales.id", ondelete="CASCADE"), index=True)
    method: Mapped[str] = mapped_column(String(20))
    amount: Mapped[Decimal]
    reference: Mapped[str | None] = mapped_column(String(100))  # UPI RRN / card auth code
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("method in ('cash','card','upi','credit','wallet','other')", name="method"),
        CheckConstraint("amount > 0", name="amount_pos"),
    )


class SalesReturn(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "sales_returns"

    return_number: Mapped[str] = mapped_column(String(50))
    sale_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sales.id"))
    location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_locations.id"))
    reason: Mapped[str] = mapped_column(String(300))
    refund_amount: Mapped[Decimal]
    refund_method: Mapped[str] = mapped_column(String(20))
    restock: Mapped[bool] = mapped_column(Boolean, default=True)
    approved_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))

    items: Mapped[list[SalesReturnItem]] = relationship(cascade="all, delete-orphan", lazy="selectin")

    __table_args__ = (UniqueConstraint("organization_id", "return_number"),)


class SalesReturnItem(UUIDPk, Base):
    __tablename__ = "sales_return_items"

    sales_return_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sales_returns.id", ondelete="CASCADE"))
    sale_item_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sale_items.id"))
    quantity: Mapped[Decimal] = mapped_column(Qty)
    refund_amount: Mapped[Decimal]

    __table_args__ = (CheckConstraint("quantity > 0", name="qty_pos"),)

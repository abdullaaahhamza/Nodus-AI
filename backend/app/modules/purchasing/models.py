"""Suppliers, purchase orders and goods receipts."""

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
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, JSONType, Qty, Rate, TenantScoped, Timestamps, UUIDPk
from app.modules.catalog.models import Medicine


class Supplier(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "suppliers"

    name: Mapped[str] = mapped_column(String(200))
    code: Mapped[str] = mapped_column(String(30))
    gstin: Mapped[str | None] = mapped_column(String(15))
    drug_licence_number: Mapped[str | None] = mapped_column(String(80))
    contact_person: Mapped[str | None] = mapped_column(String(150))
    email: Mapped[str | None] = mapped_column(String(254))
    phone: Mapped[str | None] = mapped_column(String(15))
    address: Mapped[str | None] = mapped_column(Text)
    state_code: Mapped[str | None] = mapped_column(String(2))
    categories: Mapped[list] = mapped_column(JSONType, default=list)
    payment_terms_days: Mapped[int] = mapped_column(Integer, default=30)
    lead_time_days: Mapped[int] = mapped_column(Integer, default=3)
    minimum_order_value: Mapped[Decimal] = mapped_column(default=Decimal("0"))
    credit_limit: Mapped[Decimal] = mapped_column(default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(20), default="active")

    __table_args__ = (
        UniqueConstraint("organization_id", "code"),
        CheckConstraint("status in ('active','on_hold','blocked','inactive')", name="status"),
        CheckConstraint("lead_time_days >= 0", name="lead_time"),
    )


class SupplierMedicine(UUIDPk, Timestamps, TenantScoped, Base):
    """What a supplier sells us, at what price, with which MOQ / pack multiple."""

    __tablename__ = "supplier_medicines"

    supplier_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("suppliers.id", ondelete="CASCADE"))
    medicine_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicines.id", ondelete="CASCADE"))
    unit_price: Mapped[Decimal]
    min_order_qty: Mapped[Decimal] = mapped_column(Qty, default=Decimal("1"))
    pack_multiple: Mapped[Decimal] = mapped_column(Qty, default=Decimal("1"))
    is_preferred: Mapped[bool] = mapped_column(Boolean, default=False)

    __table_args__ = (UniqueConstraint("supplier_id", "medicine_id"),)


PO_STATUSES = ("draft", "submitted", "approved", "partially_received", "received", "cancelled", "rejected")


class PurchaseOrder(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "purchase_orders"

    po_number: Mapped[str] = mapped_column(String(40))
    supplier_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("suppliers.id"))
    location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_locations.id"))
    status: Mapped[str] = mapped_column(String(25), default="draft")
    source: Mapped[str] = mapped_column(String(20), default="manual")  # manual | agent | recommendation
    expected_delivery_date: Mapped[date | None] = mapped_column(Date)
    subtotal: Mapped[Decimal] = mapped_column(default=Decimal("0"))
    tax_total: Mapped[Decimal] = mapped_column(default=Decimal("0"))
    grand_total: Mapped[Decimal] = mapped_column(default=Decimal("0"))
    notes: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    supplier: Mapped[Supplier] = relationship(lazy="joined")
    items: Mapped[list[PurchaseOrderItem]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", back_populates="order"
    )

    __table_args__ = (
        UniqueConstraint("organization_id", "po_number"),
        CheckConstraint(f"status in {PO_STATUSES}", name="status"),
    )


class PurchaseOrderItem(UUIDPk, Base):
    __tablename__ = "purchase_order_items"

    purchase_order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("purchase_orders.id", ondelete="CASCADE"), index=True
    )
    medicine_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicines.id"))
    quantity: Mapped[Decimal] = mapped_column(Qty)
    quantity_received: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
    unit_price: Mapped[Decimal]
    gst_rate: Mapped[Decimal] = mapped_column(Rate)
    line_total: Mapped[Decimal]

    order: Mapped[PurchaseOrder] = relationship(back_populates="items")
    medicine: Mapped[Medicine] = relationship(lazy="joined")

    __table_args__ = (
        CheckConstraint("quantity > 0", name="qty_pos"),
        CheckConstraint("quantity_received >= 0", name="received_nonneg"),
    )


class GoodsReceipt(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "goods_receipts"

    grn_number: Mapped[str] = mapped_column(String(40))
    purchase_order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("purchase_orders.id"))
    supplier_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("suppliers.id"))
    location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_locations.id"))
    supplier_invoice_number: Mapped[str | None] = mapped_column(String(60))
    supplier_invoice_date: Mapped[date | None] = mapped_column(Date)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    total_value: Mapped[Decimal] = mapped_column(default=Decimal("0"))
    received_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))

    items: Mapped[list[GoodsReceiptItem]] = relationship(cascade="all, delete-orphan", lazy="selectin")

    __table_args__ = (
        UniqueConstraint("organization_id", "grn_number"),
        # A supplier invoice can only be booked once (duplicate purchase entry guard).
        UniqueConstraint("organization_id", "supplier_id", "supplier_invoice_number"),
    )


class GoodsReceiptItem(UUIDPk, Base):
    __tablename__ = "goods_receipt_items"

    goods_receipt_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("goods_receipts.id", ondelete="CASCADE"), index=True)
    purchase_order_item_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("purchase_order_items.id"))
    medicine_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicines.id"))
    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicine_batches.id"))
    quantity: Mapped[Decimal] = mapped_column(Qty)
    free_quantity: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
    unit_price: Mapped[Decimal]

    __table_args__ = (CheckConstraint("quantity > 0", name="qty_pos"),)

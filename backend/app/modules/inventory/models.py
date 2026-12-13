"""Batches, per-location stock, the immutable stock movement ledger, adjustments and transfers."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Qty, TenantScoped, Timestamps, UUIDPk
from app.modules.catalog.models import Medicine

BATCH_STATUSES = ("active", "quarantined", "recalled", "expired", "exhausted")


class MedicineBatch(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "medicine_batches"

    medicine_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicines.id"), index=True)
    batch_number: Mapped[str] = mapped_column(String(60))
    manufacturing_date: Mapped[date | None] = mapped_column(Date)
    expiry_date: Mapped[date] = mapped_column(Date, index=True)
    supplier_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("suppliers.id"))
    purchase_price: Mapped[Decimal]  # per unit, excluding GST
    mrp: Mapped[Decimal]  # per unit, GST inclusive (Indian MRP convention)
    selling_price: Mapped[Decimal]  # per unit, GST inclusive, must be <= MRP
    gst_rate: Mapped[Decimal] = mapped_column(default=Decimal("12"))
    status: Mapped[str] = mapped_column(String(20), default="active")
    status_reason: Mapped[str | None] = mapped_column(String(300))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    medicine: Mapped[Medicine] = relationship(lazy="joined")

    __table_args__ = (
        UniqueConstraint("organization_id", "medicine_id", "batch_number"),
        CheckConstraint("selling_price <= mrp", name="price_le_mrp"),
        CheckConstraint("purchase_price >= 0 AND mrp > 0 AND selling_price > 0", name="prices_pos"),
        CheckConstraint("manufacturing_date IS NULL OR manufacturing_date < expiry_date", name="mfg_before_exp"),
        CheckConstraint(f"status in {BATCH_STATUSES}", name="status"),
    )


class InventoryItem(UUIDPk, Timestamps, TenantScoped, Base):
    """Quantity of one batch at one location. Rows are locked FOR UPDATE on every change."""

    __tablename__ = "inventory_items"

    location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_locations.id"), index=True)
    medicine_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicines.id"), index=True)
    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicine_batches.id"), index=True)
    quantity_on_hand: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
    quantity_reserved: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
    quantity_blocked: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))  # damaged / quarantined
    bin_location: Mapped[str | None] = mapped_column(String(40))

    batch: Mapped[MedicineBatch] = relationship(lazy="joined")

    __table_args__ = (
        UniqueConstraint("location_id", "batch_id"),
        CheckConstraint("quantity_on_hand >= 0", name="on_hand_nonneg"),
        CheckConstraint("quantity_reserved >= 0 AND quantity_reserved <= quantity_on_hand", name="reserved"),
        CheckConstraint("quantity_blocked >= 0", name="blocked_nonneg"),
        Index("ix_inv_org_loc_med", "organization_id", "location_id", "medicine_id"),
    )


MOVEMENT_TYPES = (
    "opening",
    "purchase_receipt",
    "sale",
    "sale_return",
    "supplier_return",
    "adjustment_in",
    "adjustment_out",
    "transfer_out",
    "transfer_in",
    "damage",
    "quarantine",
    "release",
    "expiry_writeoff",
    "issue",
    "reconciliation",
)


class StockMovement(UUIDPk, Base):
    """Immutable ledger. `quantity` is the signed change to quantity_on_hand at `location_id`
    (block/unblock moves record the change to the saleable pool)."""

    __tablename__ = "stock_movements"

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id"), index=True)
    location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_locations.id"))
    counterpart_location_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("stock_locations.id"))
    medicine_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicines.id"))
    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicine_batches.id"))
    movement_type: Mapped[str] = mapped_column(String(30))
    quantity: Mapped[Decimal] = mapped_column(Qty)
    balance_after: Mapped[Decimal] = mapped_column(Qty)
    unit_cost: Mapped[Decimal]
    reference_type: Mapped[str | None] = mapped_column(String(40))
    reference_id: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(String(300))
    approval_status: Mapped[str] = mapped_column(String(20), default="not_required")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)

    __table_args__ = (
        CheckConstraint(f"movement_type in {MOVEMENT_TYPES}", name="movement_type"),
        CheckConstraint("quantity <> 0", name="nonzero"),
        Index("ix_mov_org_med_created", "organization_id", "medicine_id", "created_at"),
        Index("ix_mov_org_loc_created", "organization_id", "location_id", "created_at"),
        Index("ix_mov_ref", "reference_type", "reference_id"),
    )


class StockAdjustment(UUIDPk, Timestamps, TenantScoped, Base):
    """Adjustment request. Above the value threshold it waits for `inventory:adjust_approve`."""

    __tablename__ = "stock_adjustments"

    location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_locations.id"))
    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicine_batches.id"))
    quantity_delta: Mapped[Decimal] = mapped_column(Qty)
    value_impact: Mapped[Decimal]
    reason_code: Mapped[str] = mapped_column(String(30))
    note: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    requested_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("status in ('pending','approved','rejected','applied')", name="status"),
        CheckConstraint(
            "reason_code in ('count_correction','damage','theft_loss','found','data_entry_error','other')",
            name="reason_code",
        ),
        CheckConstraint("quantity_delta <> 0", name="nonzero"),
    )


class StockTransfer(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "stock_transfers"

    transfer_number: Mapped[str] = mapped_column(String(40))
    from_location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_locations.id"))
    to_location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_locations.id"))
    status: Mapped[str] = mapped_column(String(20), default="completed")
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (
        UniqueConstraint("organization_id", "transfer_number"),
        CheckConstraint("from_location_id <> to_location_id", name="distinct_locations"),
    )


class DocumentSequence(Base):
    """Gap-free document numbering per (org, series key), e.g. INV/BLR01/2026-27."""

    __tablename__ = "document_sequences"

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    series: Mapped[str] = mapped_column(String(60), primary_key=True)
    last_value: Mapped[int] = mapped_column(default=0)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    scope: Mapped[str] = mapped_column(String(40))
    request_hash: Mapped[str] = mapped_column(String(64))
    resource_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    response_note: Mapped[str | None] = mapped_column(Text)

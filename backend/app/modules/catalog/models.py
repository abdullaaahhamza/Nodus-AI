"""Medicine master data, manufacturers, categories and versioned GST configuration."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Qty, Rate, TenantScoped, Timestamps, UUIDPk


class Manufacturer(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "manufacturers"

    name: Mapped[str] = mapped_column(String(200))
    country: Mapped[str] = mapped_column(String(60), default="India")
    licence_number: Mapped[str | None] = mapped_column(String(80))

    __table_args__ = (UniqueConstraint("organization_id", "name"),)


class MedicineCategory(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "medicine_categories"

    name: Mapped[str] = mapped_column(String(120))
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("medicine_categories.id"))

    __table_args__ = (UniqueConstraint("organization_id", "name"),)


class TaxRate(UUIDPk, Timestamps, Base):
    """Versioned GST slab configuration for an HSN prefix.

    organization_id NULL = platform default. Rates ship with review_status='unverified' and must be
    verified against CBIC notifications by a qualified tax professional before production use.
    """

    __tablename__ = "tax_rates"

    organization_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("organizations.id"), index=True)
    hsn_prefix: Mapped[str] = mapped_column(String(8))
    description: Mapped[str] = mapped_column(String(250))
    gst_rate: Mapped[Decimal] = mapped_column(Rate)
    cess_rate: Mapped[Decimal] = mapped_column(Rate, default=Decimal("0"))
    effective_from: Mapped[date] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(300))
    review_status: Mapped[str] = mapped_column(String(20), default="unverified")
    reviewed_by: Mapped[str | None] = mapped_column(String(150))

    __table_args__ = (
        CheckConstraint("gst_rate >= 0 AND gst_rate <= 40", name="gst_range"),
        CheckConstraint("review_status in ('unverified','verified','superseded')", name="review_status"),
    )


class Medicine(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "medicines"

    sku: Mapped[str] = mapped_column(String(40))
    brand_name: Mapped[str] = mapped_column(String(200))
    generic_name: Mapped[str] = mapped_column(String(250))
    composition: Mapped[str | None] = mapped_column(Text)
    strength: Mapped[str | None] = mapped_column(String(60))
    dosage_form: Mapped[str] = mapped_column(String(40))
    category_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("medicine_categories.id"))
    manufacturer_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("manufacturers.id"))
    description: Mapped[str | None] = mapped_column(Text)
    hsn_code: Mapped[str | None] = mapped_column(String(8))
    gst_rate: Mapped[Decimal] = mapped_column(Rate, default=Decimal("12"))
    barcode: Mapped[str | None] = mapped_column(String(64))
    pack_size: Mapped[int] = mapped_column(Integer, default=1)
    unit: Mapped[str] = mapped_column(String(20), default="strip")
    # Schedule under the Drugs Rules, 1945 as configured by the pharmacy (OTC, H, H1, X, G...).
    schedule: Mapped[str] = mapped_column(String(10), default="OTC")
    requires_prescription: Mapped[bool] = mapped_column(Boolean, default=False)
    storage: Mapped[str] = mapped_column(String(30), default="room_temperature")
    min_stock_level: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
    reorder_level: Mapped[Decimal] = mapped_column(Qty, default=Decimal("0"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    dedupe_key: Mapped[str] = mapped_column(String(300))

    category: Mapped[MedicineCategory | None] = relationship(lazy="joined")
    manufacturer: Mapped[Manufacturer | None] = relationship(lazy="joined")

    __table_args__ = (
        UniqueConstraint("organization_id", "sku"),
        UniqueConstraint("organization_id", "dedupe_key"),
        Index("ix_medicines_org_barcode", "organization_id", "barcode"),
        Index("ix_medicines_org_brand", "organization_id", "brand_name"),
        CheckConstraint("pack_size > 0", name="pack_size_pos"),
        CheckConstraint("schedule in ('OTC','G','H','H1','X','C','C1','K','NRx')", name="schedule"),
        CheckConstraint("storage in ('room_temperature','cool','refrigerated','frozen')", name="storage"),
    )

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Schedule = Literal["OTC", "G", "H", "H1", "X", "C", "C1", "K", "NRx"]
Storage = Literal["room_temperature", "cool", "refrigerated", "frozen"]
# Allowed GST slabs; the applicable slab per HSN must come from verified tax configuration.
GST_SLABS = {Decimal("0"), Decimal("5"), Decimal("12"), Decimal("18"), Decimal("28")}


class MedicineIn(BaseModel):
    sku: str | None = Field(default=None, pattern=r"^[A-Za-z0-9\-_/]{2,40}$")
    brand_name: str = Field(min_length=1, max_length=200)
    generic_name: str = Field(min_length=1, max_length=250)
    composition: str | None = None
    strength: str | None = Field(default=None, max_length=60)
    dosage_form: str = Field(min_length=2, max_length=40)
    manufacturer_name: str | None = Field(default=None, max_length=200)
    category_name: str | None = Field(default=None, max_length=120)
    description: str | None = None
    hsn_code: str | None = Field(default=None, pattern=r"^[0-9]{4,8}$")
    gst_rate: Decimal = Decimal("12")
    barcode: str | None = Field(default=None, max_length=64)
    pack_size: int = Field(default=1, gt=0)
    unit: str = "strip"
    schedule: Schedule = "OTC"
    requires_prescription: bool = False
    storage: Storage = "room_temperature"
    min_stock_level: Decimal = Field(default=Decimal("0"), ge=0)
    reorder_level: Decimal = Field(default=Decimal("0"), ge=0)
    is_active: bool = True

    @field_validator("gst_rate")
    @classmethod
    def _slab(cls, v: Decimal) -> Decimal:
        if v not in GST_SLABS:
            raise ValueError(f"gst_rate must be one of {sorted(int(s) for s in GST_SLABS)}")
        return v


class MedicineUpdate(BaseModel):
    brand_name: str | None = None
    generic_name: str | None = None
    composition: str | None = None
    strength: str | None = None
    dosage_form: str | None = None
    manufacturer_name: str | None = None
    category_name: str | None = None
    description: str | None = None
    hsn_code: str | None = Field(default=None, pattern=r"^[0-9]{4,8}$")
    gst_rate: Decimal | None = None
    barcode: str | None = None
    pack_size: int | None = Field(default=None, gt=0)
    unit: str | None = None
    schedule: Schedule | None = None
    requires_prescription: bool | None = None
    storage: Storage | None = None
    min_stock_level: Decimal | None = Field(default=None, ge=0)
    reorder_level: Decimal | None = Field(default=None, ge=0)
    is_active: bool | None = None


class MedicineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    sku: str
    brand_name: str
    generic_name: str
    composition: str | None
    strength: str | None
    dosage_form: str
    manufacturer_name: str | None = None
    category_name: str | None = None
    description: str | None
    hsn_code: str | None
    gst_rate: Decimal
    barcode: str | None
    pack_size: int
    unit: str
    schedule: str
    requires_prescription: bool
    storage: str
    min_stock_level: Decimal
    reorder_level: Decimal
    is_active: bool

    @classmethod
    def of(cls, m) -> MedicineOut:  # noqa: ANN001
        out = cls.model_validate(m)
        out.manufacturer_name = m.manufacturer.name if m.manufacturer else None
        out.category_name = m.category.name if m.category else None
        return out


class ImportRowError(BaseModel):
    row: int
    error: str


class ImportResult(BaseModel):
    total_rows: int
    created: int
    duplicates: int
    errors: list[ImportRowError]
    dry_run: bool


class TaxRateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    hsn_prefix: str
    description: str
    gst_rate: Decimal
    effective_from: date
    effective_to: date | None
    source: str
    review_status: str


class NamedOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str

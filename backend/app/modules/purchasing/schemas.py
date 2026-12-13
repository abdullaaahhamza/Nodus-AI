from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.india import is_valid_gstin, normalize_phone
from app.modules.inventory.schemas import BatchIn


class SupplierIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    code: str = Field(pattern=r"^[A-Z0-9\-]{2,30}$")
    gstin: str | None = None
    drug_licence_number: str | None = None
    contact_person: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    address: str | None = None
    state_code: str | None = Field(default=None, pattern=r"^[0-9]{2}$")
    categories: list[str] = Field(default_factory=list)
    payment_terms_days: int = Field(default=30, ge=0, le=365)
    lead_time_days: int = Field(default=3, ge=0, le=180)
    minimum_order_value: Decimal = Field(default=Decimal("0"), ge=0)
    credit_limit: Decimal = Field(default=Decimal("0"), ge=0)
    status: str = "active"

    @field_validator("gstin")
    @classmethod
    def _g(cls, v: str | None) -> str | None:
        if v and not is_valid_gstin(v):
            raise ValueError("Invalid GSTIN")
        return v.upper() if v else v

    @field_validator("phone")
    @classmethod
    def _p(cls, v: str | None) -> str | None:
        return normalize_phone(v) if v else v


class SupplierUpdate(BaseModel):
    name: str | None = None
    contact_person: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    address: str | None = None
    payment_terms_days: int | None = Field(default=None, ge=0, le=365)
    lead_time_days: int | None = Field(default=None, ge=0, le=180)
    minimum_order_value: Decimal | None = Field(default=None, ge=0)
    credit_limit: Decimal | None = Field(default=None, ge=0)
    status: str | None = None


class SupplierOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    code: str
    gstin: str | None
    drug_licence_number: str | None
    contact_person: str | None
    email: str | None
    phone: str | None
    address: str | None
    state_code: str | None
    categories: list
    payment_terms_days: int
    lead_time_days: int
    minimum_order_value: Decimal
    credit_limit: Decimal
    status: str


class SupplierMedicineIn(BaseModel):
    medicine_id: uuid.UUID
    unit_price: Decimal = Field(gt=0)
    min_order_qty: Decimal = Field(default=Decimal("1"), gt=0)
    pack_multiple: Decimal = Field(default=Decimal("1"), gt=0)
    is_preferred: bool = False


class SupplierMedicineOut(SupplierMedicineIn):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    supplier_id: uuid.UUID


class POLineIn(BaseModel):
    medicine_id: uuid.UUID
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal | None = Field(default=None, gt=0)  # default: supplier price list


class POCreate(BaseModel):
    supplier_id: uuid.UUID
    location_id: uuid.UUID
    lines: list[POLineIn] = Field(min_length=1, max_length=500)
    expected_delivery_date: date | None = None
    notes: str | None = None


class POLineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    medicine_id: uuid.UUID
    medicine_name: str | None = None
    quantity: Decimal
    quantity_received: Decimal
    unit_price: Decimal
    gst_rate: Decimal
    line_total: Decimal


class POOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    po_number: str
    supplier_id: uuid.UUID
    supplier_name: str | None = None
    location_id: uuid.UUID
    status: str
    source: str
    expected_delivery_date: date | None
    subtotal: Decimal
    tax_total: Decimal
    grand_total: Decimal
    notes: str | None
    created_by: uuid.UUID | None
    approved_by: uuid.UUID | None
    approved_at: datetime | None
    created_at: datetime
    items: list[POLineOut]


class PODecision(BaseModel):
    note: str | None = None


class GRNLineIn(BaseModel):
    medicine_id: uuid.UUID
    purchase_order_item_id: uuid.UUID | None = None
    batch: BatchIn
    quantity: Decimal = Field(gt=0)
    free_quantity: Decimal = Field(default=Decimal("0"), ge=0)


class GRNCreate(BaseModel):
    purchase_order_id: uuid.UUID | None = None
    supplier_id: uuid.UUID
    location_id: uuid.UUID
    supplier_invoice_number: str | None = Field(default=None, max_length=60)
    supplier_invoice_date: date | None = None
    lines: list[GRNLineIn] = Field(min_length=1, max_length=500)


class GRNOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    grn_number: str
    purchase_order_id: uuid.UUID | None
    supplier_id: uuid.UUID
    location_id: uuid.UUID
    supplier_invoice_number: str | None
    received_at: datetime
    total_value: Decimal


class SupplierPerformance(BaseModel):
    supplier_id: uuid.UUID
    supplier_name: str
    orders: int
    receipts: int
    on_time_rate: float | None
    avg_lead_time_days: float | None
    fill_rate: float | None
    late_deliveries: int
    purchase_value: Decimal
    reliability_score: float | None
    score_basis: str

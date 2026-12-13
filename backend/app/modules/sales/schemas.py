from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.india import is_valid_gstin, normalize_phone

PaymentMethod = Literal["cash", "card", "upi", "credit", "wallet", "other"]


class CartLine(BaseModel):
    medicine_id: uuid.UUID
    quantity: Decimal = Field(gt=0, le=10000)
    batch_id: uuid.UUID | None = None  # pharmacist may pick a batch; default FEFO
    discount_percent: Decimal = Field(default=Decimal("0"), ge=0, le=100)


class PaymentIn(BaseModel):
    method: PaymentMethod
    amount: Decimal = Field(gt=0)
    reference: str | None = Field(default=None, max_length=100)


class CustomerIn(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    phone: str | None = None
    gstin: str | None = None
    marketing_consent: bool = False
    credit_allowed: bool = False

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


class CustomerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    phone: str | None
    gstin: str | None
    marketing_consent: bool
    credit_allowed: bool


class SaleCreate(BaseModel):
    location_id: uuid.UUID
    lines: list[CartLine] = Field(min_length=1, max_length=200)
    payments: list[PaymentIn] = Field(default_factory=list, max_length=5)
    customer_id: uuid.UUID | None = None
    customer: CustomerIn | None = None
    prescription_reference: str | None = Field(default=None, max_length=120)
    doctor_name: str | None = Field(default=None, max_length=150)


class SaleQuoteLine(BaseModel):
    medicine_id: uuid.UUID
    medicine_name: str
    batch_id: uuid.UUID
    batch_number: str
    expiry_date: str
    quantity: Decimal
    unit_price: Decimal
    mrp: Decimal
    gst_rate: Decimal
    discount_amount: Decimal
    taxable_value: Decimal
    tax_amount: Decimal
    line_total: Decimal
    requires_prescription: bool


class SaleQuote(BaseModel):
    lines: list[SaleQuoteLine]
    subtotal: Decimal
    discount_total: Decimal
    cgst_total: Decimal
    sgst_total: Decimal
    igst_total: Decimal
    round_off: Decimal
    grand_total: Decimal
    prescription_required: bool


class SaleItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    medicine_id: uuid.UUID
    batch_id: uuid.UUID
    quantity: Decimal
    quantity_returned: Decimal
    unit_price: Decimal
    mrp: Decimal
    discount_amount: Decimal
    taxable_value: Decimal
    gst_rate: Decimal
    tax_amount: Decimal
    line_total: Decimal
    medicine_name: str | None = None
    batch_number: str | None = None


class PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    method: str
    amount: Decimal
    reference: str | None
    received_at: datetime


class SaleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    invoice_number: str
    location_id: uuid.UUID
    customer_id: uuid.UUID | None
    sold_at: datetime
    status: str
    subtotal: Decimal
    discount_total: Decimal
    cgst_total: Decimal
    sgst_total: Decimal
    igst_total: Decimal
    round_off: Decimal
    grand_total: Decimal
    amount_paid: Decimal
    payment_status: str
    prescription_reference: str | None
    doctor_name: str | None
    items: list[SaleItemOut]
    payments: list[PaymentOut]


class ReturnLine(BaseModel):
    sale_item_id: uuid.UUID
    quantity: Decimal = Field(gt=0)


class SalesReturnCreate(BaseModel):
    sale_id: uuid.UUID
    lines: list[ReturnLine] = Field(min_length=1)
    reason: str = Field(min_length=3, max_length=300)
    refund_method: PaymentMethod = "cash"
    restock: bool = True


class SalesReturnOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    return_number: str
    sale_id: uuid.UUID
    refund_amount: Decimal
    refund_method: str
    restock: bool
    created_at: datetime


class CancelRequest(BaseModel):
    reason: str = Field(min_length=5, max_length=500)

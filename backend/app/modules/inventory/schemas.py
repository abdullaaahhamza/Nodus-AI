from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Qty = Decimal


class BatchIn(BaseModel):
    batch_number: str = Field(min_length=1, max_length=60)
    expiry_date: date
    manufacturing_date: date | None = None
    purchase_price: Decimal = Field(ge=0)
    mrp: Decimal = Field(gt=0)
    selling_price: Decimal | None = Field(default=None, gt=0)
    gst_rate: Decimal | None = None

    @model_validator(mode="after")
    def _prices(self):
        if self.selling_price is None:
            self.selling_price = self.mrp
        if self.selling_price > self.mrp:
            raise ValueError("Selling price cannot exceed MRP")
        if self.manufacturing_date and self.manufacturing_date >= self.expiry_date:
            raise ValueError("Manufacturing date must be before expiry date")
        return self


class StockInRequest(BaseModel):
    location_id: uuid.UUID
    medicine_id: uuid.UUID
    batch: BatchIn
    quantity: Decimal = Field(gt=0)
    supplier_id: uuid.UUID | None = None
    movement_type: Literal["opening", "purchase_receipt"] = "opening"
    reference: str | None = Field(default=None, max_length=64)
    reason: str | None = Field(default=None, max_length=300)


class StockOutRequest(BaseModel):
    location_id: uuid.UUID
    medicine_id: uuid.UUID
    quantity: Decimal = Field(gt=0)
    batch_id: uuid.UUID | None = None  # None => FEFO
    reason: str = Field(min_length=3, max_length=300)


class AdjustmentRequest(BaseModel):
    location_id: uuid.UUID
    batch_id: uuid.UUID
    quantity_delta: Decimal
    reason_code: Literal["count_correction", "damage", "theft_loss", "found", "data_entry_error", "other"]
    note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _nonzero(self):
        if self.quantity_delta == 0:
            raise ValueError("quantity_delta must not be zero")
        return self


class AdjustmentDecision(BaseModel):
    approve: bool
    note: str | None = None


class AdjustmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    location_id: uuid.UUID
    batch_id: uuid.UUID
    quantity_delta: Decimal
    value_impact: Decimal
    reason_code: str
    note: str | None
    status: str
    requested_by: uuid.UUID
    decided_by: uuid.UUID | None
    created_at: datetime


class TransferLine(BaseModel):
    batch_id: uuid.UUID
    quantity: Decimal = Field(gt=0)


class TransferRequest(BaseModel):
    from_location_id: uuid.UUID
    to_location_id: uuid.UUID
    lines: list[TransferLine] = Field(min_length=1, max_length=200)
    note: str | None = None


class TransferOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    transfer_number: str
    from_location_id: uuid.UUID
    to_location_id: uuid.UUID
    status: str
    created_at: datetime


class BlockRequest(BaseModel):
    location_id: uuid.UUID
    batch_id: uuid.UUID
    quantity: Decimal = Field(gt=0)
    action: Literal["damage", "quarantine", "release"]
    reason: str = Field(min_length=3, max_length=300)


class CountLine(BaseModel):
    batch_id: uuid.UUID
    counted_quantity: Decimal = Field(ge=0)


class ReconciliationRequest(BaseModel):
    location_id: uuid.UUID
    lines: list[CountLine] = Field(min_length=1, max_length=2000)
    note: str | None = None


class ReconciliationLineOut(BaseModel):
    batch_id: uuid.UUID
    system_quantity: Decimal
    counted_quantity: Decimal
    difference: Decimal
    value_difference: Decimal


class ReconciliationOut(BaseModel):
    reference: str
    lines: list[ReconciliationLineOut]
    total_value_difference: Decimal


class MovementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    location_id: uuid.UUID
    counterpart_location_id: uuid.UUID | None
    medicine_id: uuid.UUID
    batch_id: uuid.UUID
    movement_type: str
    quantity: Decimal
    balance_after: Decimal
    unit_cost: Decimal
    reference_type: str | None
    reference_id: str | None
    reason: str | None
    approval_status: str
    created_by: uuid.UUID | None
    created_at: datetime


class BatchOut(BaseModel):
    id: uuid.UUID
    medicine_id: uuid.UUID
    medicine_name: str
    batch_number: str
    expiry_date: date
    manufacturing_date: date | None
    purchase_price: Decimal
    mrp: Decimal
    selling_price: Decimal
    gst_rate: Decimal
    status: str
    status_reason: str | None
    supplier_id: uuid.UUID | None
    days_to_expiry: int
    quantity_on_hand: Decimal
    quantity_blocked: Decimal
    saleable: bool


class StockRow(BaseModel):
    location_id: uuid.UUID
    medicine_id: uuid.UUID
    sku: str
    medicine_name: str
    generic_name: str
    on_hand: Decimal
    saleable: Decimal
    blocked: Decimal
    reserved: Decimal
    stock_value: Decimal
    reorder_level: Decimal
    nearest_expiry: date | None
    batches: int
    status: Literal["ok", "low", "out"]


class RecallRequest(BaseModel):
    reason: str = Field(min_length=5, max_length=300)
    reference: str | None = None  # e.g. CDSCO / manufacturer recall notice number

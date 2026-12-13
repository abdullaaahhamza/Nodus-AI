"""Model registry, forecasts, risk predictions, recommendations and anomalies. Every prediction row
references the model version that produced it, so results are traceable."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType, Qty, TenantScoped, Timestamps, UUIDPk


class MLModel(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "ml_model_registry"

    task: Mapped[str] = mapped_column(String(40))  # demand_forecast | stockout | expiry_risk | anomaly
    version: Mapped[str] = mapped_column(String(40))
    algorithm: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(20), default="candidate")  # candidate|champion|retired
    trained_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    training_window_start: Mapped[date | None] = mapped_column(Date)
    training_window_end: Mapped[date | None] = mapped_column(Date)
    metrics: Mapped[dict] = mapped_column(JSONType, default=dict)
    params: Mapped[dict] = mapped_column(JSONType, default=dict)
    data_summary: Mapped[dict] = mapped_column(JSONType, default=dict)
    artifact_uri: Mapped[str | None] = mapped_column(String(400))
    mlflow_run_id: Mapped[str | None] = mapped_column(String(64))
    trained_on_demo_data: Mapped[bool] = mapped_column(default=False)


class DemandForecast(UUIDPk, TenantScoped, Base):
    __tablename__ = "demand_forecasts"

    model_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ml_model_registry.id"))
    run_id: Mapped[uuid.UUID] = mapped_column(index=True)
    location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_locations.id"))
    medicine_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicines.id"))
    horizon_days: Mapped[int] = mapped_column(Integer)
    forecast_start: Mapped[date] = mapped_column(Date)
    p10: Mapped[Decimal] = mapped_column(Qty)
    p50: Mapped[Decimal] = mapped_column(Qty)
    p90: Mapped[Decimal] = mapped_column(Qty)
    daily: Mapped[list] = mapped_column(JSONType, default=list)  # P50 per day
    algorithm: Mapped[str] = mapped_column(String(60))
    factors: Mapped[dict] = mapped_column(JSONType, default=dict)
    censored_days: Mapped[int] = mapped_column(Integer, default=0)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_fc_lookup", "organization_id", "location_id", "medicine_id", "horizon_days", "generated_at"),
    )


class StockoutPrediction(UUIDPk, TenantScoped, Base):
    __tablename__ = "stockout_predictions"

    run_id: Mapped[uuid.UUID] = mapped_column(index=True)
    forecast_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("demand_forecasts.id"))
    location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_locations.id"))
    medicine_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicines.id"))
    saleable_stock: Mapped[Decimal] = mapped_column(Qty)
    lead_time_days: Mapped[int] = mapped_column(Integer)
    probability: Mapped[float] = mapped_column(Float)
    risk_level: Mapped[str] = mapped_column(String(10))
    days_until_stockout: Mapped[float | None] = mapped_column(Float)
    recommended_action: Mapped[str] = mapped_column(String(300))
    method: Mapped[str] = mapped_column(String(60))
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (CheckConstraint("probability >= 0 AND probability <= 1", name="prob"),)


class ExpiryPrediction(UUIDPk, TenantScoped, Base):
    __tablename__ = "expiry_predictions"

    run_id: Mapped[uuid.UUID] = mapped_column(index=True)
    location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_locations.id"))
    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicine_batches.id"))
    medicine_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicines.id"))
    quantity: Mapped[Decimal] = mapped_column(Qty)
    days_to_expiry: Mapped[int] = mapped_column(Integer)
    expected_unsold_qty: Mapped[Decimal] = mapped_column(Qty)
    risk_probability: Mapped[float] = mapped_column(Float)
    value_at_risk: Mapped[Decimal]
    recommended_action: Mapped[str] = mapped_column(String(300))
    method: Mapped[str] = mapped_column(String(60))
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class InventoryRecommendation(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "inventory_recommendations"

    run_id: Mapped[uuid.UUID] = mapped_column(index=True)
    location_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("stock_locations.id"))
    medicine_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("medicines.id"))
    supplier_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("suppliers.id"))
    recommended_qty: Mapped[Decimal] = mapped_column(Qty)
    unit_cost: Mapped[Decimal]
    reorder_point: Mapped[Decimal] = mapped_column(Qty)
    safety_stock: Mapped[Decimal] = mapped_column(Qty)
    eoq: Mapped[Decimal] = mapped_column(Qty)
    current_stock: Mapped[Decimal] = mapped_column(Qty)
    order_by_date: Mapped[date | None] = mapped_column(Date)
    constraints_applied: Mapped[list] = mapped_column(JSONType, default=list)
    rationale: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open | drafted | dismissed

    __table_args__ = (CheckConstraint("recommended_qty >= 0", name="qty"),)


class InventoryAnomaly(UUIDPk, Timestamps, TenantScoped, Base):
    __tablename__ = "inventory_anomalies"

    run_id: Mapped[uuid.UUID] = mapped_column(index=True)
    movement_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("stock_movements.id"))
    location_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("stock_locations.id"))
    category: Mapped[str] = mapped_column(String(40))
    score: Mapped[float] = mapped_column(Float)
    explanation: Mapped[str] = mapped_column(Text)
    evidence: Mapped[dict] = mapped_column(JSONType, default=dict)
    review_status: Mapped[str] = mapped_column(String(20), default="open")
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    review_note: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint(
            "review_status in ('open','confirmed_issue','false_positive','dismissed')", name="review_status"
        ),
    )

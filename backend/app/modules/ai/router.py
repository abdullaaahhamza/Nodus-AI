from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require
from app.core.errors import BusinessRuleViolation, NotFound
from app.core.security import utcnow
from app.db.session import get_db
from app.modules.ai import service
from app.modules.ai.models import (
    DemandForecast,
    ExpiryPrediction,
    InventoryAnomaly,
    InventoryRecommendation,
    MLModel,
    StockoutPrediction,
)
from app.modules.catalog.models import Medicine
from app.modules.identity import audit
from app.modules.inventory.models import MedicineBatch
from app.modules.organization.router import has_feature

router = APIRouter(prefix="/ai", tags=["ai / ml"])


def _feature(db: Session, ctx: AuthContext, feature: str) -> None:
    if not has_feature(db, ctx.org_id, feature):
        raise BusinessRuleViolation(f"Your plan does not include '{feature}'", code="plan_feature")


def _latest_run(db: Session, model, org_id: uuid.UUID):  # noqa: ANN001
    return db.execute(
        select(model.run_id).where(model.organization_id == org_id).order_by(model.generated_at.desc()).limit(1)
    ).scalar_one_or_none()


def _names(db: Session, ids: set) -> dict:
    if not ids:
        return {}
    return {m.id: m.brand_name for m in db.execute(select(Medicine).where(Medicine.id.in_(ids))).unique().scalars()}


def _loc_filter(stmt, model, ctx: AuthContext, location_id: uuid.UUID | None):  # noqa: ANN001
    if location_id:
        ctx.require("ai:read", location_id)
        return stmt.where(model.location_id == location_id)
    allowed = ctx.locations_for("ai:read")
    return stmt.where(model.location_id.in_(allowed)) if allowed is not None else stmt


class RunOptions(BaseModel):
    use_global_model: bool = True


@router.post("/forecast/run")
def run_forecast(
    opts: RunOptions | None = None, ctx: AuthContext = Depends(require("ai:run")), db: Session = Depends(get_db)
):
    """Synchronous run (seconds to a few minutes). In production schedule it nightly via the worker
    (`workers/tasks.py`); this endpoint is for on-demand refreshes."""
    ctx.require("ai:run")
    _feature(db, ctx, "forecasting")
    result = service.run_forecasting(
        db, ctx.org_id, ctx.user_id, use_global_model=(opts or RunOptions()).use_global_model
    )
    audit.record(
        db,
        ctx=ctx,
        action="ai.forecast_run",
        entity_type="ml_model",
        entity_id=result["model_id"],
        changes={"champion": result["champion"], "series": result["series"]},
    )
    db.commit()
    return result


@router.get("/forecast")
def get_forecasts(
    horizon: int = Query(30, description="7, 14, 30, 60 or 90"),
    location_id: uuid.UUID | None = None,
    medicine_id: uuid.UUID | None = None,
    limit: int = Query(200, le=2000),
    ctx: AuthContext = Depends(require("ai:read")),
    db: Session = Depends(get_db),
):
    if horizon not in (7, 14, 30, 60, 90):
        raise BusinessRuleViolation("horizon must be one of 7, 14, 30, 60, 90")
    run = _latest_run(db, DemandForecast, ctx.org_id)
    if run is None:
        return {"run_id": None, "items": []}
    stmt = select(DemandForecast).where(DemandForecast.run_id == run, DemandForecast.horizon_days == horizon)
    stmt = _loc_filter(stmt, DemandForecast, ctx, location_id)
    if medicine_id:
        stmt = stmt.where(DemandForecast.medicine_id == medicine_id)
    rows = db.execute(stmt.order_by(DemandForecast.p50.desc()).limit(limit)).scalars().all()
    model = db.get(MLModel, rows[0].model_id) if rows else None
    names = _names(db, {r.medicine_id for r in rows})
    return {
        "run_id": run,
        "model_version": model.version if model else None,
        "trained_on_demo_data": model.trained_on_demo_data if model else None,
        "items": [
            {
                "location_id": r.location_id,
                "medicine_id": r.medicine_id,
                "medicine_name": names.get(r.medicine_id),
                "horizon_days": r.horizon_days,
                "forecast_start": r.forecast_start,
                "p10": r.p10,
                "p50": r.p50,
                "p90": r.p90,
                "daily": r.daily,
                "algorithm": r.algorithm,
                "factors": r.factors,
                "censored_days_last_90": r.censored_days,
                "generated_at": r.generated_at,
            }
            for r in rows
        ],
    }


@router.get("/stockout-prediction")
def stockout(
    risk_level: Literal["high", "medium", "low"] | None = None,
    location_id: uuid.UUID | None = None,
    ctx: AuthContext = Depends(require("ai:read")),
    db: Session = Depends(get_db),
):
    run = _latest_run(db, StockoutPrediction, ctx.org_id)
    if run is None:
        return {"run_id": None, "items": []}
    stmt = _loc_filter(
        select(StockoutPrediction).where(StockoutPrediction.run_id == run), StockoutPrediction, ctx, location_id
    )
    if risk_level:
        stmt = stmt.where(StockoutPrediction.risk_level == risk_level)
    rows = db.execute(stmt.order_by(StockoutPrediction.probability.desc())).scalars().all()
    names = _names(db, {r.medicine_id for r in rows})
    return {
        "run_id": run,
        "items": [
            {
                "location_id": r.location_id,
                "medicine_id": r.medicine_id,
                "medicine_name": names.get(r.medicine_id),
                "saleable_stock": r.saleable_stock,
                "lead_time_days": r.lead_time_days,
                "probability": r.probability,
                "risk_level": r.risk_level,
                "days_until_stockout": r.days_until_stockout,
                "recommended_action": r.recommended_action,
                "method": r.method,
                "forecast_id": r.forecast_id,
                "generated_at": r.generated_at,
            }
            for r in rows
        ],
    }


@router.get("/expiry-risk")
def expiry_risk(
    min_probability: float = Query(0.2, ge=0, le=1),
    location_id: uuid.UUID | None = None,
    ctx: AuthContext = Depends(require("ai:read")),
    db: Session = Depends(get_db),
):
    run = _latest_run(db, ExpiryPrediction, ctx.org_id)
    if run is None:
        return {"run_id": None, "items": []}
    stmt = _loc_filter(
        select(ExpiryPrediction).where(
            ExpiryPrediction.run_id == run, ExpiryPrediction.risk_probability >= min_probability
        ),
        ExpiryPrediction,
        ctx,
        location_id,
    )
    rows = db.execute(stmt.order_by(ExpiryPrediction.value_at_risk.desc())).scalars().all()
    names = _names(db, {r.medicine_id for r in rows})
    batches = (
        {
            b.id: b.batch_number
            for b in db.execute(select(MedicineBatch).where(MedicineBatch.id.in_({r.batch_id for r in rows})))
            .unique()
            .scalars()
        }
        if rows
        else {}
    )
    return {
        "run_id": run,
        "items": [
            {
                "location_id": r.location_id,
                "batch_id": r.batch_id,
                "batch_number": batches.get(r.batch_id),
                "medicine_id": r.medicine_id,
                "medicine_name": names.get(r.medicine_id),
                "quantity": r.quantity,
                "days_to_expiry": r.days_to_expiry,
                "expected_unsold_qty": r.expected_unsold_qty,
                "risk_probability": r.risk_probability,
                "value_at_risk": r.value_at_risk,
                "recommended_action": r.recommended_action,
                "method": r.method,
            }
            for r in rows
        ],
    }


class RecommendationRun(BaseModel):
    budget_inr: Decimal | None = Field(default=None, gt=0)
    service_level: float = Field(default=0.95, ge=0.5, le=0.999)
    location_id: uuid.UUID | None = None


@router.post("/recommendations/run")
def run_recommendations(
    data: RecommendationRun, ctx: AuthContext = Depends(require("ai:run")), db: Session = Depends(get_db)
):
    if data.location_id:
        ctx.require("ai:run", data.location_id)
    else:
        ctx.require("ai:run")
    out = service.run_recommendations(
        db, ctx.org_id, data.budget_inr, data.service_level, {data.location_id} if data.location_id else None
    )
    db.commit()
    return out


@router.get("/recommendations")
def recommendations(
    status: str = "open",
    location_id: uuid.UUID | None = None,
    ctx: AuthContext = Depends(require("ai:read")),
    db: Session = Depends(get_db),
):
    stmt = select(InventoryRecommendation).where(
        InventoryRecommendation.organization_id == ctx.org_id, InventoryRecommendation.status == status
    )
    stmt = _loc_filter(stmt, InventoryRecommendation, ctx, location_id)
    rows = (
        db.execute(
            stmt.order_by(InventoryRecommendation.order_by_date.asc(), InventoryRecommendation.created_at.desc())
        )
        .scalars()
        .all()
    )
    names = _names(db, {r.medicine_id for r in rows})
    return [
        {
            "id": r.id,
            "location_id": r.location_id,
            "medicine_id": r.medicine_id,
            "medicine_name": names.get(r.medicine_id),
            "supplier_id": r.supplier_id,
            "recommended_qty": r.recommended_qty,
            "unit_cost": r.unit_cost,
            "estimated_cost": (r.recommended_qty * r.unit_cost).quantize(Decimal("0.01")),
            "reorder_point": r.reorder_point,
            "safety_stock": r.safety_stock,
            "eoq": r.eoq,
            "current_stock": r.current_stock,
            "order_by_date": r.order_by_date,
            "constraints_applied": r.constraints_applied,
            "rationale": r.rationale,
            "status": r.status,
        }
        for r in rows
    ]


@router.post("/anomalies/run")
def run_anomalies(ctx: AuthContext = Depends(require("ai:run")), db: Session = Depends(get_db)):
    ctx.require("ai:run")
    out = service.run_anomaly_detection(db, ctx.org_id)
    db.commit()
    return out


@router.get("/anomalies")
def anomalies(
    review_status: str | None = "open", ctx: AuthContext = Depends(require("ai:read")), db: Session = Depends(get_db)
):
    stmt = select(InventoryAnomaly).where(InventoryAnomaly.organization_id == ctx.org_id)
    if review_status:
        stmt = stmt.where(InventoryAnomaly.review_status == review_status)
    stmt = _loc_filter(stmt, InventoryAnomaly, ctx, None)
    rows = db.execute(stmt.order_by(InventoryAnomaly.score.desc()).limit(500)).scalars().all()
    return [
        {
            "id": r.id,
            "movement_id": r.movement_id,
            "location_id": r.location_id,
            "category": r.category,
            "score": r.score,
            "explanation": r.explanation,
            "evidence": r.evidence,
            "review_status": r.review_status,
            "review_note": r.review_note,
            "created_at": r.created_at,
        }
        for r in rows
    ]


class AnomalyReview(BaseModel):
    review_status: Literal["confirmed_issue", "false_positive", "dismissed"]
    note: str | None = Field(default=None, max_length=1000)


@router.post("/anomalies/{anomaly_id}/review")
def review_anomaly(
    anomaly_id: uuid.UUID,
    data: AnomalyReview,
    ctx: AuthContext = Depends(require("anomaly:review")),
    db: Session = Depends(get_db),
):
    a = db.get(InventoryAnomaly, anomaly_id)
    if a is None or a.organization_id != ctx.org_id:
        raise NotFound("Anomaly not found")
    ctx.require("anomaly:review", a.location_id)
    a.review_status, a.review_note, a.reviewed_by = data.review_status, data.note, ctx.user_id
    a.updated_at = utcnow()
    audit.record(
        db,
        ctx=ctx,
        action="ai.anomaly_reviewed",
        entity_type="inventory_anomaly",
        entity_id=a.id,
        changes=data.model_dump(),
    )
    db.commit()
    return {"id": a.id, "review_status": a.review_status}


@router.get("/models")
def model_registry(ctx: AuthContext = Depends(require("ai:read")), db: Session = Depends(get_db)):
    rows = (
        db.execute(
            select(MLModel).where(MLModel.organization_id == ctx.org_id).order_by(MLModel.trained_at.desc()).limit(50)
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": m.id,
            "task": m.task,
            "version": m.version,
            "algorithm": m.algorithm,
            "status": m.status,
            "trained_at": m.trained_at,
            "training_window": [m.training_window_start, m.training_window_end],
            "metrics": m.metrics,
            "params": m.params,
            "data_summary": m.data_summary,
            "trained_on_demo_data": m.trained_on_demo_data,
        }
        for m in rows
    ]

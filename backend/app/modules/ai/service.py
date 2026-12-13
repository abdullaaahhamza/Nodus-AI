"""Bridges the database and the pure `ai_engine` package: extracts training data, runs pipelines, and
persists versioned, traceable predictions."""

from __future__ import annotations

import logging
import time
import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pandas as pd
from ai_engine.anomaly_detection.detector import detect
from ai_engine.expiry.risk import BatchInput, batch_expiry_risk
from ai_engine.forecasting.pipeline import HORIZONS, run_forecast
from ai_engine.optimization.reorder import ItemInput, allocate_budget, plan_item
from ai_engine.stockout.risk import analytical_risk
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import BusinessRuleViolation
from app.core.india import money
from app.core.metrics import metrics
from app.core.security import utcnow
from app.modules.ai.models import (
    DemandForecast,
    ExpiryPrediction,
    InventoryAnomaly,
    InventoryRecommendation,
    MLModel,
    StockoutPrediction,
)
from app.modules.analytics.service import utc_bounds
from app.modules.catalog.models import Medicine
from app.modules.inventory import service as inv
from app.modules.inventory.models import InventoryItem, MedicineBatch, StockMovement
from app.modules.organization.models import Organization, StockLocation
from app.modules.purchasing.models import PurchaseOrder, PurchaseOrderItem, Supplier, SupplierMedicine
from app.modules.sales.models import Sale, SaleItem

log = logging.getLogger("nodus.ai")
DEFAULT_LEAD_TIME = 3
HISTORY_DAYS = 540


def _sid(loc: uuid.UUID, med: uuid.UUID) -> str:
    return f"{loc}|{med}"


def _split(sid: str) -> tuple[uuid.UUID, uuid.UUID]:
    a, b = sid.split("|")
    return uuid.UUID(a), uuid.UUID(b)


def extract_training_data(
    db: Session, org_id: uuid.UUID, start: date, end: date, location_ids: set[uuid.UUID] | None = None
) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    org = db.get(Organization, org_id)
    lo, hi = utc_bounds(org.timezone, start, end)
    q = (
        select(
            Sale.sold_at,
            Sale.location_id,
            SaleItem.medicine_id,
            (SaleItem.quantity - SaleItem.quantity_returned).label("qty"),
        )
        .join(SaleItem, SaleItem.sale_id == Sale.id)
        .where(Sale.organization_id == org_id, Sale.status != "cancelled", Sale.sold_at >= lo, Sale.sold_at < hi)
    )
    if location_ids:
        q = q.where(Sale.location_id.in_(location_ids))
    rows = [
        (
            pd.Timestamp(r.sold_at).tz_localize("UTC")
            if pd.Timestamp(r.sold_at).tzinfo is None
            else pd.Timestamp(r.sold_at),
            _sid(r.location_id, r.medicine_id),
            float(r.qty),
        )
        for r in db.execute(q)
    ]
    sales = pd.DataFrame(rows, columns=["ts", "series_id", "qty"])
    if len(sales):
        sales["date"] = sales["ts"].dt.tz_convert(org.timezone).dt.date
        sales = sales.groupby(["date", "series_id"], as_index=False)["qty"].sum()
    else:
        sales = pd.DataFrame(columns=["date", "series_id", "qty"])

    # End-of-day on-hand per series from the movement ledger (cumulative from the beginning of time).
    mq = select(
        StockMovement.created_at, StockMovement.location_id, StockMovement.medicine_id, StockMovement.quantity
    ).where(StockMovement.organization_id == org_id, StockMovement.created_at < hi)
    if location_ids:
        mq = mq.where(StockMovement.location_id.in_(location_ids))
    mrows = [
        (pd.Timestamp(r.created_at), _sid(r.location_id, r.medicine_id), float(r.quantity)) for r in db.execute(mq)
    ]
    stock = pd.DataFrame(columns=["date", "series_id", "stock_end"])
    if mrows:
        m = pd.DataFrame(mrows, columns=["ts", "series_id", "q"])
        m["ts"] = pd.to_datetime(m["ts"], utc=True)
        m["date"] = m["ts"].dt.tz_convert(org.timezone).dt.date
        daily = m.groupby(["series_id", "date"])["q"].sum().reset_index().sort_values(["series_id", "date"])
        daily["stock_end"] = daily.groupby("series_id")["q"].cumsum()
        stock = daily[["date", "series_id", "stock_end"]]
        stock = stock[stock["date"] >= start]
    meds = {m.id: m for m in db.execute(select(Medicine).where(Medicine.organization_id == org_id)).unique().scalars()}
    cats = {c: i for i, c in enumerate(sorted({str(m.category_id) for m in meds.values()}))}
    locs = {
        loc.id: i
        for i, loc in enumerate(
            db.execute(select(StockLocation).where(StockLocation.organization_id == org_id)).scalars()
        )
    }
    meta = {}
    for sid in set(sales["series_id"]) | set(stock["series_id"]):
        loc, med = _split(sid)
        meta[sid] = {
            "category_code": cats.get(str(meds[med].category_id), -1) if med in meds else -1,
            "location_code": locs.get(loc, -1),
        }
    return sales, stock, meta


def _lead_time(db: Session, org_id: uuid.UUID, medicine_id: uuid.UUID) -> tuple[int, uuid.UUID | None, Decimal | None]:
    row = db.execute(
        select(Supplier.lead_time_days, Supplier.id, SupplierMedicine.unit_price)
        .join(SupplierMedicine, SupplierMedicine.supplier_id == Supplier.id)
        .where(
            SupplierMedicine.medicine_id == medicine_id, Supplier.status == "active", Supplier.organization_id == org_id
        )
        .order_by(SupplierMedicine.is_preferred.desc(), SupplierMedicine.unit_price.asc())
    ).first()
    if row:
        return int(row[0]), row[1], row[2]
    return DEFAULT_LEAD_TIME, None, None


def _saleable_by_series(db: Session, org_id: uuid.UUID, today: date) -> dict[str, float]:
    rows = db.execute(
        select(
            InventoryItem.location_id,
            InventoryItem.medicine_id,
            func.sum(InventoryItem.quantity_on_hand - InventoryItem.quantity_reserved),
        )
        .join(MedicineBatch, MedicineBatch.id == InventoryItem.batch_id)
        .where(
            InventoryItem.organization_id == org_id, MedicineBatch.status == "active", MedicineBatch.expiry_date > today
        )
        .group_by(InventoryItem.location_id, InventoryItem.medicine_id)
    )
    return {_sid(a, b): float(q or 0) for a, b, q in rows}


def _on_order(db: Session, org_id: uuid.UUID) -> dict[str, float]:
    rows = db.execute(
        select(
            PurchaseOrder.location_id,
            PurchaseOrderItem.medicine_id,
            func.sum(PurchaseOrderItem.quantity - PurchaseOrderItem.quantity_received),
        )
        .join(PurchaseOrderItem, PurchaseOrderItem.purchase_order_id == PurchaseOrder.id)
        .where(PurchaseOrder.organization_id == org_id, PurchaseOrder.status.in_(("approved", "partially_received")))
        .group_by(PurchaseOrder.location_id, PurchaseOrderItem.medicine_id)
    )
    return {_sid(a, b): float(q or 0) for a, b, q in rows}


def run_forecasting(
    db: Session, org_id: uuid.UUID, triggered_by: uuid.UUID | None = None, use_global_model: bool = True
) -> dict:
    """Train/evaluate the tournament, persist the registry entry, forecasts and stockout + expiry risk."""
    t0 = time.perf_counter()
    org = db.get(Organization, org_id)
    today = inv.today_for(db, org_id)
    end = today - timedelta(days=1)  # only complete days
    start = end - timedelta(days=HISTORY_DAYS - 1)
    sales, stock, meta = extract_training_data(db, org_id, start, end)
    if sales.empty:
        raise BusinessRuleViolation("No sales history yet. Forecasts need recorded sales.", code="no_history")
    extra = {date.fromisoformat(d) for d in (org.settings or {}).get("holidays", [])}
    result = run_forecast(sales, stock, meta, start, end, extra, use_global_model=use_global_model)
    run_id = uuid.uuid4()
    model = MLModel(
        organization_id=org_id,
        task="demand_forecast",
        version=utcnow().strftime("%Y%m%d.%H%M%S"),
        algorithm=result.champion,
        status="champion",
        trained_at=utcnow(),
        training_window_start=start,
        training_window_end=end,
        metrics={
            "validation": _clean(result.validation),
            "test": _clean(result.test),
            "test_interval_coverage_p10_p90": result.test_interval_coverage,
            "selection_metric": "wape (validation window)",
        },
        params={**result.params, "horizons": list(HORIZONS), "window_days": 28},
        data_summary=result.data_summary,
        trained_on_demo_data=org.is_demo,
    )
    for old in db.execute(
        select(MLModel).where(
            MLModel.organization_id == org_id, MLModel.task == "demand_forecast", MLModel.status == "champion"
        )
    ).scalars():
        old.status = "retired"
    db.add(model)
    db.flush()

    saleable = _saleable_by_series(db, org_id, today)
    on_order = _on_order(db, org_id)
    n_fc = n_risk = 0
    for sid, f in result.forecasts.items():
        loc, med = _split(sid)
        fc_ids = {}
        for h in HORIZONS:
            row = DemandForecast(
                organization_id=org_id,
                model_id=model.id,
                run_id=run_id,
                location_id=loc,
                medicine_id=med,
                horizon_days=h,
                forecast_start=today,
                p10=Decimal(str(f[h]["p10"])),
                p50=Decimal(str(f[h]["p50"])),
                p90=Decimal(str(f[h]["p90"])),
                daily=f["daily"][:h],
                algorithm=f["algorithm"],
                factors=f["factors"],
                censored_days=f["censored_days_last_90"],
            )
            db.add(row)
            fc_ids[h] = row
            n_fc += 1
        lead, _, _ = _lead_time(db, org_id, med)
        mean_daily = f[30]["p50"] / 30
        sd_daily = max(0.0, (f[30]["p90"] - f[30]["p10"]) / (2 * 1.2816)) / np.sqrt(30)
        risk = analytical_risk(saleable.get(sid, 0.0), mean_daily, sd_daily, lead, on_order.get(sid, 0.0))
        db.flush()
        db.add(
            StockoutPrediction(
                organization_id=org_id,
                run_id=run_id,
                forecast_id=fc_ids[30].id,
                location_id=loc,
                medicine_id=med,
                saleable_stock=Decimal(str(saleable.get(sid, 0.0))),
                lead_time_days=lead,
                probability=risk.probability,
                risk_level=risk.level,
                days_until_stockout=risk.days_until_stockout,
                recommended_action=risk.action,
                method=f"analytical_normal_lead_time ({result.champion})",
            )
        )
        n_risk += 1
    n_exp = _expiry_risk(db, org_id, run_id, today, result.forecasts)
    db.flush()
    elapsed = time.perf_counter() - t0
    metrics.observe_inference("demand_forecast_run", elapsed)
    log.info(
        "forecast_run", extra={"run_id": str(run_id), "series": len(result.forecasts), "seconds": round(elapsed, 1)}
    )
    return {
        "run_id": run_id,
        "model_id": model.id,
        "model_version": model.version,
        "champion": result.champion,
        "series": len(result.forecasts),
        "forecast_rows": n_fc,
        "stockout_predictions": n_risk,
        "expiry_predictions": n_exp,
        "validation": model.metrics["validation"],
        "test": model.metrics["test"],
        "data_summary": result.data_summary,
        "trained_on_demo_data": org.is_demo,
        "duration_s": round(elapsed, 2),
    }


def _expiry_risk(db: Session, org_id: uuid.UUID, run_id: uuid.UUID, today: date, forecasts: dict) -> int:
    rows = db.execute(
        select(InventoryItem, MedicineBatch)
        .join(MedicineBatch, MedicineBatch.id == InventoryItem.batch_id)
        .where(InventoryItem.organization_id == org_id, InventoryItem.quantity_on_hand > 0)
    ).all()
    groups: dict[str, list] = defaultdict(list)
    for item, batch in rows:
        groups[_sid(item.location_id, item.medicine_id)].append((item, batch))
    n = 0
    for sid, pairs in groups.items():
        f = forecasts.get(sid)
        mean_daily = f[90]["p50"] / 90 if f else 0.0
        sd_daily = (max(0.0, (f[90]["p90"] - f[90]["p10"]) / (2 * 1.2816)) / np.sqrt(90)) if f else 0.0
        inputs = [
            BatchInput(str(b.id), float(i.quantity_on_hand), (b.expiry_date - today).days, float(b.purchase_price))
            for i, b in pairs
            if b.status in ("active", "expired")
        ]
        loc, med = _split(sid)
        for r in batch_expiry_risk(inputs, mean_daily, sd_daily):
            b = next(b for _, b in pairs if str(b.id) == r.key)
            qty = next(i.quantity_on_hand for i, bb in pairs if bb.id == b.id)
            db.add(
                ExpiryPrediction(
                    organization_id=org_id,
                    run_id=run_id,
                    location_id=loc,
                    batch_id=b.id,
                    medicine_id=med,
                    quantity=qty,
                    days_to_expiry=(b.expiry_date - today).days,
                    expected_unsold_qty=Decimal(str(r.expected_unsold)),
                    risk_probability=r.probability,
                    value_at_risk=money(r.value_at_risk),
                    recommended_action=r.action,
                    method="fefo_normal_demand" + ("" if f else " (no forecast: zero demand assumed)"),
                )
            )
            n += 1
    return n


def run_recommendations(
    db: Session,
    org_id: uuid.UUID,
    budget: Decimal | None = None,
    service_level: float = 0.95,
    location_ids: set[uuid.UUID] | None = None,
) -> dict:
    """Uses the latest forecast run. Quantities come from explicit formulas and constraints, never an LLM."""
    latest = db.execute(
        select(DemandForecast.run_id)
        .where(DemandForecast.organization_id == org_id)
        .order_by(DemandForecast.generated_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if latest is None:
        raise BusinessRuleViolation("Run demand forecasting first", code="no_forecast")
    today = inv.today_for(db, org_id)
    fcs = (
        db.execute(select(DemandForecast).where(DemandForecast.run_id == latest, DemandForecast.horizon_days == 30))
        .scalars()
        .all()
    )
    saleable, on_order = _saleable_by_series(db, org_id, today), _on_order(db, org_id)
    items, plans, meta = {}, [], {}
    for fc in fcs:
        if location_ids is not None and fc.location_id not in location_ids:
            continue
        loc = db.get(StockLocation, fc.location_id)
        if loc is None or loc.kind != "branch":
            continue
        sid = _sid(fc.location_id, fc.medicine_id)
        lead, supplier_id, price = _lead_time(db, org_id, fc.medicine_id)
        med = db.get(Medicine, fc.medicine_id)
        if price is None:
            last = db.execute(
                select(MedicineBatch.purchase_price)
                .where(MedicineBatch.medicine_id == fc.medicine_id)
                .order_by(MedicineBatch.received_at.desc())
                .limit(1)
            ).scalar_one_or_none()
            price = last or Decimal("0")
        sm = (
            db.execute(
                select(SupplierMedicine).where(
                    SupplierMedicine.supplier_id == supplier_id, SupplierMedicine.medicine_id == fc.medicine_id
                )
            ).scalar_one_or_none()
            if supplier_id
            else None
        )
        mean = float(fc.p50) / 30
        sd = max(0.0, float(fc.p90 - fc.p10) / (2 * 1.2816)) / np.sqrt(30)
        it = ItemInput(
            key=sid,
            mean_daily=mean,
            sd_daily=sd,
            lead_time_days=lead,
            lead_time_sd=max(1.0, lead * 0.3),
            on_hand=saleable.get(sid, 0.0),
            on_order=on_order.get(sid, 0.0),
            unit_cost=float(price),
            moq=float(sm.min_order_qty) if sm else 1.0,
            pack_multiple=float(sm.pack_multiple) if sm else 1.0,
            shelf_life_days=540,
            service_level=service_level,
            criticality=1.5 if med and med.schedule in ("H", "H1") else 1.0,
        )
        items[sid] = it
        plans.append(plan_item(it))
        meta[sid] = (fc.location_id, fc.medicine_id, supplier_id, Decimal(str(price)), lead)
    budget_alloc = allocate_budget(plans, items, float(budget)) if budget is not None else None
    run_id = uuid.uuid4()
    db.query(InventoryRecommendation).filter(
        InventoryRecommendation.organization_id == org_id, InventoryRecommendation.status == "open"
    ).update({"status": "superseded"})
    created, spend = 0, Decimal("0")
    for p in plans:
        qty = p.recommended_qty if budget_alloc is None else budget_alloc.get(p.key, 0.0)
        constraints = list(p.constraints)
        if budget_alloc is not None and qty < p.recommended_qty:
            constraints.append(f"budget=₹{budget} (reduced from {p.recommended_qty:g})")
        if qty <= 0:
            continue
        loc, med, sup, price, lead = meta[p.key]
        order_by = today if p.inventory_position <= p.reorder_point else None
        db.add(
            InventoryRecommendation(
                organization_id=org_id,
                run_id=run_id,
                location_id=loc,
                medicine_id=med,
                supplier_id=sup,
                recommended_qty=Decimal(str(qty)),
                unit_cost=price,
                reorder_point=Decimal(str(p.reorder_point)),
                safety_stock=Decimal(str(p.safety_stock)),
                eoq=Decimal(str(p.eoq)),
                current_stock=Decimal(str(p.inventory_position)),
                order_by_date=order_by,
                constraints_applied=constraints,
                rationale=p.rationale + f" Supplier lead time {lead} days.",
                status="open",
            )
        )
        spend += money(Decimal(str(qty)) * price)
        created += 1
    db.flush()
    return {
        "run_id": run_id,
        "forecast_run_id": latest,
        "recommendations": created,
        "estimated_spend": spend,
        "budget": budget,
        "service_level": service_level,
    }


def run_anomaly_detection(db: Session, org_id: uuid.UUID, days: int = 180) -> dict:
    since = utcnow() - timedelta(days=days)
    rows = (
        db.execute(
            select(StockMovement).where(StockMovement.organization_id == org_id, StockMovement.created_at >= since)
        )
        .scalars()
        .all()
    )
    df = pd.DataFrame(
        [
            {
                "id": str(m.id),
                "created_at": m.created_at,
                "location_id": str(m.location_id),
                "medicine_id": str(m.medicine_id),
                "movement_type": m.movement_type,
                "quantity": float(m.quantity),
                "unit_cost": float(m.unit_cost),
                "created_by": str(m.created_by),
            }
            for m in rows
        ]
    )
    if len(df):
        df["created_at"] = pd.to_datetime(df["created_at"], utc=True)
    flags = detect(df)
    existing = {
        str(x)
        for (x,) in db.execute(select(InventoryAnomaly.movement_id).where(InventoryAnomaly.organization_id == org_id))
    }
    run_id, created = uuid.uuid4(), 0
    for f in flags:
        if f.movement_id in existing:
            continue
        mv = db.get(StockMovement, uuid.UUID(f.movement_id))
        db.add(
            InventoryAnomaly(
                organization_id=org_id,
                run_id=run_id,
                movement_id=mv.id,
                location_id=mv.location_id,
                category=f.category,
                score=f.score,
                explanation=f.explanation,
                evidence=f.evidence,
            )
        )
        created += 1
    db.flush()
    if created:
        from app.modules.notifications.service import notify

        notify(
            db,
            org_id,
            event_type="inventory_anomaly",
            severity="warning",
            title=f"{created} unusual inventory movement(s) flagged for review",
            body="Statistical review flagged movements. Flags are prompts to check documents, not findings.",
            permission_audience="anomaly:review",
            dedupe_key=f"anomaly-run:{run_id}",
            link="/ai/anomalies",
        )
    return {"run_id": run_id, "movements_scanned": len(df), "flagged": created}


def _clean(d: dict) -> dict:
    return {
        k: {m: (None if v is None or (isinstance(v, float) and np.isnan(v)) else round(v, 4)) for m, v in mv.items()}
        for k, mv in d.items()
    }

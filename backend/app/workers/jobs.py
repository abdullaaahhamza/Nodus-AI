"""Scheduled jobs as plain functions (each opens its own session per organisation, so one tenant's failure does
not affect another). `app.workers.celery_app` wraps them as Celery tasks; tests call them directly."""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import aware, utcnow
from app.db.session import session_factory
from app.modules.ai import service as ai_service
from app.modules.ai.models import MLModel
from app.modules.inventory import service as inv
from app.modules.inventory.models import InventoryItem, MedicineBatch
from app.modules.notifications.service import notify
from app.modules.organization.models import Organization
from app.modules.organization.router import has_feature

log = logging.getLogger("nodus.jobs")


def _active_orgs(db: Session) -> list[uuid.UUID]:
    return list(db.execute(select(Organization.id).where(Organization.status == "active")).scalars())


def _per_org(job_name: str, fn) -> dict:  # noqa: ANN001
    results: dict[str, object] = {}
    factory = session_factory()
    with factory() as db:
        orgs = _active_orgs(db)
    for org_id in orgs:
        with factory() as db:
            try:
                results[str(org_id)] = fn(db, org_id)
                db.commit()
            except Exception as exc:  # noqa: BLE001 - isolate tenants; failure is logged and reported
                db.rollback()
                log.exception("job_failed", extra={"job": job_name, "org_id": str(org_id)})
                results[str(org_id)] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
    return results


def expiry_sweep_org(db: Session, org_id: uuid.UUID) -> dict:
    """Marks expired batches and raises de-duplicated near-expiry alerts for the configured windows."""
    expired = inv.mark_expired_batches(db, org_id)
    today = inv.today_for(db, org_id)
    windows = sorted(get_settings().expiry_alert_days)
    alerts = 0
    rows = db.execute(
        select(MedicineBatch, InventoryItem.location_id, InventoryItem.quantity_on_hand)
        .join(InventoryItem, InventoryItem.batch_id == MedicineBatch.id)
        .where(
            MedicineBatch.organization_id == org_id,
            InventoryItem.quantity_on_hand > 0,
            MedicineBatch.expiry_date <= today + timedelta(days=windows[-1]),
        )
    ).all()
    for batch, location_id, qty in rows:
        days = (batch.expiry_date - today).days
        if days <= 0:
            window, severity, title = 0, "critical", f"Expired stock on hand: batch {batch.batch_number}"
        else:
            window = next(w for w in windows if days <= w)
            severity = "warning" if window <= 30 else "info"
            title = f"Batch {batch.batch_number} expires in {days} days"
        n = notify(
            db,
            org_id,
            event_type="inventory.expiry",
            title=title,
            severity=severity,
            body=f"{qty} unit(s) of batch {batch.batch_number} (expiry {batch.expiry_date}) at this location.",
            dedupe_key=f"expiry:{batch.id}:{location_id}:{window}",
            permission_audience="inventory:read",
            link=f"/inventory/batches/{batch.id}",
        )
        alerts += n is not None
    return {"expired_marked": expired, "alerts_raised": alerts}


def forecast_org(db: Session, org_id: uuid.UUID, min_hours_between_runs: int = 20) -> dict:
    if not has_feature(db, org_id, "forecasting"):
        return {"skipped": "plan has no forecasting"}
    last = db.execute(
        select(MLModel.trained_at).where(MLModel.organization_id == org_id).order_by(MLModel.trained_at.desc()).limit(1)
    ).scalar_one_or_none()
    if last is not None and utcnow() - aware(last) < timedelta(hours=min_hours_between_runs):
        return {"skipped": "recent run exists"}
    out = ai_service.run_forecasting(db, org_id)
    anomalies = ai_service.run_anomaly_detection(db, org_id)
    return {
        "model_id": str(out["model_id"]),
        "champion": out["champion"],
        "series": out["series"],
        "anomalies": anomalies.get("flagged"),
    }


def low_stock_alerts_org(db: Session, org_id: uuid.UUID) -> dict:
    """Uses the same stock summary as the dashboard, under a system context with org-wide read."""
    from app.api.deps import AuthContext

    ctx = AuthContext(
        user=None,
        org_id=org_id,
        session_id=uuid.uuid4(),  # type: ignore[arg-type]
        org_permissions={"inventory:read", "report:read"},
    )
    raised = 0
    for row in inv.stock_summary(db, ctx, None):
        if row["status"] in ("out", "low"):
            n = notify(
                db,
                org_id,
                event_type="inventory.low_stock",
                severity="warning" if row["status"] == "out" else "info",
                title=f"{row['medicine_name']}: {'out of stock' if row['status'] == 'out' else 'low stock'}",
                body=f"Saleable {row['saleable']} vs reorder level {row['reorder_level']}.",
                dedupe_key=f"lowstock:{row['location_id']}:{row['medicine_id']}:{inv.today_for(db, org_id)}",
                permission_audience="inventory:read",
            )
            raised += n is not None
    return {"alerts_raised": raised}


def expiry_sweep() -> dict:
    return _per_org("expiry_sweep", expiry_sweep_org)


def nightly_forecast() -> dict:
    return _per_org("nightly_forecast", forecast_org)


def low_stock_alerts() -> dict:
    return _per_org("low_stock_alerts", low_stock_alerts_org)

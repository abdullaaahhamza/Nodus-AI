"""Dashboard KPIs and reports. Every number is computed from database records at request time."""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.india import money
from app.core.security import aware
from app.modules.ai.models import StockoutPrediction
from app.modules.catalog.models import Medicine
from app.modules.inventory import service as inv
from app.modules.organization.models import Organization
from app.modules.purchasing.models import GoodsReceipt, PurchaseOrder
from app.modules.sales.models import Sale, SaleItem

ZERO = Decimal("0")
COMPLETED = ("completed", "partially_returned", "returned")


def utc_bounds(tz: str, start: date, end: date) -> tuple[datetime, datetime]:
    zone = ZoneInfo(tz)
    lo = datetime.combine(start, time.min, zone).astimezone(UTC)
    hi = datetime.combine(end + timedelta(days=1), time.min, zone).astimezone(UTC)
    return lo, hi


def _org_tz(db: Session, org_id: uuid.UUID) -> str:
    org = db.get(Organization, org_id)
    return org.timezone if org else "Asia/Kolkata"


def _sale_scope(stmt, ctx: AuthContext, location_ids: set | None):
    stmt = stmt.where(Sale.organization_id == ctx.org_id)
    if location_ids is not None:
        stmt = stmt.where(Sale.location_id.in_(location_ids))
    return stmt


def net_sales_lines(
    db: Session,
    ctx: AuthContext,
    location_ids: set | None,
    lo: datetime,
    hi: datetime,
    category_id: uuid.UUID | None = None,
):
    """Per sale line: (sold_at, location, medicine, net qty, net revenue, net cost). Returns are netted out."""
    stmt = (
        select(
            Sale.sold_at,
            Sale.location_id,
            SaleItem.medicine_id,
            SaleItem.quantity,
            SaleItem.quantity_returned,
            SaleItem.line_total,
            SaleItem.taxable_value,
            SaleItem.unit_cost,
        )
        .join(SaleItem, SaleItem.sale_id == Sale.id)
        .where(Sale.status.in_(COMPLETED), Sale.sold_at >= lo, Sale.sold_at < hi)
    )
    stmt = _sale_scope(stmt, ctx, location_ids)
    if category_id:
        stmt = stmt.join(Medicine, Medicine.id == SaleItem.medicine_id).where(Medicine.category_id == category_id)
    for r in db.execute(stmt):
        kept = r.quantity - r.quantity_returned
        if kept <= 0:
            continue
        frac = kept / r.quantity
        yield (
            aware(r.sold_at),
            r.location_id,
            r.medicine_id,
            kept,
            money(r.line_total * frac),
            money(r.taxable_value * frac),
            money(r.unit_cost * kept),
        )


def dashboard(
    db: Session,
    ctx: AuthContext,
    location_ids: set | None,
    start: date,
    end: date,
    category_id: uuid.UUID | None = None,
) -> dict:
    tz = _org_tz(db, ctx.org_id)
    today = inv.today_for(db, ctx.org_id)
    lo, hi = utc_bounds(tz, start, end)
    t_lo, t_hi = utc_bounds(tz, today, today)
    m_lo, _ = utc_bounds(tz, today.replace(day=1), today)

    # ---- stock
    stock = inv.stock_summary(db, ctx, location_ids)
    if category_id:
        cat_meds = {
            m
            for (m,) in db.execute(
                select(Medicine.id).where(Medicine.organization_id == ctx.org_id, Medicine.category_id == category_id)
            )
        }
        stock = [s for s in stock if s["medicine_id"] in cat_meds]
    stock_value = sum((s["stock_value"] for s in stock), ZERO)
    low = [s for s in stock if s["status"] == "low"]
    out = [s for s in stock if s["status"] == "out"]

    batches = inv.batches_query(db, ctx, location_ids=location_ids)
    expiry_days = max((db.get(Organization, ctx.org_id).settings or {}).get("expiry_alert_days", [90]))
    expiring = [b for b in batches if 0 < b["days_to_expiry"] <= expiry_days]
    expired = [b for b in batches if b["days_to_expiry"] <= 0 and b["quantity_on_hand"] + b["quantity_blocked"] > 0]
    expiring_value = sum((money(b["quantity_on_hand"] * b["purchase_price"]) for b in expiring), ZERO)
    expired_value = sum(
        (money((b["quantity_on_hand"] + b["quantity_blocked"]) * b["purchase_price"]) for b in expired), ZERO
    )

    # ---- sales
    revenue = cogs = taxable = ZERO
    units = ZERO
    daily: dict[str, Decimal] = defaultdict(lambda: ZERO)
    by_med: dict[uuid.UUID, list] = defaultdict(lambda: [ZERO, ZERO])
    for sold_at, _loc, med_id, qty, rev, tax_val, cost in net_sales_lines(db, ctx, location_ids, lo, hi, category_id):
        revenue += rev
        taxable += tax_val
        cogs += cost
        units += qty
        daily[sold_at.astimezone(ZoneInfo(tz)).date().isoformat()] += rev
        by_med[med_id][0] += qty
        by_med[med_id][1] += rev
    today_sales = sum((r[4] for r in net_sales_lines(db, ctx, location_ids, t_lo, t_hi, category_id)), ZERO)
    month_sales = sum((r[4] for r in net_sales_lines(db, ctx, location_ids, m_lo, t_hi, category_id)), ZERO)
    invoices = db.execute(
        _sale_scope(select(func.count()).select_from(Sale), ctx, location_ids).where(
            Sale.status.in_(COMPLETED), Sale.sold_at >= lo, Sale.sold_at < hi
        )
    ).scalar_one()

    days = max(1, (end - start).days + 1)
    # Inventory turnover (annualised) = COGS / current stock value (approximation of average inventory).
    turnover = float(cogs / stock_value * Decimal(365) / days) if stock_value > 0 else None
    daily_cogs = cogs / days
    coverage_days = float(stock_value / daily_cogs) if daily_cogs > 0 else None

    # ---- dead stock: on hand but no sale in the last 90 days
    d_lo, _ = utc_bounds(tz, today - timedelta(days=90), today)
    sold_recent = {r[2] for r in net_sales_lines(db, ctx, location_ids, d_lo, t_hi)}
    dead = [s for s in stock if s["on_hand"] > 0 and s["medicine_id"] not in sold_recent]
    dead_value = sum((s["stock_value"] for s in dead), ZERO)

    # ---- purchasing
    grn_stmt = select(func.coalesce(func.sum(GoodsReceipt.total_value), 0)).where(
        GoodsReceipt.organization_id == ctx.org_id, GoodsReceipt.received_at >= lo, GoodsReceipt.received_at < hi
    )
    po_stmt = (
        select(func.count())
        .select_from(PurchaseOrder)
        .where(
            PurchaseOrder.organization_id == ctx.org_id,
            PurchaseOrder.status.in_(("draft", "submitted", "approved", "partially_received")),
        )
    )
    if location_ids is not None:
        grn_stmt = grn_stmt.where(GoodsReceipt.location_id.in_(location_ids))
        po_stmt = po_stmt.where(PurchaseOrder.location_id.in_(location_ids))
    purchase_value = money(db.execute(grn_stmt).scalar_one())
    pending_pos = db.execute(po_stmt).scalar_one()

    # ---- latest stockout predictions (from the most recent run only)
    last_run = db.execute(
        select(StockoutPrediction.run_id, StockoutPrediction.generated_at)
        .where(StockoutPrediction.organization_id == ctx.org_id)
        .order_by(StockoutPrediction.generated_at.desc())
        .limit(1)
    ).first()
    high_risk = 0
    if last_run:
        q = (
            select(func.count())
            .select_from(StockoutPrediction)
            .where(StockoutPrediction.run_id == last_run[0], StockoutPrediction.risk_level == "high")
        )
        if location_ids is not None:
            q = q.where(StockoutPrediction.location_id.in_(location_ids))
        high_risk = db.execute(q).scalar_one()

    names = (
        {
            m.id: m.brand_name
            for m in db.execute(select(Medicine).where(Medicine.id.in_(by_med.keys()))).unique().scalars()
        }
        if by_med
        else {}
    )
    top = sorted(by_med.items(), key=lambda kv: kv[1][1], reverse=True)[:10]
    series = []
    d = start
    while d <= end:
        series.append({"date": d.isoformat(), "revenue": daily.get(d.isoformat(), ZERO)})
        d += timedelta(days=1)

    active_skus = db.execute(
        select(func.count())
        .select_from(Medicine)
        .where(Medicine.organization_id == ctx.org_id, Medicine.is_active.is_(True))
    ).scalar_one()

    kpis = {
        "active_skus": active_skus,
        "stocked_skus": len({s["medicine_id"] for s in stock if s["on_hand"] > 0}),
        "stock_value": stock_value,
        "saleable_units": sum((s["saleable"] for s in stock), ZERO),
        "low_stock_count": len(low),
        "out_of_stock_count": len(out),
        "expiring_count": len(expiring),
        "expiring_value": expiring_value,
        "expiry_window_days": expiry_days,
        "expired_count": len(expired),
        "expired_value": expired_value,
        "today_sales": today_sales,
        "month_sales": month_sales,
        "period_revenue": revenue,
        "period_taxable_value": taxable,
        "period_gross_margin": taxable - cogs,  # margin on taxable value (GST is not revenue)
        "period_invoices": invoices,
        "period_units": units,
        "purchase_value": purchase_value,
        "pending_purchase_orders": pending_pos,
        "inventory_turnover_annualised": round(turnover, 2) if turnover is not None else None,
        "stock_coverage_days": round(coverage_days, 1) if coverage_days is not None else None,
        "dead_stock_count": len(dead),
        "dead_stock_value": dead_value,
        "high_stockout_risk_count": high_risk,
        "stockout_predictions_at": last_run[1] if last_run else None,
    }
    return {
        "period": {"start": start, "end": end, "timezone": tz},
        "kpis": kpis,
        "sales_series": series,
        "top_medicines": [
            {"medicine_id": k, "name": names.get(k, "?"), "units": v[0], "revenue": v[1]} for k, v in top
        ],
        "low_stock": sorted(low + out, key=lambda s: s["saleable"])[:15],
        "expiring_soon": expiring[:15],
        "insights": _insights(kpis),
    }


def _insights(k: dict) -> list[dict]:
    """Deterministic, rule-based observations derived from the KPIs above (not LLM-generated)."""
    out = []
    if k["expired_count"]:
        out.append(
            {
                "severity": "critical",
                "text": f"{k['expired_count']} expired batch(es) worth ₹{k['expired_value']} "
                "are still on hand. Segregate them and start the return/disposal workflow.",
            }
        )
    if k["out_of_stock_count"]:
        out.append({"severity": "warning", "text": f"{k['out_of_stock_count']} medicine(s) have no saleable stock."})
    if k["high_stockout_risk_count"]:
        out.append(
            {
                "severity": "warning",
                "text": f"{k['high_stockout_risk_count']} item(s) are at high risk of stockout "
                "within supplier lead time (latest forecast run).",
            }
        )
    if k["expiring_value"] > 0:
        out.append(
            {
                "severity": "info",
                "text": f"₹{k['expiring_value']} of stock expires within "
                f"{k['expiry_window_days']} days. Review the expiry dashboard.",
            }
        )
    if k["dead_stock_value"] > 0 and k["stock_value"] > 0:
        share = float(k["dead_stock_value"] / k["stock_value"] * 100)
        if share >= 10:
            out.append({"severity": "info", "text": f"{share:.0f}% of stock value has not sold in 90 days."})
    return out


def sales_report(
    db: Session, ctx: AuthContext, location_ids: set | None, start: date, end: date, group_by: str
) -> list[dict]:
    tz = _org_tz(db, ctx.org_id)
    lo, hi = utc_bounds(tz, start, end)
    rows: dict = defaultdict(lambda: {"units": ZERO, "revenue": ZERO, "taxable_value": ZERO, "cost": ZERO})
    meds = {}
    for sold_at, loc, med_id, qty, rev, tax_val, cost in net_sales_lines(db, ctx, location_ids, lo, hi):
        local = sold_at.astimezone(ZoneInfo(tz)).date()
        key = {
            "day": local.isoformat(),
            "month": local.strftime("%Y-%m"),
            "medicine": str(med_id),
            "location": str(loc),
        }[group_by]
        r = rows[key]
        r["units"] += qty
        r["revenue"] += rev
        r["taxable_value"] += tax_val
        r["cost"] += cost
        meds[med_id] = True
    labels = {}
    if group_by == "medicine" and meds:
        labels = {
            str(m.id): m.brand_name
            for m in db.execute(select(Medicine).where(Medicine.id.in_(meds))).unique().scalars()
        }
    if group_by == "location":
        from app.modules.organization.models import StockLocation

        labels = {
            str(loc.id): loc.name
            for loc in db.execute(select(StockLocation).where(StockLocation.organization_id == ctx.org_id)).scalars()
        }
    out = []
    for key, r in sorted(rows.items()):
        margin = r["taxable_value"] - r["cost"]
        out.append(
            {
                "key": key,
                "label": labels.get(key, key),
                "units": r["units"],
                "revenue": r["revenue"],
                "taxable_value": r["taxable_value"],
                "cost": r["cost"],
                "gross_margin": margin,
                "margin_pct": round(float(margin / r["taxable_value"] * 100), 1) if r["taxable_value"] else None,
            }
        )
    return out


def expiry_report(db: Session, ctx: AuthContext, location_ids: set | None, days: int) -> list[dict]:
    rows = inv.batches_query(db, ctx, location_ids=location_ids)
    out = []
    for b in rows:
        if b["days_to_expiry"] <= days:
            qty = b["quantity_on_hand"] + b["quantity_blocked"]
            out.append(
                {
                    **b,
                    "value_at_cost": money(qty * b["purchase_price"]),
                    "bucket": "expired"
                    if b["days_to_expiry"] <= 0
                    else next(f"<= {d} days" for d in (30, 60, 90, 180, 365, 10_000) if b["days_to_expiry"] <= d),
                }
            )
    return out

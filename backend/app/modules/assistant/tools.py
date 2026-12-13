"""Assistant tools bound to the caller's auth context.

Every tool reuses the same service/route functions the REST API uses, so location scoping and permission checks
are identical to what the user could see on screen. Tools are read-only.
"""

from __future__ import annotations

import re
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Literal

from genai.retrieval import Chunk, rank
from genai.tools import ToolSpec
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.modules.ai import router as ai_router
from app.modules.analytics import service as analytics
from app.modules.assistant.models import KnowledgeChunk, KnowledgeDocument
from app.modules.catalog.models import Medicine
from app.modules.catalog.service import search_stmt
from app.modules.inventory import service as inv
from app.modules.organization.models import StockLocation
from app.modules.purchasing.service import supplier_performance

MAX_ROWS = 15
STOP_WORDS = {
    "what",
    "which",
    "much",
    "many",
    "stock",
    "have",
    "does",
    "show",
    "tell",
    "about",
    "level",
    "levels",
    "available",
    "forecast",
    "demand",
    "next",
    "month",
    "week",
    "days",
    "expected",
    "predict",
    "sales",
    "there",
    "left",
    "with",
    "from",
    "this",
    "that",
    "will",
    "should",
    "need",
    "units",
    "tablets",
}


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LocationArgs(_Args):
    location_id: uuid.UUID | None = Field(
        default=None, description="Restrict to one branch/warehouse (id from context)"
    )


class StockoutArgs(LocationArgs):
    risk_level: Literal["high", "medium", "low"] | None = Field(default=None, description="Filter by risk level")


class ExpiryArgs(LocationArgs):
    days: int = Field(default=90, ge=0, le=365, description="Window in days; 0 = already expired only")


class SalesArgs(LocationArgs):
    days: int = Field(default=30, ge=1, le=180, description="Length of the recent period in days")


class AnomalyArgs(_Args):
    review_status: Literal["open", "confirmed_issue", "false_positive", "dismissed"] = "open"


class QueryArgs(LocationArgs):
    query: str = Field(min_length=2, max_length=120, description="Medicine brand, generic name or SKU")


class ForecastArgs(QueryArgs):
    horizon_days: Literal[7, 14, 30, 60, 90] = 30


class KnowledgeArgs(_Args):
    query: str = Field(min_length=2, max_length=300, description="What to look up in the organisation's documents")


class NoArgs(_Args):
    pass


def _inr(v) -> str:  # noqa: ANN001
    return f"₹{Decimal(str(v)):,.2f}"


def _qty(v) -> str:  # noqa: ANN001
    d = Decimal(str(v))
    return f"{d.normalize():f}" if d == d.to_integral() else f"{d:.2f}"


def _clip(rows: list) -> list:
    return rows[:MAX_ROWS]


def _report_scope(ctx: AuthContext, perm: str, location_id: uuid.UUID | None) -> set | None:
    if location_id:
        ctx.require(perm, location_id)
        return {location_id}
    return ctx.locations_for(perm)


def build_tools(db: Session, ctx: AuthContext) -> list[ToolSpec]:
    loc_names = {
        loc.id: loc.name
        for loc in db.execute(select(StockLocation).where(StockLocation.organization_id == ctx.org_id)).scalars()
    }

    def lname(i) -> str:  # noqa: ANN001
        return loc_names.get(i, str(i))

    def stockout(a: StockoutArgs) -> dict:
        out = ai_router.stockout(risk_level=a.risk_level, location_id=a.location_id, ctx=ctx, db=db)
        items = out["items"]
        if out["run_id"] is None:
            return {
                "summary": "No forecast run exists yet, so there are no stockout predictions. Run a forecast "
                "from AI Insights first.",
                "items": [],
            }
        high = [i for i in items if i["risk_level"] == "high"]
        lines = [
            f"- {i['medicine_name']} @ {lname(i['location_id'])}: {round(i['probability'] * 100)}% chance of "
            f"stocking out within lead time ({i['lead_time_days']} d); saleable {_qty(i['saleable_stock'])}"
            + (f", ~{i['days_until_stockout']} days of cover" if i["days_until_stockout"] is not None else "")
            for i in _clip(items)
        ]
        return {
            "summary": f"{len(items)} item-location(s) in the latest run; {len(high)} at high risk.\n"
            + "\n".join(lines),
            "run_id": out["run_id"],
            "items": [
                {
                    k: i[k]
                    for k in (
                        "medicine_name",
                        "location_id",
                        "probability",
                        "risk_level",
                        "saleable_stock",
                        "lead_time_days",
                        "days_until_stockout",
                        "recommended_action",
                    )
                }
                for i in _clip(items)
            ],
        }

    def expiring(a: ExpiryArgs) -> dict:
        rows = analytics.expiry_report(db, ctx, _report_scope(ctx, "inventory:read", a.location_id), a.days)
        rows.sort(key=lambda r: r["days_to_expiry"])
        total = sum((r["value_at_cost"] for r in rows), Decimal("0"))
        lines = [
            f"- {r['medicine_name']} batch {r['batch_number']}: {_qty(r['quantity_on_hand'])} units, "
            + ("EXPIRED" if r["days_to_expiry"] <= 0 else f"expires in {r['days_to_expiry']} d")
            + (f", {_inr(r['value_at_cost'])} at cost" if ctx.has_anywhere("finance:read") else "")
            for r in _clip(rows)
        ]
        value = f" worth {_inr(total)} at cost" if ctx.has_anywhere("finance:read") else ""
        return {
            "summary": f"{len(rows)} batch(es) expired or expiring within {a.days} days{value}.\n" + "\n".join(lines),
            "items": [
                {
                    k: r.get(k)
                    for k in (
                        "medicine_name",
                        "batch_number",
                        "expiry_date",
                        "days_to_expiry",
                        "quantity_on_hand",
                        "bucket",
                    )
                }
                for r in _clip(rows)
            ],
        }

    def reorder(a: LocationArgs) -> dict:
        rows = ai_router.recommendations(status="open", location_id=a.location_id, ctx=ctx, db=db)
        total = sum((r["estimated_cost"] for r in rows), Decimal("0"))
        lines = [
            f"- {r['medicine_name']} @ {lname(r['location_id'])}: order {_qty(r['recommended_qty'])} "
            f"(stock {_qty(r['current_stock'])}, reorder point {_qty(r['reorder_point'])}), "
            f"order by {r['order_by_date']}, est. {_inr(r['estimated_cost'])}"
            for r in _clip(rows)
        ]
        if not rows:
            return {
                "summary": "There are no open reorder recommendations. Generate them from AI Insights → "
                "Recommendations.",
                "items": [],
            }
        return {
            "summary": f"{len(rows)} open recommendation(s), estimated {_inr(total)} in total. These are "
            "suggestions only; a purchase order still needs human approval.\n" + "\n".join(lines),
            "items": [
                {
                    k: r[k]
                    for k in (
                        "medicine_name",
                        "location_id",
                        "recommended_qty",
                        "estimated_cost",
                        "order_by_date",
                        "rationale",
                    )
                }
                for r in _clip(rows)
            ],
        }

    def sales(a: SalesArgs) -> dict:
        scope = _report_scope(ctx, "report:read", a.location_id)
        end = inv.today_for(db, ctx.org_id)
        start = end - timedelta(days=a.days - 1)
        prev_end, prev_start = start - timedelta(days=1), start - timedelta(days=a.days)
        cur = analytics.sales_report(db, ctx, scope, start, end, "medicine")
        prev = analytics.sales_report(db, ctx, scope, prev_start, prev_end, "medicine")
        rev = sum((r["revenue"] for r in cur), Decimal("0"))
        prev_rev = sum((r["revenue"] for r in prev), Decimal("0"))
        change = None if not prev_rev else round(float((rev - prev_rev) / prev_rev * 100), 1)
        prev_by = {r["key"]: r["revenue"] for r in prev}
        top = sorted(cur, key=lambda r: r["revenue"], reverse=True)[:8]
        lines = [
            f"- {r['label']}: {_inr(r['revenue'])} ({_qty(r['units'])} units; "
            f"previous {_inr(prev_by.get(r['key'], 0))})"
            for r in top
        ]
        ch = (
            "no sales in the previous period to compare"
            if change is None
            else f"{change:+.1f}% vs previous {a.days} days"
        )
        return {
            "summary": f"Net sales {start} to {end}: {_inr(rev)} ({ch}; previous {_inr(prev_rev)}).\nTop medicines:\n"
            + "\n".join(lines),
            "period": [start, end],
            "revenue": rev,
            "previous_revenue": prev_rev,
            "change_pct": change,
            "top": [{"medicine": r["label"], "revenue": r["revenue"], "units": r["units"]} for r in top],
        }

    def suppliers(_: NoArgs) -> dict:
        rows = supplier_performance(db, ctx.org_id)
        lines = [
            f"- {r.supplier_name}: on-time "
            + (f"{round(r.on_time_rate * 100)}%" if r.on_time_rate is not None else "n/a")
            + (f", avg lead {r.avg_lead_time_days:.1f} d" if r.avg_lead_time_days is not None else "")
            + (f", fill rate {round(r.fill_rate * 100)}%" if r.fill_rate is not None else "")
            + f", {r.late_deliveries} late; score "
            + (f"{r.reliability_score:.0f}/100" if r.reliability_score is not None else f"n/a ({r.score_basis})")
            for r in rows
        ]
        return {
            "summary": f"{len(rows)} supplier(s), from goods-receipt history.\n" + "\n".join(lines),
            "items": [r.model_dump(mode="json") for r in rows],
        }

    def anomalies(a: AnomalyArgs) -> dict:
        rows = ai_router.anomalies(review_status=a.review_status, ctx=ctx, db=db)
        lines = [f"- [{r['category']}] {lname(r['location_id'])}: {r['explanation']}" for r in _clip(rows)]
        return {
            "summary": f"{len(rows)} {a.review_status.replace('_', ' ')} anomaly flag(s). Flags are statistical "
            "outliers to review, not proof of wrongdoing.\n" + "\n".join(lines),
            "items": [
                {k: r[k] for k in ("category", "score", "explanation", "location_id", "review_status")}
                for r in _clip(rows)
            ],
        }

    def find_meds(query: str) -> list[Medicine]:
        """Whole phrase first; then individual words (the rule-based router passes the full question)."""
        meds = db.execute(search_stmt(ctx, query).limit(5)).unique().scalars().all()
        if meds:
            return list(meds)
        for word in sorted(re.findall(r"[A-Za-z0-9-]{4,}", query), key=len, reverse=True):
            if word.lower() in STOP_WORDS:
                continue
            meds = db.execute(search_stmt(ctx, word).limit(5)).unique().scalars().all()
            if meds:
                return list(meds)
        return []

    def stock(a: QueryArgs) -> dict:
        ids = {m.id for m in find_meds(a.query)}
        rows = [
            r
            for r in inv.stock_summary(db, ctx, _report_scope(ctx, "inventory:read", a.location_id))
            if r["medicine_id"] in ids
        ]
        if not rows:
            return {"summary": f"No stocked medicine matches '{a.query}'.", "items": []}
        lines = [
            f"- {r['medicine_name']} ({r['generic_name'] or 'no generic recorded'}) @ {lname(r['location_id'])}: "
            f"saleable {_qty(r['saleable'])}, blocked {_qty(r['blocked'])}, status {r['status']}"
            + (f", nearest expiry {r['nearest_expiry']}" if r["nearest_expiry"] else "")
            for r in _clip(rows)
        ]
        return {
            "summary": "\n".join(lines),
            "items": [
                {
                    k: r[k]
                    for k in (
                        "medicine_name",
                        "location_id",
                        "saleable",
                        "blocked",
                        "status",
                        "nearest_expiry",
                        "reorder_level",
                    )
                }
                for r in _clip(rows)
            ],
        }

    def forecast(a: ForecastArgs) -> dict:
        meds = find_meds(a.query)
        if not meds:
            return {"summary": f"No medicine matches '{a.query}'.", "items": []}
        items = []
        for m in meds:
            out = ai_router.get_forecasts(
                horizon=a.horizon_days, location_id=a.location_id, medicine_id=m.id, limit=50, ctx=ctx, db=db
            )
            items += out["items"]
        if not items:
            return {
                "summary": "No forecast exists for that medicine yet. Run a forecast from AI Insights.",
                "items": [],
            }
        lines = [
            f"- {i['medicine_name']} @ {lname(i['location_id'])}, next {i['horizon_days']} days: about "
            f"{_qty(round(i['p50']))} units (80% range {_qty(round(i['p10']))}–{_qty(round(i['p90']))}); "
            f"model {i['algorithm']}"
            for i in _clip(items)
        ]
        return {
            "summary": "Demand forecast (estimate):\n" + "\n".join(lines),
            "items": [
                {k: i[k] for k in ("medicine_name", "location_id", "horizon_days", "p10", "p50", "p90", "algorithm")}
                for i in _clip(items)
            ],
        }

    def knowledge(a: KnowledgeArgs) -> dict:
        rows = db.execute(
            select(KnowledgeChunk, KnowledgeDocument.title)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
            .where(KnowledgeChunk.organization_id == ctx.org_id)
        ).all()
        chunks = [Chunk(str(c.document_id), title, c.chunk_index, c.text) for c, title in rows]
        hits = rank(a.query, chunks)
        if not hits:
            return {"summary": "Nothing relevant was found in the organisation's knowledge base.", "citations": []}
        cites = [
            {"document_id": c.document_id, "title": c.title, "chunk": c.index, "score": round(s, 3), "text": c.text}
            for c, s in hits
        ]
        body = "\n\n".join(f"[{i + 1}] {c['title']} (part {c['chunk'] + 1}):\n{c['text']}" for i, c in enumerate(cites))
        return {"summary": f"Passages from your knowledge base:\n\n{body}", "citations": cites}

    return [
        ToolSpec(
            "get_stockout_risk",
            "Latest ML stockout-risk predictions per medicine and location: probability "
            "of running out within supplier lead time, days of cover, saleable stock.",
            StockoutArgs,
            "ai:read",
            stockout,
            ("stockout", "stock out", "run out", "running out", "shortage", "at risk"),
        ),
        ToolSpec(
            "get_expiring_batches",
            "Batches already expired or expiring within N days, with quantity and value at cost.",
            ExpiryArgs,
            "inventory:read",
            expiring,
            ("expir", "near expiry", "short dated", "shelf life"),
        ),
        ToolSpec(
            "get_reorder_recommendations",
            "Open reorder recommendations from the optimiser (quantity, order-by "
            "date, estimated cost, rationale). Suggestions only.",
            LocationArgs,
            "ai:read",
            reorder,
            ("reorder", "re-order", "what should i order", "purchase suggestion", "replenish", "order more"),
        ),
        ToolSpec(
            "compare_sales",
            "Net sales for the last N days compared with the N days before, with top medicines.",
            SalesArgs,
            "report:read",
            sales,
            ("sales", "revenue", "selling", "sold", "turnover", "compare"),
        ),
        ToolSpec(
            "get_supplier_performance",
            "Supplier on-time rate, lead time, fill rate and reliability score from receipt history.",
            NoArgs,
            "supplier:read",
            suppliers,
            ("supplier", "vendor", "distributor", "late deliver", "delay"),
        ),
        ToolSpec(
            "get_inventory_anomalies",
            "Statistical anomaly flags on stock movements (unusual adjustments, "
            "write-offs, sales spikes) and their review status.",
            AnomalyArgs,
            "ai:read",
            anomalies,
            ("anomal", "unusual", "suspicious", "outlier", "pilferage", "shrinkage"),
        ),
        ToolSpec(
            "get_stock_level",
            "Current saleable, blocked stock and nearest expiry for medicines matching a name or SKU.",
            QueryArgs,
            "inventory:read",
            stock,
            ("how much", "how many", "in stock", "stock of", "stock level", "available"),
        ),
        ToolSpec(
            "get_demand_forecast",
            "Demand forecast (P10/P50/P90) for medicines matching a name, over 7–90 days.",
            ForecastArgs,
            "ai:read",
            forecast,
            ("forecast", "demand", "predict", "expected sales", "next month"),
        ),
        ToolSpec(
            "search_knowledge_base",
            "Search documents the organisation uploaded (SOPs, supplier terms, "
            "policies). Returns passages with citations.",
            KnowledgeArgs,
            "assistant:use",
            knowledge,
            ("policy", "sop", "procedure", "document", "terms", "guideline", "knowledge"),
        ),
    ]

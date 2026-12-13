from __future__ import annotations

import csv
import io
import uuid
from datetime import date, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require
from app.core.errors import BusinessRuleViolation
from app.db.session import get_db
from app.modules.analytics import service
from app.modules.identity import audit
from app.modules.inventory import service as inv
from app.modules.organization.models import Organization
from app.modules.purchasing.service import supplier_performance

router = APIRouter(tags=["analytics & reports"])
MAX_RANGE_DAYS = 400


def _scope(ctx: AuthContext, location_id: uuid.UUID | None) -> set | None:
    if location_id:
        ctx.require("report:read", location_id)
        return {location_id}
    return ctx.locations_for("report:read")


def _range(db: Session, ctx: AuthContext, start: date | None, end: date | None) -> tuple[date, date]:
    today = inv.today_for(db, ctx.org_id)
    end = end or today
    start = start or end - timedelta(days=29)
    if start > end:
        raise BusinessRuleViolation("start must be on or before end")
    if (end - start).days > MAX_RANGE_DAYS:
        raise BusinessRuleViolation(f"Date range is limited to {MAX_RANGE_DAYS} days")
    return start, end


@router.get("/dashboard")
def dashboard(
    start: date | None = None,
    end: date | None = None,
    location_id: uuid.UUID | None = None,
    category_id: uuid.UUID | None = None,
    ctx: AuthContext = Depends(require("report:read")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    s, e = _range(db, ctx, start, end)
    data = service.dashboard(db, ctx, _scope(ctx, location_id), s, e, category_id)
    if not ctx.has_anywhere("finance:read"):  # hide margins from users without finance access
        data["kpis"].pop("period_gross_margin", None)
    return data


@router.get("/reports/sales")
def sales_report(
    start: date | None = None,
    end: date | None = None,
    location_id: uuid.UUID | None = None,
    group_by: Literal["day", "month", "medicine", "location"] = "day",
    ctx: AuthContext = Depends(require("report:read")),
    db: Session = Depends(get_db),
):
    s, e = _range(db, ctx, start, end)
    return service.sales_report(db, ctx, _scope(ctx, location_id), s, e, group_by)


@router.get("/reports/inventory")
def inventory_report(
    location_id: uuid.UUID | None = None,
    status: Literal["ok", "low", "out"] | None = None,
    ctx: AuthContext = Depends(require("report:read")),
    db: Session = Depends(get_db),
):
    return inv.stock_summary(db, ctx, _scope(ctx, location_id), None, status)


@router.get("/reports/expiry")
def expiry_report(
    days: int = Query(180, ge=1, le=730),
    location_id: uuid.UUID | None = None,
    ctx: AuthContext = Depends(require("report:read")),
    db: Session = Depends(get_db),
):
    return service.expiry_report(db, ctx, _scope(ctx, location_id), days)


@router.get("/reports/suppliers")
def supplier_report(ctx: AuthContext = Depends(require("report:read")), db: Session = Depends(get_db)):
    org = db.get(Organization, ctx.org_id)
    return [p.model_dump() for p in supplier_performance(db, ctx.org_id, org.timezone)]


@router.get("/reports/export")
def export(
    report: Literal["sales", "inventory", "expiry", "suppliers"],
    fmt: Literal["csv", "xlsx"] = "csv",
    start: date | None = None,
    end: date | None = None,
    location_id: uuid.UUID | None = None,
    group_by: Literal["day", "month", "medicine", "location"] = "day",
    ctx: AuthContext = Depends(require("report:export")),
    db: Session = Depends(get_db),
):
    if report == "sales":
        rows = sales_report(start, end, location_id, group_by, ctx, db)
    elif report == "inventory":
        rows = inventory_report(location_id, None, ctx, db)
    elif report == "expiry":
        rows = expiry_report(180, location_id, ctx, db)
    else:
        rows = supplier_report(ctx, db)
    audit.record(
        db,
        ctx=ctx,
        action="report.exported",
        entity_type="report",
        entity_id=report,
        changes={"format": fmt, "rows": len(rows)},
    )
    db.commit()
    headers = list(rows[0].keys()) if rows else ["no_data"]
    filename = f"nodus-{report}-{date.today().isoformat()}.{fmt}"
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=headers)
        w.writeheader()
        for r in rows:
            w.writerow({k: _cell(v) for k, v in r.items()})
        return Response(
            buf.getvalue().encode("utf-8-sig"),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = report
    ws.append(headers)
    for r in rows:
        ws.append([_cell(r.get(h)) for h in headers])
    out = io.BytesIO()
    wb.save(out)
    return Response(
        out.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _cell(v):  # noqa: ANN001, ANN202
    from decimal import Decimal

    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, uuid.UUID | date):
        return str(v)
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@"):
        return "'" + v  # neutralise spreadsheet formula injection
    return v

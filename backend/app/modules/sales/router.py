from __future__ import annotations

import io
import uuid
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, Header, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require
from app.core.pagination import Page, PageParams, paginate
from app.db.session import get_db
from app.modules.catalog.models import Medicine
from app.modules.inventory.models import MedicineBatch
from app.modules.organization.models import Organization, StockLocation
from app.modules.sales import service
from app.modules.sales.models import Customer, Sale
from app.modules.sales.schemas import (
    CancelRequest,
    CustomerIn,
    CustomerOut,
    SaleCreate,
    SaleOut,
    SaleQuote,
    SalesReturnCreate,
    SalesReturnOut,
)

router = APIRouter(tags=["sales"])


def sale_out(db: Session, sale: Sale) -> SaleOut:
    out = SaleOut.model_validate(sale)
    meds = {
        m.id: m
        for m in db.execute(select(Medicine).where(Medicine.id.in_({i.medicine_id for i in sale.items})))
        .unique()
        .scalars()
    }
    batches = {
        b.id: b
        for b in db.execute(select(MedicineBatch).where(MedicineBatch.id.in_({i.batch_id for i in sale.items})))
        .unique()
        .scalars()
    }
    for item in out.items:
        item.medicine_name = meds[item.medicine_id].brand_name
        item.batch_number = batches[item.batch_id].batch_number
    return out


@router.post("/billing/quote", response_model=SaleQuote)
def quote(data: SaleCreate, ctx: AuthContext = Depends(require("sales:create")), db: Session = Depends(get_db)):
    """Price a cart (FEFO batches, GST, totals) without saving anything."""
    result = service.quote(db, ctx, data)
    db.rollback()
    return result


@router.post("/sales", response_model=SaleOut, status_code=201)
def create_sale(
    data: SaleCreate,
    response: Response,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    ctx: AuthContext = Depends(require("sales:create")),
    db: Session = Depends(get_db),
):
    sale, created = service.create_sale(db, ctx, data, idempotency_key)
    db.commit()
    if not created:
        response.status_code = 200
        response.headers["Idempotent-Replay"] = "true"
    return sale_out(db, sale)


@router.get("/sales", response_model=Page[SaleOut])
def list_sales(
    params: PageParams = Depends(),
    location_id: uuid.UUID | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    status: str | None = None,
    q: str | None = None,
    ctx: AuthContext = Depends(require("sales:read")),
    db: Session = Depends(get_db),
):
    stmt = select(Sale).where(Sale.organization_id == ctx.org_id)
    allowed = ctx.locations_for("sales:read")
    if location_id:
        ctx.require("sales:read", location_id)
        stmt = stmt.where(Sale.location_id == location_id)
    elif allowed is not None:
        stmt = stmt.where(Sale.location_id.in_(allowed))
    if date_from:
        stmt = stmt.where(Sale.sold_at >= datetime.combine(date_from, time.min))
    if date_to:
        stmt = stmt.where(Sale.sold_at < datetime.combine(date_to + timedelta(days=1), time.min))
    if status:
        stmt = stmt.where(Sale.status == status)
    if q:
        stmt = stmt.where(Sale.invoice_number.ilike(f"%{q}%"))
    rows, total = paginate(
        db, stmt.order_by(Sale.sold_at.desc()), params, {"sold_at": Sale.sold_at, "total": Sale.grand_total}
    )
    return Page(items=[sale_out(db, s) for s in rows], total=total, page=params.page, page_size=params.page_size)


@router.get("/sales/{sale_id}", response_model=SaleOut)
def get_sale(sale_id: uuid.UUID, ctx: AuthContext = Depends(require("sales:read")), db: Session = Depends(get_db)):
    return sale_out(db, service.get_sale(db, ctx, sale_id))


@router.post("/sales/{sale_id}/cancel", response_model=SaleOut)
def cancel(
    sale_id: uuid.UUID,
    data: CancelRequest,
    ctx: AuthContext = Depends(require("sales:cancel")),
    db: Session = Depends(get_db),
):
    sale = service.cancel_sale(db, ctx, sale_id, data.reason)
    db.commit()
    return sale_out(db, sale)


@router.post("/sales/returns", response_model=SalesReturnOut, status_code=201)
def create_return(
    data: SalesReturnCreate, ctx: AuthContext = Depends(require("sales:refund")), db: Session = Depends(get_db)
):
    ret = service.create_return(db, ctx, data)
    db.commit()
    return ret


@router.get("/sales/{sale_id}/invoice.pdf")
def invoice_pdf(sale_id: uuid.UUID, ctx: AuthContext = Depends(require("sales:read")), db: Session = Depends(get_db)):
    from reportlab.lib.pagesizes import A5
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    sale = service.get_sale(db, ctx, sale_id)
    out = sale_out(db, sale)
    org = db.get(Organization, ctx.org_id)
    loc = db.get(StockLocation, sale.location_id)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A5)
    w, h = A5
    y = h - 15 * mm
    c.setFont("Helvetica-Bold", 12)
    c.drawString(10 * mm, y, org.name)
    c.setFont("Helvetica", 8)
    y -= 5 * mm
    c.drawString(10 * mm, y, f"{loc.name}  {loc.city or ''} {loc.state or ''}  GSTIN: {loc.gstin or org.gstin or '-'}")
    y -= 4 * mm
    c.drawString(10 * mm, y, f"DL No: {loc.drug_licence_number or '-'}")
    y -= 6 * mm
    c.setFont("Helvetica-Bold", 10)
    c.drawString(10 * mm, y, "TAX INVOICE" + ("  (CANCELLED)" if sale.status == "cancelled" else ""))
    c.setFont("Helvetica", 8)
    c.drawRightString(w - 10 * mm, y, f"{sale.invoice_number}   {sale.sold_at:%d-%m-%Y %H:%M}")
    y -= 7 * mm
    headers = [("Item", 10), ("Batch", 55), ("Exp", 75), ("Qty", 90), ("MRP", 100), ("GST%", 113), ("Amount", 138)]
    for text_, x in headers:
        c.drawString(x * mm, y, text_)
    y -= 4 * mm
    for item in out.items:
        batch = db.get(MedicineBatch, item.batch_id)
        row = [
            (item.medicine_name[:28], 10),
            (item.batch_number[:12], 55),
            (f"{batch.expiry_date:%m/%y}", 75),
            (f"{item.quantity.normalize():f}", 90),
            (f"{item.mrp:.2f}", 100),
            (f"{item.gst_rate.normalize():f}", 113),
            (f"{item.line_total:.2f}", 138),
        ]
        for text_, x in row:
            c.drawString(x * mm, y, str(text_))
        y -= 4 * mm
        if y < 30 * mm:
            c.showPage()
            y = h - 15 * mm
    y -= 3 * mm
    for label, value in [
        ("Taxable value", out.subtotal),
        ("CGST", out.cgst_total),
        ("SGST", out.sgst_total),
        ("IGST", out.igst_total),
        ("Discount", out.discount_total),
        ("Round off", out.round_off),
        ("Total (INR)", out.grand_total),
    ]:
        c.drawString(100 * mm, y, label)
        c.drawRightString(w - 10 * mm, y, f"{value:.2f}")
        y -= 4 * mm
    c.setFont("Helvetica", 6)
    c.drawString(10 * mm, 10 * mm, "Computer-generated invoice. Prices are inclusive of GST.")
    c.save()
    return Response(
        content=buf.getvalue(),
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{sale.invoice_number.replace("/", "-")}.pdf"'},
    )


@router.get("/customers", response_model=list[CustomerOut])
def customers(
    q: str | None = None, ctx: AuthContext = Depends(require("customer:read")), db: Session = Depends(get_db)
):
    stmt = select(Customer).where(Customer.organization_id == ctx.org_id)
    if q:
        stmt = stmt.where(Customer.name.ilike(f"%{q}%") | Customer.phone.ilike(f"%{q}%"))
    return db.execute(stmt.order_by(Customer.name).limit(50)).scalars().all()


@router.post("/customers", response_model=CustomerOut, status_code=201)
def create_customer(
    data: CustomerIn, ctx: AuthContext = Depends(require("customer:manage")), db: Session = Depends(get_db)
):
    c = service.upsert_customer(db, ctx, data)
    db.commit()
    return c

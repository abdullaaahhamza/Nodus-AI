from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require
from app.core.errors import Conflict
from app.core.pagination import Page, PageParams, paginate
from app.db.session import get_db
from app.modules.identity import audit
from app.modules.organization.models import Organization
from app.modules.purchasing import service
from app.modules.purchasing.models import GoodsReceipt, PurchaseOrder, Supplier, SupplierMedicine
from app.modules.purchasing.schemas import (
    GRNCreate,
    GRNOut,
    POCreate,
    PODecision,
    POOut,
    SupplierIn,
    SupplierMedicineIn,
    SupplierMedicineOut,
    SupplierOut,
    SupplierPerformance,
    SupplierUpdate,
)

router = APIRouter(tags=["purchasing"])


def po_out(po: PurchaseOrder) -> POOut:
    out = POOut.model_validate(po)
    out.supplier_name = po.supplier.name
    names = {i.id: i.medicine.brand_name for i in po.items}
    for item in out.items:
        item.medicine_name = names.get(item.id)
    return out


# ------------------------------------------------------------------ suppliers


@router.get("/suppliers", response_model=list[SupplierOut])
def list_suppliers(
    q: str | None = None,
    status: str | None = None,
    ctx: AuthContext = Depends(require("supplier:read")),
    db: Session = Depends(get_db),
):
    stmt = select(Supplier).where(Supplier.organization_id == ctx.org_id)
    if q:
        stmt = stmt.where(Supplier.name.ilike(f"%{q}%") | Supplier.code.ilike(f"%{q}%"))
    if status:
        stmt = stmt.where(Supplier.status == status)
    return db.execute(stmt.order_by(Supplier.name)).scalars().all()


@router.post("/suppliers", response_model=SupplierOut, status_code=201)
def create_supplier(
    data: SupplierIn, ctx: AuthContext = Depends(require("supplier:manage")), db: Session = Depends(get_db)
):
    ctx.require("supplier:manage")
    if db.execute(
        select(Supplier.id).where(Supplier.organization_id == ctx.org_id, Supplier.code == data.code)
    ).first():
        raise Conflict("Supplier code already exists")
    s = Supplier(organization_id=ctx.org_id, **data.model_dump())
    db.add(s)
    db.flush()
    audit.record(
        db,
        ctx=ctx,
        action="supplier.created",
        entity_type="supplier",
        entity_id=s.id,
        changes={"name": s.name, "gstin": s.gstin},
    )
    db.commit()
    return s


@router.get("/suppliers/performance", response_model=list[SupplierPerformance])
def performance_all(ctx: AuthContext = Depends(require("supplier:read")), db: Session = Depends(get_db)):
    org = db.get(Organization, ctx.org_id)
    return service.supplier_performance(db, ctx.org_id, org.timezone)


@router.get("/suppliers/{supplier_id}", response_model=SupplierOut)
def get_supplier(
    supplier_id: uuid.UUID, ctx: AuthContext = Depends(require("supplier:read")), db: Session = Depends(get_db)
):
    return service.get_supplier(db, ctx.org_id, supplier_id)


@router.patch("/suppliers/{supplier_id}", response_model=SupplierOut)
def update_supplier(
    supplier_id: uuid.UUID,
    data: SupplierUpdate,
    ctx: AuthContext = Depends(require("supplier:manage")),
    db: Session = Depends(get_db),
):
    ctx.require("supplier:manage")
    s = service.get_supplier(db, ctx.org_id, supplier_id)
    changes = data.model_dump(exclude_unset=True)
    for k, v in changes.items():
        setattr(s, k, v)
    audit.record(db, ctx=ctx, action="supplier.updated", entity_type="supplier", entity_id=s.id, changes=changes)
    db.commit()
    return s


@router.get("/suppliers/{supplier_id}/performance", response_model=SupplierPerformance)
def performance(
    supplier_id: uuid.UUID, ctx: AuthContext = Depends(require("supplier:read")), db: Session = Depends(get_db)
):
    service.get_supplier(db, ctx.org_id, supplier_id)
    org = db.get(Organization, ctx.org_id)
    return next(p for p in service.supplier_performance(db, ctx.org_id, org.timezone) if p.supplier_id == supplier_id)


@router.get("/suppliers/{supplier_id}/medicines", response_model=list[SupplierMedicineOut])
def supplier_medicines(
    supplier_id: uuid.UUID, ctx: AuthContext = Depends(require("supplier:read")), db: Session = Depends(get_db)
):
    service.get_supplier(db, ctx.org_id, supplier_id)
    return db.execute(select(SupplierMedicine).where(SupplierMedicine.supplier_id == supplier_id)).scalars().all()


@router.put("/suppliers/{supplier_id}/medicines", response_model=SupplierMedicineOut)
def upsert_supplier_medicine(
    supplier_id: uuid.UUID,
    data: SupplierMedicineIn,
    ctx: AuthContext = Depends(require("supplier:manage")),
    db: Session = Depends(get_db),
):
    ctx.require("supplier:manage")
    service.get_supplier(db, ctx.org_id, supplier_id)
    from app.modules.catalog.service import get_medicine

    get_medicine(db, ctx, data.medicine_id)
    sm = service.supplier_price(db, supplier_id, data.medicine_id)
    if sm is None:
        sm = SupplierMedicine(organization_id=ctx.org_id, supplier_id=supplier_id, **data.model_dump())
        db.add(sm)
    else:
        for k, v in data.model_dump().items():
            setattr(sm, k, v)
    db.flush()
    db.commit()
    return sm


# ------------------------------------------------------------------ purchase orders


@router.get("/purchase-orders", response_model=Page[POOut])
def list_pos(
    params: PageParams = Depends(),
    status: str | None = None,
    supplier_id: uuid.UUID | None = None,
    ctx: AuthContext = Depends(require("purchase:read")),
    db: Session = Depends(get_db),
):
    stmt = select(PurchaseOrder).where(PurchaseOrder.organization_id == ctx.org_id)
    allowed = ctx.locations_for("purchase:read")
    if allowed is not None:
        stmt = stmt.where(PurchaseOrder.location_id.in_(allowed))
    if status:
        stmt = stmt.where(PurchaseOrder.status == status)
    if supplier_id:
        stmt = stmt.where(PurchaseOrder.supplier_id == supplier_id)
    rows, total = paginate(db, stmt.order_by(PurchaseOrder.created_at.desc()), params)
    return Page(items=[po_out(p) for p in rows], total=total, page=params.page, page_size=params.page_size)


@router.post("/purchase-orders", response_model=POOut, status_code=201)
def create_po(data: POCreate, ctx: AuthContext = Depends(require("purchase:create")), db: Session = Depends(get_db)):
    po = service.create_po(db, ctx, data)
    db.commit()
    return po_out(po)


@router.get("/purchase-orders/{po_id}", response_model=POOut)
def get_po(po_id: uuid.UUID, ctx: AuthContext = Depends(require("purchase:read")), db: Session = Depends(get_db)):
    return po_out(service.get_po(db, ctx, po_id))


@router.post("/purchase-orders/{po_id}/submit", response_model=POOut)
def submit_po(po_id: uuid.UUID, ctx: AuthContext = Depends(require("purchase:create")), db: Session = Depends(get_db)):
    po = service.submit_po(db, ctx, po_id)
    db.commit()
    return po_out(po)


@router.post("/purchase-orders/{po_id}/approve", response_model=POOut)
def approve_po(
    po_id: uuid.UUID,
    data: PODecision | None = None,
    ctx: AuthContext = Depends(require("purchase:approve")),
    db: Session = Depends(get_db),
):
    po = service.approve_po(db, ctx, po_id, True, data.note if data else None)
    db.commit()
    return po_out(po)


@router.post("/purchase-orders/{po_id}/reject", response_model=POOut)
def reject_po(
    po_id: uuid.UUID,
    data: PODecision | None = None,
    ctx: AuthContext = Depends(require("purchase:approve")),
    db: Session = Depends(get_db),
):
    po = service.approve_po(db, ctx, po_id, False, data.note if data else None)
    db.commit()
    return po_out(po)


@router.post("/purchase-orders/{po_id}/cancel", response_model=POOut)
def cancel_po(po_id: uuid.UUID, ctx: AuthContext = Depends(require("purchase:create")), db: Session = Depends(get_db)):
    po = service.cancel_po(db, ctx, po_id)
    db.commit()
    return po_out(po)


@router.post("/goods-receipts", response_model=GRNOut, status_code=201)
def create_grn(data: GRNCreate, ctx: AuthContext = Depends(require("purchase:receive")), db: Session = Depends(get_db)):
    grn = service.receive_goods(db, ctx, data)
    db.commit()
    return grn


@router.get("/goods-receipts", response_model=Page[GRNOut])
def list_grns(
    params: PageParams = Depends(), ctx: AuthContext = Depends(require("purchase:read")), db: Session = Depends(get_db)
):
    stmt = select(GoodsReceipt).where(GoodsReceipt.organization_id == ctx.org_id)
    allowed = ctx.locations_for("purchase:read")
    if allowed is not None:
        stmt = stmt.where(GoodsReceipt.location_id.in_(allowed))
    rows, total = paginate(db, stmt.order_by(GoodsReceipt.received_at.desc()), params)
    return Page(items=rows, total=total, page=params.page, page_size=params.page_size)

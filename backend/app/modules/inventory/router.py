from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require
from app.core.pagination import Page, PageParams, paginate
from app.db.session import get_db
from app.modules.inventory import service
from app.modules.inventory.models import StockAdjustment, StockMovement
from app.modules.inventory.schemas import (
    AdjustmentDecision,
    AdjustmentOut,
    AdjustmentRequest,
    BatchOut,
    BlockRequest,
    MovementOut,
    RecallRequest,
    ReconciliationOut,
    ReconciliationRequest,
    StockInRequest,
    StockOutRequest,
    StockRow,
    TransferOut,
    TransferRequest,
)

router = APIRouter(tags=["inventory"])


def _scope(ctx: AuthContext, location_id: uuid.UUID | None, permission: str = "inventory:read") -> set | None:
    allowed = ctx.locations_for(permission)
    if location_id is not None:
        ctx.require(permission, location_id)
        return {location_id}
    return allowed


@router.get("/inventory", response_model=list[StockRow])
def stock(
    location_id: uuid.UUID | None = None,
    q: str | None = None,
    status: Literal["ok", "low", "out"] | None = None,
    ctx: AuthContext = Depends(require("inventory:read")),
    db: Session = Depends(get_db),
):
    return service.stock_summary(db, ctx, _scope(ctx, location_id), q, status)


@router.post("/inventory/stock-in", response_model=MovementOut, status_code=201)
def stock_in(
    data: StockInRequest, ctx: AuthContext = Depends(require("inventory:receive")), db: Session = Depends(get_db)
):
    movement = service.receive(db, ctx, data)
    db.commit()
    return movement


@router.post("/inventory/stock-out", response_model=list[MovementOut], status_code=201)
def stock_out(
    data: StockOutRequest, ctx: AuthContext = Depends(require("inventory:issue")), db: Session = Depends(get_db)
):
    movements = service.stock_out(db, ctx, data)
    db.commit()
    return movements


@router.post("/inventory/adjustments", response_model=AdjustmentOut, status_code=201)
def adjust(
    data: AdjustmentRequest, ctx: AuthContext = Depends(require("inventory:adjust")), db: Session = Depends(get_db)
):
    adj = service.request_adjustment(db, ctx, data)
    db.commit()
    return adj


@router.get("/inventory/adjustments", response_model=Page[AdjustmentOut])
def list_adjustments(
    params: PageParams = Depends(),
    status: str | None = None,
    ctx: AuthContext = Depends(require("inventory:read")),
    db: Session = Depends(get_db),
):
    stmt = select(StockAdjustment).where(StockAdjustment.organization_id == ctx.org_id)
    allowed = ctx.locations_for("inventory:read")
    if allowed is not None:
        stmt = stmt.where(StockAdjustment.location_id.in_(allowed))
    if status:
        stmt = stmt.where(StockAdjustment.status == status)
    rows, total = paginate(db, stmt.order_by(StockAdjustment.created_at.desc()), params)
    return Page(items=rows, total=total, page=params.page, page_size=params.page_size)


@router.post("/inventory/adjustments/{adjustment_id}/decision", response_model=AdjustmentOut)
def decide(
    adjustment_id: uuid.UUID,
    data: AdjustmentDecision,
    ctx: AuthContext = Depends(require("inventory:adjust_approve")),
    db: Session = Depends(get_db),
):
    adj = service.decide_adjustment(db, ctx, adjustment_id, data.approve, data.note)
    db.commit()
    return adj


@router.post("/inventory/transfers", response_model=TransferOut, status_code=201)
def transfer(
    data: TransferRequest, ctx: AuthContext = Depends(require("inventory:transfer")), db: Session = Depends(get_db)
):
    tr = service.transfer(db, ctx, data)
    db.commit()
    return tr


@router.post("/inventory/block", response_model=MovementOut, status_code=201)
def block(data: BlockRequest, ctx: AuthContext = Depends(require("inventory:adjust")), db: Session = Depends(get_db)):
    m = service.block_stock(db, ctx, data)
    db.commit()
    return m


@router.post("/inventory/reconciliation", response_model=ReconciliationOut, status_code=201)
def reconcile(
    data: ReconciliationRequest,
    ctx: AuthContext = Depends(require("inventory:reconcile")),
    db: Session = Depends(get_db),
):
    out = service.reconcile(db, ctx, data)
    db.commit()
    return out


@router.get("/inventory/movements", response_model=Page[MovementOut])
def movements(
    params: PageParams = Depends(),
    location_id: uuid.UUID | None = None,
    medicine_id: uuid.UUID | None = None,
    batch_id: uuid.UUID | None = None,
    movement_type: str | None = None,
    ctx: AuthContext = Depends(require("inventory:read")),
    db: Session = Depends(get_db),
):
    stmt = select(StockMovement).where(StockMovement.organization_id == ctx.org_id)
    scope = _scope(ctx, location_id)
    if scope is not None:
        stmt = stmt.where(StockMovement.location_id.in_(scope))
    if medicine_id:
        stmt = stmt.where(StockMovement.medicine_id == medicine_id)
    if batch_id:
        stmt = stmt.where(StockMovement.batch_id == batch_id)
    if movement_type:
        stmt = stmt.where(StockMovement.movement_type == movement_type)
    rows, total = paginate(db, stmt.order_by(StockMovement.created_at.desc()), params)
    return Page(items=rows, total=total, page=params.page, page_size=params.page_size)


# ------------------------------------------------------------------ batches


@router.get("/batches", response_model=list[BatchOut])
def batches(
    location_id: uuid.UUID | None = None,
    medicine_id: uuid.UUID | None = None,
    status: str | None = None,
    include_empty: bool = False,
    ctx: AuthContext = Depends(require("inventory:read")),
    db: Session = Depends(get_db),
):
    return service.batches_query(
        db,
        ctx,
        location_ids=_scope(ctx, location_id),
        medicine_id=medicine_id,
        status=status,
        with_stock_only=not include_empty,
    )


@router.get("/batches/expiring", response_model=list[BatchOut])
def expiring(
    days: int = Query(90, ge=1, le=730),
    location_id: uuid.UUID | None = None,
    ctx: AuthContext = Depends(require("inventory:read")),
    db: Session = Depends(get_db),
):
    return service.batches_query(db, ctx, location_ids=_scope(ctx, location_id), expiring_within=days)


@router.get("/batches/expired", response_model=list[BatchOut])
def expired(
    location_id: uuid.UUID | None = None,
    ctx: AuthContext = Depends(require("inventory:read")),
    db: Session = Depends(get_db),
):
    return service.batches_query(db, ctx, location_ids=_scope(ctx, location_id), expired=True)


@router.get("/batches/recalls", response_model=list[BatchOut])
def recalls(ctx: AuthContext = Depends(require("inventory:read")), db: Session = Depends(get_db)):
    return service.batches_query(db, ctx, location_ids=_scope(ctx, None), status="recalled", with_stock_only=False)


@router.post("/batches/{batch_id}/recall", response_model=BatchOut)
def recall(
    batch_id: uuid.UUID,
    data: RecallRequest,
    ctx: AuthContext = Depends(require("batch:recall")),
    db: Session = Depends(get_db),
):
    service.recall_batch(db, ctx, batch_id, data.reason, data.reference)
    db.commit()
    rows = service.batches_query(db, ctx, location_ids=None, with_stock_only=False)
    return next(r for r in rows if r["id"] == batch_id)

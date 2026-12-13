"""Inventory domain service: the only code allowed to change stock quantities.

Invariants (enforced here and by DB check constraints):
  * every quantity change writes exactly one StockMovement row per location affected;
  * quantity_on_hand never goes negative;
  * expired, recalled or quarantined batches are never allocated for sale;
  * rows are locked FOR UPDATE before they are read-modify-written (PostgreSQL).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.config import get_settings
from app.core.errors import BusinessRuleViolation, Conflict, Forbidden, NotFound
from app.core.india import local_date, money
from app.core.security import utcnow
from app.modules.catalog.models import Medicine
from app.modules.identity import audit
from app.modules.inventory.models import (
    DocumentSequence,
    InventoryItem,
    MedicineBatch,
    StockAdjustment,
    StockMovement,
    StockTransfer,
)
from app.modules.inventory.schemas import (
    AdjustmentRequest,
    BatchIn,
    BlockRequest,
    ReconciliationLineOut,
    ReconciliationOut,
    ReconciliationRequest,
    StockInRequest,
    StockOutRequest,
    TransferRequest,
)
from app.modules.organization.models import Organization, StockLocation

ZERO = Decimal("0")


# ------------------------------------------------------------------ helpers


def next_sequence(db: Session, org_id: uuid.UUID, series: str) -> int:
    row = db.execute(
        select(DocumentSequence)
        .where(DocumentSequence.organization_id == org_id, DocumentSequence.series == series)
        .with_for_update()
    ).scalar_one_or_none()
    if row is None:
        row = DocumentSequence(organization_id=org_id, series=series, last_value=0)
        db.add(row)
        db.flush()
    row.last_value += 1
    db.flush()
    return row.last_value


def today_for(db: Session, org_id: uuid.UUID) -> date:
    org = db.get(Organization, org_id)
    return local_date(utcnow(), org.timezone if org else "Asia/Kolkata")


def get_location(db: Session, ctx: AuthContext, location_id: uuid.UUID, permission: str) -> StockLocation:
    loc = db.get(StockLocation, location_id)
    if loc is None or loc.organization_id != ctx.org_id:
        raise NotFound("Location not found")
    if not ctx.has(permission, location_id):
        raise Forbidden(f"Missing permission '{permission}' at {loc.name}", code="permission_denied")
    if not loc.is_active:
        raise BusinessRuleViolation(f"{loc.name} is inactive")
    return loc


def get_batch(db: Session, org_id: uuid.UUID, batch_id: uuid.UUID) -> MedicineBatch:
    batch = db.get(MedicineBatch, batch_id)
    if batch is None or batch.organization_id != org_id:
        raise NotFound("Batch not found")
    return batch


def is_saleable(batch: MedicineBatch, today: date) -> bool:
    return batch.status == "active" and batch.expiry_date > today


def lock_item(
    db: Session, org_id: uuid.UUID, location_id: uuid.UUID, batch: MedicineBatch, create: bool = False
) -> InventoryItem | None:
    item = db.execute(
        select(InventoryItem)
        .where(InventoryItem.location_id == location_id, InventoryItem.batch_id == batch.id)
        # Lock only inventory_items: PostgreSQL refuses FOR UPDATE on the eager-loaded outer joins.
        .with_for_update(of=InventoryItem)
    ).scalar_one_or_none()
    if item is None and create:
        item = InventoryItem(
            organization_id=org_id,
            location_id=location_id,
            medicine_id=batch.medicine_id,
            batch_id=batch.id,
            quantity_on_hand=ZERO,
            quantity_reserved=ZERO,
            quantity_blocked=ZERO,
        )
        db.add(item)
        db.flush()
    return item


def post_movement(
    db: Session,
    *,
    org_id: uuid.UUID,
    item: InventoryItem,
    batch: MedicineBatch,
    quantity: Decimal,
    movement_type: str,
    user_id: uuid.UUID | None,
    reference_type: str | None = None,
    reference_id: str | None = None,
    reason: str | None = None,
    counterpart_location_id: uuid.UUID | None = None,
    approval_status: str = "not_required",
    affects_on_hand: bool = True,
) -> StockMovement:
    """Apply a signed quantity change to an already-locked item and append the ledger row."""
    if quantity == 0:
        raise BusinessRuleViolation("Quantity must not be zero")
    if affects_on_hand:
        new_balance = item.quantity_on_hand + quantity
        if new_balance < 0 or new_balance < item.quantity_reserved:
            raise BusinessRuleViolation(
                f"Insufficient stock for batch {batch.batch_number}: available "
                f"{item.quantity_on_hand - item.quantity_reserved}, requested {-quantity}",
                code="insufficient_stock",
            )
        item.quantity_on_hand = new_balance
    movement = StockMovement(
        organization_id=org_id,
        location_id=item.location_id,
        counterpart_location_id=counterpart_location_id,
        medicine_id=batch.medicine_id,
        batch_id=batch.id,
        movement_type=movement_type,
        quantity=quantity,
        balance_after=item.quantity_on_hand,
        unit_cost=batch.purchase_price,
        reference_type=reference_type,
        reference_id=reference_id,
        reason=reason,
        approval_status=approval_status,
        created_by=user_id,
    )
    db.add(movement)
    db.flush()
    return movement


# ------------------------------------------------------------------ receiving


def get_or_create_batch(
    db: Session, org_id: uuid.UUID, medicine: Medicine, data: BatchIn, supplier_id: uuid.UUID | None
) -> MedicineBatch:
    batch = db.execute(
        select(MedicineBatch).where(
            MedicineBatch.organization_id == org_id,
            MedicineBatch.medicine_id == medicine.id,
            MedicineBatch.batch_number == data.batch_number,
        )
    ).scalar_one_or_none()
    if batch is not None:
        if batch.expiry_date != data.expiry_date:
            raise Conflict(
                f"Batch {data.batch_number} already exists with expiry {batch.expiry_date}; "
                "the same batch number cannot have two expiry dates",
                code="batch_expiry_mismatch",
            )
        if batch.status == "recalled":
            raise BusinessRuleViolation(
                f"Batch {data.batch_number} is under recall and cannot be received", code="batch_recalled"
            )
        return batch
    batch = MedicineBatch(
        organization_id=org_id,
        medicine_id=medicine.id,
        batch_number=data.batch_number,
        expiry_date=data.expiry_date,
        manufacturing_date=data.manufacturing_date,
        supplier_id=supplier_id,
        purchase_price=money(data.purchase_price),
        mrp=money(data.mrp),
        selling_price=money(data.selling_price),
        gst_rate=data.gst_rate if data.gst_rate is not None else medicine.gst_rate,
    )
    db.add(batch)
    db.flush()
    return batch


def receive(
    db: Session,
    ctx: AuthContext,
    data: StockInRequest,
    *,
    reference_type: str | None = None,
    reference_id: str | None = None,
    permission: str = "inventory:receive",
) -> StockMovement:
    get_location(db, ctx, data.location_id, permission)
    medicine = db.get(Medicine, data.medicine_id)
    if medicine is None or medicine.organization_id != ctx.org_id:
        raise NotFound("Medicine not found")
    today = today_for(db, ctx.org_id)
    if data.batch.expiry_date <= today:
        raise BusinessRuleViolation("Cannot receive stock that is already expired", code="expired_on_receipt")
    batch = get_or_create_batch(db, ctx.org_id, medicine, data.batch, data.supplier_id)
    item = lock_item(db, ctx.org_id, data.location_id, batch, create=True)
    movement = post_movement(
        db,
        org_id=ctx.org_id,
        item=item,
        batch=batch,
        quantity=data.quantity,
        movement_type=data.movement_type,
        user_id=ctx.user_id,
        reference_type=reference_type or ("manual" if data.reference else None),
        reference_id=reference_id or data.reference,
        reason=data.reason,
    )
    if batch.status == "exhausted":
        batch.status = "active"
    return movement


# ------------------------------------------------------------------ allocation (FEFO)


@dataclass
class Allocation:
    item: InventoryItem
    batch: MedicineBatch
    quantity: Decimal


def saleable_items_stmt(org_id: uuid.UUID, location_id: uuid.UUID, medicine_id: uuid.UUID, today: date):
    return (
        select(InventoryItem)
        .join(MedicineBatch, MedicineBatch.id == InventoryItem.batch_id)
        .where(
            InventoryItem.organization_id == org_id,
            InventoryItem.location_id == location_id,
            InventoryItem.medicine_id == medicine_id,
            InventoryItem.quantity_on_hand > InventoryItem.quantity_reserved,
            MedicineBatch.status == "active",
            MedicineBatch.expiry_date > today,
        )
        .order_by(MedicineBatch.expiry_date.asc(), MedicineBatch.received_at.asc())  # FEFO, then FIFO
    )


def allocate_fefo(
    db: Session,
    org_id: uuid.UUID,
    location_id: uuid.UUID,
    medicine_id: uuid.UUID,
    quantity: Decimal,
    today: date,
    batch_id: uuid.UUID | None = None,
) -> list[Allocation]:
    stmt = saleable_items_stmt(org_id, location_id, medicine_id, today)
    if batch_id is not None:
        stmt = stmt.where(InventoryItem.batch_id == batch_id)
    items = db.execute(stmt.with_for_update(of=InventoryItem)).scalars().all()
    remaining, out = quantity, []
    for item in items:
        if remaining <= 0:
            break
        available = item.quantity_on_hand - item.quantity_reserved
        take = min(available, remaining)
        out.append(Allocation(item=item, batch=item.batch, quantity=take))
        remaining -= take
    if remaining > 0:
        if batch_id is not None:
            batch = db.get(MedicineBatch, batch_id)
            if batch is not None and not is_saleable(batch, today):
                raise BusinessRuleViolation(
                    f"Batch {batch.batch_number} cannot be sold (status {batch.status}, expiry {batch.expiry_date})",
                    code="batch_not_saleable",
                )
        med = db.get(Medicine, medicine_id)
        raise BusinessRuleViolation(
            f"Insufficient saleable stock for {med.brand_name if med else medicine_id}: "
            f"requested {quantity}, available {quantity - remaining}",
            code="insufficient_stock",
            extra={"medicine_id": str(medicine_id), "available": str(quantity - remaining)},
        )
    return out


def stock_out(db: Session, ctx: AuthContext, data: StockOutRequest) -> list[StockMovement]:
    get_location(db, ctx, data.location_id, "inventory:issue")
    today = today_for(db, ctx.org_id)
    allocations = allocate_fefo(db, ctx.org_id, data.location_id, data.medicine_id, data.quantity, today, data.batch_id)
    ref = f"ISS-{next_sequence(db, ctx.org_id, 'ISSUE'):06d}"
    movements = [
        post_movement(
            db,
            org_id=ctx.org_id,
            item=a.item,
            batch=a.batch,
            quantity=-a.quantity,
            movement_type="issue",
            user_id=ctx.user_id,
            reference_type="issue",
            reference_id=ref,
            reason=data.reason,
        )
        for a in allocations
    ]
    audit.record(
        db,
        ctx=ctx,
        action="inventory.stock_out",
        entity_type="stock_movement",
        entity_id=ref,
        changes={"medicine_id": data.medicine_id, "quantity": data.quantity, "reason": data.reason},
    )
    return movements


# ------------------------------------------------------------------ adjustments


def request_adjustment(db: Session, ctx: AuthContext, data: AdjustmentRequest) -> StockAdjustment:
    get_location(db, ctx, data.location_id, "inventory:adjust")
    batch = get_batch(db, ctx.org_id, data.batch_id)
    value = money(abs(data.quantity_delta) * batch.purchase_price)
    org = db.get(Organization, ctx.org_id)
    threshold = Decimal(
        str(
            (org.settings or {}).get(
                "adjustment_approval_threshold_inr", get_settings().adjustment_approval_threshold_inr
            )
        )
    )
    adj = StockAdjustment(
        organization_id=ctx.org_id,
        location_id=data.location_id,
        batch_id=batch.id,
        quantity_delta=data.quantity_delta,
        value_impact=value,
        reason_code=data.reason_code,
        note=data.note,
        requested_by=ctx.user_id,
        status="pending",
    )
    db.add(adj)
    db.flush()
    audit.record(
        db,
        ctx=ctx,
        action="inventory.adjustment_requested",
        entity_type="stock_adjustment",
        entity_id=adj.id,
        changes={"batch": batch.batch_number, "delta": data.quantity_delta, "value": value, "reason": data.reason_code},
    )
    # Self-approval is allowed only below the threshold; above it a *different* approver is required.
    if value <= threshold:
        _apply_adjustment(db, ctx, adj, batch, "not_required")
    return adj


def _apply_adjustment(
    db: Session, ctx: AuthContext, adj: StockAdjustment, batch: MedicineBatch, approval_status: str
) -> None:
    item = lock_item(db, ctx.org_id, adj.location_id, batch, create=adj.quantity_delta > 0)
    if item is None:
        raise BusinessRuleViolation("No stock of this batch at the location")
    post_movement(
        db,
        org_id=ctx.org_id,
        item=item,
        batch=batch,
        quantity=adj.quantity_delta,
        movement_type="adjustment_in" if adj.quantity_delta > 0 else "adjustment_out",
        user_id=adj.requested_by,
        reference_type="stock_adjustment",
        reference_id=str(adj.id),
        reason=f"{adj.reason_code}: {adj.note or ''}".strip(),
        approval_status=approval_status,
    )
    adj.status = "applied"


def decide_adjustment(
    db: Session, ctx: AuthContext, adjustment_id: uuid.UUID, approve: bool, note: str | None
) -> StockAdjustment:
    adj = db.get(StockAdjustment, adjustment_id)
    if adj is None or adj.organization_id != ctx.org_id:
        raise NotFound("Adjustment not found")
    ctx.require("inventory:adjust_approve", adj.location_id)
    if adj.status != "pending":
        raise BusinessRuleViolation(f"Adjustment is already {adj.status}")
    if adj.requested_by == ctx.user_id:
        raise Forbidden("You cannot approve your own adjustment (segregation of duties)")
    adj.decided_by, adj.decided_at = ctx.user_id, utcnow()
    if approve:
        _apply_adjustment(db, ctx, adj, get_batch(db, ctx.org_id, adj.batch_id), "approved")
    else:
        adj.status = "rejected"
    audit.record(
        db,
        ctx=ctx,
        action="inventory.adjustment_" + ("approved" if approve else "rejected"),
        entity_type="stock_adjustment",
        entity_id=adj.id,
        note=note,
    )
    return adj


# ------------------------------------------------------------------ transfers, blocking, reconciliation


def transfer(db: Session, ctx: AuthContext, data: TransferRequest) -> StockTransfer:
    if data.from_location_id == data.to_location_id:
        raise BusinessRuleViolation("Source and destination must differ")
    get_location(db, ctx, data.from_location_id, "inventory:transfer")
    get_location(db, ctx, data.to_location_id, "inventory:read")
    number = f"TRF-{next_sequence(db, ctx.org_id, 'TRANSFER'):06d}"
    tr = StockTransfer(
        organization_id=ctx.org_id,
        transfer_number=number,
        from_location_id=data.from_location_id,
        to_location_id=data.to_location_id,
        note=data.note,
        created_by=ctx.user_id,
    )
    db.add(tr)
    db.flush()
    for line in data.lines:
        batch = get_batch(db, ctx.org_id, line.batch_id)
        if batch.status == "recalled":
            raise BusinessRuleViolation(f"Batch {batch.batch_number} is recalled; return it, do not transfer it")
        src = lock_item(db, ctx.org_id, data.from_location_id, batch)
        if src is None:
            raise BusinessRuleViolation(f"No stock of batch {batch.batch_number} at source")
        dst = lock_item(db, ctx.org_id, data.to_location_id, batch, create=True)
        post_movement(
            db,
            org_id=ctx.org_id,
            item=src,
            batch=batch,
            quantity=-line.quantity,
            movement_type="transfer_out",
            user_id=ctx.user_id,
            reference_type="stock_transfer",
            reference_id=number,
            counterpart_location_id=data.to_location_id,
        )
        post_movement(
            db,
            org_id=ctx.org_id,
            item=dst,
            batch=batch,
            quantity=line.quantity,
            movement_type="transfer_in",
            user_id=ctx.user_id,
            reference_type="stock_transfer",
            reference_id=number,
            counterpart_location_id=data.from_location_id,
        )
    audit.record(
        db,
        ctx=ctx,
        action="inventory.transfer",
        entity_type="stock_transfer",
        entity_id=tr.id,
        changes={"number": number, "lines": [ln.model_dump() for ln in data.lines]},
    )
    return tr


def block_stock(db: Session, ctx: AuthContext, data: BlockRequest) -> StockMovement:
    get_location(db, ctx, data.location_id, "inventory:adjust")
    batch = get_batch(db, ctx.org_id, data.batch_id)
    item = lock_item(db, ctx.org_id, data.location_id, batch)
    if item is None:
        raise BusinessRuleViolation("No stock of this batch at the location")
    if data.action == "release":
        if data.quantity > item.quantity_blocked:
            raise BusinessRuleViolation(f"Only {item.quantity_blocked} units are blocked")
        item.quantity_blocked -= data.quantity
        delta = data.quantity
    else:
        delta = -data.quantity
        item.quantity_blocked += data.quantity
    movement = post_movement(
        db,
        org_id=ctx.org_id,
        item=item,
        batch=batch,
        quantity=delta,
        movement_type=data.action,
        user_id=ctx.user_id,
        reason=data.reason,
        reference_type="block",
    )
    audit.record(
        db,
        ctx=ctx,
        action=f"inventory.{data.action}",
        entity_type="medicine_batch",
        entity_id=batch.id,
        changes={"quantity": data.quantity, "reason": data.reason},
    )
    return movement


def reconcile(db: Session, ctx: AuthContext, data: ReconciliationRequest) -> ReconciliationOut:
    get_location(db, ctx, data.location_id, "inventory:reconcile")
    ref = f"REC-{next_sequence(db, ctx.org_id, 'RECON'):06d}"
    lines, total = [], ZERO
    for line in data.lines:
        batch = get_batch(db, ctx.org_id, line.batch_id)
        item = lock_item(db, ctx.org_id, data.location_id, batch, create=True)
        system_qty = item.quantity_on_hand
        diff = line.counted_quantity - system_qty
        if diff != 0:
            post_movement(
                db,
                org_id=ctx.org_id,
                item=item,
                batch=batch,
                quantity=diff,
                movement_type="reconciliation",
                user_id=ctx.user_id,
                reference_type="reconciliation",
                reference_id=ref,
                reason=data.note,
            )
        value = money(diff * batch.purchase_price)
        total += value
        lines.append(
            ReconciliationLineOut(
                batch_id=batch.id,
                system_quantity=system_qty,
                counted_quantity=line.counted_quantity,
                difference=diff,
                value_difference=value,
            )
        )
    audit.record(
        db,
        ctx=ctx,
        action="inventory.reconciled",
        entity_type="reconciliation",
        entity_id=ref,
        changes={"location_id": data.location_id, "lines": len(lines), "value_difference": total},
    )
    return ReconciliationOut(reference=ref, lines=lines, total_value_difference=total)


def recall_batch(
    db: Session, ctx: AuthContext, batch_id: uuid.UUID, reason: str, reference: str | None
) -> MedicineBatch:
    ctx.require("batch:recall")
    batch = get_batch(db, ctx.org_id, batch_id)
    if batch.status == "recalled":
        raise BusinessRuleViolation("Batch is already recalled")
    old = batch.status
    batch.status, batch.status_reason = "recalled", f"{reason} (ref: {reference})" if reference else reason
    audit.record(
        db,
        ctx=ctx,
        action="batch.recalled",
        entity_type="medicine_batch",
        entity_id=batch.id,
        changes={"from": old, "reason": reason, "reference": reference},
    )
    from app.modules.notifications.service import notify

    notify(
        db,
        ctx.org_id,
        event_type="batch_recall",
        severity="critical",
        title=f"Recall: {batch.medicine.brand_name} batch {batch.batch_number}",
        body=f"Batch blocked from sale. Reason: {reason}",
        permission_audience="inventory:read",
        dedupe_key=f"recall:{batch.id}",
        link=f"/batches/{batch.id}",
    )
    return batch


def mark_expired_batches(db: Session, org_id: uuid.UUID) -> int:
    """Daily job: flag active batches whose expiry has passed (sale is already blocked by date check)."""
    today = today_for(db, org_id)
    rows = (
        db.execute(
            select(MedicineBatch).where(
                MedicineBatch.organization_id == org_id,
                MedicineBatch.status == "active",
                MedicineBatch.expiry_date <= today,
            )
        )
        .scalars()
        .all()
    )
    for b in rows:
        b.status, b.status_reason = "expired", f"Expired on {b.expiry_date}"
    return len(rows)


# ------------------------------------------------------------------ queries


def stock_summary(
    db: Session,
    ctx: AuthContext,
    location_ids: set[uuid.UUID] | None,
    q: str | None = None,
    status_filter: str | None = None,
) -> list[dict]:
    """Per (location, medicine) totals. Saleability depends on batch status and expiry, so rows are
    aggregated in Python from one indexed query rather than with dialect-specific SQL."""
    today = today_for(db, ctx.org_id)
    stmt = (
        select(
            InventoryItem.location_id,
            Medicine.id,
            Medicine.sku,
            Medicine.brand_name,
            Medicine.generic_name,
            Medicine.reorder_level,
            MedicineBatch.status,
            MedicineBatch.expiry_date,
            MedicineBatch.purchase_price,
            InventoryItem.quantity_on_hand,
            InventoryItem.quantity_reserved,
            InventoryItem.quantity_blocked,
        )
        .join(Medicine, Medicine.id == InventoryItem.medicine_id)
        .join(MedicineBatch, MedicineBatch.id == InventoryItem.batch_id)
        .where(InventoryItem.organization_id == ctx.org_id)
    )
    if location_ids is not None:
        stmt = stmt.where(InventoryItem.location_id.in_(location_ids))
    if q:
        stmt = stmt.where(
            Medicine.brand_name.ilike(f"%{q}%") | Medicine.generic_name.ilike(f"%{q}%") | Medicine.sku.ilike(f"%{q}%")
        )
    agg: dict[tuple, dict] = {}
    for row in db.execute(stmt):
        key = (row.location_id, row.id)
        a = agg.setdefault(
            key,
            {
                "location_id": row.location_id,
                "medicine_id": row.id,
                "sku": row.sku,
                "medicine_name": row.brand_name,
                "generic_name": row.generic_name,
                "on_hand": ZERO,
                "saleable": ZERO,
                "blocked": ZERO,
                "reserved": ZERO,
                "stock_value": ZERO,
                "reorder_level": row.reorder_level,
                "nearest_expiry": None,
                "batches": 0,
            },
        )
        a["on_hand"] += row.quantity_on_hand
        a["blocked"] += row.quantity_blocked
        a["reserved"] += row.quantity_reserved
        a["stock_value"] += money(row.quantity_on_hand * row.purchase_price)
        if row.quantity_on_hand > 0:
            a["batches"] += 1
        if row.status == "active" and row.expiry_date > today:
            a["saleable"] += row.quantity_on_hand - row.quantity_reserved
            if row.quantity_on_hand > 0 and (a["nearest_expiry"] is None or row.expiry_date < a["nearest_expiry"]):
                a["nearest_expiry"] = row.expiry_date
    out = []
    for a in agg.values():
        a["status"] = "out" if a["saleable"] <= 0 else ("low" if a["saleable"] <= a["reorder_level"] else "ok")
        if status_filter and a["status"] != status_filter:
            continue
        out.append(a)
    out.sort(key=lambda r: (r["status"] != "out", r["status"] != "low", r["medicine_name"]))
    return out


def batches_query(
    db: Session,
    ctx: AuthContext,
    *,
    location_ids: set[uuid.UUID] | None,
    medicine_id: uuid.UUID | None = None,
    expiring_within: int | None = None,
    expired: bool | None = None,
    status: str | None = None,
    with_stock_only: bool = True,
) -> list[dict]:
    today = today_for(db, ctx.org_id)
    # Aggregate in a subquery: MedicineBatch eager-joins medicine/category/manufacturer, which PostgreSQL
    # would reject inside a GROUP BY on the batch id alone.
    totals = select(
        InventoryItem.batch_id,
        func.sum(InventoryItem.quantity_on_hand).label("qty"),
        func.sum(InventoryItem.quantity_blocked).label("blocked"),
    ).where(InventoryItem.organization_id == ctx.org_id)
    if location_ids is not None:
        totals = totals.where(InventoryItem.location_id.in_(location_ids))
    totals = totals.group_by(InventoryItem.batch_id).subquery()
    qty = func.coalesce(totals.c.qty, 0)
    blocked = func.coalesce(totals.c.blocked, 0)
    stmt = (
        select(MedicineBatch, qty.label("qty"), blocked.label("blocked"))
        .outerjoin(totals, totals.c.batch_id == MedicineBatch.id)
        .where(MedicineBatch.organization_id == ctx.org_id)
    )
    if medicine_id:
        stmt = stmt.where(MedicineBatch.medicine_id == medicine_id)
    if status:
        stmt = stmt.where(MedicineBatch.status == status)
    if expired is True:
        stmt = stmt.where(MedicineBatch.expiry_date <= today)
    if expiring_within is not None:
        from datetime import timedelta

        stmt = stmt.where(
            MedicineBatch.expiry_date > today, MedicineBatch.expiry_date <= today + timedelta(days=expiring_within)
        )
    if with_stock_only:
        stmt = stmt.where(qty + blocked > 0)
    out = []
    for batch, q, b in db.execute(stmt.order_by(MedicineBatch.expiry_date.asc())).unique():
        out.append(
            {
                "id": batch.id,
                "medicine_id": batch.medicine_id,
                "medicine_name": batch.medicine.brand_name,
                "batch_number": batch.batch_number,
                "expiry_date": batch.expiry_date,
                "manufacturing_date": batch.manufacturing_date,
                "purchase_price": batch.purchase_price,
                "mrp": batch.mrp,
                "selling_price": batch.selling_price,
                "gst_rate": batch.gst_rate,
                "status": batch.status,
                "status_reason": batch.status_reason,
                "supplier_id": batch.supplier_id,
                "days_to_expiry": (batch.expiry_date - today).days,
                "quantity_on_hand": Decimal(q),
                "quantity_blocked": Decimal(b),
                "saleable": is_saleable(batch, today),
            }
        )
    return out

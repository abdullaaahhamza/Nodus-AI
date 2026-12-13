"""Suppliers, purchase orders (draft -> submitted -> approved -> received) and goods receipts."""

from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.errors import BusinessRuleViolation, Conflict, NotFound
from app.core.india import local_date, money
from app.core.security import aware, utcnow
from app.modules.catalog.models import Medicine
from app.modules.identity import audit
from app.modules.inventory import service as inv
from app.modules.inventory.schemas import StockInRequest
from app.modules.purchasing.models import (
    GoodsReceipt,
    GoodsReceiptItem,
    PurchaseOrder,
    PurchaseOrderItem,
    Supplier,
    SupplierMedicine,
)
from app.modules.purchasing.schemas import GRNCreate, POCreate, SupplierPerformance

ZERO = Decimal("0")


def get_supplier(db: Session, org_id: uuid.UUID, supplier_id: uuid.UUID) -> Supplier:
    s = db.get(Supplier, supplier_id)
    if s is None or s.organization_id != org_id:
        raise NotFound("Supplier not found")
    return s


def get_po(db: Session, ctx: AuthContext, po_id: uuid.UUID) -> PurchaseOrder:
    po = db.get(PurchaseOrder, po_id)
    if po is None or po.organization_id != ctx.org_id:
        raise NotFound("Purchase order not found")
    return po


def supplier_price(db: Session, supplier_id: uuid.UUID, medicine_id: uuid.UUID) -> SupplierMedicine | None:
    return db.execute(
        select(SupplierMedicine).where(
            SupplierMedicine.supplier_id == supplier_id, SupplierMedicine.medicine_id == medicine_id
        )
    ).scalar_one_or_none()


def last_purchase_price(db: Session, org_id: uuid.UUID, medicine_id: uuid.UUID) -> Decimal | None:
    row = db.execute(
        select(GoodsReceiptItem.unit_price)
        .join(GoodsReceipt)
        .where(GoodsReceipt.organization_id == org_id, GoodsReceiptItem.medicine_id == medicine_id)
        .order_by(GoodsReceipt.received_at.desc())
        .limit(1)
    ).first()
    return row[0] if row else None


def create_po(
    db: Session,
    ctx: AuthContext | None,
    data: POCreate,
    *,
    org_id: uuid.UUID | None = None,
    source: str = "manual",
    created_by: uuid.UUID | None = None,
) -> PurchaseOrder:
    """Creates a DRAFT. Used by humans (ctx given) and by the procurement agent (ctx None, source='agent')."""
    org_id = ctx.org_id if ctx else org_id
    assert org_id is not None
    if ctx:
        inv.get_location(db, ctx, data.location_id, "purchase:create")
    supplier = get_supplier(db, org_id, data.supplier_id)
    if supplier.status != "active":
        raise BusinessRuleViolation(f"Supplier {supplier.name} is {supplier.status}")
    number = f"PO-{inv.next_sequence(db, org_id, 'PO'):06d}"
    po = PurchaseOrder(
        organization_id=org_id,
        po_number=number,
        supplier_id=supplier.id,
        location_id=data.location_id,
        status="draft",
        source=source,
        expected_delivery_date=data.expected_delivery_date,
        notes=data.notes,
        created_by=ctx.user_id if ctx else created_by,
    )
    db.add(po)
    db.flush()
    subtotal = tax_total = ZERO
    for line in data.lines:
        med = db.get(Medicine, line.medicine_id)
        if med is None or med.organization_id != org_id:
            raise NotFound("Medicine not found")
        price = line.unit_price
        if price is None:
            sp = supplier_price(db, supplier.id, med.id)
            price = sp.unit_price if sp else last_purchase_price(db, org_id, med.id)
        if price is None:
            raise BusinessRuleViolation(f"No price for {med.brand_name}; enter a unit price", code="price_required")
        line_net = money(price * line.quantity)
        tax = money(line_net * med.gst_rate / 100)
        po.items.append(
            PurchaseOrderItem(
                medicine_id=med.id,
                quantity=line.quantity,
                unit_price=money(price),
                gst_rate=med.gst_rate,
                line_total=line_net + tax,
            )
        )
        subtotal += line_net
        tax_total += tax
    po.subtotal, po.tax_total, po.grand_total = subtotal, tax_total, subtotal + tax_total
    if supplier.minimum_order_value and po.subtotal < supplier.minimum_order_value:
        po.notes = ((po.notes or "") + f"\nBelow supplier minimum order value ₹{supplier.minimum_order_value}.").strip()
    audit.record(
        db,
        ctx=ctx,
        org_id=org_id,
        actor_type="user" if ctx else "agent",
        action="purchase_order.drafted",
        entity_type="purchase_order",
        entity_id=po.id,
        changes={"number": number, "total": po.grand_total, "source": source},
    )
    db.flush()
    return po


def submit_po(db: Session, ctx: AuthContext, po_id: uuid.UUID) -> PurchaseOrder:
    po = get_po(db, ctx, po_id)
    ctx.require("purchase:create", po.location_id)
    if po.status != "draft":
        raise BusinessRuleViolation(f"Only drafts can be submitted (status: {po.status})")
    po.status, po.submitted_at = "submitted", utcnow()
    audit.record(db, ctx=ctx, action="purchase_order.submitted", entity_type="purchase_order", entity_id=po.id)
    return po


def approve_po(
    db: Session, ctx: AuthContext, po_id: uuid.UUID, approve: bool = True, note: str | None = None
) -> PurchaseOrder:
    po = get_po(db, ctx, po_id)
    ctx.require("purchase:approve", po.location_id)
    if po.status not in ("draft", "submitted"):
        raise BusinessRuleViolation(f"Cannot decide a purchase order in status {po.status}")
    po.status = "approved" if approve else "rejected"
    po.approved_by, po.approved_at = ctx.user_id, utcnow()
    if not po.expected_delivery_date and approve:
        from datetime import timedelta

        po.expected_delivery_date = inv.today_for(db, ctx.org_id) + timedelta(days=po.supplier.lead_time_days)
    audit.record(
        db,
        ctx=ctx,
        action=f"purchase_order.{po.status}",
        entity_type="purchase_order",
        entity_id=po.id,
        changes={"total": po.grand_total, "source": po.source},
        note=note,
    )
    # Close any pending human-approval record tied to this PO (agent drafts).
    from app.modules.agents.service import resolve_approvals_for

    resolve_approvals_for(db, ctx, "purchase_order", str(po.id), approve, note)
    return po


def cancel_po(db: Session, ctx: AuthContext, po_id: uuid.UUID) -> PurchaseOrder:
    po = get_po(db, ctx, po_id)
    ctx.require("purchase:create", po.location_id)
    if po.status in ("received", "partially_received", "cancelled"):
        raise BusinessRuleViolation(f"Cannot cancel a purchase order in status {po.status}")
    po.status = "cancelled"
    audit.record(db, ctx=ctx, action="purchase_order.cancelled", entity_type="purchase_order", entity_id=po.id)
    return po


def receive_goods(db: Session, ctx: AuthContext, data: GRNCreate) -> GoodsReceipt:
    inv.get_location(db, ctx, data.location_id, "purchase:receive")
    supplier = get_supplier(db, ctx.org_id, data.supplier_id)
    po = None
    if data.purchase_order_id:
        po = get_po(db, ctx, data.purchase_order_id)
        if po.status not in ("approved", "partially_received"):
            raise BusinessRuleViolation(
                "Goods can only be received against an approved purchase order", code="po_not_approved"
            )
        if po.supplier_id != supplier.id or po.location_id != data.location_id:
            raise BusinessRuleViolation("Supplier/location do not match the purchase order")
    if data.supplier_invoice_number:
        dup = db.execute(
            select(GoodsReceipt.grn_number).where(
                GoodsReceipt.organization_id == ctx.org_id,
                GoodsReceipt.supplier_id == supplier.id,
                GoodsReceipt.supplier_invoice_number == data.supplier_invoice_number,
            )
        ).first()
        if dup:
            raise Conflict(
                f"Supplier invoice {data.supplier_invoice_number} was already booked in {dup[0]}",
                code="duplicate_supplier_invoice",
            )
    number = f"GRN-{inv.next_sequence(db, ctx.org_id, 'GRN'):06d}"
    grn = GoodsReceipt(
        organization_id=ctx.org_id,
        grn_number=number,
        purchase_order_id=po.id if po else None,
        supplier_id=supplier.id,
        location_id=data.location_id,
        supplier_invoice_number=data.supplier_invoice_number,
        supplier_invoice_date=data.supplier_invoice_date,
        received_at=utcnow(),
        received_by=ctx.user_id,
    )
    db.add(grn)
    db.flush()
    po_items = {i.id: i for i in po.items} if po else {}
    total = ZERO
    for line in data.lines:
        po_item = None
        if po:
            po_item = (
                po_items.get(line.purchase_order_item_id)
                if line.purchase_order_item_id
                else next((i for i in po.items if i.medicine_id == line.medicine_id), None)
            )
            if po_item is None or po_item.medicine_id != line.medicine_id:
                raise BusinessRuleViolation("Line does not match an item on the purchase order")
            if po_item.quantity_received + line.quantity > po_item.quantity * Decimal("1.10"):
                raise BusinessRuleViolation(
                    f"Receiving more than 110% of the ordered quantity for {po_item.medicine.brand_name}",
                    code="over_receipt",
                )
            po_item.quantity_received += line.quantity
        received_qty = line.quantity + line.free_quantity
        movement = inv.receive(
            db,
            ctx,
            StockInRequest(
                location_id=data.location_id,
                medicine_id=line.medicine_id,
                batch=line.batch,
                quantity=received_qty,
                supplier_id=supplier.id,
                movement_type="purchase_receipt",
            ),
            reference_type="goods_receipt",
            reference_id=number,
            permission="purchase:receive",
        )
        grn.items.append(
            GoodsReceiptItem(
                purchase_order_item_id=po_item.id if po_item else None,
                medicine_id=line.medicine_id,
                batch_id=movement.batch_id,
                quantity=line.quantity,
                free_quantity=line.free_quantity,
                unit_price=money(line.batch.purchase_price),
            )
        )
        total += money(line.batch.purchase_price * line.quantity)
    grn.total_value = total
    if po:
        po.status = "received" if all(i.quantity_received >= i.quantity for i in po.items) else "partially_received"
    audit.record(
        db,
        ctx=ctx,
        action="goods_receipt.created",
        entity_type="goods_receipt",
        entity_id=grn.id,
        changes={"number": number, "po": po.po_number if po else None, "value": total},
    )
    return grn


def supplier_performance(db: Session, org_id: uuid.UUID, tz: str = "Asia/Kolkata") -> list[SupplierPerformance]:
    """Computed from actual POs and GRNs. Score = 0.5*on-time + 0.3*fill + 0.2*lead-time factor; reported as
    None until a supplier has at least 3 receipts against POs (too little evidence)."""
    suppliers = db.execute(select(Supplier).where(Supplier.organization_id == org_id)).scalars().all()
    out = []
    for s in suppliers:
        pos = (
            db.execute(
                select(PurchaseOrder).where(
                    PurchaseOrder.supplier_id == s.id,
                    PurchaseOrder.status.in_(("approved", "partially_received", "received")),
                )
            )
            .scalars()
            .all()
        )
        grns = db.execute(select(GoodsReceipt).where(GoodsReceipt.supplier_id == s.id)).scalars().all()
        value = db.execute(
            select(func.coalesce(func.sum(GoodsReceipt.total_value), 0)).where(GoodsReceipt.supplier_id == s.id)
        ).scalar_one()
        first_grn: dict[uuid.UUID, object] = {}
        for g in sorted(grns, key=lambda g: g.received_at):
            if g.purchase_order_id and g.purchase_order_id not in first_grn:
                first_grn[g.purchase_order_id] = g
        on_time = late = 0
        lead_times = []
        ordered = received = ZERO
        for po in pos:
            ordered += sum((i.quantity for i in po.items), ZERO)
            received += sum((min(i.quantity_received, i.quantity) for i in po.items), ZERO)
            g = first_grn.get(po.id)
            if g is None or po.approved_at is None:
                continue
            received_day = local_date(aware(g.received_at), tz)
            approved_day = local_date(aware(po.approved_at), tz)
            lead_times.append((received_day - approved_day).days)
            if po.expected_delivery_date and received_day <= po.expected_delivery_date:
                on_time += 1
            else:
                late += 1
        n = on_time + late
        on_time_rate = on_time / n if n else None
        fill = float(received / ordered) if ordered else None
        avg_lead = sum(lead_times) / len(lead_times) if lead_times else None
        score = None
        basis = "insufficient history (needs >= 3 PO receipts)"
        if n >= 3 and fill is not None and avg_lead is not None:
            lead_factor = max(0.0, 1 - max(0.0, avg_lead - s.lead_time_days) / max(1, s.lead_time_days * 2))
            score = round(100 * (0.5 * on_time_rate + 0.3 * fill + 0.2 * lead_factor), 1)
            basis = f"{n} PO receipts"
        out.append(
            SupplierPerformance(
                supplier_id=s.id,
                supplier_name=s.name,
                orders=len(pos),
                receipts=len(grns),
                on_time_rate=round(on_time_rate, 3) if on_time_rate is not None else None,
                avg_lead_time_days=round(avg_lead, 1) if avg_lead is not None else None,
                fill_rate=round(fill, 3) if fill is not None else None,
                late_deliveries=late,
                purchase_value=money(value),
                reliability_score=score,
                score_basis=basis,
            )
        )
    return out

"""POS checkout, returns and cancellation. One database transaction per operation."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.errors import BusinessRuleViolation, Conflict, Forbidden, NotFound
from app.core.india import financial_year, money
from app.core.security import utcnow
from app.modules.catalog.models import Medicine
from app.modules.identity import audit
from app.modules.inventory import service as inv
from app.modules.inventory.models import IdempotencyKey, MedicineBatch
from app.modules.organization.models import Organization, StockLocation
from app.modules.sales.models import Customer, Payment, Sale, SaleItem, SalesReturn, SalesReturnItem
from app.modules.sales.schemas import (
    CustomerIn,
    SaleCreate,
    SaleQuote,
    SaleQuoteLine,
    SalesReturnCreate,
)
from app.modules.sales.tax import line_tax, round_off

ZERO = Decimal("0.00")
STRICT_PRESCRIPTION_SCHEDULES = {"H1", "X"}  # require doctor name + prescription reference


@dataclass
class _Priced:
    allocation: inv.Allocation
    medicine: Medicine
    discount_percent: Decimal
    tax: object


def _branch(db: Session, ctx: AuthContext, location_id: uuid.UUID, permission: str) -> StockLocation:
    loc = inv.get_location(db, ctx, location_id, permission)
    if loc.kind != "branch":
        raise BusinessRuleViolation("Sales can only be made from a branch, not a warehouse")
    return loc


def _max_discount(db: Session, org_id: uuid.UUID) -> Decimal:
    org = db.get(Organization, org_id)
    return Decimal(str((org.settings or {}).get("max_discount_percent", 20)))


def _price_cart(db: Session, ctx: AuthContext, data: SaleCreate, inter_state: bool) -> list[_Priced]:
    today = inv.today_for(db, ctx.org_id)
    max_disc = _max_discount(db, ctx.org_id)
    priced: list[_Priced] = []
    for line in data.lines:
        medicine = db.get(Medicine, line.medicine_id)
        if medicine is None or medicine.organization_id != ctx.org_id:
            raise NotFound("Medicine not found")
        if not medicine.is_active:
            raise BusinessRuleViolation(f"{medicine.brand_name} is inactive")
        if line.discount_percent > max_disc:
            raise BusinessRuleViolation(f"Maximum discount is {max_disc}%", code="discount_limit")
        for alloc in inv.allocate_fefo(
            db, ctx.org_id, data.location_id, medicine.id, line.quantity, today, line.batch_id
        ):
            tax = line_tax(
                alloc.batch.selling_price, alloc.quantity, alloc.batch.gst_rate, line.discount_percent, inter_state
            )
            priced.append(_Priced(alloc, medicine, line.discount_percent, tax))
    return priced


def _is_inter_state(loc: StockLocation, customer: Customer | None) -> bool:
    if customer and customer.gstin and loc.state_code:
        return customer.gstin[:2] != loc.state_code
    return False


def _totals(priced: list[_Priced]) -> dict:
    t = {
        "subtotal": ZERO,
        "discount_total": ZERO,
        "cgst_total": ZERO,
        "sgst_total": ZERO,
        "igst_total": ZERO,
        "gross": ZERO,
    }
    for p in priced:
        t["subtotal"] += p.tax.taxable
        t["discount_total"] += p.tax.discount
        t["cgst_total"] += p.tax.cgst
        t["sgst_total"] += p.tax.sgst
        t["igst_total"] += p.tax.igst
        t["gross"] += p.tax.total
    grand, ro = round_off(t.pop("gross"))
    t["grand_total"], t["round_off"] = grand, ro
    return t


def _check_prescription(priced: list[_Priced], data: SaleCreate) -> bool:
    needed = any(p.medicine.requires_prescription for p in priced)
    strict = any(p.medicine.schedule in STRICT_PRESCRIPTION_SCHEDULES for p in priced)
    if needed and not data.prescription_reference:
        raise BusinessRuleViolation(
            "This sale includes prescription-only medicines. Record the prescription reference.",
            code="prescription_required",
        )
    if strict and not data.doctor_name:
        raise BusinessRuleViolation(
            "Schedule H1/X medicines require the prescriber's name for the register.", code="prescriber_required"
        )
    return needed


def quote(db: Session, ctx: AuthContext, data: SaleCreate) -> SaleQuote:
    loc = _branch(db, ctx, data.location_id, "sales:create")
    customer = _resolve_customer(db, ctx, data, create=False)
    priced = _price_cart(db, ctx, data, _is_inter_state(loc, customer))
    totals = _totals(priced)
    lines = [
        SaleQuoteLine(
            medicine_id=p.medicine.id,
            medicine_name=p.medicine.brand_name,
            batch_id=p.allocation.batch.id,
            batch_number=p.allocation.batch.batch_number,
            expiry_date=p.allocation.batch.expiry_date.isoformat(),
            quantity=p.allocation.quantity,
            unit_price=p.allocation.batch.selling_price,
            mrp=p.allocation.batch.mrp,
            gst_rate=p.allocation.batch.gst_rate,
            discount_amount=p.tax.discount,
            taxable_value=p.tax.taxable,
            tax_amount=p.tax.tax,
            line_total=p.tax.total,
            requires_prescription=p.medicine.requires_prescription,
        )
        for p in priced
    ]
    return SaleQuote(lines=lines, prescription_required=any(p.medicine.requires_prescription for p in priced), **totals)


def _resolve_customer(db: Session, ctx: AuthContext, data: SaleCreate, create: bool) -> Customer | None:
    if data.customer_id:
        c = db.get(Customer, data.customer_id)
        if c is None or c.organization_id != ctx.org_id:
            raise NotFound("Customer not found")
        return c
    if data.customer and create:
        return upsert_customer(db, ctx, data.customer)
    return None


def upsert_customer(db: Session, ctx: AuthContext, data: CustomerIn) -> Customer:
    if data.phone:
        existing = db.execute(
            select(Customer).where(Customer.organization_id == ctx.org_id, Customer.phone == data.phone)
        ).scalar_one_or_none()
        if existing:
            return existing
    c = Customer(
        organization_id=ctx.org_id,
        name=data.name,
        phone=data.phone,
        gstin=data.gstin,
        marketing_consent=data.marketing_consent,
        credit_allowed=data.credit_allowed,
        consent_recorded_at=utcnow() if data.marketing_consent else None,
    )
    db.add(c)
    db.flush()
    return c


def _request_hash(data: SaleCreate) -> str:
    return hashlib.sha256(json.dumps(data.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()


def create_sale(db: Session, ctx: AuthContext, data: SaleCreate, idempotency_key: str) -> tuple[Sale, bool]:
    """Returns (sale, created). Replaying the same Idempotency-Key with the same body returns the original."""
    if not idempotency_key or len(idempotency_key) > 100:
        raise BusinessRuleViolation("Idempotency-Key header (1-100 chars) is required", code="idempotency_key")
    req_hash = _request_hash(data)
    prior = db.get(IdempotencyKey, (ctx.org_id, idempotency_key))
    if prior is not None:
        if prior.request_hash != req_hash or prior.scope != "sale":
            raise Conflict("Idempotency-Key was already used for a different request", code="idempotency_mismatch")
        return db.get(Sale, uuid.UUID(prior.resource_id)), False

    loc = _branch(db, ctx, data.location_id, "sales:create")
    customer = _resolve_customer(db, ctx, data, create=True)
    priced = _price_cart(db, ctx, data, _is_inter_state(loc, customer))
    _check_prescription(priced, data)
    totals = _totals(priced)

    paid = money(sum((p.amount for p in data.payments), Decimal("0")))
    grand = totals["grand_total"]
    if paid > grand:
        raise BusinessRuleViolation(
            "Payments exceed the invoice total. Record the cash tendered minus change.", code="overpayment"
        )
    if any(p.method == "credit" for p in data.payments) or paid < grand:
        if customer is None or not customer.credit_allowed:
            raise BusinessRuleViolation("Credit sales need a customer with credit enabled", code="credit_not_allowed")
    payment_status = "paid" if paid == grand else ("partial" if paid > 0 else "credit")

    now = utcnow()
    fy = financial_year(inv.today_for(db, ctx.org_id))
    seq = inv.next_sequence(db, ctx.org_id, f"INV/{loc.code}/{fy}")
    sale = Sale(
        organization_id=ctx.org_id,
        invoice_number=f"INV/{loc.code}/{fy}/{seq:06d}",
        location_id=loc.id,
        customer_id=customer.id if customer else None,
        sold_at=now,
        status="completed",
        prescription_reference=data.prescription_reference,
        doctor_name=data.doctor_name,
        amount_paid=paid,
        payment_status=payment_status,
        created_by=ctx.user_id,
        **totals,
    )
    db.add(sale)
    db.flush()
    for p in priced:
        b = p.allocation.batch
        sale.items.append(
            SaleItem(
                medicine_id=p.medicine.id,
                batch_id=b.id,
                quantity=p.allocation.quantity,
                unit_price=b.selling_price,
                mrp=b.mrp,
                discount_amount=p.tax.discount,
                taxable_value=p.tax.taxable,
                gst_rate=b.gst_rate,
                tax_amount=p.tax.tax,
                line_total=p.tax.total,
                unit_cost=b.purchase_price,
            )
        )
        inv.post_movement(
            db,
            org_id=ctx.org_id,
            item=p.allocation.item,
            batch=b,
            quantity=-p.allocation.quantity,
            movement_type="sale",
            user_id=ctx.user_id,
            reference_type="sale",
            reference_id=sale.invoice_number,
        )
    for pay in data.payments:
        sale.payments.append(
            Payment(method=pay.method, amount=money(pay.amount), reference=pay.reference, received_at=now)
        )
    db.add(
        IdempotencyKey(
            organization_id=ctx.org_id,
            key=idempotency_key,
            scope="sale",
            request_hash=req_hash,
            resource_id=str(sale.id),
        )
    )
    audit.record(
        db,
        ctx=ctx,
        action="sale.created",
        entity_type="sale",
        entity_id=sale.id,
        changes={"invoice": sale.invoice_number, "total": sale.grand_total, "lines": len(sale.items)},
    )
    db.flush()
    return sale, True


def get_sale(db: Session, ctx: AuthContext, sale_id: uuid.UUID) -> Sale:
    sale = db.get(Sale, sale_id)
    if sale is None or sale.organization_id != ctx.org_id:
        raise NotFound("Sale not found")
    if not ctx.has("sales:read", sale.location_id):
        raise Forbidden("You cannot view sales of this branch")
    return sale


def _restock(
    db: Session, ctx: AuthContext, sale: Sale, item: SaleItem, qty: Decimal, ref: str, movement_type: str
) -> None:
    batch = db.get(MedicineBatch, item.batch_id)
    stock_item = inv.lock_item(db, ctx.org_id, sale.location_id, batch, create=True)
    inv.post_movement(
        db,
        org_id=ctx.org_id,
        item=stock_item,
        batch=batch,
        quantity=qty,
        movement_type=movement_type,
        user_id=ctx.user_id,
        reference_type=movement_type,
        reference_id=ref,
    )
    if not inv.is_saleable(batch, inv.today_for(db, ctx.org_id)):
        # Returned units of an expired/recalled batch go straight to blocked stock.
        stock_item.quantity_blocked += qty
        inv.post_movement(
            db,
            org_id=ctx.org_id,
            item=stock_item,
            batch=batch,
            quantity=-qty,
            movement_type="quarantine",
            user_id=ctx.user_id,
            reference_type=movement_type,
            reference_id=ref,
            reason=f"Returned stock of non-saleable batch ({batch.status})",
        )


def create_return(db: Session, ctx: AuthContext, data: SalesReturnCreate) -> SalesReturn:
    sale = get_sale(db, ctx, data.sale_id)
    ctx.require("sales:refund", sale.location_id)
    if sale.status in ("cancelled", "returned"):
        raise BusinessRuleViolation(f"Sale is {sale.status}")
    items = {i.id: i for i in sale.items}
    number = f"RET-{inv.next_sequence(db, ctx.org_id, 'SALES_RETURN'):06d}"
    ret = SalesReturn(
        organization_id=ctx.org_id,
        return_number=number,
        sale_id=sale.id,
        location_id=sale.location_id,
        reason=data.reason,
        refund_amount=ZERO,
        refund_method=data.refund_method,
        restock=data.restock,
        approved_by=ctx.user_id,
    )
    db.add(ret)
    db.flush()
    total = ZERO
    for line in data.lines:
        item = items.get(line.sale_item_id)
        if item is None:
            raise NotFound("Sale line not found on this invoice")
        if item.quantity_returned + line.quantity > item.quantity:
            raise BusinessRuleViolation(f"Cannot return more than sold ({item.quantity - item.quantity_returned} left)")
        refund = money(item.line_total * line.quantity / item.quantity)
        item.quantity_returned += line.quantity
        total += refund
        ret.items.append(SalesReturnItem(sale_item_id=item.id, quantity=line.quantity, refund_amount=refund))
        if data.restock:
            _restock(db, ctx, sale, item, line.quantity, number, "sale_return")
    ret.refund_amount = total
    sale.status = "returned" if all(i.quantity_returned == i.quantity for i in sale.items) else "partially_returned"
    audit.record(
        db,
        ctx=ctx,
        action="sale.returned",
        entity_type="sale",
        entity_id=sale.id,
        changes={"return_number": number, "refund": total, "restock": data.restock},
    )
    return ret


def cancel_sale(db: Session, ctx: AuthContext, sale_id: uuid.UUID, reason: str) -> Sale:
    sale = get_sale(db, ctx, sale_id)
    ctx.require("sales:cancel", sale.location_id)
    if sale.status != "completed":
        raise BusinessRuleViolation(f"Only completed, un-returned invoices can be cancelled (status: {sale.status})")
    for item in sale.items:
        _restock(db, ctx, sale, item, item.quantity, sale.invoice_number, "sale_return")
    sale.status, sale.cancelled_by, sale.cancelled_at, sale.cancel_reason = "cancelled", ctx.user_id, utcnow(), reason
    audit.record(
        db,
        ctx=ctx,
        action="sale.cancelled",
        entity_type="sale",
        entity_id=sale.id,
        changes={"invoice": sale.invoice_number, "total": sale.grand_total},
        note=reason,
    )
    return sale

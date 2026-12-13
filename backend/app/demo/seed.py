"""Synthetic demo tenant generator.

Creates an organisation flagged `is_demo=True` with branches, a warehouse, users, a medicine catalogue,
suppliers and N days of operational history (purchase orders, goods receipts, batches, FEFO sales, a few
returns and adjustments) generated from `ai_engine.data.synthetic`. All records are written through the
same tables and invariants as real data, so dashboards and models run unchanged.

The data is synthetic. It is labelled as such in the UI and in model registry rows.
"""

from __future__ import annotations

import random
import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import numpy as np
from ai_engine.data.synthetic import PROFILES, WEEKLY, _season
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.india import financial_year, money
from app.core.security import hash_password
from app.modules.catalog.models import Manufacturer, Medicine, MedicineCategory
from app.modules.catalog.service import dedupe_key
from app.modules.identity.models import User, UserRole
from app.modules.identity.service import ensure_permissions, ensure_plans, seed_system_roles
from app.modules.inventory.models import DocumentSequence, InventoryItem, MedicineBatch, StockMovement
from app.modules.organization.models import (
    Organization,
    OrganizationSubscription,
    StockLocation,
    SubscriptionPlan,
)
from app.modules.purchasing.models import (
    GoodsReceipt,
    GoodsReceiptItem,
    PurchaseOrder,
    PurchaseOrderItem,
    Supplier,
    SupplierMedicine,
)
from app.modules.sales.models import Payment, Sale, SaleItem
from app.modules.sales.tax import line_tax, round_off

IST = ZoneInfo("Asia/Kolkata")

# (generic name, strength, form, category, profile, mrp per unit, gst, schedule)
CATALOGUE = [
    ("Paracetamol", "650 mg", "tablet", "Analgesics", "acute", 3.0, 12, "OTC"),
    ("Paracetamol", "500 mg", "tablet", "Analgesics", "acute", 2.0, 12, "OTC"),
    ("Ibuprofen", "400 mg", "tablet", "Analgesics", "acute", 2.5, 12, "OTC"),
    ("Cetirizine", "10 mg", "tablet", "Antihistamines", "respiratory", 1.8, 12, "OTC"),
    ("Levocetirizine", "5 mg", "tablet", "Antihistamines", "respiratory", 2.4, 12, "H"),
    ("Dextromethorphan syrup", "100 ml", "syrup", "Respiratory", "respiratory", 95.0, 12, "OTC"),
    ("Ambroxol syrup", "100 ml", "syrup", "Respiratory", "respiratory", 88.0, 12, "OTC"),
    ("Montelukast", "10 mg", "tablet", "Respiratory", "respiratory", 12.0, 12, "H"),
    ("Azithromycin", "500 mg", "tablet", "Antibiotics", "respiratory", 24.0, 12, "H"),
    ("Amoxicillin + Clavulanate", "625 mg", "tablet", "Antibiotics", "acute", 19.0, 12, "H"),
    ("Cefixime", "200 mg", "tablet", "Antibiotics", "acute", 11.0, 12, "H"),
    ("Doxycycline", "100 mg", "capsule", "Antibiotics", "antimalarial", 6.5, 12, "H"),
    ("Artemether + Lumefantrine", "80/480 mg", "tablet", "Antimalarials", "antimalarial", 32.0, 12, "H"),
    ("Chloroquine", "250 mg", "tablet", "Antimalarials", "antimalarial", 1.2, 12, "H"),
    ("Oral rehydration salts", "21 g", "sachet", "Gastro", "antimalarial", 21.0, 12, "OTC"),
    ("Pantoprazole", "40 mg", "tablet", "Gastro", "chronic", 8.5, 12, "H"),
    ("Ondansetron", "4 mg", "tablet", "Gastro", "acute", 5.5, 12, "H"),
    ("Metformin", "500 mg", "tablet", "Antidiabetics", "chronic", 1.9, 12, "H"),
    ("Metformin SR", "1000 mg", "tablet", "Antidiabetics", "chronic", 4.2, 12, "H"),
    ("Glimepiride", "2 mg", "tablet", "Antidiabetics", "chronic", 7.1, 12, "H"),
    ("Sitagliptin", "100 mg", "tablet", "Antidiabetics", "chronic", 38.0, 12, "H"),
    ("Telmisartan", "40 mg", "tablet", "Cardiovascular", "chronic", 6.8, 12, "H"),
    ("Amlodipine", "5 mg", "tablet", "Cardiovascular", "chronic", 2.6, 12, "H"),
    ("Atorvastatin", "10 mg", "tablet", "Cardiovascular", "chronic", 9.4, 12, "H"),
    ("Clopidogrel", "75 mg", "tablet", "Cardiovascular", "chronic", 8.2, 12, "H"),
    ("Levothyroxine", "50 mcg", "tablet", "Endocrine", "chronic", 1.6, 12, "H"),
    ("Vitamin D3", "60000 IU", "capsule", "Supplements", "slow", 34.0, 12, "OTC"),
    ("Calcium + Vitamin D3", "500 mg", "tablet", "Supplements", "acute", 7.5, 12, "OTC"),
    ("Multivitamin", "-", "capsule", "Supplements", "slow", 11.0, 12, "OTC"),
    ("Insulin glargine", "100 IU/ml", "injection", "Antidiabetics", "slow", 720.0, 5, "H"),
    ("Salbutamol inhaler", "100 mcg", "inhaler", "Respiratory", "slow", 160.0, 12, "H"),
    ("Clotrimazole cream", "15 g", "cream", "Dermatology", "slow", 65.0, 12, "OTC"),
    ("Povidone iodine", "100 ml", "solution", "First aid", "slow", 110.0, 12, "OTC"),
    ("Diclofenac gel", "30 g", "gel", "Analgesics", "acute", 92.0, 12, "OTC"),
    ("Alprazolam", "0.25 mg", "tablet", "CNS", "slow", 2.2, 12, "H1"),
]

SUPPLIERS = [
    ("Sahyadri Pharma Distributors", "SPD", "29AABCU9603R1ZJ", 2),
    ("Deccan Medical Agencies", "DMA", None, 4),
    ("Konkan Health Wholesale", "KHW", None, 6),
]


def _ts(day: date, rng: random.Random) -> datetime:
    return datetime.combine(day, time(rng.randint(9, 21), rng.randint(0, 59)), IST).astimezone(UTC)


def seed_demo(
    db: Session,
    *,
    days: int = 540,
    n_medicines: int | None = None,
    seed: int = 2026,
    email: str = "owner@nodus-demo.example.com",
    password: str = "Demo!Pass2026",
    branches: int = 2,
    end_day: date | None = None,
) -> Organization:
    rng = random.Random(seed)
    nrng = np.random.default_rng(seed)
    ensure_permissions(db)
    ensure_plans(db)
    if db.execute(select(User.id).where(User.email == email)).first():
        raise ValueError(f"{email} already exists; demo tenant already seeded")

    org = Organization(
        name="Nodus Demo Pharmacy (synthetic data)",
        org_type="pharmacy_chain",
        is_demo=True,
        gstin="29AABCU9603R1ZJ",
        settings={"expiry_alert_days": [30, 60, 90, 180]},
    )
    db.add(org)
    db.flush()
    plan = db.execute(select(SubscriptionPlan).where(SubscriptionPlan.code == "enterprise")).scalar_one()
    now = datetime.now(UTC)
    db.add(
        OrganizationSubscription(
            organization_id=org.id,
            plan_id=plan.id,
            status="active",
            current_period_start=now,
            current_period_end=now + timedelta(days=365),
        )
    )
    locs = []
    for i, (code, name, city) in enumerate(
        [
            ("BLR01", "Indiranagar", "Bengaluru"),
            ("BLR02", "Jayanagar", "Bengaluru"),
            ("MYS01", "Mysuru Central", "Mysuru"),
        ][:branches]
    ):
        loc = StockLocation(
            organization_id=org.id,
            kind="branch",
            code=code,
            name=name,
            city=city,
            state="Karnataka",
            state_code="29",
            pincode="560038" if i == 0 else "560041",
            drug_licence_number=f"KA-BNG-{20100 + i}/21B",
            drug_licence_valid_until=date.today() + timedelta(days=200 + 300 * i),
        )
        db.add(loc)
        locs.append(loc)
    wh = StockLocation(
        organization_id=org.id,
        kind="warehouse",
        code="WH01",
        name="Peenya Warehouse",
        city="Bengaluru",
        state="Karnataka",
        state_code="29",
    )
    db.add(wh)
    roles = seed_system_roles(db, org.id)
    owner = User(
        organization_id=org.id,
        email=email,
        full_name="Demo Owner",
        password_hash=hash_password(password),
        status="active",
        email_verified_at=now,
    )
    db.add(owner)
    db.flush()
    db.add(UserRole(user_id=owner.id, role_id=roles["org_owner"].id))
    for _j, (role, loc) in enumerate(
        [("pharmacist", locs[0]), ("purchase_manager", None), ("branch_manager", locs[-1])]
    ):
        u = User(
            organization_id=org.id,
            email=f"{role}@nodus-demo.example.com",
            full_name=role.replace("_", " ").title(),
            password_hash=hash_password(password),
            status="active",
            email_verified_at=now,
        )
        db.add(u)
        db.flush()
        db.add(UserRole(user_id=u.id, role_id=roles[role].id, location_id=loc.id if loc else None))

    manufacturer = Manufacturer(organization_id=org.id, name="Demo Generics Ltd (synthetic)")
    db.add(manufacturer)
    cats: dict[str, MedicineCategory] = {}
    meds: list[tuple[Medicine, str, float]] = []
    catalogue = CATALOGUE[:n_medicines] if n_medicines else CATALOGUE
    for k, (gen, strength, form, cat, profile, mrp, gst, schedule) in enumerate(catalogue):
        if cat not in cats:
            cats[cat] = MedicineCategory(organization_id=org.id, name=cat)
            db.add(cats[cat])
            db.flush()
        brand = f"{gen.split(' ')[0][:10]}-DX {strength}".strip()
        unit = "unit" if form in ("tablet", "capsule") else form
        m = Medicine(
            organization_id=org.id,
            sku=f"MED{k + 1:06d}",
            brand_name=brand,
            generic_name=gen,
            composition=f"{gen} {strength}",
            strength=strength,
            dosage_form=form,
            category_id=cats[cat].id,
            manufacturer_id=manufacturer.id,
            hsn_code="3004",
            gst_rate=Decimal(gst),
            pack_size=1,
            unit=unit,
            schedule=schedule,
            requires_prescription=schedule in ("H", "H1", "X"),
            reorder_level=Decimal(str(round(PROFILES[profile][0] * 4))),
            barcode=f"89012345{k:05d}",
            dedupe_key=dedupe_key(brand, strength, form, manufacturer.name),
        )
        db.add(m)
        meds.append((m, profile, mrp))
    db.add(DocumentSequence(organization_id=org.id, series="SKU", last_value=len(catalogue)))
    suppliers = []
    for name, code, gstin, lead in SUPPLIERS:
        s = Supplier(
            organization_id=org.id,
            name=name,
            code=code,
            gstin=gstin,
            lead_time_days=lead,
            phone=f"98{rng.randint(10000000, 99999999)}",
            payment_terms_days=30,
            state_code="29",
        )
        db.add(s)
        suppliers.append(s)
    db.flush()
    for m, _profile, mrp in meds:
        for i, s in enumerate(suppliers):
            db.add(
                SupplierMedicine(
                    organization_id=org.id,
                    supplier_id=s.id,
                    medicine_id=m.id,
                    unit_price=money(mrp * (0.62 + 0.04 * i) / (1 + float(m.gst_rate) / 100)),
                    min_order_qty=Decimal("10"),
                    pack_multiple=Decimal("10"),
                    is_preferred=(i == 0),
                )
            )
    db.flush()

    end_day = end_day or (datetime.now(IST).date() - timedelta(days=1))
    start_day = end_day - timedelta(days=days - 1)
    _simulate(db, org, owner, locs, suppliers, meds, start_day, end_day, rng, nrng)
    db.flush()
    return org


def _simulate(db, org, owner, locs, suppliers, meds, start_day, end_day, rng, nrng) -> None:  # noqa: ANN001, C901
    seq = {"PO": 0, "GRN": 0}
    inv_seq: dict[str, int] = {}
    for loc_index, loc in enumerate(locs):
        loc_scale = 1.0 if loc_index == 0 else 0.7
        for m, profile, mrp in meds:
            base, monsoon, winter, k = PROFILES[profile]
            base *= loc_scale * nrng.uniform(0.6, 1.5)
            lead_supplier = suppliers[0] if rng.random() < 0.7 else suppliers[rng.randint(1, 2)]
            s_level, S_level = base * (lead_supplier.lead_time_days + 4), base * (lead_supplier.lead_time_days + 25)
            batches: list[list] = []  # [MedicineBatch, InventoryItem, qty]
            pipeline: list[tuple[date, float, PurchaseOrder, PurchaseOrderItem]] = []
            purchase_price = money(mrp * 0.62 / (1 + float(m.gst_rate) / 100))
            day = start_day
            while day <= end_day:
                # receipts arriving today
                for _arrival, qty, po, poi in [p for p in pipeline if p[0] == day]:
                    seq["GRN"] += 1
                    shelf = rng.randint(300, 720) if profile != "slow" else rng.randint(150, 400)
                    b = MedicineBatch(
                        organization_id=org.id,
                        medicine_id=m.id,
                        batch_number=f"{m.sku[-4:]}{loc.code[-2:]}{day:%y%m%d}",
                        manufacturing_date=day - timedelta(days=rng.randint(20, 90)),
                        expiry_date=day + timedelta(days=shelf),
                        supplier_id=po.supplier_id,
                        purchase_price=purchase_price,
                        mrp=money(mrp),
                        selling_price=money(mrp),
                        gst_rate=m.gst_rate,
                        received_at=_ts(day, rng),
                    )
                    db.add(b)
                    db.flush()
                    item = InventoryItem(
                        organization_id=org.id,
                        location_id=loc.id,
                        medicine_id=m.id,
                        batch_id=b.id,
                        quantity_on_hand=Decimal(qty),
                        quantity_reserved=Decimal(0),
                        quantity_blocked=Decimal(0),
                    )
                    db.add(item)
                    grn = GoodsReceipt(
                        organization_id=org.id,
                        grn_number=f"GRN-{seq['GRN']:06d}",
                        purchase_order_id=po.id,
                        supplier_id=po.supplier_id,
                        location_id=loc.id,
                        received_at=b.received_at,
                        supplier_invoice_number=f"{po.po_number}-INV",
                        total_value=money(purchase_price * qty),
                        received_by=owner.id,
                    )
                    db.add(grn)
                    db.flush()
                    db.add(
                        GoodsReceiptItem(
                            goods_receipt_id=grn.id,
                            purchase_order_item_id=poi.id,
                            medicine_id=m.id,
                            batch_id=b.id,
                            quantity=Decimal(qty),
                            unit_price=purchase_price,
                        )
                    )
                    poi.quantity_received = Decimal(qty)
                    po.status = "received"
                    db.add(
                        StockMovement(
                            organization_id=org.id,
                            location_id=loc.id,
                            medicine_id=m.id,
                            batch_id=b.id,
                            movement_type="purchase_receipt",
                            quantity=Decimal(qty),
                            balance_after=Decimal(qty),
                            unit_cost=purchase_price,
                            reference_type="goods_receipt",
                            reference_id=grn.grn_number,
                            created_by=owner.id,
                            created_at=b.received_at,
                        )
                    )
                    batches.append([b, item, float(qty)])
                pipeline = [p for p in pipeline if p[0] != day]
                # demand
                mean = base * WEEKLY[day.weekday()] * _season(day, monsoon, winter)
                demand = int(nrng.negative_binomial(k, k / (k + mean))) if mean > 0 else 0
                saleable = [x for x in batches if x[2] > 0 and x[0].expiry_date > day]
                saleable.sort(key=lambda x: x[0].expiry_date)
                remaining = demand
                lines = []
                for x in saleable:
                    if remaining <= 0:
                        break
                    take = min(remaining, int(x[2]))
                    if take > 0:
                        x[2] -= take
                        remaining -= take
                        lines.append((x, take))
                if lines:
                    _record_sale(db, org, owner, loc, m, lines, day, rng, inv_seq)
                # reorder policy (s, S)
                position = sum(x[2] for x in batches if x[0].expiry_date > day) + sum(p[1] for p in pipeline)
                if position <= s_level and day < end_day - timedelta(days=1):
                    qty = max(10, int(round((S_level - position) / 10) * 10))
                    delay = lead_supplier.lead_time_days + (rng.randint(2, 7) if rng.random() < 0.15 else 0)
                    seq["PO"] += 1
                    po = PurchaseOrder(
                        organization_id=org.id,
                        po_number=f"PO-{seq['PO']:06d}",
                        supplier_id=lead_supplier.id,
                        location_id=loc.id,
                        status="approved",
                        source="manual",
                        expected_delivery_date=day + timedelta(days=lead_supplier.lead_time_days),
                        subtotal=money(purchase_price * qty),
                        tax_total=money(purchase_price * qty * m.gst_rate / 100),
                        grand_total=money(purchase_price * qty * (1 + m.gst_rate / 100)),
                        created_by=owner.id,
                        approved_by=owner.id,
                        approved_at=_ts(day, rng),
                    )
                    db.add(po)
                    db.flush()
                    poi = PurchaseOrderItem(
                        purchase_order_id=po.id,
                        medicine_id=m.id,
                        quantity=Decimal(qty),
                        unit_price=purchase_price,
                        gst_rate=m.gst_rate,
                        line_total=money(purchase_price * qty * (1 + m.gst_rate / 100)),
                    )
                    db.add(poi)
                    arrival = day + timedelta(days=delay)
                    if arrival <= end_day:
                        pipeline.append((arrival, qty, po, poi))
                    else:
                        po.status = "approved"  # still open at the end of history
                day += timedelta(days=1)
            for b, item, qty in batches:
                item.quantity_on_hand = Decimal(int(qty))
                if qty <= 0:
                    b.status = "exhausted"
    db.add(DocumentSequence(organization_id=org.id, series="PO", last_value=seq["PO"]))
    db.add(DocumentSequence(organization_id=org.id, series="GRN", last_value=seq["GRN"]))
    for series, v in inv_seq.items():
        db.add(DocumentSequence(organization_id=org.id, series=series, last_value=v))


def _record_sale(db, org, owner, loc, m, lines, day, rng, inv_seq) -> None:  # noqa: ANN001
    sold_at = _ts(day, rng)
    series = f"INV/{loc.code}/{financial_year(day)}"
    inv_seq[series] = inv_seq.get(series, 0) + 1
    items, totals = [], {"subtotal": Decimal(0), "cgst": Decimal(0), "sgst": Decimal(0), "gross": Decimal(0)}
    for (batch, _item, _left), qty in lines:
        t = line_tax(batch.selling_price, Decimal(qty), batch.gst_rate, Decimal(0), inter_state=False)
        totals["subtotal"] += t.taxable
        totals["cgst"] += t.cgst
        totals["sgst"] += t.sgst
        totals["gross"] += t.total
        items.append(
            SaleItem(
                medicine_id=m.id,
                batch_id=batch.id,
                quantity=Decimal(qty),
                unit_price=batch.selling_price,
                mrp=batch.mrp,
                discount_amount=Decimal(0),
                taxable_value=t.taxable,
                gst_rate=batch.gst_rate,
                tax_amount=t.tax,
                line_total=t.total,
                unit_cost=batch.purchase_price,
            )
        )
    grand, ro = round_off(totals["gross"])
    sale = Sale(
        organization_id=org.id,
        invoice_number=f"{series}/{inv_seq[series]:06d}",
        location_id=loc.id,
        sold_at=sold_at,
        status="completed",
        subtotal=totals["subtotal"],
        discount_total=Decimal(0),
        cgst_total=totals["cgst"],
        sgst_total=totals["sgst"],
        igst_total=Decimal(0),
        round_off=ro,
        grand_total=grand,
        amount_paid=grand,
        payment_status="paid",
        created_by=owner.id,
        prescription_reference="DEMO-RX" if m.requires_prescription else None,
        doctor_name="Dr. Demo" if m.schedule in ("H1", "X") else None,
    )
    sale.items = items
    sale.payments = [Payment(method=rng.choice(["cash", "upi", "upi", "card"]), amount=grand, received_at=sold_at)]
    db.add(sale)
    db.flush()
    for (batch, _item, left), qty in lines:
        db.add(
            StockMovement(
                organization_id=org.id,
                location_id=loc.id,
                medicine_id=m.id,
                batch_id=batch.id,
                movement_type="sale",
                quantity=Decimal(-qty),
                balance_after=Decimal(int(left)),
                unit_cost=batch.purchase_price,
                reference_type="sale",
                reference_id=sale.invoice_number,
                created_by=owner.id,
                created_at=sold_at,
            )
        )


def _unused(_: uuid.UUID) -> None:
    return None

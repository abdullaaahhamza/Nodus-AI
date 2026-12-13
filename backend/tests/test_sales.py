from __future__ import annotations

from decimal import Decimal

from app.modules.sales.tax import line_tax, round_off
from tests.conftest import branch_id
from tests.helpers import API, invite, make_medicine, sell, stock_in


def test_gst_inclusive_math():
    t = line_tax(Decimal("112.00"), Decimal("1"), Decimal("12"), Decimal("0"), inter_state=False)
    assert t.taxable == Decimal("100.00") and t.tax == Decimal("12.00")
    assert t.cgst == Decimal("6.00") and t.sgst == Decimal("6.00") and t.igst == 0
    t = line_tax(Decimal("33.33"), Decimal("3"), Decimal("5"), Decimal("10"), inter_state=True)
    assert t.gross == Decimal("99.99") and t.discount == Decimal("10.00")
    assert t.taxable + t.tax == t.total == Decimal("89.99") and t.igst == t.tax
    assert round_off(Decimal("89.99")) == (Decimal("90.00"), Decimal("0.01"))
    assert round_off(Decimal("89.49")) == (Decimal("89.00"), Decimal("-0.49"))


def test_sale_fefo_split_invoice_and_stock(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    stock_in(client, owner, loc, med["id"], 5, batch="EARLY", days=40, mrp="30")
    stock_in(client, owner, loc, med["id"], 50, batch="LATE", days=400, mrp="32")
    r = sell(
        client,
        owner,
        loc,
        [{"medicine_id": med["id"], "quantity": "8"}],
        payments=[{"method": "upi", "amount": "246", "reference": "RRN123"}],
    )
    assert r.status_code == 201, r.text
    sale = r.json()
    assert sale["invoice_number"].startswith("INV/BLR01/")
    assert [(i["batch_number"], Decimal(i["quantity"])) for i in sale["items"]] == [("EARLY", 5), ("LATE", 3)]
    # 5*30 + 3*32 = 246.00 -> grand total 246
    assert Decimal(sale["grand_total"]) == Decimal("246.00")


def test_payment_must_match_and_credit_rules(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    stock_in(client, owner, loc, med["id"], 10, mrp="30")
    line = [{"medicine_id": med["id"], "quantity": "2"}]
    assert sell(client, owner, loc, line, [{"method": "cash", "amount": "100"}]).json()["code"] == "overpayment"
    assert sell(client, owner, loc, line, [{"method": "cash", "amount": "10"}]).json()["code"] == "credit_not_allowed"
    r = sell(
        client,
        owner,
        loc,
        line,
        [{"method": "cash", "amount": "10"}],
        customer={"name": "Ravi", "phone": "9876543210", "credit_allowed": True},
    )
    assert r.status_code == 201 and r.json()["payment_status"] == "partial"


def test_expired_and_recalled_stock_never_sold(client, owner, db):
    from datetime import date, timedelta

    from sqlalchemy import select

    from app.modules.inventory.models import MedicineBatch

    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    stock_in(client, owner, loc, med["id"], 10, batch="EXP", days=30)
    stock_in(client, owner, loc, med["id"], 10, batch="REC", days=200)
    # Simulate the passage of time: batch EXP is now past expiry.
    b = db.execute(select(MedicineBatch).where(MedicineBatch.batch_number == "EXP")).scalar_one()
    b.expiry_date = date.today() - timedelta(days=1)
    db.commit()
    rec_id = str(db.execute(select(MedicineBatch.id).where(MedicineBatch.batch_number == "REC")).scalar_one())
    db.rollback()  # end the test session's read transaction (tests share one SQLite connection)
    assert (
        client.post(f"{API}/batches/{rec_id}/recall", headers=owner, json={"reason": "CDSCO NSQ alert"}).status_code
        == 200
    )
    r = sell(client, owner, loc, [{"medicine_id": med["id"], "quantity": "1"}], [{"method": "cash", "amount": "30"}])
    assert r.status_code == 422 and r.json()["code"] == "insufficient_stock"
    r = sell(
        client,
        owner,
        loc,
        [{"medicine_id": med["id"], "quantity": "1", "batch_id": rec_id}],
        [{"method": "cash", "amount": "30"}],
    )
    assert r.json()["code"] == "batch_not_saleable"
    row = client.get(f"{API}/inventory", headers=owner).json()[0]
    assert Decimal(row["saleable"]) == 0 and row["status"] == "out"


def test_idempotent_checkout(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    stock_in(client, owner, loc, med["id"], 10, mrp="30")
    body = [{"medicine_id": med["id"], "quantity": "1"}]
    pay = [{"method": "cash", "amount": "30"}]
    r1 = sell(client, owner, loc, body, pay, key="abc-1")
    r2 = sell(client, owner, loc, body, pay, key="abc-1")
    assert r1.status_code == 201 and r2.status_code == 200 and r1.json()["id"] == r2.json()["id"]
    assert Decimal(client.get(f"{API}/inventory", headers=owner).json()[0]["on_hand"]) == 9
    r3 = sell(
        client,
        owner,
        loc,
        [{"medicine_id": med["id"], "quantity": "2"}],
        [{"method": "cash", "amount": "60"}],
        key="abc-1",
    )
    assert r3.status_code == 409


def test_prescription_enforcement(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner, brand="Azee 500", generic="Azithromycin", schedule="H")
    assert med["requires_prescription"] is True
    stock_in(client, owner, loc, med["id"], 10, mrp="70")
    line = [{"medicine_id": med["id"], "quantity": "1"}]
    pay = [{"method": "cash", "amount": "70"}]
    assert sell(client, owner, loc, line, pay).json()["code"] == "prescription_required"
    assert sell(client, owner, loc, line, pay, prescription_reference="RX-1001").status_code == 201


def test_return_restocks_and_cancel(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    stock_in(client, owner, loc, med["id"], 10, mrp="30")
    sale = sell(
        client, owner, loc, [{"medicine_id": med["id"], "quantity": "4"}], [{"method": "cash", "amount": "120"}]
    ).json()
    item_id = sale["items"][0]["id"]
    r = client.post(
        f"{API}/sales/returns",
        headers=owner,
        json={"sale_id": sale["id"], "lines": [{"sale_item_id": item_id, "quantity": "1"}], "reason": "Wrong strength"},
    )
    assert r.status_code == 201 and Decimal(r.json()["refund_amount"]) == Decimal("30.00")
    assert Decimal(client.get(f"{API}/inventory", headers=owner).json()[0]["on_hand"]) == 7
    r = client.post(
        f"{API}/sales/returns",
        headers=owner,
        json={"sale_id": sale["id"], "lines": [{"sale_item_id": item_id, "quantity": "4"}], "reason": "Too many"},
    )
    assert r.status_code == 422
    sale2 = sell(
        client, owner, loc, [{"medicine_id": med["id"], "quantity": "2"}], [{"method": "cash", "amount": "60"}]
    ).json()
    r = client.post(f"{API}/sales/{sale2['id']}/cancel", headers=owner, json={"reason": "Customer left"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert Decimal(client.get(f"{API}/inventory", headers=owner).json()[0]["on_hand"]) == 7


def test_staff_cannot_refund_and_pdf_renders(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    stock_in(client, owner, loc, med["id"], 10, mrp="30")
    staff = invite(client, owner, "s@demo.in", "pharmacy_staff", loc)
    sale = sell(
        client, staff, loc, [{"medicine_id": med["id"], "quantity": "1"}], [{"method": "cash", "amount": "30"}]
    ).json()
    r = client.post(
        f"{API}/sales/returns",
        headers=staff,
        json={
            "sale_id": sale["id"],
            "lines": [{"sale_item_id": sale["items"][0]["id"], "quantity": "1"}],
            "reason": "x y z",
        },
    )
    assert r.status_code == 403
    pdf = client.get(f"{API}/sales/{sale['id']}/invoice.pdf", headers=owner)
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"


def test_quote_does_not_change_stock(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    stock_in(client, owner, loc, med["id"], 10, mrp="30")
    r = client.post(
        f"{API}/billing/quote",
        headers=owner,
        json={"location_id": loc, "lines": [{"medicine_id": med["id"], "quantity": "3"}]},
    )
    assert r.status_code == 200 and Decimal(r.json()["grand_total"]) == Decimal("90.00")
    assert Decimal(client.get(f"{API}/inventory", headers=owner).json()[0]["on_hand"]) == 10

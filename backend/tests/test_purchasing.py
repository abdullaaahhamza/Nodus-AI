from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from tests.conftest import branch_id
from tests.helpers import API, invite, make_medicine

GSTIN = "29AABCU9603R1ZJ"


def _supplier(client, h, code="SUP1"):
    r = client.post(
        f"{API}/suppliers",
        headers=h,
        json={"name": "Apollo Distributors", "code": code, "gstin": GSTIN, "lead_time_days": 2, "phone": "9812345678"},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_gstin_validation():
    from app.core.india import is_valid_gstin

    assert is_valid_gstin(GSTIN)
    assert not is_valid_gstin("29AABCU9603R1ZK")


def test_po_lifecycle_and_goods_receipt(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    sup = _supplier(client, owner)
    r = client.post(
        f"{API}/purchase-orders",
        headers=owner,
        json={
            "supplier_id": sup["id"],
            "location_id": loc,
            "lines": [{"medicine_id": med["id"], "quantity": "100", "unit_price": "18.50"}],
        },
    )
    assert r.status_code == 201, r.text
    po = r.json()
    assert po["status"] == "draft" and Decimal(po["grand_total"]) == Decimal("2072.00")  # 1850 + 12%
    grn_body = {
        "purchase_order_id": po["id"],
        "supplier_id": sup["id"],
        "location_id": loc,
        "supplier_invoice_number": "AD/1001",
        "lines": [
            {
                "medicine_id": med["id"],
                "quantity": "60",
                "batch": {
                    "batch_number": "PO1",
                    "expiry_date": (date.today() + timedelta(days=500)).isoformat(),
                    "purchase_price": "18.50",
                    "mrp": "30",
                },
            }
        ],
    }
    # Cannot receive against an unapproved PO.
    assert client.post(f"{API}/goods-receipts", headers=owner, json=grn_body).json()["code"] == "po_not_approved"
    assert client.post(f"{API}/purchase-orders/{po['id']}/approve", headers=owner).json()["status"] == "approved"
    r = client.post(f"{API}/goods-receipts", headers=owner, json=grn_body)
    assert r.status_code == 201, r.text
    assert client.get(f"{API}/purchase-orders/{po['id']}", headers=owner).json()["status"] == "partially_received"
    # Same supplier invoice cannot be booked twice.
    assert client.post(f"{API}/goods-receipts", headers=owner, json=grn_body).status_code == 409
    grn_body["supplier_invoice_number"] = "AD/1002"
    grn_body["lines"][0]["quantity"] = "40"
    assert client.post(f"{API}/goods-receipts", headers=owner, json=grn_body).status_code == 201
    assert client.get(f"{API}/purchase-orders/{po['id']}", headers=owner).json()["status"] == "received"
    assert Decimal(client.get(f"{API}/inventory", headers=owner).json()[0]["on_hand"]) == 100
    perf = client.get(f"{API}/suppliers/{sup['id']}/performance", headers=owner).json()
    assert perf["receipts"] == 2 and perf["fill_rate"] == 1.0 and perf["reliability_score"] is None


def test_pharmacist_cannot_approve_po(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    sup = _supplier(client, owner)
    po = client.post(
        f"{API}/purchase-orders",
        headers=owner,
        json={
            "supplier_id": sup["id"],
            "location_id": loc,
            "lines": [{"medicine_id": med["id"], "quantity": "10", "unit_price": "5"}],
        },
    ).json()
    ph = invite(client, owner, "ph@demo.in", "pharmacist", loc)
    assert client.post(f"{API}/purchase-orders/{po['id']}/approve", headers=ph).status_code == 403


def test_price_required_without_price_list(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    sup = _supplier(client, owner)
    r = client.post(
        f"{API}/purchase-orders",
        headers=owner,
        json={"supplier_id": sup["id"], "location_id": loc, "lines": [{"medicine_id": med["id"], "quantity": "10"}]},
    )
    assert r.json()["code"] == "price_required"
    client.put(
        f"{API}/suppliers/{sup['id']}/medicines", headers=owner, json={"medicine_id": med["id"], "unit_price": "17"}
    )
    r = client.post(
        f"{API}/purchase-orders",
        headers=owner,
        json={"supplier_id": sup["id"], "location_id": loc, "lines": [{"medicine_id": med["id"], "quantity": "10"}]},
    )
    assert r.status_code == 201 and Decimal(r.json()["items"][0]["unit_price"]) == Decimal("17.00")


def test_medicine_import_dry_run_and_duplicates(client, owner):
    csv_text = (
        "brand_name,generic_name,strength,dosage_form,manufacturer_name,gst_rate,schedule\n"
        "Crocin 500,Paracetamol,500 mg,tablet,GSK,12,OTC\n"
        "Crocin 500,Paracetamol,500mg,Tablet,gsk,12,OTC\n"
        "Bad Row,,5 mg,tablet,X,7,OTC\n"
    )
    files = {"file": ("meds.csv", csv_text.encode(), "text/csv")}
    r = client.post(f"{API}/medicines/import?dry_run=true", headers=owner, files=files)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] == 1 and body["duplicates"] == 1 and len(body["errors"]) == 2
    assert client.get(f"{API}/medicines", headers=owner).json()["total"] == 0  # dry run wrote nothing
    r = client.post(f"{API}/medicines/import?dry_run=false", headers=owner, files=files)
    assert r.json()["created"] == 1
    assert client.get(f"{API}/medicines/search?q=crocin", headers=owner).json()[0]["generic_name"] == "Paracetamol"

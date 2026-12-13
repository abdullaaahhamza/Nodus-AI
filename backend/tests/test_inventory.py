from __future__ import annotations

from decimal import Decimal

from tests.conftest import branch_id
from tests.helpers import API, invite, make_medicine, stock_in


def test_stock_in_creates_batch_and_ledger(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    stock_in(client, owner, loc, med["id"], 100)
    rows = client.get(f"{API}/inventory", headers=owner).json()
    assert Decimal(rows[0]["on_hand"]) == 100 and Decimal(rows[0]["saleable"]) == 100
    assert Decimal(rows[0]["stock_value"]) == Decimal("2000.00")
    mv = client.get(f"{API}/inventory/movements", headers=owner).json()
    assert mv["total"] == 1 and mv["items"][0]["movement_type"] == "opening"


def test_cannot_receive_expired_or_conflicting_batch(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    r = client.post(
        f"{API}/inventory/stock-in",
        headers=owner,
        json={
            "location_id": loc,
            "medicine_id": med["id"],
            "quantity": "5",
            "batch": {"batch_number": "OLD", "expiry_date": "2020-01-01", "purchase_price": "1", "mrp": "2"},
        },
    )
    assert r.status_code == 422 and r.json()["code"] == "expired_on_receipt"
    stock_in(client, owner, loc, med["id"], 5, batch="X1", days=100)
    r = client.post(
        f"{API}/inventory/stock-in",
        headers=owner,
        json={
            "location_id": loc,
            "medicine_id": med["id"],
            "quantity": "5",
            "batch": {"batch_number": "X1", "expiry_date": "2099-01-01", "purchase_price": "1", "mrp": "2"},
        },
    )
    assert r.status_code == 409


def test_selling_price_above_mrp_rejected(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    r = client.post(
        f"{API}/inventory/stock-in",
        headers=owner,
        json={
            "location_id": loc,
            "medicine_id": med["id"],
            "quantity": "5",
            "batch": {
                "batch_number": "Z",
                "expiry_date": "2099-01-01",
                "purchase_price": "1",
                "mrp": "2",
                "selling_price": "3",
            },
        },
    )
    assert r.status_code == 422


def test_stock_out_fefo_and_insufficient(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    stock_in(client, owner, loc, med["id"], 10, batch="LATE", days=300)
    stock_in(client, owner, loc, med["id"], 10, batch="EARLY", days=60)
    r = client.post(
        f"{API}/inventory/stock-out",
        headers=owner,
        json={"location_id": loc, "medicine_id": med["id"], "quantity": "12", "reason": "Internal use"},
    )
    assert r.status_code == 201
    moves = r.json()
    assert [Decimal(m["quantity"]) for m in moves] == [Decimal(-10), Decimal(-2)]
    r = client.post(
        f"{API}/inventory/stock-out",
        headers=owner,
        json={"location_id": loc, "medicine_id": med["id"], "quantity": "9", "reason": "Too much"},
    )
    assert r.status_code == 422 and r.json()["code"] == "insufficient_stock"


def test_large_adjustment_needs_second_person(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    stock_in(client, owner, loc, med["id"], 1000, price="20")
    batch_id = client.get(f"{API}/batches", headers=owner).json()[0]["id"]
    # 300 units * 20 = 6000 > 5000 threshold -> pending
    r = client.post(
        f"{API}/inventory/adjustments",
        headers=owner,
        json={"location_id": loc, "batch_id": batch_id, "quantity_delta": "-300", "reason_code": "theft_loss"},
    )
    assert r.status_code == 201 and r.json()["status"] == "pending"
    adj_id = r.json()["id"]
    assert (
        client.post(f"{API}/inventory/adjustments/{adj_id}/decision", headers=owner, json={"approve": True}).status_code
        == 403
    )  # self-approval blocked
    manager = invite(client, owner, "mgr@demo.in", "branch_manager", loc)
    r = client.post(f"{API}/inventory/adjustments/{adj_id}/decision", headers=manager, json={"approve": True})
    assert r.status_code == 200 and r.json()["status"] == "applied"
    assert Decimal(client.get(f"{API}/inventory", headers=owner).json()[0]["on_hand"]) == 700
    # small adjustment applies immediately
    r = client.post(
        f"{API}/inventory/adjustments",
        headers=owner,
        json={"location_id": loc, "batch_id": batch_id, "quantity_delta": "-2", "reason_code": "damage"},
    )
    assert r.json()["status"] == "applied"


def test_transfer_between_branch_and_warehouse(client, owner, db):
    # Warehouses require the enterprise plan; upgrade the trial for this test.
    from sqlalchemy import select

    from app.modules.organization.models import OrganizationSubscription, SubscriptionPlan

    ent = db.execute(select(SubscriptionPlan).where(SubscriptionPlan.code == "enterprise")).scalar_one()
    sub = db.execute(select(OrganizationSubscription)).scalar_one()
    sub.plan_id = ent.id
    db.commit()
    loc = branch_id(client, owner)
    wh = client.post(
        f"{API}/locations", headers=owner, json={"kind": "warehouse", "code": "WH1", "name": "Central WH"}
    ).json()["id"]
    med = make_medicine(client, owner)
    stock_in(client, owner, wh, med["id"], 50)
    batch_id = client.get(f"{API}/batches", headers=owner).json()[0]["id"]
    r = client.post(
        f"{API}/inventory/transfers",
        headers=owner,
        json={"from_location_id": wh, "to_location_id": loc, "lines": [{"batch_id": batch_id, "quantity": "20"}]},
    )
    assert r.status_code == 201
    by_loc = {
        row["location_id"]: Decimal(row["on_hand"]) for row in client.get(f"{API}/inventory", headers=owner).json()
    }
    assert by_loc == {wh: 30, loc: 20}
    r = client.post(
        f"{API}/inventory/transfers",
        headers=owner,
        json={"from_location_id": wh, "to_location_id": loc, "lines": [{"batch_id": batch_id, "quantity": "31"}]},
    )
    assert r.status_code == 422
    # failed transfer left nothing behind
    by_loc = {
        row["location_id"]: Decimal(row["on_hand"]) for row in client.get(f"{API}/inventory", headers=owner).json()
    }
    assert by_loc == {wh: 30, loc: 20}


def test_quarantine_blocks_saleable_and_reconciliation(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    stock_in(client, owner, loc, med["id"], 40)
    batch_id = client.get(f"{API}/batches", headers=owner).json()[0]["id"]
    r = client.post(
        f"{API}/inventory/block",
        headers=owner,
        json={"location_id": loc, "batch_id": batch_id, "quantity": "5", "action": "damage", "reason": "Broken strips"},
    )
    assert r.status_code == 201
    row = client.get(f"{API}/inventory", headers=owner).json()[0]
    assert Decimal(row["saleable"]) == 35 and Decimal(row["blocked"]) == 5
    r = client.post(
        f"{API}/inventory/reconciliation",
        headers=owner,
        json={"location_id": loc, "lines": [{"batch_id": batch_id, "counted_quantity": "33"}]},
    )
    assert r.status_code == 201
    assert Decimal(r.json()["lines"][0]["difference"]) == -2


def test_expiring_and_recall_endpoints(client, owner):
    loc = branch_id(client, owner)
    med = make_medicine(client, owner)
    stock_in(client, owner, loc, med["id"], 10, batch="SOON", days=20)
    stock_in(client, owner, loc, med["id"], 10, batch="FAR", days=400)
    soon = client.get(f"{API}/batches/expiring?days=30", headers=owner).json()
    assert [b["batch_number"] for b in soon] == ["SOON"]
    far_id = next(b["id"] for b in client.get(f"{API}/batches", headers=owner).json() if b["batch_number"] == "FAR")
    r = client.post(f"{API}/batches/{far_id}/recall", headers=owner, json={"reason": "Manufacturer recall notice"})
    assert r.status_code == 200 and r.json()["status"] == "recalled" and r.json()["saleable"] is False
    notes = client.get(f"{API}/notifications", headers=owner).json()
    assert notes["total"] == 1 and notes["items"][0]["event_type"] == "batch_recall"


def test_branch_scoped_user_cannot_touch_other_branch(client, owner):
    loc = branch_id(client, owner)
    other = client.post(
        f"{API}/locations", headers=owner, json={"kind": "branch", "code": "BLR02", "name": "Koramangala"}
    ).json()["id"]
    med = make_medicine(client, owner)
    inv_mgr = invite(client, owner, "im@demo.in", "inventory_manager", loc)
    assert (
        client.post(
            f"{API}/inventory/stock-in",
            headers=inv_mgr,
            json={
                "location_id": other,
                "medicine_id": med["id"],
                "quantity": "5",
                "batch": {"batch_number": "Q", "expiry_date": "2099-01-01", "purchase_price": "1", "mrp": "2"},
            },
        ).status_code
        == 403
    )
    stock_in(client, owner, other, med["id"], 5)
    assert client.get(f"{API}/inventory", headers=inv_mgr).json() == []
    assert client.get(f"{API}/inventory?location_id={other}", headers=inv_mgr).status_code == 403

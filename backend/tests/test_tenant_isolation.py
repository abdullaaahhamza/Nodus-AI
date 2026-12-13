"""Two organisations must never see or touch each other's data, even with valid IDs."""

from __future__ import annotations

from tests.conftest import branch_id, register
from tests.helpers import API, make_medicine, sell, stock_in


def test_cross_tenant_access_is_denied(client):
    a = register(client, "a@one.in", "Org One")
    b = register(client, "b@two.in", "Org Two")
    loc_a, loc_b = branch_id(client, a), branch_id(client, b)
    med_a = make_medicine(client, a)
    stock_in(client, a, loc_a, med_a["id"], 10)
    sale_a = sell(
        client, a, loc_a, [{"medicine_id": med_a["id"], "quantity": "1"}], [{"method": "cash", "amount": "30"}]
    ).json()
    batch_a = client.get(f"{API}/batches", headers=a).json()[0]["id"]

    # Listing endpoints are scoped.
    assert client.get(f"{API}/medicines", headers=b).json()["total"] == 0
    assert client.get(f"{API}/inventory", headers=b).json() == []
    assert client.get(f"{API}/sales", headers=b).json()["total"] == 0
    assert client.get(f"{API}/batches", headers=b).json() == []
    assert client.get(f"{API}/inventory/movements", headers=b).json()["total"] == 0

    # Direct object access by ID is refused (404 -- existence is not revealed).
    assert client.get(f"{API}/medicines/{med_a['id']}", headers=b).status_code == 404
    assert client.get(f"{API}/sales/{sale_a['id']}", headers=b).status_code == 404
    assert client.get(f"{API}/sales/{sale_a['id']}/invoice.pdf", headers=b).status_code == 404
    assert client.post(f"{API}/batches/{batch_a}/recall", headers=b, json={"reason": "malicious"}).status_code == 404

    # Writing into another tenant's location or with another tenant's medicine is refused.
    assert (
        client.post(
            f"{API}/inventory/stock-in",
            headers=b,
            json={
                "location_id": loc_a,
                "medicine_id": med_a["id"],
                "quantity": "5",
                "batch": {"batch_number": "Z", "expiry_date": "2099-01-01", "purchase_price": "1", "mrp": "2"},
            },
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"{API}/inventory/stock-in",
            headers=b,
            json={
                "location_id": loc_b,
                "medicine_id": med_a["id"],
                "quantity": "5",
                "batch": {"batch_number": "Z", "expiry_date": "2099-01-01", "purchase_price": "1", "mrp": "2"},
            },
        ).status_code
        == 404
    )
    assert sell(client, b, loc_a, [{"medicine_id": med_a["id"], "quantity": "1"}]).status_code == 404
    assert client.patch(f"{API}/medicines/{med_a['id']}", headers=b, json={"brand_name": "pwned"}).status_code == 404

    # Users of org A are invisible to org B.
    users_a = client.get(f"{API}/users", headers=a).json()["items"]
    assert (
        client.post(f"{API}/users/{users_a[0]['id']}/status", headers=b, json={"status": "suspended"}).status_code
        == 404
    )
    assert client.get(f"{API}/audit-logs", headers=b).json()["total"] >= 1
    assert all(
        log["entity_id"] != sale_a["id"]
        for log in client.get(f"{API}/audit-logs?page_size=200", headers=b).json()["items"]
    )

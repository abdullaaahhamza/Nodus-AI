"""End-to-end: synthetic demo tenant -> forecast run -> stockout/expiry risk -> recommendations ->
anomalies -> dashboard. Uses a reduced catalogue/history to keep the test fast."""

from __future__ import annotations

from decimal import Decimal

from app.demo.seed import seed_demo
from tests.helpers import API


def _login(client, email="owner@nodus-demo.example.com"):
    r = client.post(f"{API}/auth/login", json={"email": email, "password": "Demo!Pass2026"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_demo_tenant_ml_pipeline(client, db):
    seed_demo(db, days=200, n_medicines=8, branches=2)
    db.commit()
    h = _login(client)

    dash = client.get(f"{API}/dashboard", headers=h).json()
    k = dash["kpis"]
    assert k["active_skus"] == 8 and k["period_invoices"] > 100 and Decimal(str(k["period_revenue"])) > 0
    assert Decimal(str(k["stock_value"])) > 0

    r = client.post(f"{API}/ai/forecast/run", headers=h, json={"use_global_model": True})
    assert r.status_code == 200, r.text
    run = r.json()
    assert run["series"] == 16 and run["trained_on_demo_data"] is True
    assert run["champion"] in run["validation"]
    assert run["test"][run["champion"]]["wape"] is not None

    fc = client.get(f"{API}/ai/forecast?horizon=30", headers=h).json()
    assert "items" in fc, fc
    assert len(fc["items"]) == 16 and fc["model_version"]
    item = fc["items"][0]
    assert Decimal(str(item["p10"])) <= Decimal(str(item["p50"])) <= Decimal(str(item["p90"]))

    so = client.get(f"{API}/ai/stockout-prediction", headers=h).json()["items"]
    assert len(so) == 16 and all(0 <= s["probability"] <= 1 for s in so)
    assert client.get(f"{API}/ai/expiry-risk?min_probability=0", headers=h).json()["items"]

    rec = client.post(f"{API}/ai/recommendations/run", headers=h, json={"budget_inr": "5000"}).json()
    assert Decimal(str(rec["estimated_spend"])) <= 5000
    recs = client.get(f"{API}/ai/recommendations", headers=h).json()
    assert all(Decimal(str(r_["recommended_qty"])) > 0 and r_["rationale"] for r_ in recs)

    an = client.post(f"{API}/ai/anomalies/run", headers=h).json()
    assert an["movements_scanned"] > 0

    models = client.get(f"{API}/ai/models", headers=h).json()
    assert models[0]["status"] == "champion" and models[0]["trained_on_demo_data"] is True

    # Pharmacist lacks ai:run
    ph = _login(client, "pharmacist@nodus-demo.example.com")
    assert client.post(f"{API}/ai/forecast/run", headers=ph).status_code == 403

    # Reports + export
    assert client.get(f"{API}/reports/sales?group_by=medicine", headers=h).json()
    csv = client.get(f"{API}/reports/export?report=inventory&fmt=csv", headers=h)
    assert csv.status_code == 200 and b"medicine_name" in csv.content
    xlsx = client.get(f"{API}/reports/export?report=sales&fmt=xlsx", headers=h)
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta

from app.integrations.email import outbox
from tests.conftest import PASSWORD

API = "/api/v1"


def make_medicine(client, h, brand="Dolo 650", generic="Paracetamol", **kw) -> dict:
    payload = {
        "brand_name": brand,
        "generic_name": generic,
        "strength": "650 mg",
        "dosage_form": "tablet",
        "manufacturer_name": "Micro Labs",
        "gst_rate": "12",
        "reorder_level": "10",
        **kw,
    }
    r = client.post(f"{API}/medicines", headers=h, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def stock_in(client, h, location_id, medicine_id, qty, batch="B1", days=365, mrp="30", price="20", sp=None) -> dict:
    r = client.post(
        f"{API}/inventory/stock-in",
        headers=h,
        json={
            "location_id": location_id,
            "medicine_id": medicine_id,
            "quantity": str(qty),
            "batch": {
                "batch_number": batch,
                "expiry_date": (date.today() + timedelta(days=days)).isoformat(),
                "purchase_price": price,
                "mrp": mrp,
                "selling_price": sp or mrp,
            },
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def sell(client, h, location_id, lines, payments=None, key=None, **extra):
    return client.post(
        f"{API}/sales",
        headers={**h, "Idempotency-Key": key or uuid.uuid4().hex},
        json={"location_id": location_id, "lines": lines, "payments": payments or [], **extra},
    )


def invite(client, h, email, role, location_id=None) -> dict:
    r = client.post(
        f"{API}/users",
        headers=h,
        json={"email": email, "full_name": "Test User", "roles": [{"role_code": role, "location_id": location_id}]},
    )
    assert r.status_code == 201, r.text
    token = re.search(r"token=([\w\-]+)", outbox[-1].body).group(1)
    client.post(f"{API}/auth/accept-invite", json={"token": token, "password": PASSWORD})
    tok = client.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD}).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}

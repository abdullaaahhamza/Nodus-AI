"""Scheduled jobs: expiry sweep marks expired batches and raises de-duplicated alerts; low-stock alerts."""

from __future__ import annotations

from app.workers import jobs
from tests.conftest import branch_id
from tests.helpers import API, make_medicine, stock_in


def test_expiry_sweep_and_low_stock(client, owner):
    h = owner
    loc = branch_id(client, h)
    med = make_medicine(client, h)
    stock_in(client, h, loc, med["id"], 10, batch="SOON", days=20)
    other = make_medicine(client, h, brand="Pan 40", generic="Pantoprazole")
    stock_in(client, h, loc, other["id"], 50, batch="LATER", days=400)

    out = jobs.expiry_sweep()
    (res,) = out.values()
    assert res == {"expired_marked": 0, "alerts_raised": 1}
    assert list(jobs.expiry_sweep().values())[0]["alerts_raised"] == 0  # de-duplicated

    notes = client.get(f"{API}/notifications", headers=h).json()
    items = notes["items"] if isinstance(notes, dict) else notes
    assert any("SOON" in n["title"] for n in items)

    low = list(jobs.low_stock_alerts().values())[0]
    assert "alerts_raised" in low

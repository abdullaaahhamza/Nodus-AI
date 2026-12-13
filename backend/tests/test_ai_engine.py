"""Model-quality gates on synthetic data with known structure. These check that the pipeline is correct
and leakage-free (e.g. the champion beats naive baselines on held-out data) -- not real-world accuracy."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
from ai_engine.anomaly_detection.detector import detect
from ai_engine.data.synthetic import generate_panel
from ai_engine.expiry.risk import BatchInput, batch_expiry_risk
from ai_engine.features.demand import build_panel, impute_censored
from ai_engine.forecasting.pipeline import run_forecast
from ai_engine.optimization.reorder import ItemInput, allocate_budget, plan_item
from ai_engine.stockout.risk import analytical_risk


def test_censoring_detected_and_imputed():
    sales, stock, _meta, series = generate_panel(n_series=5, days=200, seed=1)
    start = sales["date"].min()
    panel = impute_censored(build_panel(sales, stock, start, start + timedelta(days=199)))
    assert panel["censored"].any(), "stockout days should be flagged"
    cens = panel[panel["censored"]]
    assert (cens["demand"] >= cens["qty"]).all()


def test_forecast_tournament_beats_naive_on_holdout():
    sales, stock, meta, _ = generate_panel(n_series=20, days=420, seed=7)
    start = sales["date"].min()
    end = start + timedelta(days=419)
    res = run_forecast(sales, stock, meta, start, end)
    assert res.champion in res.validation
    champ = res.test[res.champion]
    naive = res.test["seasonal_naive_7"]
    assert champ["wape"] < naive["wape"], (res.champion, champ, naive)
    assert champ["mase"] < 1.0
    assert abs(champ["bias"]) < 0.25
    assert res.test_interval_coverage is None or 0.5 < res.test_interval_coverage <= 1.0
    f = next(iter(res.forecasts.values()))
    assert f[7]["p10"] <= f[7]["p50"] <= f[7]["p90"]
    assert f[90]["p50"] > f[30]["p50"] > f[7]["p50"]


def test_short_history_falls_back():
    d0 = date(2026, 1, 1)
    sales = pd.DataFrame([{"date": d0 + timedelta(days=i), "series_id": "A", "qty": 2.0} for i in range(20)])
    res = run_forecast(sales, None, {}, d0, d0 + timedelta(days=19))
    assert res.champion == "moving_average_28" and res.test == {}
    assert abs(res.forecasts["A"][7]["p50"] - 14.0) < 1e-6


def test_reorder_plan_and_budget():
    it = ItemInput(
        "A",
        mean_daily=10,
        sd_daily=3,
        lead_time_days=4,
        lead_time_sd=1,
        on_hand=30,
        on_order=0,
        unit_cost=20,
        moq=50,
        pack_multiple=10,
        shelf_life_days=365,
    )
    p = plan_item(it)
    assert p.reorder_point > 40 and p.recommended_qty >= 50 and p.recommended_qty % 10 == 0
    idle = plan_item(ItemInput("B", 1, 0.5, 3, 0, on_hand=500, on_order=0, unit_cost=5))
    assert idle.recommended_qty == 0
    items = {"A": it, "C": ItemInput("C", 5, 2, 4, 1, 0, 0, unit_cost=100, criticality=2.0)}
    plans = [p, plan_item(items["C"])]
    alloc = allocate_budget(plans, items, budget=3000)
    spend = sum(q * items[k].unit_cost for k, q in alloc.items())
    assert spend <= 3000 and alloc["C"] > 0


def test_stockout_and_expiry_risk():
    r = analytical_risk(stock=5, mean_daily=4, sd_daily=2, lead_time_days=3)
    assert r.level == "high" and r.days_until_stockout == 1.2
    assert analytical_risk(stock=500, mean_daily=4, sd_daily=2, lead_time_days=3).level == "low"
    risks = batch_expiry_risk([BatchInput("b1", 100, 20, 10), BatchInput("b2", 100, 400, 10)], mean_daily=2, sd_daily=1)
    by = {r.key: r for r in risks}
    assert by["b1"].probability > 0.9 and by["b1"].expected_unsold > 50
    assert by["b2"].probability < 0.5


def test_anomaly_detector_flags_injected_outlier():
    rng = np.random.default_rng(3)
    rows = []
    for i in range(300):
        rows.append(
            {
                "id": f"m{i}",
                "created_at": pd.Timestamp("2026-06-01 10:00", tz="Asia/Kolkata") + pd.Timedelta(hours=i),
                "location_id": "L1",
                "medicine_id": f"med{i % 10}",
                "movement_type": "adjustment_out",
                "quantity": -float(rng.integers(1, 4)),
                "unit_cost": 20.0,
                "created_by": f"u{i % 5}",
            }
        )
    rows.append(
        {
            "id": "BAD",
            "created_at": pd.Timestamp("2026-06-20 02:00", tz="Asia/Kolkata"),
            "location_id": "L1",
            "medicine_id": "med1",
            "movement_type": "adjustment_out",
            "quantity": -400.0,
            "unit_cost": 20.0,
            "created_by": "u9",
        }
    )
    flags = detect(pd.DataFrame(rows))
    assert any(f.movement_id == "BAD" for f in flags)
    assert len(flags) < 20

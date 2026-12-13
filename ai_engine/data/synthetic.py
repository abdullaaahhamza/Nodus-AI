"""Documented synthetic demand generator for development, tests and demos.

Every series is generated from an explicit, inspectable process so model behaviour can be checked:
    demand_t ~ NegBinomial(mean = base * weekly[dow] * season(month) * trend_t * promo_t, dispersion)
with optional stockout episodes in which *observed* sales are capped by available stock (censoring).

Data produced here is synthetic. It must never be presented as real pharmacy data, and model metrics
computed on it are not evidence of real-world accuracy (see docs/08-ai-ml.md, "Data strategy").
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd

WEEKLY = np.array([1.05, 1.0, 1.0, 1.0, 1.05, 1.15, 0.75])  # Mon..Sun (many pharmacies are slower on Sunday)

PROFILES = {
    # name: (base daily units, monsoon multiplier, winter multiplier, dispersion)
    "chronic": (6.0, 1.0, 1.0, 20.0),  # antidiabetics, antihypertensives: steady
    "respiratory": (3.0, 1.6, 1.4, 4.0),  # cough/cold: seasonal
    "antimalarial": (1.2, 2.5, 0.8, 2.0),  # monsoon-driven
    "acute": (4.0, 1.2, 1.1, 5.0),  # analgesics, antipyretics
    "slow": (0.25, 1.0, 1.0, 1.0),  # intermittent / slow movers
}


@dataclass
class SyntheticSeries:
    series_id: str
    profile: str
    demand: np.ndarray  # true (latent) demand
    sales: np.ndarray  # observed sales (censored by stock)
    stock_end: np.ndarray  # end-of-day saleable stock


def _season(d: date, monsoon: float, winter: float) -> float:
    if d.month in (6, 7, 8, 9):
        return monsoon
    if d.month in (11, 12, 1, 2):
        return winter
    return 1.0


def generate_series(
    series_id: str,
    profile: str,
    start: date,
    days: int,
    rng: np.random.Generator,
    scale: float = 1.0,
    simulate_stock: bool = True,
    lead_time: int = 3,
) -> SyntheticSeries:
    base, monsoon, winter, k = PROFILES[profile]
    base *= scale
    trend = 1 + rng.normal(0.0, 0.0008) * np.arange(days)
    dates = [start + timedelta(days=i) for i in range(days)]
    mean = np.array([base * WEEKLY[d.weekday()] * _season(d, monsoon, winter) for d in dates]) * trend
    p = k / (k + mean)
    demand = rng.negative_binomial(k, p).astype(float)

    if not simulate_stock:
        return SyntheticSeries(series_id, profile, demand, demand.copy(), np.full(days, np.nan))
    # (s, S) replenishment with occasional supplier delays -> realistic stockout episodes.
    s_level, S_level = base * (lead_time + 2), base * (lead_time + 14)
    stock, pipeline = S_level, []  # pipeline of (arrival_day, qty)
    sales, stock_end = np.zeros(days), np.zeros(days)
    for t in range(days):
        stock += sum(q for (a, q) in pipeline if a == t)
        pipeline = [(a, q) for (a, q) in pipeline if a > t]
        sold = min(stock, demand[t])
        sales[t], stock = sold, stock - sold
        stock_end[t] = stock
        if stock <= s_level and not pipeline:
            delay = lead_time + (rng.integers(3, 10) if rng.random() < 0.12 else 0)
            pipeline.append((t + delay, round(S_level - stock)))
    return SyntheticSeries(series_id, profile, demand, sales, stock_end)


def generate_panel(
    n_series: int = 30, days: int = 540, start: date | None = None, seed: int = 2026
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, dict], list[SyntheticSeries]]:
    rng = np.random.default_rng(seed)
    start = start or date.today() - timedelta(days=days)
    names = list(PROFILES)
    sales_rows, stock_rows, meta, all_series = [], [], {}, []
    for i in range(n_series):
        profile = names[i % len(names)]
        sid = f"S{i:03d}"
        s = generate_series(sid, profile, start, days, rng, scale=float(rng.uniform(0.6, 1.6)))
        all_series.append(s)
        meta[sid] = {"category_code": names.index(profile), "location_code": i % 2}
        for t in range(days):
            d = start + timedelta(days=t)
            if s.sales[t] > 0:
                sales_rows.append({"date": d, "series_id": sid, "qty": s.sales[t]})
            stock_rows.append({"date": d, "series_id": sid, "stock_end": s.stock_end[t]})
    return pd.DataFrame(sales_rows), pd.DataFrame(stock_rows), meta, all_series

"""Daily demand panel construction, stockout (censoring) detection and feature engineering.

Input contract (pure data, no DB access):
  sales:  DataFrame[date, series_id, qty]            net units sold per day
  stock:  DataFrame[date, series_id, stock_end]      saleable units at end of day (optional)
  meta:   DataFrame[series_id, location, medicine, category]
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

# National holidays with fixed dates. Festival dates (Diwali, Holi, Eid...) move every year and are
# expected via the organisation's holiday calendar (`extra_holidays`).
FIXED_NATIONAL_HOLIDAYS = {(1, 26), (8, 15), (10, 2)}


def build_panel(sales: pd.DataFrame, stock: pd.DataFrame | None, start: date, end: date) -> pd.DataFrame:
    """Dense daily panel with zero-filled sales and a `censored` flag for stockout days."""
    days = pd.date_range(start, end, freq="D")
    series = sales["series_id"].unique() if len(sales) else np.array([])
    if stock is not None and len(stock):
        series = np.union1d(series, stock["series_id"].unique())
    idx = pd.MultiIndex.from_product([series, days], names=["series_id", "date"])
    panel = pd.DataFrame(index=idx).reset_index()
    if len(sales):
        s = sales.copy()
        s["date"] = pd.to_datetime(s["date"])
        s = s.groupby(["series_id", "date"], as_index=False)["qty"].sum()
        panel = panel.merge(s, on=["series_id", "date"], how="left")
    else:
        panel["qty"] = 0.0
    panel["qty"] = panel["qty"].fillna(0.0).astype(float)

    if stock is not None and len(stock):
        st = stock.copy()
        st["date"] = pd.to_datetime(st["date"])
        panel = panel.merge(st[["series_id", "date", "stock_end"]], on=["series_id", "date"], how="left")
        panel["stock_end"] = panel.groupby("series_id")["stock_end"].ffill()
        # A day is censored when the shelf was empty at day end: observed sales understate demand.
        # Also censor days before the item was ever stocked (no availability at all).
        first_stocked = panel[panel["stock_end"] > 0].groupby("series_id")["date"].min()
        panel["first_stocked"] = panel["series_id"].map(first_stocked)
        panel["censored"] = (panel["stock_end"].fillna(0) <= 0) | (panel["date"] < panel["first_stocked"])
        panel = panel.drop(columns=["first_stocked"])
    else:
        panel["stock_end"] = np.nan
        panel["censored"] = False
    return panel.sort_values(["series_id", "date"]).reset_index(drop=True)


def impute_censored(panel: pd.DataFrame, window: int = 28) -> pd.DataFrame:
    """Training target `demand`: observed qty on uncensored days; on censored days the trailing median of
    uncensored days (a conservative lower-bound estimate of lost demand)."""
    out = panel.copy()
    observed = out["qty"].where(~out["censored"])
    med = observed.groupby(out["series_id"]).transform(lambda s: s.rolling(window, min_periods=5).median())
    fallback = observed.groupby(out["series_id"]).transform("median")
    est = med.fillna(fallback).fillna(0.0)
    out["demand"] = np.where(out["censored"], np.maximum(out["qty"], est), out["qty"])
    return out


def calendar_features(dates: pd.Series, extra_holidays: set[date] | None = None) -> pd.DataFrame:
    d = pd.to_datetime(dates)
    extra = {pd.Timestamp(x) for x in (extra_holidays or set())}
    return pd.DataFrame(
        {
            "dow": d.dt.dayofweek.astype(int),
            "month": d.dt.month.astype(int),
            "dom": d.dt.day.astype(int),
            "is_weekend": (d.dt.dayofweek >= 5).astype(int),
            "is_holiday": [int((x.month, x.day) in FIXED_NATIONAL_HOLIDAYS or x in extra) for x in d],
            # Indian monsoon season (Jun-Sep) drives respiratory / vector-borne demand.
            "is_monsoon": d.dt.month.isin([6, 7, 8, 9]).astype(int),
            "is_winter": d.dt.month.isin([11, 12, 1, 2]).astype(int),
        },
        index=dates.index,
    )

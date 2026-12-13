"""Forecast tournament with time-based validation, held-out test evaluation and final refit.

Timeline (T = last observed day):
    [ ... train ... | validation (28d) | test (28d) ]
  1. Every candidate is fit on data before the validation window and scored on it -> champion chosen.
  2. Every candidate is refit on data before the test window and scored on it -> reported metrics
     (the champion was chosen without seeing the test window: no leakage).
  3. The champion is refit on all data and produces the forward forecast.
Censored (stockout) days are excluded from scoring and imputed in training targets.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from ai_engine.evaluation.metrics import all_metrics, coverage
from ai_engine.features.demand import build_panel, impute_censored
from ai_engine.forecasting.models import GlobalLightGBM, HoltWinters, MovingAverage, SeasonalNaive, SeriesForecast

WINDOW = 28
HORIZONS = (7, 14, 30, 60, 90)
MIN_HISTORY = 3 * WINDOW + 28  # enough to train before validation + test


@dataclass
class ForecastResult:
    champion: str
    validation: dict[str, dict]
    test: dict[str, dict]
    test_interval_coverage: float | None
    forecasts: dict[str, dict]  # series_id -> {horizon: {p10,p50,p90}, daily:[...], algorithm, factors, censored_days}
    data_summary: dict
    params: dict = field(default_factory=dict)
    duration_s: float = 0.0


def _stat_forecasts(model, series: dict[str, np.ndarray], cut: int, horizon: int) -> dict[str, SeriesForecast]:
    return {sid: model.forecast(y[:cut], horizon) for sid, y in series.items()}


def _lgb_forecasts(series, dates, meta, cut, horizon, extra_holidays) -> dict[str, SeriesForecast]:
    trunc = {sid: y[:cut] for sid, y in series.items()}
    model = GlobalLightGBM(horizon=horizon).fit(trunc, dates[:cut], meta, extra_holidays)
    return model.predict(trunc, dates[:cut], meta, horizon, extra_holidays)


def _score(
    preds: dict[str, SeriesForecast],
    observed: dict[str, np.ndarray],
    censored: dict[str, np.ndarray],
    start: int,
    scales: dict[str, float],
) -> tuple[dict, float | None]:
    ys, ps, lo, hi, sc = [], [], [], [], []
    for sid, f in preds.items():
        y = observed[sid][start : start + WINDOW]
        mask = ~censored[sid][start : start + WINDOW]
        (
            ys.append(y[mask]),
            ps.append(f.p50[:WINDOW][mask]),
            lo.append(f.p10[:WINDOW][mask]),
            hi.append(f.p90[:WINDOW][mask]),
        )
        sc.append(scales.get(sid, np.nan))
    if not ys:
        return {}, None
    y, p = np.concatenate(ys), np.concatenate(ps)
    scale = float(np.nanmean(sc)) if sc else float("nan")
    return all_metrics(y, p, scale), coverage(y, np.concatenate(lo), np.concatenate(hi))


def _seasonal_naive_scale(y: np.ndarray) -> float:
    return float(np.mean(np.abs(y[7:] - y[:-7]))) if len(y) > 14 else float("nan")


def run_forecast(
    sales: pd.DataFrame,
    stock: pd.DataFrame | None,
    meta: dict[str, dict],
    start: date,
    end: date,
    extra_holidays: set[date] | None = None,
    use_global_model: bool = True,
) -> ForecastResult:
    t0 = time.perf_counter()
    panel = impute_censored(build_panel(sales, stock, start, end))
    dates = pd.DatetimeIndex(sorted(panel["date"].unique()))
    n = len(dates)
    series = {sid: g["demand"].to_numpy(float) for sid, g in panel.groupby("series_id")}
    observed = {sid: g["qty"].to_numpy(float) for sid, g in panel.groupby("series_id")}
    censored = {sid: g["censored"].to_numpy(bool) for sid, g in panel.groupby("series_id")}
    summary = {
        "series": len(series),
        "days": n,
        "start": str(start),
        "end": str(end),
        "censored_day_share": round(float(panel["censored"].mean()), 4) if len(panel) else 0.0,
        "total_units": float(panel["qty"].sum()),
    }
    if not series:
        return ForecastResult("none", {}, {}, None, {}, summary)

    candidates: dict[str, object] = {
        "seasonal_naive_7": SeasonalNaive(),
        "moving_average_28": MovingAverage(28),
        "holt_winters_additive_7": HoltWinters(),
    }
    validation, test, test_cov = {}, {}, None
    champion = "moving_average_28"
    if n >= MIN_HISTORY:
        val_start, test_start = n - 2 * WINDOW, n - WINDOW
        scales = {sid: _seasonal_naive_scale(y[:val_start]) for sid, y in observed.items()}
        val_preds = {name: _stat_forecasts(m, series, val_start, WINDOW) for name, m in candidates.items()}
        if use_global_model:
            try:
                val_preds["lightgbm_global_quantile"] = _lgb_forecasts(
                    series, dates, meta, val_start, WINDOW, extra_holidays
                )
            except ValueError:
                pass
        for name, preds in val_preds.items():
            validation[name], _ = _score(preds, observed, censored, val_start, scales)
        champion = min(
            validation,
            key=lambda k: (
                validation[k].get("wape", np.inf) if not np.isnan(validation[k].get("wape", np.nan)) else np.inf
            ),
        )
        scales_t = {sid: _seasonal_naive_scale(y[:test_start]) for sid, y in observed.items()}
        for name in val_preds:
            if name == "lightgbm_global_quantile":
                preds = _lgb_forecasts(series, dates, meta, test_start, WINDOW, extra_holidays)
            else:
                preds = _stat_forecasts(candidates[name], series, test_start, WINDOW)
            test[name], cov = _score(preds, observed, censored, test_start, scales_t)
            if name == champion:
                test_cov = cov

    horizon = max(HORIZONS)
    if champion == "lightgbm_global_quantile":
        model = GlobalLightGBM(horizon=horizon).fit(series, dates, meta, extra_holidays)
        final = model.predict(series, dates, meta, horizon, extra_holidays)
        params = {"lightgbm_training_rows": model.training_rows}
    else:
        final = _stat_forecasts(candidates[champion], series, n, horizon)
        params = {}
    # Series too short for the champion fall back to a moving average and say so.
    forecasts = {}
    for sid, y in series.items():
        f = final.get(sid)
        hist_days = int(np.argmax(observed[sid] > 0)) if (observed[sid] > 0).any() else n
        if f is None or n - hist_days < WINDOW:
            f = MovingAverage(28).forecast(y, horizon)
            f.factors["note"] = "short history: moving-average fallback"
        forecasts[sid] = _summarise(f, censored[sid])
    return ForecastResult(
        champion=champion,
        validation=validation,
        test=test,
        test_interval_coverage=test_cov,
        forecasts=forecasts,
        data_summary=summary,
        params=params,
        duration_s=round(time.perf_counter() - t0, 2),
    )


def _summarise(f: SeriesForecast, censored: np.ndarray) -> dict:
    z = 1.2816
    sigma_daily = np.maximum(0, (f.p90 - f.p10) / (2 * z))
    out = {
        "algorithm": f.algorithm,
        "factors": f.factors,
        "daily": [round(float(x), 3) for x in f.p50],
        "censored_days_last_90": int(censored[-90:].sum()),
    }
    for h in HORIZONS:
        p50 = float(f.p50[:h].sum())
        # Aggregating daily intervals assuming independent daily errors (documented approximation).
        sd = float(np.sqrt((sigma_daily[:h] ** 2).sum()))
        out[h] = {"p50": round(p50, 3), "p10": round(max(0.0, p50 - z * sd), 3), "p90": round(p50 + z * sd, 3)}
    return out

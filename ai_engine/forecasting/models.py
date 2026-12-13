"""Candidate forecasters. Each exposes fit(history) / predict(horizon) returning daily P50 and a residual
scale used for intervals. The global LightGBM model is trained across all series at once."""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ai_engine.features.demand import calendar_features


@dataclass
class SeriesForecast:
    p50: np.ndarray
    p10: np.ndarray
    p90: np.ndarray
    algorithm: str
    factors: dict = field(default_factory=dict)


def _interval(p50: np.ndarray, sigma: float) -> tuple[np.ndarray, np.ndarray]:
    z = 1.2816  # 80% central interval
    return np.maximum(0, p50 - z * sigma), p50 + z * sigma


class SeasonalNaive:
    name = "seasonal_naive_7"

    def forecast(self, y: np.ndarray, horizon: int) -> SeriesForecast:
        season = y[-7:] if len(y) >= 7 else np.full(7, y.mean() if len(y) else 0.0)
        p50 = np.resize(season, horizon).astype(float)
        resid = y[7:] - y[:-7] if len(y) > 14 else y - y.mean()
        lo, hi = _interval(p50, float(np.std(resid)) if len(resid) else 0.0)
        return SeriesForecast(p50, lo, hi, self.name)


class MovingAverage:
    def __init__(self, window: int = 28):
        self.window = window
        self.name = f"moving_average_{window}"

    def forecast(self, y: np.ndarray, horizon: int) -> SeriesForecast:
        tail = y[-self.window :] if len(y) else np.array([0.0])
        p50 = np.full(horizon, float(tail.mean()))
        lo, hi = _interval(p50, float(tail.std()))
        return SeriesForecast(p50, lo, hi, self.name, {"window_mean": round(float(tail.mean()), 3)})


class HoltWinters:
    name = "holt_winters_additive_7"

    def forecast(self, y: np.ndarray, horizon: int) -> SeriesForecast:
        if len(y) < 28 or np.all(y == y[0]):
            return MovingAverage(28).forecast(y, horizon)
        from statsmodels.tsa.holtwinters import ExponentialSmoothing

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            model = ExponentialSmoothing(
                y, trend="add", damped_trend=True, seasonal="add", seasonal_periods=7, initialization_method="estimated"
            ).fit()
        p50 = np.maximum(0, model.forecast(horizon))
        sigma = float(np.std(model.resid))
        lo, hi = _interval(p50, sigma)
        return SeriesForecast(
            p50, lo, hi, self.name, {"trend_per_day": round(float(model.params.get("smoothing_trend") or 0), 4)}
        )


# ---------------------------------------------------------------------------- global LightGBM


FEATURES = [
    "k",
    "dow",
    "month",
    "dom",
    "is_weekend",
    "is_holiday",
    "is_monsoon",
    "is_winter",
    "mean_7",
    "mean_28",
    "mean_91",
    "std_28",
    "zero_share_28",
    "same_dow_mean_4",
    "series_mean",
    "category_code",
    "location_code",
]


def _origin_features(y: np.ndarray, origin_date: pd.Timestamp) -> dict:
    """Features available at the forecast origin (only data <= origin: no leakage)."""
    tail = lambda n: y[-n:] if len(y) >= 1 else np.array([0.0])  # noqa: E731
    same_dow = y[-28:][::-1][6::7] if len(y) >= 7 else np.array([0.0])  # last 4 same-weekday values
    return {
        "mean_7": float(tail(7).mean()),
        "mean_28": float(tail(28).mean()),
        "mean_91": float(tail(91).mean()),
        "std_28": float(tail(28).std()),
        "zero_share_28": float((tail(28) == 0).mean()),
        "same_dow_mean_4": float(same_dow.mean()) if len(same_dow) else 0.0,
        "series_mean": float(y.mean()) if len(y) else 0.0,
    }


def make_direct_rows(
    series: dict[str, np.ndarray],
    dates: pd.DatetimeIndex,
    meta: dict[str, dict],
    origins: list[int],
    horizon: int,
    with_target: bool,
    extra_holidays=None,
) -> pd.DataFrame:
    """Rows for direct multi-horizon training: for origin index t and k=1..H, features at t, target y[t+k]."""
    rows = []
    for sid, y in series.items():
        m = meta.get(sid, {})
        for t in origins:
            if t < 28:
                continue
            base = _origin_features(y[: t + 1], dates[t])
            for k in range(1, horizon + 1):
                idx = t + k
                if with_target and idx >= len(y):
                    break
                rows.append(
                    {
                        "series_id": sid,
                        "origin": t,
                        "k": k,
                        "target_date": dates[t] + pd.Timedelta(days=k),
                        "y": float(y[idx]) if with_target else np.nan,
                        "category_code": m.get("category_code", -1),
                        "location_code": m.get("location_code", -1),
                        **base,
                    }
                )
    df = pd.DataFrame(rows)
    if len(df):
        cal = calendar_features(df["target_date"], extra_holidays)
        df = pd.concat([df, cal], axis=1)
    return df


class GlobalLightGBM:
    name = "lightgbm_global_quantile"

    def __init__(self, horizon: int = 90, origin_step: int = 14, lookback_days: int = 270, seed: int = 42):
        self.horizon, self.origin_step, self.lookback_days, self.seed = horizon, origin_step, lookback_days, seed
        self.models: dict[float, object] = {}
        self.feature_importance: dict[str, float] = {}

    def fit(
        self, series: dict[str, np.ndarray], dates: pd.DatetimeIndex, meta: dict[str, dict], extra_holidays=None
    ) -> GlobalLightGBM:
        import lightgbm as lgb

        n = len(dates)
        first = max(28, n - self.lookback_days)
        origins = list(range(n - 1 - self.horizon, first - 1, -self.origin_step))
        # also short-horizon origins near the end so recent behaviour is learned
        origins += [n - 1 - k for k in (7, 14, 28) if n - 1 - k >= 28]
        df = make_direct_rows(series, dates, meta, sorted(set(origins)), self.horizon, True, extra_holidays)
        if len(df) < 200:
            raise ValueError("not enough history for the global model")
        X, y = df[FEATURES], df["y"]
        params = dict(
            n_estimators=300,
            learning_rate=0.05,
            num_leaves=31,
            min_child_samples=20,
            subsample=0.9,
            subsample_freq=1,
            colsample_bytree=0.9,
            random_state=self.seed,
            verbose=-1,
        )
        for alpha in (0.1, 0.5, 0.9):
            model = lgb.LGBMRegressor(objective="quantile", alpha=alpha, **params)
            model.fit(X, y)
            self.models[alpha] = model
        imp = self.models[0.5].feature_importances_
        total = float(imp.sum()) or 1.0
        self.feature_importance = {
            f: round(float(v) / total, 4) for f, v in sorted(zip(FEATURES, imp, strict=True), key=lambda kv: -kv[1])
        }
        self.training_rows = len(df)
        return self

    def predict(
        self,
        series: dict[str, np.ndarray],
        dates: pd.DatetimeIndex,
        meta: dict[str, dict],
        horizon: int,
        extra_holidays=None,
    ) -> dict[str, SeriesForecast]:
        t = len(dates) - 1
        df = make_direct_rows(series, dates, meta, [t], horizon, False, extra_holidays)
        out: dict[str, SeriesForecast] = {}
        if not len(df):
            return out
        preds = {a: np.maximum(0, m.predict(df[FEATURES])) for a, m in self.models.items()}
        df = df.assign(p10=preds[0.1], p50=preds[0.5], p90=preds[0.9])
        top = dict(list(self.feature_importance.items())[:5])
        for sid, g in df.groupby("series_id"):
            g = g.sort_values("k")
            p10 = np.minimum(g["p10"].to_numpy(), g["p50"].to_numpy())
            p90 = np.maximum(g["p90"].to_numpy(), g["p50"].to_numpy())
            out[sid] = SeriesForecast(g["p50"].to_numpy(), p10, p90, self.name, {"top_features": top})
        return out

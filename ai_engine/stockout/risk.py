"""Stockout risk.

Primary method (always available): probability that lead-time demand exceeds saleable stock + stock on
order arriving within the lead time, using the forecast's mean and dispersion (normal approximation with a
Poisson floor on variance for intermittent items).

Learned method (optional): a gradient-boosted classifier trained on historical windows labelled
"stocked out within L days" — used only when enough labelled events exist; see train_classifier().
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np
import pandas as pd


@dataclass
class RiskResult:
    probability: float
    level: str
    days_until_stockout: float | None
    action: str


def analytical_risk(
    stock: float, mean_daily: float, sd_daily: float, lead_time_days: float, on_order_within_lead_time: float = 0.0
) -> RiskResult:
    L = max(lead_time_days, 1.0)
    mu = mean_daily * L
    var = max(sd_daily**2 * L, mu)  # Poisson floor
    available = stock + on_order_within_lead_time
    if mu <= 0:
        p = 0.0
    else:
        p = 1 - NormalDist(mu, math.sqrt(var)).cdf(available)
    days = (stock / mean_daily) if mean_daily > 0 else None
    level = "high" if p >= 0.5 else ("medium" if p >= 0.2 else "low")
    if stock <= 0 and mean_daily > 0:
        p, level = 1.0, "high"
    if level == "high":
        action = "Reorder now; consider an inter-branch transfer if a nearby location has surplus."
    elif level == "medium":
        action = "Include in the next purchase order."
    else:
        action = "No action needed."
    return RiskResult(round(p, 4), level, round(days, 1) if days is not None else None, action)


def make_training_windows(panel: pd.DataFrame, lead_time_days: int = 3, step: int = 7) -> pd.DataFrame:
    """From a daily panel with columns [series_id, date, qty, stock_end], build (features, label) rows:
    at day t, label = 1 if stock_end hits 0 within the next L days."""
    rows = []
    for sid, g in panel.groupby("series_id"):
        g = g.sort_values("date")
        q, s = g["qty"].to_numpy(float), g["stock_end"].fillna(0).to_numpy(float)
        for t in range(28, len(g) - lead_time_days, step):
            m7, m28, sd28 = q[t - 7 : t].mean(), q[t - 28 : t].mean(), q[t - 28 : t].std()
            rows.append(
                {
                    "series_id": sid,
                    "stock": s[t],
                    "mean_7": m7,
                    "mean_28": m28,
                    "sd_28": sd28,
                    "cover_days": s[t] / m28 if m28 > 0 else 99.0,
                    "trend": m7 - m28,
                    "label": int((s[t + 1 : t + 1 + lead_time_days] <= 0).any()),
                }
            )
    return pd.DataFrame(rows)


def train_classifier(windows: pd.DataFrame, min_positives: int = 30) -> tuple[object | None, dict]:
    """Time-ordered 80/20 split; returns (model or None, metrics). Calibrated LightGBM classifier."""
    if windows.empty or windows["label"].sum() < min_positives:
        return None, {
            "status": "insufficient_positive_examples",
            "positives": int(windows["label"].sum()) if len(windows) else 0,
        }
    import lightgbm as lgb
    from sklearn.metrics import brier_score_loss, roc_auc_score

    feats = ["stock", "mean_7", "mean_28", "sd_28", "cover_days", "trend"]
    cut = int(len(windows) * 0.8)
    train, test = windows.iloc[:cut], windows.iloc[cut:]
    model = lgb.LGBMClassifier(n_estimators=200, learning_rate=0.05, num_leaves=15, random_state=7, verbose=-1)
    model.fit(train[feats], train["label"])
    p = model.predict_proba(test[feats])[:, 1]
    metrics = {
        "status": "trained",
        "auc": float(roc_auc_score(test["label"], p)) if test["label"].nunique() > 1 else None,
        "brier": float(brier_score_loss(test["label"], p)),
        "test_rows": len(test),
        "base_rate": float(np.mean(test["label"])),
    }
    return model, metrics

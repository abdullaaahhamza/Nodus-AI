"""Forecast accuracy metrics. All take aligned 1-D arrays of actuals and predictions."""

from __future__ import annotations

import numpy as np


def mae(y: np.ndarray, p: np.ndarray) -> float:
    return float(np.mean(np.abs(y - p))) if len(y) else float("nan")


def rmse(y: np.ndarray, p: np.ndarray) -> float:
    return float(np.sqrt(np.mean((y - p) ** 2))) if len(y) else float("nan")


def wape(y: np.ndarray, p: np.ndarray) -> float:
    """Weighted absolute percentage error = sum|e| / sum|y|. Robust to zero-demand days."""
    denom = float(np.sum(np.abs(y)))
    return float(np.sum(np.abs(y - p)) / denom) if denom > 0 else float("nan")


def bias(y: np.ndarray, p: np.ndarray) -> float:
    """Signed forecast bias relative to actual volume (>0 means over-forecasting)."""
    denom = float(np.sum(np.abs(y)))
    return float(np.sum(p - y) / denom) if denom > 0 else float("nan")


def mase(y: np.ndarray, p: np.ndarray, scale: float) -> float:
    """MAE scaled by the in-sample MAE of a seasonal-naive forecast (m=7). <1 beats seasonal naive."""
    return float(mae(y, p) / scale) if scale and scale > 0 else float("nan")


def coverage(y: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> float:
    """Share of actuals inside the [lo, hi] prediction interval (calibration check)."""
    return float(np.mean((y >= lo) & (y <= hi))) if len(y) else float("nan")


def all_metrics(y: np.ndarray, p: np.ndarray, scale: float) -> dict[str, float]:
    return {"mae": mae(y, p), "rmse": rmse(y, p), "wape": wape(y, p), "mase": mase(y, p, scale), "bias": bias(y, p)}

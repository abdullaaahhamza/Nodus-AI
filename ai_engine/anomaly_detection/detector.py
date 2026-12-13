"""Inventory anomaly detection: Isolation Forest over movement features + explicit rule checks.

The output *flags* records for human review. It never concludes wrongdoing; explanations describe what is
statistically unusual and why.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

NEGATIVE_TYPES = {"adjustment_out", "damage", "reconciliation", "issue", "expiry_writeoff"}


@dataclass
class Flag:
    movement_id: str
    category: str
    score: float
    explanation: str
    evidence: dict


def detect(movements: pd.DataFrame, contamination: float = 0.02, seed: int = 11) -> list[Flag]:
    """movements: [id, created_at, location_id, medicine_id, movement_type, quantity, unit_cost, created_by]."""
    if movements.empty:
        return []
    df = movements.copy()
    df["created_at"] = pd.to_datetime(df["created_at"], utc=True)
    df["value"] = df["quantity"].astype(float).abs() * df["unit_cost"].astype(float)
    df["hour"] = df["created_at"].dt.tz_convert("Asia/Kolkata").dt.hour
    df["is_negative_manual"] = df["movement_type"].isin(NEGATIVE_TYPES) & (df["quantity"].astype(float) < 0)
    # Typical size of this movement type for this medicine (robust z-score).
    grp = df.groupby(["medicine_id", "movement_type"])["value"]
    med = grp.transform("median")
    mad = grp.transform(lambda s: (s - s.median()).abs().median()).replace(0, np.nan)
    df["robust_z"] = ((df["value"] - med) / (1.4826 * mad)).fillna(0.0)
    user_counts = df[df["is_negative_manual"]].groupby("created_by").size()
    df["user_neg_count"] = df["created_by"].map(user_counts).fillna(0)

    flags: list[Flag] = []
    manual = df[df["movement_type"].isin(NEGATIVE_TYPES | {"adjustment_in", "sale_return"})]
    if len(manual) >= 20:
        from sklearn.ensemble import IsolationForest

        X = manual[["value", "hour", "robust_z", "user_neg_count"]].to_numpy(float)
        X = np.column_stack([X, manual["is_negative_manual"].astype(int)])
        iso = IsolationForest(n_estimators=200, contamination=contamination, random_state=seed).fit(X)
        scores = -iso.score_samples(X)
        preds = iso.predict(X)
        thresholds = np.quantile(scores, 0.9)
        for (_, row), s, pr in zip(manual.iterrows(), scores, preds, strict=True):
            if pr == -1 and s >= thresholds:
                reasons = []
                if row["robust_z"] > 3:
                    reasons.append(
                        f"value ₹{row['value']:.0f} is {row['robust_z']:.1f} robust SDs above typical "
                        f"{row['movement_type']} for this item"
                    )
                if row["hour"] < 7 or row["hour"] >= 23:
                    reasons.append(f"recorded at {int(row['hour']):02d}:00 IST, outside usual hours")
                if row["user_neg_count"] > manual["user_neg_count"].median() * 3:
                    reasons.append("the recording user has many more stock reductions than peers")
                flags.append(
                    Flag(
                        str(row["id"]),
                        _category(row),
                        round(float(s), 4),
                        "Statistically unusual movement"
                        + (": " + "; ".join(reasons) if reasons else "")
                        + ". Review the supporting document before drawing conclusions.",
                        {
                            "movement_type": row["movement_type"],
                            "quantity": float(row["quantity"]),
                            "value": round(float(row["value"]), 2),
                            "hour_ist": int(row["hour"]),
                        },
                    )
                )
    # Rule: large single-shot reductions regardless of model (works with little data).
    for _, row in df[df["is_negative_manual"] & (df["robust_z"] > 6) & (df["value"] > 2000)].iterrows():
        if not any(f.movement_id == str(row["id"]) for f in flags):
            flags.append(
                Flag(
                    str(row["id"]),
                    _category(row),
                    1.0,
                    f"Reduction worth ₹{row['value']:.0f} is far above this item's typical "
                    f"{row['movement_type']} size. Review for data-entry error or loss.",
                    {"movement_type": row["movement_type"], "value": round(float(row["value"]), 2)},
                )
            )
    return flags


def _category(row) -> str:  # noqa: ANN001
    t = row["movement_type"]
    if t in ("adjustment_out", "reconciliation"):
        return "unusual_stock_reduction"
    if t == "sale_return":
        return "unusual_return"
    if t == "damage":
        return "unusual_damage"
    return "unusual_movement"

"""Batch-level expiry risk.

Demand before a batch expires is consumed FEFO across that location's batches, so a batch only receives
the demand left over after earlier-expiring batches are used up. Expected unsold quantity and the
probability of any units remaining unsold at expiry follow from the forecast mean/dispersion.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist


@dataclass
class BatchInput:
    key: str
    quantity: float
    days_to_expiry: int
    unit_cost: float


@dataclass
class BatchRisk:
    key: str
    expected_unsold: float
    probability: float
    value_at_risk: float
    action: str


def batch_expiry_risk(
    batches: list[BatchInput], mean_daily: float, sd_daily: float, sell_buffer_days: int = 0
) -> list[BatchRisk]:
    """`sell_buffer_days`: many retailers stop selling N days before expiry (configurable policy)."""
    out = []
    consumed_before = 0.0  # stock ahead of this batch in FEFO order
    for b in sorted(batches, key=lambda x: x.days_to_expiry):
        horizon = max(0, b.days_to_expiry - sell_buffer_days)
        mu = mean_daily * horizon
        sd = math.sqrt(max(sd_daily**2 * horizon, mu, 1e-9))
        need = consumed_before + b.quantity  # demand required to clear this batch completely
        # P(demand over horizon < need)  => some of this batch remains
        p = NormalDist(mu, sd).cdf(need) if mu > 0 else 1.0
        expected_unsold = max(0.0, min(b.quantity, need - mu))
        value = round(expected_unsold * b.unit_cost, 2)
        if horizon <= 0:
            action = "Expired or within no-sale window: segregate and start return-to-supplier or disposal per SOP."
            p, expected_unsold, value = 1.0, b.quantity, round(b.quantity * b.unit_cost, 2)
        elif p >= 0.5 and expected_unsold > 0:
            action = (
                "Likely to remain unsold: transfer to a higher-demand branch or request supplier return "
                "before the return window closes. Do not discount below cost without approval."
            )
        elif p >= 0.2:
            action = "Monitor; prioritise this batch at the counter (FEFO) and avoid reordering this SKU."
        else:
            action = "Expected to sell through before expiry."
        out.append(BatchRisk(b.key, round(expected_unsold, 2), round(p, 4), value, action))
        consumed_before += b.quantity
    return out

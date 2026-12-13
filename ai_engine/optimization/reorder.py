"""Inventory optimisation: safety stock, reorder point, EOQ, MOQ/pack rounding, shelf-life cap, and a
budget-constrained order selection solved with OR-Tools CP-SAT.

Classical formulas (daily units):
    lead-time demand      LTD = mu_d * L
    safety stock          SS  = z(service) * sqrt(L * sigma_d^2 + mu_d^2 * sigma_L^2)
    reorder point         ROP = LTD + SS
    economic order qty    EOQ = sqrt(2 * D_annual * S / (h * unit_cost))
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from statistics import NormalDist


@dataclass
class ItemInput:
    key: str
    mean_daily: float
    sd_daily: float
    lead_time_days: float
    lead_time_sd: float
    on_hand: float  # saleable
    on_order: float  # open PO quantity not yet received
    unit_cost: float
    moq: float = 1.0
    pack_multiple: float = 1.0
    shelf_life_days: float | None = None  # typical remaining shelf life on receipt
    service_level: float = 0.95
    review_period_days: float = 7.0
    criticality: float = 1.0  # weight in budget allocation (e.g. Schedule H essentials > OTC)


@dataclass
class ItemPlan:
    key: str
    safety_stock: float
    reorder_point: float
    eoq: float
    order_up_to: float
    inventory_position: float
    recommended_qty: float
    days_of_cover: float | None
    constraints: list[str] = field(default_factory=list)
    rationale: str = ""


def _round_up(q: float, multiple: float) -> float:
    return math.ceil(q / multiple) * multiple if multiple > 0 else q


def plan_item(it: ItemInput, ordering_cost: float = 150.0, holding_rate: float = 0.24) -> ItemPlan:
    z = NormalDist().inv_cdf(it.service_level)
    L = max(it.lead_time_days, 0.0)
    ltd = it.mean_daily * L
    ss = z * math.sqrt(L * it.sd_daily**2 + (it.mean_daily**2) * it.lead_time_sd**2)
    rop = ltd + ss
    annual = it.mean_daily * 365
    eoq = (
        math.sqrt(2 * annual * ordering_cost / (holding_rate * it.unit_cost))
        if it.unit_cost > 0 and annual > 0
        else 0.0
    )
    # Periodic review (R, S) target covers lead time + review period.
    order_up_to = it.mean_daily * (L + it.review_period_days) + ss
    position = it.on_hand + it.on_order
    constraints: list[str] = []
    qty = 0.0
    if position <= rop and it.mean_daily > 0:
        qty = max(order_up_to - position, eoq if eoq > 0 else 0.0)
        constraints.append(f"service_level={it.service_level:.0%}")
        if it.shelf_life_days:
            cap = it.mean_daily * it.shelf_life_days * 0.8 - position  # sell within 80% of shelf life
            if qty > cap:
                qty = max(0.0, cap)
                constraints.append(f"shelf_life_cap({it.shelf_life_days:.0f}d)")
        if qty > 0 and qty < it.moq:
            qty = it.moq
            constraints.append(f"moq={it.moq:g}")
        if it.pack_multiple > 1:
            qty = _round_up(qty, it.pack_multiple)
            constraints.append(f"pack_multiple={it.pack_multiple:g}")
    qty = round(qty, 3)
    cover = (position / it.mean_daily) if it.mean_daily > 0 else None
    rationale = (
        f"Inventory position {position:g} vs reorder point {rop:.1f} (lead-time demand {ltd:.1f} + safety "
        f"stock {ss:.1f}); " + (f"order {qty:g} to reach ~{order_up_to:.0f}." if qty else "no order needed.")
    )
    return ItemPlan(
        key=it.key,
        safety_stock=round(ss, 3),
        reorder_point=round(rop, 3),
        eoq=round(eoq, 3),
        order_up_to=round(order_up_to, 3),
        inventory_position=position,
        recommended_qty=qty,
        days_of_cover=round(cover, 1) if cover is not None else None,
        constraints=constraints,
        rationale=rationale,
    )


def allocate_budget(plans: list[ItemPlan], items: dict[str, ItemInput], budget: float) -> dict[str, float]:
    """Choose quantities (0..recommended, in pack multiples) maximising criticality-weighted expected
    stockout-days avoided, subject to sum(qty*cost) <= budget. Solved exactly with CP-SAT."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    PAISA = 100
    vars_, objective, spend = {}, [], []
    for p in plans:
        if p.recommended_qty <= 0:
            continue
        it = items[p.key]
        unit = max(it.pack_multiple, 1.0)
        max_units = int(round(p.recommended_qty / unit))
        if max_units <= 0:
            continue
        v = model.NewIntVar(0, max_units, p.key)
        vars_[p.key] = (v, unit)
        # Benefit per pack: days of demand covered, weighted by criticality and urgency (shortfall vs ROP).
        urgency = 1.0 + max(0.0, p.reorder_point - p.inventory_position) / max(p.reorder_point, 1.0)
        benefit = unit / max(it.mean_daily, 1e-6) * it.criticality * urgency
        objective.append(v * int(benefit * 1000))
        spend.append(v * int(round(unit * it.unit_cost * PAISA)))
    if not vars_:
        return {}
    model.Add(sum(spend) <= int(budget * PAISA))
    # Diminishing returns are approximated by also requiring MOQ when an item is ordered at all.
    for key, (v, unit) in vars_.items():
        it = items[key]
        if it.moq > unit:
            on = model.NewBoolVar(f"on_{key}")
            model.Add(v * int(unit * 1000) >= int(it.moq * 1000)).OnlyEnforceIf(on)
            model.Add(v == 0).OnlyEnforceIf(on.Not())
    model.Maximize(sum(objective))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 10
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {k: 0.0 for k in vars_}
    return {k: solver.Value(v) * unit for k, (v, unit) in vars_.items()}

"""Procurement agent: forecast freshness → replenishment plan → select → group by supplier → draft POs →
request human approval.

Safety properties enforced by the graph's shape (there is no node that could do otherwise):
* purchase orders are only ever created as drafts via `ports.draft_po`;
* the final node requests human approval; there is no approve/submit/send port;
* quantities come from the optimiser (`ports.plan`), never from a language model;
* every node is logged, and the run stops after `max_steps` node executions.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph


class StepLimitExceeded(RuntimeError):
    pass


@dataclass
class ProcurementPorts:
    latest_forecast: Callable[[], dict | None]  # {"run_id", "age_days"} or None
    refresh_forecast: Callable[[], dict]
    # params -> recommendations [{id, location_id, medicine_id, medicine_name, supplier_id, qty, unit_cost,
    # order_by_date}]
    plan: Callable[[dict], list[dict]]
    draft_po: Callable[
        [str, str, list[dict], str], dict
    ]  # supplier_id, location_id, lines, note -> {"id", "number", "total"}
    request_approval: Callable[[dict, str], dict]  # po, summary -> {"id"}
    log: Callable[[str, str, dict, dict, int, str | None], None]  # node, status, input, output, ms, error


class ProcurementState(TypedDict, total=False):
    params: dict
    forecast: dict | None
    recommendations: list[dict]
    selected: list[dict]
    skipped: list[dict]
    groups: list[dict]
    drafts: list[dict]
    approvals: list[dict]
    outcome: str
    steps: int


def build_graph(ports: ProcurementPorts, max_steps: int = 20) -> Any:
    def node(name: str, fn: Callable[[ProcurementState], dict]) -> Callable[[ProcurementState], dict]:
        def run(state: ProcurementState) -> dict:
            steps = state.get("steps", 0) + 1
            if steps > max_steps:
                raise StepLimitExceeded(f"stopped after {max_steps} steps")
            t0 = time.perf_counter()
            try:
                out = fn(state)
            except Exception as exc:
                ports.log(name, "failed", _brief(state), {}, int((time.perf_counter() - t0) * 1000), str(exc)[:500])
                raise
            ports.log(name, "ok", _brief(state), _brief(out), int((time.perf_counter() - t0) * 1000), None)
            return {**out, "steps": steps}

        return run

    def check_forecast(state: ProcurementState) -> dict:
        return {"forecast": ports.latest_forecast()}

    def refresh_forecast(state: ProcurementState) -> dict:
        ports.refresh_forecast()
        return {"forecast": ports.latest_forecast()}

    def plan(state: ProcurementState) -> dict:
        return {"recommendations": ports.plan(state["params"])}

    def select(state: ProcurementState) -> dict:
        only_urgent = state["params"].get("only_urgent", True)
        selected, skipped = [], []
        for r in state.get("recommendations", []):
            if r.get("supplier_id") is None:
                skipped.append({**r, "reason": "no supplier with a price for this medicine"})
            elif r.get("unit_cost") in (None, 0):
                skipped.append({**r, "reason": "no known purchase price"})
            elif only_urgent and r.get("order_by_date") is None:
                skipped.append({**r, "reason": "above reorder point; not urgent"})
            else:
                selected.append(r)
        return {"selected": selected, "skipped": skipped}

    def group(state: ProcurementState) -> dict:
        buckets: dict[tuple, list] = defaultdict(list)
        for r in state["selected"]:
            buckets[(str(r["supplier_id"]), str(r["location_id"]))].append(r)
        return {
            "groups": [
                {"supplier_id": s, "location_id": loc, "lines": lines} for (s, loc), lines in sorted(buckets.items())
            ]
        }

    def draft(state: ProcurementState) -> dict:
        drafts = []
        for g in state["groups"]:
            note = "Drafted by the procurement agent from reorder recommendations. Requires human approval."
            po = ports.draft_po(g["supplier_id"], g["location_id"], g["lines"], note)
            drafts.append(
                {**po, "supplier_id": g["supplier_id"], "location_id": g["location_id"], "lines": len(g["lines"])}
            )
        return {"drafts": drafts}

    def approvals(state: ProcurementState) -> dict:
        out = []
        for po in state["drafts"]:
            summary = (
                f"Agent-drafted purchase order {po['number']} ({po['lines']} line(s), ₹{po['total']}) awaits "
                "your review. Check quantities and prices before approving."
            )
            out.append(ports.request_approval(po, summary))
        return {"approvals": out, "outcome": "awaiting_approval"}

    def no_action(state: ProcurementState) -> dict:
        return {"outcome": "no_action"}

    g = StateGraph(ProcurementState)
    for name, fn in (
        ("check_forecast", check_forecast),
        ("refresh_forecast", refresh_forecast),
        ("plan", plan),
        ("select", select),
        ("group_by_supplier", group),
        ("draft_purchase_orders", draft),
        ("request_human_approval", approvals),
        ("no_action", no_action),
    ):
        g.add_node(name, node(name, fn))

    def forecast_route(state: ProcurementState) -> str:
        fc = state.get("forecast")
        max_age = state["params"].get("max_forecast_age_days", 7)
        if fc is None or fc["age_days"] > max_age:
            if state["params"].get("allow_forecast_refresh", True):
                return "refresh_forecast"
            return "plan" if fc else "no_action"
        return "plan"

    g.add_edge(START, "check_forecast")
    g.add_conditional_edges("check_forecast", forecast_route, ["refresh_forecast", "plan", "no_action"])
    g.add_conditional_edges(
        "refresh_forecast", lambda s: "plan" if s.get("forecast") else "no_action", ["plan", "no_action"]
    )
    g.add_edge("plan", "select")
    g.add_conditional_edges(
        "select", lambda s: "group_by_supplier" if s["selected"] else "no_action", ["group_by_supplier", "no_action"]
    )
    g.add_edge("group_by_supplier", "draft_purchase_orders")
    g.add_edge("draft_purchase_orders", "request_human_approval")
    g.add_edge("request_human_approval", END)
    g.add_edge("no_action", END)
    return g.compile()


def run(ports: ProcurementPorts, params: dict, max_steps: int = 20) -> ProcurementState:
    graph = build_graph(ports, max_steps)
    return graph.invoke({"params": params, "steps": 0}, config={"recursion_limit": max_steps + 5})


def _brief(d: dict) -> dict:
    """Compact, JSON-friendly summary of state for execution logs."""
    out: dict = {}
    for k, v in d.items():
        if k == "steps":
            continue
        if isinstance(v, list):
            out[k] = {"count": len(v)}
        elif isinstance(v, dict | str | int | float | bool) or v is None:
            out[k] = v
        else:
            out[k] = str(v)
    return out

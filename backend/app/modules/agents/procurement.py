"""Binds the pure LangGraph procurement graph (`agents/procurement.py`) to the database."""

from __future__ import annotations

import uuid
from decimal import Decimal

from agents import procurement as graph
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.security import aware, utcnow
from app.modules.agents.models import AgentExecutionLog, AgentWorkflow, HumanApproval
from app.modules.agents.service import request_approval
from app.modules.ai import service as ai_service
from app.modules.ai.models import DemandForecast, InventoryRecommendation
from app.modules.catalog.models import Medicine
from app.modules.identity import audit
from app.modules.notifications.service import notify
from app.modules.purchasing.schemas import POCreate, POLineIn
from app.modules.purchasing.service import create_po

WORKFLOW_TYPE = "procurement"


def _ports(db: Session, org_id: uuid.UUID, user_id: uuid.UUID, wf: AgentWorkflow, logs: list) -> graph.ProcurementPorts:
    def latest_forecast() -> dict | None:
        row = db.execute(
            select(DemandForecast.run_id, func.max(DemandForecast.generated_at))
            .where(DemandForecast.organization_id == org_id)
            .group_by(DemandForecast.run_id)
            .order_by(func.max(DemandForecast.generated_at).desc())
            .limit(1)
        ).first()
        if row is None:
            return None
        return {"run_id": str(row[0]), "age_days": (utcnow() - aware(row[1])).days}

    def refresh_forecast() -> dict:
        out = ai_service.run_forecasting(db, org_id, triggered_by=user_id)
        return {"model_id": str(out["model_id"]), "champion": out["champion"]}

    def plan(params: dict) -> list[dict]:
        loc = uuid.UUID(params["location_id"]) if params.get("location_id") else None
        budget = Decimal(str(params["budget_inr"])) if params.get("budget_inr") is not None else None
        res = ai_service.run_recommendations(
            db, org_id, budget, params.get("service_level", 0.95), {loc} if loc else None
        )
        rows = db.execute(
            select(InventoryRecommendation, Medicine.brand_name)
            .join(Medicine, Medicine.id == InventoryRecommendation.medicine_id)
            .where(InventoryRecommendation.run_id == res["run_id"])
        ).all()
        return [
            {
                "id": str(r.id),
                "location_id": str(r.location_id),
                "medicine_id": str(r.medicine_id),
                "medicine_name": name,
                "supplier_id": str(r.supplier_id) if r.supplier_id else None,
                "qty": str(r.recommended_qty),
                "unit_cost": str(r.unit_cost) if r.unit_cost else None,
                "order_by_date": r.order_by_date.isoformat() if r.order_by_date else None,
            }
            for r, name in rows
        ]

    def draft_po(supplier_id: str, location_id: str, lines: list[dict], note: str) -> dict:
        po = create_po(
            db,
            None,
            POCreate(
                supplier_id=uuid.UUID(supplier_id),
                location_id=uuid.UUID(location_id),
                notes=note,
                lines=[
                    POLineIn(
                        medicine_id=uuid.UUID(ln["medicine_id"]),
                        quantity=Decimal(ln["qty"]),
                        unit_price=Decimal(ln["unit_cost"]),
                    )
                    for ln in lines
                ],
            ),
            org_id=org_id,
            source="agent",
            created_by=None,
        )
        for ln in lines:
            rec = db.get(InventoryRecommendation, uuid.UUID(ln["id"]))
            if rec is not None:
                rec.status = "drafted"
        return {"id": str(po.id), "number": po.po_number, "total": str(po.grand_total)}

    def approval(po: dict, summary: str) -> dict:
        a = request_approval(
            db,
            org_id,
            subject_type="purchase_order",
            subject_id=po["id"],
            permission="purchase:approve",
            summary=summary,
            workflow_id=wf.id,
        )
        notify(
            db,
            org_id,
            event_type="agent.approval_requested",
            title=f"Review agent-drafted {po['number']}",
            body=summary,
            dedupe_key=f"agent-po:{po['id']}",
            severity="info",
            permission_audience="purchase:approve",
            link=f"/purchase-orders/{po['id']}",
        )
        return {"id": str(a.id), "po_id": po["id"]}

    def log(node: str, status: str, inp: dict, out: dict, ms: int, error: str | None) -> None:
        logs.append(
            dict(
                agent="procurement_agent",
                node=node,
                status=status,
                input_summary=inp,
                output_summary=out,
                duration_ms=ms,
                error=error,
            )
        )

    return graph.ProcurementPorts(latest_forecast, refresh_forecast, plan, draft_po, approval, log)


def start(
    db: Session, ctx: AuthContext, params: dict, idempotency_key: str, max_steps: int = 20
) -> tuple[AgentWorkflow, bool]:
    """Returns (workflow, created). A repeated idempotency key returns the original run without re-running."""
    existing = db.execute(
        select(AgentWorkflow).where(
            AgentWorkflow.organization_id == ctx.org_id, AgentWorkflow.idempotency_key == idempotency_key
        )
    ).scalar_one_or_none()
    if existing:
        return existing, False
    wf = AgentWorkflow(
        organization_id=ctx.org_id,
        workflow_type=WORKFLOW_TYPE,
        idempotency_key=idempotency_key,
        status="running",
        started_by=ctx.user_id,
        max_steps=max_steps,
        location_id=uuid.UUID(params["location_id"]) if params.get("location_id") else None,
        state={"params": params},
    )
    db.add(wf)
    db.flush()
    audit.record(
        db,
        ctx=ctx,
        action="agent.workflow_started",
        entity_type="agent_workflow",
        entity_id=wf.id,
        changes={"type": WORKFLOW_TYPE, "params": params},
    )
    logs: list[dict] = []
    try:
        with db.begin_nested():  # a failure rolls back partial drafts but keeps the workflow + logs
            result = graph.run(_ports(db, ctx.org_id, ctx.user_id, wf, logs), params, max_steps)
        wf.status = "awaiting_approval" if result.get("outcome") == "awaiting_approval" else "no_action"
        wf.steps_executed = result.get("steps", 0)
        wf.state = _jsonable(
            {
                "params": params,
                "forecast": result.get("forecast"),
                "drafts": result.get("drafts", []),
                "approvals": result.get("approvals", []),
                "selected": len(result.get("selected", [])),
                "skipped": result.get("skipped", [])[:50],
                "outcome": result.get("outcome"),
            }
        )
        if wf.status == "no_action":
            wf.finished_at = utcnow()
    except Exception as exc:  # noqa: BLE001 - every failure is recorded on the workflow
        wf.status, wf.error, wf.finished_at = "failed", f"{type(exc).__name__}: {exc}"[:2000], utcnow()
        wf.steps_executed = len(logs)
    for entry in logs:
        db.add(AgentExecutionLog(workflow_id=wf.id, **_jsonable(entry)))
    wf.updated_at = utcnow()
    db.flush()
    return wf, True


def describe(db: Session, wf: AgentWorkflow, with_logs: bool = False) -> dict:
    out = {
        "id": wf.id,
        "workflow_type": wf.workflow_type,
        "status": wf.status,
        "idempotency_key": wf.idempotency_key,
        "location_id": wf.location_id,
        "started_by": wf.started_by,
        "steps_executed": wf.steps_executed,
        "max_steps": wf.max_steps,
        "state": wf.state,
        "error": wf.error,
        "created_at": wf.created_at,
        "finished_at": wf.finished_at,
    }
    if with_logs:
        out["logs"] = [
            {
                "node": log.node,
                "agent": log.agent,
                "status": log.status,
                "input": log.input_summary,
                "output": log.output_summary,
                "duration_ms": log.duration_ms,
                "error": log.error,
                "created_at": log.created_at,
            }
            for log in db.execute(
                select(AgentExecutionLog)
                .where(AgentExecutionLog.workflow_id == wf.id)
                .order_by(AgentExecutionLog.created_at)
            ).scalars()
        ]
        out["approvals"] = [
            approval_out(a)
            for a in db.execute(select(HumanApproval).where(HumanApproval.workflow_id == wf.id)).scalars()
        ]
    return out


def approval_out(a: HumanApproval) -> dict:
    return {
        "id": a.id,
        "workflow_id": a.workflow_id,
        "subject_type": a.subject_type,
        "subject_id": a.subject_id,
        "required_permission": a.required_permission,
        "summary": a.summary,
        "status": a.status,
        "decided_by": a.decided_by,
        "decided_at": a.decided_at,
        "decision_note": a.decision_note,
        "created_at": a.created_at,
    }


def _jsonable(d):  # noqa: ANN001, ANN202
    import json

    return json.loads(json.dumps(d, default=str))

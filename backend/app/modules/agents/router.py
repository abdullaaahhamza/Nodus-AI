from __future__ import annotations

import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require
from app.core.errors import BusinessRuleViolation, NotFound
from app.db.session import get_db
from app.modules.agents import procurement
from app.modules.agents.models import AgentWorkflow, HumanApproval
from app.modules.organization.router import has_feature
from app.modules.purchasing.service import approve_po

router = APIRouter(prefix="/agents", tags=["agents"])


class ProcurementRun(BaseModel):
    location_id: uuid.UUID | None = None
    budget_inr: Decimal | None = Field(default=None, gt=0)
    service_level: float = Field(default=0.95, ge=0.5, le=0.999)
    only_urgent: bool = True
    max_forecast_age_days: int = Field(default=7, ge=0, le=60)
    allow_forecast_refresh: bool = True


@router.post("/workflows/procurement", status_code=201)
def start_procurement(
    data: ProcurementRun,
    response: Response,
    idempotency_key: str | None = Header(default=None, max_length=120),
    ctx: AuthContext = Depends(require("agent:run")),
    db: Session = Depends(get_db),
):
    """Runs the procurement agent synchronously. It drafts POs and opens approval requests; it never approves,
    submits or sends anything."""
    ctx.require("agent:run", data.location_id)
    if not has_feature(db, ctx.org_id, "agents"):
        raise BusinessRuleViolation("Your plan does not include 'agents'", code="plan_feature")
    wf, created = procurement.start(db, ctx, data.model_dump(mode="json"), idempotency_key or str(uuid.uuid4()))
    db.commit()
    if not created:
        response.status_code = 200
    return procurement.describe(db, wf, with_logs=True)


@router.get("/workflows")
def workflows(
    status: str | None = None, ctx: AuthContext = Depends(require("agent:run")), db: Session = Depends(get_db)
):
    stmt = select(AgentWorkflow).where(AgentWorkflow.organization_id == ctx.org_id)
    if status:
        stmt = stmt.where(AgentWorkflow.status == status)
    rows = db.execute(stmt.order_by(AgentWorkflow.created_at.desc()).limit(100)).scalars().all()
    return [procurement.describe(db, w) for w in rows]


@router.get("/workflows/{workflow_id}")
def workflow(workflow_id: uuid.UUID, ctx: AuthContext = Depends(require("agent:run")), db: Session = Depends(get_db)):
    wf = db.get(AgentWorkflow, workflow_id)
    if wf is None or wf.organization_id != ctx.org_id:
        raise NotFound("Workflow not found")
    return procurement.describe(db, wf, with_logs=True)


@router.get("/approvals")
def approvals(
    status: str = "pending", ctx: AuthContext = Depends(require("agent:approve")), db: Session = Depends(get_db)
):
    rows = (
        db.execute(
            select(HumanApproval)
            .where(HumanApproval.organization_id == ctx.org_id, HumanApproval.status == status)
            .order_by(HumanApproval.created_at.desc())
            .limit(200)
        )
        .scalars()
        .all()
    )
    return [procurement.approval_out(a) for a in rows if ctx.has_anywhere(a.required_permission)]


class Decision(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=1000)


@router.post("/approvals/{approval_id}/decision")
def decide(
    approval_id: uuid.UUID,
    data: Decision,
    ctx: AuthContext = Depends(require("agent:approve")),
    db: Session = Depends(get_db),
):
    """The human decision is executed by the owning domain service with the human's own permissions."""
    a = db.get(HumanApproval, approval_id)
    if a is None or a.organization_id != ctx.org_id:
        raise NotFound("Approval not found")
    if a.status != "pending":
        raise BusinessRuleViolation(f"Approval is already {a.status}")
    if a.subject_type != "purchase_order":
        raise BusinessRuleViolation(f"Unsupported approval subject '{a.subject_type}'")
    po = approve_po(db, ctx, uuid.UUID(a.subject_id), approve=data.approve, note=data.note)
    db.commit()
    db.refresh(a)
    return {"approval": procurement.approval_out(a), "purchase_order": {"id": po.id, "status": po.status}}

"""Human-in-the-loop approvals shared by agents and domain modules."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.security import utcnow
from app.modules.agents.models import AgentWorkflow, HumanApproval


def request_approval(
    db: Session,
    org_id: uuid.UUID,
    *,
    subject_type: str,
    subject_id: str,
    permission: str,
    summary: str,
    workflow_id: uuid.UUID | None = None,
) -> HumanApproval:
    approval = HumanApproval(
        organization_id=org_id,
        workflow_id=workflow_id,
        subject_type=subject_type,
        subject_id=subject_id,
        required_permission=permission,
        summary=summary,
    )
    db.add(approval)
    db.flush()
    return approval


def resolve_approvals_for(
    db: Session, ctx: AuthContext, subject_type: str, subject_id: str, approved: bool, note: str | None
) -> None:
    """Called by the owning domain service *after* it has performed the authorised action itself."""
    rows = (
        db.execute(
            select(HumanApproval).where(
                HumanApproval.organization_id == ctx.org_id,
                HumanApproval.subject_type == subject_type,
                HumanApproval.subject_id == subject_id,
                HumanApproval.status == "pending",
            )
        )
        .scalars()
        .all()
    )
    for a in rows:
        a.status = "approved" if approved else "rejected"
        a.decided_by, a.decided_at, a.decision_note = ctx.user_id, utcnow(), note
    db.flush()
    for wf_id in {a.workflow_id for a in rows if a.workflow_id}:
        wf = db.get(AgentWorkflow, wf_id)
        if wf is None or wf.status != "awaiting_approval":
            continue
        statuses = set(db.execute(select(HumanApproval.status).where(HumanApproval.workflow_id == wf.id)).scalars())
        if "pending" not in statuses:
            # completed when at least one proposal was accepted; rejected when every one was declined
            wf.status = "completed" if "approved" in statuses else "rejected"
            wf.finished_at = utcnow()

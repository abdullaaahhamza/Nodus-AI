from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require
from app.core.errors import BusinessRuleViolation, NotFound
from app.core.ratelimit import limiter
from app.db.session import get_db
from app.modules.assistant import service
from app.modules.assistant.models import (
    AIConversation,
    AIMessage,
    AIToolExecution,
    KnowledgeChunk,
    KnowledgeDocument,
)
from app.modules.identity import audit
from app.modules.organization.router import has_feature

router = APIRouter(tags=["assistant"])
MAX_DOC_BYTES = 2_000_000


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: uuid.UUID | None = None


@router.get("/assistant/status")
def status(ctx: AuthContext = Depends(require("assistant:use"))):
    return service.provider_status()


@router.post("/assistant/chat")
def chat(data: ChatIn, ctx: AuthContext = Depends(require("assistant:use")), db: Session = Depends(get_db)):
    if not has_feature(db, ctx.org_id, "assistant"):
        raise BusinessRuleViolation("Your plan does not include 'assistant'", code="plan_feature")
    limiter.hit(f"assistant:{ctx.user_id}", limit=30, window_seconds=60)
    out = service.chat(db, ctx, data.message, data.conversation_id)
    db.commit()
    return out


@router.get("/assistant/tools")
def tools(ctx: AuthContext = Depends(require("assistant:use")), db: Session = Depends(get_db)):
    from app.modules.assistant.tools import build_tools

    return [
        {
            "name": t.name,
            "description": t.description,
            "permission": t.permission,
            "available": ctx.has_anywhere(t.permission),
            "input_schema": t.input_schema(),
        }
        for t in build_tools(db, ctx)
    ]


@router.get("/assistant/conversations")
def conversations(ctx: AuthContext = Depends(require("assistant:use")), db: Session = Depends(get_db)):
    rows = (
        db.execute(
            select(AIConversation)
            .where(AIConversation.organization_id == ctx.org_id, AIConversation.user_id == ctx.user_id)
            .order_by(AIConversation.updated_at.desc())
            .limit(100)
        )
        .scalars()
        .all()
    )
    return [{"id": c.id, "title": c.title, "created_at": c.created_at, "updated_at": c.updated_at} for c in rows]


def _own(db: Session, ctx: AuthContext, conversation_id: uuid.UUID) -> AIConversation:
    conv = db.get(AIConversation, conversation_id)
    if conv is None or conv.organization_id != ctx.org_id or conv.user_id != ctx.user_id:
        raise NotFound("Conversation not found")
    return conv


@router.get("/assistant/conversations/{conversation_id}")
def conversation(
    conversation_id: uuid.UUID, ctx: AuthContext = Depends(require("assistant:use")), db: Session = Depends(get_db)
):
    conv = _own(db, ctx, conversation_id)
    msgs = (
        db.execute(select(AIMessage).where(AIMessage.conversation_id == conv.id).order_by(AIMessage.created_at))
        .scalars()
        .all()
    )
    return {
        "id": conv.id,
        "title": conv.title,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "provider": m.provider,
                "data": m.data,
                "created_at": m.created_at,
            }
            for m in msgs
        ],
    }


@router.delete("/assistant/conversations/{conversation_id}", status_code=204)
def delete_conversation(
    conversation_id: uuid.UUID, ctx: AuthContext = Depends(require("assistant:use")), db: Session = Depends(get_db)
):
    conv = _own(db, ctx, conversation_id)
    db.execute(delete(AIToolExecution).where(AIToolExecution.conversation_id == conv.id))
    db.execute(delete(AIMessage).where(AIMessage.conversation_id == conv.id))
    db.delete(conv)
    db.commit()


@router.get("/assistant/tool-executions")
def tool_executions(ctx: AuthContext = Depends(require("audit:read")), db: Session = Depends(get_db)):
    rows = (
        db.execute(
            select(AIToolExecution)
            .where(AIToolExecution.organization_id == ctx.org_id)
            .order_by(AIToolExecution.created_at.desc())
            .limit(500)
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": r.id,
            "user_id": r.user_id,
            "conversation_id": r.conversation_id,
            "tool": r.tool_name,
            "arguments": r.arguments,
            "status": r.status,
            "summary": r.result_summary,
            "duration_ms": r.duration_ms,
            "created_at": r.created_at,
        }
        for r in rows
    ]


# ---- knowledge base -------------------------------------------------------------------------------


@router.get("/knowledge/documents")
def documents(ctx: AuthContext = Depends(require("assistant:use")), db: Session = Depends(get_db)):
    counts = dict(
        db.execute(
            select(KnowledgeChunk.document_id, func.count())
            .where(KnowledgeChunk.organization_id == ctx.org_id)
            .group_by(KnowledgeChunk.document_id)
        ).all()
    )
    rows = (
        db.execute(
            select(KnowledgeDocument)
            .where(KnowledgeDocument.organization_id == ctx.org_id)
            .order_by(KnowledgeDocument.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": d.id,
            "title": d.title,
            "source": d.source,
            "char_count": d.char_count,
            "chunks": counts.get(d.id, 0),
            "created_at": d.created_at,
        }
        for d in rows
    ]


@router.post("/knowledge/documents", status_code=201)
async def upload_document(
    title: str = Form(min_length=2, max_length=200),
    file: UploadFile = File(...),
    ctx: AuthContext = Depends(require("org:manage")),
    db: Session = Depends(get_db),
):
    """Plain text or Markdown only (PDF/DOCX extraction is not implemented)."""
    raw = await file.read(MAX_DOC_BYTES + 1)
    if len(raw) > MAX_DOC_BYTES:
        raise BusinessRuleViolation("Document is larger than 2 MB")
    name = (file.filename or "").lower()
    if not name.endswith((".txt", ".md", ".markdown")):
        raise BusinessRuleViolation("Only .txt and .md files are supported", code="unsupported_file")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BusinessRuleViolation("File must be UTF-8 text") from exc
    if not text.strip():
        raise BusinessRuleViolation("Document is empty")
    doc = service.add_document(db, ctx, title, text, file.filename)
    audit.record(
        db,
        ctx=ctx,
        action="knowledge.document_added",
        entity_type="knowledge_document",
        entity_id=doc.id,
        changes={"title": title, "chars": len(text)},
    )
    db.commit()
    return {"id": doc.id, "title": doc.title}


@router.delete("/knowledge/documents/{document_id}", status_code=204)
def delete_document(
    document_id: uuid.UUID, ctx: AuthContext = Depends(require("org:manage")), db: Session = Depends(get_db)
):
    doc = db.get(KnowledgeDocument, document_id)
    if doc is None or doc.organization_id != ctx.org_id:
        raise NotFound("Document not found")
    db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == doc.id))
    db.delete(doc)
    audit.record(
        db, ctx=ctx, action="knowledge.document_deleted", entity_type="knowledge_document", entity_id=document_id
    )
    db.commit()

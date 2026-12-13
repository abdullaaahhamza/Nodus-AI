"""Assistant orchestration: provider selection, permission-checked tool execution with audit, persistence."""

from __future__ import annotations

import time
import uuid
from datetime import timedelta
from typing import Any

from genai.providers import ClaudeProvider, OpenRouterProvider, RuleBasedProvider
from genai.retrieval import chunk_text
from genai.tools import AssistantReply, ToolCall
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.core.config import get_settings
from app.core.errors import AppError, NotFound
from app.core.security import utcnow
from app.modules.assistant.models import (
    AIConversation,
    AIMessage,
    AIToolExecution,
    KnowledgeChunk,
    KnowledgeDocument,
)
from app.modules.assistant.tools import build_tools
from app.modules.organization.models import StockLocation

HISTORY_TURNS = 10
_provider_override: Any = None  # tests inject a fake provider here


def _selected() -> str:
    s = get_settings()
    if s.llm_provider != "auto":
        return s.llm_provider
    if s.openrouter_api_key:
        return "openrouter"
    if s.anthropic_api_key:
        return "anthropic"
    return "rule_based"


def get_provider():  # noqa: ANN201
    if _provider_override is not None:
        return _provider_override
    s = get_settings()
    choice = _selected()
    if choice == "openrouter" and s.openrouter_api_key:
        return OpenRouterProvider(
            api_key=s.openrouter_api_key,
            model=s.openrouter_model,
            fallback_models=s.openrouter_fallback_models,
            app_url=s.frontend_url,
        )
    if choice == "anthropic" and s.anthropic_api_key:
        return ClaudeProvider(api_key=s.anthropic_api_key, model=s.llm_model)
    return RuleBasedProvider()


def provider_status() -> dict:
    s = get_settings()
    choice = _selected()
    if choice == "openrouter" and s.openrouter_api_key:
        return {"mode": "llm", "provider": "openrouter", "model": s.openrouter_model}
    if choice == "anthropic" and s.anthropic_api_key:
        return {"mode": "llm", "provider": "anthropic", "model": s.llm_model}
    return {
        "mode": "rule_based",
        "provider": None,
        "model": None,
        "note": "No LLM key is configured (OPENROUTER_API_KEY or ANTHROPIC_API_KEY); the assistant answers with "
        "deterministic report templates.",
    }


def _executor(db: Session, ctx: AuthContext, conversation_id: uuid.UUID | None, tools: dict):  # noqa: ANN202
    def execute(name: str, arguments: dict) -> ToolCall:
        started = time.perf_counter()
        spec = tools.get(name)
        if spec is None:
            call = ToolCall(name, arguments, "invalid", f"Unknown tool '{name}'")
        elif not ctx.has_anywhere(spec.permission):
            call = ToolCall(name, arguments, "denied", f"missing permission '{spec.permission}'")
        else:
            try:
                args = spec.args_model.model_validate(arguments)
                with db.begin_nested():  # a failing tool must not poison the request transaction
                    result = spec.handler(args)
                call = ToolCall(name, args.model_dump(mode="json"), "ok", result.pop("summary"), result)
            except ValidationError as exc:
                call = ToolCall(
                    name,
                    arguments,
                    "invalid",
                    "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()),
                )
            except AppError as exc:
                status = "denied" if exc.status_code == 403 else "error"
                call = ToolCall(name, arguments, status, exc.detail)
        call.duration_ms = int((time.perf_counter() - started) * 1000)
        db.add(
            AIToolExecution(
                organization_id=ctx.org_id,
                conversation_id=conversation_id,
                user_id=ctx.user_id,
                tool_name=name[:60],
                arguments=_jsonable(call.arguments),
                status=call.status,
                result_summary=call.summary[:4000],
                duration_ms=call.duration_ms,
            )
        )
        return call

    return execute


def _jsonable(d: dict) -> dict:
    import json

    return json.loads(json.dumps(d, default=str))


def _context_note(db: Session, ctx: AuthContext) -> str:
    allowed = ctx.locations_for("location:read")
    stmt = select(StockLocation).where(StockLocation.organization_id == ctx.org_id, StockLocation.is_active.is_(True))
    if allowed is not None:
        stmt = stmt.where(StockLocation.id.in_(allowed or {uuid.uuid4()}))
    locs = "; ".join(f"{loc.name} ({loc.kind}) id={loc.id}" for loc in db.execute(stmt).scalars())
    return f"User: {ctx.user.full_name}. Locations they can see: {locs or 'none'}."


def chat(db: Session, ctx: AuthContext, message: str, conversation_id: uuid.UUID | None) -> dict:
    if conversation_id:
        conv = db.get(AIConversation, conversation_id)
        if conv is None or conv.organization_id != ctx.org_id or conv.user_id != ctx.user_id:
            raise NotFound("Conversation not found")
    else:
        conv = AIConversation(organization_id=ctx.org_id, user_id=ctx.user_id, title=message.strip()[:80] or "Chat")
        db.add(conv)
        db.flush()
    prior = (
        db.execute(
            select(AIMessage)
            .where(AIMessage.conversation_id == conv.id)
            .order_by(AIMessage.created_at.desc())
            .limit(HISTORY_TURNS * 2)
        )
        .scalars()
        .all()
    )
    history = [{"role": m.role, "content": m.content} for m in reversed(prior)]
    while history and history[0]["role"] != "user":
        history.pop(0)

    specs = build_tools(db, ctx)
    visible = [t for t in specs if ctx.has_anywhere(t.permission)]
    provider = get_provider()
    reply: AssistantReply = provider.reply(
        history, message, visible, _executor(db, ctx, conv.id, {t.name: t for t in specs}), _context_note(db, ctx)
    )
    data = {
        "tool_calls": [
            {"tool": c.name, "status": c.status, "arguments": c.arguments, "summary": c.summary}
            for c in reply.tool_calls
        ],
        "citations": [cite for c in reply.tool_calls if c.result for cite in c.result.get("citations", [])],
    }
    asked_at = utcnow()
    db.add(AIMessage(conversation_id=conv.id, role="user", content=message, created_at=asked_at))
    out = AIMessage(
        conversation_id=conv.id,
        role="assistant",
        content=reply.text,
        provider=reply.provider[:200],
        data=_jsonable(data),
        created_at=max(utcnow(), asked_at + timedelta(microseconds=1)),
    )
    db.add(out)
    db.flush()
    return {
        "conversation_id": conv.id,
        "message_id": out.id,
        "answer": reply.text,
        "provider": reply.provider,
        "generated_by_llm": reply.provider != "rule_based",
        "stop_reason": reply.stop_reason,
        **data,
    }


def add_document(db: Session, ctx: AuthContext, title: str, text: str, source: str | None) -> KnowledgeDocument:
    doc = KnowledgeDocument(
        organization_id=ctx.org_id, title=title, source=source, uploaded_by=ctx.user_id, char_count=len(text)
    )
    db.add(doc)
    db.flush()
    for i, chunk in enumerate(chunk_text(text)):
        db.add(KnowledgeChunk(organization_id=ctx.org_id, document_id=doc.id, chunk_index=i, text=chunk))
    db.flush()
    return doc

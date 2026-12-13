"""LLM providers for the assistant.

* `ClaudeProvider` runs a manual tool-use loop on the Anthropic Messages API. The application's `execute`
  callback validates arguments, checks permissions, audits and runs each tool; the model only sees results.
* `OpenRouterProvider` runs the same loop on OpenRouter's OpenAI-compatible Chat Completions API, so free and
  open models can be used. Same executor, same audit trail.
* `RuleBasedProvider` is the fallback when no API key is configured. It routes by keywords to one tool and
  renders the tool's own summary. It is labelled `rule_based` everywhere it surfaces, so it is never
  presented as generative AI.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from genai.tools import AssistantReply, ToolCall, ToolSpec

log = logging.getLogger("nodus.genai")

Executor = Callable[[str, dict], ToolCall]

SYSTEM_PROMPT = """You are the Nodus Intelligence Assistant for an Indian pharmacy business. You help pharmacists,
managers and purchase teams understand their own inventory, sales, suppliers and forecasts.

Ground rules:
- Use the tools to fetch facts. Base every figure in your answer on a tool result from this conversation and name
  the tool it came from. If no tool covers the question, say so plainly instead of guessing.
- Do not do your own arithmetic on quantities, prices or taxes; quote the values the tools return.
- Forecasts and risks are statistical estimates; describe them as estimates and mention the uncertainty range when
  the tool provides one.
- Never suggest a substitute medicine or claim two medicines are equivalent. Clinical questions (dosage, interactions,
  substitution) must be referred to a registered pharmacist.
- Do not claim regulatory or legal compliance. You may quote configuration the tools return.
- You cannot approve, purchase, sell or change anything. When an action is needed, explain which screen or role in
  Nodus does it.
- A tool result marked "denied" means the user lacks that permission; tell them, without speculating about the data.
- Amounts are in Indian Rupees (₹). Be concise: short paragraphs or a compact list; no preamble."""


class ClaudeProvider:
    name = "anthropic"

    def __init__(self, api_key: str, model: str, max_tool_rounds: int = 6, client: Any = None) -> None:
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=api_key, max_retries=2, timeout=60.0)
        self.client = client
        self.model = model
        self.max_tool_rounds = max_tool_rounds

    def _tools(self, tools: list[ToolSpec]) -> list[dict]:
        return [{"name": t.name, "description": t.description, "input_schema": t.input_schema()} for t in tools]

    def reply(
        self, history: list[dict], user_message: str, tools: list[ToolSpec], execute: Executor, context_note: str = ""
    ) -> AssistantReply:
        import anthropic

        messages: list[dict] = [*history, {"role": "user", "content": user_message}]
        system = SYSTEM_PROMPT + (f"\n\nContext: {context_note}" if context_note else "")
        calls: list[ToolCall] = []
        tool_defs = self._tools(tools)
        stop_reason = None
        for _ in range(self.max_tool_rounds + 1):
            try:
                response = self.client.beta.messages.create(
                    model=self.model,
                    max_tokens=16000,
                    system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                    tools=tool_defs,
                    messages=messages,
                    output_config={"effort": "medium"},
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                )
            except anthropic.RateLimitError:
                return AssistantReply(
                    "The AI service is rate-limited right now. Please try again shortly.",
                    f"anthropic:{self.model}",
                    calls,
                    "rate_limited",
                )
            except anthropic.APIStatusError as exc:
                log.warning(
                    "anthropic api error",
                    extra={
                        "status": exc.status_code,
                        "error": str(getattr(exc, "message", exc))[:300],
                        "anthropic_request_id": getattr(exc, "request_id", None),
                    },
                )
                account_problem = exc.status_code in (401, 403) or "credit balance" in str(exc).lower()
                return AssistantReply(
                    "The AI service is unavailable because of an account or billing problem with the configured "
                    "API key; no answer was generated. Ask your administrator to check it."
                    if account_problem
                    else "The AI service returned an error; no answer was generated.",
                    f"anthropic:{self.model}",
                    calls,
                    "api_error",
                )
            except anthropic.APIConnectionError:
                return AssistantReply(
                    "Could not reach the AI service; no answer was generated.",
                    f"anthropic:{self.model}",
                    calls,
                    "connection_error",
                )

            stop_reason = response.stop_reason
            if stop_reason == "refusal":
                return AssistantReply(
                    "I can't help with that request.", f"anthropic:{response.model}", calls, stop_reason
                )
            if stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": response.content})
                continue
            if stop_reason != "tool_use":
                text = "\n".join(b.text for b in response.content if b.type == "text").strip()
                if stop_reason == "max_tokens":
                    text += "\n\n(The answer was cut off.)"
                return AssistantReply(text or "(no answer)", f"anthropic:{response.model}", calls, stop_reason)

            messages.append({"role": "assistant", "content": response.content})
            results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                call = execute(block.name, dict(block.input or {}))
                calls.append(call)
                payload = {"status": call.status, "summary": call.summary}
                if call.result is not None:
                    payload["data"] = call.result
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": json.dumps(payload, default=str)[:60_000],
                        "is_error": call.status != "ok",
                    }
                )
            messages.append({"role": "user", "content": results})
        return AssistantReply(
            "I stopped after too many tool calls without reaching an answer. Please narrow the question.",
            f"anthropic:{self.model}",
            calls,
            "max_tool_rounds",
        )


class OpenRouterProvider:
    """Tool-use loop over OpenRouter's Chat Completions API (OpenAI-compatible). Plain HTTP via httpx.

    `fallback_models` are tried by OpenRouter, in order, when the primary model errors, is rate-limited or is
    down. Keep every entry a `:free` model if the deployment must stay free: OpenRouter bills the model that
    actually answered."""

    name = "openrouter"
    BASE_URL = "https://openrouter.ai/api/v1"

    def __init__(
        self,
        api_key: str,
        model: str,
        fallback_models: list[str] | None = None,
        max_tool_rounds: int = 6,
        client: Any = None,
        app_url: str = "",
    ) -> None:
        if client is None:
            import httpx

            headers = {"Authorization": f"Bearer {api_key}", "X-OpenRouter-Title": "Nodus AI"}
            if app_url:
                headers["HTTP-Referer"] = app_url
            client = httpx.Client(base_url=self.BASE_URL, headers=headers, timeout=120.0)
        self.client = client
        self.model = model
        self.fallback_models = [m for m in (fallback_models or []) if m and m != model]
        self.max_tool_rounds = max_tool_rounds

    @staticmethod
    def _tools(tools: list[ToolSpec]) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {"name": t.name, "description": t.description, "parameters": t.input_schema()},
            }
            for t in tools
        ]

    def _label(self, model: str | None = None) -> str:
        return f"openrouter:{model or self.model}"

    def _fail(self, status: int | None, body: Any, calls: list[ToolCall]) -> AssistantReply:
        detail = body.get("error", body) if isinstance(body, dict) else body
        log.warning("openrouter api error", extra={"status": status, "error": str(detail)[:300]})
        if status == 429:
            text = (
                "The free AI model is rate-limited right now (free models allow a limited number of requests per "
                "minute and per day). Please try again later."
            )
            return AssistantReply(text, self._label(), calls, "rate_limited")
        if status in (401, 402, 403):
            text = (
                "The AI service is unavailable because of an account, key or privacy-setting problem with the "
                "configured OpenRouter key; no answer was generated. Ask your administrator to check it."
            )
            return AssistantReply(text, self._label(), calls, "api_error")
        return AssistantReply(
            "The AI service returned an error; no answer was generated.", self._label(), calls, "api_error"
        )

    def reply(
        self, history: list[dict], user_message: str, tools: list[ToolSpec], execute: Executor, context_note: str = ""
    ) -> AssistantReply:
        import httpx

        system = SYSTEM_PROMPT + (f"\n\nContext: {context_note}" if context_note else "")
        messages: list[dict] = [
            {"role": "system", "content": system},
            *history,
            {"role": "user", "content": user_message},
        ]
        calls: list[ToolCall] = []
        tool_defs = self._tools(tools)
        for _ in range(self.max_tool_rounds + 1):
            body: dict[str, Any] = {"model": self.model, "messages": messages, "max_tokens": 4096}
            if self.fallback_models:
                body["models"] = [self.model, *self.fallback_models]
            if tool_defs:
                body["tools"] = tool_defs
                body["tool_choice"] = "auto"
            try:
                resp = self.client.post("/chat/completions", json=body)
            except httpx.HTTPError:
                return AssistantReply(
                    "Could not reach the AI service; no answer was generated.", self._label(), calls, "connection_error"
                )
            try:
                data = resp.json()
            except ValueError:
                data = {"error": resp.text[:300]}
            if resp.status_code >= 400 or "error" in data or not data.get("choices"):
                status = resp.status_code if resp.status_code >= 400 else (data.get("error") or {}).get("code")
                return self._fail(status if isinstance(status, int) else None, data, calls)

            choice = data["choices"][0]
            msg = choice.get("message") or {}
            used = data.get("model") or self.model
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                text = (msg.get("content") or "").strip()
                if choice.get("finish_reason") == "length":
                    text += "\n\n(The answer was cut off.)"
                return AssistantReply(text or "(no answer)", self._label(used), calls, choice.get("finish_reason"))

            messages.append({"role": "assistant", "content": msg.get("content"), "tool_calls": tool_calls})
            for tc in tool_calls:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("arguments must be a JSON object")
                except ValueError as exc:
                    call = ToolCall(fn.get("name", "?"), {}, "invalid", f"Malformed tool arguments: {exc}")
                else:
                    call = execute(fn.get("name", ""), args)
                calls.append(call)
                payload = {"status": call.status, "summary": call.summary}
                if call.result is not None:
                    payload["data"] = call.result
                messages.append(
                    {"role": "tool", "tool_call_id": tc.get("id"), "content": json.dumps(payload, default=str)[:60_000]}
                )
        return AssistantReply(
            "I stopped after too many tool calls without reaching an answer. Please narrow the question.",
            self._label(),
            calls,
            "max_tool_rounds",
        )


class RuleBasedProvider:
    """Deterministic keyword router. No language model is involved."""

    name = "rule_based"
    NOTE = (
        "_Answered by the rule-based assistant (no language model is configured). It matched your question to "
        "one report; ask about stockout risk, expiring stock, reorder suggestions, sales, suppliers, "
        "anomalies, stock levels or the knowledge base._"
    )

    def reply(
        self, history: list[dict], user_message: str, tools: list[ToolSpec], execute: Executor, context_note: str = ""
    ) -> AssistantReply:
        text = user_message.lower()
        best, best_score = None, 0
        for t in tools:
            score = sum(len(k) for k in t.keywords if k in text)
            if score > best_score:
                best, best_score = t, score
        if best is None:
            names = ", ".join(t.name.replace("_", " ") for t in tools)
            return AssistantReply(
                f"I couldn't match that to a report I can run. Available: {names}.\n\n{self.NOTE}",
                self.name,
                [],
                "no_match",
            )
        args = {"query": user_message[:120]} if "query" in best.args_model.model_fields else {}
        call = execute(best.name, args)
        if call.status == "denied":
            body = f"You don't have permission to view this ({call.summary})."
        else:
            body = call.summary
        return AssistantReply(f"{body}\n\n{self.NOTE}", self.name, [call], "end_turn")

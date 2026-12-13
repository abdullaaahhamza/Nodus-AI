"""OpenRouter provider: tool-use loop, fallbacks, error mapping and provider selection. No network: a fake
HTTP transport plays the OpenRouter API."""

from __future__ import annotations

import json

import httpx
from genai.providers import OpenRouterProvider
from genai.tools import ToolCall, ToolSpec
from pydantic import BaseModel


class _Args(BaseModel):
    medicine: str = ""


SPEC = ToolSpec(
    name="get_stock_level",
    description="Stock for a medicine",
    args_model=_Args,
    permission="inventory:read",
    handler=lambda **kw: None,
    keywords=("stock",),
)


def _provider(handler, **kw):
    client = httpx.Client(base_url=OpenRouterProvider.BASE_URL, transport=httpx.MockTransport(handler))
    return OpenRouterProvider(api_key="test", model="vendor/model:free", client=client, **kw)


def _ok(message, model="vendor/model:free", finish="stop"):
    return httpx.Response(200, json={"model": model, "choices": [{"message": message, "finish_reason": finish}]})


def test_tool_loop_round_trip():
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        if len(seen) == 1:
            return _ok(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "get_stock_level", "arguments": '{"medicine": "Dolo"}'},
                        }
                    ],
                },
                finish="tool_calls",
            )
        return _ok({"role": "assistant", "content": "Dolo 650: 42 units (get_stock_level)."}, model="other/m:free")

    executed = []

    def execute(name, args):
        executed.append((name, args))
        return ToolCall(name, args, "ok", "42 units", {"qty": 42})

    p = _provider(handler, fallback_models=["backup/m:free"])
    reply = p.reply([], "How much Dolo do we have?", [SPEC], execute, "")

    assert executed == [("get_stock_level", {"medicine": "Dolo"})]
    assert reply.text.startswith("Dolo 650") and reply.provider == "openrouter:other/m:free"
    first, second = seen
    assert first["models"] == ["vendor/model:free", "backup/m:free"] and first["tool_choice"] == "auto"
    assert first["tools"][0]["function"]["name"] == "get_stock_level"
    assert first["messages"][0]["role"] == "system"
    tool_msg = second["messages"][-1]
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "call_1"
    assert json.loads(tool_msg["content"])["data"] == {"qty": 42}
    assert "tools" in second  # OpenRouter requires tools on every request


def test_malformed_arguments_are_not_executed():
    calls = iter(
        [
            _ok(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {"id": "c", "type": "function", "function": {"name": "get_stock_level", "arguments": "{oops"}}
                    ],
                },
                finish="tool_calls",
            ),
            _ok({"role": "assistant", "content": "Sorry."}),
        ]
    )
    executed = []
    reply = _provider(lambda r: next(calls)).reply([], "q", [SPEC], lambda n, a: executed.append(n), "")
    assert executed == [] and reply.tool_calls[0].status == "invalid"


def test_error_mapping():
    def status(code, body):
        return lambda r: httpx.Response(code, json=body)

    r429 = _provider(status(429, {"error": {"code": 429, "message": "rate limited"}})).reply([], "q", [SPEC], None)
    assert r429.stop_reason == "rate_limited" and "rate-limited" in r429.text
    r402 = _provider(status(402, {"error": {"code": 402, "message": "Insufficient credits"}})).reply(
        [], "q", [SPEC], None
    )
    assert r402.stop_reason == "api_error" and "privacy-setting" in r402.text
    # An error object inside an HTTP 200 (upstream provider failure) is still an error.
    r200 = _provider(status(200, {"error": {"code": 502, "message": "upstream"}})).reply([], "q", [SPEC], None)
    assert r200.stop_reason == "api_error"

    def boom(r):
        raise httpx.ConnectError("no route")

    assert _provider(boom).reply([], "q", [SPEC], None).stop_reason == "connection_error"


def test_provider_selection(monkeypatch):
    from app.core.config import get_settings
    from app.modules.assistant import service

    def status_with(**env):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        get_settings.cache_clear()
        try:
            return service.provider_status(), type(service.get_provider()).__name__
        finally:
            get_settings.cache_clear()

    assert status_with()[0]["mode"] == "rule_based"
    st, cls = status_with(OPENROUTER_API_KEY="k", ANTHROPIC_API_KEY="k2")
    assert st["provider"] == "openrouter" and cls == "OpenRouterProvider" and st["model"].endswith(":free")
    st, cls = status_with(OPENROUTER_API_KEY="k", ANTHROPIC_API_KEY="k2", LLM_PROVIDER="anthropic")
    assert st["provider"] == "anthropic" and cls == "ClaudeProvider"
    st, cls = status_with(OPENROUTER_API_KEY="k", LLM_PROVIDER="rule_based")
    assert st["mode"] == "rule_based" and cls == "RuleBasedProvider"


def test_long_openrouter_model_name_is_stored(client, owner, monkeypatch):
    """Regression: OpenRouter model ids made the provider label exceed the old 40-char column (PostgreSQL error)."""
    from genai.tools import AssistantReply

    from app.modules.assistant import service

    label = "openrouter:nvidia/nemotron-3.5-super-vl:free"
    assert len(label) > 40

    class _Fixed:
        name = "openrouter"

        def reply(self, history, user_message, tools, execute, context_note=""):
            return AssistantReply("Nothing is at high risk.", label, [], "stop")

    monkeypatch.setattr(service, "_provider_override", _Fixed())
    r = client.post("/api/v1/assistant/chat", headers=owner, json={"message": "Any stockout risk?"})
    assert r.status_code == 200, r.text
    conv = client.get(f"/api/v1/assistant/conversations/{r.json()['conversation_id']}", headers=owner).json()
    assert conv["messages"][-1]["provider"] == label

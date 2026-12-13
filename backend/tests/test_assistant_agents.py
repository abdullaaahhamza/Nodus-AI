"""Assistant (rule-based + Claude loop with a scripted fake client), knowledge base, and the procurement agent."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from agents import procurement as graph
from genai.providers import ClaudeProvider

from app.demo.seed import seed_demo
from app.modules.assistant import service as assistant_service
from tests.helpers import API


def _login(client, email="owner@nodus-demo.example.com"):
    r = client.post(f"{API}/auth/login", json={"email": email, "password": "Demo!Pass2026"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


# ---- pure graph ----------------------------------------------------------------------------------------


def _fake_ports(recs, logs, drafted, approvals, forecast=True):
    return graph.ProcurementPorts(
        latest_forecast=lambda: {"run_id": "r1", "age_days": 1} if forecast else None,
        refresh_forecast=lambda: {},
        plan=lambda params: recs,
        draft_po=lambda s, loc, lines, note: (
            drafted.append((s, loc, len(lines)))
            or {"id": f"po{len(drafted)}", "number": f"PO-{len(drafted)}", "total": "100"}
        ),
        request_approval=lambda po, summary: approvals.append(po["id"]) or {"id": f"a{len(approvals)}"},
        log=lambda *a: logs.append(a[0]),
    )


def test_graph_groups_by_supplier_and_only_requests_approval():
    recs = [
        {
            "id": "1",
            "location_id": "L1",
            "medicine_id": "m1",
            "supplier_id": "S1",
            "qty": "10",
            "unit_cost": "5",
            "order_by_date": "2026-12-13",
        },
        {
            "id": "2",
            "location_id": "L1",
            "medicine_id": "m2",
            "supplier_id": "S1",
            "qty": "4",
            "unit_cost": "9",
            "order_by_date": "2026-12-13",
        },
        {
            "id": "3",
            "location_id": "L1",
            "medicine_id": "m3",
            "supplier_id": "S2",
            "qty": "7",
            "unit_cost": "3",
            "order_by_date": "2026-12-13",
        },
        {
            "id": "4",
            "location_id": "L1",
            "medicine_id": "m4",
            "supplier_id": None,
            "qty": "7",
            "unit_cost": "3",
            "order_by_date": "2026-12-13",
        },
        {
            "id": "5",
            "location_id": "L1",
            "medicine_id": "m5",
            "supplier_id": "S2",
            "qty": "7",
            "unit_cost": "3",
            "order_by_date": None,
        },
    ]
    logs, drafted, approvals = [], [], []
    out = graph.run(_fake_ports(recs, logs, drafted, approvals), {"only_urgent": True})
    assert out["outcome"] == "awaiting_approval"
    assert sorted(drafted) == [("S1", "L1", 2), ("S2", "L1", 1)]
    assert approvals == ["po1", "po2"]
    assert {s["id"] for s in out["skipped"]} == {"4", "5"}
    assert logs == [
        "check_forecast",
        "plan",
        "select",
        "group_by_supplier",
        "draft_purchase_orders",
        "request_human_approval",
    ]
    # The ports contract has no way to approve, submit or send an order.
    assert not any(
        k in f.name for f in graph.ProcurementPorts.__dataclass_fields__.values() for k in ("approve", "submit", "send")
    )


def test_graph_no_action_and_step_limit():
    logs, drafted, approvals = [], [], []
    out = graph.run(_fake_ports([], logs, drafted, approvals), {})
    assert out["outcome"] == "no_action" and not drafted

    with pytest.raises(graph.StepLimitExceeded):
        graph.run(_fake_ports([], [], [], []), {}, max_steps=2)

    out = graph.run(_fake_ports([], [], [], [], forecast=False), {"allow_forecast_refresh": False})
    assert out["outcome"] == "no_action"


# ---- Claude provider loop with a scripted client ----------------------------------------------------------


class _Block(SimpleNamespace):
    pass


class _ScriptedClient:
    """Returns pre-baked Messages API responses; records each request."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.requests.append(kw)
        return self.responses.pop(0)


def _resp(stop, *blocks):
    return SimpleNamespace(stop_reason=stop, content=list(blocks), model="claude-opus-5-5")


# ---- end to end -------------------------------------------------------------------------------------------


def test_assistant_and_procurement_agent(client, db, monkeypatch):
    seed_demo(db, days=200, n_medicines=8, branches=2)
    db.commit()
    h = _login(client)
    assert client.post(f"{API}/ai/forecast/run", headers=h, json={}).status_code == 200

    # Rule-based fallback (no API key in tests): clearly labelled, grounded in a real tool call.
    st = client.get(f"{API}/assistant/status", headers=h).json()
    assert st["mode"] == "rule_based"
    r = client.post(f"{API}/assistant/chat", headers=h, json={"message": "Which medicines may run out soon?"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["provider"] == "rule_based" and body["generated_by_llm"] is False
    assert body["tool_calls"][0]["tool"] == "get_stockout_risk" and body["tool_calls"][0]["status"] == "ok"
    assert "rule-based assistant" in body["answer"]
    conv = body["conversation_id"]

    r = client.post(
        f"{API}/assistant/chat",
        headers=h,
        json={"message": "How much Pantoprazole stock do we have?", "conversation_id": conv},
    )
    assert r.json()["tool_calls"][0]["tool"] == "get_stock_level"
    hist = client.get(f"{API}/assistant/conversations/{conv}", headers=h).json()
    assert [m["role"] for m in hist["messages"]] == ["user", "assistant", "user", "assistant"]

    # Knowledge base: upload, then retrieval with citations.
    doc = (
        "Cold chain SOP\n\nInsulin and vaccines must be stored between 2 and 8 degrees Celsius. Record the fridge "
        "temperature twice daily.\n\nReturns policy\n\nNear-expiry stock is returned to the distributor 90 days "
        "before expiry where the supplier agreement allows it."
    )
    r = client.post(
        f"{API}/knowledge/documents",
        headers=h,
        data={"title": "Store SOPs"},
        files={"file": ("sops.md", doc.encode(), "text/markdown")},
    )
    assert r.status_code == 201, r.text
    r = client.post(
        f"{API}/assistant/chat",
        headers=h,
        json={"message": "What does our SOP say about fridge temperature for insulin?"},
    )
    out = r.json()
    assert out["tool_calls"][0]["tool"] == "search_knowledge_base"
    assert out["citations"] and out["citations"][0]["title"] == "Store SOPs"
    assert "2 and 8 degrees" in out["citations"][0]["text"]
    bad = client.post(
        f"{API}/knowledge/documents",
        headers=h,
        data={"title": "Bin"},
        files={"file": ("x.exe", b"MZ", "application/octet-stream")},
    )
    assert bad.status_code == 422

    # Claude loop with a scripted client: the pharmacist lacks supplier:read, so that tool is not offered and a
    # forced call is denied by the executor and audited.
    ph = _login(client, "pharmacist@nodus-demo.example.com")
    fake = _ScriptedClient(
        [
            _resp(
                "tool_use",
                _Block(type="text", text="Checking."),
                _Block(type="tool_use", id="t1", name="get_expiring_batches", input={"days": 60}),
                _Block(type="tool_use", id="t2", name="get_supplier_performance", input={}),
            ),
            _resp("end_turn", _Block(type="text", text="Two batches expire soon (get_expiring_batches).")),
        ]
    )
    monkeypatch.setattr(assistant_service, "_provider_override", ClaudeProvider("k", "claude-opus-5-5", client=fake))
    r = client.post(f"{API}/assistant/chat", headers=ph, json={"message": "What expires in the next 2 months?"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["provider"] == "anthropic:claude-opus-5-5" and out["generated_by_llm"] is True
    assert [(c["tool"], c["status"]) for c in out["tool_calls"]] == [
        ("get_expiring_batches", "ok"),
        ("get_supplier_performance", "denied"),
    ]
    offered = {t["name"] for t in fake.requests[0]["tools"]}
    assert "get_supplier_performance" not in offered and "get_expiring_batches" in offered
    tool_results = fake.requests[1]["messages"][-1]["content"]
    assert tool_results[1]["is_error"] is True and tool_results[0]["tool_use_id"] == "t1"
    assert fake.requests[0]["model"] == "claude-opus-5-5"
    monkeypatch.setattr(assistant_service, "_provider_override", None)

    execs = client.get(f"{API}/assistant/tool-executions", headers=h).json()
    assert {"ok", "denied"} <= {e["status"] for e in execs}
    assert client.get(f"{API}/assistant/conversations/{conv}", headers=ph).status_code == 404  # not their chat

    # Procurement agent: pharmacist cannot start it.
    assert client.post(f"{API}/agents/workflows/procurement", headers=ph, json={}).status_code == 403

    key = {"Idempotency-Key": "proc-run-1"}
    r = client.post(
        f"{API}/agents/workflows/procurement", headers={**h, **key}, json={"only_urgent": False, "service_level": 0.99}
    )
    assert r.status_code == 201, r.text
    wf = r.json()
    assert wf["status"] in ("awaiting_approval", "no_action"), wf
    assert [log["node"] for log in wf["logs"]][:2] == ["check_forecast", "plan"]
    again = client.post(f"{API}/agents/workflows/procurement", headers={**h, **key}, json={})
    assert again.status_code == 200 and again.json()["id"] == wf["id"]

    assert wf["status"] == "awaiting_approval", "demo data should yield at least one recommendation"
    drafts = wf["state"]["drafts"]
    for d in drafts:
        po = client.get(f"{API}/purchase-orders/{d['id']}", headers=h).json()
        assert po["status"] == "draft" and po["source"] == "agent"
    pending = client.get(f"{API}/agents/approvals", headers=h).json()
    assert len(pending) == len(drafts)

    first, *rest = pending
    assert (
        client.post(f"{API}/agents/approvals/{first['id']}/decision", headers=ph, json={"approve": True}).status_code
        == 403
    )
    r = client.post(f"{API}/agents/approvals/{first['id']}/decision", headers=h, json={"approve": True, "note": "ok"})
    assert r.status_code == 200, r.text
    assert r.json()["purchase_order"]["status"] == "approved" and r.json()["approval"]["status"] == "approved"
    for a in rest:
        client.post(f"{API}/agents/approvals/{a['id']}/decision", headers=h, json={"approve": False})
    final = client.get(f"{API}/agents/workflows/{wf['id']}", headers=h).json()
    assert final["status"] == "completed"  # one approved, the rest declined
    assert all(a["status"] != "pending" for a in final["approvals"])


def test_claude_account_problem_is_explained(caplog):
    """A billing/auth rejection yields a clear message and logs the API's reason (not just the status)."""
    import anthropic
    import httpx

    class _Failing:
        def __init__(self):
            self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

        def _create(self, **kw):
            resp = httpx.Response(400, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
            raise anthropic.BadRequestError("Your credit balance is too low", response=resp, body=None)

    provider = ClaudeProvider(api_key="test", model="claude-opus-5-5", client=_Failing())
    with caplog.at_level("WARNING"):
        reply = provider.reply([], "hello", [], lambda call: None, "")
    assert "billing" in reply.text and reply.stop_reason == "api_error"
    assert any("credit balance" in str(getattr(r, "error", "")) for r in caplog.records)

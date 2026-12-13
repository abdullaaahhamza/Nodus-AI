"""Health probes, request id propagation, security headers and Prometheus metrics."""

from __future__ import annotations


def test_health_and_observability(client):
    r = client.get("/health/live")
    assert r.status_code == 200
    assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["X-Frame-Options"] == "DENY"
    assert client.get("/health/ready").status_code == 200

    r = client.get("/health/live", headers={"X-Request-ID": "req-abc-123"})
    assert r.headers["X-Request-ID"] == "req-abc-123"

    m = client.get("/metrics")
    assert m.status_code == 200 and "http_requests_total" in m.text


def test_log_context_reaches_sync_routes(client, owner):
    """Structured logs from inside a (threadpooled) route carry the caller's org and user ids."""
    from fastapi import Depends

    from app.api.deps import AuthContext, require
    from app.core.logging import org_id_var, user_id_var
    from app.main import app

    @app.get("/__test/log-ctx")
    def _probe(ctx: AuthContext = Depends(require("inventory:read"))):
        return {"org": org_id_var.get(), "user": user_id_var.get(), "want_org": str(ctx.org_id)}

    try:
        body = client.get("/__test/log-ctx", headers=owner).json()
    finally:
        app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", "") != "/__test/log-ctx"]
    assert body["org"] == body["want_org"] and body["user"]

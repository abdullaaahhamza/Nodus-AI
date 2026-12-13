"""Test harness. Uses an in-memory SQLite database by default; set TEST_DATABASE_URL to a PostgreSQL URL to
run the same suite against PostgreSQL (recommended in CI, which does this)."""

from __future__ import annotations

import os

os.environ["ENVIRONMENT"] = "test"  # always: an inherited value (e.g. from .env in Docker) would enable Redis etc.
os.environ["ANTHROPIC_API_KEY"] = ""  # tests must never call (or bill) a real LLM API
os.environ["OPENROUTER_API_KEY"] = ""
os.environ["LLM_PROVIDER"] = "auto"
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "sqlite://")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.core.ratelimit import limiter  # noqa: E402
from app.db import models  # noqa: E402
from app.db.session import build_engine, set_engine  # noqa: E402
from app.integrations.email import outbox  # noqa: E402
from app.main import app  # noqa: E402

PASSWORD = "Str0ng!Passw0rd"


@pytest.fixture()
def engine():
    eng = build_engine(os.environ["DATABASE_URL"])
    models.Base.metadata.drop_all(eng)
    models.Base.metadata.create_all(eng)
    set_engine(eng)
    limiter.reset()
    outbox.clear()
    yield eng
    eng.dispose()


@pytest.fixture()
def client(engine):
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def db(engine):
    from app.db.session import session_factory

    s = session_factory()()
    yield s
    s.close()


def register(client: TestClient, email: str = "owner@demo.in", org: str = "Demo Pharmacy") -> dict:
    r = client.post(
        "/api/v1/auth/register",
        json={
            "organization_name": org,
            "full_name": "Owner One",
            "email": email,
            "password": PASSWORD,
            "branch_name": "Indiranagar",
            "branch_code": "BLR01",
            "state": "Karnataka",
            "state_code": "29",
        },
    )
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture()
def owner(client) -> dict:
    return register(client)


def branch_id(client: TestClient, headers: dict) -> str:
    return client.get("/api/v1/branches", headers=headers).json()[0]["id"]

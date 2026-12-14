"""Settings and endpoints used when running serverless (Vercel): cron endpoints, DB URL handling, pooling."""

from __future__ import annotations

import pytest

from app.core.config import Settings, get_settings


@pytest.fixture()
def cron_secret(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "s3cret-value-for-tests")
    get_settings.cache_clear()
    yield "s3cret-value-for-tests"
    get_settings.cache_clear()


def test_cron_disabled_without_secret(client):
    assert client.get("/api/v1/cron/expiry-sweep").status_code == 404


def test_cron_requires_bearer_secret(client, owner, cron_secret):
    assert client.get("/api/v1/cron/expiry-sweep").status_code == 401
    assert client.get("/api/v1/cron/expiry-sweep", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/v1/cron/nope", headers={"Authorization": f"Bearer {cron_secret}"}).status_code == 404
    for job in ("expiry-sweep", "low-stock-alerts", "nightly-forecast"):
        r = client.get(f"/api/v1/cron/{job}", headers={"Authorization": f"Bearer {cron_secret}"})
        assert r.status_code == 200, r.text
        assert r.json()["job"] == job and isinstance(r.json()["result"], dict)


@pytest.mark.parametrize(
    "given",
    ["postgres://u:p@host/db?sslmode=require", "postgresql://u:p@host/db?sslmode=require"],
)
def test_hosted_postgres_urls_use_psycopg(given):
    assert Settings(database_url=given).database_url == "postgresql+psycopg://u:p@host/db?sslmode=require"


def test_serverless_flag_from_vercel_env_and_no_pool(monkeypatch):
    from sqlalchemy.pool import NullPool

    from app.db.session import build_engine

    monkeypatch.setenv("VERCEL", "1")
    get_settings.cache_clear()
    try:
        assert get_settings().serverless is True
        engine = build_engine("postgresql+psycopg://u:p@localhost:5432/db")
        assert isinstance(engine.pool, NullPool)
    finally:
        get_settings.cache_clear()

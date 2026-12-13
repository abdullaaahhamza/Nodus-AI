# Nodus AI

Multi-tenant pharmacy operations and intelligence platform for the Indian market. It covers:

* batch-level inventory with FEFO allocation and an immutable stock ledger;
* GST-aware POS;
* purchasing;
* demand forecasting with censored-demand handling, stockout and expiry risk, and reorder optimisation;
* anomaly detection;
* a permission-scoped assistant;
* an approval-gated procurement agent.

> **Status:** backend with 51 passing tests (on SQLite and PostgreSQL); the frontend builds; the full Docker stack runs on PostgreSQL and
> passes a manual smoke test. CI has not run yet (no remote repository). See [docs/05-implementation-status.md](docs/05-implementation-status.md) before relying on
> anything. Nodus makes no claim of regulatory or tax compliance; see [docs/07-compliance.md](docs/07-compliance.md).

## Repository layout

```
backend/      FastAPI modular monolith (app/modules/<domain>), Alembic migrations, tests, Dockerfile
ai_engine/    Pure ML: features, forecasting tournament, risk models, optimisation (OR-Tools), anomaly detection
genai/        LLM providers (Claude + rule-based fallback), tool specs, TF-IDF retrieval
agents/       LangGraph procurement workflow (ports-based; drafts only)
frontend/     React + TypeScript + Vite + Tailwind SPA
docs/         SRS, architecture, database, RBAC, status, integrations, compliance, AI/ML, security, deployment
```

## Quick start (development, Windows PowerShell)

Backend (requires [uv](https://docs.astral.sh/uv/)), using SQLite for a quick look:

```powershell
cd backend; uv sync
```

```powershell
$env:DATABASE_URL = "sqlite:///./nodus-dev.db"; $env:PYTHONPATH = ".."; uv run alembic upgrade head
```

```powershell
$env:DATABASE_URL = "sqlite:///./nodus-dev.db"; $env:PYTHONPATH = ".."; uv run python scripts/seed_demo.py --days 400
```

```powershell
$env:DATABASE_URL = "sqlite:///./nodus-dev.db"; $env:PYTHONPATH = ".."; uv run uvicorn app.main:app --reload
```

API docs are at http://localhost:8000/api/docs. The demo tenant's owner is `owner@nodus-demo.example.com`, with the
password printed in `backend/app/demo/seed.py` (or the one you pass via `--password`). All demo data is synthetic.

Frontend (requires Node.js 20+):

```powershell
cd frontend; npm install; npm run dev
```

The app runs at http://localhost:5173 and proxies `/api` to :8000.

Tests:

```powershell
cd backend; uv run pytest
```

Everything with Docker: copy `.env.example` to `.env`, set `POSTGRES_PASSWORD` and `JWT_SECRET`, then run
`docker compose up -d --build`. The app is served on `WEB_PORT` (default 8080; change it if that port is taken). See [docs/10-deployment.md](docs/10-deployment.md).

## Assistant

Set `OPENROUTER_API_KEY` to use a free OpenRouter model (default `nvidia/nemotron-3-ultra-550b-a55b:free`; rate-limited,
and check the privacy note in docs/06-integrations.md), or `ANTHROPIC_API_KEY` to use Claude (`claude-opus-5-5`). Both
answer using read-only tools over your data.
Without a key, the assistant runs in a clearly labelled rule-based mode. Details are in
[docs/08-ai-ml.md](docs/08-ai-ml.md) and [docs/06-integrations.md](docs/06-integrations.md).

## Documentation

1. [Requirements and gap analysis](docs/01-SRS.md)
2. [Architecture](docs/02-architecture.md)
3. [Database](docs/03-database.md)
4. [Roles and permissions](docs/04-rbac.md)
5. [Implementation status](docs/05-implementation-status.md)
6. [Integrations](docs/06-integrations.md)
7. [Compliance-related configuration](docs/07-compliance.md)
8. [AI, ML and agents](docs/08-ai-ml.md)
9. [Security](docs/09-security.md)
10. [Deployment](docs/10-deployment.md)

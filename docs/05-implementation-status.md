# Nodus AI — Implementation status

Last updated 2026-12-14. The status values below are deliberately conservative:

* **Done (tested)**: implemented and covered by automated tests in `backend/tests` (62 tests, all passing on both SQLite and PostgreSQL 16, locally and in GitHub Actions).
* **Done (untested)**: code is written but nothing has executed it in this environment.
* **Partial**: works, with stated gaps.
* **Planned**: designed or referenced, not built.

Passing tests is not production readiness. Staging verification on PostgreSQL, load and penetration testing,
and professional tax and regulatory review are still required (see the release gates at the end).

## Platform

| Area | Status | Notes / evidence |
|---|---|---|
| Registration, login, refresh rotation with reuse detection, logout, lockout, password reset, email verification, invites, TOTP MFA, login history | Done (tested) | `test_auth.py` |
| RBAC: 12 tenant system roles plus platform super-admin flag, custom roles, location-scoped assignments, backend enforcement | Done (tested) | `test_auth.py`, `test_inventory.py`, `test_assistant_agents.py`; matrix in `04-rbac.md` |
| Tenant isolation (application layer) | Done (tested) | `test_tenant_isolation.py` |
| PostgreSQL RLS policies and append-only audit trigger | Partial | Migration `0002_rls_audit` applied on PostgreSQL 16 in the Docker stack (36 policies, audit triggers present). Policies are not binding while the API uses the table-owner role (see `03-database.md`). |
| Audit log | Done (tested) | Every mutating service writes `audit_logs`. |
| Subscription plans, 14-day trial, feature gating | Partial | Gating enforced for forecasting, assistant and agents; no payment gateway. |
| Platform super-admin endpoints | Planned | |
| Rate limiting | Done | Redis with an in-memory fallback (single process only). The Vercel deployment has no Redis, so limits there are per function instance. |
| Observability: JSON logs, request ids, `/health/*`, Prometheus `/metrics` | Done (tested) | `test_health.py`. Logs now carry the org and user ids; they were always null before. |

## Operations

| Area | Status | Notes / evidence |
|---|---|---|
| Medicine catalogue, search, CSV/XLSX import with dry run and duplicate detection | Done (tested) | |
| Batches, FEFO allocation, immutable stock ledger, stock-in/out, transfers, blocking, reconciliation, recalls | Done (tested) | `test_inventory.py` |
| Adjustments with different-approver rule above a threshold | Done (tested) | |
| Expired and recalled stock blocked at sale | Done (tested) | `test_sales.py` |
| POS: GST-inclusive MRP maths, CGST/SGST vs IGST, discounts with cap, multi-tender, idempotent checkout, FY invoice series, returns, cancellation, PDF invoice | Done (tested) | `test_sales.py` |
| Prescription capture for Schedule H/H1/X | Done (tested) | Captures a reference only; no e-prescription verification. |
| Purchasing: PO lifecycle, goods receipt creating batches, over-receipt guard, duplicate supplier-invoice guard | Done (tested) | `test_purchasing.py` |
| Supplier performance (on-time, lead time, fill rate, score) | Done (tested) | Score withheld below 3 receipts. |
| Dashboard and reports (sales, inventory, expiry, suppliers), CSV/XLSX export with formula-injection guard | Done (tested) | `test_ai_api.py` |
| Scheduled jobs: expiry sweep, near-expiry and low-stock alerts, nightly forecast | Done (tested) | `test_jobs.py` calls the job functions directly. All three tasks ran through the real Celery worker in Docker, and a repeat run raised no duplicate alerts. The beat schedule loads with the Asia/Kolkata timezone. A run fired by beat at its scheduled time has not been observed yet. On Vercel the same jobs are HTTP endpoints (`/api/v1/cron/*`, Bearer `CRON_SECRET`) called by Vercel Cron: `test_serverless.py`, and all three ran against PostgreSQL in a Vercel-like container. A run fired by Vercel Cron has not been observed yet. |
| Notifications: in-app, plus email (console or SMTP) | Partial | Read state is shared by everyone in the audience, not per user. SMS and WhatsApp are planned. |
| Tax-rate master with review status | Partial | The table exists; no rates are seeded. Medicine GST must be one of the standard slabs, but the slab assignment is **not verified** by a tax professional. |
| Versioned regulatory-rules table | Planned | |
| Upload malware scanning | Planned | Only CSV/XLSX and UTF-8 text are accepted today. |

## AI / ML / GenAI

| Area | Status | Notes / evidence |
|---|---|---|
| Demand forecasting tournament (seasonal naive, MA-28, Holt-Winters, global LightGBM quantile), censored-demand handling, time-based validation and test, P10/P50/P90 | Done (tested) | `test_ai_engine.py` (synthetic data only) |
| Model registry with metrics, parameters, data summary and a demo-data flag | Done (tested) | |
| Stockout risk (analytical, normal approximation) | Done (tested) | A trained classifier exists in `ai_engine/stockout` but is **not wired** into the service. |
| Expiry risk (FEFO consumption against forecast demand) | Done (tested) | |
| Reorder optimisation (safety stock, reorder point, EOQ, MOQ, pack multiple, shelf life) plus CP-SAT budget allocation | Done (tested) | Shelf life is a fixed 540 days, not taken per medicine. |
| Anomaly detection (IsolationForest plus robust-z rules) with a review workflow | Done (tested) | |
| Customer and medicine clustering | Planned | |
| Assistant: 9 permission-scoped read-only tools, audited tool executions, conversation history | Done (tested) | `test_assistant_agents.py` |
| Assistant on Claude (Anthropic SDK manual tool loop) | Partial | Tested with a scripted fake client. A live call reached the API but was rejected because the account had no credit, so a full live answer is still unverified. Account or billing errors now show a clear message. |
| Assistant on OpenRouter (free models; OpenAI-compatible tool loop) | Done (tested) | `test_openrouter.py`, plus a live question on 2026-12-13: 5 audited tool calls and a grounded answer. The primary free model was busy, so a free fallback answered; the answering model is recorded per message. |
| Assistant on the Vercel deployment | Partial | The live Assistant page shows OpenRouter once `OPENROUTER_API_KEY` is set in Vercel (confirmed 2026-12-14). A live answer through Vercel was not checked by the build team. |
| Assistant rule-based fallback (no LLM) | Done (tested) | Labelled `rule_based` in the API and UI. |
| Knowledge base: upload .txt/.md, chunking, TF-IDF retrieval with citations | Done (tested) | Lexical, not semantic. A pgvector embedding adapter is planned. |
| Procurement agent (LangGraph): forecast freshness → plan → select → group by supplier → draft POs → human approval; execution logs, idempotency, step limit | Done (tested) | The agent has no approve, submit or send capability (asserted in tests). |

## Frontend, DevOps and docs

| Area | Status | Notes |
|---|---|---|
| React/TS/Vite/Tailwind app: login, register, dashboard, POS, inventory, purchase orders and goods receipt, AI insights, assistant, agents and approvals, alerts | Done (built) | Type-checks and builds cleanly. Every page clicked through in a browser against the Docker stack, including a full POS sale. This found and fixed a crash on the Assistant page and a logout-on-restart bug. There are no automated UI tests. The JS bundle is 728 kB (code-splitting not done yet). |
| Frontend pages for users and roles, suppliers, medicine import, reports export, settings | Planned | The APIs exist. |
| Dockerfiles, docker-compose (Postgres+pgvector, Redis, migrate, API, worker, beat, nginx) | Done (run locally) | All images build and all services are healthy. A smoke test through nginx on PostgreSQL passed: login, dashboard, inventory, batches, reports, forecast, recommendations, anomalies, quote, checkout, invoice PDF, assistant, and agent run reaching `awaiting_approval`. Running on PostgreSQL found and fixed two bugs SQLite hid: a GROUP BY in the batch stock query, and the row lock used by stock-in, goods receipt, transfers and adjustments. |
| GitHub Actions: ruff, pytest, migrations on PostgreSQL, frontend typecheck and build, image builds, gitleaks, Vercel `requirements.txt` freshness | Done (run) | Passing on every push to the private GitHub repository (latest: 2026-12-14). |
| Alembic migrations | Done (tested) | `test_migrations.py` on SQLite; `upgrade head` also run on PostgreSQL 16 in Docker. Downgrade on PostgreSQL is run by CI only. |
| Vercel deployment (free Hobby plan): API as one Python function (`index.py`, `vercel.json`), website as a second project (`frontend/vercel.json`, Root Directory `frontend`) forwarding `/api` and `/health`; Neon Postgres; Vercel Cron for the scheduled jobs | Done (run live) | Live since 2026-12-14 and redeployed from GitHub on each push to `main`. Checked live: health with database, login refusal and 401s, cron endpoints refuse requests without the secret, security headers, SPA routes, sign-in with the demo account. Measured: 489 MB of Linux packages against the 500 MB Python limit, about 265 MB peak memory against 2 GB. Hobby is for non-commercial use only. Requests through the website time out after 120 s, so a forecast run from the page may fail there. Steps in `10-deployment.md`. |
| Demo tenant on a remote database (`seed_demo.py --build-locally`) | Done (tested) | Builds in memory and copies in batches; row-by-row seeding to Neon was too slow and the connection dropped. `test_demo_transfer.py`, plus a full-size run on PostgreSQL (42,069 rows in 18 s; the printed password signed in). Used to seed the live demo. |
| Load tests (k6) | Planned | The NFR latency targets are unmeasured. |

## Release gates still open

1. ~~Run CI on GitHub.~~ Done: CI passes on every push, including the PostgreSQL test run.
2. Staging on PostgreSQL with a non-owner API role, so the RLS policies are binding (needs the bypass role for auth flows).
3. Load test POS checkout and the dashboard against the NFR targets.
4. Security review and penetration test; an httpOnly refresh-cookie mode. (HTTPS and HSTS are on for the Vercel deployment, not yet for Docker.)
5. Professional verification of GST slabs and HSN mapping, and of the Schedule H/H1/X handling, per state.
6. Forecast accuracy measured on **real** tenant history before any accuracy claim. Today's metrics are on synthetic data.
7. A commercial hosting plan (Vercel Pro or the Docker deployment) before any real pharmacy uses the system.

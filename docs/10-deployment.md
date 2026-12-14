# Nodus AI — Deployment guide

Two supported targets: **Docker Compose** on one host (below), or **Vercel** (frontend and API as two Vercel
projects; see [Vercel](#vercel)).

## Single host with Docker Compose

1. Copy `.env.example` to `.env`. Set `POSTGRES_PASSWORD` and `JWT_SECRET` (48+ random bytes). Set
   `ENVIRONMENT=production` for real use, and optionally `ANTHROPIC_API_KEY` plus SMTP settings.
2. Run `docker compose up -d --build`. The services start in this order:
   1. `db` and `redis`;
   2. `migrate` (`alembic upgrade head`), which runs once;
   3. `api` on :8000, plus `worker` and `beat` (Celery);
   4. `web` (nginx serving the SPA and proxying `/api`) on `WEB_PORT` (default :8080).
3. Put a TLS-terminating reverse proxy or load balancer in front of `web`, and enable HSTS there.
4. Optional, never in production: load the synthetic demo tenant with
   `docker compose run --rm api python scripts/seed_demo.py --password '<choose one>'`.

## Scheduled jobs (Celery beat, Asia/Kolkata)

| Job | When | What |
|---|---|---|
| `nodus.expiry_sweep` | 00:30 daily | Marks expired batches; raises near-expiry alerts at 30/60/90/180 days (de-duplicated) |
| `nodus.nightly_forecast` | 02:00 daily | For organisations whose plan includes forecasting: retrains or forecasts (at most once per 20 h), then runs anomaly detection |
| `nodus.low_stock_alerts` | 07:00 daily | Alerts for out-of-stock and below-reorder-level items |

Each organisation runs in its own session and transaction, so one tenant's failure is logged without affecting
the others.

## Production checklist

- [ ] Managed PostgreSQL 16 with PITR backups; restores tested.
- [ ] API connects as a **non-owner** role, with migrations run by the owner role (makes RLS binding; needs the
      auth-flow bypass role described in 03-database).
- [ ] Redis with persistence. Rate limiting depends on it being shared across API replicas.
- [ ] `ENVIRONMENT=production` (refuses the development JWT secret); `CORS_ORIGINS` and `FRONTEND_URL` set to
      the real domain.
- [ ] Secrets kept in the platform's secret store, not in files on disk.
- [ ] Log shipping (JSON on stdout) and Prometheus scraping of `/metrics`; alerts on 5xx rate and job failures.
- [ ] Forecast runs are synchronous in the API. Keep the nginx `proxy_read_timeout` (300 s) or rely on the nightly job.
- [ ] Penetration test and dependency audit before go-live.

## Running locally without Docker (development)

See the README for the PowerShell commands: SQLite or local PostgreSQL, the API with `uvicorn`, and the frontend
with `npm run dev`.

## Vercel

Two Vercel projects are created from the same Git repository:

| Project | Root Directory | What it serves |
|---|---|---|
| API (e.g. `nodus-api`) | repository root | `index.py` → the FastAPI app as one Python function; `vercel.json` adds the three scheduled jobs (Vercel Cron). Dependencies come from the root `requirements.txt`. |
| Web (e.g. `nodus-web`) | `frontend` | The Vite build. `frontend/vercel.json` forwards `/api/*` and `/health/*` to the API project, so the browser only ever talks to one origin. |

What changes compared with Docker:

* **No Celery worker or beat.** Vercel Cron calls `GET /api/v1/cron/{expiry-sweep,nightly-forecast,low-stock-alerts}`
  with `Authorization: Bearer $CRON_SECRET`. The schedules are in UTC: 19:00, 20:30 and 01:30, which are 00:30, 02:00
  and 07:00 IST. On the Hobby plan each one fires at some point within its scheduled hour. The endpoints are
  disabled (404) when `CRON_SECRET` is empty.
* **Function limits.** Each request, and each cron run, may last up to 300 s on Hobby. The nightly forecast loops
  over every organisation inside one run, which is fine for a handful of pharmacies. With many tenants, split it
  or move to the Docker deployment. Requests forwarded from the web project time out after 120 s.
* **Bundle size and memory.** Measured on 2026-12-14: the Linux packages in `requirements.txt` unpack to 489 MB, just
  under Vercel's 500 MB Python limit, and the app peaks at about 265 MB of memory after loading (Hobby allows
  2 GB). If a dependency upgrade pushes the bundle over 500 MB, set `VERCEL_SUPPORT_LARGE_FUNCTIONS=1` (large
  functions beta, up to 5 GB). Cold starts take several seconds while the ML libraries load.
* **Database.** Use a hosted PostgreSQL such as Neon from the Vercel Marketplace. Use its **pooled** connection
  string as `DATABASE_URL`: the app opens no connection pool of its own on Vercel (`VERCEL=1` is detected). Both
  `postgres://` and `postgresql://` URLs are accepted.
* **Migrations are not run by Vercel.** Run them yourself after each release that adds one (see step 4).
* **Rate limiting** is per instance unless `REDIS_URL` points at a hosted Redis (e.g. Upstash). Leave it empty
  otherwise.
* **Commercial use.** Vercel's Hobby plan is for personal, non-commercial use, so a live pharmacy needs Vercel
  Pro.

### Steps

1. Push the repository to GitHub.
2. **API project.** In Vercel, choose Add New → Project, import the repository, and leave Root Directory as the
   repository root. Add these environment variables:

   | Variable | Value |
   |---|---|
   | `ENVIRONMENT` | `production` |
   | `JWT_SECRET` | 48+ random characters |
   | `CRON_SECRET` | 32+ random characters |
   | `DATABASE_URL` | Neon pooled connection string (added automatically if you attach Neon from the Storage tab) |
   | `REDIS_URL` | empty, or an Upstash `rediss://` URL |
   | `OPENROUTER_API_KEY` / `ANTHROPIC_API_KEY` | optional |
   | `FRONTEND_URL` | the web project's URL |

   Deploy, then open `https://<api-domain>/health/live`; it should return `{"status":"ok"}`.
3. **Web project.** Replace `API_HOST_PLACEHOLDER` in `frontend/vercel.json` with the API domain (for example
   `nodus-api.vercel.app`) and push. Then import the repository again as a second project, set Root Directory to
   `frontend`, and deploy.
4. **Migrations**, from your machine, using Neon's **direct** (unpooled) connection string. No Docker needed:

   ```powershell
   cd backend; $env:DATABASE_URL = "<direct connection string>"; uv run alembic upgrade head; Remove-Item Env:DATABASE_URL
   ```
5. *Optional demo tenant* (synthetic data, flagged `is_demo`). Build it locally and copy it over in batches:
   seeding row by row over the internet is slow and hosted databases may drop the long transaction.

   ```powershell
   cd backend; $env:DATABASE_URL = "<direct connection string>"; uv run python scripts/seed_demo.py --days 180 --build-locally; Remove-Item Env:DATABASE_URL
   ```

   The owner password is random and printed once.
6. Open the web URL, register your pharmacy, and sign in.

Regenerate `requirements.txt` whenever backend dependencies change (CI fails if it is stale):
`cd backend; uv run python scripts/export_vercel_requirements.py`.

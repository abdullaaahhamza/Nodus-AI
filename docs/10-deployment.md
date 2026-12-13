# Nodus AI — Deployment guide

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

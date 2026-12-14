"""Scheduled jobs over HTTP, for platforms without a long-running scheduler (Vercel Cron).

Vercel calls each path with GET and `Authorization: Bearer <CRON_SECRET>`. The endpoints are disabled (404) unless
CRON_SECRET is set. Jobs are idempotent: alerts are de-duplicated and the forecast skips recent runs, so a missed or
repeated invocation is harmless. The Celery beat schedule (docker-compose) calls the same functions.
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Header, HTTPException

from app.core.config import get_settings
from app.workers import jobs

router = APIRouter(prefix="/cron", tags=["cron"], include_in_schema=False)

_JOBS = {
    "expiry-sweep": jobs.expiry_sweep,
    "low-stock-alerts": jobs.low_stock_alerts,
    "nightly-forecast": jobs.nightly_forecast,
}


@router.get("/{job}")
def run_job(job: str, authorization: str | None = Header(default=None)) -> dict:
    secret = get_settings().cron_secret
    if not secret or job not in _JOBS:
        raise HTTPException(status_code=404)
    if not hmac.compare_digest((authorization or "").encode(), f"Bearer {secret}".encode()):
        raise HTTPException(status_code=401)
    return {"job": job, "result": _JOBS[job]()}

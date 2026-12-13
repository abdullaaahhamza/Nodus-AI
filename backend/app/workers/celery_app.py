"""Celery worker + beat schedule. Run with:

celery -A app.workers.celery_app worker -l info
celery -A app.workers.celery_app beat -l info
"""

from __future__ import annotations

from celery import Celery
from celery.schedules import crontab

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.workers import jobs

settings = get_settings()
configure_logging()

celery = Celery("nodus", broker=settings.redis_url, backend=settings.redis_url)
celery.conf.update(
    timezone="Asia/Kolkata",
    enable_utc=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_time_limit=60 * 60,
    beat_schedule={
        "expiry-sweep": {"task": "nodus.expiry_sweep", "schedule": crontab(hour=0, minute=30)},
        "low-stock-alerts": {"task": "nodus.low_stock_alerts", "schedule": crontab(hour=7, minute=0)},
        "nightly-forecast": {"task": "nodus.nightly_forecast", "schedule": crontab(hour=2, minute=0)},
    },
)


@celery.task(name="nodus.expiry_sweep")
def expiry_sweep() -> dict:
    return jobs.expiry_sweep()


@celery.task(name="nodus.low_stock_alerts")
def low_stock_alerts() -> dict:
    return jobs.low_stock_alerts()


@celery.task(name="nodus.nightly_forecast")
def nightly_forecast() -> dict:
    return jobs.nightly_forecast()

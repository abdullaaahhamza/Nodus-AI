"""Fixed-window rate limiter. Uses Redis when reachable, otherwise an in-process window (single node only)."""

from __future__ import annotations

import logging
import threading
import time

from app.core.config import get_settings
from app.core.errors import RateLimited

log = logging.getLogger("nodus.ratelimit")


class RateLimiter:
    def __init__(self) -> None:
        self._local: dict[str, tuple[int, int]] = {}
        self._lock = threading.Lock()
        self._redis = None
        settings = get_settings()
        if settings.environment != "test" and settings.redis_url:
            try:
                import redis

                client = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=0.3)
                client.ping()
                self._redis = client
            except Exception:  # noqa: BLE001 - fallback is intentional and logged
                log.warning("rate_limiter_using_memory_fallback")

    def hit(self, key: str, limit: int, window_seconds: int = 60) -> None:
        window = int(time.time() // window_seconds)
        bucket = f"rl:{key}:{window}"
        if self._redis is not None:
            count = self._redis.incr(bucket)
            if count == 1:
                self._redis.expire(bucket, window_seconds)
        else:
            with self._lock:
                stored_window, count = self._local.get(key, (window, 0))
                count = count + 1 if stored_window == window else 1
                self._local[key] = (window, count)
        if count > limit:
            raise RateLimited("Too many attempts. Please wait a minute and try again.")

    def reset(self) -> None:
        with self._lock:
            self._local.clear()


limiter = RateLimiter()

"""Minimal Prometheus text-format metrics (request count + latency histogram, ML inference latency)
without an extra dependency. Per-process; aggregate across replicas in Prometheus."""

from __future__ import annotations

import threading
from collections import defaultdict

_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests: dict[tuple, int] = defaultdict(int)
        self._hist: dict[tuple, list[int]] = {}
        self._sum: dict[tuple, float] = defaultdict(float)

    def _observe(self, name: str, labels: tuple, seconds: float) -> None:
        key = (name, labels)
        with self._lock:
            hist = self._hist.setdefault(key, [0] * (len(_BUCKETS) + 1))
            for i, bound in enumerate(_BUCKETS):
                if seconds <= bound:
                    hist[i] += 1
            hist[-1] += 1
            self._sum[key] += seconds

    def observe_request(self, method: str, path: str, status: int, seconds: float) -> None:
        with self._lock:
            self._requests[(method, path, status)] += 1
        self._observe("nodus_http_request_duration_seconds", (("method", method), ("path", path)), seconds)

    def observe_inference(self, task: str, seconds: float) -> None:
        self._observe("nodus_ml_inference_duration_seconds", (("task", task),), seconds)

    def render(self) -> str:
        lines = ["# TYPE nodus_http_requests_total counter"]
        with self._lock:
            for (method, path, status), count in sorted(self._requests.items()):
                lines.append(f'nodus_http_requests_total{{method="{method}",path="{path}",status="{status}"}} {count}')
            for (name, labels), hist in sorted(self._hist.items()):
                label_str = ",".join(f'{k}="{v}"' for k, v in labels)
                for bound, count in zip((*_BUCKETS, "+Inf"), hist, strict=True):
                    lines.append(f'{name}_bucket{{{label_str},le="{bound}"}} {count}')
                lines.append(f"{name}_count{{{label_str}}} {hist[-1]}")
                lines.append(f"{name}_sum{{{label_str}}} {self._sum[(name, labels)]:.6f}")
        return "\n".join(lines) + "\n"


metrics = Metrics()

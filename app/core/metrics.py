import math
import threading
from collections import Counter, defaultdict, deque
from typing import Any

RING_BUFFER_SIZE = 1000


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, math.ceil((pct / 100.0) * len(sorted_vals)) - 1))
    return round(sorted_vals[idx], 2)


class MetricsCollector:
    def __init__(self, max_entries: int = RING_BUFFER_SIZE):
        self._lock = threading.Lock()
        self._recent: deque[tuple[str, int, float, float]] = deque(maxlen=max_entries)
        self._status_counts: Counter[str] = Counter()
        self._cache_hits: Counter[str] = Counter()
        self._cache_misses: Counter[str] = Counter()
        self._slow_queries: int = 0

    def record_request(self, route: str, status_code: int, total_ms: float, db_ms: float = 0.0) -> None:
        with self._lock:
            self._recent.append((route, status_code, total_ms, db_ms))
            self._status_counts[str(status_code)] += 1

    def record_cache_hit(self, cache_name: str) -> None:
        with self._lock:
            self._cache_hits[cache_name] += 1

    def record_cache_miss(self, cache_name: str) -> None:
        with self._lock:
            self._cache_misses[cache_name] += 1

    def record_slow_query(self) -> None:
        with self._lock:
            self._slow_queries += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            by_route: dict[str, list[float]] = defaultdict(list)
            db_by_route: dict[str, list[float]] = defaultdict(list)
            for route, _status, total_ms, db_ms in self._recent:
                by_route[route].append(total_ms)
                db_by_route[route].append(db_ms)

            routes_summary: dict[str, dict[str, Any]] = {}
            for route, vals in sorted(by_route.items()):
                vals_sorted = sorted(vals)
                db_sorted = sorted(db_by_route[route])
                routes_summary[route] = {
                    "count": len(vals_sorted),
                    "p50Ms": _percentile(vals_sorted, 50),
                    "p95Ms": _percentile(vals_sorted, 95),
                    "dbP95Ms": _percentile(db_sorted, 95),
                }

            all_cache_names = sorted(set(self._cache_hits.keys()) | set(self._cache_misses.keys()))
            cache_summary = {
                name: {
                    "hits": self._cache_hits[name],
                    "misses": self._cache_misses[name],
                }
                for name in all_cache_names
            }

            return {
                "windowSize": len(self._recent),
                "slowQueries": self._slow_queries,
                "statusCounts": dict(self._status_counts),
                "cache": cache_summary,
                "routes": routes_summary,
            }

    def reset(self) -> None:
        with self._lock:
            self._recent.clear()
            self._status_counts.clear()
            self._cache_hits.clear()
            self._cache_misses.clear()
            self._slow_queries = 0


metrics = MetricsCollector()

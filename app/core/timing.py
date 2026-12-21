import contextvars
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager

from app.core.metrics import metrics

logger = logging.getLogger("erp-api")

SLOW_QUERY_THRESHOLD_MS = 1000.0

_db_time_ms: contextvars.ContextVar[float] = contextvars.ContextVar("db_time_ms", default=0.0)
_db_query_count: contextvars.ContextVar[int] = contextvars.ContextVar("db_query_count", default=0)


def reset_request_timing() -> None:
    _db_time_ms.set(0.0)
    _db_query_count.set(0)


def get_request_db_ms() -> float:
    return _db_time_ms.get()


def get_request_db_queries() -> int:
    return _db_query_count.get()


@contextmanager
def timed_query(kind: str, hdr_id: int | str | None = None, sql: str | None = None) -> Iterator[dict[str, int | None]]:
    """Measure a database query, accumulate request DB latency, and warn above SLOW_QUERY_THRESHOLD_MS."""
    meta: dict[str, int | None] = {"rows": None}
    start = time.perf_counter()
    try:
        yield meta
    finally:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        _db_time_ms.set(_db_time_ms.get() + elapsed_ms)
        _db_query_count.set(_db_query_count.get() + 1)

        row_info = f" rows={meta['rows']}" if meta["rows"] is not None else ""
        if elapsed_ms >= SLOW_QUERY_THRESHOLD_MS:
            metrics.record_slow_query()
            logger.warning(f"slow_query kind={kind} hdr_id={hdr_id} dur_ms={elapsed_ms:.1f}{row_info}")
        elif logger.isEnabledFor(logging.DEBUG):
            sql_preview = " ".join((sql or "").split())[:200] if sql else ""
            logger.debug(f"query kind={kind} hdr_id={hdr_id} dur_ms={elapsed_ms:.1f}{row_info} sql={sql_preview}")

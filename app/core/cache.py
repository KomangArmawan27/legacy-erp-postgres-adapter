import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, Generic, TypeVar

from app.core.metrics import metrics

logger = logging.getLogger("erp-api")

T = TypeVar("T")

_registered_caches: list["TTLCache[Any]"] = []
_registry_lock = threading.Lock()


class TTLCache(Generic[T]):
    """Thread-safe bounded TTL cache with per-key single-flight loading."""

    def __init__(self, name: str, ttl_getter: Callable[[], float] | float, maxsize: int = 512):
        self.name = name
        self._ttl_getter = ttl_getter if callable(ttl_getter) else (lambda: float(ttl_getter))
        self.maxsize = maxsize
        self._lock = threading.Lock()
        self._data: OrderedDict[Any, tuple[float, T]] = OrderedDict()
        self._key_locks: dict[Any, threading.Lock] = {}
        with _registry_lock:
            _registered_caches.append(self)

    def _ttl(self) -> float:
        return max(0.0, float(self._ttl_getter()))

    def get(self, key: Any) -> tuple[bool, T | None]:
        now = time.time()
        ttl = self._ttl()
        with self._lock:
            entry = self._data.get(key)
            if entry is not None:
                ts, val = entry
                if now - ts < ttl:
                    self._data.move_to_end(key)
                    metrics.record_cache_hit(self.name)
                    return True, val
                del self._data[key]
        return False, None

    def set(self, key: Any, value: T) -> None:
        now = time.time()
        with self._lock:
            self._data[key] = (now, value)
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def get_or_load(self, key: Any, loader: Callable[[], T]) -> T:
        hit, val = self.get(key)
        if hit:
            return val  # type: ignore[return-value]

        with self._lock:
            key_lock = self._key_locks.get(key)
            if key_lock is None:
                key_lock = threading.Lock()
                self._key_locks[key] = key_lock

        with key_lock:
            hit, val = self.get(key)
            if hit:
                return val  # type: ignore[return-value]

            metrics.record_cache_miss(self.name)
            loaded = loader()
            self.set(key, loaded)
            return loaded

    def invalidate(self, key: Any) -> None:
        with self._lock:
            self._data.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self._key_locks.clear()


def clear_all_caches() -> int:
    with _registry_lock:
        caches = list(_registered_caches)
    for c in caches:
        c.clear()
    return len(caches)


class Replay:
    def __init__(self, status: int, body: bytes, headers: dict):
        self.status = status
        self.body = body
        self.headers = headers


class InFlight:
    pass


class New:
    pass


class InMemoryIdempotencyStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._store: dict[str, tuple[str, str, int, bytes, dict, float]] = {}
        self._in_flight: dict[str, float] = {}

    def begin(self, key: str, user_id: int, route: str, body_hash: str) -> Replay | InFlight | New | str:
        now = time.time()
        composite_key = f"{user_id}:{route}:{key}"
        with self._lock:
            self._cleanup(now)

            if composite_key in self._in_flight:
                if now - self._in_flight[composite_key] < 30:
                    return InFlight()
                del self._in_flight[composite_key]

            if composite_key in self._store:
                _stored_user_id, stored_hash, status, body, headers, _ts = self._store[composite_key]
                if stored_hash != body_hash:
                    return "conflict_body"
                return Replay(status, body, headers)

            self._in_flight[composite_key] = now
            return New()

    def finish(
        self,
        key: str,
        user_id: int,
        route: str,
        body_hash: str,
        status: int,
        body: bytes,
        headers: dict,
    ) -> None:
        now = time.time()
        composite_key = f"{user_id}:{route}:{key}"
        with self._lock:
            self._in_flight.pop(composite_key, None)
            if 200 <= status < 300:
                self._store[composite_key] = (str(user_id), body_hash, status, body, headers, now)

    def abort(self, key: str, user_id: int, route: str) -> None:
        composite_key = f"{user_id}:{route}:{key}"
        with self._lock:
            self._in_flight.pop(composite_key, None)

    def _cleanup(self, now: float) -> None:
        expired = [k for k, v in self._store.items() if now - v[5] > 86400]
        for k in expired:
            del self._store[k]


class RevokedSessionStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._revoked: dict[str, float] = {}

    def revoke(self, sid: str | None, ttl_seconds: float = 14 * 86400) -> None:
        if not sid:
            return
        now = time.time()
        with self._lock:
            self._cleanup(now)
            self._revoked[str(sid)] = now + ttl_seconds

    def is_revoked(self, sid: str | None) -> bool:
        if not sid:
            return False
        now = time.time()
        with self._lock:
            self._cleanup(now)
            return str(sid) in self._revoked

    def clear(self) -> None:
        with self._lock:
            self._revoked.clear()

    def _cleanup(self, now: float) -> None:
        expired = [k for k, exp in self._revoked.items() if exp <= now]
        for k in expired:
            del self._revoked[k]


idempotency_store = InMemoryIdempotencyStore()
revoked_sessions = RevokedSessionStore()

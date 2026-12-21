import logging
import re
import time
import uuid

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.metrics import metrics
from app.core.timing import get_request_db_ms, get_request_db_queries, reset_request_timing

logger = logging.getLogger("erp-api")

REQUEST_ID_REGEX = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        inbound_id = request.headers.get("X-Request-Id")
        if inbound_id and REQUEST_ID_REGEX.match(inbound_id):
            request_id = inbound_id
        else:
            request_id = uuid.uuid4().hex

        request.state.request_id = request_id
        reset_request_timing()
        start_time = time.perf_counter()

        response: Response = await call_next(request)

        total_ms = (time.perf_counter() - start_time) * 1000.0
        db_ms = get_request_db_ms()
        db_queries = get_request_db_queries()

        response.headers["X-Request-Id"] = request_id
        response.headers["Server-Timing"] = f"db;dur={db_ms:.1f}, total;dur={total_ms:.1f}"

        route_obj = request.scope.get("route")
        route_template = getattr(route_obj, "path", None) or request.url.path
        metrics.record_request(f"{request.method} {route_template}", response.status_code, total_ms, db_ms)

        user_id = getattr(request.state, "user_id", "-")
        logger.info(
            f"req_id={request_id} user_id={user_id} method={request.method} path={request.url.path} "
            f"status={response.status_code} duration={total_ms / 1000.0:.3f}s db_ms={db_ms:.1f} db_queries={db_queries}"
        )
        return response

from collections.abc import Callable
from typing import Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.cache import revoked_sessions
from app.core.errors import AppError
from app.core.security import verify_token
from app.shared.roles import allowed

security = HTTPBearer(auto_error=False)


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),  # noqa: B008
) -> dict[str, Any]:
    if not credentials or not credentials.credentials:
        raise AppError(status_code=401, code="unauthorized", message="Missing or invalid Authorization header")
    token = credentials.credentials
    payload = verify_token(token, expected_type="access")
    sid = payload.get("sid")
    if sid and revoked_sessions.is_revoked(sid):
        raise AppError(status_code=401, code="unauthorized", message="Session has been revoked")

    user_id = payload.get("sub")
    request.state.user_id = user_id

    return {
        "id": user_id,
        "login": payload.get("login"),
        "roles": payload.get("roles", []),
        "ccId": payload.get("ccId"),
        "divId": payload.get("divId"),
        "wareId": payload.get("wareId"),
        "sid": sid,
    }


def require_roles(role_list: str | None) -> Callable:
    def dependency(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:  # noqa: B008
        user_roles = user.get("roles", [])
        if not allowed(role_list, user_roles):
            raise AppError(status_code=403, code="forbidden", message="Insufficient permissions")
        return user

    return dependency

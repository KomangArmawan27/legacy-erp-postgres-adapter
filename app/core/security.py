import hashlib
import os
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from app.core.config import settings

ph = PasswordHasher()

_DEV_FALLBACK_SECRET = "dev-only-insecure-fallback-secret-key-32b"
_DEV_ENVS = {"dev", "test", "local"}


def hash_password(password: str) -> str:
    return ph.hash(password)


def verify_password(plain_password: str, hashed_password: Any) -> bool:
    if not hashed_password:
        return False

    if isinstance(hashed_password, bytes):
        if (
            len(hashed_password) == 20
            and hashlib.sha1(plain_password.encode("utf-8")).digest() == hashed_password
        ):
            return True
        if (
            len(hashed_password) == 16
            and hashlib.md5(plain_password.encode("utf-8")).digest() == hashed_password
        ):
            return True
        return plain_password.encode("utf-8") == hashed_password

    if isinstance(hashed_password, str):
        if plain_password == hashed_password:
            return True

        if hashed_password.startswith("$argon2"):
            try:
                return ph.verify(hashed_password, plain_password)
            except (VerifyMismatchError, InvalidHashError):
                return False

        if (
            len(hashed_password) == 40
            and hashlib.sha1(plain_password.encode("utf-8")).hexdigest().lower()
            == hashed_password.lower()
        ):
            return True

        if (
            len(hashed_password) == 32
            and hashlib.md5(plain_password.encode("utf-8")).hexdigest().lower()
            == hashed_password.lower()
        ):
            return True

    return False


@lru_cache(maxsize=8)
def _read_pem_cached(path: str, mtime: float) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _get_private_key() -> str | None:
    path = settings.JWT_PRIVATE_KEY_PATH
    if path and os.path.exists(path):
        return _read_pem_cached(path, os.path.getmtime(path))
    return None


def _get_public_key() -> str | None:
    path = settings.JWT_PUBLIC_KEY_PATH
    if path and os.path.exists(path):
        return _read_pem_cached(path, os.path.getmtime(path))
    return None


def _require_dev_fallback() -> str:
    if (settings.ENV or "").strip().lower() not in _DEV_ENVS:
        from app.core.errors import InternalError

        raise InternalError("JWT signing keys are not configured")
    return _DEV_FALLBACK_SECRET


def create_access_token(data: dict[str, Any], expires_delta: timedelta | None = None) -> str:
    to_encode = data.copy()
    expire = datetime.now(UTC) + (expires_delta or timedelta(minutes=settings.JWT_ACCESS_TTL_MIN))
    to_encode.update({"exp": expire, "typ": "access"})
    private_key = _get_private_key()
    if private_key:
        return jwt.encode(to_encode, private_key, algorithm="RS256")
    return jwt.encode(to_encode, _require_dev_fallback(), algorithm="HS256")


def create_refresh_token(data: dict[str, Any]) -> str:
    to_encode = data.copy()
    expire = datetime.now(UTC) + timedelta(days=settings.JWT_REFRESH_TTL_DAYS)
    to_encode.update({"exp": expire, "typ": "refresh"})
    private_key = _get_private_key()
    if private_key:
        return jwt.encode(to_encode, private_key, algorithm="RS256")
    return jwt.encode(to_encode, _require_dev_fallback(), algorithm="HS256")


def verify_token(token: str, expected_type: str | None = None) -> dict[str, Any]:
    from app.core.errors import AppError

    public_key = _get_public_key()
    try:
        if public_key:
            payload = jwt.decode(token, public_key, algorithms=["RS256"], options={"verify_sub": False})
        else:
            payload = jwt.decode(
                token,
                _require_dev_fallback(),
                algorithms=["HS256"],
                options={"verify_sub": False},
            )
    except jwt.PyJWTError:
        raise AppError(status_code=401, code="unauthorized", message="Invalid or expired token")

    token_type = payload.get("typ")
    if expected_type == "refresh" and token_type != "refresh":
        raise AppError(status_code=401, code="unauthorized", message="Invalid refresh token")
    if expected_type == "access" and token_type == "refresh":
        raise AppError(status_code=401, code="unauthorized", message="Invalid access token")

    return payload

import logging
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.core.cache import revoked_sessions
from app.core.config import settings
from app.core.db import SessionWrite
from app.core.errors import AppError
from app.core.security import (
    create_access_token,
    create_refresh_token,
    hash_password,
    verify_password,
    verify_token,
)
from app.modules.auth.repository import AuthRepository

logger = logging.getLogger("erp-api")
repo = AuthRepository()


class AuthService:
    def _try_update_last_login(self, db: Session, user_id: int | None) -> None:
        if user_id is None:
            return
        if settings.ENABLE_WRITES:
            write_db = SessionWrite()
            try:
                repo.update_last_login(write_db, user_id)
            except Exception as exc:  # noqa: BLE001
                write_db.rollback()
                logger.warning(f"Failed to update user_lastlogin for user_id={user_id}: {exc}")
            finally:
                write_db.close()
        else:
            try:
                repo.update_last_login(db, user_id)
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                logger.debug(f"Skipping user_lastlogin update on read-only login for user_id={user_id}: {exc}")

    def login(self, db: Session, login_req: Any) -> dict[str, Any]:
        user = repo.get_user_by_login(db, login_req.login)
        if not user or not user.get("is_active", True):
            raise AppError(status_code=401, code="unauthorized", message="Invalid login or password")

        stored_pw = user.get("user_password")
        if not verify_password(login_req.password, stored_pw):
            raise AppError(status_code=401, code="unauthorized", message="Invalid login or password")

        self._try_update_last_login(db, user.get("user_id"))

        roles_str = user.get("user_level") or ""
        roles = [r.strip() for r in roles_str.split(",") if r.strip()]

        sid = str(uuid.uuid4())
        token_data = {
            "sub": user.get("user_id"),
            "login": user.get("user_login"),
            "roles": roles,
            "ccId": user.get("cc_id"),
            "divId": user.get("div_id"),
            "wareId": user.get("ware_id"),
            "sid": sid,
        }

        access_token = create_access_token(token_data)
        refresh_token = create_refresh_token(token_data)

        return {
            "accessToken": access_token,
            "refreshToken": refresh_token,
            "expiresIn": settings.JWT_ACCESS_TTL_MIN * 60,
            "user": {
                "id": user.get("user_id"),
                "login": user.get("user_login"),
                "name": user.get("user_name") or user.get("user_login"),
                "roles": roles,
                "ccId": user.get("cc_id"),
                "divId": user.get("div_id"),
                "wareId": user.get("ware_id"),
            },
        }

    def refresh(self, db: Session, refresh_token: str) -> dict[str, Any]:
        payload = verify_token(refresh_token, expected_type="refresh")
        sid = payload.get("sid")
        if sid and revoked_sessions.is_revoked(sid):
            raise AppError(status_code=401, code="unauthorized", message="Session has been revoked")

        user_id = payload.get("sub")

        user = repo.get_user_by_id(db, user_id)
        if not user or not user.get("is_active", True):
            raise AppError(status_code=401, code="unauthorized", message="User inactive or removed")

        roles_str = user.get("user_level") or ""
        roles = [r.strip() for r in roles_str.split(",") if r.strip()]

        token_data = {
            "sub": user.get("user_id"),
            "login": user.get("user_login"),
            "roles": roles,
            "ccId": user.get("cc_id"),
            "divId": user.get("div_id"),
            "wareId": user.get("ware_id"),
            "sid": sid,
        }
        access_token = create_access_token(token_data)
        new_refresh_token = create_refresh_token(token_data)
        return {
            "accessToken": access_token,
            "refreshToken": new_refresh_token,
            "expiresIn": settings.JWT_ACCESS_TTL_MIN * 60,
        }

    def logout(self, user: dict[str, Any]) -> dict[str, bool]:
        sid = user.get("sid")
        if sid:
            revoked_sessions.revoke(sid, ttl_seconds=settings.JWT_REFRESH_TTL_DAYS * 86400)
        return {"ok": True}

    def change_password(self, db: Session, user_id: int, req: Any) -> dict[str, Any]:
        user = repo.get_user_by_id(db, user_id)
        if not user or not user.get("is_active", True):
            raise AppError(status_code=401, code="unauthorized", message="User not found or inactive")

        stored_pw = user.get("user_password")
        if not verify_password(req.currentPassword, stored_pw):
            raise AppError(status_code=400, code="bad_request", message="Current password is incorrect")

        new_hash = hash_password(req.newPassword)
        repo.update_password(db, user_id, new_hash)
        return {"success": True, "message": "Password changed successfully"}

    def reset_password(self, db: Session, target_user_id: int) -> dict[str, Any]:
        target_user = repo.get_user_by_id(db, target_user_id)
        if not target_user:
            raise AppError(status_code=404, code="not_found", message="Target user not found")

        login = target_user.get("user_login")
        if not login:
            raise AppError(status_code=400, code="bad_request", message="Target user has no login name")

        default_plain = f"{login}123"
        new_hash = hash_password(default_plain)
        repo.update_password(db, target_user_id, new_hash)
        return {"success": True, "message": f"Password reset to '{default_plain}' successfully", "defaultPassword": default_plain}

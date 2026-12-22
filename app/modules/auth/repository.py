from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.dialect import get_dialect


class AuthRepository:
    def get_user_by_login(self, db: Session, login: str) -> dict[str, Any] | None:
        dialect = get_dialect()
        table = dialect.system_table("user_management")
        sql = f"SELECT * FROM {table} WHERE LOWER(user_login) = LOWER(:login)"
        res = db.execute(text(sql), {"login": login}).mappings().first()
        return dict(res) if res else None

    def get_user_by_id(self, db: Session, user_id: int) -> dict[str, Any] | None:
        dialect = get_dialect()
        table = dialect.system_table("user_management")
        sql = f"SELECT * FROM {table} WHERE user_id = :user_id"
        res = db.execute(text(sql), {"user_id": user_id}).mappings().first()
        return dict(res) if res else None

    def update_last_login(self, db: Session, user_id: int):
        dialect = get_dialect()
        table = dialect.system_table("user_management")
        sql = f"UPDATE {table} SET user_lastlogin = {dialect.now_expr()} WHERE user_id = :user_id"
        db.execute(text(sql), {"user_id": user_id})
        db.commit()

    def update_password(self, db: Session, user_id: int, new_password_hash: str):
        dialect = get_dialect()
        table = dialect.system_table("user_management")
        sql = f"UPDATE {table} SET user_password = :password WHERE user_id = :user_id"
        db.execute(text(sql), {"password": new_password_hash, "user_id": user_id})
        db.commit()

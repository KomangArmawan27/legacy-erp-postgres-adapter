import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.cache import TTLCache
from app.core.config import settings
from app.core.dialect import get_dialect
from app.core.errors import AppError
from app.core.timing import timed_query

logger = logging.getLogger("erp-api")

_control_objects_cache: TTLCache[list[dict[str, Any]]] = TTLCache(
    "navigation.control_objects", lambda: settings.CONFIG_CACHE_TTL_SEC, maxsize=4
)


def clear_navigation_cache():
    _control_objects_cache.clear()


class NavigationRepository:
    def get_control_objects(self, db: Session) -> list[dict[str, Any]]:
        dialect = get_dialect()
        table = dialect.system_table("control_objects")

        def _load() -> list[dict[str, Any]]:
            sql = f"""
            SELECT object_id, object_parent, object_caption, object_command,
                   object_display, object_visible, object_strid, object_icon, object_shortcut
            FROM {table}
            """
            try:
                with timed_query("navigation.control_objects", "all", sql) as qm:
                    res = db.execute(text(sql)).mappings().all()
                    qm["rows"] = len(res)
                return [dict(r) for r in res]
            except Exception as exc:  # noqa: BLE001
                logger.error(f"Failed to read {table}: {exc}")
                raise AppError(
                    status_code=500,
                    code="config_error",
                    message="Failed to read control objects table",
                )

        return _control_objects_cache.get_or_load("default", _load)

    def update_control_object(self, db: Session, object_id: int, data: dict[str, Any]) -> dict[str, Any]:
        dialect = get_dialect()
        table = dialect.system_table("control_objects")
        
        # Build update query dynamically
        fields = []
        values = {"obj_id": object_id}
        for k, v in data.items():
            if v is not None:
                fields.append(f"{k} = :{k}")
                values[k] = v
        if not fields:
            return self.get_control_object(db, object_id)
            
        sql = f"""
        UPDATE {table}
        SET {', '.join(fields)}
        WHERE object_id = :obj_id
        RETURNING object_id, object_parent, object_caption, object_command,
                  object_display, object_visible, object_strid, object_icon, object_shortcut
        """
        try:
            res = db.execute(text(sql), values).mappings().first()
            db.commit()
            clear_navigation_cache()
            if not res:
                raise AppError(status_code=404, code="not_found", message=f"Control object id={object_id} not found")
            return dict(res)
        except AppError:
            db.rollback()
            raise
        except Exception as exc:
            db.rollback()
            logger.error(f"Failed to update control object: {exc}")
            raise AppError(status_code=500, code="db_error", message="Failed to update control object")

    def create_control_object(self, db: Session, data: dict[str, Any]) -> dict[str, Any]:
        dialect = get_dialect()
        table = dialect.system_table("control_objects")
        
        columns = list(data.keys())
        placeholders = [f":{k}" for k in columns]
        
        sql = f"""
        INSERT INTO {table} ({', '.join(columns)})
        VALUES ({', '.join(placeholders)})
        RETURNING object_id, object_parent, object_caption, object_command,
                  object_display, object_visible, object_strid, object_icon, object_shortcut
        """
        try:
            res = db.execute(text(sql), data).mappings().first()
            db.commit()
            clear_navigation_cache()
            if not res:
                raise AppError(status_code=500, code="db_error", message="Failed to create control object")
            return dict(res)
        except Exception as exc:
            db.rollback()
            logger.error(f"Failed to create control object: {exc}")
            raise AppError(status_code=500, code="db_error", message="Failed to create control object")

    def delete_control_object(self, db: Session, object_id: int) -> bool:
        dialect = get_dialect()
        table = dialect.system_table("control_objects")
        sql = f"DELETE FROM {table} WHERE object_id = :obj_id RETURNING object_id"
        try:
            res = db.execute(text(sql), {"obj_id": object_id}).mappings().first()
            db.commit()
            clear_navigation_cache()
            if not res:
                raise AppError(status_code=404, code="not_found", message=f"Control object id={object_id} not found")
            return True
        except AppError:
            db.rollback()
            raise
        except Exception as exc:
            db.rollback()
            logger.error(f"Failed to delete control object: {exc}")
            raise AppError(status_code=500, code="db_error", message="Failed to delete control object")

    def get_control_object(self, db: Session, object_id: int) -> dict[str, Any]:
        dialect = get_dialect()
        table = dialect.system_table("control_objects")
        sql = f"""
        SELECT object_id, object_parent, object_caption, object_command,
               object_display, object_visible, object_strid, object_icon, object_shortcut
        FROM {table}
        WHERE object_id = :obj_id
        """
        res = db.execute(text(sql), {"obj_id": object_id}).mappings().first()
        if not res:
            raise AppError(status_code=404, code="not_found", message=f"Control object id={object_id} not found")
        return dict(res)

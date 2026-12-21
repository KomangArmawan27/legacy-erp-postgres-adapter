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

        return _control_objects_cache.get_or_load(f"{dialect.name}:all", _load)

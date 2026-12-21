import logging
import re
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.cache import clear_all_caches
from app.core.db import engine, engine_write, get_db
from app.core.deps import require_roles
from app.core.dialect import get_dialect
from app.core.metrics import metrics
from app.modules.flow.repository import clear_flow_states_cache
from app.modules.meta.service import MetaService, clear_meta_cache
from app.modules.navigation.repository import NavigationRepository, clear_navigation_cache
from app.shared.catalog import clear_catalog_cache, parse_pg_table_name

_TVF_FROM_RE = re.compile(
    r'\bFROM\s+((?:\[[^\]]+\]|"[^"]+"|\w+)(?:\.(?:\[[^\]]+\]|"[^"]+"|\w+))?)\s*\(',
    re.IGNORECASE,
)

logger = logging.getLogger("erp-api")
router = APIRouter(prefix="/admin", tags=["admin"])
meta_service = MetaService()
navigation_repo = NavigationRepository()


def lint_control_objects(db: Session) -> list[dict[str, Any]]:
    dialect = get_dialect()
    reports = []
    try:
        rows = navigation_repo.get_control_objects(db)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"Could not read control objects during lint: {exc}")
        return reports

    nodes_by_id = {r.get("object_id"): r for r in rows if r.get("object_id") is not None}
    all_ids = set(nodes_by_id.keys())

    children_map = {}
    for r in rows:
        obj_id = r.get("object_id")
        parent_id = r.get("object_parent", 0)
        if parent_id != 0 and parent_id not in all_ids:
            reports.append({
                "level": "warning",
                "message": f"Control object id={obj_id} has non-existent parent_id={parent_id}",
            })
        if parent_id not in children_map:
            children_map[parent_id] = []
        children_map[parent_id].append(r)

    def check_cycles_depth(node_id: int, depth: int, visited: set):
        if depth > 6:
            reports.append({
                "level": "error",
                "message": f"Control object tree exceeds maximum depth of 6 at id={node_id}",
            })
            return
        if node_id in visited:
            reports.append({
                "level": "error",
                "message": f"Cycle detected in control object tree at id={node_id}",
            })
            return
        visited.add(node_id)
        for ch in children_map.get(node_id, []):
            check_cycles_depth(ch.get("object_id"), depth + 1, visited.copy())

    for top in children_map.get(0, []):
        check_cycles_depth(top.get("object_id"), 1, set())

    commands = {
        r.get("object_command").strip()
        for r in rows
        if r.get("object_command") and r.get("object_command").strip()
    }
    resolved = meta_service.resolve_screens(db, commands)

    valid_roles = {
        "all",
        "none",
        "general",
        "accounting",
        "purchasing",
        "inventory",
        "report",
        "implementation",
        "accounting manager",
        "admin",
        "acc_mgr",
    }
    try:
        user_level_table = dialect.system_table("user_level")
        level_rows = db.execute(text(f"SELECT DISTINCT level_name FROM {user_level_table}")).scalars().all()
        for lr in level_rows:
            if lr:
                valid_roles.add(str(lr).strip().lower())
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"Could not read user_level during lint: {exc}")

    for p_id, siblings in children_map.items():
        seen_strids = set()
        for sib in siblings:
            s_strid = (sib.get("object_strid") or "").strip()
            if s_strid:
                if s_strid in seen_strids:
                    reports.append({
                        "level": "warning",
                        "message": f"Control object id={sib.get('object_id')}: duplicate object_strid '{s_strid}' among siblings under parent {p_id}",
                    })
                else:
                    seen_strids.add(s_strid)

    for r in rows:
        obj_id = r.get("object_id")
        cmd = (r.get("object_command") or "").strip()
        caption = (r.get("object_caption") or "").strip()

        if cmd:
            ref = resolved.get(cmd)
            if not ref:
                reports.append({
                    "level": "warning",
                    "message": f"Control object id={obj_id}: command '{cmd}' not found in Form.Headers",
                })
            else:
                stype = (ref.get("hdr_type") or "").lower()
                vis = (r.get("object_visible") or "").strip()
                if stype not in {"browser"} and vis.lower() != "none":
                    reports.append({
                        "level": "info",
                        "message": f"Control object id={obj_id}: command '{cmd}' has unsupported type '{stype}' but is visible",
                    })

        vis_raw = (r.get("object_visible") or "").strip()
        if vis_raw and vis_raw.lower() not in {"all", "none"}:
            for role_name in vis_raw.split(","):
                r_trim = role_name.strip()
                if r_trim and r_trim.lower() not in valid_roles:
                    reports.append({
                        "level": "warning",
                        "message": f"Control object id={obj_id}: role name '{r_trim}' in object_visible is not recognized",
                    })

        is_folder = not cmd and caption != "-"
        if is_folder and not children_map.get(obj_id):
            reports.append({
                "level": "info",
                "message": f"Control object id={obj_id}: folder '{caption}' has no children at all",
            })

    return reports


def lint_multi_statement_tvfs(db: Session) -> list[dict[str, Any]]:
    """Warn when browser expressions reference volatile PG functions or MSSQL multi-statement TVFs."""
    dialect = get_dialect()
    headers_table = dialect.system_table("form_headers")
    reports: list[dict[str, Any]] = []
    try:
        rows = db.execute(
            text(f"SELECT hdr_id, hdr_code, hdr_expr FROM {headers_table} WHERE UPPER(hdr_type) = 'BROWSER'")
        ).mappings().all()
    except Exception:  # noqa: BLE001
        return reports

    referenced: dict[str, list[tuple[int, str]]] = {}
    for row in rows:
        expr = row.get("hdr_expr") or ""
        for match in _TVF_FROM_RE.finditer(expr):
            obj_name = match.group(1).strip()
            referenced.setdefault(obj_name, []).append(
                (row.get("hdr_id"), (row.get("hdr_code") or "").strip())
            )

    for obj_name, screens in referenced.items():
        try:
            if dialect.name == "postgres":
                schema_name, func_name = parse_pg_table_name(obj_name)
                vol = db.execute(
                    text(
                        "SELECT p.provolatile "
                        "FROM pg_catalog.pg_proc p "
                        "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                        "WHERE n.nspname = :schema_name AND p.proname = :func_name "
                        "LIMIT 1"
                    ),
                    {"schema_name": schema_name, "func_name": func_name},
                ).scalar()
                if vol and str(vol).strip().lower() == "v":
                    screen_list = ", ".join(f"{code}({hid})" for hid, code in screens[:5])
                    reports.append({
                        "level": "warning",
                        "message": f"Volatile function {obj_name} (provolatile='v') referenced by browser(s): {screen_list}",
                    })
            else:
                obj_type = db.execute(
                    text("SELECT type FROM sys.objects WHERE object_id = OBJECT_ID(:name)"),
                    {"name": obj_name},
                ).scalar()
                if obj_type and str(obj_type).strip().upper() == "TF":
                    screen_list = ", ".join(f"{code}({hid})" for hid, code in screens[:5])
                    reports.append({
                        "level": "warning",
                        "message": f"Multi-statement TVF {obj_name} (type=TF) referenced by browser(s): {screen_list}",
                    })
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"Skipping TVF lint for {obj_name}: {exc}")
            continue

    return reports


@router.get("/lint")
def lint_config(
    hdrId: int | None = None,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(require_roles("Admin")),  # noqa: B008
):
    reports = lint_control_objects(db) + lint_multi_statement_tvfs(db)
    return {"reports": reports}


@router.get("/metrics")
def get_metrics(user: dict = Depends(require_roles("Admin"))):  # noqa: B008
    data = metrics.snapshot()
    data["pools"] = {
        "read": engine.pool.status(),
        "write": engine_write.pool.status(),
    }
    return data


@router.post("/cache/refresh")
def refresh_cache(user: dict = Depends(require_roles("Admin"))):  # noqa: B008
    clear_catalog_cache()
    clear_meta_cache()
    clear_navigation_cache()
    clear_flow_states_cache()
    cleared_count = clear_all_caches()
    return {"ok": True, "message": "Cache cleared", "cachesCleared": cleared_count}

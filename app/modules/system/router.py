import json
from typing import Any
from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.errors import AppError
from app.core.dialect import get_dialect
from app.shared.roles import allowed
from app.modules.meta.service import clear_meta_cache

router = APIRouter(prefix="/system/modules", tags=["modules-admin"])


def verify_module_admin(user: dict = Depends(get_current_user)):
    user_roles = user.get("roles", [])
    if not allowed("Admin,General", user_roles):
        raise AppError(status_code=403, code="forbidden", message="Insufficient permissions to manage module configuration")
    return user


# --- Browsers ---
@router.get("/browsers/{hdr_id}/meta")
def get_browser_meta_admin(hdr_id: int, db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    from app.modules.meta.service import MetaService
    from app.modules.meta.repository import MetaRepository
    service = MetaService()
    repo = MetaRepository()
    user_roles = user.get("roles", ["Admin"])
    
    # Get standard browser meta
    meta = service.get_browser_meta(db, hdr_id, user_roles, user=user)
    
    # Also attach inferred/available columns from expression for admin workbench introspection
    header = service.get_screen(db, hdr_id)
    available_cols = []
    if header.get("hdr_expr"):
        try:
            available_cols = repo.infer_columns_from_query(db, header.get("hdr_expr"))
        except Exception:
            pass

    # Shape the response so it is immediately ready to use as a PUT payload (round-trip ready)
    # Map runtime keys to editable schema fields expected by PUT
    put_ready_payload = {
        "hdr_cap": meta.get("caption"),
        "hdr_level": header.get("hdr_level", "None"),
        "hdr_basetable": header.get("hdr_basetable"),
        "hdr_expr": header.get("hdr_expr"),
        "style": meta.get("style"),
        "can_add": meta.get("canAdd", False),
        "can_remove": meta.get("canRemove", False),
        "columns": meta.get("columns", []),
        "filters": meta.get("filters", []),
        "available_columns": available_cols,
        "layout": meta.get("layout", {}),
        "commands": meta.get("commands", []),
        "header": header
    }
    return put_ready_payload


@router.put("/browsers/{hdr_id}/meta")
def update_browser_meta_admin(hdr_id: int, payload: dict[str, Any], db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    browsers_table = dialect.system_table("form_browsers")
    variables_table = dialect.system_table("form_variables")
    commands_table = dialect.system_table("form_commands")
    headers_table = dialect.system_table("form_headers")

    try:
        # Update header flags if provided (e.g. canAdd, canRemove, style, etc.)
        header_updates = {}
        for h_key in ("hdr_cap", "hdr_level", "hdr_expr", "hdr_basetable"):
            if h_key in payload:
                header_updates[h_key] = payload[h_key]
        if "style" in payload:
            header_updates["param1"] = payload["style"]
        if "can_add" in payload:
            header_updates["hdr_addremove"] = payload["can_add"]
        elif "canAdd" in payload:
            header_updates["hdr_addremove"] = payload["canAdd"]
        if header_updates:
            set_clauses = [f"{k} = :{k}" for k in header_updates.keys()]
            header_values = {**header_updates, "hdr_id": hdr_id}
            db.execute(text(f"UPDATE {headers_table} SET {', '.join(set_clauses)} WHERE hdr_id = :hdr_id"), header_values)

        # Replace or update columns if provided
        if "columns" in payload and isinstance(payload["columns"], list):
            db.execute(text(f"DELETE FROM {browsers_table} WHERE hdr_id = :hdr_id"), {"hdr_id": hdr_id})
            for idx, col in enumerate(payload["columns"]):
                col_data = {
                    "hdr_id": hdr_id,
                    "col_order": col.get("order", idx + 1),
                    "col_name": col.get("name"),
                    "col_cap": col.get("caption"),
                    "col_type": col.get("type"),
                    "col_uitype": col.get("widget") or col.get("uitype"),
                    "col_scale": col.get("scale", 0),
                    "col_width": col.get("width", 100),
                    "col_hide": col.get("hidden", False),
                    "col_key": col.get("key", 0),
                }
                c_keys = [k for k, v in col_data.items() if v is not None]
                c_placeholders = [f":{k}" for k in c_keys]
                db.execute(text(f"INSERT INTO {browsers_table} ({', '.join(c_keys)}) VALUES ({', '.join(c_placeholders)})"), col_data)

        # Replace or update filters/variables if provided
        if "filters" in payload and isinstance(payload["filters"], list):
            db.execute(text(f"DELETE FROM {variables_table} WHERE hdr_id = :hdr_id"), {"hdr_id": hdr_id})
            for idx, fld in enumerate(payload["filters"]):
                var_data = {
                    "hdr_id": hdr_id,
                    "var_order": fld.get("order", idx + 1),
                    "var_name": fld.get("name"),
                    "var_cap": fld.get("caption"),
                    "var_uitype": fld.get("widget") or fld.get("uitype"),
                    "var_datatype": fld.get("type"),
                    "var_aggr": fld.get("default") or fld.get("aggr"),
                }
                v_keys = [k for k, v in var_data.items() if v is not None]
                v_placeholders = [f":{k}" for k in v_keys]
                db.execute(text(f"INSERT INTO {variables_table} ({', '.join(v_keys)}) VALUES ({', '.join(v_placeholders)})"), var_data)

        db.commit()
        clear_meta_cache()

        from app.modules.meta.service import MetaService
        service = MetaService()
        return service.get_browser_meta(db, hdr_id, user.get("roles", ["Admin"]), user=user)
    except AppError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise AppError(status_code=400, code="db_error", message=f"Failed to update browser meta: {exc}")


@router.get("/browsers")
def list_browsers(db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    headers_table = dialect.system_table("form_headers")
    sql = f"SELECT hdr_id, hdr_code, hdr_cap, hdr_type, hdr_level, hdr_basetable, hdr_expr FROM {headers_table} WHERE hdr_type = 'BROWSER' ORDER BY hdr_id"
    rows = db.execute(text(sql)).mappings().all()
    return {"count": len(rows), "items": [dict(r) for r in rows]}


@router.post("/browsers", status_code=201)
def create_browser(payload: dict[str, Any], db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    headers_table = dialect.system_table("form_headers")
    payload["hdr_type"] = "BROWSER"
    
    # Serialize dict/list fields for psycopg/postgres jsonb columns
    for k in ("columns", "default_filters"):
        if k in payload and isinstance(payload[k], (dict, list)):
            payload[k] = json.dumps(payload[k])
    
    cols = [c for c in payload.keys()]
    placeholders = [f":{c}" for c in cols]
    sql = f"""
    INSERT INTO {headers_table} ({', '.join(cols)})
    VALUES ({', '.join(placeholders)})
    RETURNING hdr_id, hdr_code, hdr_cap, hdr_type, hdr_level, hdr_basetable, hdr_expr
    """
    try:
        res = db.execute(text(sql), payload).mappings().first()
        db.commit()
        clear_meta_cache()
        return dict(res)
    except Exception as exc:
        db.rollback()
        raise AppError(status_code=400, code="db_error", message=f"Failed to create browser: {exc}")


@router.put("/browsers/{hdr_id}")
def update_browser(hdr_id: int, payload: dict[str, Any], db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    headers_table = dialect.system_table("form_headers")
    fields = []
    values = {"hdr_id": hdr_id}
    for k, v in payload.items():
        if v is not None:
            fields.append(f"{k} = :{k}")
            values[k] = v
    if not fields:
        return {"success": True, "hdr_id": hdr_id}

    sql = f"""
    UPDATE {headers_table}
    SET {', '.join(fields)}
    WHERE hdr_id = :hdr_id AND hdr_type = 'BROWSER'
    RETURNING hdr_id, hdr_code, hdr_cap, hdr_type, hdr_level, hdr_basetable, hdr_expr
    """
    try:
        res = db.execute(text(sql), values).mappings().first()
        db.commit()
        clear_meta_cache()
        if not res:
            raise AppError(status_code=404, code="not_found", message=f"Browser header id={hdr_id} not found")
        return dict(res)
    except AppError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise AppError(status_code=400, code="db_error", message=f"Failed to update browser: {exc}")


@router.delete("/browsers/{hdr_id}")
def delete_browser(hdr_id: int, db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    headers_table = dialect.system_table("form_headers")
    sql = f"DELETE FROM {headers_table} WHERE hdr_id = :hdr_id AND hdr_type = 'BROWSER' RETURNING hdr_id"
    try:
        res = db.execute(text(sql), {"hdr_id": hdr_id}).mappings().first()
        db.commit()
        clear_meta_cache()
        if not res:
            raise AppError(status_code=404, code="not_found", message=f"Browser header id={hdr_id} not found")
        return {"success": True, "hdr_id": hdr_id}
    except AppError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise AppError(status_code=400, code="db_error", message=f"Failed to delete browser: {exc}")


# --- Forms Meta ---
@router.get("/forms/{hdr_id}/meta")
def get_form_meta_admin(hdr_id: int, db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    from app.modules.meta.service import MetaService
    from app.modules.meta.repository import MetaRepository
    service = MetaService()
    repo = MetaRepository()
    user_roles = user.get("roles", ["Admin"])

    header = service.get_screen(db, hdr_id)
    if (header.get("hdr_type") or "").upper() != "DETAIL":
        raise AppError(status_code=404, code="wrong_screen_type", message=f"Expected DETAIL, got {header.get('hdr_type')}")

    columns = repo.get_form_details(db, hdr_id)
    available_cols = []
    if header.get("hdr_expr"):
        try:
            available_cols = repo.infer_columns_from_query(db, header.get("hdr_expr"))
        except Exception:
            pass

    return {
        "hdr_cap": header.get("hdr_cap"),
        "hdr_level": header.get("hdr_level", "None"),
        "hdr_basetable": header.get("hdr_basetable"),
        "hdr_expr": header.get("hdr_expr"),
        "dtl_code": header.get("dtl_code"),
        "doc_header": header.get("doc_header"),
        "style": header.get("param1") or "Fit",
        "columns": columns,
        "available_columns": available_cols,
        "header": header
    }


@router.put("/forms/{hdr_id}/meta")
def update_form_meta_admin(hdr_id: int, payload: dict[str, Any], db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    details_table = dialect.system_table("form_details")
    headers_table = dialect.system_table("form_headers")

    try:
        header_updates = {}
        for h_key in ("hdr_cap", "hdr_level", "hdr_expr", "hdr_basetable", "dtl_code", "doc_header"):
            if h_key in payload:
                header_updates[h_key] = payload[h_key]
        if "style" in payload:
            header_updates["param1"] = payload["style"]
        if header_updates:
            set_clauses = [f"{k} = :{k}" for k in header_updates.keys()]
            header_values = {**header_updates, "hdr_id": hdr_id}
            db.execute(text(f"UPDATE {headers_table} SET {', '.join(set_clauses)} WHERE hdr_id = :hdr_id"), header_values)

        if "columns" in payload and isinstance(payload["columns"], list):
            db.execute(text(f"DELETE FROM {details_table} WHERE hdr_id = :hdr_id"), {"hdr_id": hdr_id})
            for idx, col in enumerate(payload["columns"]):
                col_data = {
                    "hdr_id": hdr_id,
                    "col_order": col.get("order", idx + 1),
                    "tab_name": col.get("tab_name") or col.get("tabName") or "General",
                    "col_name": col.get("name") or col.get("col_name"),
                    "col_caption": col.get("caption") or col.get("col_caption"),
                    "col_uitype": col.get("widget") or col.get("uitype") or col.get("col_uitype") or "text",
                    "col_datatype": col.get("type") or col.get("col_datatype"),
                    "col_scale": col.get("scale", 0),
                    "col_width": col.get("width", 100),
                    "col_pk": col.get("key") or col.get("pk") or col.get("col_pk", 0),
                    "col_readonly": col.get("readonly", False),
                    "col_hide": col.get("hidden", col.get("col_hide", False)),
                }
                c_keys = [k for k, v in col_data.items() if v is not None]
                c_placeholders = [f":{k}" for k in c_keys]
                db.execute(text(f"INSERT INTO {details_table} ({', '.join(c_keys)}) VALUES ({', '.join(c_placeholders)})"), col_data)

        db.commit()
        clear_meta_cache()

        from app.modules.meta.service import MetaService
        service = MetaService()
        header = service.get_screen(db, hdr_id)
        return {
            "hdr_cap": header.get("hdr_cap"),
            "hdr_level": header.get("hdr_level"),
            "hdr_basetable": header.get("hdr_basetable"),
            "hdr_expr": header.get("hdr_expr"),
            "dtl_code": header.get("dtl_code"),
            "doc_header": header.get("doc_header"),
            "style": header.get("param1"),
            "columns": repo.get_form_details(db, hdr_id) if 'repo' in locals() else [],
            "header": header
        }
    except AppError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise AppError(status_code=400, code="db_error", message=f"Failed to update form meta: {exc}")


# --- Forms ---
@router.get("/forms")
def list_forms(db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    headers_table = dialect.system_table("form_headers")
    sql = f"SELECT hdr_id, hdr_code, hdr_cap, hdr_type, hdr_level, hdr_basetable FROM {headers_table} WHERE hdr_type = 'DETAIL' ORDER BY hdr_id"
    rows = db.execute(text(sql)).mappings().all()
    return {"count": len(rows), "items": [dict(r) for r in rows]}


@router.post("/forms", status_code=201)
def create_form(payload: dict[str, Any], db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    headers_table = dialect.system_table("form_headers")
    payload["hdr_type"] = "DETAIL"
    cols = [c for c in payload.keys()]
    placeholders = [f":{c}" for c in cols]
    sql = f"""
    INSERT INTO {headers_table} ({', '.join(cols)})
    VALUES ({', '.join(placeholders)})
    RETURNING hdr_id, hdr_code, hdr_cap, hdr_type, hdr_level, hdr_basetable
    """
    try:
        res = db.execute(text(sql), payload).mappings().first()
        db.commit()
        clear_meta_cache()
        return dict(res)
    except Exception as exc:
        db.rollback()
        raise AppError(status_code=400, code="db_error", message=f"Failed to create form: {exc}")


@router.put("/forms/{hdr_id}")
def update_form(hdr_id: int, payload: dict[str, Any], db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    headers_table = dialect.system_table("form_headers")
    fields = []
    values = {"hdr_id": hdr_id}
    for k, v in payload.items():
        if v is not None:
            fields.append(f"{k} = :{k}")
            values[k] = v
    if not fields:
        return {"success": True, "hdr_id": hdr_id}

    sql = f"""
    UPDATE {headers_table}
    SET {', '.join(fields)}
    WHERE hdr_id = :hdr_id AND hdr_type = 'DETAIL'
    RETURNING hdr_id, hdr_code, hdr_cap, hdr_type, hdr_level, hdr_basetable
    """
    try:
        res = db.execute(text(sql), values).mappings().first()
        db.commit()
        clear_meta_cache()
        if not res:
            raise AppError(status_code=404, code="not_found", message=f"Form header id={hdr_id} not found")
        return dict(res)
    except AppError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise AppError(status_code=400, code="db_error", message=f"Failed to update form: {exc}")


@router.delete("/forms/{hdr_id}")
def delete_form(hdr_id: int, db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    headers_table = dialect.system_table("form_headers")
    sql = f"DELETE FROM {headers_table} WHERE hdr_id = :hdr_id AND hdr_type = 'DETAIL' RETURNING hdr_id"
    try:
        res = db.execute(text(sql), {"hdr_id": hdr_id}).mappings().first()
        db.commit()
        clear_meta_cache()
        if not res:
            raise AppError(status_code=404, code="not_found", message=f"Form header id={hdr_id} not found")
        return {"success": True, "hdr_id": hdr_id}
    except AppError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise AppError(status_code=400, code="db_error", message=f"Failed to delete form: {exc}")


# --- Grids Meta ---
@router.get("/grids/{hdr_id}/meta")
def get_grid_meta_admin(hdr_id: int, db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    from app.modules.meta.service import MetaService
    from app.modules.meta.repository import MetaRepository
    service = MetaService()
    repo = MetaRepository()

    header = service.get_screen(db, hdr_id)
    if (header.get("hdr_type") or "").upper() != "GRID":
        raise AppError(status_code=404, code="wrong_screen_type", message=f"Expected GRID, got {header.get('hdr_type')}")

    columns = repo.get_grid_columns(db, hdr_id)
    available_cols = []
    if header.get("hdr_expr"):
        try:
            available_cols = repo.infer_columns_from_query(db, header.get("hdr_expr"))
        except Exception:
            pass

    return {
        "hdr_cap": header.get("hdr_cap"),
        "hdr_basetable": header.get("hdr_basetable"),
        "hdr_expr": header.get("hdr_expr"),
        "columns": columns,
        "available_columns": available_cols,
        "header": header
    }


@router.put("/grids/{hdr_id}/meta")
def update_grid_meta_admin(hdr_id: int, payload: dict[str, Any], db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    grid_cols_table = dialect.system_table("form_grids")
    headers_table = dialect.system_table("form_headers")

    try:
        header_updates = {}
        for h_key in ("hdr_cap", "hdr_expr", "hdr_basetable"):
            if h_key in payload:
                header_updates[h_key] = payload[h_key]
        if header_updates:
            set_clauses = [f"{k} = :{k}" for k in header_updates.keys()]
            header_values = {**header_updates, "hdr_id": hdr_id}
            db.execute(text(f"UPDATE {headers_table} SET {', '.join(set_clauses)} WHERE hdr_id = :hdr_id"), header_values)

        if "columns" in payload and isinstance(payload["columns"], list):
            db.execute(text(f"DELETE FROM {grid_cols_table} WHERE hdr_id = :hdr_id"), {"hdr_id": hdr_id})
            for idx, col in enumerate(payload["columns"]):
                col_data = {
                    "hdr_id": hdr_id,
                    "col_order": col.get("order", idx + 1),
                    "col_name": col.get("name") or col.get("col_name"),
                    "col_cap": col.get("caption") or col.get("col_cap"),
                    "col_datatype": col.get("type") or col.get("col_datatype"),
                    "col_uitype": col.get("widget") or col.get("uitype") or col.get("col_uitype") or "text",
                    "col_scale": col.get("scale", 0),
                    "col_width": col.get("width", 100),
                    "col_hide": col.get("hidden", col.get("col_hide", False)),
                    "col_readonly": col.get("readonly", False),
                    "col_key": col.get("key", 0),
                }
                c_keys = [k for k, v in col_data.items() if v is not None]
                c_placeholders = [f":{k}" for k in c_keys]
                db.execute(text(f"INSERT INTO {grid_cols_table} ({', '.join(c_keys)}) VALUES ({', '.join(c_placeholders)})"), col_data)

        db.commit()
        clear_meta_cache()

        from app.modules.meta.service import MetaService
        from app.modules.meta.repository import MetaRepository
        service = MetaService()
        repo = MetaRepository()
        header = service.get_screen(db, hdr_id)
        return {
            "hdr_cap": header.get("hdr_cap"),
            "hdr_basetable": header.get("hdr_basetable"),
            "hdr_expr": header.get("hdr_expr"),
            "columns": repo.get_grid_columns(db, hdr_id),
            "header": header
        }
    except AppError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise AppError(status_code=400, code="db_error", message=f"Failed to update grid meta: {exc}")


# --- Grids ---
@router.get("/grids/{hdr_id}")
def list_grids(hdr_id: int, db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    grids_table = dialect.system_table("form_grids")
    sql = f"SELECT col_id, hdr_id, col_order, col_name, col_cap, col_uitype, col_datatype FROM {grids_table} WHERE hdr_id = :hdr_id ORDER BY col_order"
    rows = db.execute(text(sql), {"hdr_id": hdr_id}).mappings().all()
    return {"count": len(rows), "items": [dict(r) for r in rows]}


@router.post("/grids", status_code=201)
def create_grid_column(payload: dict[str, Any], db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    grids_table = dialect.system_table("form_grids")
    cols = [c for c in payload.keys()]
    placeholders = [f":{c}" for c in cols]
    sql = f"""
    INSERT INTO {grids_table} ({', '.join(cols)})
    VALUES ({', '.join(placeholders)})
    RETURNING col_id, hdr_id, col_order, col_name, col_cap
    """
    try:
        res = db.execute(text(sql), payload).mappings().first()
        db.commit()
        clear_meta_cache()
        return dict(res)
    except Exception as exc:
        db.rollback()
        raise AppError(status_code=400, code="db_error", message=f"Failed to create grid column: {exc}")


@router.delete("/grids/columns/{col_id}")
def delete_grid_column(col_id: int, db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    grids_table = dialect.system_table("form_grids")
    sql = f"DELETE FROM {grids_table} WHERE col_id = :col_id RETURNING col_id"
    try:
        res = db.execute(text(sql), {"col_id": col_id}).mappings().first()
        db.commit()
        clear_meta_cache()
        if not res:
            raise AppError(status_code=404, code="not_found", message=f"Grid column id={col_id} not found")
        return {"success": True, "col_id": col_id}
    except AppError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise AppError(status_code=400, code="db_error", message=f"Failed to delete grid column: {exc}")


# --- Commands ---
@router.get("/commands/{hdr_id}")
def list_commands(hdr_id: int, db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    commands_table = dialect.system_table("form_commands")
    sql = f"SELECT cmd_id, hdr_id, cmd_order, cmd_name, cmd_type, cmd_message, cmd_privilege, cmd_controlexpr FROM {commands_table} WHERE hdr_id = :hdr_id ORDER BY cmd_order"
    rows = db.execute(text(sql), {"hdr_id": hdr_id}).mappings().all()
    return {"count": len(rows), "items": [dict(r) for r in rows]}


@router.post("/commands", status_code=201)
def create_command(payload: dict[str, Any], db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    commands_table = dialect.system_table("form_commands")
    cols = [c for c in payload.keys()]
    placeholders = [f":{c}" for c in cols]
    sql = f"""
    INSERT INTO {commands_table} ({', '.join(cols)})
    VALUES ({', '.join(placeholders)})
    RETURNING cmd_id, hdr_id, cmd_order, cmd_name, cmd_type
    """
    try:
        res = db.execute(text(sql), payload).mappings().first()
        db.commit()
        clear_meta_cache()
        return dict(res)
    except Exception as exc:
        db.rollback()
        raise AppError(status_code=400, code="db_error", message=f"Failed to create command: {exc}")


@router.delete("/commands/{cmd_id}")
def delete_command(cmd_id: int, db: Session = Depends(get_db), user: dict = Depends(verify_module_admin)):
    dialect = get_dialect()
    commands_table = dialect.system_table("form_commands")
    sql = f"DELETE FROM {commands_table} WHERE cmd_id = :cmd_id RETURNING cmd_id"
    try:
        res = db.execute(text(sql), {"cmd_id": cmd_id}).mappings().first()
        db.commit()
        clear_meta_cache()
        if not res:
            raise AppError(status_code=404, code="not_found", message=f"Command id={cmd_id} not found")
        return {"success": True, "cmd_id": cmd_id}
    except AppError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise AppError(status_code=400, code="db_error", message=f"Failed to delete command: {exc}")

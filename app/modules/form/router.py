import hashlib
import json
import logging
import re
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.cache import InFlight, New, Replay, idempotency_store
from app.core.config import settings
from app.core.db import get_db, get_db_write
from app.core.deps import get_current_user
from app.core.dialect import Dialect, get_dialect
from app.core.errors import (
    AppError,
    Forbidden,
    InternalError,
    NotFound,
    ValidationFailed,
    map_db_error,
)
from app.core.timing import timed_query
from app.modules.meta.service import MetaService
from app.shared.catalog import get_table_catalog
from app.shared.expr.evaluator import evaluate_expression
from app.shared.params import bind_named, strip_trailing_order_by
from app.shared.roles import allowed
from app.shared.types import normalize_value, serialize_row

logger = logging.getLogger("erp-api")
router = APIRouter(prefix="/forms", tags=["forms"])
meta_service = MetaService()


def _table_has_column(db: Session, base_table: str, col_name: str) -> bool:
    catalog = get_table_catalog(db, base_table)
    if not catalog:
        # Unknown catalog (e.g., mocked session in unit tests): assume lock column exists
        return True
    return any((c.get("name") or "").lower() == col_name.lower() for c in catalog)


def _validate_submitted_grids(hdr_id: int, meta: dict[str, Any], grids_payload: dict[str, Any]) -> None:
    allowed_grids = meta.get("grids", {})
    for g_id_str in grids_payload:
        if g_id_str not in allowed_grids:
            raise ValidationFailed(
                f"Grid '{g_id_str}' is not attached to form {hdr_id}",
                [{"field": f"grids.{g_id_str}", "code": "unknown_grid", "problem": "Grid is not attached to this form"}],
            )
        g_meta = allowed_grids[g_id_str]
        if isinstance(g_meta, dict) and not g_meta.get("saveWithForm", True):
            raise AppError(
                status_code=403,
                code="forbidden",
                message=f"Grid '{g_id_str}' is read-only",
                details=[{"code": "grid_readonly"}],
            )


def _batch_insert_grid_rows(
    db: Session,
    grid_base_table: str,
    row_dicts: list[dict[str, Any]],
    g_hdr_id: int,
    dialect: Dialect | None = None,
) -> None:
    """Group grid rows by column signature and execute batched INSERTs."""
    active_dialect = dialect or get_dialect()
    grouped: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for row_dict in row_dicts:
        if not row_dict:
            continue
        cols_key = tuple(row_dict.keys())
        grouped.setdefault(cols_key, []).append(row_dict)

    for cols_key, batch in grouped.items():
        g_col_names = ", ".join([active_dialect.quote_ident(c) for c in cols_key])
        g_placeholders = ", ".join([f":{c}" for c in cols_key])
        grid_insert_sql = f"INSERT INTO {grid_base_table} ({g_col_names}) VALUES ({g_placeholders})"
        with timed_query("form.grid_insert", g_hdr_id, grid_insert_sql) as qm:
            params: Any = batch if len(batch) > 1 else batch[0]
            db.execute(text(grid_insert_sql), params)
            qm["rows"] = len(batch)


def _resolve_can_add_denial_reason(db: Session, hdr_id: int, user_roles: list[str]) -> str:
    try:
        _, reason = meta_service.check_can_add(db, hdr_id, user_roles)
        if reason:
            return reason
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"Could not resolve can_add denial reason for hdrId={hdr_id}: {exc}")
    return "role_not_allowed"


@router.get("/{hdrId}/new")
def get_new_form(
    hdrId: int,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    user_roles = user.get("roles", [])
    header = meta_service.get_screen(db, hdrId)
    if not allowed(header.get("hdr_level"), user_roles):
        raise Forbidden("Access denied")

    meta = meta_service.get_form_meta(db, hdrId, user_roles, user=user)
    details = meta_service.repo.get_form_details(db, hdrId)
    defaults = {}
    context = {
        "_USERID": user.get("id") if user else 1,
        "_USERLOGIN": user.get("login") if user else "system",
        "_CCID": user.get("ccId") if user else 1,
        "_USERLEVEL": ",".join(user_roles),
    }
    for d in details:
        col_name = d.get("col_name")
        default_expr = d.get("col_defaultvalue")
        if col_name and default_expr:
            try:
                val = evaluate_expression(str(default_expr).strip(), context)
                if val is not None:
                    defaults[col_name] = normalize_value(val)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"Skipping default eval for {col_name} on form {hdrId}: {exc}")
    grids_empty = {g_id: {"rows": []} for g_id in meta.get("grids", {})}
    return {
        "header": defaults,
        "grids": grids_empty,
        "schemaVersion": meta.get("schemaVersion"),
    }


@router.get("/{hdrId}/records/{recordId}")
def get_form_record(
    hdrId: int,
    recordId: Any,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    dialect = get_dialect()
    user_roles = user.get("roles", [])
    header = meta_service.get_screen(db, hdrId)
    if not allowed(header.get("hdr_level"), user_roles):
        raise Forbidden("Access denied")

    meta = meta_service.get_form_meta(db, hdrId, user_roles, user=user)
    hdr_expr = (header.get("hdr_expr") or "").strip()
    base_table = header.get("hdr_basetable") or hdr_expr
    if not base_table:
        raise AppError(status_code=404, code="not_found", message="Base table not defined")

    id_field = meta.get("idField", "id")
    q_id = dialect.quote_ident(id_field)
    source = hdr_expr or base_table
    if not source.lower().startswith("select"):
        query = f"SELECT * FROM {source} WHERE {q_id} = :id"
    else:
        inner = strip_trailing_order_by(source)
        query = f"SELECT * FROM ({inner}) AS x WHERE x.{q_id} = :id"

    with timed_query("form.read_header", hdrId, query):
        header_row = db.execute(text(query), {"id": recordId}).mappings().first()
    if not header_row:
        raise AppError(status_code=404, code="not_found", message=f"Record not found: {recordId}")

    grids_data = {}
    for g_id_str, g_meta in meta.get("grids", {}).items():
        parent_field = (g_meta.get("parentField") if isinstance(g_meta, dict) else None) or "doc_id"
        q_parent = dialect.quote_ident(parent_field)
        try:
            grid_screen = meta_service.get_screen(db, int(g_id_str))
            grid_expr = (grid_screen.get("hdr_expr") or "").strip()
            if grid_expr:
                if not grid_expr.lower().startswith("select"):
                    grid_query = f"SELECT * FROM {grid_expr} WHERE {q_parent} = :id"
                else:
                    inner_grid = strip_trailing_order_by(grid_expr)
                    grid_query = f"SELECT * FROM ({inner_grid}) AS x WHERE x.{q_parent} = :id"
                with timed_query("form.read_grid", g_id_str, grid_query) as qm:
                    g_rows = db.execute(text(grid_query), {"id": recordId}).mappings().all()
                    qm["rows"] = len(g_rows)
                grids_data[g_id_str] = {"rows": [serialize_row(dict(r)) for r in g_rows]}
            else:
                grids_data[g_id_str] = {"rows": []}
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Failed to load child grid {g_id_str} for form {hdrId} record {recordId}: {exc}")
            grids_data[g_id_str] = {"rows": []}

    return {
        "header": serialize_row(dict(header_row)),
        "grids": grids_data,
        "schemaVersion": meta.get("schemaVersion"),
    }


@router.post("/{hdrId}/records")
def create_form_record(
    hdrId: int,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db_write),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    if not settings.ENABLE_WRITES:
        raise AppError(
            status_code=403,
            code="forbidden",
            message="Writes are disabled",
            details=[{"code": "writes_disabled"}],
        )

    dialect = get_dialect()
    user_roles = user.get("roles", [])
    if not meta_service.can_add(db, hdrId, user_roles):
        deny_reason = _resolve_can_add_denial_reason(db, hdrId, user_roles)
        raise AppError(
            status_code=403,
            code="forbidden",
            message="Access denied (role or missing browser)",
            details=[{"code": deny_reason}],
        )

    meta = meta_service.get_form_meta(db, hdrId, user_roles, user=user)

    if payload.get("schemaVersion") != meta.get("schemaVersion"):
        raise AppError(status_code=409, code="schema_stale", message="Form configuration has changed. Please reload.")

    idempotency_key = request.headers.get("Idempotency-Key")
    body_hash = ""
    user_id = user.get("id", 1)
    route_path = request.url.path
    request_id = getattr(request.state, "request_id", "unknown")
    idempotency_claimed = False

    if idempotency_key:
        if not re.match(r"^[A-Za-z0-9_-]{8,64}$", idempotency_key):
            raise AppError(status_code=400, code="bad_request", message="Invalid idempotency key format")
        body_bytes = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        body_hash = hashlib.sha256(body_bytes).hexdigest()

        res = idempotency_store.begin(idempotency_key, user_id, route_path, body_hash)
        if isinstance(res, Replay):
            headers = {**res.headers, "Idempotent-Replay": "true", "X-Request-Id": request_id}
            return Response(content=res.body, status_code=res.status, media_type="application/json", headers=headers)
        if res == "conflict_body":
            raise AppError(
                status_code=409,
                code="key_reused",
                message="Idempotency key reused with different request body",
                details=[{"code": "key_reused"}],
            )
        if isinstance(res, InFlight):
            raise AppError(
                status_code=409,
                code="in_progress",
                message="Request with this idempotency key is already in progress",
                details=[{"code": "in_progress"}],
            )
        if isinstance(res, New):
            idempotency_claimed = True

    try:
        grids_payload = payload.get("grids", {})
        if grids_payload:
            _validate_submitted_grids(hdrId, meta, grids_payload)

        raw_header_data = payload.get("header", {})
        header_data = meta_service.process_header_save(db, hdrId, raw_header_data, user, is_create=True)

        header = meta_service.get_screen(db, hdrId)
        base_table = header.get("hdr_basetable")
        if not base_table:
            raise AppError(status_code=400, code="bad_request", message="Base table not found for form")

        if base_table and ("user_management" in base_table.lower() or "user.management" in base_table.lower()) and "user_password" not in header_data:
            header_data["user_password"] = ""
            if "user_password" not in [d.get("col_name", "").lower() for d in meta_service.repo.get_form_details(db, hdrId)]:
                # If form details don't list user_password, add it to columns so INSERT includes it
                pass

        cols = list(header_data.keys())
        if not cols:
            raise AppError(status_code=422, code="validation_failed", message="Empty header payload")

        pk_field = meta.get("idField", "id")
        insert_sql = dialect.insert_returning(base_table, cols, pk_field)

        with timed_query("form.create_header", hdrId, insert_sql):
            row = db.execute(text(insert_sql), header_data).first()
        new_id = row[0] if row else None

        for g_id_str, g_content in grids_payload.items():
            g_hdr_id = int(g_id_str)
            grid_screen = meta_service.get_screen(db, g_hdr_id)
            grid_base_table = grid_screen.get("hdr_basetable")
            if not grid_base_table:
                continue

            grid_cols = meta_service.repo.get_grid_columns(db, g_hdr_id)
            parent_field = "doc_id"
            row_number_field = "trans_idx"
            update_cols_map: dict[str, str] = {}
            for gc in grid_cols:
                col_name = gc.get("col_name")
                if col_name and bool(gc.get("col_update")):
                    update_cols_map[col_name.lower()] = col_name
                if gc.get("col_key") == 2 and col_name:
                    parent_field = col_name
                elif gc.get("col_key") == 3 and col_name:
                    row_number_field = col_name

            reserved_lower = {parent_field.lower(), row_number_field.lower() if row_number_field else ""}
            rows = g_content.get("rows", [])
            pending_inserts: list[dict[str, Any]] = []
            for idx, r_data in enumerate(rows, start=1):
                row_dict: dict[str, Any] = {parent_field: new_id}
                if row_number_field:
                    row_dict[row_number_field] = r_data.get(row_number_field, idx)

                for rk, rv in r_data.items():
                    rk_lower = str(rk).lower()
                    if rk_lower in update_cols_map and rk_lower not in reserved_lower:
                        row_dict[update_cols_map[rk_lower]] = rv

                if row_dict:
                    pending_inserts.append(row_dict)

            if pending_inserts:
                _batch_insert_grid_rows(db, grid_base_table, pending_inserts, g_hdr_id, dialect=dialect)

        db.commit()
        resp_data = get_form_record(hdrId, new_id, db, user)
        resp_body = json.dumps(resp_data, separators=(",", ":"), default=str).encode("utf-8")
        if idempotency_claimed and idempotency_key:
            idempotency_store.finish(
                idempotency_key,
                user_id,
                route_path,
                body_hash,
                200,
                resp_body,
                {"Content-Type": "application/json"},
            )
            idempotency_claimed = False
        return Response(content=resp_body, status_code=200, media_type="application/json")
    except AppError:
        db.rollback()
        if idempotency_claimed and idempotency_key:
            idempotency_store.abort(idempotency_key, user_id, route_path)
        raise
    except DBAPIError as exc:
        db.rollback()
        if idempotency_claimed and idempotency_key:
            idempotency_store.abort(idempotency_key, user_id, route_path)
        logger.error(f"req_id={request_id} create form hdrId={hdrId} DB error: {exc}")
        raise map_db_error(exc)
    except Exception:
        db.rollback()
        if idempotency_claimed and idempotency_key:
            idempotency_store.abort(idempotency_key, user_id, route_path)
        logger.exception(f"req_id={request_id} create form hdrId={hdrId} unexpected error")
        raise InternalError("An unexpected error occurred")


@router.put("/{hdrId}/records/{recordId}")
def update_form_record(
    hdrId: int,
    recordId: Any,
    payload: dict,
    request: Request,
    db: Session = Depends(get_db_write),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    if not settings.ENABLE_WRITES:
        raise AppError(
            status_code=403,
            code="forbidden",
            message="Writes are disabled",
            details=[{"code": "writes_disabled"}],
        )

    dialect = get_dialect()
    user_roles = user.get("roles", [])
    meta = meta_service.get_form_meta(db, hdrId, user_roles, user=user)
    header = meta_service.get_screen(db, hdrId)

    if not allowed(header.get("hdr_level"), user_roles):
        raise AppError(
            status_code=403,
            code="forbidden",
            message="Access denied",
            details=[{"code": "role_not_allowed"}],
        )

    if payload.get("schemaVersion") != meta.get("schemaVersion"):
        raise AppError(status_code=409, code="schema_stale", message="Form configuration has changed.")

    grids_payload = payload.get("grids", {})
    if grids_payload:
        _validate_submitted_grids(hdrId, meta, grids_payload)

    raw_header_data = payload.get("header", {})
    header_data = meta_service.process_header_save(db, hdrId, raw_header_data, user, is_create=False, record_id=recordId)

    base_table = header.get("hdr_basetable")
    if not base_table:
        raise AppError(status_code=400, code="bad_request", message="Base table not found")

    pk_field = meta.get("idField", "id")
    q_pk = dialect.quote_ident(pk_field)
    lock_field = settings.EDIT_LOCK_FIELD
    lock_val = settings.EDIT_LOCK_VALUE
    request_id = getattr(request.state, "request_id", "unknown")

    try:
        has_lock_col = _table_has_column(db, base_table, lock_field)
        select_col = dialect.quote_ident(lock_field) if has_lock_col else q_pk
        lock_sql = dialect.lock_for_update(base_table, select_col, pk_field)
        lock_row = db.execute(text(lock_sql), {"id": recordId}).mappings().first()
        if not lock_row:
            raise AppError(status_code=404, code="not_found", message="Record not found")

        if has_lock_col and lock_field in lock_row and lock_row[lock_field] != lock_val:
            raise AppError(status_code=409, code="conflict", message="Document already in flow (locked)")

        if not header_data and not grids_payload:
            return get_form_record(hdrId, recordId, db, user)

        if header_data:
            set_clauses = ", ".join([f"{dialect.quote_ident(k)} = :{k}" for k in header_data])
            update_data = {**header_data, "id": recordId}
            update_sql = f"UPDATE {base_table} SET {set_clauses} WHERE {q_pk} = :id"
            db.execute(text(update_sql), update_data)

        for g_id_str, g_content in grids_payload.items():
            g_hdr_id = int(g_id_str)
            grid_screen = meta_service.get_screen(db, g_hdr_id)
            grid_base_table = grid_screen.get("hdr_basetable")
            if not grid_base_table:
                continue

            grid_addremove = bool(grid_screen.get("hdr_addremove", 1))

            grid_cols = meta_service.repo.get_grid_columns(db, g_hdr_id)
            parent_field = "doc_id"
            row_number_field = "trans_idx"
            row_key = "trans_id"
            update_cols_map: dict[str, str] = {}
            for gc in grid_cols:
                col_name = gc.get("col_name")
                if col_name and bool(gc.get("col_update")):
                    update_cols_map[col_name.lower()] = col_name
                if gc.get("col_key") == 1 and col_name:
                    row_key = col_name
                elif gc.get("col_key") == 2 and col_name:
                    parent_field = col_name
                elif gc.get("col_key") == 3 and col_name:
                    row_number_field = col_name

            q_row_key = dialect.quote_ident(row_key)
            q_parent = dialect.quote_ident(parent_field)
            reserved_lower = {
                parent_field.lower(),
                row_key.lower(),
                row_number_field.lower() if row_number_field else "",
            }

            deleted_ids = g_content.get("deleted", [])
            if deleted_ids:
                if not grid_addremove:
                    raise AppError(status_code=403, code="forbidden", message=f"Grid {g_id_str} add/remove is disabled")
                for del_id in deleted_ids:
                    del_sql = f"DELETE FROM {grid_base_table} WHERE {q_row_key} = :del_id AND {q_parent} = :recordId"
                    del_res = db.execute(text(del_sql), {"del_id": del_id, "recordId": recordId})
                    if del_res.rowcount == 0:
                        raise NotFound(f"Grid row {del_id} not found for document {recordId}")

            rows = g_content.get("rows", [])
            pending_inserts: list[dict[str, Any]] = []
            for idx, r_data in enumerate(rows, start=1):
                r_id = r_data.get(row_key)
                is_new = not r_id or str(r_id) in ("0", "None", "")

                if is_new:
                    if not grid_addremove:
                        raise AppError(status_code=403, code="forbidden", message=f"Grid {g_id_str} add/remove is disabled")
                    row_dict: dict[str, Any] = {parent_field: recordId}
                    if row_number_field:
                        row_dict[row_number_field] = r_data.get(row_number_field, idx)

                    for rk, rv in r_data.items():
                        rk_lower = str(rk).lower()
                        if rk_lower in update_cols_map and rk_lower not in reserved_lower:
                            row_dict[update_cols_map[rk_lower]] = rv

                    if row_dict:
                        pending_inserts.append(row_dict)
                else:
                    row_dict = {}
                    if row_number_field:
                        row_dict[row_number_field] = r_data.get(row_number_field, idx)

                    for rk, rv in r_data.items():
                        rk_lower = str(rk).lower()
                        if rk_lower in update_cols_map and rk_lower not in reserved_lower:
                            row_dict[update_cols_map[rk_lower]] = rv

                    if row_dict:
                        set_clauses = ", ".join([f"{dialect.quote_ident(k)} = :{k}" for k in row_dict])
                        update_row_data = {**row_dict, "r_id": r_id, "recordId": recordId}
                        grid_update_sql = (
                            f"UPDATE {grid_base_table} SET {set_clauses} "
                            f"WHERE {q_row_key} = :r_id AND {q_parent} = :recordId"
                        )
                        with timed_query("form.grid_update", g_hdr_id, grid_update_sql):
                            upd_res = db.execute(text(grid_update_sql), update_row_data)
                        if upd_res.rowcount == 0:
                            raise NotFound(f"Grid row {r_id} not found for document {recordId}")

            if pending_inserts:
                _batch_insert_grid_rows(db, grid_base_table, pending_inserts, g_hdr_id, dialect=dialect)

        db.commit()
        return get_form_record(hdrId, recordId, db, user)
    except AppError:
        db.rollback()
        raise
    except DBAPIError as exc:
        db.rollback()
        logger.error(f"req_id={request_id} update form hdrId={hdrId} recordId={recordId} DB error: {exc}")
        raise map_db_error(exc)
    except Exception:
        db.rollback()
        logger.exception(f"req_id={request_id} update form hdrId={hdrId} recordId={recordId} unexpected error")
        raise InternalError("An unexpected error occurred")


def execute_delete_record(
    db: Session,
    form_hdr_id: int,
    record_id: Any,
    user: dict[str, Any],
    request_id: str = "unknown",
) -> dict[str, Any]:
    """Transactionally lock, validate docflow_seq, delete child saveWithForm grids, and delete the header record."""
    dialect = get_dialect()
    user_roles = user.get("roles", [])
    meta = meta_service.get_form_meta(db, form_hdr_id, user_roles, user=user)
    header = meta_service.get_screen(db, form_hdr_id)
    base_table = header.get("hdr_basetable")
    if not base_table:
        raise AppError(status_code=400, code="bad_request", message="Base table not found")

    pk_field = meta.get("idField", "id")
    q_pk = dialect.quote_ident(pk_field)
    lock_field = settings.EDIT_LOCK_FIELD
    lock_val = settings.EDIT_LOCK_VALUE

    try:
        has_lock_col = _table_has_column(db, base_table, lock_field)
        select_col = dialect.quote_ident(lock_field) if has_lock_col else q_pk
        lock_sql = dialect.lock_for_update(base_table, select_col, pk_field)
        with timed_query("form.delete_lock", form_hdr_id, lock_sql):
            lock_row = db.execute(text(lock_sql), {"id": record_id}).mappings().first()
        if not lock_row:
            raise AppError(status_code=404, code="not_found", message="Record not found")

        if has_lock_col and lock_field in lock_row and lock_row[lock_field] != lock_val:
            raise AppError(status_code=409, code="conflict", message="Document already in flow (locked)")

        # Delete child rows for saveWithForm grids inside the same transaction
        for g_id_str, g_meta in meta.get("grids", {}).items():
            if isinstance(g_meta, dict) and not g_meta.get("saveWithForm", True):
                continue
            grid_screen = meta_service.get_screen(db, int(g_id_str))
            grid_base_table = grid_screen.get("hdr_basetable")
            if not grid_base_table:
                continue
            parent_field = (g_meta.get("parentField") if isinstance(g_meta, dict) else None) or "doc_id"
            q_parent = dialect.quote_ident(parent_field)
            child_del_sql = f"DELETE FROM {grid_base_table} WHERE {q_parent} = :id"
            with timed_query("form.delete_grid", g_id_str, child_del_sql):
                db.execute(text(child_del_sql), {"id": record_id})

        delete_sql = f"DELETE FROM {base_table} WHERE {q_pk} = :id"
        with timed_query("form.delete_header", form_hdr_id, delete_sql):
            db.execute(text(delete_sql), {"id": record_id})
        db.commit()
        return {"recordId": record_id, "deleted": True}
    except AppError:
        db.rollback()
        raise
    except DBAPIError as exc:
        db.rollback()
        logger.error(f"req_id={request_id} delete form hdrId={form_hdr_id} recordId={record_id} DB error: {exc}")
        raise map_db_error(exc)
    except Exception:
        db.rollback()
        logger.exception(f"req_id={request_id} delete form hdrId={form_hdr_id} recordId={record_id} unexpected error")
        raise InternalError("An unexpected error occurred")


@router.delete("/{hdrId}/records/{recordId}")
def delete_form_record(
    hdrId: int,
    recordId: Any,
    request: Request,
    db: Session = Depends(get_db_write),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    if not settings.ENABLE_WRITES or not settings.ENABLE_DELETE:
        raise AppError(
            status_code=403,
            code="forbidden",
            message="Deletes are disabled",
            details=[{"code": "writes_disabled"}],
        )

    user_roles = user.get("roles", [])
    if not meta_service.can_remove(db, hdrId, user_roles):
        deny_reason = _resolve_can_add_denial_reason(db, hdrId, user_roles)
        raise AppError(
            status_code=403,
            code="forbidden",
            message="Access denied",
            details=[{"code": deny_reason}],
        )

    request_id = getattr(request.state, "request_id", "unknown")
    return execute_delete_record(db, hdrId, recordId, user, request_id)


@router.get("/{hdrId}/fields/{name}/options")
def get_field_options(
    hdrId: int,
    name: str,
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    dialect = get_dialect()
    user_roles = user.get("roles", [])
    header = meta_service.get_screen(db, hdrId)
    if not allowed(header.get("hdr_level"), user_roles):
        raise Forbidden("Access denied")

    details_table = dialect.system_table("form_details")
    sql = f"""
    SELECT d.col_uitype, d.col_controlexpr
    FROM {details_table} d
    WHERE d.hdr_id = :hdr_id AND d.col_name = :name
    """
    res = db.execute(text(sql), {"hdr_id": hdrId, "name": name}).mappings().first()
    if not res:
        return {"options": []}

    uitype = (res.get("col_uitype") or "").strip().lower()
    expr = (res.get("col_controlexpr") or "").strip()

    if uitype == "combobox":
        return {"options": []}
    if uitype in ("comboquery", "xcomboquery") and expr:
        param_values: dict[str, Any] = {
            "_USERID": user.get("id"),
            "_USERLOGIN": user.get("login"),
            "_CCID": user.get("ccId"),
            "_USERLEVEL": ",".join(user_roles),
        }
        for k, v in request.query_params.items():
            if not k.startswith("_"):
                param_values[k] = v
        bound_sql, bound_params = bind_named(expr, param_values, prefix="p")
        rows = db.execute(text(bound_sql), bound_params).mappings().all()
        return {"options": [serialize_row(dict(r)) for r in rows]}

    return {"options": []}

from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_db, get_db_write
from app.core.deps import get_current_user
from app.core.dialect import get_dialect
from app.core.errors import (
    AppError,
    Forbidden,
    InvalidCursor,
    InvalidFilter,
    NotFound,
    ValidationFailed,
    WrongScreenType,
)
from app.core.pagination import (
    BROWSER_DEFAULT_SIZE,
    BROWSER_MAX_SIZE,
    build_keyset_predicate,
    decode_cursor,
    finish_page,
    make_fingerprint,
    resolve_sort,
)
from app.core.timing import timed_query
from app.modules.form.router import execute_delete_record
from app.modules.meta.service import MetaService
from app.shared.params import bind_named, strip_trailing_order_by
from app.shared.roles import allowed
from app.shared.types import serialize_row

router = APIRouter(prefix="/browsers", tags=["browsers"])
meta_service = MetaService()


@router.get("/{hdrId}/rows")
def get_browser_rows(
    hdrId: int,
    request: Request,
    pageSize: int | None = None,
    cursor: str | None = None,
    q: str | None = None,
    sort: str | None = None,
    includeTotal: bool | None = None,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    dialect = get_dialect()
    user_roles = user.get("roles", [])
    header = meta_service.get_screen(db, hdrId)
    if not allowed(header.get("hdr_level"), user_roles):
        raise Forbidden("Access denied")

    browser_meta = meta_service.get_browser_meta(db, hdrId, user_roles, user=user)

    expr = (header.get("hdr_expr") or "").strip()
    if not expr:
        res = {
            "items": [],
            "pageSize": BROWSER_DEFAULT_SIZE,
            "hasMore": False,
            "nextCursor": None,
        }
        if includeTotal:
            res["total"] = 0
        return res

    if not expr.lower().startswith("select"):
        expr = f"SELECT * FROM {expr}"

    if pageSize is None:
        pageSize = BROWSER_DEFAULT_SIZE
    if pageSize < 1:
        raise ValidationFailed(
            "pageSize must be at least 1",
            [{"field": "pageSize", "code": "out_of_range", "problem": "must be >= 1"}],
        )
    pageSize = min(pageSize, BROWSER_MAX_SIZE)

    if q and len(q) > 100:
        raise ValidationFailed(
            "Search query 'q' exceeds 100 characters",
            [{"field": "q", "code": "too_long", "problem": "max length 100"}],
        )

    schema_version = browser_meta.get("schemaVersion", "1")
    row_key = browser_meta.get("rowKey")
    date_col = browser_meta.get("dateColumn")
    columns_meta = browser_meta.get("columns", [])
    known_columns = {c["name"] for c in columns_meta if c.get("name")}
    known_lower = {c.lower(): c for c in known_columns}

    default_order = []
    if date_col and date_col.lower() in known_lower:
        default_order.append((known_lower[date_col.lower()], "desc"))
    elif row_key and row_key.lower() in known_lower:
        default_order.append((known_lower[row_key.lower()], "desc"))
    elif known_columns:
        first_col = min(known_columns)
        default_order.append((first_col, "asc"))

    if row_key and row_key.lower() not in known_lower:
        known_columns.add(row_key)

    resolved_sort = resolve_sort(known_columns, sort, default_order, row_key)

    query_params = dict(request.query_params)
    query_params_lower = {k.lower(): v for k, v in query_params.items()}
    filter_values: dict[str, str] = {}
    param_values = {
        "_USERID": user.get("id"),
        "_USERLOGIN": user.get("login"),
        "_CCID": user.get("ccId"),
        "_USERLEVEL": ",".join(user_roles),
    }

    filters_meta = browser_meta.get("filters", [])
    required_filters = {
        f["name"].lower() for f in filters_meta if f.get("required") and f.get("name")
    }

    for f_meta in filters_meta:
        fname = f_meta.get("name")
        if not fname:
            continue
        fname_lower = fname.lower()
        val = query_params.get(fname)
        if val is None:
            val = query_params_lower.get(fname_lower)
        if val is not None:
            filter_values[fname] = val
            param_values[fname] = val
            param_values[fname_lower] = val
        elif fname_lower in required_filters:
            raise InvalidFilter(
                f"Required filter '{fname}' is missing",
                [{"field": fname, "code": "required", "problem": "Required filter missing"}],
            )

    for k, v in query_params.items():
        if (
            not k.startswith("_")
            and k not in ("pageSize", "cursor", "q", "sort", "includeTotal")
            and k not in filter_values
        ):
            filter_values[k] = v
            param_values[k] = v

    fingerprint = make_fingerprint(hdrId, resolved_sort, filter_values, q, schema_version)

    if cursor:
        cursor_data = decode_cursor(cursor)
        if not cursor_data:
            raise InvalidCursor("Invalid cursor")
        if cursor_data.get("fp") != fingerprint:
            raise InvalidCursor("The list changed or filters differ, restart from the first page")
        last_values = cursor_data.get("last", [])
    else:
        cursor_data = None
        last_values = []

    bound_sql, bound_params = bind_named(expr, param_values, prefix="p")
    inner_sql = strip_trailing_order_by(bound_sql)

    base_where_clauses: list[str] = []
    base_params: dict[str, Any] = dict(bound_params)

    if q:
        visible_text_cols = [
            c["name"]
            for c in columns_meta
            if not c.get("hidden") and c.get("type") == "text" and c.get("name")
        ][:8]
        if visible_text_cols:
            escaped_q = f"%{dialect.escape_like(q)}%"
            q_clauses = []
            for q_idx, col in enumerate(visible_text_cols):
                q_param = f"q{q_idx}"
                q_clauses.append(dialect.ilike_predicate("x", col, q_param))
                base_params[q_param] = escaped_q
            base_where_clauses.append(f"({' OR '.join(q_clauses)})")

    row_where_clauses = list(base_where_clauses)
    row_params: dict[str, Any] = dict(base_params)

    if cursor_data and last_values:
        keyset_sql, keyset_params = build_keyset_predicate(
            resolved_sort, last_values, dialect=dialect, prefix="ks"
        )
        if keyset_sql:
            row_where_clauses.append(keyset_sql)
            row_params.update(keyset_params)

    row_where_sql = f"WHERE {' AND '.join(row_where_clauses)}" if row_where_clauses else ""
    base_where_sql = f"WHERE {' AND '.join(base_where_clauses)}" if base_where_clauses else ""

    order_parts = [f"x.{dialect.quote_ident(col)} {direction}" for col, direction in resolved_sort]
    order_sql = f"ORDER BY {', '.join(order_parts)}" if order_parts else ""

    fetch_count = pageSize + 1
    base_select = f"SELECT * FROM ({inner_sql}) AS x {row_where_sql} {order_sql}".strip()
    query_sql = dialect.wrap_limit(base_select, fetch_count)

    with timed_query("browser.rows", hdrId, query_sql) as qm:
        rows_result = db.execute(text(query_sql), row_params).mappings().all()
        qm["rows"] = len(rows_result)
    items = [serialize_row(dict(r)) for r in rows_result]

    page = finish_page(items, pageSize, resolved_sort, hdrId, fingerprint)
    res_dict = page.model_dump()
    if includeTotal:
        count_sql = f"SELECT COUNT(*) FROM ({inner_sql}) AS x {base_where_sql}"
        with timed_query("browser.total", hdrId, count_sql):
            total_count = db.execute(text(count_sql), base_params).scalar()
        res_dict["total"] = total_count
    else:
        res_dict.pop("total", None)

    return res_dict


@router.delete("/{hdrId}/rows/{rowId}")
def delete_browser_row(
    hdrId: int,
    rowId: Any,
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
    browser_header = meta_service.get_screen(db, hdrId)
    if (browser_header.get("hdr_type") or "").upper() != "BROWSER":
        raise WrongScreenType(f"Expected BROWSER, got {browser_header.get('hdr_type')}")

    if not allowed(browser_header.get("hdr_level"), user_roles):
        raise AppError(
            status_code=403,
            code="forbidden",
            message="Access denied",
            details=[{"code": "role_not_allowed"}],
        )

    dtl_code = (browser_header.get("dtl_code") or "").strip()
    if not dtl_code:
        raise AppError(
            status_code=403,
            code="forbidden",
            message="Browser has no detail form for delete",
            details=[{"code": "no_detail_form"}],
        )

    if not allowed(browser_header.get("doc_header"), user_roles):
        raise AppError(
            status_code=403,
            code="forbidden",
            message="Access denied (canRemove is false)",
            details=[{"code": "role_not_allowed"}],
        )

    detail_hdr_id = meta_service.resolve_hdr_id(db, dtl_code)
    if not detail_hdr_id:
        raise NotFound(f"Detail form '{dtl_code}' not found for browser {hdrId}")

    detail_header = meta_service.get_screen(db, detail_hdr_id)
    if not allowed(detail_header.get("hdr_level"), user_roles):
        raise AppError(
            status_code=403,
            code="forbidden",
            message="Access denied (detail form role)",
            details=[{"code": "role_not_allowed"}],
        )

    request_id = getattr(request.state, "request_id", "unknown")
    result = execute_delete_record(db, detail_hdr_id, rowId, user, request_id)
    return {
        "rowId": rowId,
        "recordId": result["recordId"],
        "detailHdrId": detail_hdr_id,
        "deleted": True,
    }

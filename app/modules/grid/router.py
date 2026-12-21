from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.dialect import get_dialect
from app.core.errors import AppError, Forbidden
from app.core.timing import timed_query
from app.modules.meta.service import MetaService
from app.shared.params import bind_named, strip_trailing_order_by
from app.shared.roles import allowed
from app.shared.types import serialize_row

router = APIRouter(prefix="/grids", tags=["grids"])
meta_service = MetaService()


@router.get("/{hdrId}/rows")
def get_grid_rows(
    hdrId: int,
    parentId: Any | None = None,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    dialect = get_dialect()
    user_roles = user.get("roles", [])
    header = meta_service.get_screen(db, hdrId)
    if (header.get("hdr_type") or "").upper() != "GRID":
        raise AppError(
            status_code=404,
            code="wrong_screen_type",
            message=f"Expected GRID, got {header.get('hdr_type')}",
        )

    if header.get("hdr_level") and not allowed(header.get("hdr_level"), user_roles):
        raise Forbidden("Access denied")

    expr = (header.get("hdr_expr") or "").strip()
    if not expr:
        return {"items": []}

    if not expr.lower().startswith("select"):
        expr = f"SELECT * FROM {expr}"

    param_values = {
        "_USERID": user.get("id"),
        "_USERLOGIN": user.get("login"),
        "_CCID": user.get("ccId"),
        "_USERLEVEL": ",".join(user_roles),
    }
    bound_sql, bound_params = bind_named(expr, param_values, prefix="p")
    inner_sql = strip_trailing_order_by(bound_sql)

    query_params: dict[str, Any] = dict(bound_params)
    if parentId is not None:
        grid_meta = meta_service.build_grid_meta(db, hdrId, user_roles)
        parent_field = grid_meta.get("parentField") or "doc_id"
        q_parent = dialect.quote_ident(parent_field)
        query = f"SELECT * FROM ({inner_sql}) AS x WHERE x.{q_parent} = :parent_id"
        query_params["parent_id"] = parentId
    else:
        query = bound_sql

    with timed_query("grid.rows", hdrId, query) as qm:
        rows = db.execute(text(query), query_params).mappings().all()
        qm["rows"] = len(rows)
    return {"items": [serialize_row(dict(r)) for r in rows]}

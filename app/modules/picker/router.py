from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.errors import AppError, Forbidden, ValidationFailed
from app.core.pagination import PICKER_DEFAULT_SIZE, PICKER_MAX_SIZE
from app.core.timing import timed_query
from app.modules.meta.service import MetaService
from app.shared.params import bind_named
from app.shared.roles import allowed
from app.shared.types import serialize_row

router = APIRouter(prefix="/pickers", tags=["pickers"])
meta_service = MetaService()


@router.get("/{hdrId}/rows")
def get_picker_rows(
    hdrId: int,
    request: Request,
    q: str | None = None,
    page: int = 1,
    pageSize: int = PICKER_DEFAULT_SIZE,
    db: Session = Depends(get_db),  # noqa: B008
    user: dict = Depends(get_current_user),  # noqa: B008
):
    if page < 1:
        raise ValidationFailed(
            "page must be at least 1",
            [{"field": "page", "code": "out_of_range", "problem": "must be >= 1"}],
        )
    if pageSize < 1:
        raise ValidationFailed(
            "pageSize must be at least 1",
            [{"field": "pageSize", "code": "out_of_range", "problem": "must be >= 1"}],
        )
    pageSize = min(pageSize, PICKER_MAX_SIZE)

    user_roles = user.get("roles", [])
    header = meta_service.get_screen(db, hdrId)
    if (header.get("hdr_type") or "").upper() != "PICKER":
        raise AppError(
            status_code=404,
            code="wrong_screen_type",
            message=f"Expected PICKER, got {header.get('hdr_type')}",
        )

    if header.get("hdr_level") and not allowed(header.get("hdr_level"), user_roles):
        raise Forbidden("Access denied")

    expr = (header.get("hdr_expr") or "").strip()
    if not expr:
        return {"items": []}

    if not expr.lower().startswith("select"):
        expr = f"SELECT * FROM {expr}"

    param_values: dict[str, object] = {
        "_USERID": user.get("id"),
        "_USERLOGIN": user.get("login"),
        "_CCID": user.get("ccId"),
        "_USERLEVEL": ",".join(user_roles),
    }
    for k, v in request.query_params.items():
        if not k.startswith("_") and k not in ("q", "page", "pageSize"):
            param_values[k] = v

    bound_sql, bound_params = bind_named(expr, param_values, prefix="p")
    with timed_query("picker.rows", hdrId, bound_sql) as qm:
        rows = db.execute(text(bound_sql), bound_params).mappings().all()
        qm["rows"] = len(rows)
    items = [serialize_row(dict(r)) for r in rows]
    if q:
        q_lower = q.lower()
        items = [
            item
            for item in items
            if any(q_lower in str(v).lower() for v in item.values() if v is not None)
        ]

    start = (page - 1) * pageSize
    return {"items": items[start : start + pageSize]}

import logging
import re
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_db_write
from app.core.deps import get_current_user
from app.core.dialect import get_dialect
from app.core.errors import AppError, InternalError, map_db_error
from app.core.timing import timed_query
from app.modules.meta.service import MetaService
from app.shared.params import bind_named
from app.shared.roles import allowed

logger = logging.getLogger("erp-api")
router = APIRouter(prefix="/screens", tags=["commands"])
meta_service = MetaService()

CommandHandler = Callable[[Session, dict[str, Any], dict[str, Any]], list[dict[str, Any]]]
PYTHON_COMMAND_HANDLERS: dict[str, CommandHandler] = {}


def register_command_handler(key: str, handler: CommandHandler) -> None:
    """Register an optional Python handler invoked by `PY:<key>` in Form.Commands.cmd_controlexpr."""
    PYTHON_COMMAND_HANDLERS[key.strip()] = handler


@router.post("/{hdrId}/commands/{cmdId}/run")
def run_command(
    hdrId: int,
    cmdId: int,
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
    screen = meta_service.get_screen(db, hdrId)
    if not allowed(screen.get("hdr_level"), user_roles):
        raise AppError(
            status_code=403,
            code="forbidden",
            message="Access denied",
            details=[{"code": "role_not_allowed"}],
        )

    cmd_table = dialect.system_table("form_commands")
    sql = f"SELECT * FROM {cmd_table} WHERE cmd_id = :cmdId"
    cmd = db.execute(text(sql), {"cmdId": cmdId}).mappings().first()
    if not cmd or cmd.get("hdr_id") != hdrId:
        raise AppError(status_code=404, code="not_found", message="Command not found")

    if not allowed(cmd.get("cmd_privilege"), user_roles):
        raise AppError(
            status_code=403,
            code="forbidden",
            message="Command permission denied",
            details=[{"code": "role_not_allowed"}],
        )

    controlexpr = (cmd.get("cmd_controlexpr") or "").strip()
    if not controlexpr:
        return {"ok": True, "message": None, "actions": [], "dropped": 0}

    values = payload.get("values", {})
    param_values = {
        "_USERID": user.get("id"),
        "_USERLOGIN": user.get("login"),
        "_CCID": user.get("ccId"),
        "_USERLEVEL": ",".join(user_roles),
        **{k: v for k, v in values.items() if not k.startswith("_")},
    }

    actions: list[dict[str, Any]] = []
    dropped = 0
    request_id = getattr(request.state, "request_id", "unknown")

    try:
        if controlexpr.upper().startswith("PY:"):
            handler_key = controlexpr[3:].strip()
            handler = PYTHON_COMMAND_HANDLERS.get(handler_key)
            if not handler:
                raise AppError(
                    status_code=501,
                    code="not_implemented",
                    message=f"Command handler '{handler_key}' is not registered",
                )
            with timed_query("command.py", f"{hdrId}:{cmdId}", f"PY:{handler_key}"):
                handler_actions = handler(db, param_values, user) or []
            actions.extend(handler_actions)
        else:
            statements = [s.strip() for s in controlexpr.split(";") if s.strip()]
            for stmt in statements:
                stmt_lower = stmt.lower()
                if stmt_lower.startswith(("exec", "select", "call")):
                    bound_sql, bound_params = bind_named(stmt, param_values, prefix="p")
                    with timed_query("command.run", f"{hdrId}:{cmdId}", bound_sql):
                        result = db.execute(text(bound_sql), bound_params)
                    if result.returns_rows:
                        for row in result:
                            for val in row:
                                if isinstance(val, str):
                                    v_clean = val.strip()
                                    if v_clean == "REFRESHFORM();":
                                        actions.append({"type": "refresh"})
                                    elif v_clean == "SAVEFORM();":
                                        actions.append({"type": "save"})
                                    elif v_clean.startswith("alert("):
                                        match = re.match(r"alert\('(.*)'\)", v_clean)
                                        msg = match.group(1) if match else v_clean
                                        actions.append({"type": "alert", "message": msg})
                                    else:
                                        dropped += 1
                else:
                    dropped += 1

        db.commit()
    except AppError:
        db.rollback()
        raise
    except DBAPIError as exc:
        db.rollback()
        logger.error(f"req_id={request_id} command hdrId={hdrId} cmdId={cmdId} DB error: {exc}")
        raise map_db_error(exc)
    except Exception:
        db.rollback()
        logger.exception(f"req_id={request_id} command hdrId={hdrId} cmdId={cmdId} unexpected error")
        raise InternalError("An unexpected error occurred")

    return {
        "ok": True,
        "message": cmd.get("cmd_message"),
        "actions": actions,
        "dropped": dropped,
    }

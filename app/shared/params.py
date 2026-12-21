import re
from collections.abc import Mapping
from typing import Any

from app.core.errors import AppError

PARAM_REGEX = re.compile(r"::(\w+)::")
_TOP_LEVEL_ORDER_BY_RE = re.compile(r"\border\s+by\b", re.IGNORECASE)
_TOP_SELECT_RE = re.compile(r"^\s*select\s+(?:distinct\s+)?top\b", re.IGNORECASE)
_OFFSET_OR_LIMIT_RE = re.compile(r"\b(?:offset|limit)\b", re.IGNORECASE)


def bind_named(
    sql: str,
    values: Mapping[str, Any],
    required_params: set[str] | None = None,
    prefix: str = "p",
) -> tuple[str, dict[str, Any]]:
    """Return (sql_with_named_params, params_dict). Parameter names match case-insensitively."""
    required_lower = {r.lower() for r in (required_params or set())}
    lower_values = {k.lower(): v for k, v in values.items()}
    params: dict[str, Any] = {}
    idx = 0

    def replacer(match: re.Match) -> str:
        nonlocal idx
        param_name = match.group(1)
        param_lower = param_name.lower()
        key = f"{prefix}{idx}"
        idx += 1

        if param_lower in lower_values:
            params[key] = lower_values[param_lower]
        elif param_lower in required_lower:
            raise AppError(
                status_code=422,
                code="validation_failed",
                message=f"Missing required parameter: {param_name}",
            )
        else:
            params[key] = None
        return f":{key}"

    return PARAM_REGEX.sub(replacer, sql), params


def bind(
    sql: str,
    values: Mapping[str, Any],
    required_params: set[str] | None = None,
) -> tuple[str, list[Any]]:
    """Return (sql_with_question_marks, params_in_order). Names are matched case-insensitively."""
    required_params = required_params or set()
    required_lower = {r.lower() for r in required_params}

    lower_values = {k.lower(): v for k, v in values.items()}
    params: list[Any] = []

    def replacer(match: re.Match) -> str:
        param_name = match.group(1)
        param_name_lower = param_name.lower()

        if param_name_lower in lower_values:
            val = lower_values[param_name_lower]
            params.append(val)
        elif param_name_lower in required_lower:
            raise AppError(
                status_code=422,
                code="validation_failed",
                message=f"Missing required parameter: {param_name}",
            )
        else:
            params.append(None)
        return "?"

    bound_sql = PARAM_REGEX.sub(replacer, sql)
    return bound_sql, params


def strip_trailing_order_by(sql: str) -> str:
    """
    Strips a top-level trailing ORDER BY clause before wrapping SQL in a derived table
    (SQL Server error 1033). Preserves ORDER BY inside subqueries/OVER() or when TOP/OFFSET/LIMIT is present.
    """
    cleaned = sql.strip().rstrip(";").strip()
    if not cleaned:
        return cleaned

    if _TOP_SELECT_RE.match(cleaned):
        return cleaned

    # Mask parenthesized blocks and string literals to find top-level ORDER BY safely
    chars = list(cleaned)
    masked = []
    depth = 0
    in_single = False
    i = 0
    n = len(chars)
    while i < n:
        ch = chars[i]
        if in_single:
            masked.append(" ")
            if ch == "'":
                if i + 1 < n and chars[i + 1] == "'":
                    masked.append(" ")
                    i += 2
                    continue
                in_single = False
        else:
            if ch == "'":
                in_single = True
                masked.append(" ")
            elif ch == "(":
                depth += 1
                masked.append(" ")
            elif ch == ")":
                depth = max(0, depth - 1)
                masked.append(" ")
            elif depth > 0:
                masked.append(" ")
            else:
                masked.append(ch)
        i += 1

    top_level = "".join(masked)
    matches = list(_TOP_LEVEL_ORDER_BY_RE.finditer(top_level))
    if not matches:
        return cleaned

    last_match = matches[-1]
    tail = top_level[last_match.start() :]
    if _OFFSET_OR_LIMIT_RE.search(tail):
        return cleaned

    return cleaned[: last_match.start()].rstrip()

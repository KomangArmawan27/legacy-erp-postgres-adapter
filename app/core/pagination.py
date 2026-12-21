import base64
import hashlib
import json
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

from app.core.dialect import Dialect, get_dialect

T = TypeVar("T")

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 500

BROWSER_DEFAULT_SIZE = 50
BROWSER_MAX_SIZE = 200

PICKER_DEFAULT_SIZE = 30
PICKER_MAX_SIZE = 100

GRID_DEFAULT_SIZE = 100
GRID_MAX_SIZE = 500


class Page(BaseModel, Generic[T]):
    items: list[T]
    pageSize: int
    hasMore: bool
    nextCursor: str | None = None
    total: int | None = None


def make_fingerprint(
    hdr_id: int | str,
    sort: list[tuple[str, str]],
    filters: dict[str, Any] | None = None,
    q: str | None = None,
    schema_version: str | int | None = None,
) -> str:
    payload = {
        "hdr": str(hdr_id),
        "sort": sort,
        "filters": sorted(filters.items()) if filters else [],
        "q": q or "",
        "sv": str(schema_version or 1),
    }
    raw = json.dumps(payload, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:8]


def encode_cursor(values: dict[str, Any]) -> str:
    raw = json.dumps(values).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("utf-8")
    if len(encoded) > 1024:
        raise ValueError("Cursor exceeds maximum length of 1KB")
    return encoded


def decode_cursor(cursor: str | None) -> dict[str, Any] | None:
    if not cursor:
        return None
    try:
        if len(cursor) > 1024:
            return None
        raw = base64.urlsafe_b64decode(cursor.encode("utf-8"))
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or data.get("v") != 1:
            return None
        return data
    except (ValueError, TypeError, json.JSONDecodeError, UnicodeDecodeError):
        return None


def resolve_sort(
    known_columns: set[str],
    sort_param: str | None,
    default_order: list[tuple[str, str]],
    row_key: str | None,
) -> list[tuple[str, str]]:
    """
    Resolves sort parameter into a list of (canonical_column_name, direction) tuples.
    Matches column names case-insensitively while preserving canonical DB casing.
    Appends row_key as final tie-breaker if not already present.
    Raises InvalidSort if unknown column or too many columns.
    """
    from app.core.errors import InvalidSort

    canonical_map = {c.lower(): c for c in known_columns if c}

    parsed: list[tuple[str, str]] = []
    if sort_param:
        parts = [p.strip() for p in sort_param.split(",") if p.strip()]
        if len(parts) > 2:
            raise InvalidSort("At most 2 sort columns allowed")
        for part in parts:
            sub = part.split(":")
            col = sub[0].strip()
            direction = sub[1].strip().lower() if len(sub) > 1 else "asc"
            if direction not in ("asc", "desc"):
                direction = "asc"
            canonical_col = canonical_map.get(col.lower())
            if not canonical_col:
                raise InvalidSort(f"Sort column '{col}' is not allowed")
            parsed.append((canonical_col, direction))
    else:
        for col, direction in default_order:
            canonical_col = canonical_map.get(col.lower(), col)
            parsed.append((canonical_col, direction))

    # Ensure row_key is present as tie-breaker
    if row_key:
        canonical_row_key = canonical_map.get(row_key.lower())
        if canonical_row_key and not any(c.lower() == canonical_row_key.lower() for c, _ in parsed):
            tie_dir = "desc" if default_order and default_order[0][1].lower() == "desc" else "asc"
            parsed.append((canonical_row_key, tie_dir))

    return parsed


def build_keyset_predicate(
    sort: list[tuple[str, str]],
    last_values: list[Any],
    dialect: Dialect | None = None,
    prefix: str = "ks",
) -> tuple[str, dict[str, Any]]:
    """
    Builds keyset pagination predicate using named parameters (:ks0, :ks1, ...):
    after(c1) OR (eq(c1) AND after(c2)) OR (eq(c1) AND eq(c2) AND after(c3)) ...
    """
    if not sort or not last_values or len(sort) != len(last_values):
        return "", {}

    active_dialect = dialect or get_dialect()
    clauses: list[str] = []
    params: dict[str, Any] = {}
    idx = 0

    for i in range(len(sort)):
        and_parts: list[str] = []
        for j in range(i):
            col, _ = sort[j]
            qcol = active_dialect.quote_ident(col)
            val = last_values[j]
            if val is None:
                and_parts.append(f"x.{qcol} IS NULL")
            else:
                key = f"{prefix}{idx}"
                idx += 1
                and_parts.append(f"x.{qcol} = :{key}")
                params[key] = val

        col, direction = sort[i]
        qcol = active_dialect.quote_ident(col)
        val = last_values[i]
        dir_lower = direction.lower()

        if val is None:
            if dir_lower == "desc":
                continue
            and_parts.append(f"x.{qcol} IS NOT NULL")
        else:
            key = f"{prefix}{idx}"
            idx += 1
            if dir_lower == "desc":
                and_parts.append(f"(x.{qcol} < :{key} OR x.{qcol} IS NULL)")
            else:
                and_parts.append(f"x.{qcol} > :{key}")
            params[key] = val

        if and_parts:
            if len(and_parts) == 1:
                clauses.append(and_parts[0])
            else:
                clauses.append(f"({' AND '.join(and_parts)})")

    if not clauses:
        return "", {}

    full_predicate = " OR ".join(clauses)
    return f"({full_predicate})", params


def escape_like_string(q: str, dialect: Dialect | None = None) -> str:
    r"""Escapes LIKE wildcards for the active SQL dialect (ESCAPE '\')."""
    active_dialect = dialect or get_dialect()
    return active_dialect.escape_like(q)


def finish_page(
    rows: list[dict[str, Any]],
    page_size: int,
    sort: list[tuple[str, str]],
    hdr_id: Any,
    fingerprint: str,
) -> Page[dict[str, Any]]:
    has_more = len(rows) > page_size
    if has_more:
        items = rows[:page_size]
    else:
        items = rows

    next_cursor = None
    if has_more and items:
        last_item = items[-1]
        lower_item = {k.lower(): v for k, v in last_item.items()}
        last_values = [
            last_item[col] if col in last_item else lower_item.get(col.lower())
            for col, _ in sort
        ]
        cursor_data = {
            "v": 1,
            "m": "keyset",
            "last": last_values,
            "fp": fingerprint,
        }
        next_cursor = encode_cursor(cursor_data)

    return Page(
        items=items,
        pageSize=page_size,
        hasMore=has_more,
        nextCursor=next_cursor,
    )

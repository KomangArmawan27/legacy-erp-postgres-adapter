from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.cache import TTLCache
from app.core.dialect import get_dialect
from app.core.timing import timed_query

_catalog_cache: TTLCache[list[dict[str, Any]]] = TTLCache("catalog", 600.0, maxsize=512)


def _split_qualified_name(table_name: str) -> list[tuple[str, bool]]:
    """Split a qualified table name on '.' outside double quotes or square brackets.

    Returns a list of (raw_identifier, was_quoted) tuples.
    """
    s = table_name.strip()
    parts: list[tuple[str, bool]] = []
    buf: list[str] = []
    in_double = False
    in_bracket = False
    was_quoted = False
    i = 0
    n = len(s)

    while i < n:
        ch = s[i]
        if in_double:
            if ch == '"':
                if i + 1 < n and s[i + 1] == '"':
                    buf.append('"')
                    i += 2
                    continue
                in_double = False
            else:
                buf.append(ch)
        elif in_bracket:
            if ch == "]":
                if i + 1 < n and s[i + 1] == "]":
                    buf.append("]")
                    i += 2
                    continue
                in_bracket = False
            else:
                buf.append(ch)
        else:
            if ch == '"':
                in_double = True
                was_quoted = True
            elif ch == "[":
                in_bracket = True
                was_quoted = True
            elif ch == ".":
                token = "".join(buf).strip()
                if token:
                    parts.append((token, was_quoted))
                buf = []
                was_quoted = False
            else:
                buf.append(ch)
        i += 1

    token = "".join(buf).strip()
    if token:
        parts.append((token, was_quoted))
    return parts


def parse_pg_table_name(table_name: str) -> tuple[str, str]:
    """Parse PostgreSQL schema.table (handling optional quotes, defaulting schema to 'public')."""
    parts = _split_qualified_name(table_name)
    if not parts:
        return "public", ""
    if len(parts) == 1:
        rel, rel_quoted = parts[0]
        return "public", rel if rel_quoted else rel.lower()
    schema, schema_quoted = parts[-2]
    rel, rel_quoted = parts[-1]
    return (
        schema if schema_quoted else schema.lower(),
        rel if rel_quoted else rel.lower(),
    )


def get_table_catalog(db: Session, table_name: str) -> list[dict[str, Any]]:
    dialect = get_dialect()
    cache_key = f"{dialect.name}:{table_name}"

    def _load() -> list[dict[str, Any]]:
        if dialect.name == "postgres":
            schema_name, rel_name = parse_pg_table_name(table_name)
            sql = """
            SELECT a.attname AS name,
                   pg_catalog.format_type(a.atttypid, a.atttypmod) AS type_name,
                   CASE WHEN a.atttypmod > 0 THEN a.atttypmod - 4 ELSE NULL END AS max_length,
                   0 AS precision,
                   0 AS scale,
                   NOT a.attnotnull AS is_nullable,
                   (a.attidentity <> '' OR pg_get_expr(ad.adbin, ad.adrelid) LIKE 'nextval(%') AS is_identity,
                   (a.attgenerated <> '') AS is_computed,
                   pg_get_expr(ad.adbin, ad.adrelid) AS default_definition
            FROM pg_catalog.pg_attribute a
            JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_catalog.pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
            WHERE n.nspname = :schema_name
              AND c.relname = :table_name
              AND a.attnum > 0
              AND NOT a.attisdropped
            ORDER BY a.attnum;
            """
            params = {"schema_name": schema_name, "table_name": rel_name}
        else:
            sql = """
            SELECT c.name,
                   t.name AS type_name,
                   c.max_length, c.precision, c.scale,
                   c.is_nullable, c.is_identity, c.is_computed,
                   OBJECT_DEFINITION(c.default_object_id) AS default_definition
            FROM sys.columns c
            JOIN sys.types t ON t.user_type_id = c.user_type_id
            WHERE c.object_id = OBJECT_ID(:table_name);
            """
            params = {"table_name": table_name}

        try:
            with timed_query("catalog", table_name, sql) as qm:
                result = db.execute(text(sql), params)
                columns = [
                    {
                        "name": row[0],
                        "type_name": row[1],
                        "max_length": row[2],
                        "precision": row[3],
                        "scale": row[4],
                        "is_nullable": bool(row[5]),
                        "is_identity": bool(row[6]),
                        "is_computed": bool(row[7]),
                        "default_definition": row[8],
                    }
                    for row in result
                ]
                qm["rows"] = len(columns)
            return columns
        except Exception:  # noqa: BLE001
            return []

    return _catalog_cache.get_or_load(cache_key, _load)


def clear_catalog_cache():
    _catalog_cache.clear()

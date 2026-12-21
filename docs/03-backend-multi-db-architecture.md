# 03. Backend Multi-DB Architecture (`DB_BACKEND=postgres | mssql`)

This document is the exact Python implementation blueprint for refactoring `graylite-be` into a clean **multi-database backend** (`DB_BACKEND=postgres | mssql`) while preserving every bug fix, caching optimization (`TTLCache`, `ETag`/`304`, `GZip`, `Server-Timing`, `/v1/admin/metrics`), and the exact `/v1` API contract.

---

## 1. The Dialect Abstraction (`app/core/dialect.py`)

Isolate every SQL dialect difference in one file:

```python
from typing import Protocol

from app.core.config import settings


class Dialect(Protocol):
    name: str

    def quote_ident(self, name: str) -> str: ...
    def system_table(self, logical_name: str) -> str: ...
    def wrap_limit(self, select_sql: str, limit: int) -> str: ...
    def top_zero_probe(self, inner_sql: str) -> str: ...
    def lock_for_update(self, table: str, select_cols: str, pk_field: str) -> str: ...
    def insert_returning(self, table: str, cols: list[str], pk_field: str) -> str: ...
    def ilike_predicate(self, alias: str, col: str, param_name: str) -> str: ...
    def escape_like(self, q: str) -> str: ...
    def now_expr(self) -> str: ...
    def trim_expr(self, expr: str) -> str: ...
    def coalesce_expr(self, expr: str, fallback: str) -> str: ...
    def length_expr(self, expr: str) -> str: ...


_SNAKE_SYSTEM_TABLES = {
    "user_management": "system.user_management",
    "user_level": "system.user_level",
    "control_objects": "system.control_objects",
    "form_headers": "system.form_headers",
    "form_browsers": "system.form_browsers",
    "form_details": "system.form_details",
    "form_grids": "system.form_grids",
    "form_variables": "system.form_variables",
    "form_commands": "system.form_commands",
    "flow_document": "system.flow_document",
    "flow_state": "system.flow_state",
    "flow_logic": "system.flow_logic",
    "flow_history": "system.flow_history",
}

_LEGACY_QUOTED_PG_TABLES = {
    "user_management": 'system."User.Management"',
    "user_level": 'system."User.Level"',
    "control_objects": 'system."Control.Objects"',
    "form_headers": 'system."Form.Headers"',
    "form_browsers": 'system."Form.Browsers"',
    "form_details": 'system."Form.Details"',
    "form_grids": 'system."Form.Grids"',
    "form_variables": 'system."Form.Variables"',
    "form_commands": 'system."Form.Commands"',
    "flow_document": 'system."Flow.Document"',
    "flow_state": 'system."Flow.State"',
    "flow_logic": 'system."Flow.Logic"',
    "flow_history": 'system."Flow.History"',
}

_MSSQL_SYSTEM_TABLES = {
    "user_management": "[System].[User.Management]",
    "user_level": "[System].[User.Level]",
    "control_objects": "[System].[Control.Objects]",
    "form_headers": "[System].[Form.Headers]",
    "form_browsers": "[System].[Form.Browsers]",
    "form_details": "[System].[Form.Details]",
    "form_grids": "[System].[Form.Grids]",
    "form_variables": "[System].[Form.Variables]",
    "form_commands": "[System].[Form.Commands]",
    "flow_document": "[System].[Flow.Document]",
    "flow_state": "[System].[Flow.State]",
    "flow_logic": "[System].[Flow.Logic]",
    "flow_history": "[System].[Flow.History]",
}


class PostgresDialect:
    name = "postgres"

    def __init__(self, schema_style: str = "snake"):
        self._tables = _LEGACY_QUOTED_PG_TABLES if schema_style == "legacy" else _SNAKE_SYSTEM_TABLES

    def quote_ident(self, name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    def system_table(self, logical_name: str) -> str:
        return self._tables[logical_name]

    def wrap_limit(self, select_sql: str, limit: int) -> str:
        return f"{select_sql} LIMIT {int(limit)}"

    def top_zero_probe(self, inner_sql: str) -> str:
        return f"SELECT * FROM ({inner_sql}) AS x LIMIT 0"

    def lock_for_update(self, table: str, select_cols: str, pk_field: str) -> str:
        pk = self.quote_ident(pk_field)
        return f"SELECT {select_cols} FROM {table} WHERE {pk} = :id FOR UPDATE"

    def insert_returning(self, table: str, cols: list[str], pk_field: str) -> str:
        col_sql = ", ".join(self.quote_ident(c) for c in cols)
        val_sql = ", ".join(f":{c}" for c in cols)
        pk = self.quote_ident(pk_field)
        return f"INSERT INTO {table} ({col_sql}) VALUES ({val_sql}) RETURNING {pk}"

    def ilike_predicate(self, alias: str, col: str, param_name: str) -> str:
        return f"CAST({alias}.{self.quote_ident(col)} AS TEXT) ILIKE :{param_name} ESCAPE '\\'"

    def escape_like(self, q: str) -> str:
        return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def now_expr(self) -> str:
        return "NOW()"

    def trim_expr(self, expr: str) -> str:
        return f"TRIM({expr})"

    def coalesce_expr(self, expr: str, fallback: str) -> str:
        return f"COALESCE({expr}, {fallback})"

    def length_expr(self, expr: str) -> str:
        return f"LENGTH({expr})"


class MssqlDialect:
    name = "mssql"

    def quote_ident(self, name: str) -> str:
        return "[" + name.replace("]", "]]") + "]"

    def system_table(self, logical_name: str) -> str:
        return _MSSQL_SYSTEM_TABLES[logical_name]

    def wrap_limit(self, select_sql: str, limit: int) -> str:
        # Insert TOP (N) right after leading SELECT
        stripped = select_sql.lstrip()
        return f"SELECT TOP ({int(limit)}) {stripped[6:]}"

    def top_zero_probe(self, inner_sql: str) -> str:
        return f"SELECT TOP 0 * FROM ({inner_sql}) AS x"

    def lock_for_update(self, table: str, select_cols: str, pk_field: str) -> str:
        pk = self.quote_ident(pk_field)
        return f"SELECT {select_cols} FROM {table} WITH (UPDLOCK, ROWLOCK) WHERE {pk} = :id"

    def insert_returning(self, table: str, cols: list[str], pk_field: str) -> str:
        col_sql = ", ".join(self.quote_ident(c) for c in cols)
        val_sql = ", ".join(f":{c}" for c in cols)
        pk = self.quote_ident(pk_field)
        return f"INSERT INTO {table} ({col_sql}) OUTPUT INSERTED.{pk} VALUES ({val_sql})"

    def ilike_predicate(self, alias: str, col: str, param_name: str) -> str:
        return f"{alias}.{self.quote_ident(col)} LIKE :{param_name} ESCAPE '\\'"

    def escape_like(self, q: str) -> str:
        return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("[", "\\[")

    def now_expr(self) -> str:
        return "GETDATE()"

    def trim_expr(self, expr: str) -> str:
        return f"LTRIM(RTRIM({expr}))"

    def coalesce_expr(self, expr: str, fallback: str) -> str:
        return f"ISNULL({expr}, {fallback})"

    def length_expr(self, expr: str) -> str:
        return f"LEN({expr})"


def get_dialect() -> Dialect:
    if (settings.DB_BACKEND or "postgres").lower() == "mssql":
        return MssqlDialect()
    return PostgresDialect(schema_style=getattr(settings, "DB_SCHEMA_STYLE", "snake"))
```

---

## 2. Database URL & Connect Timeout (`app/core/config.py` + `app/core/db.py`)

### URL Construction (`sqlalchemy.engine.URL.create`)
```python
from sqlalchemy.engine import URL

def build_database_url(current_settings: Settings, user: str, password: str) -> URL | str:
    if current_settings.DB_BACKEND.lower() == "postgres":
        return URL.create(
            drivername="postgresql+psycopg",
            username=user,
            password=password,
            host=current_settings.DB_HOST,
            port=current_settings.DB_PORT,
            database=current_settings.DB_NAME,
            query={"sslmode": current_settings.DB_SSLMODE},
        )
    # Existing mssql+pyodbc builder
    ...
```

### Connect-Time Timeout Hook (`app/core/db.py`)
```python
@event.listens_for(eng, "connect")
def _set_timeouts(dbapi_connection, _connection_record):
    timeout_ms = settings.QUERY_TIMEOUT_SEC * 1000
    cursor = dbapi_connection.cursor()
    try:
        if settings.DB_BACKEND.lower() == "postgres":
            cursor.execute(f"SET lock_timeout = '{timeout_ms}ms'")
            cursor.execute(f"SET statement_timeout = '{timeout_ms}ms'")
        else:
            cursor.execute(f"SET LOCK_TIMEOUT {timeout_ms}")
        if not getattr(dbapi_connection, "autocommit", False):
            dbapi_connection.commit()
    finally:
        cursor.close()
```
- Keep `get_db()` and `get_db_write()` **lazy** (no eager `db.connection()` checkout).
- Only pass `execution_options={"fast_executemany": True}` when `DB_BACKEND == "mssql"` (`psycopg` v3 pipelines batched `executemany` natively!).

---

## 3. DB-Agnostic Parameter Binding (`app/shared/params.py` & `app/core/pagination.py`)

**Key Upgrade:** Replace positional `?` (`exec_driver_sql`) with **named SQLAlchemy parameters (`:p0, :p1, ...`)** executed via `db.execute(text(sql), params_dict)`:

```python
def bind_named(
    sql: str,
    values: Mapping[str, Any],
    required_params: set[str] | None = None,
    prefix: str = "p",
) -> tuple[str, dict[str, Any]]:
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
            raise AppError(422, "validation_failed", f"Missing required parameter: {param_name}")
        else:
            params[key] = None
        return f":{key}"

    return PARAM_REGEX.sub(replacer, sql), params
```
- Same pattern for `build_keyset_predicate(sort, last_values, dialect)` using `:ks0, :ks1, ...` and `dialect.quote_ident(col)`.
- Result: `browser`, `grid`, `picker`, `form`, and `command` routers execute standard `db.execute(text(sql), params_dict)` across **both PostgreSQL and SQL Server** with zero driver-specific placeholder bugs!

---

## 4. PostgreSQL Catalog Introspection (`app/shared/catalog.py`)

Parse `schema.table` (handling optional quotes like `sales."Order.Header"` or `sales.order_header`, defaulting schema to `public`) and query `pg_catalog`:

```sql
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
```
Cached in the same `TTLCache("catalog", 600.0, maxsize=512)`!

---

## 5. PostgreSQL `SQLSTATE` Error Mapper (`app/core/errors.py`)

Add `_map_pg_error(exc)` inside `map_db_error(exc)` alongside the existing SQL Server mapper:

| PostgreSQL `SQLSTATE` | Mapped `AppError` | HTTP | Notes |
|---|---|---:|---|
| `40P01` | `Conflict("Please try again")` | 409 | Deadlock detected |
| `55P03` | `Conflict("The record is being edited by someone else")` | 409 | `lock_timeout` / `NOWAIT` |
| `23505` | `Conflict("Unique constraint violation")` | 409 | Unique index / PK violation |
| `23503`, `23514` | `Conflict("Foreign key or check constraint violation")` | 409 | FK / CHECK constraint |
| `23502` | `ValidationFailed("Required field missing", [{"field": col, "code": "required", ...}])` | 422 | Read `col = getattr(orig.diag, "column_name", None)`! |
| `22001` | `ValidationFailed("String or binary data would be truncated", [{"code": "too_long"}])` | 422 | `varchar(n)` overflow |
| `22P02`, `22003`, `22007`, `22008` | `ValidationFailed("Data conversion or overflow error", [{"code": "type_mismatch"}])` | 422 | Invalid syntax / numeric / date overflow |
| `P0001` | `RuleViolation(clean_pg_message(orig))` | 422 | `RAISE EXCEPTION` from PL/pgSQL proc/trigger! |
| `42703`, `42P01`, `42601` | `ConfigError("Database configuration error")` | 500 | Undefined column/table/syntax |
| `42501` | `InternalError("Database permission error")` | 500 | Insufficient privilege |
| `57014` | `QueryTimeout("Query timeout expired")` | 504 | `statement_timeout` |
| `08*` (`08000`, `08003`, `08006`, `28P01`) | `DbUnavailable("Database unavailable")` | 503 | Connection/auth failure (`Retry-After: 5`) |

---

## 6. Module-by-Module Conversion Checklist

| Module | Changes Needed for Multi-DB |
|---|---|
| `health` | Zero change (`SELECT 1` works everywhere; keep `503` on failure) |
| `auth` | Use `dialect.system_table("user_management")` & `dialect.now_expr()` (`NOW()` vs `GETDATE()`) |
| `menu` & `navigation` | Use `dialect.system_table("control_objects")` / `"form_headers"` |
| `meta` | Use `dialect.system_table(...)`, `dialect.trim_expr()`, `dialect.coalesce_expr()`, `dialect.length_expr()`, `dialect.top_zero_probe()` |
| `browser` | Use `bind_named()`, `dialect.wrap_limit()`, `dialect.ilike_predicate()`, `dialect.quote_ident()`; keep `DELETE /v1/browsers/{hdrId}/rows/{rowId}` delegating to shared `execute_delete_record()` |
| `form` | Use `dialect.insert_returning()`, `dialect.lock_for_update()`, `dialect.quote_ident()`, `bind_named()` for `comboquery` options; keep batched grid inserts (native in `psycopg` v3), `Idempotency-Key` replay, `F9`/`F10` |
| `grid` & `picker` | Use `bind_named()`, `dialect.quote_ident()`, dynamic `parentField`, `page`/`pageSize` clamping |
| `command` | Allow `select`, `call`, `exec` statements + optional `PY:<handler_key>` Python command registry |
| `flow` | On PostgreSQL: skip `sp_getapplock` + `Utility.ResetID` (use native `IDENTITY` + `INSERT INTO system.flow_history (...) VALUES (...) RETURNING flow_id`!), optionally acquire `SELECT pg_advisory_xact_lock(hashtext('flow_history'))` if needed; read back `flow_processed`/`update_success`/`update_log`/`doc_no` identically |
| `admin` | Keep `require_roles("Admin")`; replace `sys.objects` TVF linter with `pg_proc` check on PostgreSQL (warn on `provolatile = 'v'` volatile functions used in browsers or missing indexes); keep `/v1/admin/metrics` & `clear_all_caches()` |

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
        self._tables = (
            _LEGACY_QUOTED_PG_TABLES if schema_style.lower() == "legacy" else _SNAKE_SYSTEM_TABLES
        )

    def quote_ident(self, name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    def system_table(self, logical_name: str) -> str:
        return self._tables[logical_name]

    def wrap_limit(self, select_sql: str, limit: int) -> str:
        cleaned = select_sql.rstrip().rstrip(";").rstrip()
        return f"{cleaned} LIMIT {int(limit)}"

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
        stripped = select_sql.lstrip()
        if stripped[:6].upper() == "SELECT":
            rest = stripped[6:].lstrip()
            if rest[:8].upper() == "DISTINCT" and (len(rest) == 8 or rest[8].isspace()):
                return f"SELECT DISTINCT TOP ({int(limit)}) {rest[8:].lstrip()}"
            return f"SELECT TOP ({int(limit)}) {rest}"
        return f"SELECT TOP ({int(limit)}) * FROM ({stripped}) AS _lim"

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
        return (
            q.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
            .replace("[", "\\[")
        )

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

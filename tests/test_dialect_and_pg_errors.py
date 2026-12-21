from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.exc import DBAPIError

from app.core.cache import clear_all_caches
from app.core.config import settings
from app.core.db import get_db, get_db_write
from app.core.deps import get_current_user
from app.core.dialect import MssqlDialect, PostgresDialect, get_dialect
from app.core.errors import (
    AppError,
    ConfigError,
    Conflict,
    DbUnavailable,
    InternalError,
    QueryTimeout,
    RuleViolation,
    ValidationFailed,
    map_db_error,
)
from app.main import app
from app.modules.admin.router import lint_multi_statement_tvfs
from app.modules.auth.repository import AuthRepository
from app.modules.command.router import PYTHON_COMMAND_HANDLERS, register_command_handler
from app.modules.meta.repository import MetaRepository
from app.shared.catalog import clear_catalog_cache, get_table_catalog, parse_pg_table_name
from app.shared.params import bind_named, strip_trailing_order_by


class _DummyPgOrig(Exception):
    def __init__(self, sqlstate: str, message: str = "pg error", *, column_name: str | None = None, message_primary: str | None = None):
        super().__init__(message)
        self.sqlstate = sqlstate
        self.diag = SimpleNamespace(column_name=column_name, message_primary=message_primary)


class _DummyPgDBAPIError(DBAPIError):
    def __init__(self, sqlstate: str, message: str = "pg error", *, column_name: str | None = None, message_primary: str | None = None):
        orig = _DummyPgOrig(sqlstate, message, column_name=column_name, message_primary=message_primary)
        super().__init__("SELECT 1", {}, orig)


@pytest.fixture(autouse=True)
def _restore_settings():
    orig_backend = settings.DB_BACKEND
    orig_style = settings.DB_SCHEMA_STYLE
    orig_writes = settings.ENABLE_WRITES
    clear_all_caches()
    clear_catalog_cache()
    yield
    settings.DB_BACKEND = orig_backend
    settings.DB_SCHEMA_STYLE = orig_style
    settings.ENABLE_WRITES = orig_writes
    app.dependency_overrides.clear()
    PYTHON_COMMAND_HANDLERS.clear()
    clear_all_caches()
    clear_catalog_cache()


# --- 1. Dialect SQL Generation (Postgres & MSSQL) ---


def test_postgres_dialect_snake_and_legacy_sql():
    pg_snake = PostgresDialect("snake")
    pg_legacy = PostgresDialect("legacy")

    assert pg_snake.name == "postgres"
    assert pg_snake.quote_ident('doc"id') == '"doc""id"'
    assert pg_snake.system_table("form_headers") == "system.form_headers"
    assert pg_snake.system_table("flow_history") == "system.flow_history"
    assert pg_legacy.system_table("form_headers") == 'system."Form.Headers"'
    assert pg_legacy.system_table("flow_history") == 'system."Flow.History"'

    assert pg_snake.wrap_limit("SELECT * FROM t ORDER BY id", 51) == "SELECT * FROM t ORDER BY id LIMIT 51"
    assert pg_snake.top_zero_probe("SELECT a FROM t") == "SELECT * FROM (SELECT a FROM t) AS x LIMIT 0"
    assert (
        pg_snake.lock_for_update("sales.order_header", '"docflow_seq"', "doc_id")
        == 'SELECT "docflow_seq" FROM sales.order_header WHERE "doc_id" = :id FOR UPDATE'
    )
    assert (
        pg_snake.insert_returning("sales.order_header", ["doc_no", "cust_id"], "doc_id")
        == 'INSERT INTO sales.order_header ("doc_no", "cust_id") VALUES (:doc_no, :cust_id) RETURNING "doc_id"'
    )
    assert pg_snake.ilike_predicate("x", "cust_name", "q0") == "CAST(x.\"cust_name\" AS TEXT) ILIKE :q0 ESCAPE '\\'"
    assert pg_snake.escape_like("a%b_c\\d[e]") == "a\\%b\\_c\\\\d[e]"
    assert pg_snake.now_expr() == "NOW()"
    assert pg_snake.trim_expr("h.hdr_code") == "TRIM(h.hdr_code)"
    assert pg_snake.coalesce_expr("h.hdr_expr", "''") == "COALESCE(h.hdr_expr, '')"
    assert pg_snake.length_expr("h.hdr_code") == "LENGTH(h.hdr_code)"


def test_mssql_dialect_sql():
    ms = MssqlDialect()

    assert ms.name == "mssql"
    assert ms.quote_ident("doc]id") == "[doc]]id]"
    assert ms.system_table("form_headers") == "[System].[Form.Headers]"
    assert ms.system_table("flow_history") == "[System].[Flow.History]"

    assert ms.wrap_limit("SELECT * FROM t ORDER BY id", 51) == "SELECT TOP (51) * FROM t ORDER BY id"
    assert ms.wrap_limit("SELECT DISTINCT a FROM t", 10) == "SELECT DISTINCT TOP (10) a FROM t"
    assert ms.top_zero_probe("SELECT a FROM t") == "SELECT TOP 0 * FROM (SELECT a FROM t) AS x"
    assert (
        ms.lock_for_update("[Sales].[Order]", "[docflow_seq]", "doc_id")
        == "SELECT [docflow_seq] FROM [Sales].[Order] WITH (UPDLOCK, ROWLOCK) WHERE [doc_id] = :id"
    )
    assert (
        ms.insert_returning("[Sales].[Order]", ["doc_no", "cust_id"], "doc_id")
        == "INSERT INTO [Sales].[Order] ([doc_no], [cust_id]) OUTPUT INSERTED.[doc_id] VALUES (:doc_no, :cust_id)"
    )
    assert ms.ilike_predicate("x", "cust_name", "q0") == "x.[cust_name] LIKE :q0 ESCAPE '\\'"
    assert ms.escape_like("a%b_c\\d[e]") == "a\\%b\\_c\\\\d\\[e]"
    assert ms.now_expr() == "GETDATE()"
    assert ms.trim_expr("h.hdr_code") == "LTRIM(RTRIM(h.hdr_code))"
    assert ms.coalesce_expr("h.hdr_expr", "''") == "ISNULL(h.hdr_expr, '')"
    assert ms.length_expr("h.hdr_code") == "LEN(h.hdr_code)"


def test_get_dialect_switches_by_settings():
    settings.DB_BACKEND = "postgres"
    settings.DB_SCHEMA_STYLE = "snake"
    d_pg = get_dialect()
    assert isinstance(d_pg, PostgresDialect)
    assert d_pg.system_table("user_management") == "system.user_management"

    settings.DB_SCHEMA_STYLE = "legacy"
    d_pg_leg = get_dialect()
    assert isinstance(d_pg_leg, PostgresDialect)
    assert d_pg_leg.system_table("user_management") == 'system."User.Management"'

    settings.DB_BACKEND = "mssql"
    d_ms = get_dialect()
    assert isinstance(d_ms, MssqlDialect)
    assert d_ms.system_table("user_management") == "[System].[User.Management]"


# --- 2. Named Parameter Binding & Catalog Introspection ---


def test_bind_named_and_strip_order_by_limit():
    sql, params = bind_named(
        "SELECT * FROM sales.order_browser(::ADate::, ::BDate::, ::_CCID::, ::Missing::)",
        {"adate": "2026-01-01", "BDATE": "2026-12-31", "_ccid": 1},
    )
    assert sql == "SELECT * FROM sales.order_browser(:p0, :p1, :p2, :p3)"
    assert params == {"p0": "2026-01-01", "p1": "2026-12-31", "p2": 1, "p3": None}

    with pytest.raises(AppError) as exc:
        bind_named("SELECT * FROM t WHERE id = ::DocID::", {}, required_params={"DocID"})
    assert exc.value.status_code == 422

    # Preserves ORDER BY when LIMIT is present
    q_limit = "SELECT a FROM t ORDER BY a DESC LIMIT 10"
    assert strip_trailing_order_by(q_limit) == q_limit


def test_parse_pg_table_name_and_catalog_both_dialects():
    assert parse_pg_table_name("sales.order_header") == ("sales", "order_header")
    assert parse_pg_table_name('sales."Order.Header"') == ("sales", "Order.Header")
    assert parse_pg_table_name('"Sales"."Order.Header"') == ("Sales", "Order.Header")
    assert parse_pg_table_name("[Sales].[Order.Header]") == ("Sales", "Order.Header")
    assert parse_pg_table_name("order_header") == ("public", "order_header")

    mock_db = MagicMock()
    mock_db.execute.return_value = [
        ("doc_id", "integer", None, 0, 0, False, True, False, None),
        ("doc_no", "character varying(30)", 30, 0, 0, False, False, False, "''::character varying"),
    ]

    settings.DB_BACKEND = "postgres"
    cols_pg = get_table_catalog(mock_db, 'sales."Order.Header"')
    assert len(cols_pg) == 2
    assert cols_pg[0]["name"] == "doc_id"
    assert cols_pg[0]["is_identity"] is True
    pg_sql = str(mock_db.execute.call_args.args[0])
    pg_params = mock_db.execute.call_args.args[1]
    assert "pg_catalog.pg_attribute" in pg_sql
    assert pg_params == {"schema_name": "sales", "table_name": "Order.Header"}

    mock_db.reset_mock()
    settings.DB_BACKEND = "mssql"
    cols_ms = get_table_catalog(mock_db, "[Sales].[Order.Header]")
    assert len(cols_ms) == 2
    ms_sql = str(mock_db.execute.call_args.args[0])
    assert "sys.columns" in ms_sql


# --- 3. PostgreSQL SQLSTATE Error Mapping ---


@pytest.mark.parametrize(
    ("sqlstate", "expected_cls", "expected_status", "expected_code"),
    [
        ("40P01", Conflict, 409, "conflict"),
        ("55P03", Conflict, 409, "conflict"),
        ("23505", Conflict, 409, "conflict"),
        ("23503", Conflict, 409, "conflict"),
        ("23514", Conflict, 409, "conflict"),
        ("22001", ValidationFailed, 422, "validation_failed"),
        ("22P02", ValidationFailed, 422, "validation_failed"),
        ("22003", ValidationFailed, 422, "validation_failed"),
        ("22007", ValidationFailed, 422, "validation_failed"),
        ("22008", ValidationFailed, 422, "validation_failed"),
        ("42703", ConfigError, 500, "config_error"),
        ("42P01", ConfigError, 500, "config_error"),
        ("42601", ConfigError, 500, "config_error"),
        ("42501", InternalError, 500, "internal_error"),
        ("57014", QueryTimeout, 504, "query_timeout"),
        ("08000", DbUnavailable, 503, "db_unavailable"),
        ("08003", DbUnavailable, 503, "db_unavailable"),
        ("08006", DbUnavailable, 503, "db_unavailable"),
        ("28P01", DbUnavailable, 503, "db_unavailable"),
    ],
)
def test_map_pg_sqlstates(sqlstate, expected_cls, expected_status, expected_code):
    err = _DummyPgDBAPIError(sqlstate, f"Simulated PG error {sqlstate}")
    mapped = map_db_error(err)
    assert isinstance(mapped, expected_cls)
    assert mapped.status_code == expected_status
    assert mapped.code == expected_code


def test_map_pg_not_null_reads_diag_column_and_fallback():
    err_diag = _DummyPgDBAPIError("23502", 'null value in column "cust_id"', column_name="cust_id")
    mapped = map_db_error(err_diag)
    assert isinstance(mapped, ValidationFailed)
    assert mapped.details == [{"field": "cust_id", "code": "required", "problem": "Field is required"}]

    err_regex = _DummyPgDBAPIError("23502", 'null value in column "doc_date" violates not-null constraint')
    mapped2 = map_db_error(err_regex)
    assert isinstance(mapped2, ValidationFailed)
    assert mapped2.details[0]["field"] == "doc_date"


def test_map_pg_raise_exception_p0001():
    err_primary = _DummyPgDBAPIError(
        "P0001",
        "ERROR: Cannot recalculate a posted order\nCONTEXT: PL/pgSQL function sales.cmd_recalculate_so",
        message_primary="Cannot recalculate a posted order",
    )
    mapped = map_db_error(err_primary)
    assert isinstance(mapped, RuleViolation)
    assert mapped.status_code == 422
    assert mapped.message == "Cannot recalculate a posted order"

    err_raw = _DummyPgDBAPIError(
        "P0001",
        "ERROR: Sales Order not found\nCONTEXT: PL/pgSQL function sales.cmd_recalculate_so",
    )
    mapped_raw = map_db_error(err_raw)
    assert isinstance(mapped_raw, RuleViolation)
    assert mapped_raw.message == "Sales Order not found"


# --- 4. Module Multi-DB SQL Generation ---


def test_auth_and_meta_sql_for_both_dialects():
    mock_db = MagicMock()
    mock_db.execute.return_value.mappings.return_value.all.return_value = []
    mock_db.execute.return_value.mappings.return_value.first.return_value = None

    settings.DB_BACKEND = "postgres"
    AuthRepository().update_last_login(mock_db, 1)
    pg_auth_sql = str(mock_db.execute.call_args.args[0])
    assert "system.user_management" in pg_auth_sql
    assert "NOW()" in pg_auth_sql

    MetaRepository().list_screens(mock_db)
    pg_meta_sql = str(mock_db.execute.call_args.args[0])
    assert "system.form_headers" in pg_meta_sql
    assert "COALESCE" in pg_meta_sql
    assert "LENGTH(TRIM(" in pg_meta_sql

    settings.DB_BACKEND = "mssql"
    AuthRepository().update_last_login(mock_db, 1)
    ms_auth_sql = str(mock_db.execute.call_args.args[0])
    assert "[System].[User.Management]" in ms_auth_sql
    assert "GETDATE()" in ms_auth_sql

    MetaRepository().list_screens(mock_db)
    ms_meta_sql = str(mock_db.execute.call_args.args[0])
    assert "[System].[Form.Headers]" in ms_meta_sql
    assert "ISNULL" in ms_meta_sql
    assert "LEN(LTRIM(RTRIM(" in ms_meta_sql


def test_browser_rows_named_params_for_postgres_and_mssql(client):
    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "login": "u1", "roles": ["General"], "ccId": 7}
    mock_db = MagicMock()
    mock_db.execute.return_value.mappings.return_value.all.return_value = [
        {"doc_id": 10, "doc_no": "SO-001", "doc_date": "2026-12-01"}
    ]
    mock_db.execute.return_value.scalar.return_value = 1
    app.dependency_overrides[get_db] = lambda: mock_db

    header = {
        "hdr_id": 128,
        "hdr_type": "BROWSER",
        "hdr_level": "All",
        "hdr_expr": "SELECT * FROM sales.order_browser(::ADate::, ::_CCID::) ORDER BY doc_date DESC",
    }
    bmeta = {
        "schemaVersion": "v1",
        "rowKey": "doc_id",
        "dateColumn": "doc_date",
        "columns": [
            {"name": "doc_id", "type": "integer", "hidden": True},
            {"name": "doc_no", "type": "text", "hidden": False},
            {"name": "doc_date", "type": "date", "hidden": False},
        ],
        "filters": [],
    }

    with (
        patch("app.modules.browser.router.meta_service.get_screen", return_value=header),
        patch("app.modules.browser.router.meta_service.get_browser_meta", return_value=bmeta),
    ):
        settings.DB_BACKEND = "postgres"
        resp_pg = client.get("/v1/browsers/128/rows?ADate=2026-01-01&q=SO&pageSize=10&includeTotal=true")
        assert resp_pg.status_code == 200
        assert resp_pg.json()["total"] == 1
        rows_sql_pg = str(mock_db.execute.call_args_list[0].args[0])
        rows_params_pg = mock_db.execute.call_args_list[0].args[1]
        assert "LIMIT 11" in rows_sql_pg
        assert 'CAST(x."doc_no" AS TEXT) ILIKE :q0' in rows_sql_pg
        assert rows_params_pg == {"p0": "2026-01-01", "p1": 7, "q0": "%SO%"}

        mock_db.reset_mock()
        settings.DB_BACKEND = "mssql"
        resp_ms = client.get("/v1/browsers/128/rows?ADate=2026-01-01&q=SO&pageSize=10")
        assert resp_ms.status_code == 200
        rows_sql_ms = str(mock_db.execute.call_args_list[0].args[0])
        assert "SELECT TOP (11)" in rows_sql_ms
        assert "x.[doc_no] LIKE :q0" in rows_sql_ms


def test_command_supports_pg_select_call_and_python_handler(client):
    settings.ENABLE_WRITES = True
    app.dependency_overrides[get_current_user] = lambda: {"id": 5, "login": "adm", "roles": ["Admin"], "ccId": 1}
    mock_db = MagicMock()
    app.dependency_overrides[get_db_write] = lambda: mock_db

    # 1. PostgreSQL CALL / SELECT function returning whitelisted action
    cmd_row = MagicMock()
    cmd_row.mappings.return_value.first.return_value = {
        "cmd_id": 20,
        "hdr_id": 129,
        "cmd_privilege": "Admin",
        "cmd_controlexpr": "SELECT action FROM sales.cmd_recalculate_so(::DocID::, ::_USERID::)",
        "cmd_message": "Recalculated",
    }
    fn_res = MagicMock()
    fn_res.returns_rows = True
    fn_res.__iter__.return_value = iter([("REFRESHFORM();",)])
    mock_db.execute.side_effect = [cmd_row, fn_res]

    with patch("app.modules.command.router.meta_service.get_screen", return_value={"hdr_id": 129, "hdr_level": "Admin"}):
        resp = client.post("/v1/screens/129/commands/20/run", json={"values": {"DocID": 99}})
        assert resp.status_code == 200
        assert resp.json()["actions"] == [{"type": "refresh"}]
        assert mock_db.execute.call_args_list[1].args[1] == {"p0": 99, "p1": 5}

    # 2. Registered PY: handler
    register_command_handler("sales.custom", lambda db, params, user: [{"type": "alert", "message": f"doc={params['DocID']}"}])
    mock_db.reset_mock()
    cmd_py_row = MagicMock()
    cmd_py_row.mappings.return_value.first.return_value = {
        "cmd_id": 21,
        "hdr_id": 129,
        "cmd_privilege": "Admin",
        "cmd_controlexpr": "PY:sales.custom",
        "cmd_message": "OK",
    }
    mock_db.execute.side_effect = [cmd_py_row]

    with patch("app.modules.command.router.meta_service.get_screen", return_value={"hdr_id": 129, "hdr_level": "Admin"}):
        resp_py = client.post("/v1/screens/129/commands/21/run", json={"values": {"DocID": 77}})
        assert resp_py.status_code == 200
        assert resp_py.json()["actions"] == [{"type": "alert", "message": "doc=77"}]
        mock_db.commit.assert_called_once()


def test_admin_tvf_lint_for_postgres_and_mssql():
    mock_db = MagicMock()
    hdrs_res = MagicMock()
    hdrs_res.mappings.return_value.all.return_value = [
        {"hdr_id": 128, "hdr_code": "Browser.SO", "hdr_expr": "SELECT * FROM sales.order_browser(::ADate::)"}
    ]
    vol_res = MagicMock()
    vol_res.scalar.return_value = "v"
    mock_db.execute.side_effect = [hdrs_res, vol_res]

    settings.DB_BACKEND = "postgres"
    pg_reports = lint_multi_statement_tvfs(mock_db)
    assert len(pg_reports) == 1
    assert "Volatile function" in pg_reports[0]["message"]
    assert "pg_catalog.pg_proc" in str(mock_db.execute.call_args_list[1].args[0])

    mock_db.reset_mock()
    tf_res = MagicMock()
    tf_res.scalar.return_value = "TF"
    mock_db.execute.side_effect = [hdrs_res, tf_res]

    settings.DB_BACKEND = "mssql"
    ms_reports = lint_multi_statement_tvfs(mock_db)
    assert len(ms_reports) == 1
    assert "Multi-statement TVF" in ms_reports[0]["message"]
    assert "sys.objects" in str(mock_db.execute.call_args_list[1].args[0])

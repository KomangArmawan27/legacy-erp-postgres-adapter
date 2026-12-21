"""Unit tests for scripts/migrate_data.py (historical SQL Server -> PostgreSQL ETL)."""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


def _load_migrate_module():
    spec = importlib.util.spec_from_file_location("migrate_data", ROOT_DIR / "scripts" / "migrate_data.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["migrate_data"] = mod
    spec.loader.exec_module(mod)
    return mod


_MOD = _load_migrate_module()
PgColumnInfo = _MOD.PgColumnInfo
TableMapping = _MOD.TableMapping
build_pg_insert_sql = _MOD.build_pg_insert_sql
coerce_value = _MOD.coerce_value
load_inventory_mappings = _MOD.load_inventory_mappings
select_copy_columns = _MOD.select_copy_columns
to_snake_ident = _MOD.to_snake_ident


def test_to_snake_ident_and_reserved_table_quoting():
    assert to_snake_ident("Order.Header") == "order_header"
    assert to_snake_ident("FA.Depr.Detail") == "fa_depr_detail"
    assert to_snake_ident("Group") == "group"

    m = TableMapping("Accounting", "Group", "accounting", "group")
    assert m.pg_fqn == "accounting.group"
    assert m.pg_quoted_fqn == 'accounting."group"'
    assert m.mssql_quoted_fqn == "[Accounting].[Group]"


def test_select_copy_columns_skips_generated_and_unknown():
    pg_cols = {
        "doc_id": PgColumnInfo("doc_id", "integer", False, True, "BY DEFAULT"),
        "doc_no": PgColumnInfo("doc_no", "character varying", False, False, None),
        "doc_desc": PgColumnInfo("doc_desc", "character varying", True, False, None),
        "item_enabled": PgColumnInfo("item_enabled", "boolean", False, False, None),
    }
    matched = select_copy_columns(["doc_id", "doc_no", "doc_desc", "item_enabled", "legacy_only"], pg_cols)
    assert [pg.name for _, pg in matched] == ["doc_id", "doc_no", "item_enabled"]


def test_coerce_value_handles_bool_nul_and_primitives():
    c_bool = PgColumnInfo("item_enabled", "boolean", False, False, None)
    assert coerce_value(1, c_bool) is True
    assert coerce_value(0, c_bool) is False
    assert coerce_value("true", c_bool) is True
    assert coerce_value(None, c_bool) is None

    c_txt = PgColumnInfo("doc_remark", "text", False, False, None)
    assert coerce_value("hello\x00world", c_txt) == "helloworld"
    assert coerce_value(b"abc\x00", c_txt) == "abc"

    c_num = PgColumnInfo("doc_total", "numeric", False, False, None)
    assert coerce_value(Decimal("12500.5000"), c_num) == Decimal("12500.5000")

    c_dt = PgColumnInfo("doc_date", "date", False, False, None)
    assert coerce_value(date(2026, 12, 18), c_dt) == date(2026, 12, 18)


def test_build_pg_insert_sql_overriding_system_value():
    m = TableMapping("System", "Group", "system", "group")
    cols_always = [
        PgColumnInfo("group_id", "integer", False, True, "ALWAYS"),
        PgColumnInfo("group_name", "character varying", False, False, None),
    ]
    sql_always = build_pg_insert_sql(m, cols_always).as_string(None)
    assert 'INSERT INTO "system"."group" ("group_id", "group_name") OVERRIDING SYSTEM VALUE VALUES (%s, %s)' == sql_always

    cols_by_def = [
        PgColumnInfo("group_id", "integer", False, True, "BY DEFAULT"),
        PgColumnInfo("group_name", "character varying", False, False, None),
    ]
    sql_def = build_pg_insert_sql(m, cols_by_def).as_string(None)
    assert "OVERRIDING SYSTEM VALUE" not in sql_def


def test_load_inventory_mappings_excludes_system_metadata_by_default():
    inv_path = Path(__file__).resolve().parent.parent / "migration" / "inventory.json"
    if not inv_path.exists():
        return
    all_mappings = load_inventory_mappings(inv_path)
    fqns = {m.pg_fqn for m in all_mappings}
    assert "sales.order_header" in fqns
    assert "accounting.journal_header" in fqns
    assert "system.form_headers" not in fqns
    assert "system.user_management" not in fqns

    inv_only = load_inventory_mappings(inv_path, include_schemas={"inventory"})
    assert len(inv_only) == 25
    assert all(m.pg_schema == "inventory" for m in inv_only)

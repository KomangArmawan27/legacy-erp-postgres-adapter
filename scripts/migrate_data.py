#!/usr/bin/env python3
"""Historical Data ETL: SQL Server -> PostgreSQL 16 bulk data migrator.

Features:
- Reads source SQL Server config from a gitignored env file (e.g. .env.mssql)
  via app.core.config.Settings — never exposes passwords in shell arguments.
- Automatically maps SQL Server [Schema].[Table.Name] -> PostgreSQL schema.table_name
  (quoting reserved PostgreSQL table names like system."group" and accounting."group").
- Automatically introspects PostgreSQL target columns via information_schema.columns
  and SKIPS GENERATED ALWAYS AS (...) STORED columns (recomputed natively by Postgres).
- Coerces SQL Server values cleanly for PostgreSQL (BIT/int -> boolean, strips NUL bytes
  in text/varchar fields, preserves Decimal/date/datetime/bytes).
- Uses session_replication_role = 'replica' during bulk load (if permitted) so FKs and
  triggers do not fail on out-of-order parent/child tables, then restores 'origin'.
- Automatically re-syncs every IDENTITY / serial sequence with setval(..., MAX(pk)).
- Optionally migrates System.[User.Management] rows while preserving existing hashes
  for transparent Argon2id upgrade on first login.
- Prints a complete MSSQL vs PostgreSQL row-count reconciliation report.

Usage:
    # Preview tables & column mappings without writing
    python scripts/migrate_data.py --mssql-env .env.mssql --pg-dsn postgresql://erp_admin:...@127.0.0.1:5432/graylite_erp --dry-run

    # Migrate specific schemas (e.g. Inventory + Purchase)
    python scripts/migrate_data.py --mssql-env .env.mssql --pg-dsn postgresql://... --schemas inventory,purchase --truncate

    # Reconcile row counts only
    python scripts/migrate_data.py --mssql-env .env.mssql --pg-dsn postgresql://... --reconcile-only
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql as psql

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

_PG_RESERVED_TABLES = {"group", "order", "user"}
_PG_TABLE_OVERRIDES = {("rpt", "mutasi_"): "mutasi_"}
_PG_BOOL_TYPES = {"boolean"}
_PG_TEXT_TYPES = {"character varying", "character", "text", "varchar", "char"}

# System metadata tables are owned by scripts/load_system_metadata.py, NOT raw data ETL.
_SYSTEM_METADATA_TABLES = {
    "system.user_level",
    "system.user_management",
    "system.control_objects",
    "system.form_headers",
    "system.form_browsers",
    "system.form_details",
    "system.form_grids",
    "system.form_variables",
    "system.form_commands",
    "system.flow_document",
    "system.flow_state",
    "system.flow_logic",
    "system.doc_counters",
    "system.api_idempotency",
}


@dataclass(frozen=True)
class PgColumnInfo:
    name: str
    data_type: str
    is_generated: bool
    is_identity: bool
    identity_generation: str | None  # 'ALWAYS' | 'BY DEFAULT' | None


@dataclass(frozen=True)
class TableMapping:
    mssql_schema: str
    mssql_table: str
    pg_schema: str
    pg_table: str

    @property
    def pg_fqn(self) -> str:
        return f"{self.pg_schema}.{self.pg_table}"

    @property
    def pg_quoted_fqn(self) -> str:
        tbl = f'"{self.pg_table}"' if self.pg_table in _PG_RESERVED_TABLES else self.pg_table
        return f"{self.pg_schema}.{tbl}"

    @property
    def mssql_quoted_fqn(self) -> str:
        return f"[{self.mssql_schema}].[{self.mssql_table}]"


def to_snake_ident(raw: str) -> str:
    cleaned = re.sub(r"[.\s\-]+", "_", raw.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned.lower()


def load_inventory_mappings(
    inventory_path: Path,
    include_schemas: set[str] | None = None,
    include_tables: set[str] | None = None,
    include_system_metadata: bool = False,
) -> list[TableMapping]:
    """Build MSSQL -> PostgreSQL table mappings from migration/inventory.json."""
    inv = json.loads(inventory_path.read_text(encoding="utf-8"))
    tables_dict: dict[str, Any] = inv.get("tables") or {}
    mappings: list[TableMapping] = []

    for full_name, info in sorted(tables_dict.items()):
        if isinstance(info, dict) and info.get("schema") and info.get("table"):
            ms_schema = str(info["schema"])
            ms_table = str(info["table"])
        elif "." in full_name:
            ms_schema, ms_table = full_name.split(".", 1)
        else:
            continue

        pg_schema = ms_schema.lower()
        pg_table = _PG_TABLE_OVERRIDES.get((pg_schema, ms_table.lower())) or to_snake_ident(ms_table)
        fqn = f"{pg_schema}.{pg_table}"

        if not include_system_metadata and fqn in _SYSTEM_METADATA_TABLES:
            continue
        if include_schemas and pg_schema not in include_schemas:
            continue
        if include_tables and fqn not in include_tables and pg_table not in include_tables:
            continue

        mappings.append(
            TableMapping(
                mssql_schema=ms_schema,
                mssql_table=ms_table,
                pg_schema=pg_schema,
                pg_table=pg_table,
            )
        )
    return mappings


def coerce_value(val: Any, col: PgColumnInfo) -> Any:
    """Coerce a SQL Server value into a PostgreSQL-safe Python value."""
    if val is None:
        return None
    dt = col.data_type.lower()
    if dt in _PG_BOOL_TYPES:
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return bool(val)
        s = str(val).strip().lower()
        return s in ("1", "true", "t", "yes", "y")
    if dt in _PG_TEXT_TYPES:
        if isinstance(val, bytes):
            val = val.decode("utf-8", errors="replace")
        elif not isinstance(val, str):
            val = str(val)
        # PostgreSQL TEXT/VARCHAR rejects embedded NUL (0x00) bytes
        if "\x00" in val:
            val = val.replace("\x00", "")
        return val
    return val


def select_copy_columns(
    mssql_cols: list[str],
    pg_cols: dict[str, PgColumnInfo],
) -> list[tuple[str, PgColumnInfo]]:
    """Match source MSSQL columns to writable (non-generated) PostgreSQL columns."""
    matched: list[tuple[str, PgColumnInfo]] = []
    for ms_col in mssql_cols:
        pg_key = ms_col.lower()
        pg_info = pg_cols.get(pg_key)
        if pg_info is None:
            continue
        if pg_info.is_generated:
            continue
        matched.append((ms_col, pg_info))
    return matched


def build_pg_insert_sql(mapping: TableMapping, cols: list[PgColumnInfo]) -> psql.Composed:
    """Build parameterized PostgreSQL INSERT statement (with OVERRIDING SYSTEM VALUE if needed)."""
    has_always_identity = any(c.is_identity and c.identity_generation == "ALWAYS" for c in cols)
    col_idents = psql.SQL(", ").join(psql.Identifier(c.name) for c in cols)
    placeholders = psql.SQL(", ").join(psql.Placeholder() for _ in cols)
    override = psql.SQL(" OVERRIDING SYSTEM VALUE") if has_always_identity else psql.SQL("")
    return psql.SQL("INSERT INTO {}.{} ({}){} VALUES ({})").format(
        psql.Identifier(mapping.pg_schema),
        psql.Identifier(mapping.pg_table),
        col_idents,
        override,
        placeholders,
    )


def fetch_pg_table_columns(pg_conn: psycopg.Connection, pg_schema: str, pg_table: str) -> dict[str, PgColumnInfo]:
    """Inspect target PostgreSQL base table columns via information_schema.columns."""
    rows = pg_conn.execute(
        """
        SELECT c.column_name, c.data_type, c.is_generated, c.is_identity, c.identity_generation
        FROM information_schema.columns c
        INNER JOIN information_schema.tables t
          ON t.table_schema = c.table_schema AND t.table_name = c.table_name
        WHERE c.table_schema = %s AND c.table_name = %s AND t.table_type = 'BASE TABLE'
        ORDER BY c.ordinal_position
        """,
        (pg_schema, pg_table),
    ).fetchall()
    return {
        r[0].lower(): PgColumnInfo(
            name=r[0],
            data_type=r[1],
            is_generated=(str(r[2]).upper() == "ALWAYS"),
            is_identity=(str(r[3]).upper() == "YES"),
            identity_generation=r[4],
        )
        for r in rows
    }


def sync_table_sequences(pg_conn: psycopg.Connection, pg_schema: str, pg_table: str, pg_cols: dict[str, PgColumnInfo]) -> list[str]:
    """Re-sync all serial/IDENTITY sequences on the target table to MAX(col)."""
    synced: list[str] = []
    qualified = f'{pg_schema}."{pg_table}"' if pg_table in _PG_RESERVED_TABLES else f"{pg_schema}.{pg_table}"
    for col in pg_cols.values():
        seq_name = pg_conn.execute("SELECT pg_get_serial_sequence(%s, %s)", (qualified, col.name)).fetchone()[0]
        if not seq_name:
            continue
        max_val = pg_conn.execute(
            psql.SQL("SELECT COALESCE(MAX({}), 0) FROM {}.{}").format(
                psql.Identifier(col.name),
                psql.Identifier(pg_schema),
                psql.Identifier(pg_table),
            )
        ).fetchone()[0]
        if max_val and max_val > 0:
            pg_conn.execute("SELECT setval(%s, %s, TRUE)", (seq_name, int(max_val)))
        else:
            pg_conn.execute("SELECT setval(%s, 1, FALSE)", (seq_name,))
        synced.append(f"{col.name}={max_val}")
    return synced


def build_mssql_engine(mssql_env_file: str):
    """Build a read-only SQLAlchemy engine for SQL Server from an env file."""
    from sqlalchemy import create_engine

    from app.core.config import Settings, build_database_url

    ms_settings = Settings(_env_file=mssql_env_file)
    if (ms_settings.DB_BACKEND or "").lower() != "mssql":
        raise ValueError(f"{mssql_env_file} must set DB_BACKEND=mssql (got {ms_settings.DB_BACKEND!r})")
    url = build_database_url(ms_settings, user=ms_settings.DB_USER, password=ms_settings.DB_PASSWORD)
    return create_engine(url, pool_pre_ping=True)


def migrate_table(
    ms_conn,
    pg_conn: psycopg.Connection,
    mapping: TableMapping,
    *,
    batch_size: int = 1000,
    truncate: bool = False,
    dry_run: bool = False,
) -> tuple[int, int, str]:
    """Copy a single table from MSSQL -> PostgreSQL. Returns (ms_count, pg_count, status)."""
    from sqlalchemy import text

    pg_cols = fetch_pg_table_columns(pg_conn, mapping.pg_schema, mapping.pg_table)
    if not pg_cols:
        return (0, 0, "SKIP (missing in PG)")

    ms_col_rows = ms_conn.execute(
        text(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = :s AND TABLE_NAME = :t ORDER BY ORDINAL_POSITION"
        ),
        {"s": mapping.mssql_schema, "t": mapping.mssql_table},
    ).fetchall()
    if not ms_col_rows:
        return (0, 0, "SKIP (missing in MSSQL)")

    ms_col_names = [r[0] for r in ms_col_rows]
    copy_pairs = select_copy_columns(ms_col_names, pg_cols)
    if not copy_pairs:
        return (0, 0, "SKIP (no matching cols)")

    ms_count = int(
        ms_conn.execute(text(f"SELECT COUNT(*) FROM {mapping.mssql_quoted_fqn}")).scalar() or 0
    )
    if dry_run:
        pg_count = int(
            pg_conn.execute(
                psql.SQL("SELECT COUNT(*) FROM {}.{}").format(
                    psql.Identifier(mapping.pg_schema), psql.Identifier(mapping.pg_table)
                )
            ).fetchone()[0]
        )
        return (ms_count, pg_count, f"DRY-RUN ({len(copy_pairs)} cols)")

    if truncate:
        pg_conn.execute(
            psql.SQL("TRUNCATE TABLE {}.{} RESTART IDENTITY CASCADE").format(
                psql.Identifier(mapping.pg_schema), psql.Identifier(mapping.pg_table)
            )
        )

    select_cols = ", ".join(f"[{ms_col}]" for ms_col, _ in copy_pairs)
    target_pg_cols = [pg_col for _, pg_col in copy_pairs]
    insert_stmt = build_pg_insert_sql(mapping, target_pg_cols)

    result = ms_conn.execute(text(f"SELECT {select_cols} FROM {mapping.mssql_quoted_fqn}"))
    with pg_conn.cursor() as cur:
        while True:
            chunk = result.fetchmany(batch_size)
            if not chunk:
                break
            coerced_rows = [
                tuple(coerce_value(val, pg_col) for val, pg_col in zip(row, target_pg_cols))
                for row in chunk
            ]
            cur.executemany(insert_stmt, coerced_rows)

    sync_table_sequences(pg_conn, mapping.pg_schema, mapping.pg_table, pg_cols)
    pg_count = int(
        pg_conn.execute(
            psql.SQL("SELECT COUNT(*) FROM {}.{}").format(
                psql.Identifier(mapping.pg_schema), psql.Identifier(mapping.pg_table)
            )
        ).fetchone()[0]
    )
    status = "OK" if pg_count == ms_count else f"COUNT MISMATCH (ms={ms_count}, pg={pg_count})"
    return (ms_count, pg_count, status)


def reconcile_table(ms_conn, pg_conn: psycopg.Connection, mapping: TableMapping) -> tuple[int, int, str]:
    from sqlalchemy import text

    pg_cols = fetch_pg_table_columns(pg_conn, mapping.pg_schema, mapping.pg_table)
    if not pg_cols:
        return (0, 0, "MISSING_PG")
    ms_count = int(ms_conn.execute(text(f"SELECT COUNT(*) FROM {mapping.mssql_quoted_fqn}")).scalar() or 0)
    pg_count = int(
        pg_conn.execute(
            psql.SQL("SELECT COUNT(*) FROM {}.{}").format(
                psql.Identifier(mapping.pg_schema), psql.Identifier(mapping.pg_table)
            )
        ).fetchone()[0]
    )
    return (ms_count, pg_count, "MATCH" if ms_count == pg_count else "DIFF")


def migrate_users(ms_conn, pg_conn: psycopg.Connection, *, dry_run: bool = False) -> int:
    """Copy active users from [System].[User.Management] preserving legacy password hashes."""
    from sqlalchemy import text

    ms_cols = {
        r[0].lower()
        for r in ms_conn.execute(
            text(
                "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_SCHEMA = 'System' AND TABLE_NAME = 'User.Management'"
            )
        ).fetchall()
    }
    desired = ["user_login", "user_name", "user_password", "user_level", "cc_id", "div_id", "ware_id", "user_email"]
    select_exprs = [c if c in ms_cols else f"NULL AS {c}" for c in desired]
    rows = ms_conn.execute(
        text(
            f"SELECT {', '.join(select_exprs)} "
            "FROM [System].[User.Management] WHERE COALESCE(LTRIM(RTRIM(user_login)), '') <> ''"
        )
    ).fetchall()
    if dry_run:
        return len(rows)

    migrated = 0
    for login, name, pw, level, cc_id, div_id, ware_id, email in rows:
        if isinstance(pw, (bytes, bytearray, memoryview)):
            pw_str = bytes(pw).hex()
        else:
            pw_str = str(pw or "")
        pg_conn.execute(
            """
            INSERT INTO system.user_management
                (user_login, user_name, user_password, user_level, cc_id, div_id, ware_id, user_email, is_active)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, TRUE)
            ON CONFLICT (user_login) DO UPDATE
               SET user_name     = EXCLUDED.user_name,
                   user_password = EXCLUDED.user_password,
                   user_level    = EXCLUDED.user_level,
                   cc_id         = EXCLUDED.cc_id,
                   div_id        = EXCLUDED.div_id,
                   ware_id       = EXCLUDED.ware_id,
                   user_email    = EXCLUDED.user_email
            """,
            (
                str(login).strip(),
                str(name or "").strip(),
                pw_str,
                str(level or ""),
                cc_id,
                div_id,
                ware_id,
                str(email or ""),
            ),
        )
        migrated += 1
    return migrated


def main() -> int:
    parser = argparse.ArgumentParser(description="Bulk-migrate historical ERP data from SQL Server to PostgreSQL 16.")
    parser.add_argument("--mssql-env", default=".env.mssql", help="Path to gitignored SQL Server .env file")
    parser.add_argument("--pg-dsn", default=os.environ.get("DATABASE_URL"), help="PostgreSQL admin DSN")
    parser.add_argument(
        "--inventory",
        default=str(ROOT_DIR / "migration" / "inventory.json"),
        help="Path to migration/inventory.json",
    )
    parser.add_argument("--schemas", default="", help="Comma-separated schemas to migrate (empty = all)")
    parser.add_argument("--tables", default="", help="Comma-separated schema.table filters")
    parser.add_argument("--batch-size", type=int, default=1000, help="Insert batch size (default 1000)")
    parser.add_argument("--truncate", action="store_true", help="TRUNCATE target PG tables before loading")
    parser.add_argument("--include-users", action="store_true", help="Also migrate System.[User.Management]")
    parser.add_argument("--dry-run", action="store_true", help="Inspect mappings and counts without writing")
    parser.add_argument("--reconcile-only", action="store_true", help="Compare MSSQL vs PG row counts only")
    args = parser.parse_args()

    if not args.pg_dsn:
        print("ERROR: --pg-dsn or DATABASE_URL is required.", file=sys.stderr)
        return 2

    include_schemas = {s.strip().lower() for s in args.schemas.split(",") if s.strip()} or None
    include_tables = {t.strip().lower() for t in args.tables.split(",") if t.strip()} or None

    mappings = load_inventory_mappings(
        Path(args.inventory),
        include_schemas=include_schemas,
        include_tables=include_tables,
    )
    print(f"Discovered {len(mappings)} tables to process.")

    ms_engine = build_mssql_engine(args.mssql_env)
    mismatches = 0

    with ms_engine.connect() as ms_conn, psycopg.connect(args.pg_dsn) as pg_conn:
        replica_enabled = False
        if not args.dry_run and not args.reconcile_only:
            try:
                pg_conn.execute("SET session_replication_role = 'replica'")
                replica_enabled = True
            except psycopg.Error as exc:
                pg_conn.rollback()
                print(f"WARN: Could not set session_replication_role=replica (continuing normally): {exc}")

        try:
            if args.truncate and not args.dry_run and not args.reconcile_only:
                for m in mappings:
                    if fetch_pg_table_columns(pg_conn, m.pg_schema, m.pg_table):
                        pg_conn.execute(
                            psql.SQL("TRUNCATE TABLE {}.{} RESTART IDENTITY CASCADE").format(
                                psql.Identifier(m.pg_schema), psql.Identifier(m.pg_table)
                            )
                        )
                pg_conn.commit()

            for m in mappings:
                if args.reconcile_only:
                    ms_c, pg_c, status = reconcile_table(ms_conn, pg_conn, m)
                else:
                    ms_c, pg_c, status = migrate_table(
                        ms_conn,
                        pg_conn,
                        m,
                        batch_size=args.batch_size,
                        truncate=False,
                        dry_run=args.dry_run,
                    )
                    if not args.dry_run:
                        pg_conn.commit()
                if status not in ("OK", "MATCH") and not status.startswith(("DRY-RUN", "SKIP")):
                    mismatches += 1
                print(f"  {m.pg_fqn:42s} | MSSQL={ms_c:8d} | PG={pg_c:8d} | {status}")

            if args.include_users and not args.reconcile_only:
                u_cnt = migrate_users(ms_conn, pg_conn, dry_run=args.dry_run)
                if not args.dry_run:
                    pg_conn.commit()
                print(f"  system.user_management                     | migrated={u_cnt}")
        finally:
            if replica_enabled:
                pg_conn.rollback()
                pg_conn.execute("SET session_replication_role = 'origin'")
                pg_conn.commit()

    print(f"\nDone. Tables={len(mappings)}, Mismatches={mismatches}")
    return 1 if mismatches else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""
Verify database connectivity, dialect configuration, and metadata schema accessibility.

Usage:
    python scripts/check_db.py
    ENV_FILE=.env.mssql python scripts/check_db.py
    python scripts/check_db.py --env-file .env.mssql --check-write
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, text

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def main() -> int:
    parser = argparse.ArgumentParser(description="Check database connectivity for Graylite ERP API.")
    parser.add_argument("--env-file", type=str, default=None, help="Override .env file path (e.g. .env.mssql)")
    parser.add_argument("--check-write", action="store_true", help="Also verify write engine SELECT 1 (read-only probe)")
    args = parser.parse_args()

    if args.env_file:
        os.environ["ENV_FILE"] = args.env_file

    from app.core.config import Settings, build_database_url
    from app.core.dialect import MssqlDialect, PostgresDialect

    cfg = Settings(_env_file=args.env_file) if args.env_file else Settings()
    backend = (cfg.DB_BACKEND or "postgres").lower()
    dialect = MssqlDialect() if backend == "mssql" else PostgresDialect(schema_style=cfg.DB_SCHEMA_STYLE)

    print(
        f"Checking DB: backend={backend} style={cfg.DB_SCHEMA_STYLE} "
        f"host={cfg.DB_HOST or '<empty>'} port={cfg.DB_PORT} db={cfg.DB_NAME or '<empty>'} "
        f"read_user={cfg.DB_USER or '<empty>'}"
    )

    read_url = build_database_url(cfg, cfg.DB_USER, cfg.DB_PASSWORD)
    read_engine = create_engine(read_url, pool_pre_ping=True)
    try:
        with read_engine.connect() as conn:
            conn.execute(text("SELECT 1")).scalar()
            hdr_table = dialect.system_table("form_headers")
            hdr_count = conn.execute(text(f"SELECT COUNT(*) FROM {hdr_table}")).scalar()
        print(f"READ  OK: SELECT 1 passed; {hdr_table} rows={hdr_count}")
    except Exception as exc:  # noqa: BLE001
        print(f"READ  FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        read_engine.dispose()

    if args.check_write:
        write_user = cfg.DB_WRITE_USER or cfg.DB_USER
        write_pass = cfg.DB_WRITE_PASSWORD or cfg.DB_PASSWORD
        write_url = build_database_url(cfg, write_user, write_pass)
        write_engine = create_engine(write_url, pool_pre_ping=True)
        try:
            with write_engine.connect() as conn:
                conn.execute(text("SELECT 1")).scalar()
            print(f"WRITE OK: SELECT 1 passed (user={write_user})")
        except Exception as exc:  # noqa: BLE001
            print(f"WRITE FAILED: {exc}", file=sys.stderr)
            return 1
        finally:
            write_engine.dispose()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

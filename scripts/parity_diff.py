#!/usr/bin/env python3
"""
Dual-DB API JSON Contract Parity Verification Harness (Phase 4).

Compares side-by-side SQL Server API (e.g. :8001) and PostgreSQL API (e.g. :8002)
responses across menu, metadata, browser/form/flow endpoints, and negative error cases.

Usage:
    python scripts/parity_diff.py --mssql-base http://127.0.0.1:8001 --pg-base http://127.0.0.1:8002
    PARITY_MSSQL_USER=u PARITY_MSSQL_PASSWORD=p PARITY_PG_USER=admin PARITY_PG_PASSWORD=admin123 \\
        python scripts/parity_diff.py --check-rows --record-id 1
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

import httpx

VOLATILE_KEYS = {
    "schemaVersion",
    "requestId",
    "at",
    "flowId",
    "sid",
    "accessToken",
    "refreshToken",
    "created_date",
    "default",
}


def mask(obj: Any, volatile_keys: set[str] | None = None) -> Any:
    keys = volatile_keys if volatile_keys is not None else VOLATILE_KEYS
    if isinstance(obj, dict):
        return {k: ("MASKED" if k in keys else mask(v, keys)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask(item, keys) for item in obj]
    return obj


def diff_json(left: Any, right: Any, path: str = "$", max_diffs: int = 20) -> list[str]:
    diffs: list[str] = []

    def _walk(a: Any, b: Any, p: str) -> None:
        if len(diffs) >= max_diffs:
            return
        if type(a) is not type(b):
            diffs.append(f"{p}: type mismatch mssql={a!r} ({type(a).__name__}) vs pg={b!r} ({type(b).__name__})")
            return
        if isinstance(a, dict):
            for k in sorted(set(a) | set(b)):
                if k not in a:
                    diffs.append(f"{p}.{k}: extra in pg ({b[k]!r})")
                elif k not in b:
                    diffs.append(f"{p}.{k}: missing in pg (mssql={a[k]!r})")
                else:
                    _walk(a[k], b[k], f"{p}.{k}")
                if len(diffs) >= max_diffs:
                    return
        elif isinstance(a, list):
            if len(a) != len(b):
                diffs.append(f"{p}: list length mssql={len(a)} vs pg={len(b)}")
            for idx, (ia, ib) in enumerate(zip(a, b, strict=False)):
                _walk(ia, ib, f"{p}[{idx}]")
                if len(diffs) >= max_diffs:
                    return
        elif a != b:
            diffs.append(f"{p}: mssql={a!r} vs pg={b!r}")

    _walk(left, right, path)
    return diffs


def login_token(client: httpx.Client, base_url: str, username: str, password: str) -> str:
    resp = client.post(f"{base_url.rstrip('/')}/v1/auth/login", json={"login": username, "password": password})
    if resp.status_code != 200:
        raise RuntimeError(f"Login failed on {base_url} (status={resp.status_code})")
    return resp.json()["accessToken"]


def compare_endpoint(
    client: httpx.Client,
    method: str,
    path: str,
    mssql_base: str,
    pg_base: str,
    token_ms: str,
    token_pg: str,
    *,
    expected_status: int | None = None,
    **kwargs: Any,
) -> tuple[bool, str, dict[str, Any] | None]:
    r_ms = client.request(
        method,
        f"{mssql_base.rstrip('/')}{path}",
        headers={"Authorization": f"Bearer {token_ms}"},
        **kwargs,
    )
    r_pg = client.request(
        method,
        f"{pg_base.rstrip('/')}{path}",
        headers={"Authorization": f"Bearer {token_pg}"},
        **kwargs,
    )

    if expected_status is not None and (r_ms.status_code != expected_status or r_pg.status_code != expected_status):
        return (
            False,
            f"FAIL {method} {path}: expected status {expected_status}, got mssql={r_ms.status_code}, pg={r_pg.status_code}",
            None,
        )

    if r_ms.status_code != r_pg.status_code:
        return (
            False,
            f"FAIL {method} {path}: status mismatch mssql={r_ms.status_code} vs pg={r_pg.status_code}",
            None,
        )

    j_ms = mask(r_ms.json())
    j_pg = mask(r_pg.json())
    diffs = diff_json(j_ms, j_pg)
    if diffs:
        detail = "\n    ".join(diffs)
        return False, f"FAIL {method} {path} ({r_pg.status_code}):\n    {detail}", None

    return True, f"PASS {method} {path} ({r_pg.status_code})", r_pg.json()


def build_check_suite(
    *,
    check_rows: bool,
    record_id: str | None,
    adate: str,
    bdate: str,
) -> list[tuple[str, str, int | None]]:
    checks: list[tuple[str, str, int | None]] = [
        ("GET", "/health", 200),
        ("GET", "/health/db", 200),
        ("GET", "/v1/menu", 200),
        ("GET", "/v1/menu/tree", 200),
        ("GET", "/v1/meta/browser/128", 200),
        ("GET", "/v1/meta/form/129", 200),
        ("GET", "/v1/meta/grid/132", 200),
        ("GET", "/v1/meta/picker/131", 200),
        ("GET", "/v1/meta/picker/803", 200),
        ("GET", "/v1/forms/129/new", 200),
        # Negative error contract parity
        ("GET", "/v1/meta/browser/129", 404),
        ("GET", f"/v1/browsers/128/rows?ADate={adate}&BDate={bdate}&cursor=not-a-valid-cursor", 400),
        ("GET", "/v1/browsers/128/rows", 422),
        ("GET", f"/v1/browsers/128/rows?ADate={adate}&BDate={bdate}&sort=nonexistent_col:asc", 422),
    ]
    if check_rows:
        checks.extend([
            ("GET", f"/v1/browsers/128/rows?ADate={adate}&BDate={bdate}&pageSize=10", 200),
            ("GET", f"/v1/browsers/128/rows?ADate={adate}&BDate={bdate}&pageSize=10&sort=doc_grandtotal:desc", 200),
        ])
    if record_id is not None:
        checks.extend([
            ("GET", f"/v1/forms/129/records/{record_id}", 200),
            ("GET", f"/v1/forms/129/records/{record_id}/flow", 200),
        ])
    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare SQL Server and PostgreSQL API JSON parity.")
    parser.add_argument("--mssql-base", default=os.environ.get("MSSQL_BASE", "http://127.0.0.1:8001"))
    parser.add_argument("--pg-base", default=os.environ.get("PG_BASE", "http://127.0.0.1:8002"))
    parser.add_argument("--mssql-token", default=os.environ.get("PARITY_MSSQL_TOKEN"))
    parser.add_argument("--pg-token", default=os.environ.get("PARITY_PG_TOKEN"))
    parser.add_argument("--check-rows", action="store_true", help="Also compare browser 128 rows (requires mirrored data)")
    parser.add_argument("--record-id", default=None, help="Also compare form 129 record + flow for this doc_id")
    parser.add_argument("--adate", default="2025-01-01")
    parser.add_argument("--bdate", default="2027-12-31")
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args()

    with httpx.Client(timeout=args.timeout) as client:
        token_ms = args.mssql_token
        if not token_ms:
            u = os.environ.get("PARITY_MSSQL_USER")
            p = os.environ.get("PARITY_MSSQL_PASSWORD")
            if not u or not p:
                print(
                    "Provide --mssql-token or PARITY_MSSQL_USER / PARITY_MSSQL_PASSWORD env vars.",
                    file=sys.stderr,
                )
                return 2
            token_ms = login_token(client, args.mssql_base, u, p)

        token_pg = args.pg_token
        if not token_pg:
            u = os.environ.get("PARITY_PG_USER", "admin")
            p = os.environ.get("PARITY_PG_PASSWORD", "admin123")
            token_pg = login_token(client, args.pg_base, u, p)

        checks = build_check_suite(
            check_rows=args.check_rows,
            record_id=args.record_id,
            adate=args.adate,
            bdate=args.bdate,
        )

        passed = 0
        failed = 0
        for method, path, expected in checks:
            ok, msg, _body = compare_endpoint(
                client,
                method,
                path,
                args.mssql_base,
                args.pg_base,
                token_ms,
                token_pg,
                expected_status=expected,
            )
            print(msg)
            if ok:
                passed += 1
            else:
                failed += 1

    print(f"\nParity summary: {passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

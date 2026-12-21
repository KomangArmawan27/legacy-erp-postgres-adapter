# 04. Step-by-Step Execution Playbook, Data ETL & Dual-DB Parity Tests

Follow these 6 phases in order when duplicating `graylite-be` into your new directory. Each phase ends with a concrete milestone and automated verification gate.

---

## Phase 0 — Inventory the Legacy SQL Server Database (1–2 Days)

1. Run `scripts/audit_sqlserver_surface.py` (from [01-sqlserver-audit-and-extraction.md](./01-sqlserver-audit-and-extraction.md)) against your staging SQL Server.
2. Inspect `migration/inventory.md` and `migration/inventory.json`:
   - Confirm exact count of **active** tables, views, `IF`/`TF` TVFs, triggers, `Form.Commands` procs, and `Flow.Logic` procs per schema.
   - Lock your **Module Priority Order** (recommended: `System` → `Master` → `Sales Order Pilot` → `Inventory` → `Purchasing` → `Sales Invoice/Delivery` → `Accounting`).
3. Decide table naming (`DB_SCHEMA_STYLE=snake` vs `legacy`) and flow execution mode (PL/pgSQL trigger vs Python-orchestrated).

**Milestone 0:** `migration/inventory.md` reviewed and Module Priority Order signed off.

---

## Phase 1 — Bootstrap the New Multi-DB Backend + PostgreSQL 16 (2–3 Days)

1. Copy `app/`, `tests/`, `scripts/`, `pyproject.toml`, and `markdown/postgres-migration/` into your new project directory.
2. Implement `app/core/dialect.py`, `URL.create` + connect-time timeouts in `config.py`/`db.py`, named `:p0` binding in `shared/params.py` & `core/pagination.py`, `pg_catalog` introspection in `shared/catalog.py`, and PostgreSQL `SQLSTATE` mapping in `core/errors.py` (see [03-backend-multi-db-architecture.md](./03-backend-multi-db-architecture.md)).
3. Update all 12 modules under `app/modules/` to use `dialect.*` and `bind_named()`.
4. Add unit tests covering **both** `PostgresDialect` and `MssqlDialect` SQL generation and error mapping.
5. Apply `sql/postgres/001_system_schema.sql` and boot PostgreSQL 16 via `docker compose up -d db`.

**Milestone 1:** `pytest -m "not integration" -v` passes 100% for both dialects; `GET /health/db` returns `200 {"status": "ok", "database": "connected"}` against local Postgres 16.

---

## Phase 2 — Auth, Menu & Master Data Slice (2–3 Days)

1. Copy & translate `[System].[User.Management]`, `[System].[User.Level]`, `[System].[Control.Objects]`, and Master Data metadata rows (`Customer`, `Item`, `Warehouse`) into PostgreSQL.
   - Re-hash or migrate passwords (keep legacy verification support for migration period, upgrade to Argon2id on login/reset).
2. Create PostgreSQL DDL for Master Data tables (`master.customer`, `inventory.item`, etc.) and copy data.
3. Verify end-to-end with `graylite-fe` pointed at the PostgreSQL API:
   - Login, `/v1/auth/refresh` (rotation), `/v1/auth/me`, `/v1/auth/logout`
   - `GET /v1/menu/tree` & `GET /v1/menu` (`ETag` + `304`)
   - Master Data browser paging, search (`ILIKE`), sort, picker search (`131`, `803`), master form create/update/delete (verifying no `docflow_seq` crash!).

**Milestone 2:** `graylite-fe` logs into PostgreSQL backend, renders sidebar tree, and browses/creates/edits/deletes Master Data with zero frontend code changes.

---

## Phase 3 — Pilot Transaction Slice: Sales Order (`128` / `129` / `132`) (3–5 Days)

This single slice exercises **every hard SQL Server mechanic** at once:

1. Create `sales.order_header`, `sales.order_detail` (with `GENERATED ALWAYS AS (...) STORED` `trans_total`), and indexes ([02-postgres-schema-and-routines.md](./02-postgres-schema-and-routines.md)).
2. Port Browser `128` TVF → `sales.order_browser(p_adate, p_bdate, p_ccid)` (`LANGUAGE sql STABLE`).
3. Port Form `129` commands (`Print SO` / `Create PL` / recalculate) → PL/pgSQL `RETURNS TABLE (action TEXT)` or `PY:` handlers.
4. Wire Document Flow (`doctype_id = 32`: `0 → 10 Posting`, `10 → 255 batal`, `10 → 0 Revise`) via `trg_flow_history_execute` (or Python flow service) + `system.next_doc_no('SO', CURRENT_DATE)`.
5. Copy `Form.*` and `Flow.*` rows for `128`, `129`, `132`, `131`, `803`, and `doctype_id = 32`.

**Milestone 3:** Full Sales Order lifecycle works on PostgreSQL: browse → filter/search/sort/page → open `/new` → pick customer & items → create with 10 grid lines (batched insert) + `Idempotency-Key` replay → update header & grid rows (`deleted` + add + edit) → run command → `GET .../flow` → `POST .../flow/transitions` (`0 → 10` assigns `doc_no`, locks edits; `10 → 0` revises) → delete via `DELETE /v1/browsers/128/rows/{rowId}`!

---

## Phase 4 — Dual-DB API Parity Verification Harness (`scripts/parity_diff.py`)

Run **two instances of `graylite-be`** side-by-side (e.g., port `8001` with `DB_BACKEND=mssql`, port `8002` with `DB_BACKEND=postgres`) against mirrored pilot data and run an automated JSON contract diff script:

```python
"""
Compare JSON contract parity between SQL Server API (port 8001) and PostgreSQL API (port 8002).
Usage:
    python scripts/parity_diff.py
"""
import httpx

MSSQL_BASE = "http://127.0.0.1:8001"
PG_BASE = "http://127.0.0.1:8002"
VOLATILE_KEYS = {"schemaVersion", "requestId", "at", "flowId", "sid", "accessToken", "refreshToken"}


def mask(obj):
    if isinstance(obj, dict):
        return {k: ("MASKED" if k in VOLATILE_KEYS else mask(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask(i) for i in obj]
    return obj


def compare(method: str, path: str, token_ms: str, token_pg: str, **kwargs):
    r_ms = httpx.request(method, f"{MSSQL_BASE}{path}", headers={"Authorization": f"Bearer {token_ms}"}, **kwargs)
    r_pg = httpx.request(method, f"{PG_BASE}{path}", headers={"Authorization": f"Bearer {token_pg}"}, **kwargs)
    assert r_ms.status_code == r_pg.status_code, f"{path}: status {r_ms.status_code} != {r_pg.status_code}"
    j_ms, j_pg = mask(r_ms.json()), mask(r_pg.json())
    assert j_ms == j_pg, f"{path}: JSON mismatch!\nMSSQL={j_ms}\nPG={j_pg}"
    print(f"PASS {method} {path} ({r_pg.status_code})")
```

Compare across:
- `GET /v1/menu` & `GET /v1/menu/tree`
- `GET /v1/meta/browser/128`, `form/129`, `grid/132`, `picker/803`
- `GET /v1/browsers/128/rows?ADate=...&BDate=...&pageSize=10` (+ page 2 cursor + `q` + `sort`)
- `GET /v1/forms/129/new` & `GET /v1/forms/129/records/{id}`
- `GET /v1/forms/129/records/{id}/flow`
- Negative error cases (`403`, `404 wrong_screen_type`, `400 invalid_cursor`, `422 invalid_filter`, `422 unknown_field`, `409 schema_stale`)

**Milestone 4:** 100% parity pass between SQL Server and PostgreSQL APIs; `graylite-fe` Playwright E2E suite passes against PostgreSQL!

---

## Phase 5 — Historical Data ETL & Module-by-Module Rollout

### Option A — Automated Table & Data Copy via `pgloader`
```lisp
LOAD DATABASE
     FROM mssql://read_user:password@sqlserver-host:1433/erp_db
     INTO postgresql://erp_admin:password@localhost:5432/erp_db

 WITH include drop, create tables, create indexes, reset sequences,
      downcase identifiers, workers = 4, concurrency = 2

 INCLUDING ONLY TABLE NAMES MATCHING ~/Order\./ IN SCHEMA 'Sales'

 CAST type datetime to timestamp drop default drop not null using zero-dates-to-null,
      type bit to boolean using bits-to-boolean,
      type money to numeric(18,4)
;
```
> [!IMPORTANT]
> Always re-sync PostgreSQL `IDENTITY` sequences (`SELECT setval(pg_get_serial_sequence('sales.order_header', 'doc_id'), COALESCE(MAX(doc_id), 1))`) after bulk-loading historical rows with explicit IDs!

### Rollout Checklist Per Module
For each remaining module in `migration/inventory.md` (`Inventory`, `Purchasing`, `Sales Invoice/Delivery`, `Accounting`, `Reports`):
- [ ] Migrate base tables + FKs + indexes + `GENERATED` computed columns
- [ ] Copy & translate active `system.form_*` & `system.flow_*` metadata rows
- [ ] Port active views & TVFs (`IF` → `LANGUAGE sql STABLE`, `TF` → `LANGUAGE plpgsql STABLE` / `VIEW`)
- [ ] Port active `Form.Commands` procs (PL/pgSQL or `PY:` handlers) and `Flow.Logic` hooks
- [ ] Run `GET /v1/admin/lint` (0 errors)
- [ ] Run `scripts/parity_diff.py` + `graylite-fe` smoke test
- [ ] Verify `Server-Timing` (`db;dur`) and `/v1/admin/metrics` p95 latency budgets (<150ms warm meta, <500ms browser rows, <800ms create with 10 grid rows)

---

## Production Security & Least-Privilege Grants (`sql/postgres/003_grants.sql`)

```sql
-- Dedicated read-only and write roles (matching graylite-be dual-engine design)
CREATE ROLE erp_read  LOGIN PASSWORD 'change_me_read';
CREATE ROLE erp_write LOGIN PASSWORD 'change_me_write';

GRANT USAGE ON SCHEMA system, master, inventory, sales TO erp_read, erp_write;

-- Read login: strictly SELECT + EXECUTE on read-only browser TVFs
GRANT SELECT ON ALL TABLES IN SCHEMA system, master, inventory, sales TO erp_read;
GRANT EXECUTE ON FUNCTION sales.order_browser(DATE, DATE, INT) TO erp_read;

-- Write login: SELECT/INSERT/UPDATE/DELETE + sequence usage + command/flow functions
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA master, inventory, sales TO erp_write;
GRANT SELECT, INSERT, UPDATE ON system.flow_history, system.doc_counters, system.api_idempotency TO erp_write;
GRANT UPDATE (user_lastlogin) ON system.user_management TO erp_write;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA system, master, inventory, sales TO erp_write;
```

# 00. Graylite PostgreSQL / Multi-DB ERP Duplication Blueprint

**Purpose:** Portable, self-contained blueprint to duplicate `graylite-be` (FastAPI metadata-driven ERP backend) and replicate the legacy SQL Server ERP database onto **PostgreSQL 16+** while keeping **multi-DB support (`DB_BACKEND=postgres | mssql`)** and **100% API compatibility with `graylite-fe`** (zero frontend changes required).

## Reading Order (Move This Entire Folder Into Your New Project)

1. **[00-blueprint-overview.md](./00-blueprint-overview.md)** *(this file)* — Architecture, coding rules, directory layout, Docker, `.env`, and frozen `/v1` API contract.
2. **[01-sqlserver-audit-and-extraction.md](./01-sqlserver-audit-and-extraction.md)** — Ready-to-run read-only SQL Server inventory script (`audit_sqlserver_surface.py`) to map active tables, UDTs, views, TVFs, triggers, stored-procedure commands, and flow logic before migrating.
3. **[02-postgres-schema-and-routines.md](./02-postgres-schema-and-routines.md)** — Full PostgreSQL 16 `system.*` DDL, T-SQL → PostgreSQL translation cookbook (TVFs, commands, triggers, flow, computed columns, numbering), and Day-1 Sales Order pilot seed.
4. **[03-backend-multi-db-architecture.md](./03-backend-multi-db-architecture.md)** — Exact code blueprint for `app/core/dialect.py`, named `:p0` params, `pg_catalog` introspection, PostgreSQL `SQLSTATE` error mapping, and file-by-file module guide.
5. **[04-step-by-step-execution-and-parity-tests.md](./04-step-by-step-execution-and-parity-tests.md)** — Ordered 6-phase vertical-slice execution plan, `pgloader` ETL notes, Dual-DB JSON parity harness, and acceptance checklist.

---

## 1. Architecture & Mental Model

The ERP is **100% metadata-driven**:
- Every browser list, detail form, embedded/standalone grid, picker, filter, toolbar command, navigation tree node, and document flow state/edge lives as rows in `system.*` metadata tables.
- The backend contains **zero per-screen business logic** (never hardcode `Sales.Order`, `doc_id`, or screen IDs in application code—only in tests and seed scripts).
- A thin **Dialect Adapter (`app/core/dialect.py`)** isolates all SQL dialect differences (`postgres` vs `mssql`), leaving ~80% of the Python backend and 100% of `graylite-fe` untouched.

```mermaid
flowchart LR
    FE["graylite-fe (Vue 3 / Flutter — Zero Changes)"] -->|"HTTP/JSON + JWT + ETag"| API["FastAPI App (/v1/* + /health)"]
    API --> Core["DB-Agnostic Core: Auth, RBAC, TTLCache, Timing, Metrics, Expr, Types"]
    Core --> Dialect["Dialect Adapter (app/core/dialect.py)"]
    Dialect -->|"DB_BACKEND=postgres"| PG["PostgreSQL 16 (psycopg v3)"]
    Dialect -->|"DB_BACKEND=mssql"| MSSQL["SQL Server (pyodbc)"]
```

---

## 2. Golden Coding Rules for the Duplicated Repo (`AGENTS` Baseline)

Copy these rules into the new repo's `AGENTS.md`:

1. **No per-screen code.** Everything comes from `system.*` metadata tables and DB catalog introspection (`pg_catalog` / `sys.columns`).
2. **Never concatenate client values into SQL.** Always use bound named parameters (`:p0`, `:p1`, ...) via `app/shared/params.py`. Validate identifiers against metadata or catalog and quote them via `dialect.quote_ident(name)`.
3. **Run only SQL stored in metadata tables** (`hdr_expr`, `cmd_controlexpr`, `col_controlexpr`). Never execute SQL sent by a client.
4. **Session variables come strictly from the verified JWT:** `_USERID`, `_USERLOGIN`, `_CCID`, `_USERLEVEL` are injected by the server, ignoring any `_`-prefixed client params.
5. **Fail closed on security:**
   - Enforce `hdr_level` / `doc_header` / `cmd_privilege` / `seq_privilege` / `Admin` roles on the server for every endpoint.
   - Empty or null role list means **denied**.
   - Reject unknown header fields (`422 unknown_field`), foreign grid IDs (`422 unknown_grid`), and read-only grid writes (`403 grid_readonly`).
   - Enforce JWT token type separation (`typ: "access"` vs `typ: "refresh"`), live DB role reload on `/v1/auth/refresh`, session revocation on `/v1/auth/logout`, and mandatory RS256 PEM keys outside `dev`/`test`/`local`.
6. **Multi-step writes are atomic transactions** with row locks (`FOR UPDATE` on Postgres / `WITH (UPDLOCK, ROWLOCK)` on MSSQL), edit-lock check (`docflow_seq == 0` when column exists), and immediate rollback + `map_db_error()` on any failure.
7. **Keep write safety switches default `false`:** `ENABLE_WRITES`, `ENABLE_DELETE`, and `ENABLE_FLOW_TRANSITIONS` default to `false`.
8. **Preserve exact JSON conventions:**
   - Metadata keys use `camelCase` (`hdrId`, `schemaVersion`, `detailHdrId`, `canAdd`, `canRemove`).
   - Row and field data keys use database column names verbatim (`doc_id`, `trans_qty`).
   - Decimals serialize as canonical plain strings (`format(val, "f")`, never scientific notation); integers as JSON numbers; dates as `YYYY-MM-DD`; datetimes as `YYYY-MM-DDTHH:MM:SS` (no tz); `bytes`/`bytea` as `null` with warning.
9. **Synchronous SQLAlchemy 2.0:** Use plain `def` FastAPI endpoints (run in Starlette threadpool) with `psycopg` v3 (sync) or `pyodbc`.

---

## 3. Target Project Structure

```text
graylite-pg/
├── app/
│   ├── main.py                  # FastAPI app, CORS, GZipMiddleware, RequestLoggingMiddleware, routers
│   ├── core/
│   │   ├── config.py            # Pydantic settings (DB_BACKEND=postgres|mssql, safety switches, JWT)
│   │   ├── dialect.py           # [NEW] Dialect protocol + PostgresDialect + MssqlDialect
│   │   ├── db.py                # Dual read/write engines, connect-time lock/statement timeout, lazy sessions
│   │   ├── security.py          # RS256 JWT (cached PEM, typ check), Argon2/legacy password verification
│   │   ├── deps.py              # get_current_user (sets request.state.user_id, checks revocation), require_roles
│   │   ├── errors.py            # AppError hierarchy + Postgres SQLSTATE & MSSQL error-number mappers
│   │   ├── cache.py             # Single-flight TTLCache registry, IdempotencyStore, RevokedSessionStore
│   │   ├── http_cache.py        # ETag / If-None-Match -> 304, Cache-Control, Vary
│   │   ├── pagination.py        # Keyset cursor encoding, fingerprinting, case-preserving sort, named predicates
│   │   ├── timing.py            # ContextVar per-request DB timer + slow-query (>1000ms) warning
│   │   ├── metrics.py           # Ring-buffer route p50/p95, cache hits/misses, status counts
│   │   └── logging.py           # RequestLoggingMiddleware emitting X-Request-Id & Server-Timing
│   ├── shared/
│   │   ├── params.py            # ::Param:: -> named :p0 binder + strip_trailing_order_by()
│   │   ├── roles.py             # Exact case-insensitive role matcher ('All', comma lists, fail-closed)
│   │   ├── catalog.py           # Cached pg_catalog / sys.columns table introspection (TTL 600s)
│   │   ├── types.py             # clean_caption, normalize_type, serialize_row (Decimal/bytes/date)
│   │   └── expr/
│   │       ├── evaluator.py     # Safe AST evaluator (raise_on_error support)
│   │       └── functions.py     # TODAY/NOW (Asia/Jakarta), DATEADD, FDOM, EDOM, YEAR, MONTH, ISNA
│   └── modules/
│       ├── health/              # GET /health, GET /health/db (200 / 503)
│       ├── auth/                # POST /v1/auth/{login,refresh,logout}, GET /v1/auth/me
│       ├── menu/                # GET /v1/menu (ETag/304)
│       ├── navigation/          # GET /v1/menu/tree (ETag/304)
│       ├── meta/                # GET /v1/meta/{browser,form,grid,picker}/{hdrId} (ETag/304)
│       ├── browser/             # GET /v1/browsers/{hdrId}/rows, DELETE /v1/browsers/{hdrId}/rows/{rowId}
│       ├── form/                # GET /new, GET/POST/PUT/DELETE /records, GET /fields/{name}/options
│       ├── grid/                # GET /v1/grids/{hdrId}/rows
│       ├── picker/              # GET /v1/pickers/{hdrId}/rows
│       ├── command/             # POST /v1/screens/{hdrId}/commands/{cmdId}/run (+ optional PY: handlers)
│       ├── flow/                # GET/POST /v1/forms/{hdrId}/records/{recordId}/flow[/transitions]
│       └── admin/               # Admin-only GET /v1/admin/{lint,metrics}, POST /v1/admin/cache/refresh
├── sql/
│   └── postgres/
│       ├── 001_system_schema.sql
│       ├── 002_pilot_sales_order.sql
│       └── 003_grants.sql
├── scripts/
│   ├── audit_sqlserver_surface.py
│   ├── copy_system_metadata.py
│   ├── parity_diff.py
│   └── check_db.py
├── tests/
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
└── .env.example
```

---

## 4. Packaging, Docker & Environment Templates

### `pyproject.toml`
```toml
[project]
name = "erp-api"
version = "0.2.0"
description = "Metadata-driven FastAPI ERP backend (PostgreSQL & SQL Server)"
requires-python = ">=3.11"
dependencies = [
  "fastapi",
  "uvicorn[standard]",
  "sqlalchemy>=2.0",
  "psycopg[binary]>=3.2",
  "pydantic>=2",
  "pydantic-settings",
  "PyJWT[crypto]",
  "argon2-cffi",
  "python-multipart",
]

[project.optional-dependencies]
mssql = ["pyodbc"]
dev = ["pytest", "httpx", "ruff"]

[tool.setuptools]
packages = ["app"]

[tool.ruff]
line-length = 100
target-version = "py311"

[tool.pytest.ini_options]
minversion = "6.0"
addopts = "-ra -q"
testpaths = ["tests"]
markers = [
    "integration: marks tests requiring a live database (deselect with '-m \"not integration\"')",
]
```

### Slim PostgreSQL `Dockerfile` (No Microsoft ODBC Driver Needed!)
```dockerfile
FROM python:3.11-slim

WORKDIR /app
COPY pyproject.toml .
RUN pip install --no-cache-dir .

COPY . .
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

### `docker-compose.yml` (API + Local PostgreSQL 16)
```yaml
services:
  db:
    image: postgres:16-alpine
    environment:
      POSTGRES_DB: erp_db
      POSTGRES_USER: erp_admin
      POSTGRES_PASSWORD: erp_dev_password
    ports:
      - "5432:5432"
    volumes:
      - pg_data:/var/lib/postgresql/data
      - ./sql/postgres:/docker-entrypoint-initdb.d:ro
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U erp_admin -d erp_db"]
      interval: 5s
      timeout: 3s
      retries: 10

  api:
    build: .
    depends_on:
      db:
        condition: service_healthy
    ports:
      - "8000:8000"
    env_file:
      - .env
    volumes:
      - .:/app
    command: uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

volumes:
  pg_data:
```

### `.env.example`
```dotenv
ENV=dev
DB_BACKEND=postgres          # postgres | mssql
DB_SCHEMA_STYLE=snake        # snake (system.form_headers) | legacy (system."Form.Headers")

# Database
DB_HOST=db
DB_PORT=5432
DB_NAME=erp_db
DB_USER=erp_read
DB_PASSWORD=
DB_WRITE_USER=erp_write
DB_WRITE_PASSWORD=
DB_SSLMODE=prefer            # postgres: disable|allow|prefer|require|verify-full

# SQL Server only (ignored when DB_BACKEND=postgres)
DB_DRIVER=ODBC Driver 18 for SQL Server
DB_ENCRYPT=yes
DB_TRUST_SERVER_CERT=yes

# Pooling & limits
DB_CONNECT_TIMEOUT_SECONDS=15
DB_POOL_SIZE=5
DB_MAX_OVERFLOW=5
DB_POOL_RECYCLE_SECONDS=1800
QUERY_TIMEOUT_SEC=30
ROW_CAP=1000
CONFIG_CACHE_TTL_SEC=60

# Safety switches (all false by default)
ENABLE_WRITES=false
ENABLE_DELETE=false
ENABLE_FLOW_TRANSITIONS=false
EDIT_LOCK_FIELD=docflow_seq
EDIT_LOCK_VALUE=0
TRUSTED_PROXY=false

# Auth
JWT_PRIVATE_KEY_PATH=./keys/jwt_private.pem
JWT_PUBLIC_KEY_PATH=./keys/jwt_public.pem
JWT_ACCESS_TTL_MIN=30
JWT_REFRESH_TTL_DAYS=14
CORS_ORIGINS=
```

---

## 5. Frozen `/v1` API Contract (Must Remain Identical for `graylite-fe`)

| Group | Endpoints |
|---|---|
| **Health** | `GET /health`, `GET /health/db` (`200` / `503`) |
| **Auth** | `POST /v1/auth/login`, `POST /v1/auth/refresh`, `POST /v1/auth/logout`, `GET /v1/auth/me` |
| **Navigation** | `GET /v1/menu`, `GET /v1/menu/tree` *(ETag / `304`)* |
| **Meta** | `GET /v1/meta/{browser,form,grid,picker}/{hdrId}` *(ETag / `304`)* |
| **Browser** | `GET /v1/browsers/{hdrId}/rows`, `DELETE /v1/browsers/{hdrId}/rows/{rowId}` |
| **Form** | `GET /v1/forms/{hdrId}/new`, `GET/POST/PUT/DELETE /v1/forms/{hdrId}/records[/{recordId}]`, `GET /v1/forms/{hdrId}/fields/{name}/options` |
| **Grid & Picker** | `GET /v1/grids/{hdrId}/rows`, `GET /v1/pickers/{hdrId}/rows` |
| **Command** | `POST /v1/screens/{hdrId}/commands/{cmdId}/run` |
| **Flow** | `GET /v1/forms/{hdrId}/records/{recordId}/flow`, `POST /v1/forms/{hdrId}/records/{recordId}/flow/transitions` |
| **Admin** | `GET /v1/admin/lint`, `GET /v1/admin/metrics`, `POST /v1/admin/cache/refresh` *(Admin role)* |

Response headers on all endpoints: `X-Request-Id`, `Server-Timing: db;dur=<ms>, total;dur=<ms>`, `Content-Encoding: gzip` (`>= 1024B`).
Error envelope: `{"error": {"code": "...", "message": "...", "requestId": "...", "details": [...]}}`.

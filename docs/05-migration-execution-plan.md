# 05. Comprehensive Migration & Execution Plan (`graylite-pg`)

This document outlines the structured, phase-by-phase execution plan for duplicating the legacy SQL Server ERP backend (`graylite-be`) onto PostgreSQL 16+ using the `graylite-pg` architecture.

---

## Phase 1 — Environment Bootstrap & Connectivity Verification
- **Goal:** Verify connectivity to both the legacy Azure SQL Server (`.env.mssql`) and target PostgreSQL.
- **Actions:**
  1. Install project dependencies in the Python environment:
     ```bash
     pip install -e .[dev]
     ```
  2. Verify legacy database connectivity using the check script:
     ```bash
     ENV_FILE=.env.mssql python scripts/check_db.py --check-write
     ```
  3. Start PostgreSQL 16 via Docker:
     ```bash
     docker compose up -d db
     ```
  4. Verify PostgreSQL connectivity and health endpoint (`GET /health/db`).

## Phase 2 — SQL Server Surface Audit & Metadata Extraction
- **Goal:** Inventory legacy tables, views, TVFs, stored procedures, and triggers.
- **Actions:**
  1. Run `scripts/audit_sqlserver_surface.py` against the staging SQL Server database.
  2. Review `migration/inventory.md` and `migration/inventory.json` to confirm object counts and finalize module priority order (`System` → `Master Data` → `Sales Order Pilot` → `Inventory` → `Purchasing` → `Accounting`).

## Phase 3 — PostgreSQL Schema & System Metadata Seeding
- **Goal:** Initialize PostgreSQL schema and migrate system metadata.
- **Actions:**
  1. Apply PostgreSQL base schemas (`sql/postgres/001_system_schema.sql`, etc.).
  2. Load and translate system metadata and seed dev test users with Argon2id password hashes:
     ```bash
     python scripts/load_system_metadata.py
     ```
  3. Verify metadata tables (`system.form_headers`, `system.form_browsers`, etc.) are populated correctly.

## Phase 4 — Multi-DB Core & Dialect Verification
- **Goal:** Ensure backend operates correctly across both PostgreSQL and SQL Server dialects.
- **Actions:**
  1. Run unit tests with pytest (excluding integration tests):
     ```bash
     python -m pytest -m "not integration" -v
     ```
  2. Verify dialect adapter behavior (`app/core/dialect.py`), named `:p0` parameter binding (`app/shared/params.py`), and error mapping (`app/core/errors.py`).

## Phase 5 — Pilot Transaction Slice (Sales Order `128`/`129`/`132`) & Dual-DB Parity
- **Goal:** Validate the full Sales Order lifecycle and ensure 100% JSON contract parity between SQL Server and PostgreSQL.
- **Actions:**
  1. Create Pilot Sales Order tables (`sales.order_header`, `sales.order_detail`), browser TVFs (`sales.order_browser`), and document flow triggers.
  2. Run side-by-side Dual-DB Parity verification (`scripts/parity_diff.py`) comparing SQL Server and PostgreSQL APIs.
  3. Run `graylite-fe` against the PostgreSQL backend to verify end-to-end frontend compatibility.

## Phase 6 — Historical Data ETL & Module-by-Module Rollout
- **Goal:** Migrate historical data and roll out remaining ERP modules (`Inventory`, `Purchasing`, `Accounting`).
- **Actions:**
  1. Perform bulk historical data ETL using `pgloader` or migration scripts (`scripts/migrate_data.py`).
  2. Re-sync PostgreSQL `IDENTITY` sequences.
  3. Run linting (`ruff`), admin lint (`GET /v1/admin/lint`), and performance metrics verification (`Server-Timing`).

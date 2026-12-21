# 06. Multi-Database Source Switching & Migration Runbook (`graylite-pg`)

This document provides a detailed, step-by-step guide for duplicating or switching between different legacy SQL Server source databases (for example, transitioning from an initial source such as `db_ofa` to an exact copy from `db_idj`, or provisioning multiple tenant databases).

---

## 1. Overview & Strategy

When your legacy SQL Server ERP environment contains multiple databases (e.g., `db_ofa` for historical/operational reference and `db_idj` as a fresh or master copy), the migration framework allows you to switch sources dynamically without changing application logic. 

The architecture separates:
- **Metadata & Routing**: Stored in PostgreSQL (`system.*`), governing screens, menus, and workflows.
- **Operational Data**: Extracted from the active SQL Server source database and migrated via ETL into PostgreSQL schema tables (`sales.*`, `inventory.*`, `purchase.*`, `accounting.*`, `hr.*`, `production.*`).

---

## 2. Step-by-Step Runbook for Switching Source Databases (`db_ofa` → `db_idj`)

### Step 1: Configure Source SQL Server Credentials (`.env.mssql`)
Create or update your `.env.mssql` configuration file to point to the exact source database you wish to copy from (`db_ofa`, `db_idj`, etc.):

```env
# Source SQL Server Connection
DB_BACKEND=mssql
DB_HOST=your_sql_server_host
DB_PORT=1433
DB_NAME=db_idj  # Switch from db_ofa to db_idj here
DB_USER=your_username
DB_PASSWORD=your_password
DB_DRIVER=ODBC Driver 18 for SQL Server
DB_ENCRYPT=yes
DB_TRUST_SERVER_CERT=yes
```

Verify connectivity to the source SQL Server database:
```bash
ENV_FILE=.env.mssql python scripts/check_db.py --check-write
```

### Step 2: Run Surface Audit & Generate Inventory
Run the automated read-only audit against the new source database (`db_idj`) to capture active screens, views, TVFs, and stored procedures:
```bash
ENV_FILE=.env.mssql PYTHONPATH=. python scripts/audit_sqlserver_surface.py
```
*Outputs generated in `migration/`:*
- `migration/inventory.json` (machine-readable schema and object definitions)
- `migration/inventory.md` (module-by-module porting rank)

### Step 3: Provision Target PostgreSQL Database
Create a clean PostgreSQL target database (e.g., `db_idj` or `erp_postgres`):
```bash
psql -U postgres -c "CREATE DATABASE db_idj;"
```

Update your active PostgreSQL `.env` file:
```env
DB_BACKEND=postgres
DB_HOST=127.0.0.1
DB_PORT=5432
DB_NAME=db_idj
DB_USER=komang
DB_PASSWORD=komang
ENABLE_WRITES=true
ENABLE_DELETE=true
ENABLE_FLOW_TRANSITIONS=true
```

### Step 4: Apply PostgreSQL DDL Schemas
Initialize all PostgreSQL schemas and tables in correct dependency order:
```bash
python -c "
import psycopg
dsn = 'postgresql://komang:komang@127.0.0.1:5432/db_idj'
ordered_files = [
    'sql/postgres/001_system_schema.sql',
    'sql/postgres/002_pilot_sales_order.sql',
    'sql/postgres/010_inventory.sql',
    'sql/postgres/011_purchase.sql',
    'sql/postgres/012_sales_full.sql',
    'sql/postgres/013_hr_production_misc.sql',
    'sql/postgres/014_accounting.sql',
    'sql/postgres/015_triggers.sql',
    'sql/postgres/016_routines_full.sql',
    'sql/postgres/099_grants.sql',
]
with psycopg.connect(dsn) as conn:
    with conn.cursor() as cur:
        cur.execute('DROP SCHEMA IF EXISTS sales, inventory, purchase, accounting, hr, production, rpt, system CASCADE;')
        conn.commit()
        for path in ordered_files:
            print(f'Applying {path}...')
            cur.execute(open(path, encoding='utf-8').read())
            conn.commit()
print('All DDL schemas applied successfully!')
"
```

### Step 5: Load System Metadata & Seed Users
Translate and load system metadata from `migration/system_metadata.json` into PostgreSQL and seed default development users (`admin`, `sales`):
```bash
python scripts/load_system_metadata.py --dsn postgresql://komang:komang@127.0.0.1:5432/db_idj
```

### Step 6: Historical Data ETL & Sequence Synchronization
Run the migration script to copy operational table data from the SQL Server source (`db_idj`) to PostgreSQL:
```bash
PYTHONPATH=. python scripts/migrate_data.py
```
*Note: This script automatically handles bulk batch inserts and synchronizes all PostgreSQL table `IDENTITY` sequences so primary key auto-incrementing works seamlessly.*

### Step 7: Dual-DB Parity & Test Suite Verification
Run side-by-side JSON contract parity checks to ensure identical API responses between the SQL Server source and PostgreSQL target:
```bash
PYTHONPATH=. python scripts/parity_diff.py
```

Run the pytest test suite to ensure all unit, integration, and performance tests pass successfully (100% pass rate):
```bash
python -m pytest -v
```

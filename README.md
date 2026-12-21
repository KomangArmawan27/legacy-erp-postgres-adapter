# Legacy ERP to PostgreSQL Migration Backend

A production-grade, metadata-driven FastAPI backend designed to bridge and migrate legacy SQL Server ERP systems onto PostgreSQL 16+ with 100% API compatibility.

---

## Architecture & Features

- **Metadata-Driven UI/UX Rendering**: Serves dynamic forms, dynamic grids, browser queries, and menu trees driven entirely by database metadata (`system.form_headers`, `system.form_browsers`, `system.control_objects`, etc.).
- **Portable Multi-Database Architecture**: Supports both PostgreSQL 16+ (`psycopg` v3) and SQL Server (`pyodbc` via SQLAlchemy dialects) with dynamic SQL translation.
- **Workflow State Engine**: Robust state transition engine (`system.flow_state`, `system.flow_logic`) handling document approval workflows and validations.
- **Secure Authentication**: Argon2id password hashing and JWT token authentication.
- **Dual-DB Parity & Test Suite**: Comprehensive test suite (116+ tests) validating API responses, schema integrity, and dialetical compatibility.

---

## Project Structure

```text
├── app/                  # FastAPI application & core database/auth routing
├── sql/
│   └── postgres/         # PostgreSQL 16 DDL migration scripts (001 to 099)
├── scripts/              # Surface audit, metadata loading, and parity check scripts
├── tests/                # pytest test suite (116 tests)
├── migration/            # Extracted JSON inventory & system metadata
├── pyproject.toml        # Project metadata and dependencies
└── requirements.txt      # Pip requirements file
```

---

## Quick Start

### 1. Environment Setup
Clone the repository and configure your `.env` file:
```bash
cp .env.example .env
# Edit .env with your PostgreSQL credentials (host, port, db_name, user, password)
```

### 2. Install Dependencies
```bash
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e .
```

### 3. Initialize PostgreSQL Database
Apply the DDL schemas in dependency order:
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
        for path in ordered_files:
            print(f'Applying {path}...')
            cur.execute(open(path, encoding='utf-8').read())
            conn.commit()
print('Database initialized!')
"
```

### 4. Load System Metadata & Seed Users
```bash
python scripts/load_system_metadata.py
```
*Seeded Dev Accounts:*
- **Admin**: `admin` / `admin123`
- **Sales**: `sales` / `sales123`

### 5. Run the Test Suite
```python
python -m pytest -v
```

### 6. Start the API Server
```bash
uvicorn app.main:app --reload --port 8000
```
API documentation is available at `http://127.0.0.1:8000/docs`.

---

## License
MIT License

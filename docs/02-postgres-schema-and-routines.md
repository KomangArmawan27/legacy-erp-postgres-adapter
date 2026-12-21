# 02. PostgreSQL Schema DDL, Routine Cookbook & Pilot Seed

This document contains:
1. **Complete PostgreSQL 16 DDL** for all `system.*` metadata tables (`sql/postgres/001_system_schema.sql`).
2. **T-SQL → PostgreSQL Routine Translation Cookbook** for TVFs, stored-procedure commands, document flow triggers, computed columns, and document numbering.
3. **Day-1 Pilot Seed (`Sales Order 128/129/132`)** so a fresh PostgreSQL duplicate boots and passes end-to-end tests immediately.

---

## 1. Naming Convention Choice

Choose one naming style in `.env` (`DB_SCHEMA_STYLE`):
- **`snake` (Recommended for clean greenfield / long-term maintainability):** `system.form_headers`, `sales.order_header`, `sales.order_detail`.
- **`legacy` (Fastest for 1:1 data copy from SQL Server):** `system."Form.Headers"`, `sales."Order.Header"` (preserves dot-separated names via `dialect.system_table()`).

The DDL below uses clean `snake` naming; switching to `legacy` only changes table names inside quotes.

---

## 2. Core `system.*` PostgreSQL 16 DDL (`sql/postgres/001_system_schema.sql`)

```sql
CREATE SCHEMA IF NOT EXISTS system;
CREATE SCHEMA IF NOT EXISTS master;
CREATE SCHEMA IF NOT EXISTS inventory;
CREATE SCHEMA IF NOT EXISTS sales;

-- 1. Users & Roles
CREATE TABLE system.user_level (
    level_id   INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    level_name VARCHAR(100) NOT NULL UNIQUE
);

CREATE TABLE system.user_management (
    user_id        INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_login     VARCHAR(100) NOT NULL UNIQUE,
    user_name      VARCHAR(200) NOT NULL DEFAULT '',
    user_password  TEXT NOT NULL,               -- Store Argon2id hashes ($argon2id$...)
    user_level     TEXT NOT NULL DEFAULT '',    -- Comma-separated roles, e.g. 'General,Admin'
    cc_id          INT NULL,
    div_id         INT NULL,
    ware_id        INT NULL,
    is_active      BOOLEAN NOT NULL DEFAULT TRUE,
    user_lastlogin TIMESTAMP NULL
);

-- 2. Hierarchical Navigation Menu (replaces [System].[Control.Objects])
CREATE TABLE system.control_objects (
    object_id       INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    object_parent   INT NOT NULL DEFAULT 0,
    object_caption  VARCHAR(255) NOT NULL DEFAULT '',
    object_command  VARCHAR(255) NOT NULL DEFAULT '',
    object_display  VARCHAR(255) NULL,
    object_visible  TEXT NOT NULL DEFAULT 'None',
    object_strid    VARCHAR(50) NOT NULL DEFAULT '',
    object_icon     VARCHAR(255) NULL,
    object_shortcut VARCHAR(50) NULL
);

-- 3. Screen Metadata (replaces [System].[Form.*])
CREATE TABLE system.form_headers (
    hdr_id        INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    hdr_code      VARCHAR(255) NOT NULL UNIQUE,
    hdr_cap       VARCHAR(255) NOT NULL DEFAULT '',
    hdr_type      VARCHAR(30)  NOT NULL,        -- BROWSER | DETAIL | GRID | PICKER | MODULE | REPORTSTI
    hdr_level     TEXT         NOT NULL DEFAULT 'None',
    dtl_code      VARCHAR(255) NULL,
    hdr_basetable VARCHAR(255) NULL,
    hdr_expr      TEXT         NULL,
    doc_header    TEXT         NULL,            -- On BROWSER: Add/Remove roles; on DETAIL: doc prefix e.g. 'SO'
    hdr_addremove BOOLEAN      NOT NULL DEFAULT TRUE,
    dtl_journal   BOOLEAN      NOT NULL DEFAULT FALSE,
    param1        VARCHAR(100) NULL
);

CREATE TABLE system.form_browsers (
    col_id       INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    hdr_id       INT NOT NULL REFERENCES system.form_headers(hdr_id) ON DELETE CASCADE,
    col_order    INT NOT NULL DEFAULT 0,
    col_name     VARCHAR(128) NOT NULL,
    col_cap      VARCHAR(255) NULL,
    col_uitype   VARCHAR(50)  NULL,
    col_datatype VARCHAR(50)  NULL,
    col_scale    INT NOT NULL DEFAULT 0,
    col_width    INT NOT NULL DEFAULT 100,
    col_hide     BOOLEAN NOT NULL DEFAULT FALSE,
    col_key      SMALLINT NOT NULL DEFAULT 0,   -- 1 = rowKey, 4 = dateColumn
    col_readonly BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE system.form_details (
    col_id           INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    hdr_id           INT NOT NULL REFERENCES system.form_headers(hdr_id) ON DELETE CASCADE,
    col_order        INT NOT NULL DEFAULT 0,
    tab_name         VARCHAR(100) NOT NULL DEFAULT 'General',
    col_name         VARCHAR(128) NOT NULL DEFAULT '',
    col_caption      VARCHAR(255) NULL,
    col_uitype       VARCHAR(50)  NOT NULL DEFAULT 'text',
    col_datatype     VARCHAR(50)  NULL,
    col_scale        INT NOT NULL DEFAULT 0,
    col_width        INT NOT NULL DEFAULT 100,
    col_pk           SMALLINT NOT NULL DEFAULT 0,   -- 1 = PK, 4/5 = titleFields
    col_readonly     BOOLEAN NOT NULL DEFAULT FALSE,
    col_hide         BOOLEAN NOT NULL DEFAULT FALSE,
    col_update       BOOLEAN NOT NULL DEFAULT FALSE,
    col_offset       SMALLINT NOT NULL DEFAULT 0,   -- -1 = inlineWithPrevious
    col_controlexpr  TEXT NULL,
    col_defaultvalue TEXT NULL
);

CREATE TABLE system.form_grids (
    col_id          INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    hdr_id          INT NOT NULL REFERENCES system.form_headers(hdr_id) ON DELETE CASCADE,
    col_order       INT NOT NULL DEFAULT 0,
    col_name        VARCHAR(128) NOT NULL,
    col_cap         VARCHAR(255) NULL,
    col_uitype      VARCHAR(50)  NOT NULL DEFAULT 'text',
    col_datatype    VARCHAR(50)  NULL,
    col_scale       INT NOT NULL DEFAULT 0,
    col_width       INT NOT NULL DEFAULT 100,
    col_hide        BOOLEAN NOT NULL DEFAULT FALSE,
    col_readonly    BOOLEAN NOT NULL DEFAULT FALSE,
    col_update      BOOLEAN NOT NULL DEFAULT FALSE,
    col_key         SMALLINT NOT NULL DEFAULT 0,    -- 1 = rowKey, 2 = parentField, 3 = rowNumberField
    col_controlexpr TEXT NULL
);

CREATE TABLE system.form_variables (
    var_id          INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    hdr_id          INT NOT NULL REFERENCES system.form_headers(hdr_id) ON DELETE CASCADE,
    var_order       INT NOT NULL DEFAULT 0,
    var_name        VARCHAR(128) NOT NULL,
    var_remark      VARCHAR(255) NULL,
    var_uitype      VARCHAR(50)  NULL,
    var_datatype    VARCHAR(50)  NULL,
    var_aggr        VARCHAR(255) NULL,
    var_controlexpr TEXT NULL,
    var_nullable    BOOLEAN NOT NULL DEFAULT TRUE,
    var_hide        BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE system.form_commands (
    cmd_id          INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    hdr_id          INT NOT NULL REFERENCES system.form_headers(hdr_id) ON DELETE CASCADE,
    cmd_order       INT NOT NULL DEFAULT 0,
    cmd_name        VARCHAR(255) NOT NULL,
    cmd_type        VARCHAR(50)  NULL,              -- e.g. 'OKCANCEL'
    cmd_message     TEXT NULL,
    cmd_privilege   TEXT NOT NULL DEFAULT 'None',
    cmd_controlexpr TEXT NULL
);

-- 4. Document Flow (replaces [System].[Flow.*] — native IDENTITY replaces Utility.ResetID!)
CREATE TABLE system.flow_document (
    doctype_id     SMALLINT PRIMARY KEY,
    doctype_header VARCHAR(15)  NOT NULL,
    doctype_desc   VARCHAR(100) NOT NULL,
    doctype_table  VARCHAR(255) NOT NULL,
    hdr_id         INT NULL REFERENCES system.form_headers(hdr_id),
    hdr_journal    BOOLEAN NOT NULL DEFAULT FALSE,
    created_date   DATE NOT NULL DEFAULT CURRENT_DATE
);

CREATE TABLE system.flow_state (
    state_id        INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    doctype_id      SMALLINT NOT NULL,
    docflow_seq     SMALLINT NOT NULL,
    flow_state      VARCHAR(255) NOT NULL,
    proc_notify     VARCHAR(255) NOT NULL DEFAULT '',
    state_visible   TEXT NOT NULL DEFAULT 'All',
    state_readwrite TEXT NOT NULL DEFAULT 'None',
    state_idx       SMALLINT NOT NULL DEFAULT 0,
    UNIQUE (doctype_id, docflow_seq)
);

CREATE TABLE system.flow_logic (
    logic_id      INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    doctype_id    SMALLINT NOT NULL,
    logic_idx     SMALLINT NOT NULL DEFAULT 0,
    prev_seq      SMALLINT NOT NULL,
    next_seq      SMALLINT NOT NULL,
    logic_desc    VARCHAR(255) NOT NULL DEFAULT '',
    seq_privilege TEXT NOT NULL DEFAULT 'None',
    proc_check    VARCHAR(255) NOT NULL DEFAULT '',
    proc_update   VARCHAR(255) NOT NULL DEFAULT '',
    proc_fail     VARCHAR(255) NOT NULL DEFAULT ''
);

CREATE TABLE system.flow_history (
    flow_id        INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    flow_processed BOOLEAN NOT NULL DEFAULT FALSE,
    doctype_id     SMALLINT NOT NULL,
    doc_id         INT NOT NULL,
    doc_no         VARCHAR(30) NOT NULL DEFAULT '',
    gl_no          VARCHAR(50) NULL,
    docflow_prev   SMALLINT NOT NULL,
    docflow_next   SMALLINT NOT NULL,
    update_log     TEXT NOT NULL DEFAULT '',
    update_success BOOLEAN NOT NULL DEFAULT FALSE,
    update_time    TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'Asia/Jakarta'),
    update_user    VARCHAR(500) NOT NULL DEFAULT '',
    update_ws      VARCHAR(250) NOT NULL DEFAULT '',
    flow_result    BOOLEAN NOT NULL DEFAULT FALSE,
    user_id        INT NULL
);

CREATE INDEX ix_flow_history_doc ON system.flow_history (doctype_id, doc_id, flow_id DESC);

-- 5. Atomic Document Numbering Counter (replaces custom T-SQL numbering procs)
CREATE TABLE system.doc_counters (
    prefix     VARCHAR(20) NOT NULL,
    period_key VARCHAR(10) NOT NULL,   -- e.g. '202612'
    last_no    INT NOT NULL DEFAULT 0,
    PRIMARY KEY (prefix, period_key)
);

CREATE OR REPLACE FUNCTION system.next_doc_no(p_prefix TEXT, p_date DATE)
RETURNS TEXT
LANGUAGE plpgsql
AS $$
DECLARE
    v_period TEXT := TO_CHAR(p_date, 'YYMM');
    v_seq    INT;
BEGIN
    INSERT INTO system.doc_counters (prefix, period_key, last_no)
    VALUES (TRIM(p_prefix), v_period, 1)
    ON CONFLICT (prefix, period_key)
    DO UPDATE SET last_no = system.doc_counters.last_no + 1
    RETURNING last_no INTO v_seq;

    RETURN TRIM(p_prefix) || '-' || v_period || '-' || LPAD(v_seq::TEXT, 4, '0');
END;
$$;

-- 6. Optional Durable Multi-Worker Idempotency Store
CREATE TABLE system.api_idempotency (
    composite_key   VARCHAR(255) PRIMARY KEY,
    user_id         INT NOT NULL,
    route           VARCHAR(255) NOT NULL,
    idempotency_key VARCHAR(64) NOT NULL,
    body_hash       VARCHAR(64) NOT NULL,
    status_code     INT NOT NULL,
    response_body   BYTEA NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX ix_api_idempotency_created ON system.api_idempotency (created_at);
```

---

## 3. T-SQL → PostgreSQL Routine Translation Cookbook

### 3.1 Browser TVFs (`IF` & `TF`) → PostgreSQL Set-Returning Functions (`RETURNS TABLE`)

**Before (SQL Server TVF in `Form.Headers.hdr_expr`):**
```sql
SELECT * FROM [Sales].[Order.Browser](::ADate::, ::BDate::, ::_CCID::)
```

**After (PostgreSQL `LANGUAGE sql STABLE` — planner-inlined, fast keyset paging!):**
```sql
CREATE OR REPLACE FUNCTION sales.order_browser(
    p_adate DATE,
    p_bdate DATE,
    p_ccid  INT
)
RETURNS TABLE (
    doc_id         INT,
    doc_no         VARCHAR(30),
    doc_extern     VARCHAR(50),
    doc_date       DATE,
    cust_desc      VARCHAR(200),
    doc_grandtotal NUMERIC(18, 4),
    flow_state     VARCHAR(255),
    docflow_seq    SMALLINT
)
LANGUAGE sql
STABLE
AS $$
    SELECT h.doc_id,
           h.doc_no,
           h.doc_extern,
           h.doc_date,
           COALESCE(c.cust_name, '') AS cust_desc,
           h.doc_grandtotal,
           COALESCE(fs.flow_state, '') AS flow_state,
           h.docflow_seq
    FROM sales.order_header h
    LEFT JOIN master.customer c ON c.cust_id = h.cust_id
    LEFT JOIN system.flow_state fs
           ON fs.doctype_id = h.doctype_id AND fs.docflow_seq = h.docflow_seq
    WHERE h.doc_date >= COALESCE(p_adate, h.doc_date)
      AND h.doc_date <= COALESCE(p_bdate, h.doc_date)
      AND (p_ccid IS NULL OR h.cc_id = p_ccid);
$$;
```
And in `system.form_headers.hdr_expr`:
```sql
SELECT * FROM sales.order_browser(::ADate::, ::BDate::, ::_CCID::)
```

> [!TIP]
> For complex SQL Server multi-statement TVFs (`type = 'TF'`) that build `@Result` temp tables with procedural steps, use `LANGUAGE plpgsql STABLE` with `RETURN QUERY ...` — or refactor simple ones into `LANGUAGE sql STABLE` / `VIEW`s so PostgreSQL can push `WHERE` predicates and index scans down!

---

### 3.2 Form Commands (`Form.Commands`) → PL/pgSQL Functions OR Python Handlers

#### Option A — PL/pgSQL Function Returning Whitelisted Action Strings (1:1 Compatible)
```sql
CREATE OR REPLACE FUNCTION sales.cmd_recalculate_so(p_doc_id INT, p_user_id INT)
RETURNS TABLE (action TEXT)
LANGUAGE plpgsql
AS $$
DECLARE
    v_seq SMALLINT;
BEGIN
    SELECT docflow_seq INTO v_seq
    FROM sales.order_header
    WHERE doc_id = p_doc_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Sales Order not found' USING ERRCODE = 'P0001';
    END IF;
    IF v_seq <> 0 THEN
        RAISE EXCEPTION 'Cannot recalculate a posted order' USING ERRCODE = 'P0001';
    END IF;

    UPDATE sales.order_header h
    SET doc_qty = COALESCE((SELECT SUM(d.trans_qty) FROM sales.order_detail d WHERE d.doc_id = h.doc_id), 0),
        doc_total = COALESCE((SELECT SUM(d.trans_total) FROM sales.order_detail d WHERE d.doc_id = h.doc_id), 0),
        doc_grandtotal = COALESCE((SELECT SUM(d.trans_total) FROM sales.order_detail d WHERE d.doc_id = h.doc_id), 0)
    WHERE h.doc_id = p_doc_id;

    RETURN QUERY SELECT 'REFRESHFORM();'::TEXT;
END;
$$;
```
In `system.form_commands.cmd_controlexpr`:
```sql
SELECT action FROM sales.cmd_recalculate_so(::DocID::, ::_USERID::)
```
Any `RAISE EXCEPTION '...' USING ERRCODE = 'P0001'` rolls back automatically and maps to `422 rule_violation`!

#### Option B — Optional Python Command Handlers (Recommended for Complex 200+ Line T-SQL Procs)
In `system.form_commands.cmd_controlexpr`, allow a registered prefix `PY:sales.create_pl`. In `command/router.py`, dispatch to a registry of Python handlers `fn(db, params, user) -> list[dict]` running inside the exact same DB transaction (`db.commit()` / `db.rollback()`). Zero complex SQL cursors, fully unit-testable in `pytest`!

---

### 3.3 Document Flow Engine (`Flow.ExecuteTrigger` / `Flow.Execute`)

#### Option A — PL/pgSQL `AFTER INSERT` Trigger (1:1 Clone of SQL Server)
```sql
CREATE OR REPLACE FUNCTION system.flow_execute_trigger()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_logic   RECORD;
    v_doc_no  TEXT := '';
    v_table   TEXT;
BEGIN
    SELECT doctype_table INTO v_table
    FROM system.flow_document
    WHERE doctype_id = NEW.doctype_id;

    SELECT proc_check, proc_update, proc_fail INTO v_logic
    FROM system.flow_logic
    WHERE doctype_id = NEW.doctype_id
      AND prev_seq = NEW.docflow_prev
      AND next_seq = NEW.docflow_next
    LIMIT 1;

    BEGIN
        -- 1. Optional business check proc
        IF COALESCE(v_logic.proc_check, '') <> '' THEN
            EXECUTE format('SELECT %s($1, $2)', v_logic.proc_check) USING NEW.doc_id, NEW.user_id;
        END IF;

        -- 2. Assign doc_no on Posting (0 -> 10) if blank, then update docflow_seq
        IF NEW.docflow_next = 10 THEN
            SELECT system.next_doc_no(fd.doctype_header, CURRENT_DATE)
            INTO v_doc_no
            FROM system.flow_document fd WHERE fd.doctype_id = NEW.doctype_id;

            EXECUTE format(
                'UPDATE %s SET docflow_seq = $1, doc_no = CASE WHEN COALESCE(doc_no, '''') = '''' THEN $2 ELSE doc_no END WHERE doc_id = $3',
                v_table
            ) USING NEW.docflow_next, v_doc_no, NEW.doc_id;
        ELSE
            EXECUTE format('UPDATE %s SET docflow_seq = $1 WHERE doc_id = $2', v_table)
            USING NEW.docflow_next, NEW.doc_id;
        END IF;

        -- 3. Optional post-update proc
        IF COALESCE(v_logic.proc_update, '') <> '' THEN
            EXECUTE format('SELECT %s($1, $2)', v_logic.proc_update) USING NEW.doc_id, NEW.user_id;
        END IF;

        UPDATE system.flow_history
        SET flow_processed = TRUE, update_success = TRUE, doc_no = COALESCE(v_doc_no, '')
        WHERE flow_id = NEW.flow_id;
    EXCEPTION WHEN OTHERS THEN
        UPDATE system.flow_history
        SET flow_processed = TRUE, update_success = FALSE, update_log = SQLERRM
        WHERE flow_id = NEW.flow_id;
    END;

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_flow_history_execute
AFTER INSERT ON system.flow_history
FOR EACH ROW
EXECUTE FUNCTION system.flow_execute_trigger();
```

#### Option B — Python-Orchestrated Flow Execution (Cleaner if `graylite-be` Is the Sole Writer)
Move steps 1–3 directly into `FlowService.execute_transition_flow()` inside the same transaction—no hidden trigger, direct Python/SQL stack traces, and the exact same `system.flow_history` audit row!

---

### 3.4 Computed Columns & UDT Mapping

| SQL Server | PostgreSQL 16 |
|---|---|
| `trans_total AS ((trans_qty * trans_price) - trans_discvalue)` | `trans_total NUMERIC(18,4) GENERATED ALWAYS AS ((trans_qty * trans_price) - trans_discvalue) STORED` |
| `Description.Short` / `Description.Medium` / `Description.Long` | `VARCHAR(100)` / `VARCHAR(255)` / `TEXT` |
| `Key.Doc_No` | `VARCHAR(30)` |
| `System.Time` / `DATETIME` | `TIMESTAMP` |
| `BIT` | `BOOLEAN` |
| `MONEY` / `DECIMAL(18,4)` | `NUMERIC(18,4)` |
| `IDENTITY(1,1)` | `INT GENERATED ALWAYS AS IDENTITY` |

---

## 4. Day-1 Pilot Tables (`sql/postgres/002_pilot_sales_order.sql`)

```sql
CREATE TABLE master.customer (
    cust_id   INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cust_no   VARCHAR(30) NOT NULL UNIQUE,
    cust_name VARCHAR(200) NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE inventory.item (
    item_id     INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_no     VARCHAR(30) NOT NULL UNIQUE,
    item_desc   VARCHAR(255) NOT NULL,
    item_unit   VARCHAR(20) NOT NULL DEFAULT 'PCS',
    trans_price NUMERIC(18, 4) NOT NULL DEFAULT 0
);

CREATE TABLE sales.order_header (
    doc_id         INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    doctype_id     SMALLINT NOT NULL DEFAULT 32,
    docflow_seq    SMALLINT NOT NULL DEFAULT 0,
    doc_no         VARCHAR(30) NOT NULL DEFAULT '',
    doc_extern     VARCHAR(50) NOT NULL DEFAULT '',
    doc_date       DATE NOT NULL DEFAULT CURRENT_DATE,
    cc_id          INT NOT NULL DEFAULT 1,
    cust_id        INT NOT NULL REFERENCES master.customer(cust_id),
    cust_name      VARCHAR(200) NOT NULL DEFAULT '',
    doc_qty        NUMERIC(18, 4) NOT NULL DEFAULT 0,
    doc_total      NUMERIC(18, 4) NOT NULL DEFAULT 0,
    doc_grandtotal NUMERIC(18, 4) NOT NULL DEFAULT 0,
    doc_remark     TEXT NOT NULL DEFAULT ''
);

CREATE TABLE sales.order_detail (
    trans_id        INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    doc_id          INT NOT NULL REFERENCES sales.order_header(doc_id) ON DELETE CASCADE,
    trans_idx       INT NOT NULL DEFAULT 1,
    item_id         INT NOT NULL REFERENCES inventory.item(item_id),
    trans_qty       NUMERIC(18, 4) NOT NULL DEFAULT 0,
    trans_price     NUMERIC(18, 4) NOT NULL DEFAULT 0,
    trans_discvalue NUMERIC(18, 4) NOT NULL DEFAULT 0,
    trans_total     NUMERIC(18, 4) GENERATED ALWAYS AS ((trans_qty * trans_price) - trans_discvalue) STORED,
    trans_remark    TEXT NOT NULL DEFAULT ''
);

CREATE INDEX ix_sales_order_header_date ON sales.order_header (doc_date DESC, doc_id DESC);
CREATE INDEX ix_sales_order_detail_doc  ON sales.order_detail (doc_id, trans_idx);
```

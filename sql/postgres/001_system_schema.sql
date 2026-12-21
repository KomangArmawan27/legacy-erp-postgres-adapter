-- Graylite ERP Metadata & Flow Schema (PostgreSQL 16+)
-- Naming style: snake (DB_SCHEMA_STYLE=snake)

CREATE SCHEMA IF NOT EXISTS system;
CREATE SCHEMA IF NOT EXISTS master;
CREATE SCHEMA IF NOT EXISTS inventory;
CREATE SCHEMA IF NOT EXISTS sales;

-- 1. Users & Roles
CREATE TABLE IF NOT EXISTS system.user_level (
    level_id   INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    level_name VARCHAR(100) NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS system.user_management (
    user_id        INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_login     VARCHAR(100) NOT NULL UNIQUE,
    user_name      VARCHAR(200) NOT NULL DEFAULT '',
    user_password  TEXT NOT NULL,               -- Store Argon2id hashes ($argon2id$...)
    user_level     TEXT NOT NULL DEFAULT '',    -- Comma-separated roles, e.g. 'General,Admin'
    cc_id          INT NULL,
    div_id         INT NULL,
    ware_id        INT NULL,
    user_email     VARCHAR(200) NULL DEFAULT '',
    is_active      BOOLEAN NOT NULL DEFAULT TRUE,
    user_lastlogin TIMESTAMP NULL
);

-- 2. Hierarchical Navigation Menu (replaces [System].[Control.Objects])
CREATE TABLE IF NOT EXISTS system.control_objects (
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
CREATE TABLE IF NOT EXISTS system.form_headers (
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
    param1        VARCHAR(100) NULL,
    hdr_remark    TEXT         NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS system.form_browsers (
    col_id       INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    hdr_id       INT NOT NULL REFERENCES system.form_headers(hdr_id) ON DELETE CASCADE,
    col_order    INT NOT NULL DEFAULT 0,
    col_name     VARCHAR(128) NOT NULL,
    col_cap      VARCHAR(255) NULL,
    col_type     VARCHAR(50)  NULL,
    col_uitype   VARCHAR(50)  NULL,
    col_datatype VARCHAR(50)  NULL,
    col_scale    INT NOT NULL DEFAULT 0,
    col_width    INT NOT NULL DEFAULT 100,
    col_hide     BOOLEAN NOT NULL DEFAULT FALSE,
    col_key      SMALLINT NOT NULL DEFAULT 0,   -- 1 = rowKey, 4 = dateColumn
    col_readonly BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS system.form_details (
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

CREATE TABLE IF NOT EXISTS system.form_grids (
    col_id          INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    hdr_id          INT NOT NULL REFERENCES system.form_headers(hdr_id) ON DELETE CASCADE,
    col_order       INT NOT NULL DEFAULT 0,
    col_name        VARCHAR(128) NOT NULL,
    col_cap         VARCHAR(255) NULL,
    col_uitype      VARCHAR(50)  NOT NULL DEFAULT 'text',
    col_datatype    VARCHAR(50)  NULL,
    col_scale       INT NOT NULL DEFAULT 0,
    col_width       INT NOT NULL DEFAULT 100,
    col_uiwidth     INT NOT NULL DEFAULT 100,
    col_hide        BOOLEAN NOT NULL DEFAULT FALSE,
    col_readonly    BOOLEAN NOT NULL DEFAULT FALSE,
    col_update      BOOLEAN NOT NULL DEFAULT FALSE,
    col_key         SMALLINT NOT NULL DEFAULT 0,    -- 1 = rowKey, 2 = parentField, 3 = rowNumberField
    col_controlexpr TEXT NULL
);

CREATE TABLE IF NOT EXISTS system.form_variables (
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

CREATE TABLE IF NOT EXISTS system.form_commands (
    cmd_id          INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    hdr_id          INT NOT NULL REFERENCES system.form_headers(hdr_id) ON DELETE CASCADE,
    cmd_order       INT NOT NULL DEFAULT 0,
    cmd_name        VARCHAR(255) NOT NULL,
    cmd_type        VARCHAR(50)  NULL,              -- e.g. 'OKCANCEL'
    cmd_message     TEXT NULL,
    cmd_privilege   TEXT NOT NULL DEFAULT 'None',
    cmd_controlexpr TEXT NULL
);

-- 4. Document Flow (replaces [System].[Flow.*] — native IDENTITY replaces Utility.ResetID)
CREATE TABLE IF NOT EXISTS system.flow_document (
    doctype_id     SMALLINT PRIMARY KEY,
    doctype_header VARCHAR(15)  NOT NULL,
    doctype_desc   VARCHAR(100) NOT NULL,
    doctype_table  VARCHAR(255) NOT NULL,
    hdr_id         INT NULL REFERENCES system.form_headers(hdr_id),
    hdr_journal    BOOLEAN NOT NULL DEFAULT FALSE,
    created_date   DATE NOT NULL DEFAULT CURRENT_DATE
);

CREATE TABLE IF NOT EXISTS system.flow_state (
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

CREATE TABLE IF NOT EXISTS system.flow_logic (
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

CREATE TABLE IF NOT EXISTS system.flow_history (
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

CREATE INDEX IF NOT EXISTS ix_flow_history_doc
    ON system.flow_history (doctype_id, doc_id, flow_id DESC);

-- 5. Atomic Document Numbering Counter (replaces custom T-SQL numbering procs)
CREATE TABLE IF NOT EXISTS system.doc_counters (
    prefix     VARCHAR(20) NOT NULL,
    period_key VARCHAR(10) NOT NULL,   -- e.g. '2612'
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
CREATE TABLE IF NOT EXISTS system.api_idempotency (
    composite_key   VARCHAR(255) PRIMARY KEY,
    user_id         INT NOT NULL,
    route           VARCHAR(255) NOT NULL,
    idempotency_key VARCHAR(64) NOT NULL,
    body_hash       VARCHAR(64) NOT NULL,
    status_code     INT NOT NULL,
    response_body   BYTEA NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_api_idempotency_created
    ON system.api_idempotency (created_at);

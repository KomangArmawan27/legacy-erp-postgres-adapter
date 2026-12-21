-- Least-Privilege Read & Write Roles for Graylite ERP (PostgreSQL 16+)
-- Matches dual-engine architecture (DB_USER=erp_read, DB_WRITE_USER=erp_write)

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'erp_read') THEN
        CREATE ROLE erp_read LOGIN PASSWORD 'change_me_read';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'erp_write') THEN
        CREATE ROLE erp_write LOGIN PASSWORD 'change_me_write';
    END IF;
END
$$;

-- Dynamic schema grants: runs last (099_grants.sql) in /docker-entrypoint-initdb.d after all 001..016 DDL/routines
DO $$
DECLARE
    v_schema TEXT;
    v_domain_schemas TEXT[] := ARRAY['master', 'inventory', 'purchase', 'sales', 'accounting', 'hr', 'production', 'dbo', 'rpt'];
BEGIN
    -- System schema: read-only metadata + targeted write tables
    IF EXISTS (SELECT 1 FROM information_schema.schemata WHERE schema_name = 'system') THEN
        GRANT USAGE ON SCHEMA system TO erp_read, erp_write;
        GRANT SELECT ON ALL TABLES IN SCHEMA system TO erp_read, erp_write;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA system TO erp_write;
    END IF;

    -- Domain schemas: erp_read = SELECT, erp_write = full DML + sequences
    FOREACH v_schema IN ARRAY v_domain_schemas LOOP
        IF EXISTS (SELECT 1 FROM information_schema.schemata WHERE schema_name = v_schema) THEN
            EXECUTE format('GRANT USAGE ON SCHEMA %I TO erp_read, erp_write', v_schema);
            EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO erp_read', v_schema);
            EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I TO erp_write', v_schema);
            EXECUTE format('GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA %I TO erp_write', v_schema);
        END IF;
    END LOOP;
END
$$;

-- Targeted write grants on system.* runtime tables
GRANT SELECT, INSERT, UPDATE ON system.flow_history, system.doc_counters, system.api_idempotency TO erp_write;
GRANT UPDATE (user_lastlogin) ON system.user_management TO erp_write;
GRANT EXECUTE ON FUNCTION system.next_doc_no(TEXT, DATE) TO erp_write;

-- Read-only STABLE functions/SRFs -> erp_read + erp_write; mutating command functions -> erp_write
DO $$
DECLARE
    v_read_fns TEXT[] := ARRAY[
        'dbo.getlocaldate()',
        'accounting.defaultcurrency()',
        'sales.order_browser(date,date)',
        'inventory.item_aging_browser(integer)',
        'inventory.report_aging_browser(date)',
        'accounting.outstanding_local_general(text,date,integer)',
        'accounting.outstanding_local_single(text,text,date,integer)',
        'accounting.temp_profit_loss(integer,boolean)',
        'accounting.temp_profit_loss_yearly_pivot(integer)',
        'accounting.temp_balance_sheet(integer)',
        'accounting.temp_balance_sheet_m2m(integer,integer)',
        'accounting.temp_fs(integer,integer)',
        'accounting.journalgl(integer)',
        'accounting.gl_custom(integer,integer,text)',
        'accounting.fa_depr_yearly(integer)',
        'accounting.fs_cashflow(integer,integer)',
        'accounting.faktur_keluar(date,date)',
        'accounting.faktur_masuk(date,date)',
        'accounting.financial_report_bs(integer,integer)',
        'accounting.financial_report_pl(integer,integer)'
    ];
    v_write_fns TEXT[] := ARRAY[
        'system.form_print(text,integer)',
        'system.docflow_journal_sync(text,integer)',
        'system.user_set_password(text,text)',
        'sales.cmd_create_pl(integer)',
        'sales.cmd_create_si(integer)',
        'sales.cmd_recalculate_so(integer,integer)',
        'sales.order_pending_select_all(integer,boolean)',
        'sales.order_pending_invoicing(integer)',
        'sales.order_pending_invoicing2(integer)',
        'inventory.take_import(integer)',
        'purchase.copy_item_to_inventory(integer)',
        'purchase.order_pending_select_all(integer,boolean)',
        'purchase.order_pending_receiving(integer)',
        'purchase.order_pending_invoicing(integer)',
        'purchase.receiving_pending_invoicing(integer)',
        'purchase.request_pending_invoicing(integer)',
        'accounting.bi_fs_report_generate(integer)',
        'accounting.ci_co_callback_generate(integer)',
        'accounting.fa_depr_generate(integer)',
        'accounting.journal_even(integer)'
    ];
    v_sig TEXT;
BEGIN
    FOREACH v_sig IN ARRAY v_read_fns LOOP
        IF to_regprocedure(v_sig) IS NOT NULL THEN
            EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO erp_read, erp_write', v_sig);
        END IF;
    END LOOP;
    FOREACH v_sig IN ARRAY v_write_fns LOOP
        IF to_regprocedure(v_sig) IS NOT NULL THEN
            EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO erp_write', v_sig);
        END IF;
    END LOOP;
END
$$;

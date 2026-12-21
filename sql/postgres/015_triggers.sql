-- ============================================================================
-- 015_triggers.sql — PostgreSQL 16 Port of All 48 Remaining SQL Server Triggers
-- (Flow.ExecuteTrigger #47 is already defined in 002_pilot_sales_order.sql)
-- ============================================================================
-- Categories covered:
--   1. Reusable Header DeleteProtect (16 transaction header tables)
--   2. Master & System DeleteProtect (9 tables)
--   3. Journal, Match & Inventory Ledger Integrity (8 triggers)
--   4. Master Auto-Code, COA Hierarchy & Subcode Cascade Sync (11 triggers)
--   5. System Document Flow Default States (1 trigger)
--   Note: Item.Master.AutoCodeDesc, Customer.Master.AutoCodeDesc,
--         Group_Property_Insert_Delete were no-ops in SQL Server;
--         Send.Notification called an external SQL Server mail relay.
-- ============================================================================

-- Seed standard Subcode Groups idempotently so Cascade_SubCode triggers always resolve group_id
INSERT INTO accounting.subcode_group (group_name, group_manual)
SELECT v.group_name, FALSE
FROM (VALUES
    ('Employee'),
    ('Vehicles'),
    ('Warehouse'),
    ('Supplier'),
    ('Customer'),
    ('Marketing')
) AS v(group_name)
WHERE NOT EXISTS (
    SELECT 1 FROM accounting.subcode_group g WHERE g.group_name = v.group_name
);

-- ============================================================================
-- 1. TRANSACTION HEADER DELETE-PROTECT (16 tables)
--    Blocks DELETE when docflow_seq <> 0 (mapped to 422 rule_violation via P0001)
-- ============================================================================

CREATE OR REPLACE FUNCTION system.trg_docflow_delete_protect()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF COALESCE(OLD.docflow_seq, 0) <> 0 THEN
        RAISE EXCEPTION 'Cannot delete posted or locked document (table=%.%, docflow_seq=%)',
            TG_TABLE_SCHEMA, TG_TABLE_NAME, OLD.docflow_seq
            USING ERRCODE = 'P0001';
    END IF;
    RETURN OLD;
END;
$$;

DO $$
DECLARE
    v_tbl RECORD;
BEGIN
    FOR v_tbl IN
        SELECT * FROM (VALUES
            ('accounting', 'beginning_header'),
            ('accounting', 'cash_in_header'),
            ('accounting', 'cash_out_header'),
            ('accounting', 'cogs_header'),
            ('accounting', 'dncn_header'),
            ('accounting', 'fa_depr_header'),
            ('accounting', 'fa_purchase_header'),
            ('accounting', 'general_header'),
            ('inventory',  'item_beginning_header'),
            ('purchase',   'invoice_header'),
            ('purchase',   'order_header'),
            ('purchase',   'request_header'),
            ('purchase',   'return_header'),
            ('sales',      'invoice_header'),
            ('sales',      'order_header'),
            ('sales',      'return_header')
        ) AS t(sch, tbl)
    LOOP
        EXECUTE format(
            'DROP TRIGGER IF EXISTS trg_%s_delete_protect ON %I.%I',
            v_tbl.tbl, v_tbl.sch, v_tbl.tbl
        );
        EXECUTE format(
            'CREATE TRIGGER trg_%s_delete_protect BEFORE DELETE ON %I.%I '
            'FOR EACH ROW EXECUTE FUNCTION system.trg_docflow_delete_protect()',
            v_tbl.tbl, v_tbl.sch, v_tbl.tbl
        );
    END LOOP;
END;
$$;

-- ============================================================================
-- 2. MASTER & SYSTEM DELETE-PROTECT (9 triggers)
-- ============================================================================

-- 2a. Accounting.COA & Inventory.Item.Master: never allow hard delete
CREATE OR REPLACE FUNCTION system.trg_prevent_delete_always()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'Cannot delete protected master record from %.%', TG_TABLE_SCHEMA, TG_TABLE_NAME
        USING ERRCODE = 'P0001';
END;
$$;

DROP TRIGGER IF EXISTS trg_coa_delete_protect ON accounting.coa;
CREATE TRIGGER trg_coa_delete_protect
    BEFORE DELETE ON accounting.coa
    FOR EACH ROW EXECUTE FUNCTION system.trg_prevent_delete_always();

DROP TRIGGER IF EXISTS trg_item_master_prevent_delete ON inventory.item_master;
CREATE TRIGGER trg_item_master_prevent_delete
    BEFORE DELETE ON inventory.item_master
    FOR EACH ROW EXECUTE FUNCTION system.trg_prevent_delete_always();

-- 2b. Master tables protecting default sentinel row (id <= 1)
CREATE OR REPLACE FUNCTION system.trg_protect_sentinel_id()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_pk_col TEXT := TG_ARGV[0];
    v_pk_val BIGINT;
BEGIN
    EXECUTE format('SELECT ($1).%I::BIGINT', v_pk_col) INTO v_pk_val USING OLD;
    IF COALESCE(v_pk_val, 0) <= 1 THEN
        RAISE EXCEPTION 'Cannot delete default system record (% = %) in %.%',
            v_pk_col, v_pk_val, TG_TABLE_SCHEMA, TG_TABLE_NAME
            USING ERRCODE = 'P0001';
    END IF;
    RETURN OLD;
END;
$$;

DROP TRIGGER IF EXISTS trg_employee_delete_protect ON hr.employee_master;
CREATE TRIGGER trg_employee_delete_protect
    BEFORE DELETE ON hr.employee_master
    FOR EACH ROW EXECUTE FUNCTION system.trg_protect_sentinel_id('empl_id');

DROP TRIGGER IF EXISTS trg_car_delete_protect ON inventory.car_master;
CREATE TRIGGER trg_car_delete_protect
    BEFORE DELETE ON inventory.car_master
    FOR EACH ROW EXECUTE FUNCTION system.trg_protect_sentinel_id('car_id');

DROP TRIGGER IF EXISTS trg_warehouse_delete_protect ON inventory.warehouse;
CREATE TRIGGER trg_warehouse_delete_protect
    BEFORE DELETE ON inventory.warehouse
    FOR EACH ROW EXECUTE FUNCTION system.trg_protect_sentinel_id('ware_id');

DROP TRIGGER IF EXISTS trg_supplier_delete_protect ON purchase.supplier_master;
CREATE TRIGGER trg_supplier_delete_protect
    BEFORE DELETE ON purchase.supplier_master
    FOR EACH ROW EXECUTE FUNCTION system.trg_protect_sentinel_id('supl_id');

DROP TRIGGER IF EXISTS trg_customer_delete_protect ON sales.customer_master;
CREATE TRIGGER trg_customer_delete_protect
    BEFORE DELETE ON sales.customer_master
    FOR EACH ROW EXECUTE FUNCTION system.trg_protect_sentinel_id('cust_id');

DROP TRIGGER IF EXISTS trg_marketing_delete_protect ON sales.marketing_master;
CREATE TRIGGER trg_marketing_delete_protect
    BEFORE DELETE ON sales.marketing_master
    FOR EACH ROW EXECUTE FUNCTION system.trg_protect_sentinel_id('sales_id');

-- 2c. System.Form.Headers: block deleting Module* system screens
CREATE OR REPLACE FUNCTION system.trg_form_headers_delete_protect()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.hdr_code LIKE 'Module%' THEN
        RAISE EXCEPTION 'Cannot delete system module screen %', OLD.hdr_code
            USING ERRCODE = 'P0001';
    END IF;
    RETURN OLD;
END;
$$;

DROP TRIGGER IF EXISTS trg_form_headers_delete_protect ON system.form_headers;
CREATE TRIGGER trg_form_headers_delete_protect
    BEFORE DELETE ON system.form_headers
    FOR EACH ROW EXECUTE FUNCTION system.trg_form_headers_delete_protect();

-- ============================================================================
-- 3. JOURNAL, MATCH & INVENTORY LEDGER INTEGRITY (8 triggers)
-- ============================================================================

-- 3a. Accounting.Journal.Header: Journal.SetGLNo (BEFORE INSERT/UPDATE)
CREATE OR REPLACE FUNCTION accounting.trg_journal_header_set_gl_no()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_hdr TEXT;
BEGIN
    IF TG_OP = 'INSERT'
       OR NEW.doc_no IS DISTINCT FROM OLD.doc_no
       OR NEW.doctype_id IS DISTINCT FROM OLD.doctype_id
       OR NEW.docflow_seq IS DISTINCT FROM OLD.docflow_seq
       OR NEW.doc_revision IS DISTINCT FROM OLD.doc_revision THEN
        SELECT TRIM(doctype_header) INTO v_hdr
        FROM system.flow_document
        WHERE doctype_id = NEW.doctype_id;

        IF v_hdr IS NOT NULL AND COALESCE(TRIM(NEW.doc_no), '') <> '' THEN
            IF TG_OP = 'UPDATE' OR COALESCE(TRIM(NEW.gl_no), '') = '' THEN
                NEW.gl_no := v_hdr || '-' || RTRIM(NEW.doc_no) || '-'
                          || COALESCE(NEW.docflow_seq, 0)::TEXT || '-'
                          || COALESCE(NEW.doc_revision, 0)::TEXT;
            END IF;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_journal_header_set_gl_no ON accounting.journal_header;
CREATE TRIGGER trg_journal_header_set_gl_no
    BEFORE INSERT OR UPDATE ON accounting.journal_header
    FOR EACH ROW EXECUTE FUNCTION accounting.trg_journal_header_set_gl_no();

-- 3b. Accounting.Journal.Header: Journal.Header.CascadeDelete (BEFORE DELETE)
CREATE OR REPLACE FUNCTION accounting.trg_journal_header_cascade_delete()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF COALESCE(OLD.gl_checked, FALSE) = TRUE THEN
        RAISE EXCEPTION 'Cannot delete checked journal header (hdr_id=%)', OLD.hdr_id
            USING ERRCODE = 'P0001';
    END IF;
    DELETE FROM accounting.journal_detail WHERE hdr_id = OLD.hdr_id;
    RETURN OLD;
END;
$$;

DROP TRIGGER IF EXISTS trg_journal_header_cascade_delete ON accounting.journal_header;
CREATE TRIGGER trg_journal_header_cascade_delete
    BEFORE DELETE ON accounting.journal_header
    FOR EACH ROW EXECUTE FUNCTION accounting.trg_journal_header_cascade_delete();

-- 3c. Accounting.Journal.Detail: Journal.Detail.InsertData (BEFORE INSERT)
CREATE OR REPLACE FUNCTION accounting.trg_journal_detail_insert_data()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_gl_date   DATE;
    v_gl_period SMALLINT;
BEGIN
    SELECT gl_date, gl_period INTO v_gl_date, v_gl_period
    FROM accounting.journal_header
    WHERE hdr_id = NEW.hdr_id;

    IF NEW.trans_date IS NULL THEN
        NEW.trans_date := v_gl_date;
    END IF;
    IF NEW.trans_period IS NULL THEN
        NEW.trans_period := v_gl_period;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_journal_detail_insert_data ON accounting.journal_detail;
CREATE TRIGGER trg_journal_detail_insert_data
    BEFORE INSERT ON accounting.journal_detail
    FOR EACH ROW EXECUTE FUNCTION accounting.trg_journal_detail_insert_data();

-- 3d. Accounting.Journal.Detail: Journal.Detail.CascadeDelete (BEFORE DELETE guard + AFTER DELETE match cleanup)
CREATE OR REPLACE FUNCTION accounting.trg_journal_detail_delete_guard()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_checked BOOLEAN;
BEGIN
    SELECT COALESCE(gl_checked, FALSE) INTO v_checked
    FROM accounting.journal_header
    WHERE hdr_id = OLD.hdr_id;

    IF COALESCE(v_checked, FALSE) = TRUE THEN
        RAISE EXCEPTION 'Cannot delete line of checked journal (hdr_id=%, gl_id=%)', OLD.hdr_id, OLD.gl_id
            USING ERRCODE = 'P0001';
    END IF;
    RETURN OLD;
END;
$$;

CREATE OR REPLACE FUNCTION accounting.trg_journal_detail_cascade_delete()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    DELETE FROM accounting.journal_match
    WHERE gl_id = OLD.gl_id OR gl_matchid = OLD.gl_id;
    RETURN OLD;
END;
$$;

DROP TRIGGER IF EXISTS trg_journal_detail_delete_guard ON accounting.journal_detail;
CREATE TRIGGER trg_journal_detail_delete_guard
    BEFORE DELETE ON accounting.journal_detail
    FOR EACH ROW EXECUTE FUNCTION accounting.trg_journal_detail_delete_guard();

DROP TRIGGER IF EXISTS trg_journal_detail_cascade_delete ON accounting.journal_detail;
CREATE TRIGGER trg_journal_detail_cascade_delete
    AFTER DELETE ON accounting.journal_detail
    FOR EACH ROW EXECUTE FUNCTION accounting.trg_journal_detail_cascade_delete();

-- 3e. Accounting.Journal.Match: Journal.Match.InsertData (BEFORE INSERT)
CREATE OR REPLACE FUNCTION accounting.trg_journal_match_insert_data()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_acc_no     VARCHAR(20);
    v_trans_date DATE;
BEGIN
    SELECT acc_no, trans_date INTO v_acc_no, v_trans_date
    FROM accounting.journal_detail
    WHERE gl_id = NEW.gl_matchid;

    IF NEW.macc_no IS NULL THEN
        NEW.macc_no := v_acc_no;
    END IF;
    IF NEW.mtrans_date IS NULL THEN
        NEW.mtrans_date := v_trans_date;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_journal_match_insert_data ON accounting.journal_match;
CREATE TRIGGER trg_journal_match_insert_data
    BEFORE INSERT ON accounting.journal_match
    FOR EACH ROW EXECUTE FUNCTION accounting.trg_journal_match_insert_data();

-- 3f. Accounting.Journal.Match: Journal.Match.Calculate (AFTER INSERT/DELETE/UPDATE)
CREATE OR REPLACE FUNCTION accounting.trg_journal_match_calculate()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_target_gl_id INT;
    v_sum_val      NUMERIC(19,4);
    v_sum_fval     NUMERIC(19,4);
    v_paid_date    DATE;
BEGIN
    v_target_gl_id := CASE WHEN TG_OP = 'DELETE' THEN OLD.gl_id ELSE NEW.gl_id END;

    SELECT COALESCE(SUM(m.gl_value), 0),
           COALESCE(SUM(m.gl_fvalue), 0),
           MAX(d.trans_date)
      INTO v_sum_val, v_sum_fval, v_paid_date
    FROM accounting.journal_match m
    LEFT JOIN accounting.journal_detail d ON d.gl_id = m.gl_matchid
    WHERE m.gl_id = v_target_gl_id;

    UPDATE accounting.journal_detail
       SET gl_match   = COALESCE(v_sum_val, 0),
           gl_fmatch  = COALESCE(v_sum_fval, 0),
           trans_paid = v_paid_date
     WHERE gl_id = v_target_gl_id;

    IF TG_OP = 'UPDATE' AND OLD.gl_id IS DISTINCT FROM NEW.gl_id THEN
        SELECT COALESCE(SUM(m.gl_value), 0),
               COALESCE(SUM(m.gl_fvalue), 0),
               MAX(d.trans_date)
          INTO v_sum_val, v_sum_fval, v_paid_date
        FROM accounting.journal_match m
        LEFT JOIN accounting.journal_detail d ON d.gl_id = m.gl_matchid
        WHERE m.gl_id = OLD.gl_id;

        UPDATE accounting.journal_detail
           SET gl_match   = COALESCE(v_sum_val, 0),
               gl_fmatch  = COALESCE(v_sum_fval, 0),
               trans_paid = v_paid_date
         WHERE gl_id = OLD.gl_id;
    END IF;

    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_journal_match_calculate ON accounting.journal_match;
CREATE TRIGGER trg_journal_match_calculate
    AFTER INSERT OR UPDATE OR DELETE ON accounting.journal_match
    FOR EACH ROW EXECUTE FUNCTION accounting.trg_journal_match_calculate();

-- 3g. Inventory.Journal: Inventory.Journal.UpdateGlperiod (BEFORE INSERT)
CREATE OR REPLACE FUNCTION inventory.trg_journal_set_gl_period()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF NEW.gl_period IS NULL AND NEW.trans_date IS NOT NULL THEN
        NEW.gl_period := (EXTRACT(YEAR FROM NEW.trans_date)::INT * 12)
                       + EXTRACT(MONTH FROM NEW.trans_date)::INT;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_inventory_journal_set_gl_period ON inventory.journal;
CREATE TRIGGER trg_inventory_journal_set_gl_period
    BEFORE INSERT ON inventory.journal
    FOR EACH ROW EXECUTE FUNCTION inventory.trg_journal_set_gl_period();

-- ============================================================================
-- 4. MASTER AUTO-CODE, COA HIERARCHY & SUBCODE CASCADE SYNC (10 triggers)
-- ============================================================================

-- 4a. Accounting.COA: COA_UpdateChild (propagate parent flags to child accounts)
CREATE OR REPLACE FUNCTION accounting.trg_coa_update_child()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF pg_trigger_depth() > 1 THEN
        RETURN NEW;
    END IF;
    IF COALESCE(NEW.acc_journal, TRUE) = FALSE AND COALESCE(TRIM(NEW.acc_no), '') <> '' THEN
        UPDATE accounting.coa b
           SET acc_pl       = NEW.acc_pl,
               acc_bs       = NEW.acc_bs,
               acc_group    = NEW.acc_group,
               acc_nature   = NEW.acc_nature,
               acc_cf       = NEW.acc_cf,
               acc_cfnature = NEW.acc_cfnature
         WHERE b.acc_no LIKE RTRIM(NEW.acc_no) || '%'
           AND b.acc_no <> NEW.acc_no;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_coa_update_child ON accounting.coa;
CREATE TRIGGER trg_coa_update_child
    AFTER INSERT OR UPDATE ON accounting.coa
    FOR EACH ROW EXECUTE FUNCTION accounting.trg_coa_update_child();

-- 4b. Accounting.Group: Group.CascadeUpdate
CREATE OR REPLACE FUNCTION accounting.trg_group_cascade_update()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF NEW.group_idx IS DISTINCT FROM OLD.group_idx
       AND NEW.group_category = 'Account Group' THEN
        UPDATE accounting.coa
           SET acc_group = NEW.group_idx
         WHERE acc_group = OLD.group_idx;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_group_cascade_update ON accounting."group";
CREATE TRIGGER trg_group_cascade_update
    AFTER UPDATE ON accounting."group"
    FOR EACH ROW EXECUTE FUNCTION accounting.trg_group_cascade_update();

-- 4c. Shared helper for all 6 Cascade_SubCode triggers -> accounting.subcode_item
CREATE OR REPLACE FUNCTION accounting.sync_subcode_item(
    p_group_name TEXT,
    p_cc_id      SMALLINT,
    p_subcode    TEXT,
    p_desc       TEXT,
    p_loc_id     SMALLINT,
    p_link_id    INT,
    p_is_delete  BOOLEAN
)
RETURNS VOID
LANGUAGE plpgsql
AS $$
DECLARE
    v_group_id INT;
BEGIN
    SELECT group_id INTO v_group_id
    FROM accounting.subcode_group
    WHERE group_name = p_group_name
    LIMIT 1;

    IF v_group_id IS NULL THEN
        RETURN;
    END IF;

    IF p_is_delete THEN
        DELETE FROM accounting.subcode_item
        WHERE group_id = v_group_id AND loc_linkid = p_link_id;
        RETURN;
    END IF;

    UPDATE accounting.subcode_item
       SET gl_subcode   = p_subcode,
           subcode_desc = COALESCE(p_desc, ''),
           cc_id        = p_cc_id,
           loc_id       = COALESCE(p_loc_id, loc_id)
     WHERE group_id = v_group_id AND loc_linkid = p_link_id;

    IF NOT FOUND THEN
        INSERT INTO accounting.subcode_item (group_id, gl_subcode, subcode_desc, cc_id, loc_id, loc_linkid)
        VALUES (v_group_id, p_subcode, COALESCE(p_desc, ''), p_cc_id, p_loc_id, p_link_id);
    END IF;
END;
$$;

-- Employee.Master.Cascade_NIP
CREATE OR REPLACE FUNCTION hr.trg_employee_cascade_subcode()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM accounting.sync_subcode_item('Employee', 1::SMALLINT, NULL, NULL, NULL, OLD.empl_id, TRUE);
        RETURN OLD;
    END IF;
    PERFORM accounting.sync_subcode_item('Employee', 1::SMALLINT, NEW.empl_no, NEW.empl_name, NULL, NEW.empl_id, FALSE);
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_employee_cascade_subcode ON hr.employee_master;
CREATE TRIGGER trg_employee_cascade_subcode
    AFTER INSERT OR UPDATE OR DELETE ON hr.employee_master
    FOR EACH ROW EXECUTE FUNCTION hr.trg_employee_cascade_subcode();

-- Car.Master.Cascade_SubCode
CREATE OR REPLACE FUNCTION inventory.trg_car_cascade_subcode()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM accounting.sync_subcode_item('Vehicles', COALESCE(OLD.cc_id, 1)::SMALLINT, NULL, NULL, 2::SMALLINT, OLD.car_id, TRUE);
        RETURN OLD;
    END IF;
    PERFORM accounting.sync_subcode_item('Vehicles', COALESCE(NEW.cc_id, 1)::SMALLINT, NEW.car_no, NEW.car_desc, 2::SMALLINT, NEW.car_id, FALSE);
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_car_cascade_subcode ON inventory.car_master;
CREATE TRIGGER trg_car_cascade_subcode
    AFTER INSERT OR UPDATE OR DELETE ON inventory.car_master
    FOR EACH ROW EXECUTE FUNCTION inventory.trg_car_cascade_subcode();

-- Warehouse.Cascade_SubCode
CREATE OR REPLACE FUNCTION inventory.trg_warehouse_cascade_subcode()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM accounting.sync_subcode_item('Warehouse', COALESCE(OLD.cc_id, 1)::SMALLINT, NULL, NULL, 1::SMALLINT, OLD.ware_id, TRUE);
        RETURN OLD;
    END IF;
    PERFORM accounting.sync_subcode_item('Warehouse', COALESCE(NEW.cc_id, 1)::SMALLINT, NEW.ware_no, NEW.ware_desc, 1::SMALLINT, NEW.ware_id, FALSE);
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_warehouse_cascade_subcode ON inventory.warehouse;
CREATE TRIGGER trg_warehouse_cascade_subcode
    AFTER INSERT OR UPDATE OR DELETE ON inventory.warehouse
    FOR EACH ROW EXECUTE FUNCTION inventory.trg_warehouse_cascade_subcode();

-- Supplier.Master.Cascade_SubCode
CREATE OR REPLACE FUNCTION purchase.trg_supplier_cascade_subcode()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM accounting.sync_subcode_item('Supplier', COALESCE(OLD.cc_id, 1)::SMALLINT, NULL, NULL, NULL, OLD.supl_id, TRUE);
        RETURN OLD;
    END IF;
    PERFORM accounting.sync_subcode_item('Supplier', COALESCE(NEW.cc_id, 1)::SMALLINT, NEW.supl_no, NEW.supl_desc, NULL, NEW.supl_id, FALSE);
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_supplier_cascade_subcode ON purchase.supplier_master;
CREATE TRIGGER trg_supplier_cascade_subcode
    AFTER INSERT OR UPDATE OR DELETE ON purchase.supplier_master
    FOR EACH ROW EXECUTE FUNCTION purchase.trg_supplier_cascade_subcode();

-- Customer.Master.Cascade_SubCode
CREATE OR REPLACE FUNCTION sales.trg_customer_cascade_subcode()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM accounting.sync_subcode_item('Customer', COALESCE(OLD.cc_id, 1)::SMALLINT, NULL, NULL, 3::SMALLINT, OLD.cust_id, TRUE);
        RETURN OLD;
    END IF;
    PERFORM accounting.sync_subcode_item('Customer', COALESCE(NEW.cc_id, 1)::SMALLINT, NEW.cust_no, NEW.cust_desc, 3::SMALLINT, NEW.cust_id, FALSE);
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_customer_cascade_subcode ON sales.customer_master;
CREATE TRIGGER trg_customer_cascade_subcode
    AFTER INSERT OR UPDATE OR DELETE ON sales.customer_master
    FOR EACH ROW EXECUTE FUNCTION sales.trg_customer_cascade_subcode();

-- Marketing.Master.Cascade_SubCode
CREATE OR REPLACE FUNCTION sales.trg_marketing_cascade_subcode()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM accounting.sync_subcode_item('Marketing', COALESCE(OLD.cc_id, 1)::SMALLINT, NULL, NULL, 4::SMALLINT, OLD.sales_id, TRUE);
        RETURN OLD;
    END IF;
    PERFORM accounting.sync_subcode_item('Marketing', COALESCE(NEW.cc_id, 1)::SMALLINT, NEW.sales_no, NEW.sales_desc, 4::SMALLINT, NEW.sales_id, FALSE);
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_marketing_cascade_subcode ON sales.marketing_master;
CREATE TRIGGER trg_marketing_cascade_subcode
    AFTER INSERT OR UPDATE OR DELETE ON sales.marketing_master
    FOR EACH ROW EXECUTE FUNCTION sales.trg_marketing_cascade_subcode();

-- 4d. Car.Master.Set_CarNo & Supplier.Master.AutoCodeDesc (auto-code when blank)
CREATE OR REPLACE FUNCTION inventory.trg_car_set_no()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    v_next INT;
BEGIN
    IF COALESCE(TRIM(NEW.car_no), '') = '' THEN
        SELECT COALESCE(MAX(NULLIF(REGEXP_REPLACE(RIGHT(car_no, 3), '[^0-9]', '', 'g'), '')::INT), 0) + 1
          INTO v_next
        FROM inventory.car_master
        WHERE car_no LIKE 'CAR%';
        NEW.car_no := 'CAR' || LPAD(v_next::TEXT, 3, '0');
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_car_set_no ON inventory.car_master;
CREATE TRIGGER trg_car_set_no
    BEFORE INSERT ON inventory.car_master
    FOR EACH ROW EXECUTE FUNCTION inventory.trg_car_set_no();

CREATE OR REPLACE FUNCTION purchase.trg_supplier_auto_code()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    v_next INT;
BEGIN
    IF COALESCE(TRIM(NEW.supl_no), '') = '' THEN
        SELECT COALESCE(MAX(NULLIF(REGEXP_REPLACE(RIGHT(supl_no, 5), '[^0-9]', '', 'g'), '')::INT), 0) + 1
          INTO v_next
        FROM purchase.supplier_master
        WHERE supl_no LIKE 'SUPP-%';
        NEW.supl_no := 'SUPP-' || LPAD(v_next::TEXT, 5, '0');
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_supplier_auto_code ON purchase.supplier_master;
CREATE TRIGGER trg_supplier_auto_code
    BEFORE INSERT ON purchase.supplier_master
    FOR EACH ROW EXECUTE FUNCTION purchase.trg_supplier_auto_code();

-- ============================================================================
-- 5. SYSTEM.FLOW_DOCUMENT DEFAULT STATES (Flow.Document.Default)
-- ============================================================================

CREATE OR REPLACE FUNCTION system.trg_flow_document_default_states()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO system.flow_state (doctype_id, docflow_seq, flow_state, state_readwrite, state_visible)
    VALUES
        (NEW.doctype_id, 0,   'New Entry',               'All',  'All'),
        (NEW.doctype_id, 1,   'Documented',              'All',  'All'),
        (NEW.doctype_id, 2,   'Approved',                'None', 'All'),
        (NEW.doctype_id, 3,   'Need Further Assessment', 'None', 'All'),
        (NEW.doctype_id, 4,   'Document Canceled',       'None', 'All'),
        (NEW.doctype_id, 5,   'Received',                'None', 'All'),
        (NEW.doctype_id, 6,   'Finished',                'None', 'All'),
        (NEW.doctype_id, 10,  'Posted',                  'None', 'All'),
        (NEW.doctype_id, 255, 'Void',                    'None', 'General')
    ON CONFLICT DO NOTHING;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_flow_document_default_states ON system.flow_document;
CREATE TRIGGER trg_flow_document_default_states
    AFTER INSERT ON system.flow_document
    FOR EACH ROW EXECUTE FUNCTION system.trg_flow_document_default_states();

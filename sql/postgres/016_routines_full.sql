-- ============================================================================
-- 016_routines_full.sql — Full Business Logic for All 8 DocFlow GL Posting
-- Procedures and 4 Accounting Generator Routines (PostgreSQL 16)
-- ============================================================================

-- Ensure standard COA & Accounting.Map accounts exist idempotently for posting
INSERT INTO accounting.coa (acc_id, acc_no, acc_name, acc_group, acc_journal, acc_bs, acc_pl, acc_enable)
VALUES
    (7,  '1101',    'Kas Kecil / AR Default',     1, TRUE, TRUE,  FALSE, TRUE),
    (8,  '111.99',  'Bank Clearing / Suspense',   1, TRUE, TRUE,  FALSE, TRUE),
    (9,  '115.01',  'VAT In (PPN Masukan)',       1, TRUE, TRUE,  FALSE, TRUE),
    (10, '212.01',  'VAT Out (PPN Keluaran)',     2, TRUE, TRUE,  FALSE, TRUE),
    (11, '213.01',  'PPh 23 Payable',             2, TRUE, TRUE,  FALSE, TRUE),
    (12, '4101.01', 'Sales Revenue Default',      4, TRUE, FALSE, TRUE,  TRUE),
    (13, '412.01',  'Sales Return',               4, TRUE, FALSE, TRUE,  TRUE),
    (14, '710.09',  'Opening / Rounding Offset',  7, TRUE, FALSE, TRUE,  TRUE)
ON CONFLICT (acc_id) DO NOTHING;

SELECT setval(pg_get_serial_sequence('accounting.coa', 'acc_id'), COALESCE((SELECT MAX(acc_id) FROM accounting.coa), 1));

INSERT INTO accounting.map (rec_id, map_group, map_remark, acc_no)
VALUES
    (3,   'AP',     'Accounts Payable Trade',  '211.01'),
    (4,   'Cheque', 'Cheque Receivable',       '111.99'),
    (7,   'FA',     'Fixed Asset AP',          '211.01'),
    (31,  'Tax',    'VAT In (PPN Masukan)',    '115.01'),
    (32,  'Tax',    'VAT Out (PPN Keluaran)',  '212.01'),
    (33,  'Tax',    'PPh 23',                  '213.01'),
    (51,  'AR',     'Accounts Receivable',     '112.01'),
    (201, 'Sales',  'Sales Revenue',           '411.01'),
    (251, 'Sales',  'Sales Return',            '412.01')
ON CONFLICT (rec_id) DO NOTHING;

-- ============================================================================
-- 1. ACCOUNTING GENERATOR ROUTINES (4 Full Implementations)
-- ============================================================================

-- 1a. Accounting.Journal.Even — Balances any residual rounding difference on a journal header
CREATE OR REPLACE FUNCTION accounting.journal_even(p_doc_id INT)
RETURNS TABLE (action TEXT)
LANGUAGE plpgsql
AS $$
DECLARE
    v_diff NUMERIC(19,4);
    v_cc   SMALLINT := 1;
    v_idx  SMALLINT := 1;
BEGIN
    SELECT COALESCE(SUM(gl_value), 0), COALESCE(MAX(cc_id), 1), COALESCE(MAX(gl_idx), 0) + 1
      INTO v_diff, v_cc, v_idx
    FROM accounting.journal_detail
    WHERE hdr_id = p_doc_id;

    IF v_diff <> 0 THEN
        INSERT INTO accounting.journal_detail
            (hdr_id, gl_idx, acc_no, gl_currency, gl_subcode, gl_remark, gl_value, gl_fvalue, cc_id)
        VALUES
            (p_doc_id, v_idx, '710.09', accounting.defaultcurrency(), '', 'Journal rounding offset', -v_diff, 0, v_cc);
    END IF;

    RETURN QUERY SELECT 'REFRESHFORM();'::TEXT;
END;
$$;

-- 1b. Accounting.BI.FS.Report.Generate — Populates accounting.bi_report for a period & cost center
DROP FUNCTION IF EXISTS accounting.bi_fs_report_generate(INT);
CREATE OR REPLACE FUNCTION accounting.bi_fs_report_generate(
    p_glperiod INT DEFAULT NULL,
    p_ccid     INT DEFAULT 1
)
RETURNS TABLE (action TEXT)
LANGUAGE plpgsql
AS $$
DECLARE
    v_period INT := COALESCE(
        p_glperiod,
        (EXTRACT(YEAR FROM NOW() AT TIME ZONE 'Asia/Jakarta')::INT * 12)
        + EXTRACT(MONTH FROM NOW() AT TIME ZONE 'Asia/Jakarta')::INT
    );
    v_cc SMALLINT := COALESCE(p_ccid, 1)::SMALLINT;
BEGIN
    DELETE FROM accounting.bi_report
    WHERE trans_period = v_period AND cc_id = v_cc;

    INSERT INTO accounting.bi_report (acc_no, trans_value, trans_period, cc_id)
    SELECT acc_no, gl_value, v_period, v_cc
    FROM accounting.temp_balance_sheet_m2m(v_period, v_cc::INT)
    WHERE gl_value <> 0
    UNION ALL
    SELECT acc_no, gl_value, v_period, v_cc
    FROM accounting.temp_profit_loss(v_period, FALSE)
    WHERE gl_value <> 0;

    RETURN QUERY SELECT 'REFRESHFORM();'::TEXT;
END;
$$;

-- 1c. Accounting.FA.Depr.Generate — Generates monthly straight-line depreciation lines
CREATE OR REPLACE FUNCTION accounting.fa_depr_generate(p_doc_id INT)
RETURNS TABLE (action TEXT)
LANGUAGE plpgsql
AS $$
DECLARE
    v_date  DATE;
    v_cc    SMALLINT;
    v_total NUMERIC(19,4) := 0;
BEGIN
    SELECT doc_date, cc_id
      INTO v_date, v_cc
    FROM accounting.fa_depr_header
    WHERE doc_id = p_doc_id AND docflow_seq IN (0, 1);

    IF v_date IS NOT NULL THEN
        DELETE FROM accounting.fa_depr_detail WHERE doc_id = p_doc_id;

        INSERT INTO accounting.fa_depr_detail (doc_id, trans_idx, fa_doc_id, fa_doc_no, fa_depr)
        SELECT p_doc_id,
               ROW_NUMBER() OVER (ORDER BY a.doc_no)::SMALLINT,
               a.doc_id,
               LEFT(COALESCE(a.doc_no, ''), 15),
               ROUND((a.fa_purcvalue / b.class_age) / 12.0, 0)
        FROM accounting.fa_asset a
        INNER JOIN accounting.fa_class b ON a.class_id = b.class_id
        WHERE a.cc_id = v_cc
          AND a.fa_bookvalue > 0
          AND b.class_age > 0
          AND a.fa_actdate IS NOT NULL
          AND a.fa_actdate <= v_date
          AND ((EXTRACT(YEAR FROM v_date)::INT - EXTRACT(YEAR FROM a.fa_actdate)::INT) * 12
               + (EXTRACT(MONTH FROM v_date)::INT - EXTRACT(MONTH FROM a.fa_actdate)::INT))
              < (12 * a.fa_expireage);

        SELECT COALESCE(SUM(fa_depr), 0) INTO v_total
        FROM accounting.fa_depr_detail
        WHERE doc_id = p_doc_id;

        UPDATE accounting.fa_depr_header
           SET doc_total = v_total
         WHERE doc_id = p_doc_id;
    END IF;

    RETURN QUERY SELECT 'REFRESHFORM();'::TEXT;
END;
$$;

-- 1d. Accounting.Ci.Co.Callback.Generate — Full 7-arg bank callback generator (DB -> Cash Out, CR -> Cash In)
CREATE OR REPLACE FUNCTION accounting.ci_co_callback_generate_full(
    p_call_id      INT,
    p_date         DATE,
    p_call_type    TEXT,
    p_value        NUMERIC(19,4),
    p_cc_id        INT,
    p_call_note    TEXT,
    p_call_account TEXT
)
RETURNS TABLE (action TEXT)
LANGUAGE plpgsql
AS $$
DECLARE
    v_co_seq   SMALLINT;
    v_ci_seq   SMALLINT;
    v_acc_no   VARCHAR(10);
    v_new_id   INT;
BEGIN
    SELECT a.docflow_seq INTO v_ci_seq
    FROM accounting.cash_in_header a
    INNER JOIN accounting.cash_callback b ON a.doc_id = b.ci_id
    WHERE b.call_id = p_call_id;

    SELECT a.docflow_seq INTO v_co_seq
    FROM accounting.cash_out_header a
    INNER JOIN accounting.cash_callback b ON a.doc_id = b.co_id
    WHERE b.call_id = p_call_id;

    SELECT acc_no INTO v_acc_no
    FROM accounting.coa
    WHERE acc_bank = p_call_account
    LIMIT 1;
    v_acc_no := COALESCE(v_acc_no, '111.01');

    IF UPPER(TRIM(COALESCE(p_call_type, ''))) = 'DB' THEN
        IF v_co_seq IS NOT NULL AND v_co_seq <> 255 THEN
            RAISE EXCEPTION 'Document sebelumnya harus di void terlebih dahulu' USING ERRCODE = 'P0001';
        END IF;

        INSERT INTO accounting.cash_out_header
            (doctype_id, docflow_seq, cc_id, doc_extern, doc_date, acc_no, gl_subcode,
             doc_currency, doc_currate, cheque_no, doc_cashier, doc_recipient,
             doc_remark, doc_aptotal, doc_transtotal, doc_reconcile)
        VALUES
            (3, 0, COALESCE(p_cc_id, 1)::SMALLINT, '', COALESCE(p_date, CURRENT_DATE), v_acc_no, '',
             'IDR', 1, '', '', '',
             COALESCE(p_call_note, ''), 0, COALESCE(p_value, 0), FALSE)
        RETURNING doc_id INTO v_new_id;

        INSERT INTO accounting.cash_out_detail
            (doc_id, trans_idx, acc_no, trans_remark, trans_value, trans_payment, trans_currency, trans_currate)
        VALUES
            (v_new_id, 1, '111.99', COALESCE(p_call_note, ''), COALESCE(p_value, 0), FALSE, 'IDR', 1);

        UPDATE accounting.cash_callback SET co_id = v_new_id WHERE call_id = p_call_id;
        RETURN QUERY SELECT format('OPENFORM(''Form.Accounting.Cash.Out'',%s);', v_new_id);
        RETURN;
    ELSIF UPPER(TRIM(COALESCE(p_call_type, ''))) = 'CR' THEN
        IF v_ci_seq IS NOT NULL AND v_ci_seq <> 255 THEN
            RAISE EXCEPTION 'Document sebelumnya harus di void terlebih dahulu' USING ERRCODE = 'P0001';
        END IF;

        INSERT INTO accounting.cash_in_header
            (doctype_id, docflow_seq, cc_id, doc_date, acc_no, gl_subcode,
             doc_currency, doc_currate, doc_remark, doc_artotal, doc_transtotal)
        VALUES
            (2, 0, COALESCE(p_cc_id, 1)::SMALLINT, COALESCE(p_date, CURRENT_DATE), v_acc_no, '',
             'IDR', 1, COALESCE(p_call_note, ''), 0, COALESCE(p_value, 0))
        RETURNING doc_id INTO v_new_id;

        INSERT INTO accounting.cash_in_detail
            (doc_id, trans_idx, acc_no, trans_remark, trans_value, trans_payment, trans_currency, trans_currate)
        VALUES
            (v_new_id, 1, '111.99', COALESCE(p_call_note, ''), COALESCE(p_value, 0), FALSE, 'IDR', 1);

        UPDATE accounting.cash_callback SET ci_id = v_new_id WHERE call_id = p_call_id;
        RETURN QUERY SELECT format('OPENFORM(''Form.Accounting.Cash.In'',%s);', v_new_id);
        RETURN;
    END IF;

    RETURN QUERY SELECT 'REFRESHFORM();'::TEXT;
END;
$$;

-- ============================================================================
-- 2. ALL 8 DOCFLOW GL POSTING ROUTINES (Double-Entry Balanced Journals)
-- ============================================================================

-- 2a. System.DocFlow.BB.Journal (doctype_id = 1: Beginning Balance)
CREATE OR REPLACE FUNCTION system.docflow_bb_journal(p_doc_id INT)
RETURNS INT
LANGUAGE plpgsql
AS $$
DECLARE
    v_gl_id  INT;
    v_offset NUMERIC(19,4);
BEGIN
    DELETE FROM accounting.journal_header WHERE doctype_id = 1 AND doc_id = p_doc_id;
    IF EXISTS (SELECT 1 FROM accounting.journal_header WHERE doctype_id = 1 AND doc_id = p_doc_id) THEN
        RETURN 1;
    END IF;

    INSERT INTO accounting.journal_header (doc_id, doctype_id, cc_id, doc_no, docflow_seq, gl_date)
    SELECT b.doc_id, b.doctype_id, b.cc_id, b.doc_no, b.docflow_seq, b.doc_date
    FROM accounting.beginning_header b
    WHERE b.doc_id = p_doc_id
    RETURNING hdr_id INTO v_gl_id;

    IF v_gl_id IS NULL THEN
        RETURN 1;
    END IF;

    INSERT INTO accounting.journal_detail
        (hdr_id, gl_idx, acc_no, gl_currency, gl_subcode, gl_remark, gl_value, gl_fvalue, cc_id)
    SELECT v_gl_id, a.trans_idx, a.acc_no, COALESCE(a.trans_currency, 'IDR'),
           COALESCE(a.gl_subcode, ''), 'Beginning Balance',
           COALESCE(a.trans_value, 0), COALESCE(a.trans_fvalue, 0), b.cc_id
    FROM accounting.beginning_detail a
    INNER JOIN accounting.beginning_header b ON a.doc_id = b.doc_id
    WHERE b.doc_id = p_doc_id;

    SELECT -COALESCE(SUM(gl_value), 0) INTO v_offset
    FROM accounting.journal_detail
    WHERE hdr_id = v_gl_id;

    IF v_offset <> 0 THEN
        INSERT INTO accounting.journal_detail
            (hdr_id, gl_idx, acc_no, gl_currency, gl_subcode, gl_remark, gl_value, gl_fvalue, cc_id)
        VALUES
            (v_gl_id, 1, '710.09', 'IDR', '', 'Beg. Balance', v_offset, 0, 1);
    END IF;

    RETURN 0;
END;
$$;

-- 2b. System.DocFlow.CG.Lock (doctype_id = 10: Lock period transactions to seq 11)
CREATE OR REPLACE FUNCTION system.docflow_cg_lock(p_doc_id INT)
RETURNS INT
LANGUAGE plpgsql
AS $$
DECLARE
    v_period INT;
    v_cc     SMALLINT;
BEGIN
    SELECT cc_id, (doc_year * 12 + doc_month)
      INTO v_cc, v_period
    FROM accounting.cogs_header
    WHERE doc_id = p_doc_id;

    IF v_period IS NULL THEN
        RAISE EXCEPTION 'Cannot lock current COGS document (doc_id=%)', p_doc_id USING ERRCODE = 'P0001';
    END IF;

    UPDATE sales.invoice_header
       SET docflow_seq = 11
     WHERE docflow_seq = 10
       AND (EXTRACT(YEAR FROM doc_date)::INT * 12 + EXTRACT(MONTH FROM doc_date)::INT) = v_period
       AND cc_id = v_cc;

    UPDATE sales.return_header
       SET docflow_seq = 11
     WHERE docflow_seq = 10
       AND (EXTRACT(YEAR FROM doc_date)::INT * 12 + EXTRACT(MONTH FROM doc_date)::INT) = v_period
       AND cc_id = v_cc;

    UPDATE inventory.take_header
       SET docflow_seq = 11
     WHERE docflow_seq = 10
       AND (EXTRACT(YEAR FROM doc_date)::INT * 12 + EXTRACT(MONTH FROM doc_date)::INT) = v_period
       AND cc_id = v_cc;

    RETURN 0;
END;
$$;

-- 2c. System.DocFlow.SI.Journal.10 (Sales Invoice -> AR/Cash Debit, Revenue & VAT Credit)
CREATE OR REPLACE FUNCTION system.docflow_si_journal_10(p_doc_id INT)
RETURNS INT
LANGUAGE plpgsql
AS $$
DECLARE
    v_hdr       RECORD;
    v_hdr_id    INT;
    v_idx       SMALLINT := 0;
    v_ar_val    NUMERIC(19,4);
    v_ar_fval   NUMERIC(19,4);
    v_rev_val   NUMERIC(19,4);
    v_vat_val   NUMERIC(19,4);
    v_remark    TEXT;
    v_acc_ar    VARCHAR(10);
    v_acc_rev   VARCHAR(10);
    v_acc_vat   VARCHAR(10);
BEGIN
    DELETE FROM accounting.journal_header WHERE doctype_id IN (33, 35) AND doc_id = p_doc_id AND docflow_seq = 10;
    IF EXISTS (SELECT 1 FROM accounting.journal_header WHERE doctype_id IN (33, 35) AND doc_id = p_doc_id AND docflow_seq = 10) THEN
        RETURN 1;
    END IF;

    SELECT a.*, COALESCE(x.cust_no, '') AS cust_no, COALESCE(x.cust_desc, '') AS cust_desc
      INTO v_hdr
    FROM sales.invoice_header a
    LEFT JOIN sales.customer_master x ON x.cust_id = a.cust_id
    WHERE a.doc_id = p_doc_id;

    IF NOT FOUND THEN
        RETURN 1;
    END IF;

    v_remark  := COALESCE(v_hdr.doc_desc, '') || ': ' || COALESCE(v_hdr.cust_desc, '');
    v_ar_val  := ROUND(COALESCE(v_hdr.doc_grandtotal, 0) * COALESCE(v_hdr.doc_currate, 1), 0);
    v_ar_fval := CASE WHEN v_hdr.doc_currency = accounting.defaultcurrency() THEN 0 ELSE ROUND(COALESCE(v_hdr.doc_grandtotal, 0), 0) END;
    v_rev_val := CASE v_hdr.doc_vattype
                     WHEN 2 THEN ROUND((COALESCE(v_hdr.doc_total, 0) - COALESCE(v_hdr.doc_discvalue, 0)) * 100.0 / NULLIF(100 + COALESCE(v_hdr.doc_vatpercent, 0), 0), 0)
                     ELSE ROUND(COALESCE(v_hdr.doc_total, 0) - COALESCE(v_hdr.doc_discvalue, 0), 0)
                 END;
    v_vat_val := v_ar_val - v_rev_val;

    SELECT COALESCE((SELECT acc_no FROM accounting.map WHERE rec_id = 50 + COALESCE(v_hdr.doc_type, 1)), '1101') INTO v_acc_ar;
    SELECT COALESCE((SELECT acc_no FROM accounting.map WHERE rec_id = 200 + COALESCE(v_hdr.doc_saletype, 1)), '4101.01') INTO v_acc_rev;
    SELECT COALESCE((SELECT acc_no FROM accounting.map WHERE rec_id = 32), '212.01') INTO v_acc_vat;

    INSERT INTO accounting.journal_header
        (cc_id, doctype_id, doc_id, doc_no, gl_extern, docflow_seq, gl_date, gl_duedate, gl_currency, gl_currate)
    VALUES
        (v_hdr.cc_id, v_hdr.doctype_id, v_hdr.doc_id, v_hdr.doc_no, v_hdr.doc_extern, 10,
         v_hdr.doc_date, v_hdr.doc_duedate, v_hdr.doc_currency, v_hdr.doc_currate)
    RETURNING hdr_id INTO v_hdr_id;

    IF v_ar_val <> 0 OR v_ar_fval <> 0 THEN
        v_idx := v_idx + 1;
        INSERT INTO accounting.journal_detail
            (cc_id, hdr_id, gl_idx, acc_no, gl_currency, gl_subcode, gl_remark, gl_value, gl_fvalue)
        VALUES
            (v_hdr.cc_id, v_hdr_id, v_idx, v_acc_ar, v_hdr.doc_currency, v_hdr.cust_no, v_remark, v_ar_val, v_ar_fval);
    END IF;

    IF v_rev_val <> 0 THEN
        v_idx := v_idx + 1;
        INSERT INTO accounting.journal_detail
            (cc_id, hdr_id, gl_idx, acc_no, gl_currency, gl_subcode, gl_remark, gl_value, gl_fvalue)
        VALUES
            (v_hdr.cc_id, v_hdr_id, v_idx, v_acc_rev, accounting.defaultcurrency(), '', v_remark, -v_rev_val, 0);
    END IF;

    IF v_vat_val <> 0 THEN
        v_idx := v_idx + 1;
        INSERT INTO accounting.journal_detail
            (cc_id, hdr_id, gl_idx, acc_no, gl_currency, gl_subcode, gl_remark, gl_value, gl_fvalue)
        VALUES
            (v_hdr.cc_id, v_hdr_id, v_idx, v_acc_vat, accounting.defaultcurrency(), '', v_remark, -v_vat_val, 0);
    END IF;

    IF v_hdr.cc_id = 1 AND COALESCE(TRIM(v_hdr.tax_no), '') <> '' THEN
        UPDATE accounting.vat_regno SET vat_status = 'Issued' WHERE vat_no = v_hdr.tax_no;
    END IF;

    PERFORM accounting.journal_even(v_hdr_id);
    RETURN 0;
END;
$$;

-- 2d. System.DocFlow.SR.Journal.10 (Sales Return -> Return & VAT Debit, AR Credit)
CREATE OR REPLACE FUNCTION system.docflow_sr_journal_10(p_doc_id INT)
RETURNS INT
LANGUAGE plpgsql
AS $$
DECLARE
    v_hdr     RECORD;
    v_hdr_id  INT;
    v_idx     SMALLINT := 0;
    v_ar_val  NUMERIC(19,4);
    v_ar_fval NUMERIC(19,4);
    v_ret_val NUMERIC(19,4);
    v_vat_val NUMERIC(19,4);
    v_remark  TEXT;
    v_acc_ret VARCHAR(10);
    v_acc_vat VARCHAR(10);
    v_acc_ar  VARCHAR(10);
BEGIN
    DELETE FROM accounting.journal_header WHERE doctype_id = 34 AND doc_id = p_doc_id AND docflow_seq = 10;
    IF EXISTS (SELECT 1 FROM accounting.journal_header WHERE doctype_id = 34 AND doc_id = p_doc_id AND docflow_seq = 10) THEN
        RETURN 1;
    END IF;

    SELECT a.*, COALESCE(x.cust_no, '') AS cust_no, COALESCE(x.cust_desc, '') AS cust_desc
      INTO v_hdr
    FROM sales.return_header a
    LEFT JOIN sales.customer_master x ON x.cust_id = a.cust_id
    WHERE a.doc_id = p_doc_id;

    IF NOT FOUND THEN
        RETURN 1;
    END IF;

    v_remark  := COALESCE(v_hdr.doc_desc, '') || ': ' || COALESCE(v_hdr.cust_desc, '');
    v_ar_val  := COALESCE(v_hdr.doc_grandtotal, 0) * COALESCE(v_hdr.doc_currate, 1);
    v_ar_fval := CASE WHEN v_hdr.doc_currency = accounting.defaultcurrency() THEN 0 ELSE COALESCE(v_hdr.doc_grandtotal, 0) END;
    v_ret_val := CASE v_hdr.doc_vattype
                     WHEN 2 THEN (COALESCE(v_hdr.doc_total, 0) - COALESCE(v_hdr.doc_discvalue, 0)) * 100.0 / NULLIF(100 + COALESCE(v_hdr.doc_vatpercent, 0), 0)
                     ELSE COALESCE(v_hdr.doc_total, 0) - COALESCE(v_hdr.doc_discvalue, 0)
                 END;
    v_vat_val := CASE v_hdr.doc_vattype
                     WHEN 1 THEN (COALESCE(v_hdr.doc_total, 0) - COALESCE(v_hdr.doc_discvalue, 0)) * COALESCE(v_hdr.doc_vatpercent, 0) / 100.0
                     WHEN 2 THEN COALESCE(v_hdr.doc_total, 0) * COALESCE(v_hdr.doc_vatpercent, 0) / NULLIF(100 + COALESCE(v_hdr.doc_vatpercent, 0), 0)
                     ELSE 0
                 END;

    SELECT COALESCE((SELECT acc_no FROM accounting.map WHERE rec_id = 250 + COALESCE(v_hdr.doc_saletype, 1)), '412.01') INTO v_acc_ret;
    SELECT COALESCE((SELECT acc_no FROM accounting.map WHERE rec_id = 32), '212.01') INTO v_acc_vat;
    SELECT COALESCE((SELECT acc_no FROM accounting.map WHERE rec_id = 50 + COALESCE(v_hdr.doc_saletype, 1)), '112.01') INTO v_acc_ar;

    INSERT INTO accounting.journal_header
        (cc_id, doctype_id, doc_id, doc_no, gl_extern, docflow_seq, gl_date, gl_currency, gl_currate)
    VALUES
        (v_hdr.cc_id, v_hdr.doctype_id, v_hdr.doc_id, v_hdr.doc_no, v_hdr.doc_extern, 10,
         v_hdr.doc_date, v_hdr.doc_currency, v_hdr.doc_currate)
    RETURNING hdr_id INTO v_hdr_id;

    IF v_ret_val <> 0 THEN
        v_idx := v_idx + 1;
        INSERT INTO accounting.journal_detail (cc_id, hdr_id, gl_idx, acc_no, gl_subcode, gl_remark, gl_value)
        VALUES (v_hdr.cc_id, v_hdr_id, v_idx, v_acc_ret, '', v_remark, v_ret_val);
    END IF;

    IF v_vat_val <> 0 THEN
        v_idx := v_idx + 1;
        INSERT INTO accounting.journal_detail (cc_id, hdr_id, gl_idx, acc_no, gl_subcode, gl_remark, gl_value)
        VALUES (v_hdr.cc_id, v_hdr_id, v_idx, v_acc_vat, '', v_remark, v_vat_val);
    END IF;

    IF v_ar_val <> 0 OR v_ar_fval <> 0 THEN
        v_idx := v_idx + 1;
        INSERT INTO accounting.journal_detail
            (cc_id, hdr_id, gl_idx, acc_no, gl_currency, gl_subcode, gl_remark, gl_value, gl_fvalue)
        VALUES
            (v_hdr.cc_id, v_hdr_id, v_idx, v_acc_ar, v_hdr.doc_currency, v_hdr.cust_no, v_remark, -v_ar_val, v_ar_fval);
    END IF;

    PERFORM accounting.journal_even(v_hdr_id);
    RETURN 0;
END;
$$;

-- 2e. System.DocFlow.PI.Journal (Purchase Invoice -> Inventory & VAT In Debit, AP Credit)
CREATE OR REPLACE FUNCTION system.docflow_pi_journal(p_doc_id INT)
RETURNS INT
LANGUAGE plpgsql
AS $$
DECLARE
    v_hdr     RECORD;
    v_hdr_id  INT;
    v_idx     SMALLINT := 0;
    v_ap_val  NUMERIC(19,4);
    v_ap_fval NUMERIC(19,4);
    v_dpp_val NUMERIC(19,4);
    v_vat_val NUMERIC(19,4);
    v_remark  TEXT;
    v_acc_inv VARCHAR(10);
    v_acc_vat VARCHAR(10);
    v_acc_ap  VARCHAR(10);
BEGIN
    DELETE FROM accounting.journal_header WHERE doctype_id = 23 AND doc_id = p_doc_id;
    IF EXISTS (SELECT 1 FROM accounting.journal_header WHERE doctype_id = 23 AND doc_id = p_doc_id) THEN
        RETURN 1;
    END IF;

    SELECT a.*, COALESCE(x.supl_no, '') AS supl_no, COALESCE(x.supl_desc, '') AS supl_desc
      INTO v_hdr
    FROM purchase.invoice_header a
    LEFT JOIN purchase.supplier_master x ON x.supl_id = a.supl_id
    WHERE a.doc_id = p_doc_id;

    IF NOT FOUND THEN
        RETURN 1;
    END IF;

    v_remark  := COALESCE(v_hdr.doc_desc, '') || ': ' || COALESCE(v_hdr.supl_desc, '');
    v_ap_val  := COALESCE(v_hdr.doc_grandtotal, 0) * COALESCE(v_hdr.doc_currate, 1);
    v_ap_fval := CASE WHEN v_hdr.doc_currency = accounting.defaultcurrency() THEN 0 ELSE COALESCE(v_hdr.doc_grandtotal, 0) END;
    v_dpp_val := CASE v_hdr.doc_vattype
                     WHEN 2 THEN (COALESCE(v_hdr.doc_total, 0) - COALESCE(v_hdr.doc_discvalue, 0)) * 100.0 / NULLIF(100 + COALESCE(v_hdr.doc_vatpercent, 0), 0)
                     ELSE COALESCE(v_hdr.doc_total, 0) - COALESCE(v_hdr.doc_discvalue, 0)
                 END;
    v_vat_val := CASE v_hdr.doc_vattype
                     WHEN 1 THEN (COALESCE(v_hdr.doc_total, 0) - COALESCE(v_hdr.doc_discvalue, 0)) * COALESCE(v_hdr.doc_vatpercent, 0) / 100.0
                     WHEN 2 THEN COALESCE(v_hdr.doc_total, 0) * COALESCE(v_hdr.doc_vatpercent, 0) / NULLIF(100 + COALESCE(v_hdr.doc_vatpercent, 0), 0)
                     ELSE 0
                 END;

    SELECT COALESCE(
        (SELECT x.acc_no FROM purchase.invoice_detail b
         INNER JOIN inventory.item_master x ON x.item_id = b.item_id
         WHERE b.doc_id = p_doc_id AND COALESCE(TRIM(x.acc_no), '') <> ''
         LIMIT 1),
        '113.01'
    ) INTO v_acc_inv;
    SELECT COALESCE((SELECT acc_no FROM accounting.map WHERE rec_id = 31), '115.01') INTO v_acc_vat;
    SELECT COALESCE((SELECT acc_no FROM accounting.map WHERE rec_id = 3), '211.01') INTO v_acc_ap;

    INSERT INTO accounting.journal_header
        (cc_id, doctype_id, doc_id, doc_no, gl_extern, docflow_seq, gl_date, gl_duedate, gl_currency, gl_currate)
    VALUES
        (v_hdr.cc_id, v_hdr.doctype_id, v_hdr.doc_id, v_hdr.doc_no, v_hdr.doc_extern, 10,
         COALESCE(v_hdr.doc_recdate, v_hdr.doc_date), v_hdr.doc_duedate, v_hdr.doc_currency, v_hdr.doc_currate)
    RETURNING hdr_id INTO v_hdr_id;

    IF v_dpp_val <> 0 THEN
        v_idx := v_idx + 1;
        INSERT INTO accounting.journal_detail (cc_id, hdr_id, gl_idx, acc_no, gl_currency, gl_remark, gl_value)
        VALUES (v_hdr.cc_id, v_hdr_id, v_idx, v_acc_inv, accounting.defaultcurrency(), v_remark, v_dpp_val);
    END IF;

    IF v_vat_val <> 0 THEN
        v_idx := v_idx + 1;
        INSERT INTO accounting.journal_detail (cc_id, hdr_id, gl_idx, acc_no, gl_remark, gl_value)
        VALUES (v_hdr.cc_id, v_hdr_id, v_idx, v_acc_vat, v_remark, v_vat_val);
    END IF;

    IF v_ap_val <> 0 THEN
        v_idx := v_idx + 1;
        INSERT INTO accounting.journal_detail
            (cc_id, hdr_id, gl_idx, acc_no, gl_subcode, gl_currency, gl_remark, gl_value, gl_fvalue)
        VALUES
            (v_hdr.cc_id, v_hdr_id, v_idx, v_acc_ap, v_hdr.supl_no, v_hdr.doc_currency, v_remark, -v_ap_val, v_ap_fval);
    END IF;

    PERFORM accounting.journal_even(v_hdr_id);
    RETURN 0;
END;
$$;

-- 2f. System.DocFlow.PR.Journal (Purchase Return -> AP Debit, Inventory & VAT Credit)
CREATE OR REPLACE FUNCTION system.docflow_pr_journal(p_doc_id INT)
RETURNS INT
LANGUAGE plpgsql
AS $$
DECLARE
    v_hdr     RECORD;
    v_hdr_id  INT;
    v_idx     SMALLINT := 0;
    v_ap_val  NUMERIC(19,4);
    v_ap_fval NUMERIC(19,4);
    v_vat_val NUMERIC(19,4);
    v_remark  TEXT;
    v_acc_vat VARCHAR(10);
    v_acc_ap  VARCHAR(10);
    v_rec     RECORD;
BEGIN
    DELETE FROM accounting.journal_header WHERE doctype_id = 24 AND doc_id = p_doc_id;
    IF EXISTS (SELECT 1 FROM accounting.journal_header WHERE doctype_id = 24 AND doc_id = p_doc_id) THEN
        RETURN 1;
    END IF;

    SELECT a.*, COALESCE(x.supl_no, '') AS supl_no, COALESCE(x.supl_desc, '') AS supl_desc
      INTO v_hdr
    FROM purchase.return_header a
    LEFT JOIN purchase.supplier_master x ON x.supl_id = a.supl_id
    WHERE a.doc_id = p_doc_id;

    IF NOT FOUND THEN
        RETURN 1;
    END IF;

    v_remark  := COALESCE(v_hdr.doc_desc, '') || ': ' || COALESCE(v_hdr.supl_desc, '');
    v_ap_val  := COALESCE(v_hdr.doc_grandtotal, 0) * COALESCE(v_hdr.doc_currate, 1);
    v_ap_fval := CASE WHEN v_hdr.doc_currency = accounting.defaultcurrency() THEN 0 ELSE COALESCE(v_hdr.doc_grandtotal, 0) END;
    SELECT COALESCE((SELECT acc_no FROM accounting.map WHERE rec_id = 31), '115.01') INTO v_acc_vat;
    SELECT COALESCE((SELECT acc_no FROM accounting.map WHERE rec_id = 3), '211.01') INTO v_acc_ap;

    INSERT INTO accounting.journal_header
        (cc_id, doctype_id, doc_id, doc_no, gl_extern, docflow_seq, gl_date, gl_currency, gl_currate)
    VALUES
        (v_hdr.cc_id, v_hdr.doctype_id, v_hdr.doc_id, v_hdr.doc_no, v_hdr.doc_extern, 10,
         v_hdr.doc_date, v_hdr.doc_currency, v_hdr.doc_currate)
    RETURNING hdr_id INTO v_hdr_id;

    v_vat_val := 0;
    FOR v_rec IN
        SELECT COALESCE(NULLIF(TRIM(x.acc_no), ''), '113.01') AS acc_no,
               COALESCE(SUM(b.trans_dpp), 0) AS cogs,
               COALESCE(SUM(b.trans_vat), 0) AS vat
        FROM purchase.return_detail b
        LEFT JOIN inventory.item_master x ON x.item_id = b.item_id
        WHERE b.doc_id = p_doc_id
        GROUP BY COALESCE(NULLIF(TRIM(x.acc_no), ''), '113.01')
    LOOP
        v_vat_val := v_vat_val + v_rec.vat;
        IF v_rec.cogs <> 0 THEN
            v_idx := v_idx + 1;
            INSERT INTO accounting.journal_detail (cc_id, hdr_id, gl_idx, acc_no, gl_currency, gl_remark, gl_value)
            VALUES (v_hdr.cc_id, v_hdr_id, v_idx, v_rec.acc_no, accounting.defaultcurrency(), v_remark, -v_rec.cogs);
        END IF;
    END LOOP;

    IF v_vat_val <> 0 THEN
        v_idx := v_idx + 1;
        INSERT INTO accounting.journal_detail (cc_id, hdr_id, gl_idx, acc_no, gl_remark, gl_value)
        VALUES (v_hdr.cc_id, v_hdr_id, v_idx, v_acc_vat, v_remark, -v_vat_val);
    END IF;

    IF v_ap_val <> 0 THEN
        v_idx := v_idx + 1;
        INSERT INTO accounting.journal_detail
            (cc_id, hdr_id, gl_idx, acc_no, gl_subcode, gl_currency, gl_remark, gl_value, gl_fvalue)
        VALUES
            (v_hdr.cc_id, v_hdr_id, v_idx, v_acc_ap, v_hdr.supl_no, v_hdr.doc_currency, v_remark, v_ap_val, v_ap_fval);
    END IF;

    PERFORM accounting.journal_even(v_hdr_id);
    RETURN 0;
END;
$$;

-- 2g. System.DocFlow.CI.Journal.20 (Cash In Cheque Release -> Cash Debit, Cheque Receivable Credit + Match)
CREATE OR REPLACE FUNCTION system.docflow_ci_journal_20(p_doc_id INT)
RETURNS INT
LANGUAGE plpgsql
AS $$
DECLARE
    v_hdr        RECORD;
    v_gl_id      INT;
    v_acc_cheque VARCHAR(10);
    v_val        NUMERIC(19,4);
    v_fval       NUMERIC(19,4);
BEGIN
    DELETE FROM accounting.journal_header WHERE doctype_id = 2 AND doc_id = p_doc_id AND docflow_seq = 20;
    IF EXISTS (SELECT 1 FROM accounting.journal_header WHERE doctype_id = 2 AND doc_id = p_doc_id AND docflow_seq = 20) THEN
        RETURN 1;
    END IF;

    SELECT * INTO v_hdr FROM accounting.cash_in_header WHERE doc_id = p_doc_id;
    IF NOT FOUND OR COALESCE(TRIM(v_hdr.cheque_no), '') = '' THEN
        RETURN 0;
    END IF;

    SELECT COALESCE((SELECT acc_no FROM accounting.map WHERE rec_id = 4), '111.99') INTO v_acc_cheque;
    v_val  := COALESCE(v_hdr.doc_total, 0) * COALESCE(v_hdr.doc_currate, 1);
    v_fval := CASE WHEN v_hdr.doc_currency <> accounting.defaultcurrency() THEN COALESCE(v_hdr.doc_total, 0) ELSE 0 END;

    INSERT INTO accounting.journal_header
        (doc_id, doctype_id, cc_id, doc_no, docflow_seq, gl_extern, gl_date, gl_duedate, gl_currency, gl_currate)
    VALUES
        (v_hdr.doc_id, v_hdr.doctype_id, v_hdr.cc_id, v_hdr.doc_no, 20, v_hdr.doc_extern,
         COALESCE(v_hdr.cashed_date, dbo.getlocaldate()::DATE), v_hdr.cashed_date, v_hdr.doc_currency, v_hdr.doc_currate)
    RETURNING hdr_id INTO v_gl_id;

    -- Credit Cheque Receivable
    INSERT INTO accounting.journal_detail
        (hdr_id, gl_idx, acc_no, gl_currency, gl_subcode, gl_remark, gl_value, gl_fvalue, cc_id)
    VALUES
        (v_gl_id, 1, v_acc_cheque, v_hdr.doc_currency, COALESCE(v_hdr.gl_subcode, ''),
         COALESCE(v_hdr.doc_remark, ''), -v_val, v_fval, v_hdr.cc_id);

    -- Debit Cash / Bank Account
    INSERT INTO accounting.journal_detail
        (hdr_id, gl_idx, acc_no, gl_currency, gl_subcode, gl_remark, gl_value, gl_fvalue, cc_id)
    VALUES
        (v_gl_id, 2, COALESCE(v_hdr.acc_no, '111.01'), v_hdr.doc_currency, COALESCE(v_hdr.gl_subcode, ''),
         COALESCE(v_hdr.doc_remark, ''), v_val, v_fval, v_hdr.cc_id);

    -- Insert AR/Cheque match links when cash_in_detail references trans_matchid
    INSERT INTO accounting.journal_match (gl_id, gl_matchid, gl_value, gl_fvalue)
    SELECT a.gl_id, b.trans_matchid, a.gl_value, a.gl_fvalue
    FROM accounting.journal_detail a
    INNER JOIN accounting.cash_in_detail b
       ON a.gl_idx = b.trans_idx + 1
      AND a.hdr_id = v_gl_id
      AND b.doc_id = p_doc_id
      AND b.trans_payment = TRUE
      AND b.trans_matchid IS NOT NULL
    UNION
    SELECT b.trans_matchid, a.gl_id, -a.gl_value, -a.gl_fvalue
    FROM accounting.journal_detail a
    INNER JOIN accounting.cash_in_detail b
       ON a.gl_idx = b.trans_idx + 1
      AND a.hdr_id = v_gl_id
      AND b.doc_id = p_doc_id
      AND b.trans_payment = TRUE
      AND b.trans_matchid IS NOT NULL;

    RETURN 0;
END;
$$;

-- 2h. System.DocFlow.FP.Journal (doctype_id = 5: Fixed Asset Purchase)
CREATE OR REPLACE FUNCTION system.docflow_fp_journal(p_doc_id INT)
RETURNS INT
LANGUAGE plpgsql
AS $$
DECLARE
    v_hdr     RECORD;
    v_gl_id   INT;
    v_idx     INT := 0;
    v_vat     NUMERIC(19,4);
    v_remark  TEXT;
    v_acc_vat VARCHAR(10);
    v_acc_ap  VARCHAR(10);
BEGIN
    DELETE FROM accounting.journal_header WHERE doctype_id = 5 AND doc_id = p_doc_id;
    IF EXISTS (SELECT 1 FROM accounting.journal_header WHERE doctype_id = 5 AND doc_id = p_doc_id) THEN
        RETURN 1;
    END IF;

    SELECT a.*, COALESCE(s.supl_no, '') AS supl_no, COALESCE(s.supl_desc, '') AS supl_desc
      INTO v_hdr
    FROM accounting.fa_purchase_header a
    LEFT JOIN purchase.supplier_master s ON s.supl_id = a.supl_id
    WHERE a.doc_id = p_doc_id;

    IF NOT FOUND THEN
        RETURN 1;
    END IF;

    v_remark := 'FP:' || RTRIM(COALESCE(v_hdr.doc_no, ''))
             || CASE WHEN COALESCE(v_hdr.doc_extern, '') <> '' THEN ', ' || RTRIM(v_hdr.doc_extern) ELSE '' END
             || ', [' || RTRIM(v_hdr.supl_desc) || ']';
    v_vat := CASE
                 WHEN v_hdr.doc_vattype = 2 THEN ROUND(COALESCE(v_hdr.doc_total, 0) * COALESCE(v_hdr.doc_currate, 1) / 11.0, 2)
                 WHEN v_hdr.doc_vattype = 1 THEN ROUND(COALESCE(v_hdr.doc_total, 0) * COALESCE(v_hdr.doc_currate, 1) * 0.1, 2)
                 ELSE 0
             END;
    SELECT COALESCE((SELECT acc_no FROM accounting.map WHERE rec_id = 31), '115.01') INTO v_acc_vat;
    SELECT COALESCE((SELECT acc_no FROM accounting.map WHERE rec_id = 7), '211.01') INTO v_acc_ap;

    INSERT INTO accounting.journal_header
        (doc_id, doctype_id, cc_id, doc_no, docflow_seq, gl_extern, gl_date, gl_duedate, gl_currency, gl_currate)
    VALUES
        (v_hdr.doc_id, v_hdr.doctype_id, v_hdr.cc_id, v_hdr.doc_no, v_hdr.docflow_seq,
         v_hdr.doc_extern, v_hdr.doc_date, v_hdr.doc_duedate, v_hdr.doc_currency, v_hdr.doc_currate)
    RETURNING hdr_id INTO v_gl_id;

    INSERT INTO accounting.journal_detail (hdr_id, gl_idx, acc_no, gl_subcode, gl_remark, gl_value, cc_id)
    SELECT v_gl_id,
           ROW_NUMBER() OVER (ORDER BY a.trans_idx)::SMALLINT,
           COALESCE(c.acc_fapurc, '113.01'),
           COALESCE(b.doc_no, ''),
           COALESCE(b.fa_desc, ''),
           ROUND(COALESCE(b.fa_purcvalue, 0), 2),
           b.cc_id
    FROM accounting.fa_purchase_detail a
    INNER JOIN accounting.fa_asset b ON a.trans_id = b.purc_trans_id
    LEFT JOIN accounting.fa_class c ON b.class_id = c.class_id
    WHERE a.doc_id = p_doc_id;

    GET DIAGNOSTICS v_idx = ROW_COUNT;

    IF v_vat <> 0 THEN
        v_idx := v_idx + 1;
        INSERT INTO accounting.journal_detail (hdr_id, gl_idx, acc_no, gl_subcode, gl_remark, gl_value, cc_id)
        VALUES (v_gl_id, v_idx::SMALLINT, v_acc_vat, '', v_remark, v_vat, v_hdr.cc_id);
    END IF;

    v_idx := v_idx + 1;
    INSERT INTO accounting.journal_detail
        (hdr_id, gl_idx, acc_no, gl_currency, gl_subcode, gl_remark, gl_value, gl_fvalue, cc_id)
    VALUES
        (v_gl_id, v_idx::SMALLINT, v_acc_ap, v_hdr.doc_currency, v_hdr.supl_no, v_remark,
         ROUND(-COALESCE(v_hdr.doc_grandtotal, 0) * COALESCE(v_hdr.doc_currate, 1), 2),
         CASE WHEN v_hdr.doc_currency <> accounting.defaultcurrency() THEN ROUND(-COALESCE(v_hdr.doc_grandtotal, 0), 2) ELSE 0 END,
         v_hdr.cc_id);

    PERFORM accounting.journal_even(v_gl_id);
    RETURN 0;
END;
$$;

-- ============================================================================
-- 3. UNIFIED DISPATCHER (system.docflow_journal_sync -> Real Posting Procs)
-- ============================================================================

CREATE OR REPLACE FUNCTION system.docflow_journal_sync(p_kind TEXT, p_doc_id INT)
RETURNS TABLE (action TEXT)
LANGUAGE plpgsql
AS $$
DECLARE
    v_k TEXT := LOWER(TRIM(COALESCE(p_kind, '')));
BEGIN
    IF v_k LIKE 'bb%' THEN
        PERFORM system.docflow_bb_journal(p_doc_id);
    ELSIF v_k LIKE 'cg%' THEN
        PERFORM system.docflow_cg_lock(p_doc_id);
    ELSIF v_k LIKE 'ci%' THEN
        PERFORM system.docflow_ci_journal_20(p_doc_id);
    ELSIF v_k LIKE 'fp%' THEN
        PERFORM system.docflow_fp_journal(p_doc_id);
    ELSIF v_k LIKE 'pi%' THEN
        PERFORM system.docflow_pi_journal(p_doc_id);
    ELSIF v_k LIKE 'pr%' THEN
        PERFORM system.docflow_pr_journal(p_doc_id);
    ELSIF v_k LIKE 'si%' THEN
        PERFORM system.docflow_si_journal_10(p_doc_id);
    ELSIF v_k LIKE 'sr%' THEN
        PERFORM system.docflow_sr_journal_10(p_doc_id);
    END IF;

    RETURN QUERY SELECT 'REFRESHFORM();'::TEXT;
END;
$$;

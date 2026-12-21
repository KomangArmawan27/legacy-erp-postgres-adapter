#!/usr/bin/env python3
"""
Import & translate migration/system_metadata.json into PostgreSQL 16 system.* tables
and seed dev test users with Argon2id password hashes.

Usage:
    python scripts/load_system_metadata.py
    python scripts/load_system_metadata.py --dsn postgresql://erp_admin:erp_dev_password@localhost:5432/erp_db
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import psycopg

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.core.security import hash_password

# Matches [Schema].[Table.Name] or Schema.[Table.Name], optionally followed immediately by an alias
_QUALIFIED_BRACKET_TABLE_RE = re.compile(
    r"(?:\[(?P<s1>[A-Za-z_][A-Za-z0-9_]*)\]|(?P<s2>[A-Za-z_][A-Za-z0-9_]*))\s*\.\s*\[(?P<t>[^\]]+)\](?P<trail>[A-Za-z_]?)"
)
_STANDALONE_BRACKET_IDENT_RE = re.compile(r"\[([A-Za-z_][A-Za-z0-9_]*)\]")
_BOOL_INT_CMP_RE = re.compile(
    r"\b((?:[A-Za-z_][A-Za-z0-9_]*\.)?(?:"
    r"item_enabled|cust_enabled|supl_enabled|sales_enabled|sales_stock|"
    r"acc_enabled|acc_enable|acc_journal|acc_exclusive|acc_default|acc_bs|acc_pl|"
    r"ware_production|cc_enabled|doc_posted|doc_locked|cogs_sign|cogs_calc|selected|gl_matched|"
    r"is_active|flow_processed|update_success|hdr_addremove|dtl_journal"
    r"))\s*(=|<>|!=|>)\s*([01])\b",
    re.IGNORECASE,
)
_PG_RESERVED_TABLES = {"group", "order", "user"}

# Explicit screen expressions (exact PostgreSQL equivalents)
_PILOT_HDR_EXPR_OVERRIDES: dict[int, str] = {
    # --- Sales Order Pilot (128 / 129 / 132 / 131 / 803) ---
    128: (
        "SELECT * FROM sales.order_browser("
        "CAST(NULLIF(CAST(::ADate:: AS TEXT), '') AS DATE), "
        "CAST(NULLIF(CAST(::BDate:: AS TEXT), '') AS DATE))"
    ),
    129: (
        "SELECT\n"
        "    a.doc_id, a.doctype_id, a.doc_no, a.doc_extern, a.doc_date, a.doc_deldate,\n"
        "    a.doc_term, a.doc_currency, a.doc_saletype, a.doc_vatpercent,\n"
        "    a.docflow_seq, a.cust_id, a.doc_remark, a.doc_total, a.doc_discremark,\n"
        "    a.doc_discfactor, a.doc_discvalue, 0 AS valuediscremark,\n"
        "    e.doc_no AS proposal_no, e.proposal_id, a.cc_id,\n"
        "    CASE\n"
        "        WHEN TRIM(a.doc_discremark) <> '' AND TRIM(a.doc_discremark) <> '0' THEN 0\n"
        "        ELSE a.doc_discvalue\n"
        "    END AS inputdiscvalue,\n"
        "    a.doc_grandtotal, a.doc_qty, b.cust_no, b.cust_desc, a.doc_vattype, a.doc_vat,\n"
        "    a.sales_id, d.sales_no, d.sales_desc, a.ware_id, a.doc_user, a.cust_name\n"
        "FROM sales.order_header a\n"
        "LEFT JOIN sales.customer_master b ON a.cust_id = b.cust_id\n"
        "LEFT JOIN sales.marketing_master d ON a.sales_id = d.sales_id\n"
        "LEFT JOIN sales.order_header e ON a.proposal_id = e.proposal_id"
    ),
    132: (
        "SELECT a.trans_id, a.doc_id, a.trans_idx, a.trans_qty, a.trans_price,\n"
        "       a.trans_discremark, a.trans_discvalue, a.trans_discpercentage,\n"
        "       a.trans_total, a.order_rcv, a.trans_remark, a.trans_datetime,\n"
        "       a.item_id, b.item_no, b.item_desc, b.item_unit\n"
        "FROM sales.order_detail a\n"
        "INNER JOIN inventory.item_master b ON a.item_id = b.item_id"
    ),
    131: (
        "SELECT a.cust_id, a.cust_no, a.cust_name, a.cust_desc\n"
        "FROM sales.customer_master a\n"
        "WHERE a.cust_grpid = 1"
    ),
    803: (
        "SELECT item_id, item_no, item_desc, item_unit, item_kemasan, class_id,\n"
        "       item_price AS trans_price\n"
        "FROM inventory.item_master\n"
        "WHERE item_grpid = 1"
    ),
    # --- Phase 5: Inventory + Purchase Cross-Join ---
    141: (
        "SELECT a.item_id, a.item_no, a.item_name, a.item_kemasan, a.item_qty, a.item_unit, a.item_enabled,\n"
        "       b.class_name, COALESCE(c.stock, 0) AS stock, COALESCE(e.pending_qty, 0) AS pending_purcashe, a.item_price,\n"
        "       d.brand_name, a.item_avgsales, a.item_avg, COALESCE(c.stock, 0) * a.item_price AS total,\n"
        "       COALESCE(c.stock, 0) + COALESCE(e.pending_qty, 0) - a.item_avgsales AS gapstock,\n"
        "       a.item_avgsales - a.item_avg AS gapma,\n"
        "       (NULLIF(c.stock, 0) + COALESCE(e.pending_qty, 0)) / NULLIF(a.item_avgsales, 0) AS ratio,\n"
        "       COALESCE(f.pending_so, 0) AS pending_so, COALESCE(e.pending_qty, 0) * a.item_price AS totalpendingpo\n"
        "FROM inventory.item_master a\n"
        "LEFT JOIN inventory.item_class b ON a.class_id = b.class_id\n"
        "LEFT JOIN (\n"
        "    SELECT item_id, SUM(trans_qty) AS stock\n"
        "    FROM inventory.journal\n"
        "    WHERE loc_id = 1\n"
        "      AND (loc_linkid = COALESCE(CAST(NULLIF(CAST(::WareID:: AS TEXT), '') AS INT), 0)\n"
        "           OR 0 = COALESCE(CAST(NULLIF(CAST(::WareID:: AS TEXT), '') AS INT), 0))\n"
        "    GROUP BY item_id\n"
        ") c ON a.item_id = c.item_id AND a.item_enabled = TRUE\n"
        "LEFT JOIN inventory.item_brand d ON a.brand_id = d.brand_id\n"
        "LEFT JOIN (\n"
        "    SELECT b1.item_id, SUM(b1.trans_qty - b1.order_rcv) AS pending_qty\n"
        "    FROM purchase.order_header a1\n"
        "    INNER JOIN purchase.order_detail b1 ON a1.doc_id = b1.doc_id\n"
        "    WHERE a1.docflow_seq = 2\n"
        "    GROUP BY b1.item_id\n"
        "    HAVING SUM(b1.trans_qty - b1.order_rcv) > 0\n"
        ") e ON a.item_id = e.item_id\n"
        "LEFT JOIN (\n"
        "    SELECT b2.item_id, SUM(b2.trans_qty - b2.order_rcv) AS pending_so\n"
        "    FROM sales.order_header a2\n"
        "    INNER JOIN sales.order_detail b2 ON a2.doc_id = b2.doc_id\n"
        "    WHERE a2.docflow_seq = 2\n"
        "    GROUP BY b2.item_id\n"
        "    HAVING SUM(b2.trans_qty - b2.order_rcv) > 0\n"
        ") f ON a.item_id = f.item_id\n"
        "WHERE a.item_enabled = TRUE AND a.group_id = 1 AND a.item_grpid = 1"
    ),
    324: (
        "SELECT a.doc_id, a.doc_no, a.doc_extern, c.flow_state, a.doc_date,\n"
        "       a.doc_purpose, d.loc_remark, b.subcode_desc\n"
        "FROM inventory.take_header a\n"
        "INNER JOIN accounting.subcode_item b ON a.loc_id = b.loc_id AND a.loc_linkid = b.loc_linkid\n"
        "INNER JOIN system.flow_state c ON a.doctype_id = c.doctype_id AND a.docflow_seq = c.docflow_seq\n"
        "INNER JOIN inventory.location d ON a.loc_id = d.loc_id\n"
        "WHERE a.cc_id = CAST(::_CCID:: AS INT)\n"
        "  AND a.doc_date >= COALESCE(CAST(NULLIF(CAST(::ADate:: AS TEXT), '') AS DATE), a.doc_date)\n"
        "  AND a.doc_date <= COALESCE(CAST(NULLIF(CAST(::BDate:: AS TEXT), '') AS DATE), a.doc_date)\n"
        "UNION\n"
        "SELECT a.doc_id, a.doc_no, a.doc_extern, c.flow_state, a.doc_date,\n"
        "       a.doc_purpose, d.loc_remark, b.subcode_desc\n"
        "FROM inventory.take_header a\n"
        "INNER JOIN accounting.subcode_item b ON a.loc_id = b.loc_id AND a.loc_linkid = b.loc_linkid\n"
        "INNER JOIN system.flow_state c ON a.doctype_id = c.doctype_id AND a.docflow_seq = c.docflow_seq\n"
        "INNER JOIN inventory.location d ON a.loc_id = d.loc_id\n"
        "WHERE a.cc_id = CAST(::_CCID:: AS INT) AND a.docflow_seq < 4"
    ),
    403: (
        "SELECT a.item_id, b.item_no, b.item_desc, b.item_unit, b.class_id, SUM(a.trans_qty) AS jml\n"
        "FROM inventory.journal a\n"
        "INNER JOIN inventory.item_master b ON a.item_id = b.item_id\n"
        "WHERE b.item_enabled = TRUE\n"
        "  AND b.class_id = 1\n"
        "  AND a.loc_id = COALESCE(CAST(NULLIF(CAST(::LocID:: AS TEXT), '') AS INT), 1)\n"
        "  AND a.loc_linkid = COALESCE(CAST(NULLIF(CAST(::LocLinkID:: AS TEXT), '') AS INT), 1)\n"
        "GROUP BY a.item_id, b.item_no, b.item_desc, b.item_unit, b.class_id\n"
        "HAVING SUM(a.trans_qty) > 0\n"
        "UNION ALL\n"
        "SELECT b.item_id, b.item_no, b.item_desc, b.item_unit, b.class_id, NULL::NUMERIC AS jml\n"
        "FROM inventory.item_master b\n"
        "WHERE b.item_enabled = TRUE AND b.class_id > 1"
    ),
    445: (
        "SELECT journal_id, trans_date, item_id, item_no, loc_id, loc_linkid, doctype_id, doc_id,\n"
        "       trans_id, trans_remark, trans_qty, trans_in, trans_out, trans_value, trans_cogs,\n"
        "       trans_stock, trans_period, cogs_sign, unit_cogs, cogs_calc,\n"
        "       NULL::BYTEA AS \"timestamp\", cc_id\n"
        "FROM inventory.journal\n"
        "WHERE trans_date >= COALESCE(CAST(NULLIF(CAST(::ADate:: AS TEXT), '') AS DATE), trans_date)\n"
        "  AND trans_date <= COALESCE(CAST(NULLIF(CAST(::BDate:: AS TEXT), '') AS DATE), trans_date)"
    ),
    446: (
        "SELECT 0::SMALLINT AS doctype_id, 0 AS doc_id, 0 AS journal_id, NULL::DATE AS trans_date,\n"
        "       NULL::INT AS item_id, '---'::VARCHAR AS item_no, 'Beginning Balance'::VARCHAR AS trans_remark,\n"
        "       0::NUMERIC AS trans_in, 0::NUMERIC AS trans_out, COALESCE(SUM(trans_qty), 0) AS balance\n"
        "FROM inventory.journal a\n"
        "INNER JOIN inventory.warehouse b ON a.loc_linkid = b.ware_id\n"
        "WHERE a.loc_id = 1\n"
        "  AND a.loc_linkid = COALESCE(CAST(NULLIF(CAST(::ware_id:: AS TEXT), '') AS INT), 1)\n"
        "  AND a.trans_date < COALESCE(CAST(NULLIF(CAST(::ADate:: AS TEXT), '') AS DATE), CURRENT_DATE)\n"
        "  AND (a.item_id = COALESCE(CAST(NULLIF(CAST(::item_id:: AS TEXT), '') AS INT), 0)\n"
        "       OR 0 = COALESCE(CAST(NULLIF(CAST(::item_id:: AS TEXT), '') AS INT), 0))\n"
        "UNION ALL\n"
        "SELECT doctype_id, doc_id, journal_id, trans_date, a.item_id, c.item_no, trans_remark,\n"
        "       trans_in, trans_out, trans_qty AS balance\n"
        "FROM inventory.journal a\n"
        "INNER JOIN inventory.warehouse b ON a.loc_linkid = b.ware_id\n"
        "INNER JOIN inventory.item_master c ON a.item_id = c.item_id\n"
        "WHERE a.loc_id = 1\n"
        "  AND a.loc_linkid = COALESCE(CAST(NULLIF(CAST(::ware_id:: AS TEXT), '') AS INT), 1)\n"
        "  AND a.trans_date >= COALESCE(CAST(NULLIF(CAST(::ADate:: AS TEXT), '') AS DATE), a.trans_date)\n"
        "  AND a.trans_date <= COALESCE(CAST(NULLIF(CAST(::BDate:: AS TEXT), '') AS DATE), a.trans_date)\n"
        "  AND (a.item_id = COALESCE(CAST(NULLIF(CAST(::item_id:: AS TEXT), '') AS INT), 0)\n"
        "       OR 0 = COALESCE(CAST(NULLIF(CAST(::item_id:: AS TEXT), '') AS INT), 0))"
    ),
    447: (
        "SELECT item_id, item_no, item_desc, SUM(tbeg) AS tbeg, SUM(tin) AS tin, SUM(tout) AS tout,\n"
        "       SUM(tbeg) + SUM(tin) - SUM(tout) AS tend\n"
        "FROM (\n"
        "    SELECT a.item_id, b.item_no, b.item_desc, SUM(trans_qty) AS tbeg, 0::NUMERIC AS tin, 0::NUMERIC AS tout\n"
        "    FROM inventory.journal a\n"
        "    INNER JOIN inventory.item_master b ON a.item_id = b.item_id\n"
        "    WHERE a.loc_id = 1\n"
        "      AND a.loc_linkid = COALESCE(CAST(NULLIF(CAST(::ware_id:: AS TEXT), '') AS INT), 1)\n"
        "      AND a.trans_date < COALESCE(CAST(NULLIF(CAST(::ADate:: AS TEXT), '') AS DATE), CURRENT_DATE)\n"
        "      AND (a.item_id = COALESCE(CAST(NULLIF(CAST(::item_id:: AS TEXT), '') AS INT), 0)\n"
        "           OR 0 = COALESCE(CAST(NULLIF(CAST(::item_id:: AS TEXT), '') AS INT), 0))\n"
        "    GROUP BY a.item_id, b.item_no, b.item_desc\n"
        "    UNION ALL\n"
        "    SELECT a.item_id, b.item_no, b.item_desc, 0::NUMERIC AS tbeg, SUM(a.trans_in) AS tin, SUM(a.trans_out) AS tout\n"
        "    FROM inventory.journal a\n"
        "    INNER JOIN inventory.item_master b ON a.item_id = b.item_id\n"
        "    WHERE a.loc_id = 1\n"
        "      AND a.loc_linkid = COALESCE(CAST(NULLIF(CAST(::ware_id:: AS TEXT), '') AS INT), 1)\n"
        "      AND a.trans_date >= COALESCE(CAST(NULLIF(CAST(::ADate:: AS TEXT), '') AS DATE), a.trans_date)\n"
        "      AND a.trans_date <= COALESCE(CAST(NULLIF(CAST(::BDate:: AS TEXT), '') AS DATE), a.trans_date)\n"
        "      AND (a.item_id = COALESCE(CAST(NULLIF(CAST(::item_id:: AS TEXT), '') AS INT), 0)\n"
        "           OR 0 = COALESCE(CAST(NULLIF(CAST(::item_id:: AS TEXT), '') AS INT), 0))\n"
        "    GROUP BY a.item_id, b.item_no, b.item_desc\n"
        ") b\n"
        "GROUP BY item_id, item_no, item_desc"
    ),
    535: (
        "SELECT item_id, loc_linkid, ware_name, SUM(trans_qty) AS qty\n"
        "FROM inventory.journal a\n"
        "INNER JOIN inventory.warehouse b ON a.loc_linkid = b.ware_id\n"
        "WHERE item_id = COALESCE(CAST(NULLIF(CAST(::ItemID:: AS TEXT), '') AS INT), 0)\n"
        "GROUP BY item_id, loc_linkid, ware_name"
    ),
    694: (
        "SELECT a.item_id, a.item_no, a.item_name, a.item_desc, a.item_kemasan, a.item_unit,\n"
        "       a.class_id, a.item_price AS trans_price, b.total_qty, 0 AS trans_qty\n"
        "FROM inventory.item_master a\n"
        "LEFT JOIN (\n"
        "    SELECT item_id, SUM(trans_qty) AS total_qty\n"
        "    FROM inventory.journal\n"
        "    WHERE loc_id = 1 AND loc_linkid = COALESCE(CAST(NULLIF(CAST(::ware_id:: AS TEXT), '') AS INT), 1)\n"
        "    GROUP BY item_id\n"
        "    HAVING SUM(trans_qty) > 0\n"
        ") b ON a.item_id = b.item_id\n"
        "WHERE a.item_enabled = TRUE\n"
        "LIMIT 100"
    ),
    731: (
        "SELECT * FROM inventory.item_aging_browser("
        "COALESCE(CAST(NULLIF(CAST(::ware_id:: AS TEXT), '') AS INT), 0))"
    ),
    736: (
        "SELECT * FROM inventory.report_aging_browser("
        "CAST(NULLIF(CAST(::ADate:: AS TEXT), '') AS DATE))"
    ),
    764: (
        "SELECT a.item_id, a.item_no, a.item_name, a.item_desc, a.item_kemasan, a.item_unit,\n"
        "       a.class_id, a.item_price AS trans_price, b.total_qty, 0 AS trans_qty\n"
        "FROM inventory.item_master a\n"
        "LEFT JOIN (\n"
        "    SELECT item_id, SUM(trans_qty) AS total_qty\n"
        "    FROM inventory.journal\n"
        "    WHERE loc_id = 1 AND loc_linkid = COALESCE(CAST(NULLIF(CAST(::WareID:: AS TEXT), '') AS INT), 1)\n"
        "    GROUP BY item_id\n"
        "    HAVING SUM(trans_qty) > 0\n"
        ") b ON a.item_id = b.item_id\n"
        "WHERE a.item_enabled = TRUE\n"
        "LIMIT 100"
    ),
    765: (
        "SELECT a.item_id, a.item_no, a.item_name, a.item_desc, a.item_kemasan, a.item_unit,\n"
        "       a.class_id, a.item_price AS trans_price, b.total_qty, 0 AS trans_qty\n"
        "FROM inventory.item_master a\n"
        "LEFT JOIN (\n"
        "    SELECT item_id, SUM(trans_qty) AS total_qty\n"
        "    FROM inventory.journal\n"
        "    WHERE loc_id = COALESCE(CAST(NULLIF(CAST(::LocID:: AS TEXT), '') AS INT), 1)\n"
        "      AND loc_linkid = COALESCE(CAST(NULLIF(CAST(::LocLinkID:: AS TEXT), '') AS INT), 1)\n"
        "    GROUP BY item_id\n"
        "    HAVING SUM(trans_qty) > 0\n"
        ") b ON a.item_id = b.item_id\n"
        "WHERE a.item_enabled = TRUE\n"
        "LIMIT 100"
    ),
    # --- Accounting / HR / Sales / Purchase / System PG overrides ---
    4: "SELECT acc_no, acc_name FROM accounting.coa WHERE acc_group IN (1, 2)",
    9: "SELECT * FROM hr.employee_type",
    195: "SELECT acc_no, acc_name FROM accounting.coa WHERE (acc_bank = '1' OR acc_no LIKE '110.%') AND acc_enable = TRUE",
    239: (
        "SELECT a.trans_id AS order_id, c.doc_date AS doc_recdate, c.doc_no AS order_no,\n"
        "       a.item_id, b.item_desc, b.item_unit, a.trans_qty, a.trans_price, a.trans_remark\n"
        "FROM sales.order_detail a\n"
        "INNER JOIN inventory.item_master b ON a.item_id = b.item_id\n"
        "INNER JOIN sales.order_header c ON a.doc_id = c.doc_id\n"
        "ORDER BY c.doc_date DESC"
    ),
    253: (
        "SELECT (COALESCE(NULLIF(REGEXP_REPLACE(SUBSTRING(item_no2, 1, 1), '[^0-9]', '', 'g'), ''), '0')::INT\n"
        "        * COALESCE(ASCII(SUBSTRING(item_no2, 2, 1)), 0) * 10)\n"
        "       + COALESCE(NULLIF(REGEXP_REPLACE(SUBSTRING(item_no2, 3, 2), '[^0-9]', '', 'g'), ''), '0')::INT AS idx,\n"
        "       item_id, item_no2, item_desc, item_unit\n"
        "FROM sales.item_master\n"
        "WHERE item_enabled = TRUE"
    ),
    273: (
        "SELECT a.trans_id AS invoice_id, c.doc_date AS doc_recdate, c.doc_no AS invoice_no,\n"
        "       a.item_id, b.item_desc, b.item_unit, a.trans_qty, a.trans_price, a.trans_remark\n"
        "FROM purchase.invoice_detail a\n"
        "INNER JOIN inventory.item_master b ON a.item_id = b.item_id\n"
        "INNER JOIN purchase.invoice_header c ON a.doc_id = c.doc_id AND c.docflow_seq BETWEEN 10 AND 20\n"
        "WHERE c.supl_id = COALESCE(CAST(NULLIF(CAST(::SuplID:: AS TEXT), '') AS INT), c.supl_id)\n"
        "  AND a.item_id = CASE WHEN COALESCE(CAST(::ItemDesc:: AS TEXT), '') = '' THEN a.item_id\n"
        "                       ELSE COALESCE(CAST(NULLIF(CAST(::ItemID:: AS TEXT), '') AS INT), a.item_id) END\n"
        "ORDER BY c.doc_date DESC\n"
        "LIMIT 5"
    ),
    459: (
        "SELECT cust_id, gl_subcode AS cust_displayno, cust_name AS cust_displayname,\n"
        "       gl_subcode AS cust_no, cust_name,\n"
        "       undue, period1, period2, period3,\n"
        "       (period1 + period2 + period3) AS totaldue,\n"
        "       (undue + period1 + period2 + period3) AS total\n"
        "FROM (\n"
        "    SELECT cust_id, gl_subcode, cust_name,\n"
        "           COALESCE(SUM(gl_value) FILTER (WHERE dt = 0), 0) AS undue,\n"
        "           COALESCE(SUM(gl_value) FILTER (WHERE dt = 1), 0) AS period1,\n"
        "           COALESCE(SUM(gl_value) FILTER (WHERE dt = 2), 0) AS period2,\n"
        "           COALESCE(SUM(gl_value) FILTER (WHERE dt = 3), 0) AS period3\n"
        "    FROM (\n"
        "        SELECT d.cust_id, d.cust_name, b.gl_subcode, a.gl_value,\n"
        "               CASE\n"
        "                   WHEN c.gl_duedate >= COALESCE(CAST(NULLIF(CAST(::ADate:: AS TEXT), '') AS DATE), CURRENT_DATE) THEN 0\n"
        "                   WHEN (COALESCE(CAST(NULLIF(CAST(::ADate:: AS TEXT), '') AS DATE), CURRENT_DATE) - c.gl_duedate) > 60 THEN 3\n"
        "                   ELSE CEIL(((COALESCE(CAST(NULLIF(CAST(::ADate:: AS TEXT), '') AS DATE), CURRENT_DATE) - c.gl_duedate)::NUMERIC) / 30.0)::INT\n"
        "               END AS dt\n"
        "        FROM accounting.outstanding_local_general('114.01', COALESCE(CAST(NULLIF(CAST(::ADate:: AS TEXT), '') AS DATE), CURRENT_DATE), 1) a\n"
        "        INNER JOIN accounting.journal_detail b ON a.gl_id = b.gl_id\n"
        "        INNER JOIN accounting.journal_header c ON b.hdr_id = c.hdr_id\n"
        "        INNER JOIN sales.customer_master d ON b.gl_subcode = d.cust_no\n"
        "    ) base\n"
        "    GROUP BY cust_id, gl_subcode, cust_name\n"
        ") piv\n"
        "WHERE period1 > 0 OR period2 > 0 OR period3 > 0"
    ),
    629: (
        "SELECT a.menu_id, a.menu_order,\n"
        "       CASE WHEN a.menu_type = '0' THEN 'Graylite Module' ELSE 'External Link' END AS menu_type,\n"
        "       a.menu_name, a.menu_command, a.menu_visible, a.user_level, a.menu_category\n"
        "FROM system.mobile_menu a"
    ),
    819: "SELECT * FROM accounting.ar_aging",
    820: "SELECT *, (awal + tbe - tba) AS saldoakhir FROM accounting.ap_rincian",
    822: "SELECT * FROM accounting.ap_aging",
    824: "SELECT *, (awal + tju - tba) AS saldoakhir FROM accounting.ar_rincian",
}

# Explicit command translations (Pilot + All Modules)
_PILOT_COMMAND_OVERRIDES: dict[int, str] = {
    238: "SELECT action FROM system.form_print('SOA5', CAST(::DocID:: AS INT))",
    252: "SELECT action FROM system.form_print('SOA4', CAST(::DocID:: AS INT))",
    339: "SELECT action FROM sales.cmd_create_si(CAST(::DocID:: AS INT))",
    340: "SELECT action FROM sales.cmd_create_pl(CAST(::DocID:: AS INT))",
    # Inventory commands
    233: "SELECT action FROM inventory.take_import(CAST(::DocID:: AS INT))",
    248: "SELECT action FROM system.form_print('YO', CAST(::DocID:: AS INT))",
    334: "SELECT action FROM system.form_print('YO', CAST(::DocID:: AS INT))",
    335: "SELECT action FROM system.form_print('ScanQR', CAST(::ItemID:: AS INT))",
    # Purchase commands
    153: "SELECT action FROM purchase.copy_item_to_inventory(CAST(::ItemID:: AS INT))",
    228: "SELECT action FROM purchase.order_pending_select_all(CAST(::SessionID:: AS INT), TRUE)",
    229: "SELECT action FROM purchase.order_pending_select_all(CAST(::SessionID:: AS INT), FALSE)",
    230: "SELECT action FROM purchase.order_pending_receiving(CAST(::SessionID:: AS INT))",
    313: "SELECT action FROM purchase.order_pending_invoicing(CAST(::SessionID:: AS INT))",
    # System / User commands
    107: "SELECT action FROM system.user_set_password(CAST(::UserLogin:: AS TEXT))",
}

# Explicit comboquery overrides (typed PG params / SQL Server quirks)
_COMBOQUERY_OVERRIDES: dict[tuple[int, str], str] = {
    (325, "subcode_desc"): (
        "SELECT subcode_desc, gl_subcode, loc_linkid "
        "FROM accounting.subcode_item "
        "WHERE loc_id = COALESCE(CAST(NULLIF(CAST(::LocID:: AS TEXT), '') AS INT), 1)"
    ),
    (219, "user_level"): "SELECT level_name AS user_group FROM system.user_level ORDER BY level_name",
    (630, "user_level"): "SELECT level_name AS user_group FROM system.user_level ORDER BY level_name",
}


def _quote_pg_table(schema: str, table: str) -> str:
    if table in _PG_RESERVED_TABLES:
        return f'{schema}."{table}"'
    return f"{schema}.{table}"


def translate_command_expr(cmd_id: int, raw: str | None) -> str | None:
    if cmd_id in _PILOT_COMMAND_OVERRIDES:
        return _PILOT_COMMAND_OVERRIDES[cmd_id]
    if not raw or not raw.strip():
        return raw
    s = raw.strip().replace("\\'", "'")
    # Match: exec System.[Form.Print] 'CODE', ::Param::
    m_print = re.match(
        r"^exec\s+\[?system\]?\.\[form\.print\]\s+'([^']+)'\s*,\s*(::\w+::)",
        s,
        flags=re.IGNORECASE,
    )
    if m_print:
        return f"SELECT action FROM system.form_print('{m_print.group(1)}', CAST({m_print.group(2)} AS INT))"
    # Match: exec [System].[DocFlow.XX.Journal...] ::DocID::
    m_df = re.match(
        r"^exec\s+\[?system\]?\.\[docflow\.([^\]]+)\]\s+(::\w+::)",
        s,
        flags=re.IGNORECASE,
    )
    if m_df:
        return f"SELECT action FROM system.docflow_journal_sync('{m_df.group(1)}', CAST({m_df.group(2)} AS INT))"
    # Match: exec Sales.[Order.Pending.SelectAll] ::SessionID::, 1/0
    m_sel = re.match(
        r"^exec\s+\[?sales\]?\.\[order\.pending\.selectall\]\s+(::\w+::)\s*,\s*([01])",
        s,
        flags=re.IGNORECASE,
    )
    if m_sel:
        flag = "TRUE" if m_sel.group(2) == "1" else "FALSE"
        return f"SELECT action FROM sales.order_pending_select_all(CAST({m_sel.group(1)} AS INT), {flag})"
    # Match: exec Sales.[Order.Pending.Invoicing*] ::SessionID::
    m_si = re.match(
        r"^exec\s+\[?sales\]?\.\[order\.pending\.(invoicing2?)\]\s+(::\w+::)",
        s,
        flags=re.IGNORECASE,
    )
    if m_si:
        return f"SELECT action FROM sales.order_pending_{m_si.group(1).lower()}(CAST({m_si.group(2)} AS INT))"
    # Match: exec Purchase.[Receiving|Request.Pending.Invoicing] ::SessionID::
    m_pi = re.match(
        r"^exec\s+\[?purchase\]?\.\[(receiving|request)\.pending\.invoicing\]\s+(::\w+::)",
        s,
        flags=re.IGNORECASE,
    )
    if m_pi:
        return f"SELECT action FROM purchase.{m_pi.group(1).lower()}_pending_invoicing(CAST({m_pi.group(2)} AS INT))"
    # Match: exec Accounting.[Journal.Even] / [FA.Depr.Generate] / [BI.FS.Report.Generate] / [Ci.Co.Callback.Generate]
    m_acc = re.match(
        r"^exec\s+\[?accounting\]?\.\[([^\]]+)\]\s*(::\w+::)?",
        s,
        flags=re.IGNORECASE,
    )
    if m_acc:
        fn = _to_snake_ident(m_acc.group(1))
        arg = f"CAST({m_acc.group(2)} AS INT)" if m_acc.group(2) else "NULL"
        return f"SELECT action FROM accounting.{fn}({arg})"
    return translate_sql_expr(s)


def _to_snake_ident(raw: str) -> str:
    cleaned = re.sub(r"[.\s\-]+", "_", raw.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned.lower()


def translate_table_ref(raw: str | None) -> str | None:
    """Translate SQL Server table reference like 'Sales.[Order.Header]' -> 'sales.order_header'."""
    if raw is None:
        return None
    s = raw.strip()
    if not s:
        return ""
    m = _QUALIFIED_BRACKET_TABLE_RE.fullmatch(s)
    if m:
        schema = (m.group("s1") or m.group("s2")).lower()
        table = _to_snake_ident(m.group("t"))
        return _quote_pg_table(schema, table)
    # Handle plain schema.table
    parts = [p.strip().strip("[]") for p in s.split(".", 1)]
    if len(parts) == 2:
        return _quote_pg_table(parts[0].lower(), _to_snake_ident(parts[1]))
    return _to_snake_ident(parts[0])


def translate_sql_expr(expr: str | None) -> str | None:
    """Best-effort generic T-SQL -> PostgreSQL expression translation for metadata queries."""
    if expr is None:
        return None
    if not expr.strip():
        return expr

    def _replace_table(match: re.Match[str]) -> str:
        schema = (match.group("s1") or match.group("s2")).lower()
        table = _to_snake_ident(match.group("t"))
        qualified = _quote_pg_table(schema, table)
        trail = match.group("trail")
        if trail:
            return f"{qualified} {trail}"
        return qualified

    out = expr.replace("\\'", "'")
    out = _QUALIFIED_BRACKET_TABLE_RE.sub(_replace_table, out)
    out = _STANDALONE_BRACKET_IDENT_RE.sub(lambda m: m.group(1).lower(), out)

    # Convert CHARINDEX(needle, haystack) -> STRPOS(haystack, needle)
    out = re.sub(
        r"\bCHARINDEX\s*\(\s*('[^']*')\s*,\s*([A-Za-z0-9_.]+)\s*\)",
        r"STRPOS(\2, \1)",
        out,
        flags=re.IGNORECASE,
    )

    # Convert inline subqueries using (SELECT TOP N ... ) -> (SELECT ... LIMIT N)
    # Handles arbitrary nested parentheses inside the subquery.
    top_sub_re = re.compile(r"\(\s*select\s+top\s+(\d+)\s+", flags=re.IGNORECASE)
    while True:
        m = top_sub_re.search(out)
        if not m:
            break
        depth = 1
        pos = m.end()
        while pos < len(out) and depth > 0:
            ch = out[pos]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            pos += 1
        if depth != 0:
            break
        inner = out[m.end() : pos - 1].rstrip()
        out = out[: m.start()] + f"(SELECT {inner} LIMIT {m.group(1)})" + out[pos:]

    # Convert top-level SELECT TOP N ... -> SELECT ... LIMIT N
    m_top = re.match(r"^(\s*select\s+)top\s+(\d+)\s+(.*)$", out, flags=re.IGNORECASE | re.DOTALL)
    if m_top and not re.search(r"\blimit\s+\d+\s*$", m_top.group(3), flags=re.IGNORECASE):
        out = f"{m_top.group(1)}{m_top.group(3).rstrip()} LIMIT {m_top.group(2)}"

    def _replace_bool_cmp(match: re.Match[str]) -> str:
        col, op, digit = match.group(1), match.group(2), match.group(3)
        if op == ">" and digit == "0":
            return f"{col} = TRUE"
        if op == "=":
            return f"{col} = {'TRUE' if digit == '1' else 'FALSE'}"
        return f"{col} <> {'TRUE' if digit == '1' else 'FALSE'}"

    out = _BOOL_INT_CMP_RE.sub(_replace_bool_cmp, out)
    out = re.sub(r"\bLTRIM\s*\(\s*RTRIM\s*\(([^()]*)\)\s*\)", r"TRIM(\1)", out, flags=re.IGNORECASE)
    out = re.sub(r"\bISNULL\s*\(", "COALESCE(", out, flags=re.IGNORECASE)
    out = re.sub(r"\bGETDATE\s*\(\s*\)", "NOW()", out, flags=re.IGNORECASE)
    out = re.sub(r"\bYEAR\s*\(\s*([A-Za-z0-9_.]+)\s*\)", r"EXTRACT(YEAR FROM \1)::INT", out, flags=re.IGNORECASE)
    out = re.sub(r"\bMONTH\s*\(\s*([A-Za-z0-9_.]+)\s*\)", r"EXTRACT(MONTH FROM \1)::INT", out, flags=re.IGNORECASE)

    # Convert T-SQL CONVERT(type, expr) -> CAST(expr AS pg_type)
    def _replace_convert(match: re.Match[str]) -> str:
        t = match.group(1).strip().lower()
        expr_inner = match.group(2).strip()
        pg_t = {
            "date": "DATE",
            "money": "NUMERIC(19,4)",
            "int": "INT",
            "decimal": "NUMERIC",
            "numeric": "NUMERIC",
            "float": "DOUBLE PRECISION",
            "varchar": "TEXT",
            "nvarchar": "TEXT",
        }.get(t, t.upper())
        return f"CAST({expr_inner} AS {pg_t})"

    out = re.sub(
        r"\bCONVERT\s*\(\s*([A-Za-z]+)\s*,\s*([^,()]+(?:\([^()]*\)[^,()]*)?)\s*\)",
        _replace_convert,
        out,
        flags=re.IGNORECASE,
    )

    # Convert T-SQL DATEADD(unit, n, expr) -> (expr::DATE + ((n)::TEXT || ' unit')::INTERVAL)::DATE
    def _replace_dateadd(match: re.Match[str]) -> str:
        unit_raw = match.group(1).strip().lower()
        unit = {"day": "days", "dd": "days", "d": "days", "mm": "months", "month": "months", "m": "months", "yy": "years", "yyyy": "years", "year": "years"}.get(unit_raw, "days")
        qty = match.group(2).strip()
        dt = match.group(3).strip()
        return f"(({dt})::DATE + (({qty})::TEXT || ' {unit}')::INTERVAL)::DATE"

    out = re.sub(
        r"\bDATEADD\s*\(\s*([A-Za-z]+)\s*,\s*([^,]+?)\s*,\s*([^)]+?)\s*\)",
        _replace_dateadd,
        out,
        flags=re.IGNORECASE,
    )

    # String concatenation '+' adjacent to string literals -> '||'
    for _ in range(4):
        out = re.sub(r"('(?:''|[^'])*')\s*\+", r"\1 ||", out)
        out = re.sub(r"\+\s*('(?:''|[^'])*')", r"|| \1", out)

    # LIKE '%::Param::%' -> LIKE '%' || COALESCE(CAST(::Param:: AS TEXT), '') || '%'
    out = re.sub(
        r"'%(::[A-Za-z0-9_]+::)%'",
        r"'%' || COALESCE(CAST(\1 AS TEXT), '') || '%'",
        out,
    )

    # Cast ::ADate:: / ::BDate:: / ::_CCID:: / ::AYear::*12+::AMonth:: / ::tahun:: / ::_USERID:: safely for PostgreSQL
    out = re.sub(
        r"\bbetween\s+(::[AB]Date::)\s+and\s+(::[AB]Date::)",
        r"BETWEEN CAST(NULLIF(CAST(\1 AS TEXT), '') AS DATE) AND CAST(NULLIF(CAST(\2 AS TEXT), '') AS DATE)",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(
        r"(::AYear::)\s*\*\s*12\s*\+\s*(::AMonth::)",
        r"(CAST(NULLIF(CAST(\1 AS TEXT), '') AS INT) * 12 + CAST(NULLIF(CAST(\2 AS TEXT), '') AS INT))",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(
        r"(=\s*)(::_CCID::|::_USERID::|::tahun::)",
        r"\1CAST(NULLIF(CAST(\2 AS TEXT), '') AS INT)",
        out,
        flags=re.IGNORECASE,
    )
    return out


def _to_bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "t"):
        return True
    if s in ("0", "false", "no", "f", ""):
        return False
    return default


def _to_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def build_dsn(cli_dsn: str | None) -> str:
    if cli_dsn:
        return cli_dsn
    env_url = os.environ.get("DATABASE_URL")
    if env_url:
        return env_url
    host = os.environ.get("DB_HOST", "127.0.0.1")
    port = os.environ.get("DB_PORT", "5432")
    dbname = os.environ.get("DB_NAME", "erp_db")
    user = os.environ.get("DB_ADMIN_USER") or os.environ.get("POSTGRES_USER") or "erp_admin"
    password = os.environ.get("DB_ADMIN_PASSWORD") or os.environ.get("POSTGRES_PASSWORD") or "erp_dev_password"
    return f"postgresql://{user}:{password}@{host}:{port}/{dbname}"


def load_metadata(dsn: str, metadata_path: Path, dev_admin_password: str, dev_user_password: str) -> dict[str, int]:
    with metadata_path.open("r", encoding="utf-8") as f:
        meta = json.load(f)

    counts: dict[str, int] = {}

    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            # 1. user_level
            user_levels = meta.get("user_level", [])
            for row in user_levels:
                lvl_id = _to_int(row.get("lvl_id"))
                lvl_name = (row.get("user_group") or "").strip()
                if not lvl_name:
                    continue
                cur.execute(
                    """
                    INSERT INTO system.user_level (level_id, level_name)
                    OVERRIDING SYSTEM VALUE
                    VALUES (%s, %s)
                    ON CONFLICT (level_id) DO UPDATE SET level_name = EXCLUDED.level_name
                    """,
                    (lvl_id, lvl_name),
                )
            counts["user_level"] = len(user_levels)

            # 2. control_objects
            control_objects = meta.get("control_objects", [])
            for row in control_objects:
                cur.execute(
                    """
                    INSERT INTO system.control_objects (
                        object_id, object_parent, object_caption, object_command,
                        object_display, object_visible, object_strid, object_icon, object_shortcut
                    )
                    OVERRIDING SYSTEM VALUE
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (object_id) DO UPDATE SET
                        object_parent = EXCLUDED.object_parent,
                        object_caption = EXCLUDED.object_caption,
                        object_command = EXCLUDED.object_command,
                        object_display = EXCLUDED.object_display,
                        object_visible = EXCLUDED.object_visible,
                        object_strid = EXCLUDED.object_strid,
                        object_icon = EXCLUDED.object_icon,
                        object_shortcut = EXCLUDED.object_shortcut
                    """,
                    (
                        _to_int(row.get("object_id")),
                        _to_int(row.get("object_parent"), 0),
                        (row.get("object_caption") or ""),
                        (row.get("object_command") or ""),
                        row.get("object_display"),
                        (row.get("object_visible") or "None"),
                        (row.get("object_strid") or ""),
                        row.get("object_icon"),
                        row.get("object_shortcut"),
                    ),
                )
            counts["control_objects"] = len(control_objects)

            # 3. form_headers
            form_headers = meta.get("form_headers", [])
            valid_hdr_ids: set[int] = set()
            for row in form_headers:
                hdr_id = _to_int(row.get("hdr_id"))
                valid_hdr_ids.add(hdr_id)
                hdr_code = (row.get("hdr_code") or "").strip()
                hdr_basetable = translate_table_ref(row.get("hdr_basetable"))
                hdr_expr = _PILOT_HDR_EXPR_OVERRIDES.get(
                    hdr_id, translate_sql_expr(row.get("hdr_expr"))
                )
                cur.execute(
                    """
                    INSERT INTO system.form_headers (
                        hdr_id, hdr_code, hdr_cap, hdr_type, hdr_level, dtl_code,
                        hdr_basetable, hdr_expr, doc_header, hdr_addremove, dtl_journal, param1
                    )
                    OVERRIDING SYSTEM VALUE
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (hdr_id) DO UPDATE SET
                        hdr_code = EXCLUDED.hdr_code,
                        hdr_cap = EXCLUDED.hdr_cap,
                        hdr_type = EXCLUDED.hdr_type,
                        hdr_level = EXCLUDED.hdr_level,
                        dtl_code = EXCLUDED.dtl_code,
                        hdr_basetable = EXCLUDED.hdr_basetable,
                        hdr_expr = EXCLUDED.hdr_expr,
                        doc_header = EXCLUDED.doc_header,
                        hdr_addremove = EXCLUDED.hdr_addremove,
                        dtl_journal = EXCLUDED.dtl_journal,
                        param1 = EXCLUDED.param1
                    """,
                    (
                        hdr_id,
                        hdr_code,
                        (row.get("hdr_cap") or ""),
                        (row.get("hdr_type") or "").strip(),
                        (row.get("hdr_level") or "None"),
                        row.get("dtl_code"),
                        hdr_basetable,
                        hdr_expr,
                        row.get("doc_header"),
                        _to_bool(row.get("hdr_addremove"), True),
                        _to_bool(row.get("dtl_journal"), False),
                        row.get("param1"),
                    ),
                )
            counts["form_headers"] = len(form_headers)

            # 4. form_browsers
            form_browsers = meta.get("form_browsers", [])
            for row in form_browsers:
                col_type = row.get("col_type")
                col_name = (row.get("col_name") or "").strip().lower()
                cur.execute(
                    """
                    INSERT INTO system.form_browsers (
                        col_id, hdr_id, col_order, col_name, col_cap, col_type,
                        col_uitype, col_datatype, col_scale, col_width, col_hide, col_key, col_readonly
                    )
                    OVERRIDING SYSTEM VALUE
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (col_id) DO UPDATE SET
                        hdr_id = EXCLUDED.hdr_id,
                        col_order = EXCLUDED.col_order,
                        col_name = EXCLUDED.col_name,
                        col_cap = EXCLUDED.col_cap,
                        col_type = EXCLUDED.col_type,
                        col_uitype = EXCLUDED.col_uitype,
                        col_datatype = EXCLUDED.col_datatype,
                        col_scale = EXCLUDED.col_scale,
                        col_width = EXCLUDED.col_width,
                        col_hide = EXCLUDED.col_hide,
                        col_key = EXCLUDED.col_key,
                        col_readonly = EXCLUDED.col_readonly
                    """,
                    (
                        _to_int(row.get("col_id")),
                        _to_int(row.get("hdr_id")),
                        _to_int(row.get("col_order"), 0),
                        col_name,
                        row.get("col_cap"),
                        col_type,
                        row.get("col_uitype"),
                        row.get("col_datatype") or col_type,
                        _to_int(row.get("col_scale"), 0),
                        _to_int(row.get("col_width"), 100),
                        _to_bool(row.get("col_hide"), False),
                        _to_int(row.get("col_key"), 0),
                        _to_bool(row.get("col_readonly"), True),
                    ),
                )
            counts["form_browsers"] = len(form_browsers)

            # 5. form_details
            form_details = meta.get("form_details", [])
            for row in form_details:
                hdr_id_val = _to_int(row.get("hdr_id"))
                uitype = (row.get("col_uitype") or "text").strip()
                col_expr = row.get("col_controlexpr")
                col_name = (row.get("col_name") or "").strip().lower()
                if uitype.lower() in ("comboquery", "xcomboquery") and col_expr:
                    col_expr = _COMBOQUERY_OVERRIDES.get(
                        (hdr_id_val, col_name), translate_sql_expr(col_expr)
                    )
                cur.execute(
                    """
                    INSERT INTO system.form_details (
                        col_id, hdr_id, col_order, tab_name, col_name, col_caption,
                        col_uitype, col_datatype, col_scale, col_width, col_pk,
                        col_readonly, col_hide, col_update, col_offset, col_controlexpr, col_defaultvalue
                    )
                    OVERRIDING SYSTEM VALUE
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (col_id) DO UPDATE SET
                        hdr_id = EXCLUDED.hdr_id,
                        col_order = EXCLUDED.col_order,
                        tab_name = EXCLUDED.tab_name,
                        col_name = EXCLUDED.col_name,
                        col_caption = EXCLUDED.col_caption,
                        col_uitype = EXCLUDED.col_uitype,
                        col_datatype = EXCLUDED.col_datatype,
                        col_scale = EXCLUDED.col_scale,
                        col_width = EXCLUDED.col_width,
                        col_pk = EXCLUDED.col_pk,
                        col_readonly = EXCLUDED.col_readonly,
                        col_hide = EXCLUDED.col_hide,
                        col_update = EXCLUDED.col_update,
                        col_offset = EXCLUDED.col_offset,
                        col_controlexpr = EXCLUDED.col_controlexpr,
                        col_defaultvalue = EXCLUDED.col_defaultvalue
                    """,
                    (
                        _to_int(row.get("col_id")),
                        _to_int(row.get("hdr_id")),
                        _to_int(row.get("col_order"), 0),
                        (row.get("tab_name") or "General"),
                        col_name,
                        row.get("col_caption"),
                        uitype or "text",
                        row.get("col_datatype"),
                        _to_int(row.get("col_scale"), 0),
                        _to_int(row.get("col_length"), 100),
                        _to_int(row.get("col_PK", row.get("col_pk")), 0),
                        _to_bool(row.get("col_readonly"), False),
                        _to_bool(row.get("col_hide"), False),
                        _to_bool(row.get("col_update"), False),
                        _to_int(row.get("col_offset"), 0),
                        col_expr,
                        row.get("col_defaultvalue"),
                    ),
                )
            counts["form_details"] = len(form_details)

            # 6. form_grids
            form_grids = meta.get("form_grids", [])
            for row in form_grids:
                col_name = (row.get("col_name") or "").strip().lower()
                cur.execute(
                    """
                    INSERT INTO system.form_grids (
                        col_id, hdr_id, col_order, col_name, col_cap, col_uitype,
                        col_datatype, col_scale, col_width, col_uiwidth, col_hide, col_readonly,
                        col_update, col_key, col_controlexpr
                    )
                    OVERRIDING SYSTEM VALUE
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (col_id) DO UPDATE SET
                        hdr_id = EXCLUDED.hdr_id,
                        col_order = EXCLUDED.col_order,
                        col_name = EXCLUDED.col_name,
                        col_cap = EXCLUDED.col_cap,
                        col_uitype = EXCLUDED.col_uitype,
                        col_datatype = EXCLUDED.col_datatype,
                        col_scale = EXCLUDED.col_scale,
                        col_width = EXCLUDED.col_width,
                        col_uiwidth = EXCLUDED.col_uiwidth,
                        col_hide = EXCLUDED.col_hide,
                        col_readonly = EXCLUDED.col_readonly,
                        col_update = EXCLUDED.col_update,
                        col_key = EXCLUDED.col_key,
                        col_controlexpr = EXCLUDED.col_controlexpr
                    """,
                    (
                        _to_int(row.get("col_id")),
                        _to_int(row.get("hdr_id")),
                        _to_int(row.get("col_order"), 0),
                        col_name,
                        row.get("col_cap"),
                        (row.get("col_uitype") or "text"),
                        row.get("col_datatype"),
                        _to_int(row.get("col_scale"), 0),
                        _to_int(row.get("col_width"), 100),
                        _to_int(row.get("col_uiwidth"), 100),
                        _to_bool(row.get("col_hide"), False),
                        _to_bool(row.get("col_readonly"), False),
                        _to_bool(row.get("col_update"), False),
                        _to_int(row.get("col_key"), 0),
                        row.get("col_controlexpr"),
                    ),
                )
            counts["form_grids"] = len(form_grids)

            # 7. form_variables
            form_variables = meta.get("form_variables", [])
            for row in form_variables:
                cur.execute(
                    """
                    INSERT INTO system.form_variables (
                        var_id, hdr_id, var_order, var_name, var_remark, var_uitype,
                        var_datatype, var_aggr, var_controlexpr, var_nullable, var_hide
                    )
                    OVERRIDING SYSTEM VALUE
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (var_id) DO UPDATE SET
                        hdr_id = EXCLUDED.hdr_id,
                        var_order = EXCLUDED.var_order,
                        var_name = EXCLUDED.var_name,
                        var_remark = EXCLUDED.var_remark,
                        var_uitype = EXCLUDED.var_uitype,
                        var_datatype = EXCLUDED.var_datatype,
                        var_aggr = EXCLUDED.var_aggr,
                        var_controlexpr = EXCLUDED.var_controlexpr,
                        var_nullable = EXCLUDED.var_nullable,
                        var_hide = EXCLUDED.var_hide
                    """,
                    (
                        _to_int(row.get("var_id")),
                        _to_int(row.get("hdr_id")),
                        _to_int(row.get("var_order"), 0),
                        (row.get("var_name") or "").strip(),
                        row.get("var_remark"),
                        row.get("var_uitype"),
                        row.get("var_datatype"),
                        row.get("var_aggr"),
                        row.get("var_controlexpr"),
                        _to_bool(row.get("var_nullable"), True),
                        _to_bool(row.get("var_hide"), False),
                    ),
                )
            counts["form_variables"] = len(form_variables)

            # 8. form_commands
            form_commands = meta.get("form_commands", [])
            for row in form_commands:
                cmd_id = _to_int(row.get("cmd_id"))
                cmd_expr = translate_command_expr(cmd_id, row.get("cmd_controlexpr"))
                cur.execute(
                    """
                    INSERT INTO system.form_commands (
                        cmd_id, hdr_id, cmd_order, cmd_name, cmd_type,
                        cmd_message, cmd_privilege, cmd_controlexpr
                    )
                    OVERRIDING SYSTEM VALUE
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (cmd_id) DO UPDATE SET
                        hdr_id = EXCLUDED.hdr_id,
                        cmd_order = EXCLUDED.cmd_order,
                        cmd_name = EXCLUDED.cmd_name,
                        cmd_type = EXCLUDED.cmd_type,
                        cmd_message = EXCLUDED.cmd_message,
                        cmd_privilege = EXCLUDED.cmd_privilege,
                        cmd_controlexpr = EXCLUDED.cmd_controlexpr
                    """,
                    (
                        cmd_id,
                        _to_int(row.get("hdr_id")),
                        _to_int(row.get("cmd_order"), 0),
                        (row.get("cmd_name") or ""),
                        row.get("cmd_type"),
                        row.get("cmd_message"),
                        (row.get("cmd_privilege") or "None"),
                        cmd_expr,
                    ),
                )
            counts["form_commands"] = len(form_commands)

            # 9. flow_document
            flow_documents = meta.get("flow_document", [])
            for row in flow_documents:
                raw_hdr_id = row.get("hdr_id")
                fk_hdr_id = _to_int(raw_hdr_id) if raw_hdr_id is not None and _to_int(raw_hdr_id) in valid_hdr_ids else None
                cur.execute(
                    """
                    INSERT INTO system.flow_document (
                        doctype_id, doctype_header, doctype_desc, doctype_table,
                        hdr_id, hdr_journal, created_date
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, COALESCE(%s::DATE, CURRENT_DATE))
                    ON CONFLICT (doctype_id) DO UPDATE SET
                        doctype_header = EXCLUDED.doctype_header,
                        doctype_desc = EXCLUDED.doctype_desc,
                        doctype_table = EXCLUDED.doctype_table,
                        hdr_id = EXCLUDED.hdr_id,
                        hdr_journal = EXCLUDED.hdr_journal
                    """,
                    (
                        _to_int(row.get("doctype_id")),
                        (row.get("doctype_header") or "").strip(),
                        (row.get("doctype_desc") or "").strip(),
                        translate_table_ref(row.get("doctype_table")) or "",
                        fk_hdr_id,
                        _to_bool(row.get("hdr_journal"), False),
                        row.get("created_date"),
                    ),
                )
            counts["flow_document"] = len(flow_documents)

            # 10. flow_state
            flow_states = meta.get("flow_state", [])
            for row in flow_states:
                cur.execute(
                    """
                    INSERT INTO system.flow_state (
                        state_id, doctype_id, docflow_seq, flow_state,
                        proc_notify, state_visible, state_readwrite, state_idx
                    )
                    OVERRIDING SYSTEM VALUE
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (doctype_id, docflow_seq) DO UPDATE SET
                        flow_state = EXCLUDED.flow_state,
                        proc_notify = EXCLUDED.proc_notify,
                        state_visible = EXCLUDED.state_visible,
                        state_readwrite = EXCLUDED.state_readwrite,
                        state_idx = EXCLUDED.state_idx
                    """,
                    (
                        _to_int(row.get("state_id")),
                        _to_int(row.get("doctype_id")),
                        _to_int(row.get("docflow_seq")),
                        (row.get("flow_state") or ""),
                        (row.get("proc_notify") or ""),
                        (row.get("state_visible") or "All"),
                        (row.get("state_readwrite") or "None"),
                        _to_int(row.get("state_idx"), 0),
                    ),
                )
            counts["flow_state"] = len(flow_states)

            # 11. flow_logic
            flow_logic = meta.get("flow_logic", [])
            for row in flow_logic:
                cur.execute(
                    """
                    INSERT INTO system.flow_logic (
                        logic_id, doctype_id, logic_idx, prev_seq, next_seq,
                        logic_desc, seq_privilege, proc_check, proc_update, proc_fail
                    )
                    OVERRIDING SYSTEM VALUE
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (logic_id) DO UPDATE SET
                        doctype_id = EXCLUDED.doctype_id,
                        logic_idx = EXCLUDED.logic_idx,
                        prev_seq = EXCLUDED.prev_seq,
                        next_seq = EXCLUDED.next_seq,
                        logic_desc = EXCLUDED.logic_desc,
                        seq_privilege = EXCLUDED.seq_privilege,
                        proc_check = EXCLUDED.proc_check,
                        proc_update = EXCLUDED.proc_update,
                        proc_fail = EXCLUDED.proc_fail
                    """,
                    (
                        _to_int(row.get("logic_id")),
                        _to_int(row.get("doctype_id")),
                        _to_int(row.get("logic_idx"), 0),
                        _to_int(row.get("prev_seq"), 0),
                        _to_int(row.get("next_seq"), 0),
                        (row.get("logic_desc") or ""),
                        (row.get("seq_privilege") or "None"),
                        (row.get("proc_check") or ""),
                        (row.get("proc_update") or ""),
                        (row.get("proc_fail") or ""),
                    ),
                )
            counts["flow_logic"] = len(flow_logic)

            # 12. Seed dev test users with Argon2id hashes
            dev_users = [
                ("admin", "System Administrator", dev_admin_password, "General,Admin", 1, 1, 1),
                ("sales", "Sales User", dev_user_password, "General,Sales", 1, 1, 1),
            ]
            for login, name, raw_pw, roles, cc_id, div_id, ware_id in dev_users:
                pw_hash = hash_password(raw_pw)
                cur.execute(
                    """
                    INSERT INTO system.user_management (
                        user_login, user_name, user_password, user_level,
                        cc_id, div_id, ware_id, is_active
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE)
                    ON CONFLICT (user_login) DO UPDATE SET
                        user_name = EXCLUDED.user_name,
                        user_password = EXCLUDED.user_password,
                        user_level = EXCLUDED.user_level,
                        cc_id = EXCLUDED.cc_id,
                        div_id = EXCLUDED.div_id,
                        ware_id = EXCLUDED.ware_id,
                        is_active = TRUE
                    """,
                    (login, name, pw_hash, roles, cc_id, div_id, ware_id),
                )
            counts["dev_users"] = len(dev_users)

            # 13. Sync all system.* IDENTITY sequences
            seq_tables = [
                ("system.user_level", "level_id"),
                ("system.user_management", "user_id"),
                ("system.control_objects", "object_id"),
                ("system.form_headers", "hdr_id"),
                ("system.form_browsers", "col_id"),
                ("system.form_details", "col_id"),
                ("system.form_grids", "col_id"),
                ("system.form_variables", "var_id"),
                ("system.form_commands", "cmd_id"),
                ("system.flow_state", "state_id"),
                ("system.flow_logic", "logic_id"),
                ("system.flow_history", "flow_id"),
            ]
            for tbl, col in seq_tables:
                cur.execute(
                    f"SELECT setval(pg_get_serial_sequence('{tbl}', '{col}'), "
                    f"COALESCE((SELECT MAX({col}) FROM {tbl}), 1))"
                )

        conn.commit()

    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Load migration/system_metadata.json into PostgreSQL 16.")
    parser.add_argument(
        "--input",
        type=Path,
        default=ROOT_DIR / "migration" / "system_metadata.json",
        help="Path to system_metadata.json",
    )
    parser.add_argument("--dsn", type=str, default=None, help="PostgreSQL connection DSN")
    parser.add_argument(
        "--admin-password",
        type=str,
        default=os.environ.get("DEV_ADMIN_PASSWORD", "admin123"),
        help="Password for seeded dev admin user",
    )
    parser.add_argument(
        "--sales-password",
        type=str,
        default=os.environ.get("DEV_SALES_PASSWORD", "sales123"),
        help="Password for seeded dev sales user",
    )
    args = parser.parse_args()

    dsn = build_dsn(args.dsn)
    counts = load_metadata(dsn, args.input, args.admin_password, args.sales_password)
    print("Loaded system metadata into PostgreSQL:")
    for key, count in counts.items():
        print(f"  {key:18s}: {count}")


if __name__ == "__main__":
    main()

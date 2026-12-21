# 01. SQL Server Surface Audit & Metadata Extraction

Before translating a single view, TVF, or stored procedure to PostgreSQL, **measure the exact active surface** in SQL Server. Legacy ERPs typically accumulate 40%–60% dead/archived objects (`tidak dipakai`, `.dev`, `.YYMMDD` backups) that you should **skip entirely**.

---

## 1. Automated Read-Only Audit Script (`scripts/audit_sqlserver_surface.py`)

Run this script on a machine with ODBC access to your staging/source SQL Server. It executes **strictly read-only `SELECT`s** and writes:
- `migration/inventory.json` — full machine-readable dump (including SQL definitions of every referenced view, TVF, trigger, and stored procedure).
- `migration/inventory.md` — human-readable summary grouped by module, ranked by porting effort.

```python
"""
Read-only SQL Server surface inventory for PostgreSQL migration.
Usage:
    PYTHONPATH=. python scripts/audit_sqlserver_surface.py
Outputs:
    migration/inventory.json
    migration/inventory.md
"""
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.core.db import engine

OUT_DIR = Path("migration")
OUT_DIR.mkdir(parents=True, exist_ok=True)

EXCLUDE_PATTERNS = [
    lambda c: "tidak dipakai" in c.lower(),
    lambda c: bool(re.search(r"\.\d{6}$", c)),
    lambda c: any(seg.lower() == "dev" for seg in c.split(".")),
]

OBJ_REF_RE = re.compile(
    r"(?:FROM|JOIN|EXEC(?:UTE)?)\s+(\[?[\w.]+\]?\.\[?[\w.]+\]?)",
    re.IGNORECASE,
)


def is_excluded(code: str) -> bool:
    c = (code or "").strip()
    return not c or any(p(c) for p in EXCLUDE_PATTERNS)


def normalize_obj_name(raw: str) -> str:
    return raw.strip().replace("[", "").replace("]", "")


def main() -> None:
    with engine.connect() as conn:
        # 1. Active screens from Form.Headers & Control.Objects
        headers = [
            dict(r)
            for r in conn.execute(
                text(
                    """
                    SELECT hdr_id, LTRIM(RTRIM(hdr_code)) AS hdr_code, hdr_type,
                           hdr_level, dtl_code, hdr_basetable, hdr_expr, doc_header
                    FROM [System].[Form.Headers]
                    """
                )
            ).mappings().all()
        ]
        active_headers = [h for h in headers if not is_excluded(h["hdr_code"])]
        active_hdr_ids = {h["hdr_id"] for h in active_headers}

        # 2. Active Form.Commands & Form.Details (comboquery)
        commands = [
            dict(r)
            for r in conn.execute(
                text(
                    """
                    SELECT cmd_id, hdr_id, cmd_name, cmd_privilege, cmd_controlexpr
                    FROM [System].[Form.Commands]
                    """
                )
            ).mappings().all()
            if r["hdr_id"] in active_hdr_ids
        ]

        combo_fields = [
            dict(r)
            for r in conn.execute(
                text(
                    """
                    SELECT hdr_id, col_name, col_uitype, col_controlexpr
                    FROM [System].[Form.Details]
                    WHERE LOWER(ISNULL(col_uitype, '')) IN ('comboquery', 'xcomboquery')
                    """
                )
            ).mappings().all()
            if r["hdr_id"] in active_hdr_ids
        ]

        # 3. Flow.Document & Flow.Logic routines
        flow_logic = [
            dict(r)
            for r in conn.execute(
                text(
                    """
                    SELECT logic_id, doctype_id, prev_seq, next_seq, logic_desc,
                           seq_privilege, proc_check, proc_update, proc_fail
                    FROM [System].[Flow.Logic]
                    """
                )
            ).mappings().all()
        ]

        # 4. All SQL Server objects + definitions
        all_objects = [
            dict(r)
            for r in conn.execute(
                text(
                    """
                    SELECT s.name AS schema_name,
                           o.name AS object_name,
                           s.name + '.' + o.name AS full_name,
                           RTRIM(o.type) AS obj_type,
                           o.type_desc,
                           OBJECT_DEFINITION(o.object_id) AS definition
                    FROM sys.objects o
                    JOIN sys.schemas s ON s.schema_id = o.schema_id
                    WHERE o.is_ms_shipped = 0
                      AND o.type IN ('U', 'V', 'IF', 'TF', 'FN', 'P', 'TR')
                    ORDER BY s.name, o.type, o.name
                    """
                )
            ).mappings().all()
        ]
        obj_by_lower = {o["full_name"].lower(): o for o in all_objects}

        # 5. Custom UDTs
        udts = [
            dict(r)
            for r in conn.execute(
                text(
                    """
                    SELECT s.name AS schema_name, t.name AS udt_name,
                           bt.name AS base_type, t.max_length, t.precision, t.scale, t.is_nullable
                    FROM sys.types t
                    JOIN sys.schemas s ON s.schema_id = t.schema_id
                    JOIN sys.types bt ON bt.user_type_id = t.system_type_id AND bt.user_type_id = bt.system_type_id
                    WHERE t.is_user_defined = 1
                    ORDER BY s.name, t.name
                    """
                )
            ).mappings().all()
        ]

        # 6. Computed columns
        computed_cols = [
            dict(r)
            for r in conn.execute(
                text(
                    """
                    SELECT s.name + '.' + t.name AS table_name,
                           c.name AS column_name,
                           cc.definition,
                           cc.is_persisted
                    FROM sys.computed_columns cc
                    JOIN sys.columns c ON c.object_id = cc.object_id AND c.column_id = cc.column_id
                    JOIN sys.tables t ON t.object_id = cc.object_id
                    JOIN sys.schemas s ON s.schema_id = t.schema_id
                    ORDER BY table_name, column_name
                    """
                )
            ).mappings().all()
        ]

        # 7. Triggers mapped to parent tables
        triggers = [
            dict(r)
            for r in conn.execute(
                text(
                    """
                    SELECT s.name + '.' + t.name AS parent_table,
                           tr.name AS trigger_name,
                           tr.is_disabled,
                           OBJECT_DEFINITION(tr.object_id) AS definition
                    FROM sys.triggers tr
                    JOIN sys.tables t ON t.object_id = tr.parent_id
                    JOIN sys.schemas s ON s.schema_id = t.schema_id
                    WHERE tr.is_ms_shipped = 0
                    ORDER BY parent_table, trigger_name
                    """
                )
            ).mappings().all()
        ]

        # 8. Object dependency edges (sys.sql_expression_dependencies)
        deps_rows = conn.execute(
            text(
                """
                SELECT DISTINCT
                    s1.name + '.' + o1.name AS src,
                    COALESCE(d.referenced_schema_name, 'dbo') + '.' + d.referenced_entity_name AS dst
                FROM sys.sql_expression_dependencies d
                JOIN sys.objects o1 ON o1.object_id = d.referencing_id
                JOIN sys.schemas s1 ON s1.schema_id = o1.schema_id
                WHERE o1.is_ms_shipped = 0
                """
            )
        ).all()
        dep_graph: dict[str, set[str]] = defaultdict(set)
        for src, dst in deps_rows:
            dep_graph[src.lower()].add(dst.lower())

    # Collect directly referenced objects from active screens, commands, comboqueries, flow_logic
    roots: set[str] = {"system.flow.execute"}
    for h in active_headers:
        for field in (h.get("hdr_basetable") or "", h.get("hdr_expr") or ""):
            if "." in field and "select" not in field.lower():
                roots.add(normalize_obj_name(field).lower())
            for m in OBJ_REF_RE.finditer(field):
                roots.add(normalize_obj_name(m.group(1)).lower())

    for cmd in commands:
        for m in OBJ_REF_RE.finditer(cmd.get("cmd_controlexpr") or ""):
            roots.add(normalize_obj_name(m.group(1)).lower())

    for cf in combo_fields:
        for m in OBJ_REF_RE.finditer(cf.get("col_controlexpr") or ""):
            roots.add(normalize_obj_name(m.group(1)).lower())

    for fl in flow_logic:
        for col in ("proc_check", "proc_update", "proc_fail"):
            val = (fl.get(col) or "").strip()
            if val:
                roots.add(normalize_obj_name(val).lower())

    # Transitive closure over dep_graph to find all reachable DB objects
    reachable: set[str] = set()
    stack = list(roots)
    while stack:
        cur = stack.pop()
        if cur in reachable:
            continue
        reachable.add(cur)
        for nxt in dep_graph.get(cur, ()):
            if nxt not in reachable:
                stack.append(nxt)

    active_objects = [o for o in all_objects if o["full_name"].lower() in reachable]
    by_type_all = defaultdict(int)
    by_type_active = defaultdict(int)
    by_schema_active: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for o in all_objects:
        by_type_all[o["obj_type"]] += 1
    for o in active_objects:
        by_type_active[o["obj_type"]] += 1
        by_schema_active[o["schema_name"]][o["obj_type"]] += 1

    inventory: dict[str, Any] = {
        "counts": {
            "screens_total": len(headers),
            "screens_active": len(active_headers),
            "commands_active": len(commands),
            "combo_queries_active": len(combo_fields),
            "flow_logic_rows": len(flow_logic),
            "udts": len(udts),
            "computed_columns": len(computed_cols),
            "triggers_total": len(triggers),
            "objects_all": dict(by_type_all),
            "objects_active": dict(by_type_active),
        },
        "udts": udts,
        "computed_columns": computed_cols,
        "triggers": triggers,
        "active_objects": active_objects,
        "active_commands": commands,
        "flow_logic": flow_logic,
    }

    (OUT_DIR / "inventory.json").write_text(
        json.dumps(inventory, indent=2, default=str), encoding="utf-8"
    )

    lines = [
        "# SQL Server Migration Surface Inventory",
        "",
        "## Summary (All vs. Actively Reachable)",
        f"- Screens: **{len(active_headers)}** active / {len(headers)} total",
        f"- Active Commands: **{len(commands)}** | Active ComboQueries: **{len(combo_fields)}** | Flow Logic rows: **{len(flow_logic)}**",
        f"- Custom UDTs: **{len(udts)}** | Computed Columns: **{len(computed_cols)}** | Triggers: **{len(triggers)}**",
        "",
        "| Object Type | Total in DB | Actively Reachable |",
        "|---|---:|---:|",
    ]
    labels = {
        "U": "Tables (U)",
        "V": "Views (V)",
        "IF": "Inline TVFs (IF)",
        "TF": "Multi-Statement TVFs (TF)",
        "FN": "Scalar Functions (FN)",
        "P": "Stored Procedures (P)",
        "TR": "Triggers (TR)",
    }
    for code, label in labels.items():
        lines.append(f"| {label} | {by_type_all[code]} | **{by_type_active[code]}** |")

    lines += ["", "## Active Objects by Schema (Module)", "| Schema | U | V | IF | TF | FN | P |", "|---|---:|---:|---:|---:|---:|---:|"]
    for schema, counts in sorted(by_schema_active.items()):
        lines.append(
            f"| `{schema}` | {counts['U']} | {counts['V']} | {counts['IF']} | {counts['TF']} | {counts['FN']} | {counts['P']} |"
        )

    (OUT_DIR / "inventory.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {OUT_DIR / 'inventory.md'} and {OUT_DIR / 'inventory.json'}")


if __name__ == "__main__":
    main()
```

---

## 2. Automated Metadata SQL Translation Rules (`hdr_expr`, `col_controlexpr`, `cmd_controlexpr`)

When copying rows from SQL Server `[System].[Form.*]` into PostgreSQL `system.*`, run a deterministic translator over the stored SQL expressions and flag anything complex for manual review:

| T-SQL Pattern in Metadata | PostgreSQL Translation | Auto / Manual |
|---|---|---|
| `[Schema].[Table.Name]` | `"schema"."table_name"` (snake) or `"Schema"."Table.Name"` (legacy) | Auto |
| `ISNULL(a, b)` | `COALESCE(a, b)` | Auto |
| `GETDATE()` / `dbo.getlocaldate()` | `NOW()` / `(NOW() AT TIME ZONE 'Asia/Jakarta')` | Auto |
| `LTRIM(RTRIM(x))` | `TRIM(x)` | Auto |
| `LEN(x)` | `LENGTH(x)` | Auto |
| `SELECT TOP N ...` | `SELECT ... LIMIT N` | Auto |
| `DATEADD(day, n, d)` | `(d + (n || ' days')::interval)` | Semi-auto |
| `CONVERT(varchar, x, 103)` | `TO_CHAR(x, 'DD/MM/YYYY')` | Manual review |
| `EXEC [Sales].[Create_PL] ::DocID::, ::_USERID::` | `SELECT * FROM sales.create_pl(::DocID::, ::_USERID::)` *(or `PY:sales.create_pl`)* | Semi-auto |
| `NOLOCK` / `WITH (NOLOCK)` | *(remove — PostgreSQL MVCC readers never block writers!)* | Auto |
| `dbo.fn_name(...)` | `public.fn_name(...)` or `<schema>.fn_name(...)` | Auto |

> [!TIP]
> **Huge PostgreSQL bonus:** You can strip every `WITH (NOLOCK)` hint safely—PostgreSQL's MVCC never blocks `SELECT` queries behind writers.

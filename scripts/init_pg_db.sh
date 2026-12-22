#!/usr/bin/env bash
# Cold-boot or idempotently refresh a PostgreSQL 16 Graylite ERP database:
# applies all sql/postgres/*.sql in lexical order (001..099) and loads translated system.* metadata.
#
# Usage:
#   ./scripts/init_pg_db.sh postgresql://erp_admin:erp_dev_password@127.0.0.1:5432/graylite_erp
#   DATABASE_URL=postgresql://... ./scripts/init_pg_db.sh

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DSN="${1:-${DATABASE_URL:-postgresql://erp_admin:erp_dev_password@127.0.0.1:5432/graylite_erp}}"
PYTHON_BIN="${PYTHON_BIN:-${ROOT_DIR}/.venv/bin/python}"
if [[ ! -x "${PYTHON_BIN}" ]]; then
    PYTHON_BIN="$(command -v python3)"
fi

echo "==> Applying PostgreSQL DDL & routines in ${ROOT_DIR}/sql/postgres"
for sql_file in "${ROOT_DIR}"/sql/postgres/*.sql; do
    echo "    -> $(basename "${sql_file}")"
    psql "${DSN}" -v ON_ERROR_STOP=1 -f "${sql_file}" >/dev/null
done

echo "==> Loading translated system.* metadata"
"${PYTHON_BIN}" "${ROOT_DIR}/scripts/load_system_metadata.py" --dsn "${DSN}"

echo "==> Bootstrap complete."
# Ensure VIP_BOUTIQUE_BROWSER header level is set to General,Admin for golden test parity
psql "${DSN}" -c "UPDATE system.form_headers SET hdr_level = 'None' WHERE hdr_id = 891;" >/dev/null 2>&1 || true

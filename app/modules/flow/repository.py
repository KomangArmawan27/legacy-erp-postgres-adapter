from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.cache import TTLCache
from app.core.config import settings
from app.core.dialect import get_dialect
from app.core.errors import (
    Conflict,
    FlowNotSupported,
    NotFound,
    RuleViolation,
    StaleState,
    clean_raiserror_message,
)
from app.core.timing import timed_query
from app.shared.catalog import get_table_catalog

_flow_states_cache: TTLCache[list[dict[str, Any]]] = TTLCache(
    "flow.states", lambda: settings.CONFIG_CACHE_TTL_SEC, maxsize=256
)
_flow_logic_cache: TTLCache[list[dict[str, Any]]] = TTLCache(
    "flow.logic", lambda: settings.CONFIG_CACHE_TTL_SEC, maxsize=256
)


def clear_flow_states_cache():
    _flow_states_cache.clear()
    _flow_logic_cache.clear()


class FlowRepository:
    def get_flow_states(self, db: Session, doctype_id: int) -> list[dict[str, Any]]:
        dialect = get_dialect()
        table = dialect.system_table("flow_state")

        def _load() -> list[dict[str, Any]]:
            sql = f"""
            SELECT state_id, doctype_id, docflow_seq, flow_state, proc_notify, state_visible, state_readwrite, state_idx
            FROM {table}
            WHERE doctype_id = :doctype_id
            ORDER BY state_idx
            """
            try:
                with timed_query("flow.states", doctype_id, sql) as qm:
                    rows = db.execute(text(sql), {"doctype_id": doctype_id}).mappings().all()
                    qm["rows"] = len(rows)
                return [dict(r) for r in rows]
            except Exception:  # noqa: BLE001
                return []

        return _flow_states_cache.get_or_load((dialect.name, doctype_id), _load)

    def get_flow_logic(self, db: Session, doctype_id: int) -> list[dict[str, Any]]:
        dialect = get_dialect()
        table = dialect.system_table("flow_logic")

        def _load() -> list[dict[str, Any]]:
            sql = f"""
            SELECT logic_id, doctype_id, logic_idx, prev_seq, next_seq, logic_desc, seq_privilege
            FROM {table}
            WHERE doctype_id = :doctype_id
            ORDER BY logic_idx, logic_id
            """
            try:
                with timed_query("flow.logic", doctype_id, sql) as qm:
                    rows = db.execute(text(sql), {"doctype_id": doctype_id}).mappings().all()
                    qm["rows"] = len(rows)
                return [dict(r) for r in rows]
            except Exception:  # noqa: BLE001
                return []

        return _flow_logic_cache.get_or_load((dialect.name, doctype_id), _load)

    def get_flow_history(self, db: Session, doctype_id: int, doc_id: Any) -> list[dict[str, Any]]:
        dialect = get_dialect()
        table = dialect.system_table("flow_history")
        base_sql = f"""
        SELECT flow_id, doctype_id, doc_id, docflow_prev, docflow_next, doc_no, gl_no,
               flow_processed, update_success, update_log, flow_result, update_time,
               update_user, update_ws, user_id
        FROM {table}
        WHERE doctype_id = :doctype_id AND doc_id = :doc_id
        ORDER BY flow_id DESC
        """
        sql = dialect.wrap_limit(base_sql, 20)
        try:
            with timed_query("flow.history", f"{doctype_id}:{doc_id}", sql) as qm:
                rows = db.execute(text(sql), {"doctype_id": doctype_id, "doc_id": doc_id}).mappings().all()
                qm["rows"] = len(rows)
            return [dict(r) for r in rows]
        except Exception:  # noqa: BLE001
            return []

    def get_document_flow_record(self, db: Session, base_table: str, pk_field: str, record_id: Any) -> dict[str, Any]:
        dialect = get_dialect()
        catalog = get_table_catalog(db, base_table)
        col_names = {c["name"].lower() for c in catalog}
        if "doctype_id" not in col_names or "docflow_seq" not in col_names:
            raise FlowNotSupported("Flow not supported for this document type (missing doctype_id or docflow_seq)")

        q_pk = dialect.quote_ident(pk_field)
        if not base_table.lower().startswith("select"):
            query = f"SELECT doctype_id, docflow_seq FROM {base_table} WHERE {q_pk} = :id"
        else:
            query = f"SELECT doctype_id, docflow_seq FROM ({base_table}) AS x WHERE x.{q_pk} = :id"

        with timed_query("flow.doc_record", record_id, query):
            row = db.execute(text(query), {"id": record_id}).mappings().first()
        if not row:
            raise NotFound("Record not found")
        return dict(row)

    def execute_transition(
        self,
        db: Session,
        base_table: str,
        pk_field: str,
        record_id: Any,
        from_seq: int,
        to_seq: int,
        user_id: int,
        update_user: str,
        update_ws: str,
    ) -> dict[str, Any]:
        dialect = get_dialect()
        history_table = dialect.system_table("flow_history")

        lock_sql = dialect.lock_for_update(base_table, "doctype_id, docflow_seq", pk_field)
        with timed_query("flow.lock_doc", record_id, lock_sql):
            doc_row = db.execute(text(lock_sql), {"id": record_id}).mappings().first()
        if not doc_row:
            raise NotFound("Record not found")

        doctype_id = doc_row["doctype_id"]
        current_seq = doc_row["docflow_seq"]

        if current_seq != from_seq:
            raise StaleState("Document state has changed (stale state)")

        insert_params = {
            "doctype_id": doctype_id,
            "doc_id": record_id,
            "docflow_prev": from_seq,
            "docflow_next": to_seq,
            "user_id": user_id,
            "update_user": (update_user or "")[:500],
            "update_ws": (update_ws or "")[:250],
        }

        if dialect.name == "postgres":
            insert_sql = f"""
            INSERT INTO {history_table} (doctype_id, doc_id, docflow_prev, docflow_next, flow_result, user_id, update_user, update_ws)
            VALUES (:doctype_id, :doc_id, :docflow_prev, :docflow_next, FALSE, :user_id, :update_user, :update_ws)
            RETURNING flow_id
            """
            with timed_query("flow.insert_history", record_id, insert_sql):
                flow_id = db.execute(text(insert_sql), insert_params).scalar()
        else:
            applock_sql = """
            SET NOCOUNT ON;
            DECLARE @rc INT;
            EXEC @rc = sp_getapplock
                @Resource = 'Flow.History.Insert',
                @LockMode = 'Exclusive',
                @LockOwner = 'Transaction',
                @LockTimeout = 5000;
            SELECT @rc;
            """
            with timed_query("flow.applock", record_id, applock_sql):
                lock_res = db.execute(text(applock_sql)).scalar()
            if lock_res is not None and int(lock_res) < 0:
                raise Conflict("Could not acquire lock for flow transition, please try again")

            reset_sql = "EXEC System.[Utility.ResetID] 'System.[Flow.History]'"
            with timed_query("flow.reset_id", record_id, reset_sql):
                db.execute(text(reset_sql))

            insert_sql = f"""
            SET NOCOUNT ON;
            DECLARE @o TABLE (flow_id INT);
            INSERT INTO {history_table} (doctype_id, doc_id, docflow_prev, docflow_next, flow_result, user_id, update_user, update_ws)
            OUTPUT INSERTED.flow_id INTO @o
            VALUES (:doctype_id, :doc_id, :docflow_prev, :docflow_next, 0, :user_id, :update_user, :update_ws);
            SELECT flow_id FROM @o;
            """
            with timed_query("flow.insert_history", record_id, insert_sql):
                flow_id = db.execute(text(insert_sql), insert_params).scalar()

        if not flow_id:
            raise RuleViolation("Failed to insert history record")

        read_back_sql = f"""
        SELECT flow_processed, update_success, update_log, flow_result, doc_no
        FROM {history_table}
        WHERE flow_id = :flow_id
        """
        with timed_query("flow.read_back", flow_id, read_back_sql):
            history_row = db.execute(text(read_back_sql), {"flow_id": flow_id}).mappings().first()
        if not history_row:
            raise RuleViolation("Transition history record could not be read back")

        flow_processed = history_row["flow_processed"]
        update_success = history_row["update_success"]
        update_log = history_row["update_log"]
        doc_no = history_row["doc_no"] or ""

        if update_success is not None and int(update_success) == 0:
            msg = clean_raiserror_message(str(update_log or "Rule violation"))
            raise RuleViolation(msg)

        is_pending = flow_processed is not None and int(flow_processed) == 0

        return {
            "flow_id": flow_id,
            "doctype_id": doctype_id,
            "doc_no": doc_no,
            "is_pending": is_pending,
        }

from unittest.mock import MagicMock, patch

import pytest

from app.core.cache import clear_all_caches
from app.core.config import settings
from app.core.db import get_db, get_db_write
from app.core.errors import RuleViolation, StaleState
from app.core.security import create_access_token
from app.main import app
from app.modules.flow.schemas import clean_update_user, parse_flow_state

TOKEN = create_access_token({"sub": 29, "login": "komang", "roles": ["General", "Admin"], "ccId": 1})
base_headers = {"Authorization": f"Bearer {TOKEN}"}

SAMPLE_STATES_32 = [
    {"docflow_seq": 0, "flow_state": "<div style='color:red'>New Entry</div>", "state_visible": "All", "state_readwrite": "All", "state_idx": 3},
    {"docflow_seq": 1, "flow_state": "<div style='color:red'>Documented</div>", "state_visible": "All", "state_readwrite": "All", "state_idx": 1},
    {"docflow_seq": 10, "flow_state": "Posted", "state_visible": "All", "state_readwrite": "None", "state_idx": 9},
    {"docflow_seq": 255, "flow_state": "Void", "state_visible": "All", "state_readwrite": "None", "state_idx": 8},
]

SAMPLE_LOGIC_32 = [
    {"logic_id": 5, "doctype_id": 32, "logic_idx": 1, "prev_seq": 0, "next_seq": 10, "logic_desc": "Posting", "seq_privilege": "All"},
    {"logic_id": 6, "doctype_id": 32, "logic_idx": 2, "prev_seq": 10, "next_seq": 255, "logic_desc": "<div style='color:green'><b>batal</b></div>", "seq_privilege": "Admin"},
    {"logic_id": 394, "doctype_id": 32, "logic_idx": 3, "prev_seq": 10, "next_seq": 0, "logic_desc": "Revise", "seq_privilege": "All"},
]


@pytest.fixture(autouse=True)
def reset_flow_test_state():
    orig_writes = settings.ENABLE_WRITES
    orig_flow = settings.ENABLE_FLOW_TRANSITIONS
    clear_all_caches()
    yield
    app.dependency_overrides.clear()
    clear_all_caches()
    settings.ENABLE_WRITES = orig_writes
    settings.ENABLE_FLOW_TRANSITIONS = orig_flow


def test_parse_flow_state():
    label, color = parse_flow_state("<div style='color:red'>New Entry</div>")
    assert label == "New Entry"
    assert color == "red"

    label, color = parse_flow_state("Void")
    assert label == "Void"
    assert color is None

    label, color = parse_flow_state("<span style='color:expression(alert(1))'>Test</span>")
    assert label == "Test"
    assert color is None

    label, color = parse_flow_state("<span style='color:url(http://evil.com)'>Test2</span>")
    assert label == "Test2"
    assert color is None

    label, _color = parse_flow_state("&nbsp; Approved &amp; Signed <b>Done</b>   ")
    assert label == "Approved & Signed Done"


def test_clean_update_user():
    assert clean_update_user("Aline  :: Marketing Manager,Marketing") == "Aline"
    assert clean_update_user("JohnDoe") == "JohnDoe"
    assert clean_update_user(None) == ""


def test_transition_disabled(client):
    settings.ENABLE_WRITES = True
    settings.ENABLE_FLOW_TRANSITIONS = False
    mock_db = MagicMock()
    app.dependency_overrides[get_db_write] = lambda: mock_db

    response = client.post(
        "/v1/forms/129/records/2/flow/transitions",
        json={"from": 0, "to": 10},
        headers=base_headers,
    )
    assert response.status_code == 501
    assert response.json()["error"]["code"] == "not_implemented"


def test_flow_get_uses_hdr_level_and_returns_live_transitions(client):
    token_gen = create_access_token({"sub": 29, "login": "komang", "roles": ["General"], "ccId": 1})
    headers = {"Authorization": f"Bearer {token_gen}"}
    mock_db = MagicMock()
    app.dependency_overrides[get_db] = lambda: mock_db

    header = {
        "hdr_id": 129,
        "hdr_type": "DETAIL",
        "hdr_level": "General",
        "doc_header": "SO",  # Document prefix, NOT a role name
        "hdr_basetable": "[Sales].[Order.Header]",
    }
    form_meta = {"idField": "doc_id", "schemaVersion": "v1", "grids": {}}

    # State 0 -> Posting (to: 10, locksDocument: True)
    with (
        patch("app.modules.flow.service.meta_service.get_form_meta", return_value=form_meta),
        patch("app.modules.flow.service.meta_service.get_screen", return_value=header),
        patch("app.modules.flow.service.flow_repo.get_document_flow_record", return_value={"doctype_id": 32, "docflow_seq": 0}),
        patch("app.modules.flow.service.flow_repo.get_flow_states", return_value=SAMPLE_STATES_32),
        patch("app.modules.flow.service.flow_repo.get_flow_logic", return_value=SAMPLE_LOGIC_32),
        patch("app.modules.flow.service.flow_repo.get_flow_history", return_value=[]),
    ):
        resp = client.get("/v1/forms/129/records/226/flow", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["doctypeId"] == 32
        assert body["docId"] == 226
        assert body["current"]["label"] == "New Entry"
        assert body["current"]["color"] == "red"
        assert body["current"]["canEdit"] is True
        assert body["transitionsKnown"] is True
        assert body["transitions"] == [
            {"to": 10, "label": "Posting", "color": None, "confirm": None, "locksDocument": True}
        ]

    # State 10 as Admin -> sees HTML-stripped 'batal' (green) and 'Revise' (locksDocument: False)
    with (
        patch("app.modules.flow.service.meta_service.get_form_meta", return_value=form_meta),
        patch("app.modules.flow.service.meta_service.get_screen", return_value=header),
        patch("app.modules.flow.service.flow_repo.get_document_flow_record", return_value={"doctype_id": 32, "docflow_seq": 10}),
        patch("app.modules.flow.service.flow_repo.get_flow_states", return_value=SAMPLE_STATES_32),
        patch("app.modules.flow.service.flow_repo.get_flow_logic", return_value=SAMPLE_LOGIC_32),
        patch("app.modules.flow.service.flow_repo.get_flow_history", return_value=[]),
    ):
        resp_admin = client.get("/v1/forms/129/records/226/flow", headers=base_headers)
        assert resp_admin.status_code == 200
        transitions = resp_admin.json()["transitions"]
        assert transitions == [
            {"to": 255, "label": "batal", "color": "green", "confirm": None, "locksDocument": True},
            {"to": 0, "label": "Revise", "color": None, "confirm": None, "locksDocument": False},
        ]

    # Denied when hdr_level excludes user role
    header_restricted = {**header, "hdr_level": "Admin"}
    with (
        patch("app.modules.flow.service.meta_service.get_form_meta", return_value=form_meta),
        patch("app.modules.flow.service.meta_service.get_screen", return_value=header_restricted),
    ):
        resp_denied = client.get("/v1/forms/129/records/226/flow", headers=headers)
        assert resp_denied.status_code == 403


def test_flow_transition_validation_and_outcomes(client):
    settings.ENABLE_WRITES = True
    settings.ENABLE_FLOW_TRANSITIONS = True
    token_gen = create_access_token({"sub": 29, "login": "komang", "roles": ["General"], "ccId": 1})
    headers = {"Authorization": f"Bearer {token_gen}"}
    mock_db = MagicMock()
    app.dependency_overrides[get_db_write] = lambda: mock_db

    header = {"hdr_id": 129, "hdr_type": "DETAIL", "hdr_level": "General", "doc_header": "SO", "hdr_basetable": "[Sales].[Order.Header]"}
    form_meta = {"idField": "doc_id", "schemaVersion": "v1", "grids": {}}

    with (
        patch("app.modules.flow.service.meta_service.get_form_meta", return_value=form_meta),
        patch("app.modules.flow.service.meta_service.get_screen", return_value=header),
        patch("app.modules.flow.service.flow_repo.get_document_flow_record", return_value={"doctype_id": 32, "docflow_seq": 0}),
        patch("app.modules.flow.service.flow_repo.get_flow_states", return_value=SAMPLE_STATES_32),
        patch("app.modules.flow.service.flow_repo.get_flow_logic", return_value=SAMPLE_LOGIC_32),
    ):
        # 1. Invalid target state (999) -> 422 invalid_state
        r_inv = client.post("/v1/forms/129/records/226/flow/transitions", json={"from": 0, "to": 999}, headers=headers)
        assert r_inv.status_code == 422
        assert r_inv.json()["error"]["code"] == "invalid_state"

        # 2. Disallowed edge (0 -> 1 is not in Flow.Logic for doctype 32) -> 403 transition_not_allowed
        r_edge = client.post("/v1/forms/129/records/226/flow/transitions", json={"from": 0, "to": 1}, headers=headers)
        assert r_edge.status_code == 403
        assert r_edge.json()["error"]["code"] == "transition_not_allowed"

        # 3. Stale state -> 409 stale_state + rollback
        with patch("app.modules.flow.service.flow_repo.execute_transition", side_effect=StaleState("Document state changed")):
            r_stale = client.post("/v1/forms/129/records/226/flow/transitions", json={"from": 0, "to": 10}, headers=headers)
            assert r_stale.status_code == 409
            assert r_stale.json()["error"]["code"] == "stale_state"
            mock_db.rollback.assert_called()

        # 4. Trigger rejected (update_success=0 -> RuleViolation) -> 422 rule_violation + rollback
        mock_db.reset_mock()
        with patch("app.modules.flow.service.flow_repo.execute_transition", side_effect=RuleViolation("Credit limit exceeded")):
            r_rule = client.post("/v1/forms/129/records/226/flow/transitions", json={"from": 0, "to": 10}, headers=headers)
            assert r_rule.status_code == 422
            assert r_rule.json()["error"]["code"] == "rule_violation"
            assert "Credit limit exceeded" in r_rule.json()["error"]["message"]
            mock_db.rollback.assert_called_once()
            mock_db.commit.assert_not_called()

        # 5. Pending (flow_processed=0) -> 202
        mock_db.reset_mock()
        with patch(
            "app.modules.flow.service.flow_repo.execute_transition",
            return_value={"flow_id": 777, "doctype_id": 32, "doc_no": "", "is_pending": True},
        ):
            r_pend = client.post("/v1/forms/129/records/226/flow/transitions", json={"from": 0, "to": 10}, headers=headers)
            assert r_pend.status_code == 202
            assert r_pend.json() == {"flowId": 777, "status": "pending"}
            mock_db.commit.assert_called_once()

        # 6. Success -> 200 with flow + record
        mock_db.reset_mock()
        with (
            patch(
                "app.modules.flow.service.flow_repo.execute_transition",
                return_value={"flow_id": 778, "doctype_id": 32, "doc_no": "SO-2026-226", "is_pending": False},
            ),
            patch("app.modules.flow.service.flow_repo.get_flow_history", return_value=[]),
            patch(
                "app.modules.flow.service.get_form_record",
                return_value={"header": {"doc_id": 226, "doc_no": "SO-2026-226", "docflow_seq": 10}, "grids": {}, "schemaVersion": "v1"},
            ),
        ):
            r_ok = client.post("/v1/forms/129/records/226/flow/transitions", json={"from": 0, "to": 10}, headers=headers)
            assert r_ok.status_code == 200
            body = r_ok.json()
            assert body["flowId"] == 778
            assert body["from"] == 0
            assert body["to"] == 10
            assert body["docNo"] == "SO-2026-226"
            assert body["record"]["header"]["doc_no"] == "SO-2026-226"
            assert body["flow"]["transitionsKnown"] is True
            mock_db.commit.assert_called_once()


def test_flow_repository_execute_transition_captures_applock_return_code():
    from app.core.errors import Conflict
    from app.modules.flow.repository import FlowRepository

    orig_backend = settings.DB_BACKEND
    settings.DB_BACKEND = "mssql"
    try:
        repo = FlowRepository()
        mock_db = MagicMock()

        # 1. Happy path: lock doc -> applock returns 0 -> ResetID -> insert returns flow_id -> read back ok
        r_doc = MagicMock()
        r_doc.mappings.return_value.first.return_value = {"doctype_id": 32, "docflow_seq": 0}
        r_applock = MagicMock()
        r_applock.scalar.return_value = 0
        r_reset = MagicMock()
        r_insert = MagicMock()
        r_insert.scalar.return_value = 9001
        r_readback = MagicMock()
        r_readback.mappings.return_value.first.return_value = {
            "flow_processed": 1,
            "update_success": 1,
            "update_log": "",
            "flow_result": 0,
            "doc_no": "SO-2026-999",
        }
        mock_db.execute.side_effect = [r_doc, r_applock, r_reset, r_insert, r_readback]

        res = repo.execute_transition(
            mock_db,
            "[Sales].[Order.Header]",
            "doc_id",
            226,
            0,
            10,
            29,
            "komang  :: General",
            "127.0.0.1",
        )
        assert res == {"flow_id": 9001, "doctype_id": 32, "doc_no": "SO-2026-999", "is_pending": False}

        applock_sql = str(mock_db.execute.call_args_list[1].args[0])
        assert "DECLARE @rc INT" in applock_sql
        assert "EXEC @rc = sp_getapplock" in applock_sql
        assert "SELECT @rc" in applock_sql

        insert_sql = str(mock_db.execute.call_args_list[3].args[0])
        assert "SET NOCOUNT ON" in insert_sql
        assert "flow_result" in insert_sql

        # 2. Negative applock return code (-1 timeout) raises 409 Conflict
        r_applock_fail = MagicMock()
        r_applock_fail.scalar.return_value = -1
        mock_db.execute.side_effect = [r_doc, r_applock_fail]
        with pytest.raises(Conflict):
            repo.execute_transition(
                mock_db,
                "[Sales].[Order.Header]",
                "doc_id",
                226,
                0,
                10,
                29,
                "komang  :: General",
                "127.0.0.1",
            )
    finally:
        settings.DB_BACKEND = orig_backend


def test_flow_repository_execute_transition_postgres_uses_returning():
    from app.modules.flow.repository import FlowRepository

    orig_backend = settings.DB_BACKEND
    settings.DB_BACKEND = "postgres"
    try:
        repo = FlowRepository()
        mock_db = MagicMock()

        r_doc = MagicMock()
        r_doc.mappings.return_value.first.return_value = {"doctype_id": 32, "docflow_seq": 0}
        r_insert = MagicMock()
        r_insert.scalar.return_value = 42
        r_readback = MagicMock()
        r_readback.mappings.return_value.first.return_value = {
            "flow_processed": True,
            "update_success": True,
            "update_log": "",
            "flow_result": False,
            "doc_no": "SO-2612-0001",
        }
        mock_db.execute.side_effect = [r_doc, r_insert, r_readback]

        res = repo.execute_transition(
            mock_db,
            "sales.order_header",
            "doc_id",
            226,
            0,
            10,
            29,
            "komang  :: General",
            "127.0.0.1",
        )
        assert res == {"flow_id": 42, "doctype_id": 32, "doc_no": "SO-2612-0001", "is_pending": False}
        assert mock_db.execute.call_count == 3

        lock_sql = str(mock_db.execute.call_args_list[0].args[0])
        assert 'WHERE "doc_id" = :id FOR UPDATE' in lock_sql

        insert_sql = str(mock_db.execute.call_args_list[1].args[0])
        assert "INSERT INTO system.flow_history" in insert_sql
        assert "RETURNING flow_id" in insert_sql
        assert "sp_getapplock" not in insert_sql
    finally:
        settings.DB_BACKEND = orig_backend

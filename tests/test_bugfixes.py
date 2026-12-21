from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.exc import DBAPIError

from app.core.cache import InMemoryIdempotencyStore, New, clear_all_caches, revoked_sessions
from app.core.config import settings
from app.core.db import get_db, get_db_write
from app.core.deps import get_current_user
from app.core.errors import AppError, InternalError
from app.core.pagination import finish_page, resolve_sort
from app.core.security import create_access_token, create_refresh_token, verify_token
from app.main import app
from app.modules.auth.service import AuthService
from app.modules.meta.service import MetaService
from app.modules.navigation.service import NavigationService
from app.shared.expr.evaluator import evaluate_expression
from app.shared.params import strip_trailing_order_by
from app.shared.types import serialize_row


class _DummyOrig:
    def __init__(self, args):
        self.args = args


class _DummyDBAPIError(DBAPIError):
    def __init__(self, message: str, sqlstate: str = "42000"):
        self.orig = _DummyOrig((sqlstate, message))
        super().__init__("SELECT 1", {}, Exception(message))


@pytest.fixture(autouse=True)
def cleanup_state():
    yield
    app.dependency_overrides.clear()
    revoked_sessions.clear()
    clear_all_caches()
    settings.ENABLE_WRITES = False
    settings.ENABLE_DELETE = False


# --- 1. Security, Auth & Health ---


def test_jwt_token_type_isolation():
    payload = {"sub": 42, "login": "alice", "roles": ["General"], "sid": "sid-1"}
    access = create_access_token(payload)
    refresh = create_refresh_token(payload)

    assert verify_token(access, expected_type="access")["typ"] == "access"
    assert verify_token(refresh, expected_type="refresh")["typ"] == "refresh"

    with pytest.raises(AppError) as exc_refresh_as_access:
        verify_token(refresh, expected_type="access")
    assert exc_refresh_as_access.value.status_code == 401

    with pytest.raises(AppError) as exc_access_as_refresh:
        verify_token(access, expected_type="refresh")
    assert exc_access_as_refresh.value.status_code == 401


def test_dev_secret_rejected_outside_dev():
    orig_env = settings.ENV
    try:
        settings.ENV = "production"
        with (
            patch("app.core.security._get_private_key", return_value=None),
            pytest.raises(InternalError),
        ):
            create_access_token({"sub": 1})
    finally:
        settings.ENV = orig_env


def test_logout_revokes_session_and_rejects_access_and_refresh(client):
    token = create_access_token({"sub": 7, "login": "bob", "roles": ["General"], "sid": "sess-logout-1"})
    refresh = create_refresh_token({"sub": 7, "login": "bob", "roles": ["General"], "sid": "sess-logout-1"})
    headers = {"Authorization": f"Bearer {token}"}

    me_before = client.get("/v1/auth/me", headers=headers)
    assert me_before.status_code == 200

    out = client.post("/v1/auth/logout", headers=headers)
    assert out.status_code == 200
    assert out.json() == {"ok": True}

    me_after = client.get("/v1/auth/me", headers=headers)
    assert me_after.status_code == 401

    mock_db = MagicMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    ref_resp = client.post("/v1/auth/refresh", json={"refreshToken": refresh})
    assert ref_resp.status_code == 401


def test_refresh_reloads_roles_from_db():
    refresh = create_refresh_token({"sub": 9, "login": "stale", "roles": ["Admin"], "ccId": 1, "sid": "sess-ref-1"})
    mock_db = MagicMock()
    mock_db.execute.return_value.mappings.return_value.first.return_value = {
        "user_id": 9,
        "user_login": "fresh",
        "user_level": "General",
        "cc_id": 2,
        "div_id": 3,
        "ware_id": 4,
        "is_active": True,
    }

    res = AuthService().refresh(mock_db, refresh)
    decoded = verify_token(res["accessToken"], expected_type="access")
    assert decoded["roles"] == ["General"]
    assert decoded["login"] == "fresh"
    assert decoded["ccId"] == 2


def test_health_db_returns_503_without_raw_error(client):
    mock_db = MagicMock()
    mock_db.connection.return_value.exec_driver_sql.side_effect = RuntimeError("secret-odbc-password-leak")
    app.dependency_overrides[get_db] = lambda: mock_db

    resp = client.get("/health/db")
    assert resp.status_code == 503
    assert resp.json() == {"status": "error", "database": "unavailable"}
    assert "secret-odbc-password-leak" not in resp.text


# --- 2. Shared: params, types, expr, pagination ---


def test_strip_trailing_order_by():
    assert strip_trailing_order_by("SELECT a, b FROM t ORDER BY a DESC;") == "SELECT a, b FROM t"
    # Keep ORDER BY when TOP is present
    top_q = "SELECT TOP 10 a FROM t ORDER BY a DESC"
    assert strip_trailing_order_by(top_q) == top_q
    # Keep ORDER BY inside OVER()
    win_q = "SELECT ROW_NUMBER() OVER (ORDER BY a) AS rn FROM t"
    assert strip_trailing_order_by(win_q) == win_q
    # Strip outer ORDER BY while preserving inner OVER(ORDER BY ...)
    both_q = "SELECT ROW_NUMBER() OVER (ORDER BY a) AS rn FROM t ORDER BY rn DESC"
    assert strip_trailing_order_by(both_q) == "SELECT ROW_NUMBER() OVER (ORDER BY a) AS rn FROM t"


def test_serialize_row_bytes():
    row = {"id": 1, "rowver": b"\x00\x00\x00\x01", "flag": True}
    out = serialize_row(row)
    assert out == {"id": 1, "rowver": None, "flag": True}


def test_evaluate_expression_raise_on_error():
    assert evaluate_expression("UNKNOWN_FUNC(1)", {}) is None
    with pytest.raises(ValueError):
        evaluate_expression("UNKNOWN_FUNC(1)", {}, raise_on_error=True)


def test_resolve_sort_and_finish_page_mixed_case():
    known = {"DocDate", "DocID", "CustName"}
    sort = resolve_sort(known, "docdate:desc", [("DocDate", "desc")], "DocID")
    assert sort == [("DocDate", "desc"), ("DocID", "desc")]

    rows = [
        {"DocDate": "2026-01-02", "DocID": 2},
        {"DocDate": "2026-01-01", "DocID": 1},
    ]
    page = finish_page(rows, 1, sort, 128, "fp123456")
    assert page.hasMore is True
    assert page.nextCursor is not None
    from app.core.pagination import decode_cursor

    decoded = decode_cursor(page.nextCursor)
    assert decoded["last"] == ["2026-01-02", 2]


# --- 3. Meta & Navigation ---


def test_meta_process_header_save_rejects_unknown_fields_and_preserves_canonical():
    ms = MetaService()
    mock_db = MagicMock()
    details = [
        {"col_name": "DocID", "col_PK": 1, "col_update": False, "col_readonly": True},
        {"col_name": "CustID", "col_PK": 0, "col_update": True, "col_readonly": False},
    ]
    with patch.object(ms.repo, "get_form_details", return_value=details):
        # Case-insensitive match produces canonical name
        out = ms.process_header_save(mock_db, 129, {"custid": 55}, {"id": 1, "roles": ["General"]}, is_create=True)
        assert out == {"CustID": 55}

        # Unknown key raises 422 unknown_field
        with pytest.raises(AppError) as exc:
            ms.process_header_save(mock_db, 129, {"custid": 55, "bogus_col": 1}, {"id": 1, "roles": ["General"]}, is_create=True)
        assert exc.value.status_code == 422
        assert exc.value.details[0]["code"] == "unknown_field"
        assert exc.value.details[0]["field"] == "bogus_col"


def test_meta_browser_uses_authenticated_user_and_populates_default_expression():
    ms = MetaService()
    mock_db = MagicMock()
    header = {"hdr_id": 128, "hdr_code": "Browser.Test", "hdr_cap": "Test", "hdr_type": "BROWSER", "hdr_level": "All", "doc_header": "All", "dtl_code": None}
    variables = [
        {"var_id": 1, "var_order": 1, "var_name": "UserId", "var_uitype": "integer", "var_datatype": "int", "var_aggr": "_USERID", "var_nullable": False},
        {"var_id": 2, "var_order": 2, "var_name": "BadExpr", "var_uitype": "date", "var_datatype": "date", "var_aggr": "BROKEN_FN(1)", "var_nullable": True},
    ]
    with (
        patch.object(ms, "get_screen", return_value=header),
        patch.object(ms.repo, "get_browser_columns", return_value=[]),
        patch.object(ms.repo, "get_variables", return_value=variables),
        patch.object(ms.repo, "get_commands", return_value=[]),
    ):
        meta = ms.get_browser_meta(mock_db, 128, ["General"], user={"id": 99, "login": "u99", "ccId": 7})
        by_name = {f["name"]: f for f in meta["filters"]}
        assert by_name["UserId"]["default"] == 99
        assert by_name["BadExpr"]["default"] is None
        assert by_name["BadExpr"]["defaultExpression"] == "BROKEN_FN(1)"


def test_navigation_fails_closed_when_screen_hdr_level_empty():
    nav = NavigationService()
    control_objects = [
        {"object_id": 1, "object_parent": 0, "object_caption": "Sales", "object_command": "", "object_visible": "All", "object_strid": "A"},
        {"object_id": 2, "object_parent": 1, "object_caption": "Secret", "object_command": "Browser.Secret", "object_visible": "All", "object_strid": "A01"},
    ]
    form_headers = [
        {"hdr_id": 999, "hdr_code": "Browser.Secret", "hdr_cap": "Secret", "hdr_type": "BROWSER", "hdr_level": "", "dtl_code": None},
    ]
    with (
        patch.object(nav.repo, "get_control_objects", return_value=control_objects),
        patch.object(nav.meta_service, "list_screens", return_value=form_headers),
    ):
        res = nav.get_menu_tree(None, ["General"])
        assert res["count"] == 0
        assert res["items"] == []


# --- 4. Browser, Grid, Picker, Command ---


def test_browser_enforces_role_wrong_screen_type_bad_cursor_and_total(client):
    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "login": "u1", "roles": ["General"], "ccId": 1}
    mock_db = MagicMock()
    app.dependency_overrides[get_db] = lambda: mock_db

    # Role denied -> 403
    with patch("app.modules.browser.router.meta_service.get_screen", return_value={"hdr_id": 128, "hdr_type": "BROWSER", "hdr_level": "Admin", "hdr_expr": "SELECT 1"}):
        resp = client.get("/v1/browsers/128/rows")
        assert resp.status_code == 403

    # Wrong screen type -> 404 wrong_screen_type (no longer swallowed)
    with (
        patch("app.modules.browser.router.meta_service.get_screen", return_value={"hdr_id": 129, "hdr_type": "DETAIL", "hdr_level": "All", "hdr_expr": "SELECT 1"}),
        patch("app.modules.browser.router.meta_service.get_browser_meta", side_effect=AppError(404, "wrong_screen_type", "Expected BROWSER")),
    ):
        resp = client.get("/v1/browsers/129/rows")
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "wrong_screen_type"

    # Malformed cursor -> 400 invalid_cursor
    with (
        patch("app.modules.browser.router.meta_service.get_screen", return_value={"hdr_id": 128, "hdr_type": "BROWSER", "hdr_level": "All", "hdr_expr": "SELECT doc_id FROM t"}),
        patch("app.modules.browser.router.meta_service.get_browser_meta", return_value={
            "schemaVersion": "1",
            "rowKey": "doc_id",
            "dateColumn": "doc_date",
            "columns": [{"name": "doc_id", "type": "integer", "hidden": False}],
            "filters": [],
        }),
    ):
        resp = client.get("/v1/browsers/128/rows?cursor=not-a-valid-cursor")
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "invalid_cursor"


def test_picker_pagination_and_page_size_cap(client):
    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "login": "u1", "roles": ["General"], "ccId": 1}
    mock_db = MagicMock()
    mock_db.execute.return_value.mappings.return_value.all.return_value = [
        {"item_id": i, "name": f"Item {i}"} for i in range(1, 11)
    ]
    app.dependency_overrides[get_db] = lambda: mock_db

    with patch("app.modules.picker.router.meta_service.get_screen", return_value={"hdr_id": 803, "hdr_type": "PICKER", "hdr_level": "All", "hdr_expr": "SELECT * FROM items"}):
        resp = client.get("/v1/pickers/803/rows?page=2&pageSize=3")
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert [i["item_id"] for i in items] == [4, 5, 6]


def test_command_rolls_back_and_maps_raiserror(client):
    settings.ENABLE_WRITES = True
    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "login": "u1", "roles": ["Admin"], "ccId": 1}
    mock_db = MagicMock()
    cmd_row_res = MagicMock()
    cmd_row_res.mappings.return_value.first.return_value = {
        "cmd_id": 10,
        "hdr_id": 129,
        "cmd_privilege": "Admin",
        "cmd_controlexpr": "EXEC sp_fail ::DocID::",
        "cmd_message": "Done",
    }
    mock_db.execute.side_effect = [
        cmd_row_res,
        _DummyDBAPIError(
            "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Cannot post closed period (50001)"
        ),
    ]
    app.dependency_overrides[get_db_write] = lambda: mock_db

    with patch("app.modules.command.router.meta_service.get_screen", return_value={"hdr_id": 129, "hdr_level": "Admin"}):
        resp = client.post("/v1/screens/129/commands/10/run", json={"values": {"DocID": 5}})
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "rule_violation"
        assert "Cannot post closed period" in resp.json()["error"]["message"]
        mock_db.rollback.assert_called_once()
        mock_db.commit.assert_not_called()


# --- 5. Form, Idempotency & Admin ---


def test_form_rejects_foreign_grid_and_readonly_grid(client):
    settings.ENABLE_WRITES = True
    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "login": "u1", "roles": ["Admin"], "ccId": 1}
    mock_db = MagicMock()
    app.dependency_overrides[get_db_write] = lambda: mock_db

    meta = {
        "schemaVersion": "v1",
        "idField": "doc_id",
        "grids": {"132": {"saveWithForm": False}},
    }
    with (
        patch("app.modules.form.router.meta_service.can_add", return_value=True),
        patch("app.modules.form.router.meta_service.get_form_meta", return_value=meta),
    ):
        # Foreign grid 999 -> 422 unknown_grid
        r1 = client.post("/v1/forms/129/records", json={"schemaVersion": "v1", "header": {"x": 1}, "grids": {"999": {"rows": []}}})
        assert r1.status_code == 422
        assert r1.json()["error"]["details"][0]["code"] == "unknown_grid"

        # Readonly grid 132 (saveWithForm=False) -> 403 grid_readonly
        r2 = client.post("/v1/forms/129/records", json={"schemaVersion": "v1", "header": {"x": 1}, "grids": {"132": {"rows": []}}})
        assert r2.status_code == 403
        assert r2.json()["error"]["details"][0]["code"] == "grid_readonly"


def test_form_idempotency_abort_on_error_and_byte_identical_replay(client):
    settings.ENABLE_WRITES = True
    app.dependency_overrides[get_current_user] = lambda: {"id": 55, "login": "u55", "roles": ["Admin"], "ccId": 1}
    mock_db = MagicMock()
    app.dependency_overrides[get_db_write] = lambda: mock_db

    meta = {"schemaVersion": "v2", "idField": "doc_id", "grids": {}}
    # 1. First attempt fails (DB error 515) -> must release in_progress lock & map to 422
    mock_db.execute.side_effect = _DummyDBAPIError(
        "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Cannot insert the value NULL into column 'cust_id' (515)"
    )
    with (
        patch("app.modules.form.router.meta_service.can_add", return_value=True),
        patch("app.modules.form.router.meta_service.get_form_meta", return_value=meta),
        patch("app.modules.form.router.meta_service.get_screen", return_value={"hdr_basetable": "[Sales].[Order]", "hdr_id": 129}),
        patch("app.modules.form.router.meta_service.process_header_save", return_value={"doc_remark": "hi"}),
    ):
        fail_resp = client.post(
            "/v1/forms/129/records",
            json={"schemaVersion": "v2", "header": {"doc_remark": "hi"}},
            headers={"Idempotency-Key": "retrykey_0001"},
        )
        assert fail_resp.status_code == 422
        assert fail_resp.json()["error"]["code"] == "validation_failed"

    # 2. Retry with SAME key succeeds -> must NOT be blocked by 409 in_progress
    mock_db.execute.side_effect = None
    mock_db.execute.return_value.first.return_value = (333,)
    with (
        patch("app.modules.form.router.meta_service.can_add", return_value=True),
        patch("app.modules.form.router.meta_service.get_form_meta", return_value=meta),
        patch("app.modules.form.router.meta_service.get_screen", return_value={"hdr_basetable": "[Sales].[Order]", "hdr_id": 129}),
        patch("app.modules.form.router.meta_service.process_header_save", return_value={"doc_remark": "hi"}),
        patch("app.modules.form.router.get_form_record", return_value={"header": {"doc_id": 333}, "grids": {}, "schemaVersion": "v2"}),
    ):
        ok_resp = client.post(
            "/v1/forms/129/records",
            json={"schemaVersion": "v2", "header": {"doc_remark": "hi"}},
            headers={"Idempotency-Key": "retrykey_0001"},
        )
        assert ok_resp.status_code == 200

        replay_resp = client.post(
            "/v1/forms/129/records",
            json={"schemaVersion": "v2", "header": {"doc_remark": "hi"}},
            headers={"Idempotency-Key": "retrykey_0001"},
        )
        assert replay_resp.status_code == 200
        assert replay_resp.headers.get("Idempotent-Replay") == "true"
        assert replay_resp.content == ok_resp.content


def test_form_delete_cleans_children_and_returns_f10_shape_for_master_table(client):
    settings.ENABLE_WRITES = True
    settings.ENABLE_DELETE = True
    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "login": "u1", "roles": ["Admin"], "ccId": 1}
    mock_db = MagicMock()
    mock_db.execute.return_value.mappings.return_value.first.return_value = {"cust_id": 10}
    app.dependency_overrides[get_db_write] = lambda: mock_db

    meta = {
        "schemaVersion": "v1",
        "idField": "cust_id",
        "grids": {"500": {"saveWithForm": True, "parentField": "cust_id"}},
    }
    with (
        patch("app.modules.form.router.meta_service.can_remove", return_value=True),
        patch("app.modules.form.router.meta_service.get_form_meta", return_value=meta),
        patch("app.modules.form.router.meta_service.get_screen") as mock_screen,
        patch("app.modules.form.router.get_table_catalog", return_value=[{"name": "cust_id"}, {"name": "cust_name"}]),
    ):
        mock_screen.side_effect = lambda db, hid: (
            {"hdr_id": 200, "hdr_basetable": "[Master].[Customer]"} if hid == 200
            else {"hdr_id": 500, "hdr_basetable": "[Master].[Customer.Address]"}
        )
        resp = client.delete("/v1/forms/200/records/10")
        assert resp.status_code == 200
        assert resp.json() == {"recordId": "10", "deleted": True}
        executed_sqls = [str(call.args[0]) for call in mock_db.execute.call_args_list]
        assert any('SELECT "cust_id"' in s and "FOR UPDATE" in s for s in executed_sqls)
        assert any("DELETE FROM [Master].[Customer.Address]" in s for s in executed_sqls)
        assert any("DELETE FROM [Master].[Customer]" in s for s in executed_sqls)


def test_admin_endpoints_require_admin_role(client):
    token_general = create_access_token({"sub": 2, "login": "gen", "roles": ["General"], "sid": "s-gen"})
    token_admin = create_access_token({"sub": 1, "login": "adm", "roles": ["Admin"], "sid": "s-adm"})

    r_denied = client.post("/v1/admin/cache/refresh", headers={"Authorization": f"Bearer {token_general}"})
    assert r_denied.status_code == 403

    r_ok = client.post("/v1/admin/cache/refresh", headers={"Authorization": f"Bearer {token_admin}"})
    assert r_ok.status_code == 200
    assert r_ok.json()["ok"] is True


def test_idempotency_store_abort_releases_lock():
    store = InMemoryIdempotencyStore()
    assert isinstance(store.begin("k12345678", 1, "/r", "h1"), New)
    store.abort("k12345678", 1, "/r")
    assert isinstance(store.begin("k12345678", 1, "/r", "h1"), New)

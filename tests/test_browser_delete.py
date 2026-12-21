from unittest.mock import MagicMock, patch

import pytest

from app.core.cache import clear_all_caches
from app.core.config import settings
from app.core.db import get_db_write
from app.core.deps import get_current_user
from app.main import app


@pytest.fixture(autouse=True)
def reset_state():
    clear_all_caches()
    yield
    app.dependency_overrides.clear()
    clear_all_caches()
    settings.ENABLE_WRITES = False
    settings.ENABLE_DELETE = False


def test_browser_delete_disabled_when_switches_off(client):
    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "login": "adm", "roles": ["Admin"], "ccId": 1}
    mock_db = MagicMock()
    app.dependency_overrides[get_db_write] = lambda: mock_db

    # Writes off -> 403 writes_disabled
    settings.ENABLE_WRITES = False
    settings.ENABLE_DELETE = True
    r1 = client.delete("/v1/browsers/128/rows/235")
    assert r1.status_code == 403
    assert r1.json()["error"]["details"][0]["code"] == "writes_disabled"

    # Writes on, Delete off -> 403 writes_disabled
    settings.ENABLE_WRITES = True
    settings.ENABLE_DELETE = False
    r2 = client.delete("/v1/browsers/128/rows/235")
    assert r2.status_code == 403
    assert r2.json()["error"]["details"][0]["code"] == "writes_disabled"


def test_browser_delete_wrong_screen_type(client):
    settings.ENABLE_WRITES = True
    settings.ENABLE_DELETE = True
    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "login": "adm", "roles": ["Admin"], "ccId": 1}
    mock_db = MagicMock()
    app.dependency_overrides[get_db_write] = lambda: mock_db

    with patch(
        "app.modules.browser.router.meta_service.get_screen",
        return_value={"hdr_id": 129, "hdr_type": "DETAIL", "hdr_level": "All", "doc_header": "All"},
    ):
        resp = client.delete("/v1/browsers/129/rows/235")
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "wrong_screen_type"


def test_browser_delete_enforces_hdr_level_doc_header_and_dtl_code(client):
    settings.ENABLE_WRITES = True
    settings.ENABLE_DELETE = True
    app.dependency_overrides[get_current_user] = lambda: {"id": 2, "login": "gen", "roles": ["General"], "ccId": 1}
    mock_db = MagicMock()
    app.dependency_overrides[get_db_write] = lambda: mock_db

    # Missing browser view role (hdr_level)
    with patch(
        "app.modules.browser.router.meta_service.get_screen",
        return_value={"hdr_id": 128, "hdr_type": "BROWSER", "hdr_level": "Admin", "doc_header": "All", "dtl_code": "Form.Sales.Order"},
    ):
        r1 = client.delete("/v1/browsers/128/rows/235")
        assert r1.status_code == 403
        assert r1.json()["error"]["details"][0]["code"] == "role_not_allowed"

    # Read-only browser with no dtl_code
    with patch(
        "app.modules.browser.router.meta_service.get_screen",
        return_value={"hdr_id": 128, "hdr_type": "BROWSER", "hdr_level": "All", "doc_header": "All", "dtl_code": None},
    ):
        r2 = client.delete("/v1/browsers/128/rows/235")
        assert r2.status_code == 403
        assert r2.json()["error"]["details"][0]["code"] == "no_detail_form"

    # Browser canRemove is False (doc_header excludes user role)
    with patch(
        "app.modules.browser.router.meta_service.get_screen",
        return_value={"hdr_id": 128, "hdr_type": "BROWSER", "hdr_level": "All", "doc_header": "Admin", "dtl_code": "Form.Sales.Order"},
    ):
        r3 = client.delete("/v1/browsers/128/rows/235")
        assert r3.status_code == 403
        assert r3.json()["error"]["details"][0]["code"] == "role_not_allowed"


def test_browser_delete_locked_document_returns_409(client):
    settings.ENABLE_WRITES = True
    settings.ENABLE_DELETE = True
    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "login": "adm", "roles": ["General"], "ccId": 1}
    mock_db = MagicMock()
    mock_db.execute.return_value.mappings.return_value.first.return_value = {"docflow_seq": 2}
    app.dependency_overrides[get_db_write] = lambda: mock_db

    screens = {
        128: {"hdr_id": 128, "hdr_type": "BROWSER", "hdr_level": "General", "doc_header": "General", "dtl_code": "Form.Sales.Order"},
        129: {"hdr_id": 129, "hdr_type": "DETAIL", "hdr_level": "General", "hdr_basetable": "[Sales].[Order.Header]"},
    }
    form_meta = {"schemaVersion": "sv1", "idField": "doc_id", "grids": {}}

    with (
        patch("app.modules.browser.router.meta_service.get_screen", side_effect=lambda db, hid: screens[hid]),
        patch("app.modules.browser.router.meta_service.resolve_hdr_id", return_value=129),
        patch("app.modules.form.router.meta_service.get_screen", side_effect=lambda db, hid: screens[hid]),
        patch("app.modules.form.router.meta_service.get_form_meta", return_value=form_meta),
        patch("app.modules.form.router.get_table_catalog", return_value=[{"name": "doc_id"}, {"name": "docflow_seq"}]),
    ):
        resp = client.delete("/v1/browsers/128/rows/235")
        assert resp.status_code == 409
        assert resp.json()["error"]["code"] == "conflict"
        mock_db.rollback.assert_called_once()


def test_browser_delete_not_found_returns_404(client):
    settings.ENABLE_WRITES = True
    settings.ENABLE_DELETE = True
    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "login": "adm", "roles": ["General"], "ccId": 1}
    mock_db = MagicMock()
    mock_db.execute.return_value.mappings.return_value.first.return_value = None
    app.dependency_overrides[get_db_write] = lambda: mock_db

    screens = {
        128: {"hdr_id": 128, "hdr_type": "BROWSER", "hdr_level": "General", "doc_header": "General", "dtl_code": "Form.Sales.Order"},
        129: {"hdr_id": 129, "hdr_type": "DETAIL", "hdr_level": "General", "hdr_basetable": "[Sales].[Order.Header]"},
    }
    form_meta = {"schemaVersion": "sv1", "idField": "doc_id", "grids": {}}

    with (
        patch("app.modules.browser.router.meta_service.get_screen", side_effect=lambda db, hid: screens[hid]),
        patch("app.modules.browser.router.meta_service.resolve_hdr_id", return_value=129),
        patch("app.modules.form.router.meta_service.get_screen", side_effect=lambda db, hid: screens[hid]),
        patch("app.modules.form.router.meta_service.get_form_meta", return_value=form_meta),
        patch("app.modules.form.router.get_table_catalog", return_value=[{"name": "doc_id"}, {"name": "docflow_seq"}]),
    ):
        resp = client.delete("/v1/browsers/128/rows/99999")
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "not_found"


def test_browser_delete_success_deletes_child_grids_and_header(client):
    settings.ENABLE_WRITES = True
    settings.ENABLE_DELETE = True
    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "login": "adm", "roles": ["General"], "ccId": 1}
    mock_db = MagicMock()
    mock_db.execute.return_value.mappings.return_value.first.return_value = {"docflow_seq": 0}
    app.dependency_overrides[get_db_write] = lambda: mock_db

    screens = {
        128: {"hdr_id": 128, "hdr_type": "BROWSER", "hdr_level": "General", "doc_header": "General", "dtl_code": "Form.Sales.Order"},
        129: {"hdr_id": 129, "hdr_type": "DETAIL", "hdr_level": "General", "hdr_basetable": "[Sales].[Order.Header]"},
        132: {"hdr_id": 132, "hdr_type": "GRID", "hdr_basetable": "[Sales].[Order.Detail]"},
    }
    form_meta = {
        "schemaVersion": "sv1",
        "idField": "doc_id",
        "grids": {"132": {"saveWithForm": True, "parentField": "doc_id"}},
    }

    with (
        patch("app.modules.browser.router.meta_service.get_screen", side_effect=lambda db, hid: screens[hid]),
        patch("app.modules.browser.router.meta_service.resolve_hdr_id", return_value=129),
        patch("app.modules.form.router.meta_service.get_screen", side_effect=lambda db, hid: screens[hid]),
        patch("app.modules.form.router.meta_service.get_form_meta", return_value=form_meta),
        patch("app.modules.form.router.get_table_catalog", return_value=[{"name": "doc_id"}, {"name": "docflow_seq"}]),
    ):
        resp = client.delete("/v1/browsers/128/rows/235")
        assert resp.status_code == 200
        assert resp.json() == {
            "rowId": "235",
            "recordId": "235",
            "detailHdrId": 129,
            "deleted": True,
        }
        executed_sqls = [str(call.args[0]) for call in mock_db.execute.call_args_list]
        assert any("FOR UPDATE" in s for s in executed_sqls)
        assert any("DELETE FROM [Sales].[Order.Detail]" in s for s in executed_sqls)
        assert any("DELETE FROM [Sales].[Order.Header]" in s for s in executed_sqls)
        mock_db.commit.assert_called_once()

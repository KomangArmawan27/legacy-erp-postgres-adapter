import pytest

from app.core.config import settings
from app.core.deps import get_current_user
from app.main import app


@pytest.fixture(autouse=True)
def override_auth():
    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "login": "admin", "roles": ["Admin"], "ccId": 1}
    yield
    app.dependency_overrides.clear()

def test_writes_disabled_default(client):
    settings.ENABLE_WRITES = False
    response = client.post("/v1/forms/129/records", json={"header": {}})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"

def test_role_check_fail_closed_no_browser(client):
    settings.ENABLE_WRITES = True
    from unittest.mock import patch
    with patch("app.modules.form.router.meta_service.can_add", return_value=False):
        response = client.post(
            "/v1/forms/129/records",
            json={"header": {}, "schemaVersion": "123"},
            headers={"Idempotency-Key": "validkey123"}
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden"
    settings.ENABLE_WRITES = False

def test_idempotency_store_logic():
    from app.core.cache import InMemoryIdempotencyStore, Replay
    store = InMemoryIdempotencyStore()
    
    store.begin("key1", 1, "/v1/test", "hash1")
    store.finish("key1", 1, "/v1/test", "hash1", 200, b"success", {"Content-Type": "application/json"})
    
    replay = store.begin("key1", 1, "/v1/test", "hash1")
    assert isinstance(replay, Replay)
    assert replay.status == 200
    assert replay.body == b"success"
    
    conflict = store.begin("key1", 1, "/v1/test", "hash2")
    assert conflict == "conflict_body"

def test_create_record_success_scenario(client):
    settings.ENABLE_WRITES = True
    
    from unittest.mock import MagicMock, patch

    from app.core.db import get_db_write

    mock_session = MagicMock()
    mock_result = MagicMock()
    mock_result.first.return_value = (222,)
    mock_session.execute.return_value = mock_result
    
    app.dependency_overrides[get_db_write] = lambda: mock_session
    
    with patch("app.modules.form.router.meta_service.can_add", return_value=True), \
         patch("app.modules.form.router.meta_service.get_form_meta", return_value={"schemaVersion": "18dbdf28", "idField": "doc_id", "grids": {}}), \
         patch("app.modules.form.router.meta_service.get_screen", return_value={"hdr_basetable": "[Sales].[Order]", "hdr_id": 129}), \
         patch("app.modules.form.router.get_form_record", return_value={"header": {"doc_id": 222, "doc_no": "SO-2026-001"}, "grids": {"132": {"rows": []}}, "schemaVersion": "18dbdf28"}):
        
        response = client.post(
            "/v1/forms/129/records",
            json={
                "schemaVersion": "18dbdf28",
                "header": {
                    "doc_no": "SO-2026-001",
                    "doc_date": "2026-03-29",
                    "cust_id": 1,
                    "cc_id": 1,
                    "doc_total": 840000,
                    "doc_remark": "Test Sales Order"
                }
            },
            headers={"Idempotency-Key": "successkey123"}
        )
        assert response.status_code == 200
        data = response.json()
        assert data["header"]["doc_id"] == 222
        assert data["header"]["doc_no"] == "SO-2026-001"
        
        # Test Idempotent Replay
        response_replay = client.post(
            "/v1/forms/129/records",
            json={
                "schemaVersion": "18dbdf28",
                "header": {
                    "doc_no": "SO-2026-001",
                    "doc_date": "2026-03-29",
                    "cust_id": 1,
                    "cc_id": 1,
                    "doc_total": 840000,
                    "doc_remark": "Test Sales Order"
                }
            },
            headers={"Idempotency-Key": "successkey123"}
        )
        assert response_replay.status_code == 200
        assert response_replay.headers.get("Idempotent-Replay") == "true"

    app.dependency_overrides.clear()
    settings.ENABLE_WRITES = False


def test_update_record_with_grids(client):
    settings.ENABLE_WRITES = True

    from unittest.mock import MagicMock, patch

    from app.core.db import get_db_write

    mock_session = MagicMock()
    # First execute: lock check returns row
    # Second execute: update header
    # Third: delete grid row 2
    # Fourth: update grid row 1
    # Fifth: insert new grid row 3
    mock_lock_result = MagicMock()
    mock_lock_result.mappings.return_value.first.return_value = {"docflow_seq": 0}
    mock_session.execute.return_value = mock_lock_result

    app.dependency_overrides[get_db_write] = lambda: mock_session

    with patch("app.modules.form.router.meta_service.get_form_meta", return_value={"schemaVersion": "18dbdf28", "idField": "doc_id", "grids": {"132": {}}}), \
         patch("app.modules.form.router.meta_service.get_screen") as mock_get_screen, \
         patch("app.modules.form.router.meta_service.repo.get_grid_columns", return_value=[
             {"col_name": "trans_id", "col_key": 1, "col_update": False},
             {"col_name": "doc_id", "col_key": 2, "col_update": False},
             {"col_name": "trans_idx", "col_key": 3, "col_update": False},
             {"col_name": "trans_qty", "col_update": True},
             {"col_name": "item_id", "col_update": True}
         ]), \
         patch("app.modules.form.router.meta_service.process_header_save", return_value={"doc_remark": "Updated remark"}), \
         patch("app.modules.form.router.get_form_record", return_value={
             "header": {"doc_id": 222, "doc_remark": "Updated remark"},
             "grids": {"132": {"rows": [{"trans_id": 1, "trans_qty": 5}, {"trans_id": 3, "trans_qty": 2}]}},
             "schemaVersion": "18dbdf28"
         }):

        mock_get_screen.side_effect = lambda db, h_id: (
            {"hdr_basetable": "[Sales].[Order]", "hdr_level": "Admin", "hdr_id": 129} if h_id == 129
            else {"hdr_basetable": "[Sales].[Order.Detail]", "hdr_addremove": 1, "hdr_id": 132}
        )

        response = client.put(
            "/v1/forms/129/records/222",
            json={
                "schemaVersion": "18dbdf28",
                "header": {
                    "doc_remark": "Updated remark"
                },
                "grids": {
                    "132": {
                        "deleted": [2],
                        "rows": [
                            {"trans_id": 1, "trans_qty": 5, "item_id": 10}, # update existing row 1
                            {"trans_id": 0, "trans_qty": 2, "item_id": 20}  # insert new row
                        ]
                    }
                }
            }
        )
        assert response.status_code == 200
        data = response.json()
        assert data["header"]["doc_remark"] == "Updated remark"
        assert len(data["grids"]["132"]["rows"]) == 2

    app.dependency_overrides.clear()
    settings.ENABLE_WRITES = False




import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from app.core.cache import TTLCache, clear_all_caches
from app.core.config import settings
from app.core.db import get_db, get_db_write
from app.core.deps import get_current_user
from app.core.metrics import metrics
from app.core.security import create_access_token
from app.main import app
from app.modules.meta.repository import MetaRepository


@pytest.fixture(autouse=True)
def reset_perf_state():
    clear_all_caches()
    metrics.reset()
    yield
    app.dependency_overrides.clear()
    clear_all_caches()
    settings.ENABLE_WRITES = False


def test_get_db_is_lazy_no_eager_connection():
    mock_session = MagicMock()
    with patch("app.core.db.SessionLocal", return_value=mock_session):
        gen = get_db()
        db = next(gen)
        assert db is mock_session
        mock_session.connection.assert_not_called()
        with pytest.raises(StopIteration):
            next(gen)
        mock_session.close.assert_called_once()


def test_ttl_cache_single_flight_concurrency():
    cache: TTLCache[str] = TTLCache("test.single_flight", 60.0, maxsize=16)
    calls = 0
    calls_lock = threading.Lock()

    def slow_loader() -> str:
        nonlocal calls
        time.sleep(0.05)
        with calls_lock:
            calls += 1
        return "computed-value"

    results: list[str] = []
    threads = [
        threading.Thread(target=lambda: results.append(cache.get_or_load("k1", slow_loader)))
        for _ in range(10)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert calls == 1
    assert results == ["computed-value"] * 10


def test_meta_repository_caches_child_config_tables():
    repo = MetaRepository()
    mock_db = MagicMock()
    mock_db.execute.return_value.mappings.return_value.all.return_value = [{"col_id": 1, "col_name": "doc_id"}]

    first = repo.get_browser_columns(mock_db, 128)
    second = repo.get_browser_columns(mock_db, 128)
    assert first == second
    assert mock_db.execute.call_count == 1

    clear_all_caches()
    repo.get_browser_columns(mock_db, 128)
    assert mock_db.execute.call_count == 2


def test_form_create_batches_grid_inserts_into_one_execute(client):
    settings.ENABLE_WRITES = True
    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "login": "adm", "roles": ["Admin"], "ccId": 1}
    mock_db = MagicMock()
    mock_db.execute.return_value.first.return_value = (501,)
    app.dependency_overrides[get_db_write] = lambda: mock_db

    meta = {
        "schemaVersion": "sv1",
        "idField": "doc_id",
        "grids": {"132": {"saveWithForm": True, "parentField": "doc_id"}},
    }
    grid_cols = [
        {"col_name": "trans_id", "col_key": 1, "col_update": False},
        {"col_name": "doc_id", "col_key": 2, "col_update": False},
        {"col_name": "trans_idx", "col_key": 3, "col_update": False},
        {"col_name": "item_id", "col_update": True},
        {"col_name": "trans_qty", "col_update": True},
    ]

    with (
        patch("app.modules.form.router.meta_service.can_add", return_value=True),
        patch("app.modules.form.router.meta_service.get_form_meta", return_value=meta),
        patch("app.modules.form.router.meta_service.get_screen") as mock_screen,
        patch("app.modules.form.router.meta_service.process_header_save", return_value={"doc_remark": "batch"}),
        patch("app.modules.form.router.meta_service.repo.get_grid_columns", return_value=grid_cols),
        patch("app.modules.form.router.get_form_record", return_value={"header": {"doc_id": 501}, "grids": {}, "schemaVersion": "sv1"}),
    ):
        mock_screen.side_effect = lambda db, hid: (
            {"hdr_id": 129, "hdr_basetable": "[Sales].[Order]"}
            if hid == 129
            else {"hdr_id": 132, "hdr_basetable": "[Sales].[Order.Detail]"}
        )
        rows_payload = [{"item_id": i, "trans_qty": i * 2} for i in range(1, 6)]
        resp = client.post(
            "/v1/forms/129/records",
            json={"schemaVersion": "sv1", "header": {"doc_remark": "batch"}, "grids": {"132": {"rows": rows_payload}}},
        )
        assert resp.status_code == 200
        # 1 header INSERT + 1 batched grid INSERT (not 5 separate grid INSERTs!)
        assert mock_db.execute.call_count == 2
        grid_insert_call = mock_db.execute.call_args_list[1]
        batched_params = grid_insert_call.args[1]
        assert isinstance(batched_params, list)
        assert len(batched_params) == 5


def test_meta_and_menu_etag_304_and_role_isolation(client):
    token_gen = create_access_token({"sub": 1, "login": "u1", "roles": ["General"], "sid": "s1"})
    token_adm = create_access_token({"sub": 2, "login": "u2", "roles": ["Admin"], "sid": "s2"})
    mock_db = MagicMock()
    app.dependency_overrides[get_db] = lambda: mock_db

    fake_meta = {"hdrId": 128, "code": "Browser.SO", "schemaVersion": "abc12345", "columns": [], "filters": []}
    with patch("app.modules.meta.router.service.get_browser_meta", return_value=fake_meta):
        r1 = client.get("/v1/meta/browser/128", headers={"Authorization": f"Bearer {token_gen}"})
        assert r1.status_code == 200
        etag_gen = r1.headers["ETag"]
        assert r1.headers["Cache-Control"] == "private, max-age=0, must-revalidate"
        assert r1.headers["Vary"] == "Authorization"
        assert "Server-Timing" in r1.headers
        assert "db;dur=" in r1.headers["Server-Timing"]

        r2 = client.get(
            "/v1/meta/browser/128",
            headers={"Authorization": f"Bearer {token_gen}", "If-None-Match": etag_gen},
        )
        assert r2.status_code == 304
        assert r2.content == b""

        r3 = client.get(
            "/v1/meta/browser/128",
            headers={"Authorization": f"Bearer {token_adm}", "If-None-Match": etag_gen},
        )
        assert r3.status_code == 200
        assert r3.headers["ETag"] != etag_gen


def test_gzip_compression_on_large_payload(client):
    token = create_access_token({"sub": 1, "login": "u1", "roles": ["General"], "sid": "s-gz"})
    mock_db = MagicMock()
    app.dependency_overrides[get_db] = lambda: mock_db

    large_items = [
        {"hdrId": i, "code": f"Browser.Sales.Item{i}", "caption": f"Sales Item Screen Number {i}", "type": "browser", "module": "Sales", "group": None, "detailHdrId": None}
        for i in range(1, 80)
    ]
    with patch("app.modules.menu.router.get_menu_items", return_value={"count": len(large_items), "items": large_items}):
        resp = client.get("/v1/menu", headers={"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip"})
        assert resp.status_code == 200
        assert resp.headers.get("content-encoding") == "gzip"
        assert resp.json()["count"] == len(large_items)


def test_admin_metrics_endpoint_requires_admin_and_returns_stats(client):
    token_gen = create_access_token({"sub": 2, "login": "gen", "roles": ["General"], "sid": "s-m1"})
    token_adm = create_access_token({"sub": 1, "login": "adm", "roles": ["Admin"], "sid": "s-m2"})

    # Generate one recorded request first
    client.get("/health")

    r_denied = client.get("/v1/admin/metrics", headers={"Authorization": f"Bearer {token_gen}"})
    assert r_denied.status_code == 403

    r_ok = client.get("/v1/admin/metrics", headers={"Authorization": f"Bearer {token_adm}"})
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert "routes" in body
    assert "GET /health" in body["routes"]
    assert "p95Ms" in body["routes"]["GET /health"]
    assert "pools" in body
    assert "read" in body["pools"]
    assert "write" in body["pools"]

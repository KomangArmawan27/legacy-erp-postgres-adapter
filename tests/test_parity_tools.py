import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

from app.core.config import Settings, _resolve_env_file
from app.modules.menu.service import get_menu_items

ROOT_DIR = Path(__file__).resolve().parent.parent


def _load_parity_module():
    spec = importlib.util.spec_from_file_location("parity_diff", ROOT_DIR / "scripts" / "parity_diff.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_resolve_env_file_supports_override(monkeypatch, tmp_path):
    custom_env = tmp_path / ".env.custom"
    custom_env.write_text("DB_BACKEND=mssql\nDB_PORT=1433\nENABLE_WRITES=false\n", encoding="utf-8")

    monkeypatch.setenv("ENV_FILE", str(custom_env))
    assert _resolve_env_file() == str(custom_env)
    s = Settings(_env_file=str(custom_env))
    assert s.DB_BACKEND == "mssql"
    assert s.DB_PORT == 1433
    assert s.ENABLE_WRITES is False


def test_menu_sort_is_deterministic_by_hdr_id_on_caption_ties():
    # Intentionally unsorted input order with identical module/group/caption
    fake_screens = [
        {"hdr_id": 801, "hdr_code": "Browser.Inventory.Item.Database2", "hdr_cap": "Inventory", "hdr_type": "BROWSER", "hdr_level": "All", "has_expr": 1, "detail_hdr_id": 142},
        {"hdr_id": 141, "hdr_code": "Browser.Inventory.Item.Database", "hdr_cap": "Inventory", "hdr_type": "BROWSER", "hdr_level": "All", "has_expr": 1, "detail_hdr_id": 142},
        {"hdr_id": 602, "hdr_code": "Browser.Inventory.Item.Database.Goods", "hdr_cap": "Inventory", "hdr_type": "BROWSER", "hdr_level": "All", "has_expr": 1, "detail_hdr_id": 603},
    ]
    with patch("app.modules.menu.service.meta_service.list_screens", return_value=fake_screens):
        res = get_menu_items(MagicMock(), ["General"])
    assert [item["hdrId"] for item in res["items"]] == [141, 602, 801]


def test_parity_diff_mask_and_compare_endpoint():
    parity = _load_parity_module()

    a = {"schemaVersion": "aaa", "requestId": "r1", "items": [{"doc_id": 1, "total": "100.00"}]}
    b = {"schemaVersion": "bbb", "requestId": "r2", "items": [{"doc_id": 1, "total": "100.00"}]}
    assert parity.diff_json(parity.mask(a), parity.mask(b)) == []

    c = {"schemaVersion": "bbb", "requestId": "r2", "items": [{"doc_id": 1, "total": "200.00"}]}
    diffs = parity.diff_json(parity.mask(a), parity.mask(c))
    assert len(diffs) == 1
    assert "$.items[0].total" in diffs[0]

    # Mocked httpx.Client comparison
    mock_client = MagicMock(spec=httpx.Client)
    r_ms = httpx.Response(200, json=a)
    r_pg = httpx.Response(200, json=b)
    mock_client.request.side_effect = [r_ms, r_pg]
    ok, msg, body = parity.compare_endpoint(
        mock_client, "GET", "/v1/menu", "http://ms:8001", "http://pg:8002", "t1", "t2", expected_status=200
    )
    assert ok is True
    assert msg.startswith("PASS GET /v1/menu")
    assert body == b

    mock_client.request.side_effect = [httpx.Response(200, json=a), httpx.Response(500, json={"error": {}})]
    ok2, msg2, _ = parity.compare_endpoint(
        mock_client, "GET", "/v1/menu", "http://ms:8001", "http://pg:8002", "t1", "t2", expected_status=200
    )
    assert ok2 is False
    assert "FAIL GET /v1/menu" in msg2

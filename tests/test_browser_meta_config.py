import pytest
from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.main import app

pytestmark = pytest.mark.integration

admin_token = create_access_token({"sub": 1, "login": "admin", "roles": ["Admin"], "ccId": 1})
sales_token = create_access_token({"sub": 2, "login": "sales", "roles": ["Sales"], "ccId": 1})
client = TestClient(app)

admin_headers = {"Authorization": f"Bearer {admin_token}"}
sales_headers = {"Authorization": f"Bearer {sales_token}"}


def test_browser_meta_admin_endpoints():
    # 1. Get browser meta admin endpoint
    res = client.get("/v1/system/modules/browsers", headers=admin_headers)
    assert res.status_code == 200
    browsers = res.json().get("items", [])
    if not browsers:
        pytest.skip("No browsers found in test database")

    hdr_id = browsers[0]["hdr_id"]

    # 2. Get browser meta config & check introspection
    res_meta = client.get(f"/v1/system/modules/browsers/{hdr_id}/meta", headers=admin_headers)
    assert res_meta.status_code == 200
    meta = res_meta.json()
    assert "columns" in meta
    assert "filters" in meta
    assert "layout" in meta
    assert "available_columns" in meta
    assert "header" in meta

    # 3. Test Round-trip: use GET response body directly as PUT payload (or subset)
    payload = {
        "hdr_cap": meta.get("hdr_cap"),
        "hdr_basetable": meta.get("hdr_basetable"),
        "hdr_expr": meta.get("hdr_expr"),
        "style": meta.get("style"),
        "can_add": meta.get("can_add"),
        "can_remove": meta.get("can_remove"),
        "columns": meta.get("columns", []),
        "filters": meta.get("filters", [])
    }
    res_update = client.put(f"/v1/system/modules/browsers/{hdr_id}/meta", json=payload, headers=admin_headers)
    assert res_update.status_code == 200
    updated_meta = res_update.json()
    assert "columns" in updated_meta


def test_browser_meta_authorization_restrictions():
    res = client.get("/v1/system/modules/browsers", headers=sales_headers)
    assert res.status_code == 403

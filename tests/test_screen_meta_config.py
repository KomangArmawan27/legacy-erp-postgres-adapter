import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.db import get_db
from app.core.dialect import get_dialect
from app.core.security import create_access_token
from app.main import app

pytestmark = pytest.mark.integration

admin_token = create_access_token({"sub": 1, "login": "admin", "roles": ["Admin"], "ccId": 1})
client = TestClient(app)
admin_headers = {"Authorization": f"Bearer {admin_token}"}


def test_form_meta_admin_endpoints():
    res = client.get("/v1/system/modules/forms", headers=admin_headers)
    assert res.status_code == 200
    forms = res.json().get("items", [])
    if not forms:
        pytest.skip("No forms found in test database")

    hdr_id = forms[0]["hdr_id"]
    res_meta = client.get(f"/v1/system/modules/forms/{hdr_id}/meta", headers=admin_headers)
    assert res_meta.status_code == 200
    meta = res_meta.json()
    assert "columns" in meta
    assert "available_columns" in meta

    # Test round-trip PUT
    res_put = client.put(f"/v1/system/modules/forms/{hdr_id}/meta", json=meta, headers=admin_headers)
    assert res_put.status_code == 200
    assert "columns" in res_put.json()


def test_grid_meta_admin_endpoints():
    dialect = get_dialect()
    headers_table = dialect.system_table("form_headers")
    db_gen = get_db()
    db = next(db_gen)
    row = db.execute(text(f"SELECT hdr_id FROM {headers_table} WHERE hdr_type = 'GRID' LIMIT 1")).mappings().first()
    if not row:
        pytest.skip("No grids found in test database")

    hdr_id = row["hdr_id"]
    res_meta = client.get(f"/v1/system/modules/grids/{hdr_id}/meta", headers=admin_headers)
    assert res_meta.status_code == 200
    meta = res_meta.json()
    assert "columns" in meta
    assert "available_columns" in meta

    # Test round-trip PUT
    res_put = client.put(f"/v1/system/modules/grids/{hdr_id}/meta", json=meta, headers=admin_headers)
    assert res_put.status_code == 200
    assert "columns" in res_put.json()

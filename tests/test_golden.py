import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.main import app

pytestmark = pytest.mark.integration

TOKEN = create_access_token({"sub": 29, "login": "komang", "roles": ["General", "Admin"], "ccId": 1})
client = TestClient(app)
base_headers = {"Authorization": f"Bearer {TOKEN}"}
GOLDEN_DIR = Path(__file__).resolve().parent / "golden" / "run2"


def load_golden(filename: str):
    with open(GOLDEN_DIR / filename, encoding="utf-8") as f:
        return json.load(f)


def mask_volatile(obj):
    if isinstance(obj, dict):
        masked = {}
        for k, v in obj.items():
            if k in ("schemaVersion", "requestId", "id", "trans_id", "doc_id", "created_date", "doc_date", "date", "default"):
                masked[k] = "MASKED"
            else:
                masked[k] = mask_volatile(v)
        return masked
    if isinstance(obj, list):
        return [mask_volatile(item) for item in obj]
    return obj


def test_golden_menu():
    golden = load_golden("menu.json")
    resp = client.get("/v1/menu", headers=base_headers)
    assert resp.status_code == 200
    assert mask_volatile(resp.json()) == mask_volatile(golden)


def test_golden_browser_meta():
    golden = load_golden("browser_meta_128.json")
    resp = client.get("/v1/meta/browser/128", headers=base_headers)
    assert resp.status_code == 200
    assert mask_volatile(resp.json()) == mask_volatile(golden)


def test_golden_form_meta():
    golden = load_golden("form_meta_129.json")
    resp = client.get("/v1/meta/form/129", headers=base_headers)
    assert resp.status_code == 200
    assert mask_volatile(resp.json()) == mask_volatile(golden)


def test_golden_grid_meta():
    golden = load_golden("grid_meta_132.json")
    resp = client.get("/v1/meta/grid/132", headers=base_headers)
    assert resp.status_code == 200
    assert mask_volatile(resp.json()) == mask_volatile(golden)


def test_golden_picker_meta():
    golden = load_golden("picker_meta_803.json")
    resp = client.get("/v1/meta/picker/803", headers=base_headers)
    assert resp.status_code == 200
    assert mask_volatile(resp.json()) == mask_volatile(golden)


def test_golden_form_new():
    golden = load_golden("form_new_129.json")
    resp = client.get("/v1/forms/129/new", headers=base_headers)
    assert resp.status_code == 200
    assert mask_volatile(resp.json()) == mask_volatile(golden)

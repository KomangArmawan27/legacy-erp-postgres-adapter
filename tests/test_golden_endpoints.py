import json
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.main import app

pytestmark = pytest.mark.integration

TOKEN = create_access_token({"sub": 29, "login": "admin", "roles": ["General", "Admin"], "ccId": 1})
client = TestClient(app)
base_headers = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
GOLDEN_DIR = Path(__file__).resolve().parent / "golden"

browser_payload = {
    "hdr_code": "VIP_BROWSER_FIXED",
    "hdr_cap": "VIP Boutique Orders",
    "hdr_basetable": "vip_store_orders",
    "hdr_remark": "Browser for restricted store orders limited to VIP tier items"
}

form_payload = {
    "hdr_code": "VIP_ORDER_FIXED",
    "hdr_cap": "VIP Boutique Order",
    "hdr_level": "Admin",
    "hdr_basetable": "vip_store_orders"
}

grid_payload = {
    "hdr_id": 1,
    "col_order": 99,
    "col_name": "sku",
    "col_cap": "Restricted SKU",
    "col_uitype": "TextBox",
    "col_datatype": "string"
}

invalid_payload = {
    "hdr_code": None,
    "hdr_cap": "Invalid Browser"
}


def mask_volatile(obj):
    if isinstance(obj, dict):
        masked = {}
        for k, v in obj.items():
            if k in ("schemaVersion", "requestId", "id", "trans_id", "doc_id", "created_date", "doc_date", "date", "default", "hdr_id", "col_id", "cmd_id", "hdr_code"):
                masked[k] = "MASKED"
            else:
                masked[k] = mask_volatile(v)
        return masked
    if isinstance(obj, list):
        return [mask_volatile(item) for item in obj]
    return obj


def save_golden(filename: str, status_code: int, body: dict):
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    data = {
        "status_code": status_code,
        "response": mask_volatile(body)
    }
    with open(GOLDEN_DIR / filename, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def load_golden(filename: str):
    with open(GOLDEN_DIR / filename, encoding="utf-8") as f:
        return json.load(f)


def test_generate_and_assert_golden_browser():
    # Clean up any existing record first
    client.delete("/v1/system/modules/browsers/99999", headers=base_headers)
    resp = client.post("/v1/system/modules/browsers", json=browser_payload, headers=base_headers)
    data = {"status_code": resp.status_code, "response": mask_volatile(resp.json())}
    filename = "create_browser.json"
    
    golden_path = GOLDEN_DIR / filename
    if not golden_path.exists():
        save_golden(filename, resp.status_code, resp.json())
    
    golden = load_golden(filename)
    assert data["status_code"] == golden["status_code"]
    assert data["response"] == golden["response"]


def test_generate_and_assert_golden_form():
    resp = client.post("/v1/system/modules/forms", json=form_payload, headers=base_headers)
    data = {"status_code": resp.status_code, "response": mask_volatile(resp.json())}
    filename = "create_form.json"
    
    golden_path = GOLDEN_DIR / filename
    if not golden_path.exists():
        save_golden(filename, resp.status_code, resp.json())
    
    golden = load_golden(filename)
    assert data["status_code"] == golden["status_code"]
    assert data["response"] == golden["response"]


def test_generate_and_assert_golden_grid():
    resp = client.post("/v1/system/modules/grids", json=grid_payload, headers=base_headers)
    data = {"status_code": resp.status_code, "response": mask_volatile(resp.json())}
    filename = "create_grid.json"
    
    golden_path = GOLDEN_DIR / filename
    if not golden_path.exists():
        save_golden(filename, resp.status_code, resp.json())
        
    golden = load_golden(filename)
    assert data["status_code"] == golden["status_code"]
    assert data["response"] == golden["response"]


def test_generate_and_assert_golden_invalid_store_type():
    resp = client.post("/v1/system/modules/browsers", json=invalid_payload, headers=base_headers)
    data = {"status_code": resp.status_code, "response": mask_volatile(resp.json())}
    filename = "invalid_store_type.json"
    
    golden_path = GOLDEN_DIR / filename
    if not golden_path.exists():
        save_golden(filename, resp.status_code, resp.json())
        
    golden = load_golden(filename)
    assert data["status_code"] == golden["status_code"]
    # Mask SQL error details in message if dynamic, or just compare status
    assert data["status_code"] == 400

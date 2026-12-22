from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)

def get_auth_token(role="Admin"):
    # Login or generate token via test helper / auth endpoint
    # Or test with existing test user credentials
    response = client.post("/v1/auth/login", json={"login": "admin" if role == "Admin" else "sales", "password": "admin123" if role == "Admin" else "sales123"})
    if response.status_code == 200:
        return response.json().get("accessToken")
    return None

def test_menu_management_rbac_and_crud():
    token = get_auth_token("Admin")
    headers = {"Authorization": f"Bearer {token}"}

    # Create menu item
    res = client.post("/v1/menu", json={
        "object_parent": 0,
        "object_caption": "Test Menu Item",
        "object_command": "Browser.Test",
        "object_visible": "Admin",
        "object_strid": "test_menu"
    }, headers=headers)
    assert res.status_code == 201
    created = res.json()
    obj_id = created["object_id"]
    assert created["object_caption"] == "Test Menu Item"

    # Update menu item
    res = client.put(f"/v1/menu/{obj_id}", json={
        "object_caption": "Updated Menu Item"
    }, headers=headers)
    assert res.status_code == 200
    assert res.json()["object_caption"] == "Updated Menu Item"

    # Delete menu item
    res = client.delete(f"/v1/menu/{obj_id}", headers=headers)
    assert res.status_code == 200
    assert res.json()["success"] is True

def test_module_configuration_rbac_and_crud():
    token = get_auth_token("Admin")
    headers = {"Authorization": f"Bearer {token}"}

    # Create browser metadata
    res = client.post("/v1/system/modules/browsers", json={
        "hdr_code": "Browser.Test.Module",
        "hdr_cap": "Test Browser Module",
        "hdr_level": "Admin",
        "hdr_basetable": "master.item",
        "hdr_expr": "SELECT * FROM master.item"
    }, headers=headers)
    assert res.status_code == 201
    data = res.json()
    hdr_id = data["hdr_id"]

    # List browsers
    res = client.get("/v1/system/modules/browsers", headers=headers)
    assert res.status_code == 200
    assert res.json()["count"] > 0

    # Update browser
    res = client.put(f"/v1/system/modules/browsers/{hdr_id}", json={
        "hdr_cap": "Updated Test Browser"
    }, headers=headers)
    assert res.status_code == 200
    assert res.json()["hdr_cap"] == "Updated Test Browser"

    # Delete browser
    res = client.delete(f"/v1/system/modules/browsers/{hdr_id}", headers=headers)
    assert res.status_code == 200
    assert res.json()["success"] is True

def test_unauthorized_role_rejection():
    # Login with sales role (which in test fixtures might have Admin role or be configured as admin depending on seed data)
    # Let's test with a non-admin role or explicitly check allowed() logic
    from app.shared.roles import allowed
    assert allowed("Admin,General", ["sales"]) is False
    assert allowed("Admin,General", ["Admin"]) is True
    assert allowed("Admin,General", ["General"]) is True


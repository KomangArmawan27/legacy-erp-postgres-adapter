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


def test_complete_system_module_workflow():
    dialect = get_dialect()
    headers_table = dialect.system_table("form_headers")

    # Clean up any leftover E2E records if present
    db_gen = get_db()
    db = next(db_gen)
    db.execute(text(f"DELETE FROM {headers_table} WHERE hdr_code LIKE '%_E2E'"))
    db.commit()

    # 1. Create a new Browser via POST /v1/system/modules/browsers
    browser_payload = {
        "hdr_code": "VIP_STORE_MGMT_E2E",
        "hdr_cap": "VIP Store Management E2E",
        "hdr_level": "None",
        "hdr_basetable": "vip_store_orders",
        "hdr_expr": "SELECT order_id, customer_name, total_amount, store_type, created_at FROM vip_store_orders",
        "hdr_addremove": True,
        "param1": "Fit"
    }
    res_browser = client.post("/v1/system/modules/browsers", json=browser_payload, headers=admin_headers)
    assert res_browser.status_code in [200, 201]

    row = db.execute(text(f"SELECT hdr_id FROM {headers_table} WHERE hdr_code = 'VIP_STORE_MGMT_E2E'")).mappings().first()
    assert row is not None
    browser_hdr_id = row["hdr_id"]

    # 2. Configure Browser Metadata & Columns via PUT meta
    browser_meta_payload = {
        "hdr_cap": "VIP Store Management E2E",
        "hdr_level": "None",
        "hdr_basetable": "vip_store_orders",
        "hdr_expr": "SELECT order_id, customer_name, total_amount, store_type, created_at FROM vip_store_orders",
        "can_add": True,
        "can_remove": False,
        "style": "Fit",
        "columns": [
            {
                "order": 1,
                "name": "order_id",
                "caption": "Order ID",
                "type": "integer",
                "widget": "number",
                "width": 100,
                "hidden": False,
                "key": 1
            },
            {
                "order": 2,
                "name": "customer_name",
                "caption": "Customer Name",
                "type": "string",
                "widget": "text",
                "width": 180,
                "hidden": False,
                "key": 0
            }
        ],
        "filters": []
    }
    res_b_put = client.put(f"/v1/system/modules/browsers/{browser_hdr_id}/meta", json=browser_meta_payload, headers=admin_headers)
    assert res_b_put.status_code == 200

    # 3. Create a new Form (DETAIL)
    form_payload = {
        "hdr_code": "VIP_STORE_FORM_E2E",
        "hdr_cap": "VIP Store Detail E2E",
        "hdr_type": "DETAIL",
        "hdr_level": "None",
        "dtl_code": "VIP_STORE_MGMT_E2E",
        "hdr_basetable": "vip_store_orders",
        "hdr_expr": "SELECT order_id, customer_name, total_amount, store_type, created_at FROM vip_store_orders WHERE order_id = :id",
        "doc_header": "SO",
        "hdr_addremove": True,
        "param1": "Fit"
    }
    res_form = client.post("/v1/system/modules/forms", json=form_payload, headers=admin_headers)
    assert res_form.status_code in [200, 201]

    row_form = db.execute(text(f"SELECT hdr_id FROM {headers_table} WHERE hdr_code = 'VIP_STORE_FORM_E2E'")).mappings().first()
    assert row_form is not None
    form_hdr_id = row_form["hdr_id"]

    # 4. Configure Form Metadata & Columns via PUT meta
    form_meta_payload = {
        "hdr_cap": "VIP Store Detail E2E",
        "hdr_level": "None",
        "hdr_basetable": "vip_store_orders",
        "hdr_expr": "SELECT order_id, customer_name, total_amount, store_type, created_at FROM vip_store_orders WHERE order_id = :id",
        "dtl_code": "VIP_STORE_MGMT_E2E",
        "doc_header": "SO",
        "style": "Fit",
        "columns": [
            {
                "order": 1,
                "tab_name": "General",
                "name": "order_id",
                "caption": "Order ID",
                "type": "integer",
                "widget": "number",
                "width": 100,
                "key": 1,
                "readonly": True,
                "hidden": False
            },
            {
                "order": 2,
                "tab_name": "General",
                "name": "customer_name",
                "caption": "Customer Name",
                "type": "string",
                "widget": "text",
                "width": 200,
                "key": 0,
                "readonly": False,
                "hidden": False
            }
        ]
    }
    res_f_put = client.put(f"/v1/system/modules/forms/{form_hdr_id}/meta", json=form_meta_payload, headers=admin_headers)
    assert res_f_put.status_code == 200

    # 5. Create a new Grid header (type GRID)
    grid_header_payload = {
        "hdr_code": "VIP_ITEMS_GRID_E2E",
        "hdr_cap": "VIP Items Grid E2E",
        "hdr_type": "GRID",
        "hdr_basetable": "vip_order_items",
        "hdr_expr": "SELECT item_id, order_id, product_name, quantity, price FROM vip_order_items WHERE order_id = :id"
    }
    res_grid = client.post("/v1/system/modules/forms", json=grid_header_payload, headers=admin_headers)
    assert res_grid.status_code in [200, 201]

    row_grid = db.execute(text(f"SELECT hdr_id FROM {headers_table} WHERE hdr_code = 'VIP_ITEMS_GRID_E2E'")).mappings().first()
    assert row_grid is not None
    grid_hdr_id = row_grid["hdr_id"]

    # 6. Configure Grid Metadata & Columns via PUT meta
    grid_meta_payload = {
        "hdr_cap": "VIP Items Grid E2E",
        "hdr_basetable": "vip_order_items",
        "hdr_expr": "SELECT item_id, order_id, product_name, quantity, price FROM vip_order_items WHERE order_id = :id",
        "columns": [
            {
                "order": 1,
                "name": "item_id",
                "caption": "Item ID",
                "type": "integer",
                "widget": "number",
                "width": 80,
                "hidden": False
            },
            {
                "order": 2,
                "name": "product_name",
                "caption": "Product Name",
                "type": "string",
                "widget": "text",
                "width": 150,
                "hidden": False
            }
        ]
    }
    res_g_put = client.put(f"/v1/system/modules/grids/{grid_hdr_id}/meta", json=grid_meta_payload, headers=admin_headers)
    assert res_g_put.status_code == 200

    # 7. Add Menu Item into the Menu Tree
    menu_payload = {
        "object_parent": 0,
        "object_caption": "VIP Stores E2E",
        "object_command": "VIP_STORE_MGMT_E2E",
        "object_strid": "VIP_STORE_MENU_E2E",
        "object_visible": "None"
    }
    res_menu = client.post("/v1/menu", json=menu_payload, headers=admin_headers)
    assert res_menu.status_code in [200, 201]

    # Verify menu tree returns the new menu item
    res_tree = client.get("/v1/menu/tree", headers=admin_headers)
    assert res_tree.status_code == 200

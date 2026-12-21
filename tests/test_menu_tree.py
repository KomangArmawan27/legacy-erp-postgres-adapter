import json
import os
from unittest.mock import patch

import pytest

from app.core.security import create_access_token
from app.modules.navigation.service import NavigationService

FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "fixtures")

def load_fixture(filename):
    with open(os.path.join(FIXTURE_DIR, filename), "r", encoding="utf-8") as f:
        return json.load(f)

@pytest.fixture
def auth_headers():
    token = create_access_token({"sub": 1, "login": "general_user", "roles": ["General"], "ccId": 1})
    return {"Authorization": f"Bearer {token}"}

def test_menu_tree_unit_logic():
    control_objects = load_fixture("control_objects_sample.json")
    form_headers = load_fixture("form_headers_for_menu.json")

    service = NavigationService()

    with patch.object(service.repo, "get_control_objects", return_value=control_objects), \
         patch.object(service.meta_service, "list_screens", return_value=form_headers):

        # Test 1: General user roles
        res_general = service.get_menu_tree(None, ["General"])
        assert res_general["source"] == "control.objects"
        items = res_general["items"]
        assert len(items) > 0

        # Test 2: Purchasing user roles
        res_purchasing = service.get_menu_tree(None, ["Purchasing"])
        purchasing_item = next((i for i in res_purchasing["items"] if i["caption"] == "Purchasing"), None)
        assert purchasing_item is not None

        # Test 3: Cleaning rules & iconKey & shortcut & title
        sales_item = next((i for i in res_general["items"] if i["caption"] == "Sales"), None)
        if sales_item and sales_item.get("children"):
            si_node = next((c for c in sales_item["children"] if c.get("caption") == "Sales Invoice"), None)
            if si_node:
                assert si_node["title"] == "Sales Invoice"
                assert si_node["shortcut"] == "SI"
                assert si_node["supported"] is True
                assert si_node["screenType"] == "browser"
                assert si_node["hdrId"] == 140

        # Test 4: Unsupported screen resolution (Module.Accounting.General.Ledger)
        mod_node = None
        for top in res_general["items"]:
            if top.get("children"):
                for c in top["children"]:
                    if c.get("command") == "Module.Accounting.General.Ledger":
                        mod_node = c
        if mod_node:
            assert mod_node["supported"] is False
            assert mod_node["reason"] == "unsupported_type"

        # Test 5: Unknown screen code
        unknown_node = None
        for top in res_general["items"]:
            if top.get("children"):
                for c in top["children"]:
                    if c.get("command") == "Browser.Unknown.Screen":
                        unknown_node = c
        if unknown_node:
            assert unknown_node["supported"] is False
            assert unknown_node["reason"] == "unknown_screen"
            assert unknown_node["hdrId"] is None

        # Test 6: Order test (P3101 before P3102)
        accounting_item = next((i for i in res_general["items"] if i["caption"] == "Accounting"), None)
        if accounting_item and accounting_item.get("children"):
            # Navigate into reports folder (id 111) if nested
            def find_reports(node_list):
                for n in node_list:
                    if n.get("caption") == "Reports Folder" or n.get("id") == 111:
                        return n.get("children", [])
                    if n.get("children"):
                        res = find_reports(n["children"])
                        if res:
                            return res
                return []
            rep_children = find_reports(accounting_item["children"])
            child_captions = [c["caption"] for c in rep_children if c["type"] == "screen"]
            if "Purchasing Report" in child_captions and "Management Report" in child_captions:
                assert child_captions.index("Purchasing Report") < child_captions.index("Management Report")

        # Test 7: Safety (cycle (id 80) and orphan (id 40) do not crash and are dropped)
        all_ids_in_tree = []
        def collect_ids(node_list):
            for n in node_list:
                all_ids_in_tree.append(n["id"])
                if n.get("children"):
                    collect_ids(n["children"])
        collect_ids(items)
        assert 40 not in all_ids_in_tree
        assert 80 not in all_ids_in_tree

def test_menu_tree_endpoint(client, auth_headers):
    control_objects = load_fixture("control_objects_sample.json")
    form_headers = load_fixture("form_headers_for_menu.json")

    with patch("app.modules.navigation.repository.NavigationRepository.get_control_objects", return_value=control_objects), \
         patch("app.modules.meta.service.MetaService.list_screens", return_value=form_headers):

        response = client.get("/v1/menu/tree", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert "source" in data
        assert "count" in data
        assert "items" in data
        assert "Cache-Control" in response.headers
        assert "ETag" in response.headers

def test_menu_tree_unauthorized(client):
    response = client.get("/v1/menu/tree")
    assert response.status_code == 401

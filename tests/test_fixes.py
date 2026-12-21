from datetime import date, datetime
from decimal import Decimal

from app.shared.expr.evaluator import evaluate_expression
from app.shared.types import clean_caption, normalize_type, serialize_row


def test_clean_caption():
    assert clean_caption("Item AccInv<br/>Monitor") == "Item AccInv Monitor"
    assert clean_caption("<b>Sales Order</b>") == "Sales Order"
    assert clean_caption("   Spaces   ") == "Spaces"
    assert clean_caption(None) == ""

def test_serialize_row_decimals():
    row = {
        "doc_discfactor": Decimal("0E-17"),
        "total": Decimal("1E+2"),
        "negative": Decimal("-0.0000"),
        "val": 123,
    }
    serialized = serialize_row(row)
    assert serialized["doc_discfactor"] == "0.00000000000000000"
    assert serialized["total"] == "100"
    assert serialized["negative"] == "-0.0000"
    assert serialized["val"] == 123

def test_normalize_type_variations():
    assert normalize_type("integer", "int", "doc_id", 0) == "integer"
    assert normalize_type("number", "decimal", "trans_qty", 2) == "number"
    assert normalize_type(None, "date", "doc_date", 0) == "date"

def test_expression_now_and_dateadd():
    context = {}
    res = evaluate_expression("NOW()", context)
    assert isinstance(res, datetime)

    res_date = evaluate_expression("DATEADD(-360, TODAY())", context)
    assert isinstance(res_date, date)


def test_form_meta_layout_fields_have_boolean_hidden():
    from unittest.mock import MagicMock, patch

    from app.modules.meta.service import MetaService

    ms = MetaService()
    mock_db = MagicMock()
    header = {
        "hdr_id": 129,
        "hdr_code": "Form.Sales.Order",
        "hdr_cap": "Sales Order",
        "hdr_type": "DETAIL",
        "hdr_level": "General",
        "doc_header": "SO",
    }
    details = [
        {"col_id": 1, "col_order": 1, "col_name": "doc_id", "col_PK": 1, "col_uitype": "text", "col_hide": False},
        {"col_id": 2, "col_order": 2, "col_name": "", "col_PK": 0, "col_uitype": "label", "col_hide": None, "col_controlexpr": "<b>Note</b>"},
        {"col_id": 3, "col_order": 3, "col_name": "", "col_PK": 0, "col_uitype": "grid", "col_hide": False, "col_controlexpr": "Grid.Test"},
    ]
    with (
        patch.object(ms, "get_screen", return_value=header),
        patch.object(ms.repo, "get_form_details", return_value=details),
        patch.object(ms.repo, "get_variables", return_value=[]),
        patch.object(ms.repo, "get_commands", return_value=[]),
        patch.object(ms, "resolve_hdr_id", return_value=None),
    ):
        meta = ms.get_form_meta(mock_db, 129, ["General"])
        for tab in meta["tabs"]:
            for field in tab["fields"]:
                assert isinstance(field["hidden"], bool)

import pytest

from app.core.dialect import MssqlDialect, PostgresDialect
from app.core.errors import InvalidSort
from app.core.pagination import (
    build_keyset_predicate,
    decode_cursor,
    encode_cursor,
    escape_like_string,
    finish_page,
    make_fingerprint,
    resolve_sort,
)


def test_encode_decode_cursor():
    data = {"v": 1, "m": "keyset", "last": ["2026-10-20", 900101], "fp": "9b1c4e07"}
    cursor = encode_cursor(data)
    decoded = decode_cursor(cursor)
    assert decoded == data


def test_decode_invalid_cursor():
    assert decode_cursor(None) is None
    assert decode_cursor("not-base64!!!") is None
    bad_data = encode_cursor({"v": 2, "m": "keyset", "last": []})
    assert decode_cursor(bad_data) is None


def test_fingerprint():
    fp1 = make_fingerprint(1422, [("doc_date", "desc")], {"status": "1"}, "test", 1)
    fp2 = make_fingerprint(1422, [("doc_date", "desc")], {"status": "1"}, "test", 1)
    fp3 = make_fingerprint(1422, [("doc_date", "desc")], {"status": "2"}, "test", 1)
    assert fp1 == fp2
    assert fp1 != fp3


def test_resolve_sort():
    known = {"doc_date", "doc_no", "doc_id", "status"}
    res1 = resolve_sort(known, None, [("doc_date", "desc")], "doc_id")
    assert res1 == [("doc_date", "desc"), ("doc_id", "desc")]

    res2 = resolve_sort(known, "doc_no:asc", [("doc_date", "desc")], "doc_id")
    assert res2 == [("doc_no", "asc"), ("doc_id", "desc")]

    with pytest.raises(InvalidSort):
        resolve_sort(known, "unknown_col:asc", [("doc_date", "desc")], "doc_id")


def test_build_keyset_predicate_postgres_and_mssql():
    sort = [("doc_date", "desc"), ("doc_id", "desc")]
    pg = PostgresDialect()
    sql_pg, params_pg = build_keyset_predicate(sort, ["2026-10-20", 900101], dialect=pg)
    assert 'x."doc_date" < :ks0' in sql_pg
    assert 'x."doc_date" = :ks1' in sql_pg
    assert 'x."doc_id" < :ks2' in sql_pg
    assert params_pg == {"ks0": "2026-10-20", "ks1": "2026-10-20", "ks2": 900101}

    ms = MssqlDialect()
    sql_ms, params_ms = build_keyset_predicate(sort, ["2026-10-20", 900101], dialect=ms)
    assert "x.[doc_date] < :ks0" in sql_ms
    assert "x.[doc_id] < :ks2" in sql_ms
    assert params_ms == {"ks0": "2026-10-20", "ks1": "2026-10-20", "ks2": 900101}

    sql_null, params_null = build_keyset_predicate(
        [("doc_date", "desc"), ("doc_id", "desc")], [None, 900101], dialect=pg
    )
    assert "IS NULL" in sql_null
    assert params_null == {"ks0": 900101}

    sql_asc, params_asc = build_keyset_predicate(
        [("doc_date", "asc"), ("doc_id", "asc")], ["2026-10-20", 900101], dialect=pg
    )
    assert "> :ks0" in sql_asc
    assert params_asc == {"ks0": "2026-10-20", "ks1": "2026-10-20", "ks2": 900101}


def test_escape_like_string():
    assert escape_like_string("test%_[]\\", dialect=PostgresDialect()) == "test\\%\\_[]\\\\"
    assert escape_like_string("test%_[]\\", dialect=MssqlDialect()) == "test\\%\\_\\[]\\\\"


def test_finish_page():
    rows = [{"doc_id": i} for i in range(5)]
    page = finish_page(rows, 3, [("doc_id", "asc")], 1422, "12345678")
    assert page.pageSize == 3
    assert page.hasMore is True
    assert len(page.items) == 3
    assert page.nextCursor is not None

    page_exact = finish_page(rows[:3], 3, [("doc_id", "asc")], 1422, "12345678")
    assert page_exact.hasMore is False
    assert page_exact.nextCursor is None

"""Executed results are stored in full. No injected LIMIT. Hash matches a re-run."""

from __future__ import annotations

import hashlib
from pathlib import Path

import duckdb
import pytest
from dms_executor import result_store as result_store_mod
from dms_executor.demo_warehouse import connect_file
from dms_executor.result_store import (
    PREVIEW_ROWS,
    canonical_sha256,
    download,
    execute_and_store,
    get,
    page,
    reset,
    sql_injects_row_cap,
    store_rows,
)
from fastapi.testclient import TestClient

N = 25_000
SQL = "SELECT id, name FROM items ORDER BY id"


def _seed(path: Path, n: int = N) -> None:
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE items (id INTEGER, name VARCHAR)")
    con.execute(
        f"INSERT INTO items SELECT i, 'row-' || i FROM generate_series(1, {int(n)}) t(i)"
    )
    con.close()


def _run(path: Path, sql: str = SQL):
    con = connect_file(path)
    try:
        return execute_and_store(con, sql)
    finally:
        con.close()


@pytest.fixture()
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "results"
    monkeypatch.setenv("DMS_RESULT_STORE", str(root))
    reset(root)
    return root


def test_sql_injects_row_cap_detects_harness_wrappers_only() -> None:
    assert sql_injects_row_cap("SELECT * FROM t") is False
    assert sql_injects_row_cap("SELECT * FROM t LIMIT 10") is False
    assert sql_injects_row_cap("SELECT * FROM (SELECT 1) AS _dms_bounded LIMIT 200") is True
    assert sql_injects_row_cap("SELECT * FROM (SELECT 1) AS _dms_cap LIMIT 1000") is True


def test_index_is_capped_sidecar_is_source_of_truth(store: Path) -> None:
    cap = result_store_mod._INDEX_CAP
    ids: list[str] = []
    for i in range(cap + 8):
        stored = store_rows(["n"], [{"n": i}], sql=f"SELECT {i}")
        ids.append(stored.result_id)
    assert len(result_store_mod._INDEX) == cap
    first = get(ids[0])
    assert first.row_count == 1
    assert first.sql == "SELECT 0"
    last = get(ids[-1])
    assert last.sql == f"SELECT {cap + 7}"


def test_25000_row_list_hash_matches_a_rerun(tmp_path: Path, store: Path) -> None:
    db = tmp_path / "list.duckdb"
    _seed(db)
    stored, rows, err = _run(db)
    assert err is None
    assert stored is not None
    assert rows is not None
    assert stored.row_count == N
    assert len(rows) == N
    assert sql_injects_row_cap(stored.sql) is False
    assert "LIMIT" not in stored.sql.upper()
    assert stored.sql == SQL
    assert len(stored.preview) == PREVIEW_ROWS
    body, name, media = download(stored.result_id, "parquet")
    assert name.endswith(".parquet")
    assert "parquet" in media
    assert stored.file_sha256 == hashlib.sha256(body).hexdigest()

    again, rows2, err2 = _run(db)
    assert err2 is None
    assert again is not None
    assert again.row_count == N
    assert again.sha256 == stored.sha256
    body2, _n2, _m2 = download(again.result_id, "parquet")
    assert hashlib.sha256(body2).hexdigest() == again.file_sha256
    assert again.sha256 == canonical_sha256(again.columns, rows2 or [])
    assert stored.sha256 == again.sha256

    con = duckdb.connect(":memory:")
    counted = con.execute(
        "SELECT count(*) FROM read_parquet('"
        + str(stored.parquet_path).replace("'", "''")
        + "')"
    ).fetchone()
    con.close()
    assert counted is not None
    assert int(counted[0]) == N


def test_executed_sql_contains_no_injected_limit(tmp_path: Path, store: Path) -> None:
    db = tmp_path / "plain.duckdb"
    _seed(db, n=20)
    stored, rows, err = _run(db, "SELECT id FROM items")
    assert err is None
    assert stored is not None
    assert rows is not None
    assert stored.sql == "SELECT id FROM items"
    assert sql_injects_row_cap(stored.sql) is False
    from dms_executor.big_schema import prepare_sql

    prepared, why = prepare_sql("SELECT id FROM items")
    assert why is None
    assert prepared == "SELECT id FROM items"
    assert sql_injects_row_cap(prepared or "") is False


def test_preview_is_50_and_page_walks_the_store(tmp_path: Path, store: Path) -> None:
    rows = [{"id": i, "name": f"r{i}"} for i in range(80)]
    stored = store_rows(["id", "name"], rows, sql="SELECT id, name FROM t")
    assert stored.row_count == 80
    assert len(stored.preview) == PREVIEW_ROWS
    payload = stored.model_payload()
    assert payload["row_count"] == 80
    assert payload["preview_rows"] == PREVIEW_ROWS
    assert payload["truncated"] is False
    first = page(stored.result_id, offset=0, limit=10)
    assert first["row_count"] == 80
    assert [row["id"] for row in first["rows"]] == list(range(10))
    second = page(stored.result_id, offset=50, limit=10)
    assert [row["id"] for row in second["rows"]] == list(range(50, 60))
    csv_body, csv_name, csv_type = download(stored.result_id, "csv")
    assert csv_name.endswith(".csv")
    assert csv_type == "text/csv"
    lines = csv_body.decode("utf-8").strip().splitlines()
    assert lines[0] == "id,name"
    assert len(lines) == 81
    xlsx_body, xlsx_name, xlsx_type = download(stored.result_id, "xlsx")
    assert xlsx_name.endswith(".xlsx")
    assert "spreadsheet" in xlsx_type
    assert xlsx_body[:2] == b"PK"
    loaded = get(stored.result_id)
    assert loaded.sha256 == stored.sha256


def test_timeout_is_an_error_not_a_limit() -> None:
    import time

    class Slow:
        def execute(self, _sql: str) -> Slow:
            time.sleep(0.05)
            return self

        def interrupt(self) -> None:
            self.hit = True

        description = [("n", None)]

        def fetchall(self) -> list[tuple[int]]:
            return [(1,)]

    stored, rows, err = execute_and_store(Slow(), "SELECT 1", timeout_s=0.01)
    assert stored is None
    assert rows is None
    assert err == "statement_timeout"


def test_5000_row_list_on_chat_ask_envelope_is_whole_and_stored(
    tmp_path: Path, store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#940/#950: a 5,000-row answer returns and stores every row, no LIMIT injected.

    Asserted on the POST /v1/chat/ask envelope (rule 10a) and on the stored
    result read back through /v1/results, not only on the SQL.
    """
    import json
    from typing import Any

    import httpx
    from dms_core import ov_chat
    from dms_executor import plain_path
    from dms_executor.envelope import assert_envelope_valid
    from test_ov_wait_01 import _SPACE, _ask_client, _Cortex
    from test_plain_path_01 import Script, _answer, _quantities, _use

    n = 5000
    monkeypatch.setattr(ov_chat, "_sleep", lambda _s: None)
    monkeypatch.setattr(
        httpx,
        "post",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no live network")),
    )
    client = _ask_client(tmp_path, monkeypatch, _Cortex())
    con = duckdb.connect(str(tmp_path / "ov_wait.duckdb"))
    try:
        con.execute("DELETE FROM suppliers")
        con.execute(
            "INSERT INTO suppliers "
            "(supplier_id, supplier_name, country, lead_time_days, risk_score, last_audit_date) "
            "SELECT 'SUP-' || lpad(CAST(i AS VARCHAR), 5, '0'), "
            "'Supplier ' || CAST(i AS VARCHAR), 'MY', i, 10.25 + i, DATE '2026-09-01' "
            f"FROM generate_series(1, {n}) t(i)"
        )
        source = con.execute("SELECT count(*) FROM suppliers").fetchone()
    finally:
        con.close()
    assert source is not None and int(source[0]) == n

    sql = "SELECT supplier_id, lead_time_days FROM suppliers ORDER BY lead_time_days"

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([n, 1, n])
        if tools == ["return_answer"]:
            return _answer(
                "{f1} suppliers are listed, lead times from {f2} to {f3} days.",
                (n, 1, n),
            )
        return _use("run_sql", {"sql": sql}, "sql_5000")

    script = Script([_step])
    monkeypatch.setenv(plain_path.FLAG, "1")
    monkeypatch.setattr(plain_path, "ov_chat", script)
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={
                "question": "List every supplier with its lead time",
                "space_id": _SPACE,
                "session_id": "ses_5000_rows",
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert_envelope_valid(body)
        assert body["badge"] == "AI_SQL_RAN", body["text"]
        assert body["abstained"] is False
        assert "5000 suppliers are listed" in body["text"]
        for word in ("capped", "truncat", "first 1000", "first 50 "):
            assert word not in body["text"].lower()

        # Every row is on the envelope, in order, and the count matches the source.
        rows = body["rows"]
        assert len(rows) == n == int(source[0])
        assert rows[0] == {"supplier_id": "SUP-00001", "lead_time_days": 1}
        assert rows[999]["supplier_id"] == "SUP-01000"
        assert rows[1000]["supplier_id"] == "SUP-01001"
        assert rows[n - 1] == {"supplier_id": "SUP-05000", "lead_time_days": n}
        assert [r["lead_time_days"] for r in rows] == list(range(1, n + 1))

        # The executed SQL is the model's SQL, unchanged: no injected LIMIT.
        assert body["sql_used"].strip() == sql
        assert "LIMIT" not in body["sql_used"].upper()

        # The stored result is whole and matches the envelope rows byte for byte.
        result = body["result"]
        assert result["row_count"] == n
        stored = get(result["id"])
        assert stored.row_count == n
        assert stored.sql.strip() == sql
        assert sql_injects_row_cap(stored.sql) is False
        assert stored.sha256 == result["sha256"]
        assert stored.sha256 == canonical_sha256(["supplier_id", "lead_time_days"], rows)
        pq = duckdb.connect(":memory:")
        try:
            counted = pq.execute(
                "SELECT count(*), min(lead_time_days), max(lead_time_days) FROM read_parquet('"
                + str(stored.parquet_path).replace("'", "''")
                + "')"
            ).fetchone()
        finally:
            pq.close()
        assert counted == (n, 1, n)

        # Paging and download read the stored result, not a preview.
        tail = client.get(f"/v1/results/{result['id']}", params={"offset": n - 2, "limit": 10})
        assert tail.status_code == 200, tail.text
        tail_body = tail.json()
        assert tail_body["row_count"] == n
        assert [r["supplier_id"] for r in tail_body["rows"]] == ["SUP-04999", "SUP-05000"]
        csv_resp = client.get(f"/v1/results/{result['id']}/download", params={"format": "csv"})
        assert csv_resp.status_code == 200
        lines = csv_resp.text.strip().splitlines()
        assert len(lines) == n + 1
        assert lines[-1] == "SUP-05000,5000"

        # The model saw a preview that says it is one, plus the exact count.
        compose = next(c for c in script.calls if c["tools"] == ["return_answer"])
        tool_msg = next(m for m in compose["messages"] if m.get("role") == "tool")
        payload = json.loads(tool_msg["content"])
        assert payload["row_count"] == n
        assert payload["truncated"] is False
        assert payload["result_id"] == result["id"]
        assert payload["preview_rows"] == len(payload["rows"]) < n
        compose_text = json.dumps(compose["messages"])
        assert f"<row_count>{n}</row_count>" in compose_text
        assert f"of the {n} stored rows" in compose_text
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()


def test_http_page_and_download(store: Path) -> None:
    from dms_api.app import create_app
    from dms_api.settings import get_settings

    rows = [{"id": i} for i in range(12)]
    stored = store_rows(["id"], rows, sql="SELECT id FROM t")
    get_settings.cache_clear()
    client = TestClient(create_app())
    resp = client.get(f"/v1/results/{stored.result_id}", params={"offset": 2, "limit": 3})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["row_count"] == 12
    assert [row["id"] for row in body["rows"]] == [2, 3, 4]
    parquet = client.get(
        f"/v1/results/{stored.result_id}/download", params={"format": "parquet"}
    )
    assert parquet.status_code == 200
    assert parquet.content == stored.parquet_path.read_bytes()
    csv_resp = client.get(
        f"/v1/results/{stored.result_id}/download", params={"format": "csv"}
    )
    assert csv_resp.status_code == 200
    assert csv_resp.text.splitlines()[0] == "id"
    missing = client.get("/v1/results/resabcdefghijklmnopqrstuvwxyzab")
    assert missing.status_code == 404

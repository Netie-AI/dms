"""Executed results are stored in full. No injected LIMIT. Hash matches a re-run."""

from __future__ import annotations

import hashlib
from pathlib import Path

import duckdb
import pytest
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

"""SHARED-WH-LOCK-01 (#976): an upload while Cortex holds the shared file.

Cortex reads the same ``DMS_WAREHOUSE_DB`` from its own process, through a
read-only DuckDB instance. DuckDB lets no second process open the file
read-write beside it, so the ingest write failed with "Could not set lock on
file" and the route answered 500. The holder here is a real second process
doing what Cortex does. The assertions are on the HTTP receipt, not internals.

The wait is bounded: each open waits ``DMS_LAKE_INGEST_WAIT_S`` and
``ingest_after_readers`` tries ``INGEST_BUSY_ATTEMPTS`` times with backoff. Past
that the upload is the same named 409 a reader lease in this process gives,
with code ``warehouse_busy`` and a plain message.
"""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from dms_api.app import create_app
from dms_api.settings import get_settings
from fastapi.testclient import TestClient

_HOLDER = """
import sys, time, duckdb
con = duckdb.connect(sys.argv[1], read_only=True)
print("held", flush=True)
time.sleep(float(sys.argv[2]))
con.close()
"""

_CSV = b"sku,qty\nA,1\nB,2\nC,3\n"


@contextmanager
def _cortex_holds_the_file(db: Path, seconds: float) -> Iterator[subprocess.Popen[str]]:
    proc = subprocess.Popen(
        [sys.executable, "-I", "-c", _HOLDER, str(db), str(seconds)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "held"
        yield proc
    finally:
        proc.wait(timeout=60)


@pytest.fixture()
def warehouse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from dms_executor import demo_warehouse as dw
    from dms_executor import lake_registry

    path = tmp_path / "shared_976.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(path))
    monkeypatch.delenv("DMS_SCALE_LAKE", raising=False)
    dw._SEEDED.clear()
    dw.ensure_demo_warehouse(path)
    get_settings.cache_clear()
    yield path
    lake_registry.close_lakes()
    get_settings.cache_clear()


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    import dms_api.routes.studio as studio_routes
    from cortex_client.gate import ComplianceDecision

    monkeypatch.setattr(
        studio_routes,
        "compliance_gate",
        lambda *, action, **_: ComplianceDecision(allowed=True, reason="test_allow", action=action),
    )
    # A 500 is a status here, not an exception in the test.
    return TestClient(create_app(), raise_server_exceptions=False)


def _upload(client: TestClient, name: str = "sales976.csv"):
    return client.post(
        "/v1/studio/ingest-batch",
        files=[("files", (name, _CSV, "text/csv"))],
    )


def _tables(db: Path) -> set[str]:
    from dms_executor.demo_warehouse import connect_serving

    con = connect_serving(db)
    try:
        rows = con.execute("SELECT table_name FROM information_schema.tables").fetchall()
    finally:
        con.close()
    return {str(r[0]).lower() for r in rows}


def test_upload_while_cortex_holds_the_file_briefly_is_ingested(
    warehouse: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_LAKE_INGEST_WAIT_S", "10")
    started = time.monotonic()
    with _cortex_holds_the_file(warehouse, 1.0):
        res = _upload(client)
    assert res.status_code == 200, res.text  # was 500: Could not set lock on file
    body = res.json()
    assert body["ingested"] == 1 and body["need_attention"] == 0, body
    assert time.monotonic() - started >= 0.8  # it waited for the holder, it did not skip
    assert any("sales976" in t for t in _tables(warehouse))  # the next read sees the table


def test_upload_while_cortex_holds_the_file_too_long_is_a_named_refusal(
    warehouse: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_api.wiring import INGEST_BUSY_MESSAGE
    from dms_executor.lake_registry import INGEST_BUSY_ATTEMPTS

    monkeypatch.setenv("DMS_LAKE_INGEST_WAIT_S", "0.2")
    # Every try waits 0.2s; backoff between tries is 0.5, 1, 2 (capped at 8).
    bound = INGEST_BUSY_ATTEMPTS * 0.2 + sum(
        min(0.5 * 2**i, 8.0) for i in range(INGEST_BUSY_ATTEMPTS - 1)
    )
    hold = bound + 3.0
    before = _tables(warehouse)
    with _cortex_holds_the_file(warehouse, hold) as holder:
        started = time.monotonic()
        res = _upload(client)
        elapsed = time.monotonic() - started
        still_held = holder.poll() is None
    assert still_held  # the refusal came while the file was still held: no endless block
    assert elapsed < bound + 2.0, elapsed  # bounded by the wait and the retries
    assert res.status_code == 409, res.text  # a named refusal, never a 500
    detail = res.json()["detail"]
    assert detail["code"] == "warehouse_busy"
    assert detail["status"] == "busy, retrying"
    assert detail["message"] == INGEST_BUSY_MESSAGE  # plain words the user reads
    assert res.headers["retry-after"] == "5"
    assert "lock" not in res.text.lower()  # no driver text reaches the user
    assert "duckdb" not in res.text.lower()
    assert _tables(warehouse) == before  # nothing half-written

    again = _upload(client)  # the holder is gone: the same upload now lands
    assert again.status_code == 200, again.text
    assert again.json()["ingested"] == 1
    assert any("sales976" in t for t in _tables(warehouse))

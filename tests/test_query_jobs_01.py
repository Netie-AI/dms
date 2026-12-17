"""DMS-JOBS-01: async query jobs and summary tables. Flag ``DMS_QUERY_JOBS``.

A job is one gated SELECT run in a child process with its own memory cap
and spill directory. These tests read what the client receives: the job
record, its events, the masked pages, and the Parquet file the row count
and hash describe. Not PASS.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[1]
ACTOR = "user-a"
SPACE = "sp_jobs"
BIG_ROWS = 3_000_000
#: Runs until cancelled: a nested-loop join over BIG_ROWS squared pairs.
ENDLESS = "SELECT COUNT(*) AS n FROM big a, big b WHERE a.k + b.k = -1"


@pytest.fixture(scope="module")
def lake(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db = tmp_path_factory.mktemp("jobs_lake") / "lake.duckdb"
    con = duckdb.connect(str(db))
    con.execute(
        f"CREATE TABLE big AS SELECT range AS k, md5(range::VARCHAR) AS s FROM range({BIG_ROWS})"
    )
    con.execute("CREATE TABLE secret_table AS SELECT 1 AS x")
    con.close()
    return db


@pytest.fixture
def jobs_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    from dms_executor import query_jobs

    monkeypatch.setenv("DMS_QUERY_JOBS", "1")
    monkeypatch.setenv("DMS_QUERY_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("DMS_LAKE_MEMORY_LIMIT", "64MB")
    monkeypatch.setenv("DMS_LAKE_THREADS", "2")
    yield tmp_path / "jobs"
    query_jobs.clear_jobs()


def _submit(lake: Path, sql: str, **kwargs: Any) -> dict[str, Any]:
    from dms_executor import query_jobs

    return query_jobs.submit(
        sql=sql, space_id=SPACE, actor=ACTOR, warehouse=lake, grants={"big"}, **kwargs
    )


def _wait(job_id: str, timeout: float = 120.0) -> dict[str, Any]:
    from dms_executor import query_jobs

    return query_jobs.wait(job_id, actor=ACTOR, space_id=SPACE, timeout=timeout)


def _events(job_id: str) -> list[dict[str, Any]]:
    from dms_executor import query_jobs

    return query_jobs.events(job_id, actor=ACTOR, space_id=SPACE)


def _wait_stage(job_id: str, stage: str, timeout: float = 30.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if any(e["stage"] == stage for e in _events(job_id)):
            return
        time.sleep(0.05)
    raise AssertionError(f"no {stage} event: {_events(job_id)}")


def test_flag_accepts_only_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.routes import query_jobs as route
    from dms_executor import query_jobs

    monkeypatch.delenv("DMS_QUERY_JOBS", raising=False)
    assert query_jobs.enabled() is False
    assert route.enabled() is False
    for value in ("", "0", "true", "01", "1 ", " 1", "yes"):
        monkeypatch.setenv("DMS_QUERY_JOBS", value)
        assert query_jobs.enabled() is False
        assert route.enabled() is False
    monkeypatch.setenv("DMS_QUERY_JOBS", "1")
    assert query_jobs.enabled() is True
    assert route.enabled() is True


def test_flag_off_routes_are_absent_and_submit_refuses(
    monkeypatch: pytest.MonkeyPatch, lake: Path
) -> None:
    monkeypatch.delenv("DMS_QUERY_JOBS", raising=False)
    from dms_api.app import create_app
    from dms_executor import query_jobs
    from fastapi.testclient import TestClient

    app = create_app()
    paths = {str(getattr(route, "path", "")) for route in app.routes}
    assert not any(path.startswith("/v1/query-jobs") for path in paths)
    client = TestClient(app)
    assert (
        client.post("/v1/query-jobs", json={"space_id": "s", "sql": "SELECT 1"}).status_code == 404
    )
    assert client.get("/v1/query-jobs/abc?space_id=s").status_code == 404
    with pytest.raises(PermissionError):
        query_jobs.submit(sql="SELECT k FROM big", space_id=SPACE, warehouse=lake, grants={"big"})


def test_route_module_does_not_import_executor() -> None:
    text = (ROOT / "apps/api/dms_api/routes/query_jobs.py").read_text(encoding="utf-8")
    assert "dms_executor" not in text
    assert "duckdb" not in text


def test_job_reports_estimate_progress_and_the_full_result(jobs_on: Path, lake: Path) -> None:
    """2,500 groups: more than the preview, more than one page, all of them stored."""
    sql = (
        "SELECT a.k % 2500 AS g, COUNT(*) AS n, MAX(b.s) AS m "
        "FROM big a JOIN big b ON a.k = b.k GROUP BY 1 ORDER BY 1"
    )
    doc = _submit(lake, sql)
    assert doc["status"] == "queued"
    doc = _wait(doc["job_id"])
    assert doc["status"] == "done", doc
    stages = [e["stage"] for e in _events(doc["job_id"])]
    assert stages[0] == "queued"
    assert stages[-1] == "done"
    assert stages.index("estimate") < stages.index("running") < stages.index("done")
    running = [e for e in _events(doc["job_id"]) if e["stage"] == "running"]
    pcts = [e["progress"] for e in running if e.get("progress") is not None]
    assert pcts, running
    assert all(0.0 <= p <= 100.0 for p in pcts)
    # The first running event is the job's own edge (0%). DuckDB's own
    # samples follow and are labelled as such, so a client can tell them apart.
    assert running[0]["source"] == "boundary" and running[0]["progress"] == 0.0
    engine = [e["progress"] for e in running if e["source"] == "engine" and e["progress"]]
    assert engine and all(0.0 < p <= 100.0 for p in engine), running
    edges = [e for e in _events(doc["job_id"]) if e.get("source") == "boundary"]
    assert [(e["stage"], e["progress"]) for e in edges] == [("running", 0.0), ("writing", 100.0)]
    # The optimizer's estimate names the table it scans and its stored rows.
    scans = doc["estimate"]["scans"]
    assert {s["table"] for s in scans} == {"main.big"}
    assert all(s["table_rows"] == BIG_ROWS for s in scans)
    assert doc["estimate"]["scan_rows"] == 2 * BIG_ROWS
    # Exact row count, no LIMIT: the stored file holds every group.
    assert doc["row_count"] == 2500
    result = jobs_on / doc["job_id"] / "result.parquet"
    assert hashlib.sha256(result.read_bytes()).hexdigest() == doc["sha256"]
    check = duckdb.connect()
    assert check.execute(f"SELECT COUNT(*) FROM read_parquet('{result}')").fetchone()[0] == 2500
    total = check.execute(f"SELECT SUM(n) FROM read_parquet('{result}')").fetchone()[0]
    assert total == BIG_ROWS
    # The preview is for display: the first 50 rows, in order.
    assert len(doc["preview"]) == 50
    assert [r["g"] for r in doc["preview"]] == list(range(50))
    assert doc["peak_rss_bytes"] > 0
    assert doc["elapsed_ms"] >= 0


def test_pages_cover_every_row_once(jobs_on: Path, lake: Path) -> None:
    from dms_executor import query_jobs

    doc = _wait(_submit(lake, "SELECT k FROM big WHERE k < 2500 ORDER BY k")["job_id"])
    assert doc["status"] == "done", doc
    seen: list[int] = []
    offset = 0
    while True:
        page = query_jobs.rows(
            doc["job_id"], actor=ACTOR, space_id=SPACE, offset=offset, limit=1000
        )
        assert page is not None
        assert page["row_count"] == 2500
        if not page["rows"]:
            break
        seen.extend(r["k"] for r in page["rows"])
        offset += len(page["rows"])
    assert seen == list(range(2500))


def test_small_memory_cap_spills_to_the_job_directory(jobs_on: Path, lake: Path) -> None:
    """A 3M-row sort under a 64MB cap spills, finishes, and reports the bytes."""
    doc = _wait(_submit(lake, "SELECT s, k FROM big ORDER BY s")["job_id"])
    assert doc["status"] == "done", doc
    assert doc["row_count"] == BIG_ROWS
    assert doc["spill_peak_bytes"] > 0
    # The spill directory is removed when the job ends; the result stays.
    assert not (jobs_on / doc["job_id"] / "spill").exists()
    assert (jobs_on / doc["job_id"] / "result.parquet").is_file()


def test_cancel_stops_a_running_job(jobs_on: Path, lake: Path) -> None:
    from dms_executor import lake_registry, query_jobs

    doc = _submit(lake, ENDLESS)
    _wait_stage(doc["job_id"], "running")
    # While it runs, the job holds one serving lease, so ingest waits for it.
    assert lake_registry.lease_refs(lake) >= 1
    t0 = time.monotonic()
    query_jobs.cancel(doc["job_id"], actor=ACTOR, space_id=SPACE)
    doc = _wait(doc["job_id"], timeout=30)
    assert doc["status"] == "cancelled", doc
    assert time.monotonic() - t0 < 10
    assert "row_count" not in doc
    assert not (jobs_on / doc["job_id"] / "result.parquet").exists()
    assert lake_registry.lease_refs(lake) == 0


def test_timeout_ends_the_job_named(jobs_on: Path, lake: Path) -> None:
    doc = _wait(_submit(lake, ENDLESS, timeout_s=1.0)["job_id"], timeout=30)
    assert doc["status"] == "timeout", doc
    assert _events(doc["job_id"])[-1]["stage"] == "timeout"


def test_queued_job_cancelled_never_runs(
    jobs_on: Path, lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import query_jobs

    monkeypatch.setenv("DMS_QUERY_JOBS_MAX_ACTIVE", "1")
    first = _submit(lake, ENDLESS)
    _wait_stage(first["job_id"], "running")
    second = _submit(lake, "SELECT COUNT(*) FROM big")
    time.sleep(0.5)
    assert query_jobs.read(second["job_id"], actor=ACTOR, space_id=SPACE)["status"] == "queued"
    query_jobs.cancel(second["job_id"], actor=ACTOR, space_id=SPACE)
    doc = _wait(second["job_id"], timeout=10)
    assert doc["status"] == "cancelled"
    assert [e["stage"] for e in _events(second["job_id"])] == ["queued", "cancelled"]
    query_jobs.cancel(first["job_id"], actor=ACTOR, space_id=SPACE)
    assert _wait(first["job_id"], timeout=30)["status"] == "cancelled"


@pytest.mark.parametrize(
    ("sql", "grants"),
    [
        ("SELECT * FROM secret_table", {"big"}),
        ("DROP TABLE big", {"big"}),
        ("SELECT * FROM read_csv('/etc/passwd')", {"big"}),
        ("SELECT k FROM big; SELECT 1", {"big"}),
        ("SELECT k FROM big", set()),
    ],
)
def test_gate_refuses_before_anything_is_queued(
    jobs_on: Path, lake: Path, sql: str, grants: set[str]
) -> None:
    from dms_executor import query_jobs

    with pytest.raises(query_jobs.JobRefused):
        query_jobs.submit(sql=sql, space_id=SPACE, actor=ACTOR, warehouse=lake, grants=grants)
    assert not jobs_on.exists() or not any(jobs_on.iterdir())


def test_another_actor_or_space_does_not_see_the_job(jobs_on: Path, lake: Path) -> None:
    from dms_executor import query_jobs

    doc = _wait(_submit(lake, "SELECT COUNT(*) AS n FROM big")["job_id"])
    assert doc["status"] == "done"
    assert query_jobs.read(doc["job_id"], actor="user-b", space_id=SPACE) is None
    assert query_jobs.read(doc["job_id"], actor=ACTOR, space_id="sp_other") is None
    assert query_jobs.cancel(doc["job_id"], actor="user-b", space_id=SPACE) is None
    assert query_jobs.rows(doc["job_id"], actor="user-b", space_id=SPACE) is None


def test_preview_and_pages_are_masked(jobs_on: Path, tmp_path: Path) -> None:
    from dms_executor import query_jobs

    db = tmp_path / "pii.duckdb"
    con = duckdb.connect(str(db))
    con.execute(
        "CREATE TABLE people AS SELECT 'person' || range || '@example.com' AS email, range AS n "
        "FROM range(10)"
    )
    con.close()
    doc = query_jobs.submit(
        sql="SELECT email, n FROM people ORDER BY n",
        space_id=SPACE,
        actor=ACTOR,
        warehouse=db,
        grants={"people"},
    )
    doc = _wait(doc["job_id"])
    assert doc["status"] == "done", doc
    assert doc["row_count"] == 10
    blob = json.dumps(doc["preview"])
    page = query_jobs.rows(doc["job_id"], actor=ACTOR, space_id=SPACE)
    assert page is not None
    assert "@example.com" not in blob
    assert "@example.com" not in json.dumps(page["rows"])
    assert [r["n"] for r in page["rows"]] == list(range(10))


# --- API -------------------------------------------------------------------


@pytest.fixture
def api(jobs_on: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    from cortex_client.gate import ComplianceDecision
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from dms_executor.demo_warehouse import connect_file, ensure_demo_warehouse
    from fastapi.testclient import TestClient

    # ``transactions`` is granted to the Finance Space. Seed the demo file,
    # then replace the table with one large enough to show progress.
    db = tmp_path / "api.duckdb"
    ensure_demo_warehouse(db)
    con = connect_file(db, write=True)
    con.execute("DROP TABLE IF EXISTS transactions")
    con.execute(
        "CREATE TABLE transactions AS SELECT range AS id, range % 97 AS region, "
        "(range % 1000)::DOUBLE AS revenue FROM range(2000000)"
    )
    con.close()
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(db))
    get_settings.cache_clear()
    calls: list[str] = []

    def allow(*, action: str, actor: str | None = None, **_kw: object) -> ComplianceDecision:
        del actor
        calls.append(action)
        return ComplianceDecision(allowed=True, reason="test_allow", action=action, event_id="evt")

    monkeypatch.setattr("dms_api.routes.query_jobs.compliance_gate", allow)
    client = TestClient(create_app())
    client.gate_calls = calls  # type: ignore[attr-defined]
    yield client
    get_settings.cache_clear()


def _sse(client: Any, url: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with client.stream("GET", url) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        for line in resp.iter_lines():
            if line.startswith("data: "):
                out.append(json.loads(line[len("data: ") :]))
    return out


def test_api_submit_streams_progress_and_pages_the_result(api: Any) -> None:
    sql = (
        "SELECT t.region, COUNT(*) AS n, SUM(t.revenue) AS revenue "
        "FROM transactions t JOIN transactions u ON t.id = u.id "
        "GROUP BY t.region ORDER BY t.region"
    )
    created = api.post("/v1/query-jobs", json={"space_id": "sp_finance", "sql": sql})
    assert created.status_code == 202, created.text
    job_id = created.json()["job_id"]
    assert "query_job.submit" in api.gate_calls
    events = _sse(api, f"/v1/query-jobs/{job_id}/events?space_id=sp_finance")
    stages = [e["stage"] for e in events]
    assert stages[0] == "queued" and stages[-1] == "done", stages
    assert "estimate" in stages and "running" in stages
    assert [e["seq"] for e in events] == list(range(len(events)))
    doc = api.get(f"/v1/query-jobs/{job_id}?space_id=sp_finance").json()
    assert doc["status"] == "done"
    assert doc["row_count"] == 97
    page = api.get(f"/v1/query-jobs/{job_id}/rows?space_id=sp_finance&limit=1000").json()
    assert page["row_count"] == 97
    assert [r["region"] for r in page["rows"]] == list(range(97))
    assert sum(r["n"] for r in page["rows"]) == 2_000_000
    # The preview is the first 50 of those rows, nothing more.
    assert doc["preview"] == page["rows"][:50]
    assert api.get(f"/v1/query-jobs/{job_id}?space_id=sp_other").status_code == 404


def test_api_cancel_and_refusals(api: Any) -> None:
    endless = "SELECT COUNT(*) FROM transactions a, transactions b WHERE a.id + b.id = -1"
    created = api.post("/v1/query-jobs", json={"space_id": "sp_finance", "sql": endless})
    assert created.status_code == 202, created.text
    job_id = created.json()["job_id"]
    _wait_stage_api(api, job_id, "running")
    resp = api.post(f"/v1/query-jobs/{job_id}/cancel?space_id=sp_finance")
    assert resp.status_code == 200
    assert "query_job.cancel" in api.gate_calls
    events = _sse(api, f"/v1/query-jobs/{job_id}/events?space_id=sp_finance")
    assert events[-1]["stage"] == "cancelled"
    # Ungranted relation and a write are refused with a code; nothing queued.
    for sql in ("SELECT * FROM no_such_or_ungranted", "DELETE FROM transactions"):
        bad = api.post("/v1/query-jobs", json={"space_id": "sp_finance", "sql": sql})
        assert bad.status_code == 400, bad.text
    assert api.post("/v1/query-jobs/nope/cancel?space_id=sp_finance").status_code == 404


def _wait_stage_api(api: Any, job_id: str, stage: str, timeout: float = 30.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        doc = api.get(f"/v1/query-jobs/{job_id}?space_id=sp_finance").json()
        if doc["status"] == stage:
            return
        time.sleep(0.05)
    raise AssertionError(f"job never reached {stage}")


# --- summary tables ----------------------------------------------------------


def test_summary_rollup_is_rebuilt_when_its_source_lands(jobs_on: Path, tmp_path: Path) -> None:
    from dms_executor.bronze import ingest_csv_bytes
    from dms_executor.demo_warehouse import connect_serving
    from dms_executor.summary_tables import declare, summaries

    db = tmp_path / "sum.duckdb"
    first = b"region,amount\nnorth,10\nsouth,5\nnorth,7\n"
    receipt = ingest_csv_bytes(filename="sales.csv", data=first, path=db, table_name="sales")
    assert receipt.ingested == 3
    row = declare(
        name="sales_by_region",
        sql="SELECT region, SUM(amount) AS total FROM bronze.sales GROUP BY region",
        declared_by="steward@example",
        path=db,
    )
    assert row["status"] == "fresh" and row["row_count"] == 2
    assert row["sources"] == ["bronze.sales"]

    second = b"region,amount\nnorth,1\neast,4\n"
    receipt = ingest_csv_bytes(filename="sales.csv", data=second, path=db, table_name="sales")
    assert receipt.ingested == 2
    con = connect_serving(db)
    try:
        got = dict(con.execute("SELECT region, total FROM dms_summary.sales_by_region").fetchall())
        stats = con.execute(
            "SELECT row_count, ingest_id FROM dms_summary.table_stats "
            "WHERE table_schema = 'bronze' AND table_name = 'sales'"
        ).fetchall()
    finally:
        con.close()
    assert {k: float(v) for k, v in got.items()} == {"north": 1.0, "east": 4.0}
    assert stats == [(2, receipt.ingest_id)]
    (only,) = summaries(db)
    assert only["status"] == "fresh" and only["row_count"] == 2
    assert only["ingest_id"] == receipt.ingest_id


def test_failed_rebuild_keeps_the_old_table_and_says_stale(jobs_on: Path, tmp_path: Path) -> None:
    from dms_executor.bronze import ingest_csv_bytes
    from dms_executor.demo_warehouse import connect_serving
    from dms_executor.summary_tables import declare, summaries

    db = tmp_path / "stale.duckdb"
    ingest_csv_bytes(filename="s.csv", data=b"region,amount\nn,2\n", path=db, table_name="s")
    declare(
        name="by_region",
        sql="SELECT region, SUM(amount) AS total FROM bronze.s GROUP BY region",
        declared_by="steward@example",
        path=db,
    )
    # The new file drops the column the rollup reads.
    receipt = ingest_csv_bytes(filename="s.csv", data=b"area,qty\nx,1\n", path=db, table_name="s")
    assert receipt.ingested == 1
    (only,) = summaries(db)
    assert only["status"] == "stale"
    assert only["error"]
    con = connect_serving(db)
    try:
        kept = con.execute("SELECT region, total FROM dms_summary.by_region").fetchall()
    finally:
        con.close()
    assert [(r, float(t)) for r, t in kept] == [("n", 2.0)]


@pytest.mark.parametrize(
    ("name", "sql"),
    [
        ("ok_name", "SELECT * FROM read_csv('/etc/passwd')"),
        ("ok_name", "DELETE FROM bronze.s"),
        ("ok_name", "SELECT 1 AS one"),
        ("Bad-Name", "SELECT region FROM bronze.s"),
        ("table_stats", "SELECT region FROM bronze.s"),
    ],
)
def test_declare_refuses(jobs_on: Path, tmp_path: Path, name: str, sql: str) -> None:
    from dms_executor.bronze import ingest_csv_bytes
    from dms_executor.summary_tables import SummaryRefused, declare

    db = tmp_path / "refuse.duckdb"
    ingest_csv_bytes(filename="s.csv", data=b"region,amount\nn,2\n", path=db, table_name="s")
    with pytest.raises(SummaryRefused):
        declare(name=name, sql=sql, declared_by="steward@example", path=db)


def test_flag_off_ingest_writes_no_summary_schema(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.bronze import ingest_csv_bytes
    from dms_executor.demo_warehouse import connect_serving
    from dms_executor.summary_tables import declare, refresh_on_ingest

    monkeypatch.delenv("DMS_QUERY_JOBS", raising=False)

    class Untouchable:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"flag off touched the connection: {name}")

    assert refresh_on_ingest(Untouchable(), ["bronze.x"]) == []
    db = tmp_path / "off.duckdb"
    receipt = ingest_csv_bytes(filename="s.csv", data=b"a,b\n1,2\n", path=db, table_name="s")
    assert receipt.ingested == 1
    con = connect_serving(db)
    try:
        schemas = {r[0] for r in con.execute("SELECT schema_name FROM duckdb_schemas()").fetchall()}
    finally:
        con.close()
    assert "dms_summary" not in schemas
    with pytest.raises(PermissionError):
        declare(name="x", sql="SELECT a FROM bronze.s", declared_by="s", path=db)

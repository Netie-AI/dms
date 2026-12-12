"""DMS-GRAPH-01: verified facts compose in Python, never by the model.

Flag ``DMS_FACT_GRAPH`` is off unless it is the digit 1. Eval mode skips
the graph. Arithmetic is exact. Full operand rows sit in the payload.
"""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.envelope import assert_envelope_valid
from dms_executor.fact_graph import (
    FLAG,
    LABEL,
    ComposePlan,
    compose,
    enabled,
    ensure_store,
    eval_isolated,
    insert_node,
    lookup_by_embedding,
    lookup_by_metric,
    maybe_composed_ask,
    remember_verified,
    usable,
)
from dms_executor.verified_queries import PROVENANCE_LEARNED, save_learned_sql

SPACE = "spc_graph_01"
GRANT = {"sales"}


@pytest.fixture(autouse=True)
def _graph_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.delenv("DMS_EVAL_MODE", raising=False)


def _lake(tmp_path: Path) -> Path:
    path = tmp_path / "graph.duckdb"
    con = duckdb.connect(str(path))
    try:
        con.execute("CREATE TABLE sales (year INTEGER, region VARCHAR, amount DOUBLE, cost DOUBLE)")
        con.execute(
            """
            INSERT INTO sales VALUES
              (2023, 'East', 40, 10),
              (2023, 'West', 60, 10),
              (2024, 'East', 70, 20),
              (2024, 'West', 50, 20),
              (2024, 'KL', 30, 10)
            """
        )
    finally:
        con.close()
    return path


def _node(
    path: Path,
    *,
    metric: str,
    sql: str,
    time_scope: str = "",
    filters: dict[str, str] | None = None,
    grain: list[str] | None = None,
    node_id: str | None = None,
    grant_scope: list[str] | None = None,
) -> dict[str, Any]:
    stored = insert_node(
        space_id=SPACE,
        metric=metric,
        grain=grain or [],
        filters=filters or {},
        time_scope=time_scope,
        sql=sql,
        provenance="reconciled",
        grant_scope=grant_scope or ["sales"],
        warehouse=path,
        node_id=node_id,
    )
    assert stored is not None
    return stored


def _seed_nodes(path: Path) -> dict[str, dict[str, Any]]:
    rev_24 = _node(
        path,
        metric="revenue",
        time_scope="2024",
        sql="SELECT SUM(amount) AS revenue FROM sales WHERE year = 2024",
        node_id="fn_rev_2024",
    )
    rev_23 = _node(
        path,
        metric="revenue",
        time_scope="2023",
        sql="SELECT SUM(amount) AS revenue FROM sales WHERE year = 2023",
        node_id="fn_rev_2023",
    )
    cost_24 = _node(
        path,
        metric="cost",
        time_scope="2024",
        sql="SELECT SUM(cost) AS cost FROM sales WHERE year = 2024",
        node_id="fn_cost_2024",
    )
    east = _node(
        path,
        metric="revenue",
        time_scope="2024",
        filters={"region": "East"},
        sql="SELECT SUM(amount) AS revenue FROM sales WHERE year = 2024 AND region = 'East'",
        node_id="fn_rev_east",
    )
    west = _node(
        path,
        metric="revenue",
        time_scope="2024",
        filters={"region": "West"},
        sql="SELECT SUM(amount) AS revenue FROM sales WHERE year = 2024 AND region = 'West'",
        node_id="fn_rev_west",
    )
    kl = _node(
        path,
        metric="revenue",
        time_scope="2024",
        filters={"region": "KL"},
        sql="SELECT SUM(amount) AS revenue FROM sales WHERE year = 2024 AND region = 'KL'",
        node_id="fn_rev_kl",
    )
    return {
        "rev_24": rev_24,
        "rev_23": rev_23,
        "cost_24": cost_24,
        "east": east,
        "west": west,
        "kl": kl,
    }


def _figure(env: dict[str, Any]) -> int | float:
    rows = env["rows"]
    assert rows
    if "value" in rows[0]:
        return rows[0]["value"]
    if "revenue" in rows[0]:
        return rows[0]["revenue"]
    nums = [v for v in rows[0].values() if isinstance(v, (int, float)) and not isinstance(v, bool)]
    assert nums
    return nums[0]


def test_flag_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    assert enabled() is False
    assert usable() is False


def test_ratio_difference_growth_and_slice(tmp_path: Path) -> None:
    path = _lake(tmp_path)
    nodes = _seed_nodes(path)

    ratio = compose(
        plan=ComposePlan(
            op="ratio",
            node_ids=(nodes["rev_24"]["node_id"], nodes["cost_24"]["node_id"]),
        ),
        space_id=SPACE,
        warehouse=path,
        grantable=GRANT,
        dialect=SERVING_DIALECT,
        question="revenue over cost 2024",
    )
    assert ratio is not None
    assert_envelope_valid(ratio)
    assert ratio["label"] == LABEL
    assert ratio["verified_composed"] is True
    assert ratio["composition"]["op"] == "ratio"
    # 150 / 50. Never rounded up.
    assert _figure(ratio) == 3
    assert ratio["composition"]["operands"][0]["rows"] == [{"revenue": 150.0}]
    assert ratio["composition"]["operands"][1]["rows"] == [{"cost": 50.0}]

    diff = compose(
        plan=ComposePlan(
            op="difference",
            node_ids=(nodes["east"]["node_id"], nodes["west"]["node_id"]),
        ),
        space_id=SPACE,
        warehouse=path,
        grantable=GRANT,
        dialect=SERVING_DIALECT,
        question="revenue East minus West 2024",
    )
    assert diff is not None
    assert_envelope_valid(diff)
    assert _figure(diff) == 20
    assert diff["composition"]["op"] == "difference"

    growth = compose(
        plan=ComposePlan(
            op="growth_pct",
            node_ids=(nodes["rev_24"]["node_id"], nodes["rev_23"]["node_id"]),
        ),
        space_id=SPACE,
        warehouse=path,
        grantable=GRANT,
        dialect=SERVING_DIALECT,
        question="revenue 2024 versus 2023",
    )
    assert growth is not None
    assert_envelope_valid(growth)
    # (150 - 100) / 100 * 100
    assert _figure(growth) == 50
    assert growth["composition"]["op"] == "growth_pct"

    sliced = compose(
        plan=ComposePlan(
            op="slice",
            node_ids=(nodes["rev_24"]["node_id"],),
            slice_filters=(("region", "KL"),),
        ),
        space_id=SPACE,
        warehouse=path,
        grantable=GRANT,
        dialect=SERVING_DIALECT,
        question="revenue KL 2024",
    )
    assert sliced is not None
    assert_envelope_valid(sliced)
    assert _figure(sliced) == 30
    assert sliced["composition"]["op"] == "slice"
    assert "KL" in (sliced.get("sql_used") or "")


def test_sum_and_average(tmp_path: Path) -> None:
    path = _lake(tmp_path)
    nodes = _seed_nodes(path)
    summed = compose(
        plan=ComposePlan(
            op="sum",
            node_ids=(nodes["east"]["node_id"], nodes["west"]["node_id"]),
        ),
        space_id=SPACE,
        warehouse=path,
        grantable=GRANT,
        dialect=SERVING_DIALECT,
        question="revenue East plus West 2024",
    )
    assert summed is not None
    assert _figure(summed) == 120
    avg = compose(
        plan=ComposePlan(
            op="average",
            node_ids=(nodes["east"]["node_id"], nodes["west"]["node_id"]),
        ),
        space_id=SPACE,
        warehouse=path,
        grantable=GRANT,
        dialect=SERVING_DIALECT,
        question="average East West revenue 2024",
    )
    assert avg is not None
    assert _figure(avg) == 60


def test_planner_infers_ratio_difference_growth_slice(tmp_path: Path) -> None:
    path = _lake(tmp_path)
    _seed_nodes(path)
    ratio = maybe_composed_ask(
        "revenue and cost 2024",
        space_id=SPACE,
        warehouse=path,
        grantable=GRANT,
        dialect=SERVING_DIALECT,
    )
    assert ratio is not None
    assert ratio["composition"]["op"] == "ratio"
    assert _figure(ratio) == 3

    diff = maybe_composed_ask(
        "revenue East West 2024",
        space_id=SPACE,
        warehouse=path,
        grantable=GRANT,
        dialect=SERVING_DIALECT,
    )
    assert diff is not None
    assert diff["composition"]["op"] == "difference"
    assert _figure(diff) == 20

    growth = maybe_composed_ask(
        "revenue 2024 2023",
        space_id=SPACE,
        warehouse=path,
        grantable=GRANT,
        dialect=SERVING_DIALECT,
    )
    assert growth is not None
    assert growth["composition"]["op"] == "growth_pct"
    assert _figure(growth) == 50

    sliced = maybe_composed_ask(
        "revenue KL 2024",
        space_id=SPACE,
        warehouse=path,
        grantable=GRANT,
        dialect=SERVING_DIALECT,
    )
    assert sliced is not None
    assert sliced["composition"]["op"] == "slice"
    assert _figure(sliced) == 30


def test_missing_node_falls_back_to_ai_path(tmp_path: Path) -> None:
    path = _lake(tmp_path)
    _seed_nodes(path)
    env = maybe_composed_ask(
        "revenue versus unknown_metric 2024",
        space_id=SPACE,
        warehouse=path,
        grantable=GRANT,
        dialect=SERVING_DIALECT,
        plan=ComposePlan(op="ratio", node_ids=("fn_rev_2024", "fn_missing")),
    )
    assert env is None
    ai_called = []

    def ai_path() -> str:
        ai_called.append("ai")
        return "ai"

    result = env if env is not None else ai_path()
    assert result == "ai"
    assert ai_called == ["ai"]


def test_grant_isolation(tmp_path: Path) -> None:
    path = _lake(tmp_path)
    nodes = _seed_nodes(path)
    other = _node(
        path,
        metric="suppliers",
        sql="SELECT COUNT(*) AS suppliers FROM sales",
        node_id="fn_suppliers",
        grant_scope=["suppliers"],
    )
    env = compose(
        plan=ComposePlan(
            op="ratio",
            node_ids=(nodes["rev_24"]["node_id"], other["node_id"]),
        ),
        space_id=SPACE,
        warehouse=path,
        grantable=GRANT,
        dialect=SERVING_DIALECT,
        question="revenue over suppliers",
    )
    assert env is None
    assert (
        lookup_by_metric(
            space_id=SPACE,
            metric="suppliers",
            warehouse=path,
            grantable=GRANT,
        )
        == []
    )
    assert lookup_by_metric(
        space_id=SPACE,
        metric="revenue",
        warehouse=path,
        grantable=GRANT,
        time_scope="2024",
        filters={},
    )


def test_eval_mode_skips_graph(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _lake(tmp_path)
    monkeypatch.setenv("DMS_EVAL_MODE", "1")
    assert eval_isolated() is True
    assert usable() is False
    assert (
        insert_node(
            space_id=SPACE,
            metric="revenue",
            grain=[],
            filters={},
            time_scope="2024",
            sql="SELECT SUM(amount) AS revenue FROM sales WHERE year = 2024",
            provenance="reconciled",
            grant_scope=["sales"],
            warehouse=path,
        )
        is None
    )
    assert (
        maybe_composed_ask(
            "revenue 2024",
            space_id=SPACE,
            warehouse=path,
            grantable=GRANT,
        )
        is None
    )
    con = duckdb.connect(str(path))
    try:
        names = {
            str(row[0]).lower()
            for row in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
    finally:
        con.close()
    assert "_fact_nodes" not in names


def test_eval_mode_does_not_read_existing_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _lake(tmp_path)
    _seed_nodes(path)
    monkeypatch.setenv("DMS_EVAL_MODE", "1")
    assert lookup_by_metric(space_id=SPACE, metric="revenue", warehouse=path, grantable=GRANT) == []
    assert (
        maybe_composed_ask(
            "revenue and cost 2024",
            space_id=SPACE,
            warehouse=path,
            grantable=GRANT,
            dialect=SERVING_DIALECT,
        )
        is None
    )


def test_learned_yes_becomes_a_node(tmp_path: Path) -> None:
    path = _lake(tmp_path)
    saved = save_learned_sql(
        question="How much revenue in 2024?",
        sql="SELECT SUM(amount) AS revenue FROM sales WHERE year = 2024",
        space_id=SPACE,
        actor="ada",
        intent="answer:sum_revenue_2024",
        warehouse=path,
    )
    assert saved is not None
    assert saved["provenance"] == PROVENANCE_LEARNED
    found = lookup_by_metric(
        space_id=SPACE,
        metric="revenue",
        warehouse=path,
        time_scope="2024",
        grantable=GRANT,
    )
    assert len(found) == 1
    assert found[0]["provenance"] == "learned_yes"


def test_flag_off_does_not_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    path = _lake(tmp_path)
    assert (
        remember_verified(
            space_id=SPACE,
            sql="SELECT SUM(amount) AS revenue FROM sales WHERE year = 2024",
            provenance="reconciled",
            warehouse=path,
        )
        is None
    )


def test_lookup_scale_p95(tmp_path: Path) -> None:
    path = tmp_path / "scale.duckdb"
    con = duckdb.connect(str(path))
    try:
        con.execute("CREATE TABLE sales (id INTEGER)")
    finally:
        con.close()
    ensure_store(path)
    n = 100_000
    con = duckdb.connect(str(path))
    try:
        con.execute(
            f"""
            INSERT INTO main._fact_nodes
            SELECT
              'n_' || i,
              '{SPACE}',
              NULL,
              'm_' || i,
              '[]',
              '{{"k":"' || i || '"}}',
              '',
              'SELECT ' || i,
              'reconciled',
              '["sales"]',
              '[]',
              CAST(i % 1024 AS INTEGER),
              'sig_' || i,
              CURRENT_TIMESTAMP
            FROM range({n}) t(i)
            """
        )
        con.execute(
            f"""
            INSERT INTO main._fact_node_dims
            SELECT 'n_' || i, 'k', CAST(i AS VARCHAR)
            FROM range({n}) t(i)
            """
        )
    finally:
        con.close()
    samples = [0, 1, 17, 99, 256, 1024, 4096, 99999, 50000, 75000]
    samples += list(range(100, 300))
    times: list[float] = []
    for i in samples:
        t0 = time.perf_counter()
        found = lookup_by_metric(
            space_id=SPACE,
            metric=f"m_{i}",
            warehouse=path,
            grantable=GRANT,
        )
        times.append((time.perf_counter() - t0) * 1000.0)
        assert len(found) == 1
        assert found[0]["node_id"] == f"n_{i}"
    times.sort()
    p95 = times[min(len(times) - 1, math.ceil(0.95 * len(times)) - 1)]
    print(f"FACT_GRAPH_P95_MS={p95:.4f} n={n} lookups={len(times)}")
    # Indexed metric lookup at 100k nodes. Generous bound so CI CPUs do not flake.
    assert p95 < 500.0, f"p95 lookup {p95:.4f} ms over {n} nodes"
    t0 = time.perf_counter()
    lookup_by_embedding(
        space_id=SPACE,
        text="m_4096",
        warehouse=path,
        grantable=GRANT,
        limit=5,
    )
    embed_ms = (time.perf_counter() - t0) * 1000.0
    print(f"FACT_GRAPH_EMBED_LOOKUP_MS={embed_ms:.4f}")

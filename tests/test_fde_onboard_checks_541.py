"""dms#541: the checks a proposed onboarding question and value mapping pass.

``question_reason`` runs the statement, so kept cases assert the returned rows.
No model is called by any check. Files are local, no network.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from dms_core.control_plane import onto_data
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor import fde_onboard_checks as checks
from dms_executor.semantic_import import store

SPACE = "7b1f4a50-0000-4000-8000-000000000001"
OTHER = "7b1f4a50-0000-4000-8000-000000000002"
GRANTS = {"bronze.orders", "bronze.customers", "bronze.shops", "bronze.big"}


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    reset_ontology_data_store()
    store.reset_state()
    yield
    reset_ontology_data_store()
    store.reset_state()


@pytest.fixture(scope="module")
def lake(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("fde_checks") / "lake.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA bronze")
    con.execute(
        "CREATE TABLE bronze.orders AS SELECT i AS order_id, 1 + i % 3 AS customer_id,"
        " CAST(i AS DECIMAL(12,2)) AS amount,"
        " DATE '2026-01-01' + CAST(i AS INTEGER) AS order_date,"
        " i % 2 = 0 AS paid, false AS voided, 1 + i % 2 AS status,"
        " CAST(NULL AS INTEGER) AS nothing FROM range(60) t(i)"
    )
    con.execute(
        "CREATE TABLE bronze.customers AS SELECT * FROM (VALUES"
        " (1, 'Ada Lovelace', 'North', 'ada@example.com', 'gold'),"
        " (2, 'Bob Stone', 'South', 'bob@example.com', 'gold'),"
        " (3, 'Cy Young', 'South', 'cy@example.com', 'iron')"
        ") t(customer_id, customer_name, region, email, tier)"
    )
    con.execute(
        "CREATE TABLE bronze.shops AS SELECT * FROM (VALUES"
        " ('Kuala Lumpur','SKU-BETA','A','In Transit','Ada Lovelace','Kuala Lumpur','North East'),"
        " ('Kuala Lumpur','SKU-BETA','A-','in_transit','AL','KL','NE'),"
        " ('Kuala Lumpur','SKU-GAMMA','A','In Transit','Bob Stone','KL','NE'),"
        " ('KL','BETA','A','In Transit','BS','KL','NE'),"
        " ('KL','BETA','A','In Transit','BS','KL','NE'),"
        " ('Penang','BETA','A','In Transit','BS','KL','NE'),"
        " ('Penang','SKU-BETA','A','In Transit','BS','KL','NE'),"
        " ('Penang','SKU-BETA','A','In Transit','BS','KL','NE')"
        ") t(region, sku, grade, shipment, customer_name, _src, area)"
    )
    con.execute("CREATE TABLE bronze.big AS SELECT i AS id FROM range(2000000) t(i)")
    con.close()
    return path


def _ask(sql: str, lake: Path, grantable: set[str] = GRANTS) -> tuple[str | None, str, list[Any]]:
    return checks.question_reason(sql, space_id=SPACE, warehouse=lake, grantable=grantable)


def _mark(column: str) -> None:
    ontology_data_store().store_proposal(
        {
            "status": "proposed",
            "served": False,
            "source": "test",
            "pii": [{"name": column}],
        },
        created_by="steward",
        space_id=SPACE,
    )
    store_ = ontology_data_store()
    for item_id in list(store_._items):  # type: ignore[attr-defined]
        store_.approve(item_id, actor="steward")  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE bronze.orders",
        "SELECT COUNT(*) AS n FROM bronze.orders; SELECT COUNT(*) AS n FROM bronze.orders",
        "SELECT FROM WHERE (",
        "",
    ],
)
def test_not_one_select(sql: str, lake: Path) -> None:
    why, _ran, rows = _ask(sql, lake)
    assert (why, rows) == ("not_one_select", [])


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) AS n FROM bronze.customers WHERE region = 'North'",
        "SELECT COUNT(*) AS n FROM bronze.orders WHERE status = 1",
        "SELECT COUNT(*) AS n FROM bronze.orders WHERE paid = true",
        "SELECT contains(region, $$N$$) AS x FROM bronze.customers",
        "SELECT E'x' AS x FROM bronze.customers",
        "SELECT COUNT(*) AS n FROM bronze.orders WHERE status IN (1, 2)",
        "SELECT status, COUNT(*) AS n FROM bronze.orders GROUP BY status HAVING COUNT(*) > 1",
        "WITH k AS (SELECT 1 AS v FROM bronze.orders) "
        "SELECT COUNT(*) AS n FROM bronze.orders, k WHERE status = k.v",
        "SELECT 42 AS x FROM bronze.orders",
        "SELECT order_date + INTERVAL 1 DAY AS d FROM bronze.orders",
        "SELECT SUM(CASE WHEN status > 1 THEN amount END) AS s FROM bronze.orders",
        "SELECT COUNT(*) FILTER (WHERE status = 1) AS n FROM bronze.orders",
        # A comparison in disguise: rows whose status is not 1.
        "SELECT COUNT(NULLIF(status, 1)) AS n FROM bronze.orders",
        # A constant carried to a filter by a column the statement names itself.
        "SELECT COUNT(*) AS n FROM (SELECT status, COALESCE(NULL, 1) AS v FROM bronze.orders) t "
        "WHERE status = v",
        "WITH t AS (SELECT status, 1 * 1 AS v FROM bronze.orders) "
        "SELECT COUNT(*) AS n FROM t WHERE status = v",
        "SELECT SUM(amount) AS s, 1 * 1 AS v FROM bronze.orders WHERE status = v",
        "SELECT SUM(amount) AS s, ROUND(1) AS v FROM bronze.orders WHERE status = v",
        "SELECT status, 1 * 1 AS v, v AS w, SUM(amount) AS s FROM bronze.orders "
        "GROUP BY status HAVING status = w",
        "SELECT status FROM bronze.orders INTERSECT SELECT 1 * 1 AS v FROM bronze.orders",
    ],
)
def test_literal_value(sql: str, lake: Path) -> None:
    why, _ran, rows = _ask(sql, lake)
    assert (why, rows) == ("literal_value", [])


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT region FROM bronze.customers LIMIT 2",
        "SELECT COUNT(*) AS n FROM (SELECT region FROM bronze.customers LIMIT 2) t",
    ],
)
def test_unordered_limit(sql: str, lake: Path) -> None:
    assert _ask(sql, lake)[0] == "unordered_limit"


@pytest.mark.parametrize(
    ("sql", "code"),
    [
        ("SELECT COUNT(*) AS n FROM bronze.payroll_zz", "sql_relation_not_granted"),
        (
            "SELECT COUNT(*) AS n FROM bronze.orders o "
            "JOIN bronze.customers c ON o.customer_id = c.customer_id",
            "unverified_join:no_ontology",
        ),
        (
            "SELECT region, COUNT(*) AS n FROM bronze.customers GROUP BY ROLLUP (region)",
            "repeated_input:unproven_single_read",
        ),
        # In Transit and in_transit are one value in two spellings.
        ("SELECT shipment, COUNT(*) AS n FROM bronze.shops GROUP BY shipment", "value_split"),
        ("SELECT SUM(CAST(region AS INTEGER)) AS s FROM bronze.customers", "no_parseable_value"),
        # INT64 overflow: it parses, binds and plans, and fails only when it runs.
        ("SELECT MAX(id * 9223372036854775807) AS m FROM bronze.big", "execution_error"),
        ("SELECT customer_id FROM bronze.customers WHERE customer_id < customer_id", "no_rows"),
        ("SELECT order_id FROM bronze.orders", "too_many_rows"),
        ("SELECT SUM(nothing) AS s FROM bronze.orders", "no_value"),
        ("SELECT SUM(random()) AS x FROM bronze.orders", "unstable_result"),
    ],
)
def test_drop_codes(sql: str, code: str, lake: Path) -> None:
    why, _ran, rows = _ask(sql, lake)
    assert (why, rows) == (code, [])


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT SUM(amount) AS total FROM bronze.orders", [{"total": 1770.0}]),
        (
            "SELECT COUNT(DISTINCT customer_name) AS n FROM bronze.customers",
            [{"n": 3}],
        ),
        (
            "SELECT month(order_date) AS m, COUNT(*) AS n FROM bronze.orders "
            "GROUP BY month(order_date) ORDER BY m",
            [{"m": 1, "n": 31}, {"m": 2, "n": 28}, {"m": 3, "n": 1}],
        ),
        (
            "SELECT DATE_TRUNC('month', order_date) AS m, COUNT(*) AS n FROM bronze.orders "
            "GROUP BY 1 ORDER BY 1",
            [
                {"m": "2026-01-01T00:00:00", "n": 31},
                {"m": "2026-02-01T00:00:00", "n": 28},
                {"m": "2026-03-01T00:00:00", "n": 1},
            ],
        ),
        (
            "SELECT region, COUNT(*) AS n FROM bronze.customers GROUP BY region "
            "ORDER BY n DESC LIMIT 1",
            [{"region": "South", "n": 2}],
        ),
        (
            "SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE paid) / COUNT(*), 1) AS pct "
            "FROM bronze.orders",
            [{"pct": 50.0}],
        ),
        (
            "SELECT COUNT(*) AS n FROM bronze.orders "
            "WHERE amount > (SELECT AVG(amount) FROM bronze.orders)",
            [{"n": 30}],
        ),
        (
            "SELECT SUM(amount) / NULLIF(COUNT(*), 0) AS mean FROM bronze.orders",
            [{"mean": 29.5}],
        ),
        (
            "SELECT status, ROUND(1.0 * SUM(amount) / COUNT(*), 1) AS mean FROM bronze.orders "
            "GROUP BY status ORDER BY mean DESC LIMIT 1",
            [{"status": 2, "mean": 30.0}],
        ),
        (
            "WITH t AS (SELECT status, ROUND(AVG(amount), 2) AS mean, COUNT(1) AS n "
            "FROM bronze.orders GROUP BY 1) SELECT MAX(mean) AS top, SUM(n) AS n FROM t",
            [{"top": 30.0, "n": 60}],
        ),
    ],
)
def test_kept_statements_return_their_rows(
    sql: str, expected: list[dict[str, Any]], lake: Path
) -> None:
    why, ran, rows = _ask(sql, lake)
    assert why is None, (why, ran)
    assert rows == expected
    assert ran.strip()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT MAX(customer_name) AS top FROM bronze.customers",
        "SELECT email, COUNT(*) AS n FROM bronze.customers GROUP BY email",
        "SELECT * FROM bronze.customers",
    ],
)
def test_personal_output(sql: str, lake: Path) -> None:
    why, _ran, rows = _ask(sql, lake)
    assert (why, rows) == ("personal_output", [])


def test_a_steward_mark_makes_a_harmless_column_personal(lake: Path) -> None:
    sql = "SELECT MAX(tier) AS top FROM bronze.customers"
    assert _ask(sql, lake)[2] == [{"top": "iron"}]
    _mark("bronze.customers.tier")
    assert _ask(sql, lake)[0] == "personal_output"
    assert _ask("SELECT COUNT(*) AS n FROM bronze.customers", lake)[2] == [{"n": 3}]


def test_unreadable_marks_make_every_column_personal(
    lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        raise RuntimeError("store down")

    monkeypatch.setattr(onto_data, "approved_items", down)
    assert _ask("SELECT MAX(region) AS r FROM bronze.customers", lake)[0] == "personal_output"
    assert _ask("SELECT COUNT(*) AS n FROM bronze.customers", lake)[2] == [{"n": 3}]


def test_two_granted_tables_with_one_bare_name(lake: Path) -> None:
    why = _ask(
        "SELECT COUNT(*) AS n FROM bronze.orders",
        lake,
        {"bronze.orders", "other.orders"},
    )[0]
    assert why == "personal_output"


def test_execution_timeout_is_a_code_and_the_lake_still_serves(
    lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = "SELECT COUNT(DISTINCT md5(CAST(id AS VARCHAR))) AS n FROM bronze.big"
    monkeypatch.setattr(checks, "CHECK_TIMEOUT_S", 0.05)
    why, _ran, rows = _ask(slow, lake)
    assert (why, rows) == ("execution_timeout", [])
    monkeypatch.setattr(checks, "CHECK_TIMEOUT_S", 10.0)
    assert _ask("SELECT COUNT(*) AS n FROM bronze.big", lake)[2] == [{"n": 2000000}]


def test_no_check_calls_a_model(lake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("model call")

    monkeypatch.setattr(httpx, "post", boom)
    monkeypatch.setattr(httpx.Client, "post", boom)
    monkeypatch.setenv("DMS_QUALIFIER_AI", "1")
    monkeypatch.setenv("OPENVAULT_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("OPENVAULT_API_KEY", "ov_test_fde_checks")
    assert _ask("SELECT SUM(amount) AS total FROM bronze.orders", lake)[2] == [{"total": 1770.0}]
    assert _ask("SELECT COUNT(*) AS n FROM bronze.orders WHERE paid", lake)[2] == [{"n": 30}]
    assert (
        _ask("SELECT shipment, COUNT(*) AS n FROM bronze.shops GROUP BY shipment", lake)[0]
        == "value_split"
    )


@pytest.mark.parametrize(
    ("why", "code"),
    [
        ("unverified_join:fan_trap", "unverified_join:fan_trap"),
        ("repeated_input:rollup", "repeated_input:rollup"),
        ("hostile_sql:copy", "hostile_sql:copy"),
        ("explain:BinderException", "explain:BinderException"),
        ("repeated_input:bronze.orders.secret_col", "repeated_input"),
        ("ungranted:payroll_zz", "ungranted"),
        ("value_split:region holds KL and kl ", "value_split"),
        ("value_not_found:No row holds Penang", "value_not_found"),
        ("Binder Error: Ada", "refused"),
        ("", "refused"),
    ],
)
def test_a_reason_is_cut_to_its_code(why: str, code: str) -> None:
    assert checks._code(why) == code


def test_rule_16_needs_an_approved_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import test_onto_propose_e2e_01 as e2e
    from dms_executor import Executor
    from fastapi.testclient import TestClient

    path = tmp_path / "space.duckdb"
    app, space_id = e2e._app(path, monkeypatch, [])
    grants = set(Executor(cortex=None, warehouse_path=path).grantable_tables(space_id=space_id))
    sql = e2e.JOIN_SQL

    def ask(statement: str) -> tuple[str | None, str, list[Any]]:
        return checks.question_reason(
            statement, space_id=space_id, warehouse=path, grantable=grants
        )

    with monkeypatch.context() as off:
        off.delenv("DMS_ONTO_FROM_DATA")
        assert ask(sql)[0] == "unverified_join:no_ontology"
    # The data ontology's sentence names both tables: only the code leaves.
    assert ask(sql)[0] == "unverified_join"

    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", lambda *_a: e2e.DRAFT)
    client = TestClient(app)
    proposal = client.post("/v1/ontology/data/propose", params={"space_id": space_id}).json()
    assert proposal["status"] == "proposed", proposal
    assert ask(sql)[0] == "unverified_join"  # pending links verify nothing
    ok = client.post(f"/v1/ontology/data/versions/{proposal['version_id']}/approve")
    assert ok.status_code == 200, ok.text

    why, ran, rows = ask(sql)
    assert why is None, (why, ran)
    assert rows == [{"region": "North", "revenue": 150}, {"region": "South", "revenue": 100}]

    parent_total = (
        "SELECT SUM(c.customer_id) AS s FROM bronze.customers c "
        "JOIN bronze.orders o ON o.customer_id = c.customer_id"
    )
    assert ask(parent_total)[0] == "unverified_join:fan_trap"


def _context(lake: Path) -> tuple[Any, dict[str, Any]]:
    from dms_executor.demo_warehouse import connect_serving
    from dms_executor.onto_propose import _context as build
    from dms_executor.onto_propose import _schema

    con = connect_serving(lake)
    return con, build(con, _schema(con, ["bronze.shops"]))


def _groups(lake: Path) -> list[dict[str, Any]]:
    con, context = _context(lake)
    try:
        return checks.value_groups(con, context, space_id=SPACE)
    finally:
        con.close()


def test_value_groups_send_initials_and_affix_groups_only(lake: Path) -> None:
    _mark("bronze.shops.area")
    assert _groups(lake) == [
        {
            "group_id": "g001",
            "table": "bronze.shops",
            "column": "region",
            "folds": ["initials"],
            "members": [
                {"mask": "V01", "shape": "U1L4S1U1L5", "rows": 3, "value": "Kuala Lumpur"},
                {"mask": "V02", "shape": "U2", "rows": 2, "value": "KL"},
            ],
        },
        {
            "group_id": "g002",
            "table": "bronze.shops",
            "column": "sku",
            "folds": ["affix"],
            "members": [
                {"mask": "V01", "shape": "U3P1U4", "rows": 4, "value": "SKU-BETA"},
                {"mask": "V02", "shape": "U4", "rows": 3, "value": "BETA"},
            ],
        },
    ]


def test_an_unmarked_column_is_grouped(lake: Path) -> None:
    assert [g["column"] for g in _groups(lake)] == ["region", "sku", "area"]


def test_unreadable_marks_send_no_group(lake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        raise RuntimeError("store down")

    monkeypatch.setattr(onto_data, "approved_items", down)
    assert _groups(lake) == []


def test_outgoing_holds_no_value(lake: Path) -> None:
    group = _groups(lake)[0]
    sent = checks.outgoing(group)
    wire = json.dumps(sent)
    for member in group["members"]:
        assert member["value"] not in wire
        assert "value" not in sent["members"][0]
    assert sent["members"][0] == {"mask": "V01", "shape": "U1L4S1U1L5", "rows": 3}
    assert {k: v for k, v in sent.items() if k != "members"} == {
        "group_id": "g001",
        "table": "bronze.shops",
        "column": "region",
        "folds": ["initials"],
    }
    assert group["members"][0]["value"] == "Kuala Lumpur"  # the raw group is untouched


def test_note_body(lake: Path) -> None:
    group = _groups(lake)[0]
    assert checks.note_body(group, "V01") == (
        None,
        'Column bronze.shops.region: "KL" are stored spellings of "Kuala Lumpur". '
        "A filter or a group for one covers all of them.",
    )
    assert checks.note_body(group, "V09") == ("unknown_target", "")
    spaced = {**group, "members": [{"mask": "V01", "value": "Kuala  Lumpur"}, group["members"][1]]}
    assert checks.note_body(spaced, "V01") == ("spacing_only_variant", "")


def _rows(path: Path, space_id: str = SPACE) -> dict[str, str]:
    return {r["asset_id"]: r["status"] for r in store.example_rows(path, space_id)}


def _write(path: Path, question: str, provenance: str) -> str:
    return store.write_examples(
        [{"question": question, "sql": "SELECT COUNT(*) AS n FROM bronze.orders"}],
        space_id=SPACE,
        warehouse=path,
        actor="steward",
        provenance=provenance,
    )[0]


def test_approve_examples_leaves_onboarding_rows_candidate(tmp_path: Path) -> None:
    path = tmp_path / "s.duckdb"
    imported = _write(path, "how many imported", "import:osi")
    onboarded = _write(path, "how many onboarded", "onboard:fde-onboard-01/v1")
    assert store.approve_examples(space_id=SPACE, actor="steward", warehouse=path) == 1
    assert _rows(path) == {imported: "approved", onboarded: "candidate"}


def test_set_example_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "s.duckdb"
    mine = _write(path, "how many orders", "onboard:fde-onboard-01/v1")
    imported = _write(path, "how many imported", "import:osi")
    monkeypatch.setenv("DMS_SEMANTIC_IMPORT", "1")

    def prompt() -> list[str]:
        return [
            row["asset_id"]
            for row in store.approved_for_prompt(
                "how many orders",
                space_id=SPACE,
                warehouse=path,
                grantable=GRANTS,
                dialect="duckdb",
            )
        ]

    def move(asset_id: str, status: str, space_id: str = SPACE) -> bool:
        return store.set_example_status(
            asset_id, space_id=space_id, status=status, actor="steward", warehouse=path
        )

    assert move(mine, "approved", OTHER) is False
    assert move(mine, "revoked", OTHER) is False
    assert move(imported, "approved") is False
    assert move(imported, "revoked") is False
    with pytest.raises(ValueError):
        move(mine, "candidate")
    assert _rows(path) == {mine: "candidate", imported: "candidate"}
    assert prompt() == []

    assert move(mine, "approved") is True
    assert prompt() == [mine]
    assert move(mine, "approved") is False
    assert move(mine, "revoked") is True
    assert prompt() == []
    assert move(mine, "approved") is False
    assert move(mine, "revoked") is False
    assert _rows(path)[mine] == "revoked"

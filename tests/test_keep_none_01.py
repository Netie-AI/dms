"""KEEP-NONE-01: "which suppliers are late, and which open orders does that hit?"

Four suppliers were late. One had no open order, so an inner join dropped it and the answer
said "three suppliers are running late". The prompt now asks for a LEFT JOIN with the order's
conditions in ON. This checks that such a statement is served whole: the late supplier with no
open order is in the rows and in the text.

A LEFT JOIN brings a wrong count of its own: ``COUNT(*)`` gives 1 to a supplier with no order.
"Boron: 1" and "5 open orders" (there are 4) are never served.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import reset_cache, run_plain, system_prompt
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

SUP, ORD, TOWN = "bronze.suppliers", "bronze.sales_orders", "bronze.towns"
SQL = (
    "SELECT s.supplier_name, o.order_id FROM bronze.suppliers s LEFT JOIN bronze.sales_orders o "
    "ON o.supplier_id = s.supplier_id AND o.status = 'Open' "
    "WHERE s.actual_days > 1.2 * s.contract_days ORDER BY 1, 2"
)


def _lake(tmp_path: Path) -> Path:
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA bronze")
    con.execute(
        f"CREATE TABLE {SUP} (supplier_id VARCHAR PRIMARY KEY, supplier_name VARCHAR, "
        "contract_days INTEGER, actual_days INTEGER)"
    )
    con.execute(
        f"CREATE TABLE {ORD} (order_id VARCHAR PRIMARY KEY, "
        f"supplier_id VARCHAR REFERENCES {SUP}(supplier_id), status VARCHAR)"
    )
    con.execute(f"INSERT INTO {SUP} VALUES ('S1','Aldi',10,20), ('S2','Boron',10,20), "
                "('S3','Cobalt',10,10)")
    con.execute(f"INSERT INTO {ORD} VALUES ('O1','S1','Open'), ('O2','S2','Shipped'), "
                "('O3','S3','Open')")
    con.close()
    return db


def test_a_late_supplier_with_no_open_order_is_still_listed(tmp_path: Path) -> None:
    reset_cache()

    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        call = {"name": "run_sql", "arguments": json.dumps({"sql": SQL})}
        if [t["function"]["name"] for t in tools] == ["list_quantities"]:
            call = {"name": "list_quantities", "arguments": json.dumps({"quantities": []})}
        elif any(m.get("role") == "tool" for m in messages):
            answer = {
                "answers_question": True,
                "direct_answer": "Late suppliers are Aldi and Boron. Boron has no open order.",
                "figures": [],
            }
            call = {"name": "return_answer", "arguments": json.dumps(answer)}
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "1", "type": "function", "function": call}],
        }
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}

    env = run_plain(
        "Which suppliers are late, and which open orders does that hit?",
        warehouse=_lake(tmp_path),
        grantable={SUP, ORD},
        dialect="duckdb",
        space_id="0b8f9a52-6c3e-4f0a-9d59-0f4f3a1c2d11",
        chat=chat,
    )["envelope"]
    reset_cache()
    assert_envelope_valid(env)
    assert env["abstained"] is False, env["text"]
    assert [(r["supplier_name"], r["order_id"]) for r in env["rows"]] == [
        ("Aldi", "O1"),
        ("Boron", None),
    ]
    assert "Aldi" in env["text"] and "Boron" in env["text"]


def test_the_prompt_asks_for_records_that_touch_nothing() -> None:
    assert "also one that touches nothing" in system_prompt()


# ------------------------------------------------------- COUNT(*) over a LEFT JOIN
# Late: S1, S2, S4, S5. Their open orders: O1, O4, O5, O6. S2 (Boron) has only a shipped one.
FACTS = [
    f"CREATE TABLE {TOWN} (town VARCHAR PRIMARY KEY)",
    f"INSERT INTO {TOWN} VALUES ('T1')",
    f"CREATE TABLE {SUP} (supplier_id VARCHAR PRIMARY KEY, supplier_name VARCHAR, late INTEGER, "
    f"town VARCHAR REFERENCES {TOWN}(town))",
    f"CREATE TABLE {ORD} (order_id VARCHAR PRIMARY KEY, "
    f"supplier_id VARCHAR REFERENCES {SUP}(supplier_id), status VARCHAR, amount INTEGER)",
    f"INSERT INTO {SUP} SELECT *, 'T1' FROM (VALUES ('S1','Aldi',1), ('S2','Boron',1), "
    "('S3','Cobalt',0), ('S4','Dyn',1), ('S5','Eon',1))",
    f"INSERT INTO {ORD} VALUES ('O1','S1','Open',5), ('O2','S2','Shipped',6), "
    "('O3','S3','Open',7), ('O4','S4','Open',8), ('O5','S5','Open',9), ('O6','S5','Open',9)",
]
ON = f"FROM {SUP} s LEFT JOIN {ORD} o ON o.supplier_id = s.supplier_id AND o.status = 'Open'"
LATE = f"{ON} WHERE s.late = 1"
EACH = f"SELECT s.supplier_name AS name, COUNT(o.supplier_id) AS n {LATE} GROUP BY 1 ORDER BY 1"
TRUE_EACH = [("Aldi", 1), ("Boron", 0), ("Dyn", 1), ("Eon", 2)]


def _run(tmp_path: Path, *plan: str) -> tuple[dict[str, Any], list[str]]:
    """The scripted model sends ``plan`` in turn. The last one again if DMS sends it back."""
    db = tmp_path / "f.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA bronze")
    for fact in FACTS:
        con.execute(fact)
    con.close()
    reset_cache()
    left, told = list(plan), []

    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        told.append(str(messages[-1].get("content")))
        sql = left.pop(0) if len(left) > 1 else left[0]
        call = {"name": "run_sql", "arguments": json.dumps({"sql": sql})}
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "1", "type": "function", "function": call}],
        }
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}

    env = run_plain(
        "Show it",
        warehouse=db,
        grantable={SUP, ORD, TOWN},
        dialect="duckdb",
        space_id="0b8f9a52-6c3e-4f0a-9d59-0f4f3a1c2d11",
        chat=chat,
    )["envelope"]
    reset_cache()
    assert_envelope_valid(env)
    return env, told


WRONG = {
    "for_each_supplier": f"SELECT s.supplier_name AS name, COUNT(*) AS n {LATE} GROUP BY 1",
    "all_open_orders": f"SELECT COUNT(*) AS n {LATE}",
    "count_of_one": f"SELECT COUNT(1) AS n {LATE}",
    "in_a_step": f"WITH j AS (SELECT s.supplier_name AS name, o.order_id {LATE}) "
    "SELECT name, COUNT(*) AS n FROM j GROUP BY name",
    "in_a_subquery": "SELECT name, COUNT(*) AS n FROM "
    f"(SELECT s.supplier_name AS name, o.order_id {LATE}) AS j GROUP BY name",
    "beside_a_looked_up_name": f"SELECT s.supplier_name AS name, COUNT(*) AS n FROM {SUP} s "
    f"LEFT JOIN {TOWN} t ON t.town = s.town LEFT JOIN {ORD} o "
    "ON o.supplier_id = s.supplier_id AND o.status = 'Open' WHERE s.late = 1 GROUP BY 1",
    "open_or_none_at_all": f"SELECT s.supplier_name AS name, COUNT(*) AS n FROM {SUP} s "
    f"LEFT JOIN {ORD} o ON o.supplier_id = s.supplier_id AND o.status = 'Open' "
    "WHERE s.late = 1 AND (o.status = 'Open' OR o.order_id IS NULL) GROUP BY 1",
    "written_the_other_way": f"SELECT s.supplier_name AS name, COUNT(*) AS n FROM {ORD} o "
    f"RIGHT JOIN {SUP} s ON o.supplier_id = s.supplier_id AND o.status = 'Open' "
    "WHERE s.late = 1 GROUP BY 1",
}


@pytest.mark.parametrize("name", sorted(WRONG))
def test_nothing_is_never_counted_as_one(tmp_path: Path, name: str) -> None:
    env, told = _run(tmp_path, WRONG[name])
    assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
    assert "Boron" not in env["text"] and "5" not in env["text"], env["text"]
    # The advice is for the model. The person reads no name out of its statement.
    for word in ("COUNT", "JOIN", "none_counted", "supplier_id", "sales_orders", "order_id"):
        assert word not in env["text"], env["text"]
    assert any("none_counted" in t and "never COUNT(*)" in t for t in told), told


@pytest.mark.parametrize("name", sorted(WRONG))
def test_told_once_the_model_can_mend_it(tmp_path: Path, name: str) -> None:
    env, told = _run(tmp_path, WRONG[name], EACH)
    assert env["abstained"] is False, (env["text"], told[-1])
    assert [(r["name"], r["n"]) for r in env["rows"]] == TRUE_EACH
    assert "4 results" in env["text"], env["text"]


RIGHT = {
    "key_counted": (f"SELECT COUNT(o.supplier_id) AS n {LATE}", 4),
    # Six orders. The supplier is only looked up for its name.
    "name_looked_up": (
        f"SELECT COUNT(*) AS n FROM {ORD} o LEFT JOIN {SUP} s ON s.supplier_id = o.supplier_id "
        "AND s.late = 1",
        6,
    ),
    "the_ones_without": (f"SELECT COUNT(*) AS n {LATE} AND o.supplier_id IS NULL", 1),
    "filtered_after": (f"SELECT COUNT(*) AS n {LATE} AND o.amount > 5", 3),
    "step_filtered_after": (
        f"WITH j AS (SELECT s.supplier_name, o.order_id {LATE}) "
        "SELECT COUNT(*) AS n FROM j WHERE order_id IS NOT NULL",
        4,
    ),
    "everyone_has_one": (
        f"SELECT COUNT(*) AS n FROM {SUP} s LEFT JOIN {ORD} o ON o.supplier_id = s.supplier_id",
        6,
    ),
    "inner_join": (
        f"SELECT COUNT(*) AS n FROM {SUP} s JOIN {ORD} o ON o.supplier_id = s.supplier_id "
        "WHERE s.late = 1 AND o.status = 'Open'",
        4,
    ),
}


@pytest.mark.parametrize("name", sorted(RIGHT))
def test_a_right_count_is_served_at_once(tmp_path: Path, name: str) -> None:
    sql, figure = RIGHT[name]
    env, told = _run(tmp_path, sql)
    assert not any("none_counted" in t for t in told), told
    assert env["abstained"] is False, (env["text"], told[-1])
    assert [r["n"] for r in env["rows"]] == [figure]
    assert str(figure) in env["text"], env["text"]


def test_a_calendar_month_without_an_order_is_not_one_order() -> None:
    """A calendar is a LEFT JOIN too: January has 2 orders, February has none."""
    from dms_executor import none_counted

    con = duckdb.connect()
    con.execute("CREATE TABLE o (day DATE, id INTEGER)")
    con.execute("INSERT INTO o VALUES ('2026-01-03', 1), ('2026-01-03', 2), ('2026-03-01', 3)")
    days = "generate_series(DATE '2026-01-01', DATE '2026-03-31', INTERVAL 1 DAY)"
    sql = (
        f"WITH cal AS (SELECT * FROM {days} AS t(d)) SELECT date_trunc('month', cal.d) AS m, "
        "COUNT({}) AS n FROM cal LEFT JOIN o ON o.day = CAST(cal.d AS DATE) GROUP BY 1"
    )

    def run(text: str) -> Any:
        return con.execute(text).fetchall()

    assert "COUNT(o.day)" in none_counted.hint(sql.format("*"), "duckdb", run)
    assert none_counted.hint(sql.format("o.day"), "duckdb", run) == ""
    con.close()


def test_a_check_that_cannot_ask_the_data_changes_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from dms_executor import none_counted

    def down(_sql: str) -> Any:
        raise RuntimeError("no")

    assert none_counted.hint(WRONG["all_open_orders"], "duckdb", down) == ""
    assert none_counted.hint("not sql at all (", "duckdb", down) == ""
    assert "none_counted_unchecked" in caplog.text and "timeout" not in caplog.text


def test_a_slow_check_is_not_waited_for_and_says_so_in_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The answer goes out as it does today, and the log holds a reason of its own."""
    from dms_executor import none_counted, plain_path

    def slow(_state: Any, _sql: str) -> Any:
        time.sleep(3)
        return []

    monkeypatch.setattr(none_counted, "BUDGET_S", 0.3)
    monkeypatch.setattr(plain_path, "_probe", slow)
    start = time.monotonic()
    none_counted.hint(WRONG["all_open_orders"], "duckdb", lambda q: slow(None, q))
    assert time.monotonic() - start < 2
    env, _told = _run(tmp_path, WRONG["all_open_orders"])
    assert "none_counted_timeout" in caplog.text
    assert env["abstained"] is False and [r["n"] for r in env["rows"]] == [5]
    assert "5" in env["text"]


def test_with_two_joined_tables_the_hint_names_the_one_without_a_match() -> None:
    """Every supplier has several bills. Only the second table, the orders, misses one."""
    from dms_executor import none_counted

    con = duckdb.connect()
    con.execute("CREATE TABLE sup (id VARCHAR); INSERT INTO sup VALUES ('S1'), ('S2')")
    con.execute("CREATE TABLE bills (sup_id VARCHAR); CREATE TABLE orders (sup_ref VARCHAR)")
    con.execute("INSERT INTO bills VALUES ('S1'), ('S1'), ('S2'), ('S2')")
    con.execute("INSERT INTO orders VALUES ('S1'), ('S1')")
    told = none_counted.hint(
        "SELECT s.id, COUNT(*) AS n FROM sup s LEFT JOIN bills b ON b.sup_id = s.id "
        "LEFT JOIN orders o ON o.sup_ref = s.id GROUP BY s.id",
        "duckdb",
        lambda q: con.execute(q).fetchall(),
    )
    con.close()
    assert "nothing in orders" in told and "COUNT(o.sup_ref)" in told, told
    assert "bills" not in told and "b.sup_id" not in told, told


def test_the_prompt_asks_for_the_key_and_not_the_star() -> None:
    assert "never COUNT(*)" in system_prompt()


@pytest.mark.parametrize(
    ("counted", "rows"),
    [
        (", COUNT(*) AS n {} GROUP BY s.label ORDER BY 1", None),
        (
            ", COUNT(o.supplier) AS n {} GROUP BY s.label ORDER BY 1",
            [("Aldi", 1), ("Boron", 0), ("Eon", 2)],
        ),
        ("{} GROUP BY s.label ORDER BY COUNT(*) DESC LIMIT 1", [("Eon",)]),
        ("{} GROUP BY s.label HAVING COUNT(*) > 1", [("Eon",)]),
        # Aldi has one order, Boron none: they share the second place, and Eon is first.
        (", COUNT(*) AS n {} GROUP BY s.label ORDER BY n DESC LIMIT 2", None),
        (", COUNT(*) AS n {} WHERE s.closed_on IS NULL GROUP BY s.label", None),
    ],
    ids=["star", "key", "most_orders", "more_than_one", "shared_last_place",
         "still_active"],
)
def test_a_connected_database_is_checked_where_it_is(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    counted: str,
    rows: list[tuple[Any, ...]] | None,
) -> None:
    from dms_executor import inplace_query
    from dms_executor.inplace_ask import run_inplace_ask
    from fixtures.trading_company import build_trading_company_space
    from test_text_money_947 import _Writer

    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "buy.sqlite")
    con.execute("create table suppliers (supplier text primary key, label text, closed_on text)")
    con.execute(
        "create table orders (order_no text primary key, "
        "supplier text references suppliers(supplier))"
    )
    con.execute(
        "insert into suppliers(supplier, label) values ('S1','Aldi'), ('S2','Boron'), ('S5','Eon')"
    )
    con.execute("insert into orders values ('O1','S1'), ('O5','S5'), ('O6','S5')")
    con.commit()
    con.close()
    rig.as_person("mei_sg")
    source = {
        "source_id": "src_buy",
        "alias": "buy_db",
        "name": "Buying",
        "kind": "sqlite",
        "database": "buy.sqlite",
        "owner_person_id": "mei_sg",
        "query_person_ids": ["mei_sg"],
        "location": "Singapore",
    }
    reg = rig.client.post(f"/v1/spaces/{fx.space_id}/inplace-sources", json=source)
    assert reg.status_code == 201, reg.text
    model = _Writer()
    model.plan = [
        "SELECT s.label AS name"
        + counted.format(
            " FROM buy_db.suppliers s LEFT JOIN buy_db.orders o ON o.supplier = s.supplier"
        )
    ]
    inplace_query.reset_inplace_cache()
    env = run_inplace_ask(
        "orders for each supplier",
        warehouse=rig.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=fx.space_id,
        asker="mei_sg",
        chat=model,
    )["envelope"]
    assert_envelope_valid(env)
    # The check's own questions leave no rows behind, only the writer's statements do.
    kept = [entry["sql_used"] for entry in inplace_query._DRILL_STORE.values()]
    assert kept and all(sql == kept[0] for sql in kept), kept
    if rows is None:
        assert env["abstained"] is True and env["rows"] == [], env["text"]
        assert "Boron" not in env["text"]
        return
    assert env["abstained"] is False, env["text"]
    assert [tuple(r.values()) for r in env["rows"]] == rows
    if len(rows) == 1:
        # The scripted model's own words. The name is in the row beside them.
        assert env["text"].startswith("These are the ones."), env["text"]
        assert "Boron" not in env["text"], env["text"]
    else:
        assert env["text"].startswith("It is 1."), env["text"]  # the first row, in words


@pytest.mark.xfail(strict=True, reason="KEEP-NONE-01 known gap: one row for each key is a lookup")
def test_known_gap_when_no_supplier_ever_had_two_orders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With at most one order for each supplier in the whole table, the orders look like a
    table that is only looked up, and "Boron: 1" is still served."""
    facts = [f.replace(", ('O6','S5','Open',9)", "") for f in FACTS]
    assert facts != FACTS
    monkeypatch.setitem(globals(), "FACTS", facts)
    env, _told = _run(tmp_path, WRONG["for_each_supplier"])
    assert "none_counted" in str(env.get("assumptions")) or ("Boron", 1) not in [
        (r["name"], r["n"]) for r in env["rows"]
    ], env["text"]

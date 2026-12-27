# ruff: noqa: E501 - the SQL shapes read best one per line
"""CAST-KEY-01 (dms#265): a join key is measured as the join compares it.

Customer codes "1" and "01" are two texts and one number. A join on
``CAST(code AS INTEGER)``, or on the text code beside a number with no cast at all,
matches both to customer 1, so every order of customer 1 is added twice. The fan-out
check (``join_fanout_reason``) measured the code as stored, found it unique, and the
doubled total was served: "The total is 510." where 355 is right.

The first test is that reproduction, on a connected database, through the ask with a
scripted model. The others assert the text the person reads and the rows they get, or
what ``join_fanout_reason`` says of one statement on a lake file.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import join_fanout_reason, reset_cache, run_plain, schema_map
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

#: Orders of customers 1, 2 and 3 add up to this.
TRUE_TOTAL = 355
#: What a join adds up when "1" and "01" both read as customer 1.
DOUBLED = 510
#: The plain sentence that exists for repeated rows (``plain_reasons`` and the fallback).
REFUSED = "count the same records more than once"
ORDERS = [(1, 1, 100), (2, 1, 55), (3, 2, 120), (4, 3, 80)]
TWO_TEXTS = ["1", "01", "2", "3"]
ONE_TEXT_EACH = ["1", "2", "3"]


# --- A connected database: measured in that database. ---

SHOP_DDL = """
create table customer (customer_id text, region text);
create table orders (order_id integer, customer_id integer references customer(customer_id),
                     amount integer);
"""
C, R = "shop.customer", "shop.orders"
SHOP_TOTAL = f"SELECT SUM(o.amount) AS total FROM {R} o "
#: No cast: the database reads the text code as a number by itself.
SHOP_IMPLICIT = SHOP_TOTAL + f"JOIN {C} c ON o.customer_id = c.customer_id"
#: The converted key is made in a named step and joined outside it.
SHOP_STEP = (
    f"WITH k AS (SELECT CAST(customer_id AS INTEGER) AS customer_id FROM {C}) "
    + SHOP_TOTAL
    + "JOIN k ON o.customer_id = k.customer_id"
)


@pytest.fixture
def shop(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    from dms_executor import join_measured
    from fixtures.trading_company import build_trading_company_space

    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "shop.sqlite")
    con.executescript(SHOP_DDL)
    con.executemany("insert into orders values (?,?,?)", ORDERS)
    con.commit()
    con.close()
    rig.as_person("mei_sg")
    reg = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-sources",
        json={
            "source_id": "src_shop",
            "alias": "shop",
            "name": "Shop",
            "kind": "sqlite",
            "database": "shop.sqlite",
            "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg"],
            "location": "Singapore",
        },
    )
    assert reg.status_code == 201, reg.text
    monkeypatch.setenv(join_measured.FLAG, "1")
    # The product default: a refusal reads as its plain sentence.
    monkeypatch.delenv("DMS_PLAIN_REASONS", raising=False)
    rig.shop = root / "shop.sqlite"
    return rig, fx.space_id


def _customers(shop: Any, codes: list[str]) -> None:
    from dms_executor.inplace_query import reset_inplace_cache

    own, _space_id = shop
    con = sqlite3.connect(own.shop)
    con.execute("delete from customer")
    con.executemany("insert into customer values (?, 'r')", [(c,) for c in codes])
    con.commit()
    con.close()
    reset_inplace_cache()


def _ask_shop(shop: Any, sql: str, figure: int) -> dict[str, Any]:
    from dms_executor.inplace_ask import run_inplace_ask
    from test_inplace_peek_01 import _call

    own, space_id = shop
    answer = {"direct_answer": "The total is {f1}.", "figures": [figure]}

    def chat(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        ran = any('"rows"' in str(m.get("content")) for m in messages if m.get("role") == "tool")
        return _call("return_answer", answer) if ran else _call("run_sql", {"sql": sql})

    out = run_inplace_ask(
        "What is the total order amount?",
        warehouse=own.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=space_id,
        asker="mei_sg",
        chat=chat,
    )
    env = out.get("envelope") or out
    assert_envelope_valid(env)
    return dict(env)


def _refused(out: dict[str, Any], wrong: int = DOUBLED) -> None:
    assert out["abstained"] is True, out["text"]
    assert out["rows"] == []
    assert out["badge"] == "ABSTAIN"
    assert str(wrong) not in out["text"]
    assert REFUSED in out["text"], out["text"]


def _served(out: dict[str, Any], total: int = TRUE_TOTAL) -> None:
    assert out["abstained"] is False, out["text"]
    assert out["rows"] == [{"total": total}]
    assert str(total) in out["text"]
    assert out["badge"] != "ABSTAIN"


def test_a_connected_database_refuses_the_doubled_total(shop: Any) -> None:
    """The reproduction. On main: rows [{"total": 510}] and "510" in the text."""
    _customers(shop, TWO_TEXTS)
    _refused(_ask_shop(shop, SHOP_IMPLICIT, DOUBLED))


def test_a_connected_database_refuses_a_key_converted_in_a_named_step(shop: Any) -> None:
    _customers(shop, TWO_TEXTS)
    _refused(_ask_shop(shop, SHOP_STEP, DOUBLED))


def test_a_connected_database_serves_the_total_when_the_converted_keys_are_unique(
    shop: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import inplace_query

    asked: list[tuple[Any, ...]] = []
    real = inplace_query._measure_key_unique

    def spy(catalog: Any, info: Any, cols: Any, exprs: Any = ()) -> bool:
        asked.append((str(info["name"]).lower(), tuple(cols), tuple(exprs)))
        return real(catalog, info, cols, exprs)

    monkeypatch.setattr(inplace_query, "_measure_key_unique", spy)
    _customers(shop, ONE_TEXT_EACH)
    _served(_ask_shop(shop, SHOP_IMPLICIT, TRUE_TOTAL))
    # Measured in the source, as the join compares it, on the granted table it reads.
    assert (C, (), ('CAST("customer_id" AS INTEGER)',)) in asked
    assert {name for name, *_rest in asked} <= {C, R}


def test_a_connected_database_refuses_when_the_converted_key_cannot_be_measured(
    shop: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import inplace_query

    real = inplace_query._measure_key_unique

    def fails(catalog: Any, info: Any, cols: Any, exprs: Any = ()) -> bool:
        if exprs:  # the source cannot run the measure: a time limit, a missing function
            return False
        return real(catalog, info, cols)

    monkeypatch.setattr(inplace_query, "_measure_key_unique", fails)
    _customers(shop, ONE_TEXT_EACH)
    _refused(_ask_shop(shop, SHOP_IMPLICIT, TRUE_TOTAL), wrong=TRUE_TOTAL)


# --- A lake file: the check itself, on stored tables. ---


@pytest.fixture
def clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for flag in ("DMS_ONTO_SPACE_SCOPE", "DMS_ONTO_PG", "DATABASE_URL", "DMS_JOIN_MEASURED"):
        monkeypatch.delenv(flag, raising=False)
    monkeypatch.delenv("DMS_PLAIN_REASONS", raising=False)
    reset_cache()
    yield
    reset_cache()


def _lake(path: Path, codes: list[str]) -> Path:
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE customers (customer_id VARCHAR, region VARCHAR)")
    con.executemany("INSERT INTO customers VALUES (?, 'r')", [(c,) for c in codes])
    con.execute("CREATE TABLE orders (order_id INTEGER, customer_id INTEGER, amount INTEGER)")
    con.executemany("INSERT INTO orders VALUES (?, ?, ?)", ORDERS)
    con.close()
    reset_cache()
    return path


def _why(db: Path, sql: str) -> str | None:
    mapped = schema_map(db, _grants(db), dialect="duckdb", space_id=None, ontology_items=None)
    tables = mapped["tables"]
    return join_fanout_reason(sql, db, "duckdb", tables=tables)


def _grants(db: Path) -> set[str]:
    con = duckdb.connect(str(db), read_only=True)
    try:
        rows = con.execute("SELECT table_name FROM information_schema.tables").fetchall()
        return {str(r[0]) for r in rows}
    finally:
        con.close()


TOTAL = "SELECT SUM(o.amount) AS total FROM orders o "
CONVERTED = {
    "cast": TOTAL + "JOIN customers c ON o.customer_id = CAST(c.customer_id AS INTEGER)",
    "try_cast": TOTAL + "JOIN customers c ON o.customer_id = TRY_CAST(c.customer_id AS INTEGER)",
    "double_colon": TOTAL + "JOIN customers c ON o.customer_id = c.customer_id::INTEGER",
    "cast_on_the_left": TOTAL + "JOIN customers c ON CAST(c.customer_id AS BIGINT) = o.customer_id",
    "no_cast_the_database_converts": TOTAL + "JOIN customers c ON o.customer_id = c.customer_id",
    "using_the_database_converts": TOTAL + "JOIN customers c USING (customer_id)",
    "in_a_where": "SELECT SUM(o.amount) AS total FROM orders o, customers c WHERE o.customer_id = CAST(c.customer_id AS INTEGER)",
    "in_a_derived_table": TOTAL
    + "JOIN (SELECT CAST(customer_id AS INTEGER) AS cid FROM customers) c ON o.customer_id = c.cid",
    "in_a_named_step": "WITH c AS (SELECT CAST(customer_id AS INTEGER) AS cid, region FROM customers) "
    + TOTAL
    + "JOIN c ON o.customer_id = c.cid",
    "renamed_in_a_step_then_converted_by_the_database": "WITH c AS (SELECT customer_id AS cid FROM customers) "
    + TOTAL
    + "JOIN c ON o.customer_id = c.cid",
    "two_steps": "WITH a AS (SELECT CAST(customer_id AS INTEGER) AS cid FROM customers), b AS (SELECT cid FROM a) "
    + TOTAL
    + "JOIN b ON o.customer_id = b.cid",
    "grouped_on_the_stored_text": "WITH c AS (SELECT customer_id FROM customers GROUP BY customer_id) "
    + TOTAL
    + "JOIN c ON o.customer_id = CAST(c.customer_id AS INTEGER)",
    "fixed_by_a_number": "SELECT SUM(o.amount) AS total FROM orders o JOIN customers c ON TRUE WHERE c.customer_id = 1",
}


@pytest.mark.parametrize("sql", CONVERTED.values(), ids=CONVERTED)
def test_a_converted_key_with_two_texts_for_one_number_is_refused(
    tmp_path: Path, clean: None, sql: str
) -> None:
    db = _lake(tmp_path / "w.duckdb", TWO_TEXTS)
    con = duckdb.connect(str(db), read_only=True)
    wrong = con.execute(sql).fetchone()
    con.close()
    assert wrong is not None and wrong[0] != TRUE_TOTAL  # the join does repeat rows
    why = _why(db, sql)
    assert why is not None and why.startswith("fanout_refused"), why


#: Not doubled when each number is written once.
SERVED = {k: v for k, v in CONVERTED.items() if k != "fixed_by_a_number"}


@pytest.mark.parametrize("sql", SERVED.values(), ids=SERVED)
def test_the_same_join_is_served_when_the_converted_keys_are_unique(
    tmp_path: Path, clean: None, sql: str
) -> None:
    db = _lake(tmp_path / "w.duckdb", ONE_TEXT_EACH)
    assert _why(db, sql) is None


def test_a_key_that_cannot_be_told_does_not_count_as_unique(tmp_path: Path, clean: None) -> None:
    db = _lake(tmp_path / "w.duckdb", ONE_TEXT_EACH)
    for on in (
        "o.customer_id = (SELECT MAX(order_id) FROM orders)",
        "o.customer_id = CAST(c.customer_id AS INTEGER) + RANDOM()",
        "o.customer_id = some_udf(c.customer_id)",
    ):
        why = _why(db, TOTAL + f"JOIN customers c ON {on}")
        assert why is not None and why.startswith("fanout_refused"), (on, why)


def _texts(tmp_path: Path, keys: list[str], how: str) -> tuple[Path, str]:
    db = tmp_path / "t.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE sales (code VARCHAR, amount INTEGER)")
    con.execute("INSERT INTO sales VALUES ('A1', 100), ('B2', 255)")
    con.execute("CREATE TABLE accounts (code VARCHAR, owner VARCHAR)")
    con.executemany("INSERT INTO accounts VALUES (?, 'x')", [(k,) for k in keys])
    con.close()
    reset_cache()
    return db, f"SELECT SUM(s.amount) AS total FROM sales s JOIN accounts a ON s.code = {how}"


@pytest.mark.parametrize(
    ("keys", "how", "unique"),
    [
        (["A1  ", "B2"], "TRIM(a.code)", True),
        (["A1  ", "A1", "B2"], "TRIM(a.code)", False),
        (["a1", "B2"], "UPPER(a.code)", True),
        (["a1", "A1", "B2"], "UPPER(a.code)", False),
        (["a1", "b2"], "UPPER(TRIM(a.code))", True),
        (["a1 ", "A1", "b2"], "UPPER(TRIM(a.code))", False),
    ],
)
def test_a_trimmed_or_cased_key_is_measured_trimmed_or_cased(
    tmp_path: Path, clean: None, keys: list[str], how: str, unique: bool
) -> None:
    db, sql = _texts(tmp_path, keys, how)
    con = duckdb.connect(str(db), read_only=True)
    got = con.execute(sql).fetchone()
    con.close()
    assert got is not None and (got[0] == 355) is unique
    assert (_why(db, sql) is None) is unique, sql


def test_a_lower_key_on_both_sides_is_measured_lowered(tmp_path: Path, clean: None) -> None:
    db, _sql = _texts(tmp_path, ["a1", "A1", "B2"], "")
    sql = "SELECT SUM(s.amount) AS total FROM sales s JOIN accounts a ON LOWER(s.code) = LOWER(a.code)"
    why = _why(db, sql)
    assert why is not None and why.startswith("fanout_refused")


def _days(tmp_path: Path, days: list[str], file: str) -> tuple[Path, str]:
    db = tmp_path / file
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE events (happened TIMESTAMP, amount INTEGER)")
    con.execute(
        "INSERT INTO events VALUES ('2026-01-01 09:00', 100), ('2026-01-01 17:30', 55), "
        "('2026-01-02 08:00', 200)"
    )
    con.execute("CREATE TABLE calendar (day DATE, label VARCHAR)")
    con.executemany("INSERT INTO calendar VALUES (?, 'x')", [(d,) for d in days])
    con.close()
    reset_cache()
    return db, (
        "SELECT SUM(e.amount) AS total FROM events e "
        "JOIN calendar c ON CAST(e.happened AS DATE) = c.day"
    )


def test_a_time_turned_into_a_day_joins_a_calendar_of_one_row_a_day(
    tmp_path: Path, clean: None
) -> None:
    db, sql = _days(tmp_path, ["2026-01-01", "2026-01-02"], "one.duckdb")
    assert _why(db, sql) is None
    db, sql = _days(tmp_path, ["2026-01-01", "2026-01-01", "2026-01-02"], "two.duckdb")
    why = _why(db, sql)
    assert why is not None and why.startswith("fanout_refused")


# --- The ask on a lake file: what the person reads. ---


SPACE = "6f1d0c2e-2b8e-4c3a-9a51-3d2b7c1e0a47"


def _declared(monkeypatch: pytest.MonkeyPatch) -> None:
    """A steward-declared link, so the join gate lets the statement reach the fan-out check."""
    from dms_executor import plain_path

    real = plain_path.schema_map

    def linked(*a: object, **k: object) -> dict[str, object]:
        mapped = dict(real(*a, **k))  # type: ignore[arg-type]
        mapped["plausible_links"] = [
            *mapped["plausible_links"],  # type: ignore[misc]
            {
                "child": "orders",
                "column": "customer_id",
                "parent": "customers",
                "ref_column": "customer_id",
                "basis": "declared",
            },
        ]
        return mapped

    monkeypatch.setattr(plain_path, "schema_map", linked)


def _ask(db: Path, sql: str) -> dict[str, Any]:
    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        call = {"name": "run_sql", "arguments": json.dumps({"sql": sql})}
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "1", "type": "function", "function": call}],
        }
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}

    result = run_plain(
        "What is the total order amount?",
        warehouse=db,
        grantable={"orders", "customers"},
        dialect="duckdb",
        space_id=SPACE,
        chat=chat,
    )
    assert_envelope_valid(result["envelope"])
    return result


@pytest.mark.parametrize(
    "name", ["cast", "try_cast", "in_a_named_step", "no_cast_the_database_converts"]
)
def test_the_ask_serves_a_converted_key_that_is_unique(
    tmp_path: Path, clean: None, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    _declared(monkeypatch)
    db = _lake(tmp_path / "w.duckdb", ONE_TEXT_EACH)
    result = _ask(db, CONVERTED[name])
    assert result["abstained"] is False, result["text"]
    assert result["rows"] == [{"total": TRUE_TOTAL}]
    assert str(TRUE_TOTAL) in result["text"]


def test_the_ask_serves_a_plain_key(
    tmp_path: Path, clean: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _declared(monkeypatch)
    db = tmp_path / "p.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE customers (customer_id INTEGER, region VARCHAR)")
    con.execute("INSERT INTO customers VALUES (1, 'r'), (2, 'r'), (3, 'r')")
    con.execute("CREATE TABLE orders (order_id INTEGER, customer_id INTEGER, amount INTEGER)")
    con.executemany("INSERT INTO orders VALUES (?, ?, ?)", ORDERS)
    con.close()
    reset_cache()
    result = _ask(db, TOTAL + "JOIN customers c ON o.customer_id = c.customer_id")
    assert result["abstained"] is False, result["text"]
    assert result["rows"] == [{"total": TRUE_TOTAL}]
    assert str(TRUE_TOTAL) in result["text"]


@pytest.mark.parametrize("name", ["cast", "in_a_named_step", "no_cast_the_database_converts"])
def test_the_ask_never_shows_the_doubled_total(
    tmp_path: Path, clean: None, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    _declared(monkeypatch)
    db = _lake(tmp_path / "w.duckdb", TWO_TEXTS)
    result = _ask(db, CONVERTED[name])
    assert result["abstained"] is True, result["text"]
    assert result["rows"] == []
    assert str(DOUBLED) not in result["text"]

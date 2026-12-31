"""JOIN-MEASURED-01: on a connected database the rows decide a join, not its shape.

``DMS_JOIN_MEASURED`` is on unless ``0`` or ``false``. Every refused case below
would serve a wrong figure or a misleading list if it ran; the figures are
worked by hand.
"""

from __future__ import annotations

import random
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor import join_measured
from dms_executor.envelope import assert_envelope_valid
from dms_executor.inplace_ask import run_inplace_ask
from dms_executor.inplace_query import (
    InplaceQueryError,
    build_space_catalog,
    execute_space_sql,
    reset_inplace_cache,
)
from fixtures.trading_company import build_trading_company_space
from test_inplace_peek_01 import _call
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

DDL = """
create table customer (customer_id integer primary key, name text, credit integer);
create table orders (order_id integer, customer_id integer references customer(customer_id),
                     amount integer);
create table visits (visit_id integer primary key,
                     customer_id integer references customer(customer_id), minutes integer);
create table badge (customer_id integer references customer(customer_id), level integer);
create table stray (note text, amount integer);
insert into customer values (1,'Ada',100),(2,'Ben',200),(3,'Cat',300);
insert into orders values (10,1,5),(11,1,7),(12,2,9);
insert into visits values (20,1,30),(21,1,40),(22,2,50);
insert into badge values (1,1),(2,2),(3,2);
insert into stray values ('x',5);
"""


@pytest.fixture
def space(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "shop.sqlite")
    con.executescript(DDL)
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
    rig.shop = root / "shop.sqlite"
    return rig, fx.space_id


def _run(space: Any, sql: str) -> list[tuple[Any, ...]]:
    own, space_id = space
    catalog = build_space_catalog(
        space_id=space_id, warehouse=own.lake, lake_grantable=set(), caller_person_id="mei_sg"
    )
    return [tuple(r.values()) for r in execute_space_sql(sql, catalog).rows]


C, R, V, B = "shop.customer", "shop.orders", "shop.visits", "shop.badge"

RIGHT = {
    "customer_of_the_largest_order": (
        f"SELECT c.name FROM {C} c JOIN {R} o ON c.customer_id = o.customer_id "
        "ORDER BY o.amount DESC LIMIT 1",
        [("Ben",)],
    ),
    "each_customer_once_because_of_the_filter": (
        f"SELECT c.name FROM {C} c JOIN {R} o ON c.customer_id = o.customer_id "
        "WHERE o.amount > 6 ORDER BY c.name",
        [("Ada",), ("Ben",)],
    ),
    "distinct_customers_with_both": (
        f"SELECT COUNT(DISTINCT c.customer_id) AS n FROM {C} c "
        f"JOIN {R} o ON c.customer_id = o.customer_id "
        f"JOIN {V} v ON c.customer_id = v.customer_id",
        [(2,)],
    ),
}

RIGHT_COMPARED = {
    # 5 * 20 is not over 100, 7 * 20 is, 9 * 20 is not over 200
    "a_comparison_beside_the_key": (
        f"SELECT COUNT(*) AS n FROM {C} c JOIN {R} o ON c.customer_id = o.customer_id "
        "WHERE o.amount * 20 > c.credit",
        [(1,)],
    ),
    "children_added_up_first_then_compared": (
        f"SELECT COUNT(*) AS n FROM {C} c JOIN (SELECT customer_id, SUM(amount) AS paid "
        f"FROM {R} GROUP BY customer_id) p ON p.customer_id = c.customer_id "
        "WHERE p.paid * 10 > c.credit",
        [(1,)],
    ),
    "the_same_in_a_named_step": (
        f"WITH p AS (SELECT customer_id, SUM(amount) AS paid FROM {R} GROUP BY customer_id) "
        f"SELECT COUNT(*) AS n FROM {C} c JOIN p ON p.customer_id = c.customer_id "
        "WHERE p.paid * 10 > c.credit",
        [(1,)],
    ),
}
RIGHT_STACKED = {
    "two_lists_one_under_the_other": (
        f"SELECT 'orders' AS what, COUNT(*) AS n FROM {R} "
        f"UNION ALL SELECT 'visits', COUNT(*) FROM {V} ORDER BY what",
        [("orders", 3), ("visits", 3)],
    ),
    "stacked_then_added_up_per_customer": (
        "SELECT customer_id, SUM(o) AS o, SUM(v) AS v FROM ("
        f"SELECT customer_id, amount AS o, 0 AS v FROM {R} UNION ALL "
        f"SELECT customer_id, 0, minutes FROM {V}) q GROUP BY customer_id ORDER BY customer_id",
        [(1, 12, 70), (2, 9, 50)],
    ),
}
RIGHT.update(RIGHT_COMPARED)
RIGHT.update(RIGHT_STACKED)

WRONG = {
    # UNION drops one of two equal amounts before they are added
    "equal_amounts_dropped_by_union": "SELECT SUM(x) AS s FROM (SELECT level AS x "
    f"FROM {B} UNION SELECT amount FROM {R}) q",
    "a_repeated_total_inside_a_stack": f"SELECT 'c' AS w, SUM(c.credit) AS s FROM {C} c "
    f"JOIN {R} o ON c.customer_id = o.customer_id "
    f"UNION ALL SELECT 'v', SUM(minutes) FROM {V}",
    # a comparison in place of the key pairs every customer with every smaller order
    "a_comparison_and_no_key": f"SELECT COUNT(*) AS n FROM {C} c JOIN {R} o "
    "ON o.amount < c.credit",
    "a_comparison_and_a_repeated_total": f"SELECT SUM(c.credit) AS s FROM {C} c "
    f"JOIN {R} o ON c.customer_id = o.customer_id WHERE o.amount * 100 > c.credit",
    "a_comparison_that_may_replace_the_key": f"SELECT COUNT(*) AS n FROM {C} c JOIN {R} o "
    "ON c.customer_id = o.customer_id OR o.amount < c.credit",
    # 100 + 100 + 200 where the credit of those customers is 300
    "parent_total_over_children": f"SELECT SUM(c.credit) AS s FROM {C} c "
    f"JOIN {R} o ON c.customer_id = o.customer_id",
    # two orders by two visits: 33 where the orders are 21
    "child_total_over_two_children": f"SELECT SUM(o.amount) AS s FROM {C} c "
    f"JOIN {R} o ON c.customer_id = o.customer_id JOIN {V} v ON c.customer_id = v.customer_id",
    "rows_of_two_children": f"SELECT COUNT(*) AS n FROM {C} c "
    f"JOIN {R} o ON c.customer_id = o.customer_id JOIN {V} v ON c.customer_id = v.customer_id",
    # Ada comes back twice
    "a_customer_listed_twice": f"SELECT c.name FROM {C} c "
    f"JOIN {R} o ON c.customer_id = o.customer_id",
    # each order beside each visit: pairs that never happened
    "pairs_of_two_children": f"SELECT o.amount, v.minutes FROM {C} c "
    f"JOIN {R} o ON c.customer_id = o.customer_id JOIN {V} v ON c.customer_id = v.customer_id",
    # the second row is Ada again, not the second customer
    "second_customer_by_offset": f"SELECT c.name FROM {C} c "
    f"JOIN {R} o ON c.customer_id = o.customer_id ORDER BY c.name LIMIT 1 OFFSET 1",
    "distinct_amounts_added_up": f"SELECT SUM(DISTINCT c.credit) AS s FROM {C} c "
    f"JOIN {R} o ON c.customer_id = o.customer_id",
    "total_in_a_subquery": "SELECT s FROM (SELECT SUM(c.credit) AS s "
    f"FROM {C} c JOIN {R} o ON c.customer_id = o.customer_id) q "
    f"WHERE s > (SELECT MIN(credit) FROM {C})",
    "average_of_a_repeated_list": "SELECT AVG(credit) AS a FROM (SELECT c.credit "
    f"FROM {C} c JOIN {R} o ON c.customer_id = o.customer_id LIMIT 3) q",
    "no_key_between_them": f"SELECT c.name FROM {C} c JOIN shop.stray s "
    "ON c.credit = s.amount LIMIT 1",
    "a_key_that_need_not_hold": f"SELECT c.name FROM {C} c JOIN {R} o "
    "ON c.customer_id = o.customer_id OR o.amount > 0 ORDER BY o.amount DESC LIMIT 1",
    # refused for its shape first, and each also relates two tables without their key
    "shape_and_a_filter_on_a_wrong_key": f"SELECT c.name FROM {C} c JOIN {R} o "
    f"ON c.customer_id = o.customer_id WHERE c.customer_id IN (SELECT level FROM {B}) "
    "ORDER BY o.amount DESC LIMIT 1",
    "shape_and_an_exists_on_a_wrong_key": f"SELECT c.name FROM {C} c JOIN {R} o "
    "ON c.customer_id = o.customer_id WHERE EXISTS "
    f"(SELECT 1 FROM {V} v WHERE v.minutes = o.amount * 10) ORDER BY o.amount LIMIT 1",
    "shape_and_a_derived_table_on_a_wrong_key": f"SELECT c.name FROM {C} c JOIN "
    f"(SELECT v.visit_id AS k, v.minutes FROM {V} v JOIN {C} x ON v.customer_id = x.customer_id) q "
    "ON c.credit = q.k * 5 ORDER BY q.minutes LIMIT 1",
    "wrong_column_as_key": f"SELECT c.name FROM {C} c JOIN {R} o "
    "ON c.customer_id = o.amount ORDER BY o.amount DESC LIMIT 1",
}


@pytest.mark.parametrize("name", sorted(RIGHT))
def test_a_statement_the_rows_prove_is_run(space: Any, name: str) -> None:
    sql, rows = RIGHT[name]
    assert _run(space, sql) == rows


@pytest.mark.parametrize("name", sorted(WRONG))
def test_a_statement_that_would_mislead_stays_refused(space: Any, name: str) -> None:
    with pytest.raises(InplaceQueryError):
        _run(space, WRONG[name])


def test_enabled_default_on() -> None:
    assert join_measured.enabled({}) is True
    assert join_measured.enabled({join_measured.FLAG: "0"}) is False
    assert join_measured.enabled({join_measured.FLAG: "false"}) is False


def test_is_shape_grouped_join_not_on_key() -> None:
    assert join_measured.is_shape("unverified_join: grouped_join_not_on_key") is True
    assert join_measured.is_shape("unverified_join: no declared link") is False


def test_kill_switch_zero_and_false(space: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    sql, rows = RIGHT["customer_of_the_largest_order"]
    monkeypatch.delenv(join_measured.FLAG, raising=False)
    assert _run(space, sql) == rows
    for value in ("0", "false"):
        monkeypatch.setenv(join_measured.FLAG, value)
        with pytest.raises(InplaceQueryError, match="unverified_join"):
            _run(space, sql)


def test_unique_parent_passes_when_flag_unset(space: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(join_measured.FLAG, raising=False)
    assert _run(space, ONE_BADGE_EACH) == [(600,)]


def test_duplicated_parent_measure_still_refuses_fan_trap(
    space: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(join_measured.FLAG, raising=False)
    with pytest.raises(InplaceQueryError, match="fan_trap"):
        _run(space, WRONG["parent_total_over_children"])


def _ask(space: Any, sql: str, answer: dict[str, Any]) -> dict[str, Any]:
    own, space_id = space

    def chat(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        ran = any('"rows"' in str(m.get("content")) for m in messages if m.get("role") == "tool")
        return _call("return_answer", answer) if ran else _call("run_sql", {"sql": sql})

    out = run_inplace_ask(
        "what is the total credit of badge holders",
        warehouse=own.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=space_id,
        asker="mei_sg",
        chat=chat,
    )
    env = out.get("envelope") or out
    assert_envelope_valid(env)
    return env


ANSWER = {"direct_answer": "Badge holders have {f1} of credit.", "figures": [600]}
#: badge.customer_id is unique in the rows and has no declared key.
ONE_BADGE_EACH = f"SELECT SUM(c.credit) AS s FROM {C} c JOIN {B} b ON c.customer_id = b.customer_id"


def test_the_customer_gets_the_figure_when_the_source_proves_the_key(space: Any) -> None:
    out = _ask(space, ONE_BADGE_EACH, ANSWER)
    assert not out["abstained"]
    assert out["rows"] == [{"s": 600}]
    assert "600" in out["text"]


def test_the_customer_gets_no_figure_when_rows_repeat(space: Any) -> None:
    out = _ask(
        space,
        WRONG["parent_total_over_children"],
        {"direct_answer": "It is {f1}.", "figures": [400]},
    )
    assert out["abstained"] and not out["rows"]
    assert "400" not in out["text"]


def test_random_rows_never_give_a_total_that_counts_a_customer_twice(space: Any) -> None:
    """The truth adds each customer once; a served total must equal it."""
    own, _space_id = space
    rng = random.Random(7)
    served = refused = 0
    for _ in range(25):
        orders = [(n, rng.randint(1, 6), rng.randint(1, 9)) for n in range(rng.randint(1, 5))]
        badges = [(c, rng.randint(1, 3)) for c in rng.choices(range(1, 7), k=rng.randint(1, 4))]
        credit = {n: rng.randint(1, 9) * 10 for n in range(1, 7)}
        con = sqlite3.connect(own.shop)
        con.executescript("delete from orders; delete from badge; delete from customer;")
        con.executemany("insert into customer values (?,'n',?)", credit.items())
        con.executemany("insert into orders values (?,?,?)", orders)
        con.executemany("insert into badge values (?,?)", badges)
        con.commit()
        con.close()
        reset_inplace_cache()
        ordered, badged = {o[1] for o in orders}, {b[0] for b in badges}
        amounts = [o[2] for o in orders if o[1] in badged]
        truths = {
            f"SELECT SUM(c.credit) AS s FROM {C} c JOIN {R} o ON c.customer_id = o.customer_id": (
                sum(credit[c] for c in ordered)
            ),
            f"SELECT SUM(c.credit) AS s FROM {C} c JOIN {B} b ON c.customer_id = b.customer_id": (
                sum(credit[c] for c in badged)
            ),
            f"SELECT SUM(o.amount) AS s FROM {C} c JOIN {R} o ON c.customer_id = o.customer_id "
            f"JOIN {B} b ON c.customer_id = b.customer_id": sum(amounts) if amounts else None,
        }
        for sql, truth in truths.items():
            try:
                rows = _run(space, sql)
            except InplaceQueryError:
                refused += 1
                continue
            served += 1
            assert rows == [(truth,)], (sql, orders, badges, credit)
    assert served > 10 and refused > 10, (served, refused)


def test_a_key_is_measured_once_and_only_for_tables_that_are_read(
    space: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import inplace_query

    asked: list[tuple[str, tuple[str, ...]]] = []
    real = inplace_query._measure_key_unique

    def spy(catalog: Any, info: Any, cols: Any) -> bool:
        asked.append((str(info["name"]).lower(), tuple(cols)))
        return real(catalog, info, cols)

    monkeypatch.setattr(inplace_query, "_measure_key_unique", spy)
    own, space_id = space
    catalog = build_space_catalog(
        space_id=space_id, warehouse=own.lake, lake_grantable=set(), caller_person_id="mei_sg"
    )
    sql, rows = RIGHT["customer_of_the_largest_order"]
    for _ in range(2):
        out = execute_space_sql(sql, catalog).rows
        assert [tuple(r.values()) for r in out] == rows
    assert asked and len(asked) == len(set(asked))
    assert {name for name, _cols in asked} <= {C, R}

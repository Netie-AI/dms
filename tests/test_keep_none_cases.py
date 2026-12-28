"""KEEP-NONE-01, beside ``test_keep_none_01``: 52 statements that count over a join.

The check may not cost a right answer: of the 28 right ones that DMS served without it, 26 are
served with the true rows and 2 are refused. No wrong rows are served that were not before.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml
from dms_executor import learned_memory, none_counted
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import reset_cache, run_plain, system_prompt

HERE = Path(__file__).parent / "fixtures" / "keep_none"
CASES = yaml.safe_load((HERE / "cases.yaml").read_text(encoding="utf-8"))
EACH = next(c for c in CASES if c["name"] == "orders per supplier")


@pytest.fixture(scope="module")
def lake(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, set[str]]:
    db = tmp_path_factory.mktemp("keep_none") / "f.duckdb"
    con = duckdb.connect(str(db))
    con.execute((HERE / "facts.sql").read_text(encoding="utf-8"))
    names = {f"bronze.{r[0]}" for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'bronze'"
    ).fetchall()}
    con.close()
    return db, names


def _same(rows: list[Any]) -> Counter[Any]:
    """Rows without their order. 1.2 and Decimal('1.20') are the same figure."""

    def cell(value: Any) -> Any:
        try:
            return round(float(value), 4)
        except (TypeError, ValueError):
            return str(value)

    return Counter(tuple(cell(v) for v in row) for row in rows)


def _ask(
    lake: tuple[Path, set[str]], *plan: str, mend: str = ""
) -> tuple[dict[str, Any], list[str]]:
    """The scripted model sends ``plan``, or ``mend`` once it has read the advice."""
    reset_cache()
    left, told = list(plan), []

    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        told.append(" ".join(str(m.get("content")) for m in messages if m.get("role") == "tool"))
        names = {t["function"]["name"] for t in tools or []}
        args: dict[str, Any] = {"quantities": []}
        name = "list_quantities"
        if "run_sql" in names:
            name = "run_sql"
            args = {"sql": left.pop(0) if len(left) > 1 else left[0]}
            if mend and "none_counted" in told[-1]:
                args = {"sql": mend}
        elif name not in names:
            name = "return_answer"
            args = {"answers_question": True, "direct_answer": "Here are the rows.", "figures": []}
        call = {"name": name, "arguments": json.dumps(args)}
        message = {"role": "assistant", "content": None,
                   "tool_calls": [{"id": "1", "type": "function", "function": call}]}
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}

    env = run_plain(
        "Show it",
        warehouse=lake[0],
        grantable=lake[1],
        dialect="duckdb",
        space_id="0b8f9a52-6c3e-4f0a-9d59-0f4f3a1c2d11",
        chat=chat,
    )["envelope"]
    reset_cache()
    assert_envelope_valid(env)
    return env, told


def test_the_table_holds_30_right_and_22_wrong_statements() -> None:
    assert Counter((c["kind"], c["expect"]) for c in CASES) == {
        ("right", "served"): 26, ("right", "refused"): 2, ("right", "older"): 2,
        ("wrong", "refused"): 10, ("wrong", "older"): 7, ("wrong", "gap"): 5,
    }


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_each_way_to_count(lake: tuple[Path, set[str]], case: dict[str, str]) -> None:
    con = duckdb.connect(str(lake[0]), read_only=True)
    truth = _same(con.execute(case["truth"]).fetchall())
    con.close()
    env, told = _ask(lake, case["sql"])
    rows = _same([list(r.values()) for r in env["rows"]])
    advised = any("none_counted" in t for t in told)
    if case["expect"] in ("served", "gap"):
        assert env["abstained"] is False, (env["text"], told[-1])
        assert not advised, told[-1]
        assert (rows == truth) is (case["expect"] == "served"), rows
        assert env["text"].strip()
    else:
        assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
        assert advised is (case["expect"] == "refused"), told[-1]
        for word in ("COUNT", "JOIN", "none_counted", "bronze", "_id"):
            assert word not in env["text"], env["text"]


def _hint(sql: str, *facts: str) -> str:
    con = duckdb.connect()
    for fact in facts:
        con.execute(fact)
    try:
        return none_counted.hint(sql, "duckdb", lambda q: con.execute(q).fetchall())
    finally:
        con.close()


SHOPS = ("CREATE TABLE shop AS SELECT * FROM (VALUES ('A', 1), ('B', 1), ('C', 2)) t(id, area)",)
SALES = "CREATE TABLE sale AS SELECT * FROM (VALUES {}) t(shop, state)"
PER_SHOP = "SELECT s.id, COUNT(*) AS n FROM shop s LEFT JOIN sale o ON o.shop = s.id{} GROUP BY 1"


def test_one_open_sale_each_is_still_seen_when_a_shop_has_several_in_all() -> None:
    """ON picks the open ones. (shop, state) is what must be single for a look-up."""
    sales = SALES.format("('A','open'), ('A','shut'), ('A','shut'), ('C','open')")
    told = _hint(PER_SHOP.format(" AND o.state = 'open'"), *SHOPS, sales)
    assert "COUNT(o.shop)" in told


def test_a_price_valid_for_a_stretch_of_time_is_left_alone() -> None:
    """A range between both tables: not known whether it is a look-up, so nothing is said."""
    price = "CREATE TABLE price AS SELECT * FROM (VALUES ('A', 1, 5), ('A', 6, 9)) t(shop, f, u)"
    sql = ("SELECT COUNT(*) AS n FROM shop s LEFT JOIN price p "
           "ON p.shop = s.id AND s.area BETWEEN p.f AND p.u")
    assert _hint(sql, *SHOPS, price) == ""


def test_the_records_themselves_are_only_offered_when_the_column_is_one_for_each() -> None:
    sales = SALES.format("('A','open'), ('A','open')")
    assert "COUNT(DISTINCT s.id)" in _hint(PER_SHOP.format(""), *SHOPS, sales)
    by_area = ("SELECT COUNT(*) AS n FROM shop s LEFT JOIN visit v ON v.area = s.area")
    visits = "CREATE TABLE visit AS SELECT * FROM (VALUES (2), (2)) t(area)"
    told = _hint(by_area, *SHOPS, visits)
    assert "COUNT(v.area)" in told and "DISTINCT" not in told


def test_a_rank_inside_a_step_is_compared_too() -> None:
    sales = SALES.format("('A','open'), ('A','open'), ('C','open')")
    step = "WITH j AS (SELECT s.id, o.shop AS k FROM shop s LEFT JOIN sale o ON o.shop = s.id) "
    top = step + "SELECT id FROM j GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 1"
    assert _hint(top, *SHOPS, sales) == ""
    assert "COUNT(o.shop)" in _hint(step + "SELECT id, COUNT(*) FROM j GROUP BY 1", *SHOPS, sales)


def test_a_shared_first_place_is_not_taken_for_a_wrong_count() -> None:
    """A thousand shops, half of them with two sales, one with none: any of the 500 may lead."""
    facts = ("CREATE TABLE shop AS SELECT 'n' || range AS id FROM range(1001)",
             "CREATE TABLE sale AS SELECT 'n' || (range % 1000) AS shop FROM range(1500)")
    top = PER_SHOP.format("").replace(", COUNT(*) AS n", "") + " ORDER BY COUNT(*) {} LIMIT {}"
    assert _hint(top.format("DESC", 3), *facts) == ""
    # The fewest: the shop with no sale is the answer, and COUNT(*) hides it among the ones.
    assert "COUNT(o.shop)" in _hint(top.format("ASC", 3), *facts)
    # All 1,001, the one with no sale among them: nothing is left out and no count is shown.
    assert _hint(top.format("DESC", 1001), *facts) == ""


@pytest.mark.parametrize("sql", [
    PER_SHOP.format("") + " ORDER BY COUNT(*) LIMIT 1",
    PER_SHOP.format("") + " ORDER BY n DESC LIMIT 3",
    PER_SHOP.format("") + " ORDER BY 2 LIMIT 1",
    f"WITH k AS ({PER_SHOP.format('')}) SELECT id, n FROM k ORDER BY n DESC LIMIT 3",
], ids=["count", "alias", "place", "later_step"])
def test_a_rank_is_only_told_to_count_the_other_table(sql: str) -> None:
    """COUNT(DISTINCT s.id) is 1 for every shop, so a rank by it is a rank by nothing."""
    told = _hint(sql, *SHOPS, SALES.format("('A','open'), ('A','open')"))
    assert "COUNT(o.shop)" in told and "DISTINCT" not in told, told


COUNTED = "FROM shop s LEFT JOIN sale o ON o.shop = s.id GROUP BY"


@pytest.mark.parametrize("sql", [
    f"SELECT s.id, COUNT(*) AS n, COUNT(DISTINCT o.state) AS k {COUNTED} 1 ORDER BY k LIMIT 2",
    f"SELECT s.id, COUNT(*) AS n, COUNT(DISTINCT o.state) AS k {COUNTED} 1 ORDER BY 3 LIMIT 1",
    f"SELECT s.id, COUNT(1) AS n {COUNTED} 1 ORDER BY COUNT(DISTINCT o.state), s.id LIMIT 2",
    f"SELECT s.id, COUNT(*) AS n, COUNT(DISTINCT s.id) AS k {COUNTED} 1 ORDER BY k LIMIT 3",
    f"SELECT s.area, COUNT(*) AS n, COUNT(DISTINCT s.id) AS k {COUNTED} 1 ORDER BY k DESC LIMIT 2",
    f"SELECT s.area, COUNT(*) AS n {COUNTED} 1 ORDER BY COUNT(DISTINCT s.id) LIMIT 2",
], ids=["states", "by_place", "count_of_one", "own_key", "own_key_per_area", "own_key_hidden"])
def test_a_rank_by_another_count_does_not_hide_a_wrong_one(sql: str) -> None:
    """Shop C has no sale. The rank is by COUNT(DISTINCT ...), the count beside it is wrong."""
    sales = SALES.format("('A','open'), ('A','shut'), ('B','open')")
    assert "COUNT(o.shop)" in _hint(sql, *SHOPS, sales)


@pytest.mark.parametrize("error", [TimeoutError("x"), RuntimeError("statement_timeout")],
                         ids=["budget", "statement"])
@pytest.mark.parametrize("at", range(6))
@pytest.mark.parametrize("sql", [
    f"SELECT s.id, SUM(o.eur) AS total {COUNTED} 1 HAVING COUNT(*) > 1 ORDER BY 2 DESC LIMIT 5",
    f"SELECT s.id {COUNTED} s.id ORDER BY COUNT(*) DESC, s.id LIMIT 2",
], ids=["having", "rank"])
def test_out_of_time_a_right_answer_is_left_alone(sql: str, at: int, error: Exception) -> None:
    """Whichever of the questions to the data is the one that takes too long."""
    con = duckdb.connect()
    con.execute(SHOPS[0])
    con.execute("CREATE TABLE sale AS SELECT * FROM "
                "(VALUES ('A', 5), ('A', 6), ('B', 7)) t(shop, eur)")
    asked: list[str] = []

    def run(question: str) -> Any:
        asked.append(question)
        if len(asked) > at:
            raise error
        return con.execute(question).fetchall()

    assert none_counted.hint(sql, "duckdb", run) == ""
    con.close()


@pytest.mark.parametrize("name", [c["name"] for c in CASES])
def test_with_no_time_at_all_nothing_is_sent_back(
    lake: tuple[Path, set[str]], monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(none_counted, "BUDGET_S", 0.0)
    _env, told = _ask(lake, next(c["sql"] for c in CASES if c["name"] == name))
    assert "none_counted" not in " ".join(told)


def test_a_number_and_an_empty_cell_are_not_the_same() -> None:
    assert not none_counted._same_rows([(None, 5.0)], [(5.0, None)])
    assert none_counted._same_rows([(None, 5.0)], [(None, 5.0)])


@pytest.mark.parametrize("group", ["s.id, s.area", "s.area, s.id", "s.id"])
def test_the_records_own_key_settles_a_shared_place(group: str) -> None:
    """A has two sales, B one, C none. The first two are right, and B stands before C."""
    sales = SALES.format("('A','open'), ('A','open'), ('B','open')")
    rank = f"SELECT s.id FROM shop s LEFT JOIN sale o ON o.shop = s.id GROUP BY {group} ORDER BY "
    assert _hint(rank + "COUNT(*) DESC, s.id LIMIT 2", *SHOPS, sales) == ""
    # From the other end C comes before B, and that is wrong.
    assert "COUNT(o.shop)" in _hint(rank + "COUNT(*) DESC, s.id DESC LIMIT 2", *SHOPS, sales)


def test_the_key_settles_nothing_when_a_record_has_several_rows() -> None:
    sales = SALES.format("('A','open'), ('A','open'), ('B','open'), ('B','shut')")
    rank = ("SELECT s.id, o.state FROM shop s LEFT JOIN sale o ON o.shop = s.id "
            "GROUP BY s.id, o.state ORDER BY COUNT(*) DESC, s.id LIMIT 2")
    assert "COUNT(o.shop)" in _hint(rank, *SHOPS, sales)


def test_a_count_hidden_in_a_large_sum_is_seen() -> None:
    """40,000,000,015 is served for 40,000,000,010 when only nine digits are compared."""
    facts = ("CREATE TABLE shop AS SELECT * FROM (VALUES ('A'), ('B')) t(id)",
             "CREATE TABLE sale AS SELECT * FROM (VALUES ('A', 2e10), ('A', 2e10)) t(shop, eur)")
    sql = "SELECT SUM(o.eur) + 5 * COUNT(*) AS total FROM shop s LEFT JOIN sale o ON o.shop = s.id"
    assert "COUNT(o.shop)" in _hint(sql, *facts)


def test_a_double_sum_added_up_in_another_order_is_the_same() -> None:
    """300,000 sales of 1,000 shops, and one shop without a sale, which HAVING leaves out."""
    con = duckdb.connect()
    con.execute("CREATE TABLE shop AS SELECT range AS id FROM range(1001)")
    con.execute("CREATE TABLE sale AS SELECT range % 1000 AS shop, "
                "(hash(range) % 10000000) / 97.0 AS eur FROM range(300000)")
    turn, sums = [0], []

    def run(sql: str) -> list[tuple[Any, ...]]:
        turn[0] += 1
        con.execute("CREATE OR REPLACE TABLE sale AS SELECT * FROM sale "
                    f"ORDER BY hash(eur + {turn[0]})")
        rows = con.execute(sql).fetchall()
        if "SUM" in sql and "HAVING" in sql and len(rows) == 1000:
            sums.append(sorted(rows))
        return rows

    told = none_counted.hint(
        "SELECT s.id, SUM(o.eur) AS eur FROM shop s LEFT JOIN sale o ON o.shop = s.id "
        "GROUP BY s.id HAVING COUNT(*) > 1", "duckdb", run)
    con.close()
    assert len(sums) == 2 and sums[0] != sums[1], "the two sums must differ in their last digits"
    assert told == ""


@pytest.mark.parametrize("remembered", [False, True])
def test_a_remembered_statement_does_not_use_up_the_advice(
    lake: tuple[Path, set[str]], monkeypatch: pytest.MonkeyPatch, remembered: bool
) -> None:
    """The model's own first statement gets the advice, also when a kept one was refused."""
    kept = ("run", EACH["sql"]) if remembered else ("", None)
    monkeypatch.setattr(learned_memory, "exact_action", lambda *_a, **_k: kept)
    wrong = EACH["sql"] + " ORDER BY 1"
    env, told = _ask(lake, wrong, mend=wrong.replace("COUNT(*)", "COUNT(o.order_id)"))
    assert any("none_counted" in t for t in told)
    assert env["abstained"] is False, env["text"]
    assert ("Boron", 0) in [tuple(r.values()) for r in env["rows"]]
    assert "Boron: 1" not in env["text"]


def test_the_prompt_keeps_the_star_for_a_table_that_only_lends_a_name() -> None:
    assert "only lends a name, count the first table's rows with COUNT(*)" in system_prompt()

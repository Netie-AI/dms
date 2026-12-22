"""HARNESS-SHAPE-01: a shape mismatch goes back to the model before it is refused.

E10 and E12 still judge the served rows. Two changes around them: one matching
record is not "a total instead of a breakdown", and the model is told once when
its result would be refused, so it can write the rows the question asks for.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_core.ov_chat import OvCallError
from dms_executor.envelope import _should_demote_shape_mismatch, assert_envelope_valid
from dms_executor.plain_path import run_plain
from test_plain_path_01 import Script, _answer, _quantities, _use


def _db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("create table stock (sku text, name text, qty integer)")
    con.execute("insert into stock values ('A', 'Alpha', 10), ('B', 'Beta', 4)")
    con.commit()
    con.close()


def _run(tmp_path: Path, question: str, sqls: list[str], final: str, figures: tuple = ()):
    db = tmp_path / "t.sqlite"
    _db(db)
    told: list[str] = []
    queue = list(sqls)

    def _step(messages: list[dict[str, Any]]) -> dict[str, Any]:
        if script.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities(list(figures))
        last = messages[-1]
        if last.get("role") == "tool":
            told.append(str(last.get("content") or ""))
        if queue and script.calls[-1]["tools"] != ["return_answer"]:
            return _use("run_sql", {"sql": queue.pop(0)}, f"c{len(queue)}")
        return _answer(final, figures)

    script = Script([_step])
    result = run_plain(question, warehouse=db, grantable={"stock"}, dialect="sqlite", chat=script)
    assert_envelope_valid(result["envelope"])
    return result, told


@pytest.mark.parametrize(
    ("question", "sql", "demote"),
    [
        ("List the items over 5", "select name from stock where qty > 5", False),
        ("Which items are low?", "select name from stock where qty < 5", False),
        ("List every record", "select sum(qty) as qty from stock", True),
        ("List every record", "select name from stock", True),
        ("top 3 items by qty", "select name from stock order by qty desc limit 1", True),
        ("top 3 items over 9", "select name from stock where qty > 9 limit 3", False),
        ("List every item", "select name from stock order by qty desc limit 1", True),
        (
            "List qty per sku",
            "select t.q from (select sum(qty) as q from stock) t",
            True,
        ),
    ],
)
def test_one_matching_record_is_not_a_collapsed_total(
    question: str, sql: str, demote: bool
) -> None:
    rows = [{"name": "Alpha"}]
    assert _should_demote_shape_mismatch(question=question, sql=sql, rows=rows) is demote


def test_a_list_that_has_one_match_is_served(tmp_path: Path) -> None:
    result, _ = _run(
        tmp_path,
        "List the items with more than 5 units",
        ["select name from stock where qty > 5"],
        "Alpha",
    )
    assert result["abstained"] is False, result.get("text")
    assert result["rows"] == [{"name": "Alpha"}]
    assert "Alpha" in result["text"]


def test_a_collapsed_breakdown_is_sent_back_once(tmp_path: Path) -> None:
    result, told = _run(
        tmp_path,
        "Show the units for each sku",
        [
            "select sum(qty) as qty from stock",
            "select sku, sum(qty) as qty from stock group by sku order by sku",
        ],
        "A has 10 and B has 4",
        (10, 4),
    )
    assert any("result_shape:" in item for item in told)
    assert result["abstained"] is False, result.get("text")
    assert result["rows"] == [{"sku": "A", "qty": 10}, {"sku": "B", "qty": 4}]
    assert "A has 10 and B has 4" in result["text"]


def test_a_ranking_for_one_total_is_sent_back_once(tmp_path: Path) -> None:
    result, told = _run(
        tmp_path,
        "How many units in total?",
        [
            "select sku, sum(qty) as qty from stock group by sku",
            "select sum(qty) as qty from stock",
        ],
        "14 units",
        (14,),
    )
    assert any("result_shape:" in item or "projection:" in item for item in told)
    assert result["abstained"] is False, result.get("text")
    assert result["rows"] == [{"qty": 14}]
    assert "14 units" in result["text"]


def test_the_same_shape_again_is_still_refused(tmp_path: Path) -> None:
    result, told = _run(
        tmp_path,
        "Show the units for each sku",
        [
            "select sum(qty) as qty from stock",
            "select sum(qty) as total from stock",
        ],
        "14 units",
        (14,),
    )
    assert sum("result_shape:" in item for item in told) == 1
    assert result["abstained"] is True
    assert result["rows"] == []
    assert "single total" in result["text"]


@pytest.mark.parametrize(("failures", "served"), [(1, True), (2, False)])
def test_one_empty_reply_from_the_model_is_tried_again(
    tmp_path: Path, failures: int, served: bool
) -> None:
    """A transient 5xx is retried once. A second one is the answer: abstain."""
    db = tmp_path / "t.sqlite"
    _db(db)
    calls = {"n": 0}

    def _chat(messages: list[dict[str, Any]], *, tools: Any = None, timeout: float = 0) -> Any:
        calls["n"] += 1
        if calls["n"] <= failures:
            raise OvCallError("ov_unreachable_502", status=502)
        return inner(messages, tools=tools, timeout=timeout)

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        if inner.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([])
        if len(inner.calls) == 1:
            return _use("run_sql", {"sql": "select name from stock where qty > 5"}, "1")
        return _answer("Alpha", ())

    inner = Script([_step])
    result = run_plain(
        "List the items with more than 5 units",
        warehouse=db,
        grantable={"stock"},
        dialect="sqlite",
        chat=_chat,
    )
    if served:
        assert result["abstained"] is False, result.get("text")
        assert result["rows"] == [{"name": "Alpha"}]
        assert "Alpha" in result["text"]
    else:
        assert calls["n"] == 2
        assert result.get("fall_through") or result["abstained"] is True
        assert not result.get("rows")

"""PLAIN-DOOR-GUARDS-01: the plain path runs the checks every other model-SQL door runs.

With ``DMS_PLAIN_PATH=1`` the plain path answers the ask before any other door, and
its only SQL gates were the read-only grant check and rule 16. So it served, under
``AI_SQL_RAN`` with ``abstained=False``, the figures the other doors refuse:

- dms#876: a string filter that matches no stored value (a confident 0), and an
  exclusion that removes no row (an inflated total);
- dms#531: a total the statement multiplied by reading its own rows twice (ROLLUP);
- dms#894: a GROUP BY or COUNT(DISTINCT) split by several spellings of one value;
- dms#892 (plain part): a literal that differs from one stored value only by case or
  separators, or a LIKE that differs only by case, served as 0 or as the whole table;
- dms#508 (E14): the builder withheld a figure its row does not hold, and the plain
  path put the model's text and ``AI_SQL_RAN`` back over the withheld envelope.

Every case posts ``POST /v1/chat/ask`` through the F-TBD-110 route rig
(``test_impossible_filter_zero_01._ask``, which runs ``assert_envelope_valid``) and
asserts the badge, the rendered text, the rows, the values and ``sql_used`` (CLAUDE.md
rules 10 and 10a). The model is scripted: ``plain_path.ov_chat`` runs the planted SQL
through ``run_sql``, and its answer is composed from the rows the harness returned.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import pytest
from test_impossible_filter_zero_01 import _ask
from test_value_variant_split_01 import _dirty

Compose = Callable[[list[dict[str, Any]]], str]
_ROWS = re.compile(r"<rows>\n(.*?)\n</rows>", re.S)


class _Model:
    """A scripted plain-path model.

    In the tool loop it runs the next planted statement with ``run_sql``; when none is
    left it stops with ``return_answer`` (it gives up). Asked to compose, it states
    ``compose(rows)`` over the rows the harness last returned, declares the figures it
    wrote, and answers a ``list_quantities`` check (PLAIN-FIGURE-WORDS-01, #919) with
    those same figures. Where that check is not offered, the extra field is unused.
    """

    def __init__(self, sql: list[str], compose: Compose) -> None:
        self.sql = list(sql)
        self.compose = compose
        self.ran: list[str] = []
        self.calls = 0
        self.stated: list[float] = []

    def __call__(
        self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]], timeout: float
    ) -> dict[str, Any]:
        _ = timeout
        self.calls += 1
        names = [_tool_name(tool) for tool in tools]
        if "run_sql" in names:
            if self.sql:
                sql = self.sql.pop(0)
                self.ran.append(sql)
                return _use("run_sql", {"sql": sql}, f"t{self.calls}")
            return _answer("I could not answer that from the data.")
        if names == ["list_quantities"]:
            return _use("list_quantities", {"quantities": self.stated}, f"q{self.calls}")
        text = self.compose(_last_rows(messages))
        self.stated = _figures(text)
        return _answer(text, self.stated)


def _tool_name(tool: dict[str, Any]) -> str:
    """A tool's name in the Anthropic shape or the OpenAI function shape."""
    return str(tool.get("name") or tool["function"]["name"])


def _use(name: str, args: dict[str, Any], tool_id: str) -> dict[str, Any]:
    """One tool call in the OpenAI wire shape, which the plain path reads (#978)."""
    call = {
        "id": tool_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }
    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": None, "tool_calls": [call]},
                "finish_reason": "tool_calls",
            }
        ],
        "cost_usd": 0.0,
    }


def _answer(text: str, figures: list[float] | None = None) -> dict[str, Any]:
    return _use(
        "return_answer",
        {
            "direct_answer": text,
            "explanation": "none",
            "chart_hint": "none",
            "caveats": "none",
            "figures": list(figures or []),
        },
        "ans",
    )


def _figures(text: str) -> list[float]:
    """The figures the scripted text states in digits, as the model declares them."""
    from dms_core.pii import NUMBER_LITERAL

    return [float(m.group(0).replace(",", "")) for m in NUMBER_LITERAL.finditer(text)]


def _last_rows(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for message in reversed(messages):
        content = message.get("content")
        if isinstance(content, str):
            found = _ROWS.search(content)
            if found:
                loaded = json.loads(found.group(1).replace("&lt;", "<").replace("&gt;", ">"))
                return [dict(row) for row in loaded]
    raise AssertionError("compose without rows")


def _plain(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    question: str,
    sql: list[str],
    compose: Compose,
    dirty: bool = False,
) -> Any:
    from dms_executor import plain_path

    monkeypatch.setenv("DMS_PLAIN_PATH", "1")
    plain_path.reset_cache()
    model = _Model(sql, compose)
    monkeypatch.setattr(plain_path, "ov_chat", model)
    try:
        asked = _ask(
            monkeypatch,
            tmp_path,
            asked=question,
            planted=list(sql),
            before=_dirty if dirty else None,
        )
    finally:
        plain_path.reset_cache()
    # The plain path answered: no Cortex door ran a statement.
    assert asked.executed == [], asked.executed
    asked.model = model
    return asked


def _rows(db: Path, sql: str) -> list[dict[str, Any]]:
    con = duckdb.connect(str(db), read_only=True)
    try:
        cur = con.execute(sql)
        cols = [str(c[0]) for c in cur.description or []]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    finally:
        con.close()


def _withheld(env: dict[str, Any], gap: str) -> str:
    """The plain abstain: no badge, no rows, no values, the named gap in assumptions."""
    assert env["abstained"] is True, (env.get("badge"), env.get("rows"), env.get("text"))
    assert env["badge"] == "ABSTAIN", env["badge"]
    assert env["rows"] == [] and env["values"] == []
    assert not env.get("drillthrough_token")
    stamps = [str(a) for a in env.get("assumptions") or []]
    named = [a for a in stamps if a.startswith(f"{gap}:")]
    assert named, stamps
    return str(env.get("text") or "")


def _served(env: dict[str, Any]) -> str:
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "AI_SQL_RAN", env["badge"]
    assert env["values"], env
    return str(env.get("text") or "")


# -- control: a correct answer is still served, unchanged ----------------------------

_DHL_Q = "How many shipments went with DHL?"
_DHL_MISS = "SELECT COUNT(*) AS n FROM shipments WHERE UPPER(carrier) = 'DHL'"
_DHL_STORED = "SELECT COUNT(*) AS n FROM shipments WHERE carrier = 'DHL MY'"


def _there_are(rows: list[dict[str, Any]]) -> str:
    return f"There are {rows[0]['n']} shipments."


_BY_DEST = (
    "SELECT destination_location_id, SUM(quantity_kg) AS total_kg FROM shipments "
    "GROUP BY destination_location_id ORDER BY destination_location_id"
)


def test_control_a_correct_answer_is_still_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = _plain(
        monkeypatch,
        tmp_path,
        question=_DHL_Q,
        sql=[_DHL_STORED],
        compose=_there_are,
    )
    truth = _rows(asked.db, _DHL_STORED)
    text = _served(asked.env)
    assert asked.env["rows"] == truth
    assert text == f"There are {truth[0]['n']} shipments.", text
    assert asked.env["sql_used"] == _DHL_STORED
    assert not any(
        str(a).startswith(("value_normalised:", "value_not_found:", "value_split:"))
        for a in asked.env.get("assumptions") or []
    )
    assert asked.model.ran == [_DHL_STORED]


def test_control_a_correct_breakdown_is_still_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = _plain(
        monkeypatch,
        tmp_path,
        question="What is the shipped weight per destination?",
        sql=[_BY_DEST],
        compose=lambda rows: (
            f"destination_location_id={rows[0]['destination_location_id']}, "
            f"total_kg={rows[0]['total_kg']}"
        ),
    )
    rows = _rows(asked.db, _BY_DEST)
    text = _served(asked.env)
    assert asked.env["rows"] == rows
    # A whole figure reads as 348, not 348.0 (CURRENCY-TOTALS-01).
    assert f"total_kg={rows[0]['total_kg']:g}" in text, text


# -- dms#876: a filter value no row holds, an exclusion that removes nothing -----------


def test_876_a_filter_value_no_row_holds_is_not_served_as_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = _plain(monkeypatch, tmp_path, question=_DHL_Q, sql=[_DHL_MISS], compose=_there_are)
    assert _rows(asked.db, _DHL_MISS) == [{"n": 0}]  # the confident 0 main served
    text = _withheld(asked.env, "value_not_found")
    stamp = next(a for a in asked.env["assumptions"] if a.startswith("value_not_found:"))
    assert "shipments.carrier" in stamp and "DHL MY" in stamp, stamp
    assert "There are 0" not in text and "0 shipments" not in text, text
    assert asked.env.get("sql_used") is None


def test_876_an_exclusion_that_removes_no_row_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE status <> 'Voided'"
    asked = _plain(
        monkeypatch,
        tmp_path,
        question="How many shipments were not voided?",
        sql=[sql],
        compose=_there_are,
    )
    whole = _rows(asked.db, sql)[0]["n"]
    assert whole == _rows(asked.db, "SELECT COUNT(*) AS n FROM shipments")[0]["n"]
    text = _withheld(asked.env, "value_not_found")
    stamp = next(a for a in asked.env["assumptions"] if a.startswith("value_not_found:"))
    assert "removes no row" in stamp, stamp
    assert str(whole) not in text, text


def test_876_the_repair_with_the_stored_value_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The refusal is the run_sql tool error: the model's one retry fixes the value."""
    asked = _plain(
        monkeypatch,
        tmp_path,
        question=_DHL_Q,
        sql=[_DHL_MISS, _DHL_STORED],
        compose=_there_are,
    )
    truth = _rows(asked.db, _DHL_STORED)[0]["n"]
    assert truth > 0
    text = _served(asked.env)
    assert asked.env["rows"] == [{"n": truth}]
    assert f"There are {truth} shipments." in text, text
    assert "'DHL MY'" in str(asked.env["sql_used"])


# -- dms#894: a group split by spellings of one value ---------------------------------

_BY_STATUS = "SELECT status, COUNT(*) AS n FROM shipments GROUP BY status ORDER BY n DESC"


def test_894_a_group_split_by_spellings_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = _plain(
        monkeypatch,
        tmp_path,
        question="How many shipments are there per status?",
        sql=[_BY_STATUS],
        compose=lambda _rows: "The shipments per status are in the table below.",
        dirty=True,
    )
    split = {r["status"] for r in _rows(asked.db, _BY_STATUS)}
    assert {"DELIVERED", "delivered", "delivered "} <= split
    _withheld(asked.env, "value_split")
    stamp = next(a for a in asked.env["assumptions"] if a.startswith("value_split:"))
    assert "shipments.status" in stamp, stamp


def test_894_a_distinct_count_inflated_by_spellings_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = "SELECT COUNT(DISTINCT status) AS n FROM shipments"
    asked = _plain(
        monkeypatch,
        tmp_path,
        question="How many different shipment statuses are there?",
        sql=[sql],
        compose=lambda rows: f"There are {rows[0]['n']} statuses.",
        dirty=True,
    )
    inflated = _rows(asked.db, sql)[0]["n"]
    assert inflated == 6  # four statuses counted as six
    text = _withheld(asked.env, "value_split")
    assert f"There are {inflated}" not in text, text


# -- dms#531: a total the statement multiplied by rereading its rows ------------------

_ROLLUP = (
    "SELECT SUM(t) AS total FROM ("
    "SELECT status, COUNT(*) AS t FROM shipments GROUP BY ROLLUP(status))"
)


def test_531_a_total_a_rollup_doubled_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = _plain(
        monkeypatch,
        tmp_path,
        question="What is the total number of shipments?",
        sql=[_ROLLUP],
        compose=lambda rows: f"The total is {rows[0]['total']}.",
    )
    true = _rows(asked.db, "SELECT COUNT(*) AS n FROM shipments")[0]["n"]
    doubled = _rows(asked.db, _ROLLUP)[0]["total"]
    assert doubled == 2 * true  # what main served
    text = _withheld(asked.env, "repeated_input")
    assert str(doubled) not in text, text
    assert asked.env.get("sql_used") is None


# -- dms#892 (plain part): a literal in another case or separator spelling ------------


def test_892_a_value_in_another_case_is_read_as_the_stored_value_and_rerun(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE status <> 'cancelled'"
    asked = _plain(
        monkeypatch,
        tmp_path,
        question="How many shipments are not cancelled?",
        sql=[sql],
        compose=_there_are,
    )
    inflated = _rows(asked.db, sql)[0]["n"]
    truth = _rows(asked.db, "SELECT COUNT(*) AS n FROM shipments WHERE status <> 'CANCELLED'")
    assert inflated > truth[0]["n"]  # main served the un-excluded count
    text = _served(asked.env)
    # The rewritten statement is the one that ran and the one the rows came from.
    assert asked.env["rows"] == truth
    assert "'CANCELLED'" in str(asked.env["sql_used"]), asked.env["sql_used"]
    assert f"There are {truth[0]['n']} shipments." in text, text
    assert f"There are {inflated}" not in text, text
    assert "I read 'cancelled' as CANCELLED, the value stored in shipments.status." in text
    stamps = asked.env["assumptions"]
    assert "value_normalised:shipments.status:cancelled->CANCELLED" in stamps, stamps


def test_892_a_like_in_another_case_is_read_without_case_and_rerun(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE status LIKE '%transit%'"
    asked = _plain(
        monkeypatch,
        tmp_path,
        question="How many shipments are in transit?",
        sql=[sql],
        compose=_there_are,
    )
    assert _rows(asked.db, sql) == [{"n": 0}]  # the confident 0 main served
    truth = _rows(asked.db, "SELECT COUNT(*) AS n FROM shipments WHERE status = 'IN_TRANSIT'")
    assert truth[0]["n"] > 0
    text = _served(asked.env)
    assert asked.env["rows"] == truth
    assert "ILIKE" in str(asked.env["sql_used"]).upper(), asked.env["sql_used"]
    assert f"There are {truth[0]['n']} shipments." in text, text
    assert "There are 0" not in text, text
    assert "without regard to case; it matches only IN_TRANSIT" in text, text


def test_892_a_read_statement_takes_the_door_check_again_before_it_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The read statement is not the one checked: the door's check sees it, and a
    refusal there means nothing runs and nothing is served."""
    from dms_executor import plain_path

    written = "SELECT COUNT(*) AS n FROM shipments WHERE status <> 'cancelled'"
    real = plain_path._check
    seen: list[str] = []

    def _check(state: Any, sql: str) -> tuple[str | None, list[str]]:
        seen.append(sql)
        if "'CANCELLED'" in sql:
            return "unverified_join:recheck", []
        return real(state, sql)

    monkeypatch.setattr(plain_path, "_check", _check)
    asked = _plain(
        monkeypatch,
        tmp_path,
        question="How many shipments are not cancelled?",
        sql=[written],
        compose=_there_are,
    )
    assert seen[0] == written and "'CANCELLED'" in seen[1], seen
    text = _withheld(asked.env, "unverified_join")
    assert "There are" not in text, text
    assert asked.env.get("sql_used") is None


# -- dms#508 (E14): a demote the builder made stays made -------------------------------


def _swapped(rows: list[dict[str, Any]]) -> str:
    """The first destination stated with the second destination's figure."""
    first, second = rows[0], rows[1]
    return (
        f"destination_location_id={first['destination_location_id']}, total_kg={second['total_kg']}"
    )


def test_508_a_figure_the_builder_withheld_is_not_put_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = _plain(
        monkeypatch,
        tmp_path,
        question="What is the shipped weight per destination?",
        sql=[_BY_DEST],
        compose=_swapped,
    )
    rows = _rows(asked.db, _BY_DEST)
    assert rows[0]["total_kg"] != rows[1]["total_kg"]
    env = asked.env
    assert env["abstained"] is True, (env.get("badge"), env.get("text"))
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    text = str(env.get("text") or "")
    assert "does not match the query result" in text, text
    assert str(rows[1]["total_kg"]) not in text, text
    assert any("(E14 b:" in str(a) for a in env.get("assumptions") or []), env["assumptions"]

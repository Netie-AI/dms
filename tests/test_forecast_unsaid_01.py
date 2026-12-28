"""Forecast in the chat, last repair 2 (DMS_ML_STUDIO=1 and DMS_STUDIO_WORKFLOWS=1).

The model leaves the ``forecast`` field out twice, with the very same call or with one
that differs by a space. It is told once; the second call runs and its rows decide. An
ordinary answer is served under one plain line that says the AI did not say whether it
looks ahead. Flags off: no line, and the first call runs.

Every case goes through ``POST /v1/chat/ask`` with a scripted model, on the plain path,
on a daily copy and on a live source. Invented data only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from dms_executor import forecast_ask, plain_path
from onto_rig import _call
from test_forecast_in_chat_01 import _Forecaster, _flags
from test_forecast_last_repair_01 import TOTAL, TOTAL_SQL, _connected, _desk


class _Same(_Forecaster):
    """Leaves the field out of every run_sql; ``spaced`` adds one space each time."""

    def __init__(self, sql: str, *, spaced: bool = False) -> None:
        super().__init__(None, sql=sql)
        self.spaced = spaced
        self.calls: list[str] = []
        self.replies: list[str] = []

    def __call__(self, messages: list[dict[str, Any]], *, tools: Any = None, **kw: Any) -> Any:
        names = {t["function"]["name"] for t in tools or []}
        if "return_answer" in names or "list_quantities" in names:
            return super().__call__(messages, tools=tools, **kw)
        self.replies = [str(m.get("content")) for m in messages if m.get("role") == "tool"]
        sql = self.sql + (" " * (len(self.calls) + 1) if self.spaced else "")
        args = {"sql": sql, "answers_question": True}
        self.calls.append(json.dumps(args, sort_keys=True))
        return _call("run_sql", args)


ASKED_TOTAL = "What is total revenue?"
LINE = "The AI did not say whether this looks ahead. The figures come straight from the query."


def _ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, model: _Same
) -> dict[str, Any]:
    if where == "plain":
        desk = _desk(tmp_path, monkeypatch, sql=TOTAL_SQL)
        monkeypatch.setattr(plain_path, "_guarded_ov", lambda: model)
        return desk.ask(ASKED_TOTAL)
    space = _connected(tmp_path, monkeypatch, where, model)
    model.sql = f"SELECT SUM(amount) AS total_revenue FROM {space.table}"
    env = space.ask(ASKED_TOTAL)
    assert space.ran, "the ask did not go the connected way"
    return env


@pytest.mark.parametrize("spaced", [False, True], ids=["same_call", "one_space_more"])
@pytest.mark.parametrize("where", ["plain", "daily", "live"])
def test_the_field_left_out_twice_runs_the_second_call_under_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, spaced: bool
) -> None:
    _flags(monkeypatch)
    model = _Same(TOTAL_SQL, spaced=spaced)
    env = _ask(tmp_path, monkeypatch, where, model)
    assert len(model.calls) == 2
    assert (model.calls[0] == model.calls[1]) is not spaced
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["rows"] == [{"total_revenue": pytest.approx(TOTAL)}]
    first, _, rest = env["text"].partition("\n\n")
    assert first == LINE == forecast_ask.UNSAID_LINE
    assert f"{TOTAL:,.2f}" in rest
    assert forecast_ask.UNFILLED_REASON in env["assumptions"]
    # Told once: the reply the model read is the one telling it to fill the field.
    assert model.replies == [forecast_ask.UNFILLED_REPLY]


def test_a_field_filled_the_first_time_has_no_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    desk = _desk(tmp_path, monkeypatch, declare={"future_months": False}, sql=TOTAL_SQL)
    env = desk.ask(ASKED_TOTAL)
    assert env["abstained"] is False
    assert env["rows"] == [{"total_revenue": pytest.approx(TOTAL)}]
    assert LINE not in env["text"]
    assert f"{TOTAL:,.2f}" in env["text"]


@pytest.mark.parametrize("where", ["plain", "daily", "live"])
def test_flags_off_the_same_call_answers_with_no_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    _flags(monkeypatch, ml=False, workflows=False)
    model = _Same(TOTAL_SQL)
    env = _ask(tmp_path, monkeypatch, where, model)
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["rows"] == [{"total_revenue": pytest.approx(TOTAL)}]
    assert LINE not in env["text"]
    assert f"{TOTAL:,.2f}" in env["text"]
    # Off, the first call runs: nothing tells the model to fill a field.
    assert len(model.calls) == 1
    assert forecast_ask.UNFILLED_REASON not in env["assumptions"]

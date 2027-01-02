"""Round 6: bounded review loop, unanswered parts marked, as-of year, prose figures.

Invented tables only. No eval questions and no gold answers.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from dms_executor import playbook_agent as pa
from dms_executor.envelope import _all_time_year_pad, _grounded_prose_figures, orphan_money_figures

ROOT = Path(__file__).resolve().parents[1]


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ]
                }
            }
        ]
    }


def _warehouse(tmp_path: Path) -> Path:
    import duckdb

    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE ledger (region VARCHAR, rev DOUBLE)")
    con.execute("INSERT INTO ledger VALUES ('North', 1250.00), ('South', 980.00)")
    con.close()
    return db


def _run(db: Path, question: str, caller: Any) -> dict[str, Any]:
    env = pa.run_playbook(
        question,
        warehouse=db,
        grantable={"ledger"},
        dialect="duckdb",
        space_id="sp_round6",
        session_id="s",
        chat=caller,
    )
    assert env is not None
    return env


def test_repeated_sql_cannot_keep_the_loop_open(tmp_path: Path) -> None:
    db = _warehouse(tmp_path)
    calls = {"n": 0}

    def caller(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] > 20:
            raise RuntimeError("loop did not stop")
        return _call("run_sql", {"sql": "SELECT region, rev FROM ledger ORDER BY rev DESC"})

    env = _run(db, "Which regions have revenue, and how many ledger rows are there?", caller)
    assert calls["n"] <= pa.MAX_TURNS + 1
    assert "Not answered:" in env["text"]
    assert "ledger rows" in env["text"]


def test_table_name_does_not_cover_a_question_part() -> None:
    q = "Which regions have revenue, and how many ledger rows are there?"
    sql = "SELECT region, rev FROM ledger ORDER BY rev DESC"
    rows = [{"region": "North", "rev": 1250.0}]
    concern = pa._missing_question_part(q, sql, rows, "")
    assert concern is not None and "ledger rows" in concern
    both = "SELECT region, rev, COUNT(*) OVER () AS ledger_rows FROM ledger"
    rows2 = [{"region": "North", "rev": 1250.0, "ledger_rows": 2}]
    assert pa._missing_question_part(q, both, rows2, "") is None


def test_return_answer_does_not_serve_a_missing_part(tmp_path: Path) -> None:
    db = _warehouse(tmp_path)
    steps = [
        _call("run_sql", {"sql": "SELECT region, rev FROM ledger"}),
        _call("return_answer", {"text": "North 1250.00 and South 980.00."}),
    ]

    def caller(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        if steps:
            return steps.pop(0)
        return _call("run_sql", {"sql": "SELECT region, rev FROM ledger"})

    env = _run(db, "Which regions have revenue, and how many ledger rows are there?", caller)
    assert "Not answered:" in env["text"]


def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor import demo_warehouse

    monkeypatch.setattr(
        demo_warehouse, "current_engine_clock", lambda: {"engine_as_of": "2031-03-17"}
    )


def test_as_of_state_does_not_require_a_year_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    _clock(monkeypatch)
    sql = "SELECT tier, COUNT(*) AS n FROM holds GROUP BY tier"
    english = "As of 17 Mar 2031, how many lockers are reserved in each hall?"
    chinese = "当前数据截至2031年3月17日，各楼层有多少储物柜被预订？"
    assert _all_time_year_pad(english, sql) is None
    assert _all_time_year_pad(chinese, sql) is None
    assert _all_time_year_pad("sales in 2033", sql) == "2033"
    assert _all_time_year_pad("As of 17 Mar 2031, what were sales in 2033?", sql) == "2033"


def test_as_of_needs_a_cutoff_for_historical_state_and_whole_marker_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch)
    sql = "SELECT tier, COUNT(*) AS n FROM holds GROUP BY tier"
    old = "As of 17 Mar 2028, how many lockers are reserved?"
    cutoff = "SELECT tier FROM holds WHERE started < DATE '2029-01-01'"
    assert _all_time_year_pad(old, sql) == "2028"
    assert _all_time_year_pad("As of 2028, how many lockers are reserved?", sql) == "2028"
    assert _all_time_year_pad(old, cutoff) == "2028"
    assert _all_time_year_pad("As of 2028-12-31, how many lockers are reserved?", cutoff) is None
    assert _all_time_year_pad("As of March 17, 2031, how many lockers are reserved?", sql) is None
    assert _all_time_year_pad("As of March 17, 2031, what were sales during 2033?", sql) == "2033"
    assert _all_time_year_pad("截至2031年3月17日，有多少储物柜被预订？", sql) is None
    assert _all_time_year_pad(old, cutoff.replace("2029", "2030")) == "2028"
    assert _all_time_year_pad("As one snapshot 2031 locker count", sql) == "2031"
    assert _all_time_year_pad("As attached 2031 locker count", sql) == "2031"
    # "in" inside "including" and "for" inside "forecast" are not period markers.
    assert _all_time_year_pad("As of 17 Mar 2031; lockers including 2031 forecast", sql) is None
    assert _all_time_year_pad("As of 17 Mar 2031; lockers forecast 2031", sql) is None
    assert _all_time_year_pad("As of 17 Mar 2028, what were the sales in 2028?", cutoff) == "2028"


def test_prose_percent_and_rounding_match_row_figures() -> None:
    rows = [{"month": "m1", "shortfall": 731.4682, "shortfall_ratio": 0.614346}]
    text = "Shortfall 731.47, which is 61.43% of budget."
    grounded = _grounded_prose_figures(text, [], rows)
    assert orphan_money_figures(text, grounded, rows) == []

    pct = "About 61.4% of budget."
    grounded_pct = _grounded_prose_figures(pct, [], rows)
    assert orphan_money_figures(pct, grounded_pct, rows) == []

    invented = "The shortfall is 41.82% of budget."
    grounded_bad = _grounded_prose_figures(invented, [], rows)
    assert orphan_money_figures(invented, grounded_bad, rows) == [41.82]


def test_prose_percent_requires_ratio_columns_and_written_precision() -> None:
    counts = [{"lockers": 1, "reserved": 0, "weight": 18.746}]
    for text, value in [("It is 100.0%.", 100.0), ("Weight 19.0.", 19.0)]:
        grounded = _grounded_prose_figures(text, [], counts)
        assert orphan_money_figures(text, grounded, counts) == [value]
    rows = [{"lockers": 1, "reserved_ratio": 0.614346}]
    for ok in ["The ratio is 61.43 percent.", "The ratio is 61.43％."]:
        assert orphan_money_figures(ok, _grounded_prose_figures(ok, [], rows), rows) == []
    money = "The cost is $61.43."
    assert orphan_money_figures(money, _grounded_prose_figures(money, [], rows), rows) == [61.43]
    mixed = "The ratio is 61.43% and the cost is $61.43."
    both = _grounded_prose_figures(mixed, [], rows)
    assert orphan_money_figures(mixed, both, rows) == [61.43, 61.43]

    stored = [{"reserved_pct": 0.75}]
    double = "The share is 75.0%."
    stored_grounded = _grounded_prose_figures(double, [], stored)
    assert orphan_money_figures(double, stored_grounded, stored) == [75.0]
    half = "Weight 18.75."
    half_rows = [{"weight": 18.745}]
    half_grounded = _grounded_prose_figures(half, [], half_rows)
    assert orphan_money_figures(half, half_grounded, half_rows) == []


def test_table_names_count_for_whole_table_queries() -> None:
    q = "How many refunds? Which customers complained?"
    sql = "SELECT COUNT(*) AS n FROM refunds ORDER BY n DESC"
    assert pa._missing_parts(q, sql, [{"n": 3}], "3.") == ["Which customers complained"]
    joined = "SELECT COUNT(*) AS n, refunds.room FROM refunds JOIN corridors ON 1 = 1 ORDER BY n"
    evidence = pa._table_evidence(joined).lower()
    assert "refunds" in evidence and "corridors" not in evidence
    ordered = pa._table_evidence(
        "SELECT room FROM lockers ORDER BY refund_amount DESC, room"
    ).lower()
    assert "refund_amount" not in ordered
    assert pa._table_evidence("SELECT * FROM refunds") == "SELECT * FROM refunds"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT room FROM refunds, corridors",
        "SELECT room FROM `refunds` NATURAL JOIN `corridors`",
        "SELECT room FROM [refunds] LEFT OUTER JOIN [corridors] ON 1 = 1",
    ],
)
def test_table_name_stripping_handles_comma_joins_and_quotes(sql: str) -> None:
    evidence = pa._table_evidence(sql).lower()
    assert "refunds" not in evidence and "corridors" not in evidence
    assert "room" in evidence


def test_exit_still_refuses_semantic_problem_after_partial_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _warehouse(tmp_path)
    calls = {"n": 0}

    def caller(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("run_sql", {"sql": "SELECT region, rev FROM ledger"})
        return _call("return_answer", {"text": "North 1250.00 and South 980.00."})

    finished = {"exit": False}
    original_sentence = pa._rows_sentence

    def rows_sentence(rows: list[dict[str, Any]], cols: list[str]) -> str:
        if calls["n"] >= pa.MAX_TURNS:
            finished["exit"] = True
        return original_sentence(rows, cols)

    monkeypatch.setattr(pa, "_rows_sentence", rows_sentence)
    monkeypatch.setattr(
        pa,
        "_semantic_concern",
        lambda question, sql, rows: "shape_mismatch: test problem" if finished["exit"] else None,
    )
    env = _run(db, "Which regions have revenue, and how many ledger rows are there?", caller)
    assert env["abstained"] is True
    assert finished["exit"]


def test_markers_keep_apostrophes_in_missing_parts() -> None:
    marked = pa._mark_unanswered(
        "Which regions have revenue? What is the customer's portal usage?",
        "SELECT region, rev FROM ledger",
        [{"region": "North", "rev": 1250.0}],
        "North 1250.00.",
    )
    assert "customer's portal usage" in marked


def _reply(text: str) -> dict[str, Any]:
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


@pytest.mark.parametrize("pooled", [False, True])
def test_text_reply_serves_only_one_earlier_result_with_its_provenance(
    tmp_path: Path, pooled: bool
) -> None:
    db = _warehouse(tmp_path)
    answer = (
        "North revenue is 1250.00 and South revenue is 980.00."
        if pooled
        else "North revenue is 1250.00."
    )
    first = "SELECT region, rev FROM ledger WHERE region = 'North'"
    steps = (
        [
            _call("run_sql", {"sql": first}),
            _call("run_sql", {"sql": "SELECT region, rev FROM ledger WHERE region = 'South'"}),
            _reply(answer),
        ]
        if pooled
        else [
            _call("run_sql", {"sql": first}),
            _call("run_sql", {"sql": "SELECT region FROM ledger ORDER BY region"}),
            _reply(answer),
        ]
    )

    def caller(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        if steps:
            return steps.pop(0)
        return _reply("")

    env = _run(db, "What is the revenue?", caller)
    if pooled:
        assert env["text"] != answer
        assert not ("1250.00" in env["text"] and "980.00" in env["text"])
    else:
        assert env["text"] == answer
        assert env["sql_used"] == first
        assert env["rows"] == [{"region": "North", "rev": 1250.0}]


def _shim() -> Any:
    shim_path = ROOT / "tools" / "cli_shim" / "server.py"
    spec = importlib.util.spec_from_file_location("cli_shim_server_r6", shim_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_shim_passes_full_model_names_and_rejects_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    shim = _shim()
    monkeypatch.setenv("DMS_SHIM_MODEL", "claude-sonnet-5-6")
    assert shim.pick_model("claude-opus-5-6") == "claude-opus-5-6"
    assert shim.pick_model("opus") == "opus"
    assert shim.pick_model("claude") == "claude-sonnet-5-6"
    assert shim.model_recognised("claude-opus-5-6")
    assert not shim.model_recognised("gpt-4o")
    status, payload, _ = shim.handle_chat(
        {"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
        None,
    )
    assert status == 400
    assert payload is not None and "unrecognised model" in payload["error"]["message"]

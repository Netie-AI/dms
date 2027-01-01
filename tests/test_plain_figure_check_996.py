"""PLAIN-CHECK-SILENT-01 (#996): figures that the rows back are not refused.

On the founder's demo a count ran the right SQL and was dropped as
``figure_not_in_rows`` because the check call could not run. BIRD refusals
were the same code for an average, a percentage, and a one-cell aggregate.

The check compares with rounding, grouping, and percent-vs-fraction. When it
fails, the executed rows are shown with a sentence whose figures come from
the cells. A number the rows do not support is still not served.

Every answer-path case is asserted on POST /v1/chat/ask (rules 10, 10a).
The model is scripted; no provider is called.
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from dms_api.app import create_app
from dms_api.settings import get_settings
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_figures import (
    CHECK_UNAVAILABLE,
    figure_supported,
    format_figures,
    missing_prompts,
    narrative_from_rows,
    numbers_backed,
    refusal_text,
    row_figures,
)
from dms_executor.plain_path import run_plain
from fastapi.testclient import TestClient
from test_plain_figure_words_01 import (
    _ask,
    _model,
    _offered,
    _quantities,
    _reason,
)
from test_plain_path_01 import Script, _answer, _use

_COUNT_SQL = "SELECT 8 AS discontinued_count FROM suppliers WHERE supplier_id = 'SUP-01'"
_UNCHECKED = "These figures come straight from the query. The wording check did not run."


def _assert_check_unavailable_shown(body: dict[str, Any]) -> None:
    """The #996 envelope: rows served, the check failure said, no model prose."""
    text = body["text"]
    assert body["badge"] == "AI_SQL_RAN", text
    assert body["abstained"] is False
    assert body["rows"] == [{"discontinued_count": 8}]
    assert text.startswith(_UNCHECKED), text
    assert "did not give it" not in text
    assert "not in the query result" not in text
    # The model wrote "There are 8 discontinued products, about a dozen
    # suppliers." The check never read it, so none of it is served.
    assert "dozen" not in text
    assert "discontinued products" not in text
    # The one figure served is the executed cell.
    assert "Discontinued count: 8." in text


def test_check_call_error_says_the_figures_were_not_checked_and_logs_the_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """#996 cause 2: list_quantities raised OvCallError ov_http_400."""
    import logging

    from dms_core.ov_chat import OvCallError

    script = _model(
        [
            _answer(
                "There are {f1} discontinued products, about a dozen suppliers.", (8,)
            )
        ],
        [
            OvCallError(
                "ov_http_400", status=400, error_type="openvault_anthropic_unsupported"
            )
        ],
        sql=_COUNT_SQL,
    )
    with caplog.at_level(logging.ERROR, logger="dms_executor.plain_figures"):
        body = _ask(tmp_path, monkeypatch, script)
    _assert_check_unavailable_shown(body)
    assert "OvCallError: ov_http_400" in caplog.text
    # Fail closed: no repair turn is spent on a check that cannot run.
    assert _offered(script, "return_answer") == 1
    assert _offered(script, "list_quantities") == 1


def test_missing_prompt_file_says_the_figures_were_not_checked_and_logs_the_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """#996 cause 1: quantities.md missing from DMS_PLAIN_PROMPT_DIR."""
    import logging
    import shutil

    from dms_executor.plain_path import prompt_dir

    mounted = tmp_path / "prompts"
    shutil.copytree(prompt_dir(), mounted)
    (mounted / "quantities.md").unlink()
    monkeypatch.setenv("DMS_PLAIN_PROMPT_DIR", str(mounted))
    script = _model(
        [
            _answer(
                "There are {f1} discontinued products, about a dozen suppliers.", (8,)
            )
        ],
        [_quantities([8])],
        sql=_COUNT_SQL,
    )
    with caplog.at_level(logging.ERROR, logger="dms_executor.plain_figures"):
        body = _ask(tmp_path, monkeypatch, script)
    _assert_check_unavailable_shown(body)
    assert "FileNotFoundError" in caplog.text
    assert "quantities.md" in caplog.text
    # The check could not be built, so no check call reached the model.
    assert _offered(script, "list_quantities") == 0
    assert _offered(script, "return_answer") == 1


def test_count_from_996_is_served_with_its_rows_when_the_check_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows [{discontinued_count: 8}], figures [8], check lists [8]. Serve 8."""
    script = _model(
        [_answer("There are {f1} discontinued products.", (8,))],
        [_quantities([8])],
        sql=_COUNT_SQL,
    )
    body = _ask(tmp_path, monkeypatch, script)
    assert body["badge"] == "AI_SQL_RAN", body["text"]
    assert body["abstained"] is False
    assert body["rows"] == [{"discontinued_count": 8}]
    assert body["text"].startswith("There are 8 discontinued products."), body["text"]
    assert "could not check" not in body["text"]
    assert "not in the query result" not in body["text"]
    assert _offered(script, "return_answer") == 1


def test_an_average_with_decimals_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sql = (
        "SELECT AVG(risk_score) AS avg_height FROM suppliers "
        "WHERE supplier_id IN ('SUP-01', 'SUP-02')"
    )
    updates = (
        "UPDATE suppliers SET risk_score = 1.234 WHERE supplier_id = 'SUP-01'",
        "UPDATE suppliers SET risk_score = 1.234 WHERE supplier_id = 'SUP-02'",
    )
    script = _model(
        [_answer("The average height is {f1}.", (1.23,))],
        [_quantities([1.23])],
        sql=sql,
    )
    body = _ask(tmp_path, monkeypatch, script, updates)
    assert body["badge"] == "AI_SQL_RAN", body["text"]
    assert body["abstained"] is False
    assert "1.23" in body["text"]
    assert len(body["rows"]) == 1
    assert body["rows"][0]["avg_height"] == pytest.approx(1.234)


def test_a_percentage_of_a_fraction_in_the_rows_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sql = (
        "SELECT AVG(CASE WHEN supplier_id = 'SUP-02' THEN 1.0 ELSE 0.0 END) AS share "
        "FROM suppliers WHERE supplier_id IN ('SUP-01', 'SUP-02')"
    )
    script = _model(
        [_answer("The share is {f1}%.", (50,))],
        [_quantities([50])],
        sql=sql,
    )
    body = _ask(tmp_path, monkeypatch, script)
    assert body["badge"] == "AI_SQL_RAN", body["text"]
    assert body["abstained"] is False
    assert "50" in body["text"]
    assert "The share is 50%." in body["text"]
    assert len(body["rows"]) == 1
    assert body["rows"][0]["share"] == pytest.approx(0.5)


def test_a_single_cell_aggregate_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sql = (
        "SELECT COUNT(*) AS discontinued_count FROM suppliers "
        "WHERE supplier_id IN ('SUP-01', 'SUP-02')"
    )
    script = _model(
        [_answer("The count is {f1}.", (2,))],
        [_quantities([2])],
        sql=sql,
    )
    body = _ask(tmp_path, monkeypatch, script)
    assert body["badge"] == "AI_SQL_RAN", body["text"]
    assert body["abstained"] is False
    assert body["text"].startswith("The count is 2.")
    assert body["rows"] == [{"discontinued_count": 2}]


def test_a_hallucinated_number_is_not_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _model([_answer("The total is {f1}.", (999,))], [_quantities([999])])
    body = _ask(tmp_path, monkeypatch, script)
    assert "999" not in body["text"]
    assert "{f1}" not in body["text"]
    assert body["badge"] == "AI_SQL_RAN", body["text"]
    assert body["abstained"] is False
    assert body["rows"] == [{"lead_time_days": 2}, {"lead_time_days": 5}]
    assert "Here are the query results" not in body["text"]
    assert "2 results" in body["text"] and "lead time days: 2" in body["text"]


def test_when_recover_cannot_run_the_refusal_names_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.plain_figures as figures

    monkeypatch.setattr(figures, "recover", lambda _state: False)
    script = _model(
        [_answer("The longest lead time is five days.", (5,))],
        [RuntimeError("upstream down")],
    )
    body = _ask(tmp_path, monkeypatch, script)
    assert body["badge"] == "ABSTAIN", body["text"]
    assert body["abstained"] is True
    assert body["rows"] == []
    assert "could not check the figures" in body["text"]
    assert "not in the query result" not in body["text"]
    assert "figure_check_unavailable" in _reason(body)


def test_figure_supported_rounding_percent_and_hallucination() -> None:
    assert figure_supported(Decimal("1.23"), [Decimal("1.234")])
    assert figure_supported(Decimal("8"), [Decimal("8")])
    assert figure_supported(Decimal("50"), [Decimal("0.5")])
    assert not figure_supported(Decimal("100"), [Decimal("1")])
    assert not figure_supported(Decimal("999"), [Decimal("8")])
    assert numbers_backed("The result is 8.", [{"discontinued_count": 8}])
    money = format_figures(
        "QUICK-Stop leads with 110277.305.",
        [{"company": "QUICK-Stop", "revenue": Decimal("110277.305")}],
    )
    assert money == "QUICK-Stop leads with 110,277.31."
    assert numbers_backed(money, [{"revenue": Decimal("110277.305")}])
    assert numbers_backed("The share is 50%.", [{"share": 0.5}])
    assert not numbers_backed("The total is 999.", [{"qty": 8}])
    assert numbers_backed(
        "There were 408 orders in 1997.", [{"n": 408}], question="orders in 1997"
    )
    assert not numbers_backed(
        "There were 999 orders in 1997.", [{"n": 408}], question="orders in 1997"
    )
    assert row_figures([{"discontinued_count": 8}]) == [Decimal("8")]
    assert narrative_from_rows([{"discontinued_count": 8}]) == "Discontinued count: 8."
    assert narrative_from_rows([{"a": 1}, {"a": 2}]) == (
        "I found 2 results; the table lists all of them. The first is a: 1."
    )
    # The column names the figure; the question is never repeated around it (#1088).
    assert narrative_from_rows([{"orders_1997": 408}]) == "Orders_1997: 408."


def test_refusal_text_distinguishes_check_unavailable() -> None:
    text = refusal_text(CHECK_UNAVAILABLE)
    assert "could not check the figures" in text
    assert "not in the query result" not in text
    assert "'" not in text
    assert "\u2014" not in text


def test_missing_quantities_prompt_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_PLAIN_PROMPT_DIR", str(tmp_path))
    assert "quantities.md" in missing_prompts()


def test_missing_quantities_prompt_degrades_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_PLAIN_PROMPT_DIR", str(tmp_path))
    get_settings.cache_clear()
    client = TestClient(create_app())
    try:
        body = client.get("/health").json()
    finally:
        get_settings.cache_clear()
    assert body["status"] == "degraded"
    assert body["plain_prompts"]["ok"] is False
    assert "quantities.md" in body["plain_prompts"]["missing"]


def test_orders_in_1997_keeps_the_year_and_drops_unbacked_figures(tmp_path: Path) -> None:
    """#1007 question literals plus #996 recover: 1997 stays, 999 does not."""
    db = tmp_path / "orders.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table orders (year integer, n integer)")
    con.execute("insert into orders values (1997, 408)")
    con.commit()
    con.close()
    sql = "select n from orders where year = 1997"
    question = "How many orders were placed in 1997?"

    def _ok(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        if kept.calls[-1]["tools"] == ["list_quantities"]:
            return _quantities([408, 1997])
        if not any(call["tools"] == ["return_answer"] for call in kept.calls):
            return _use("run_sql", {"sql": sql}, "1")
        return _answer("There were {f1} orders in 1997.", (408,))

    kept = Script([_ok])
    served = run_plain(
        question,
        warehouse=db,
        grantable={"orders"},
        dialect="sqlite",
        chat=kept,
    )
    assert served["abstained"] is False, served["text"]
    assert "408" in str(served["text"])
    assert "1997" in str(served["text"])
    assert "999" not in str(served["text"])
    assert_envelope_valid(served["envelope"])

    def _bad(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        if not any(call["tools"] == ["return_answer"] for call in dropped.calls):
            return _use("run_sql", {"sql": sql}, "1")
        return _answer("There were {f1} orders in 1997.", (999,))

    dropped = Script([_bad])
    refused = run_plain(
        question,
        warehouse=db,
        grantable={"orders"},
        dialect="sqlite",
        chat=dropped,
    )
    assert refused["abstained"] is False, refused["text"]
    assert "999" not in str(refused["text"])
    assert "N: 408." in str(refused["text"])
    assert_envelope_valid(refused["envelope"])


def test_a_long_result_is_a_sentence_not_a_row_dump() -> None:
    rows = [{"cust_nm": f"C{n}", "amt_due": n * 10} for n in range(1, 9)]

    text = narrative_from_rows(rows)

    assert text.startswith("I found 8 results; the table lists all of them.")
    assert "C1 (amt due: 10)" in text and "C2" not in text and ";  " not in text
    assert "amt due 360" in text
    assert numbers_backed(text, rows)

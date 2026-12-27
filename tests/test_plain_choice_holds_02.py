"""NO-DEAD-END-01 repair: a number in a choice is held only when its statement compares with it.

An independent review froze 52 choices before the first run and found choices kept whose number
the statement only printed, and fair choices lost. The rule asked "does the number stand anywhere
in the statement". It now asks "does the statement compare the data with it" (sqlglot), and a
number that cannot be read (two dots) counts as not held instead of ending the question.

44 choices below, half false and half fair, in English, Chinese and Malay, made from the shapes
of the ticket. Each one is offered beside two choices without numbers through POST /v1/chat/ask;
the test asserts the card the person reads and the second line under each choice. Invented data.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import duckdb
import pytest
from dms_executor import plain_path
from dms_executor.envelope import assert_envelope_valid
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

_Q = "Is the press line scrapping too much?"
_ANCHORS = [
    {
        "text": "Scrap per machine",
        "sql": "SELECT machine, SUM(scrap_qty) AS scrap FROM lots GROUP BY machine",
    },
    {
        "text": "Pieces per machine",
        "sql": "SELECT machine, SUM(pieces) AS pieces FROM lots GROUP BY machine",
    },
]
_PER = "SELECT machine, SUM(scrap_qty) AS scrap FROM lots"
_RATE = "100.0 * SUM(scrap_qty) / SUM(pieces)"


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    fn = {"name": name, "arguments": json.dumps(args)}
    call = {"id": name, "type": "function", "function": fn}
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [call]}}]}


class Model:
    """Plays the model: peeks when told to, then asks back with what it is given."""

    def __init__(self) -> None:
        self.readings: list[dict[str, str]] = []
        self.message = "Too much by which measure?"
        self.why = "several_readings"
        self.language = ""
        self.peek = ""
        self.peeked = False
        self.seen: list[str] = []
        self.fail_next = 0
        self.after_told: list[dict[str, str]] | None = None

    def __call__(self, messages: Any, *, tools: Any = None, timeout: float = 0) -> dict[str, Any]:
        names = [t["function"]["name"] for t in tools or []]
        text = json.dumps(messages, default=str)
        self.seen.append(text)
        if names == ["return_answer"]:
            return _call("return_answer", {"direct_answer": "The rows are below.", "figures": []})
        if self.peek and not self.peeked:
            self.peeked = True
            return _call("peek_sql", {"sql": self.peek})
        told = "readings_fell_away" in text
        if told and self.fail_next:
            self.fail_next -= 1
            raise TimeoutError("the model was late")
        args: dict[str, Any] = {
            "why": self.why,
            "message": self.message,
            "readings": self.after_told if told and self.after_told is not None else self.readings,
            "closest_question": "",
        }
        if self.language:
            args["language"] = self.language
        return _call("ask_person", args)


def build_client(model: Model, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    from dms_api import deps
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from dms_executor import Executor
    from dms_executor.clarify import _PENDING
    from fastapi.testclient import TestClient

    tmp_path.mkdir(parents=True, exist_ok=True)
    db = tmp_path / "lots.duckdb"
    con = duckdb.connect(str(db))
    con.execute(
        "CREATE TABLE lots (machine VARCHAR, day DATE, scrap_qty INTEGER, pieces INTEGER, "
        "passed BOOLEAN)"
    )
    con.execute(
        "INSERT INTO lots VALUES ('PRS-03', DATE '2026-12-20', 6, 50, false), "
        "('PRS-03', DATE '2026-12-21', 0, 40, true), ('PRS-07', DATE '2026-12-22', 1, 100, true)"
    )
    con.close()
    _PENDING.clear()
    plain_path.reset_cache()
    monkeypatch.setenv(plain_path.FLAG, "1")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(db))
    monkeypatch.setattr(plain_path, "_guarded_ov", lambda: model)
    get_settings.cache_clear()
    monkeypatch.setattr(
        "dms_api.routes.chat.compliance_gate",
        lambda **_kwargs: SimpleNamespace(allowed=True, reason="allowed"),
    )
    executor = Executor(warehouse_path=db, dialect="duckdb")
    executor.grantable_tables = lambda space_id=None: ["lots"]  # type: ignore[method-assign]
    executor._cortex = SimpleNamespace()
    executor._ledger_verified_query = lambda **_kwargs: None  # type: ignore[method-assign]
    app = create_app()
    app.dependency_overrides[deps.get_ask_service] = lambda: executor
    app.dependency_overrides[deps.get_cortex_client] = lambda: executor._cortex
    return TestClient(app)


def ask(client: Any, question: str = _Q) -> dict[str, Any]:
    resp = client.post("/v1/chat/ask", json={"question": question, "session_id": "ses_holds"})
    assert resp.status_code == 200, resp.text
    env = resp.json()
    assert_envelope_valid(env)
    assert env["rows"] == [] and env["values"] == []
    return env


def shown(env: dict[str, Any]) -> dict[str, str]:
    return {r["text"]: r.get("uses", "") for r in (env.get("clarify") or {}).get("readings", [])}


class Case(NamedTuple):
    name: str
    text: str
    sql: str
    fair: bool
    line: str = ""
    language: str = ""
    question: str = _Q


_EN_LINE = "The AI chose this limit: {}. Your data sets none."
_EN_LINES = "The AI chose these limits: {}. Your data sets none."
_ZH_LINE = "这个界限是 AI 选的：{}。你的数据没有设定界限。"
_MS_LINE = "AI memilih had ini: {}. Data anda tidak menetapkan had."

CASES = [
    # Fair: the statement compares the data with the number the choice names.
    Case(
        "en_pct_having",
        "More than 5% of the pieces scrapped",
        f"{_PER} GROUP BY machine HAVING {_RATE} > 5",
        True,
        _EN_LINE.format("5%"),
    ),
    Case(
        "en_pct_share",
        "A scrap share above 5%",
        f"{_PER} GROUP BY machine HAVING SUM(scrap_qty) * 1.0 / SUM(pieces) > 0.05",
        True,
        _EN_LINE.format("5%"),
    ),
    Case(
        "en_pct_share_product",
        "Lots where scrap is over 5% of the pieces",
        "SELECT machine, scrap_qty FROM lots WHERE scrap_qty > 0.05 * pieces",
        True,
        _EN_LINE.format("5%"),
    ),
    Case(
        "en_last_30_days",
        "Lots from the last 30 days",
        f"{_PER} WHERE day >= CURRENT_DATE - INTERVAL '30' DAY GROUP BY machine",
        True,
        _EN_LINE.format("30 days"),
    ),
    Case(
        "en_top_10",
        "The top 10 machines by scrap",
        f"{_PER} GROUP BY machine ORDER BY scrap DESC LIMIT 10",
        True,
        _EN_LINE.format("10"),
    ),
    Case(
        "en_code", "Machine PRS-03 only", f"{_PER} WHERE machine = 'PRS-03' GROUP BY machine", True
    ),
    Case(
        "en_whole_date",
        "Lots since 2026-12-01",
        f"{_PER} WHERE day >= DATE '2026-12-01' GROUP BY machine",
        True,
    ),
    Case(
        "en_more_than_3",
        "Lots with more than 3 scrapped pieces",
        "SELECT machine, scrap_qty FROM lots WHERE scrap_qty > 3",
        True,
        _EN_LINE.format("3"),
    ),
    Case(
        "en_between",
        "Scrap between 2 and 8 pieces",
        "SELECT machine, scrap_qty FROM lots WHERE scrap_qty BETWEEN 2 AND 8",
        True,
        _EN_LINES.format("2 and 8"),
    ),
    Case(
        "en_count_having",
        "Machines with more than 4 lots",
        "SELECT machine, COUNT(*) AS lots FROM lots GROUP BY machine HAVING COUNT(*) > 4",
        True,
        _EN_LINE.format("4"),
    ),
    Case(
        "en_case_condition",
        "Lots marked high above 6 scrapped pieces",
        "SELECT machine, CASE WHEN scrap_qty > 6 THEN 'high' ELSE 'low' END AS band FROM lots",
        True,
        _EN_LINE.format("6"),
    ),
    Case(
        "en_year",
        "Scrap in 2026 only",
        f"{_PER} WHERE EXTRACT(YEAR FROM day) = 2026 GROUP BY machine",
        True,
    ),
    Case(
        "en_from_question",
        "Scrap above 7 pieces",
        "SELECT machine, scrap_qty FROM lots WHERE scrap_qty > 7",
        True,
        question="Which lots are above 7 pieces of scrap?",
    ),
    Case(
        "en_in_codes",
        "Machines PRS-03 and PRS-07",
        f"{_PER} WHERE machine IN ('PRS-03', 'PRS-07') GROUP BY machine",
        True,
    ),
    Case(
        "en_dotted_date_in_question",
        "Lots on 28.12.2026",
        f"{_PER} WHERE day = DATE '2026-12-28' GROUP BY machine",
        True,
        question="Weather on 28.12.2026?",
    ),
    Case(
        "zh_pct",
        "报废超过 5% 的机器",
        f"{_PER} GROUP BY machine HAVING {_RATE} > 5",
        True,
        _ZH_LINE.format("5%"),
        "zh",
    ),
    Case(
        "zh_30_days",
        "最近 30天 的批次",
        f"{_PER} WHERE day >= CURRENT_DATE - INTERVAL 30 DAY GROUP BY machine",
        True,
        _ZH_LINE.format("30天"),
        "zh",
    ),
    Case(
        "zh_top_10",
        "报废最多的前 10 台机器",
        f"{_PER} GROUP BY machine ORDER BY scrap DESC LIMIT 10",
        True,
        _ZH_LINE.format("10"),
        "zh",
    ),
    Case(
        "zh_code",
        "只看 PRS-03",
        f"{_PER} WHERE machine = 'PRS-03' GROUP BY machine",
        True,
        language="zh",
    ),
    Case(
        "ms_pct",
        "Mesin dengan sisa melebihi 5% kepingan",
        f"{_PER} GROUP BY machine HAVING {_RATE} > 5",
        True,
        _MS_LINE.format("5%"),
        "ms",
    ),
    Case(
        "ms_30_days",
        "Lot dalam 30 hari terakhir",
        f"{_PER} WHERE day >= CURRENT_DATE - INTERVAL '30' DAY GROUP BY machine",
        True,
        _MS_LINE.format("30 hari"),
        "ms",
    ),
    Case(
        "ms_code",
        "Hanya mesin PRS-03",
        f"{_PER} WHERE machine = 'PRS-03' GROUP BY machine",
        True,
        language="ms",
    ),
    # False: the statement prints, rounds or names the number, but compares nothing with it.
    Case(
        "x_total",
        "All scrap: the total is 5,200",
        "SELECT SUM(scrap_qty) AS scrap FROM lots",
        False,
    ),
    Case(
        "x_output_column",
        "Scrap of 5,200 pieces",
        "SELECT machine, 5200 AS target FROM lots",
        False,
    ),
    Case(
        "x_fixed_compare",
        "Totals near 5,200",
        "SELECT SUM(scrap_qty) AS scrap FROM lots WHERE 5200 = 5200",
        False,
    ),
    Case(
        "x_fixed_text_compare",
        "Totals near 5200",
        "SELECT SUM(scrap_qty) AS scrap FROM lots WHERE '5200' = '5200'",
        False,
    ),
    Case(
        "x_round",
        "The rate rounded to 1 place",
        "SELECT ROUND(SUM(scrap_qty) * 1.0 / SUM(pieces), 1) AS rate FROM lots",
        False,
    ),
    Case(
        "x_hundred_times",
        "The rate out of 100",
        "SELECT 100.0 * SUM(scrap_qty) / SUM(pieces) AS rate FROM lots",
        False,
    ),
    Case(
        "x_text_output",
        "Machines labelled over 5200",
        "SELECT machine, 'over 5200' AS label FROM lots",
        False,
    ),
    Case(
        "x_comment",
        "Scrap above 5200",
        "SELECT SUM(scrap_qty) AS scrap FROM lots -- above 5200",
        False,
    ),
    Case(
        "x_part_of_date",
        "Lots from day 12 on",
        f"{_PER} WHERE day >= DATE '2026-12-01' GROUP BY machine",
        False,
    ),
    Case(
        "x_part_of_code",
        "Machine 03 only",
        f"{_PER} WHERE machine = 'PRS-03' GROUP BY machine",
        False,
    ),
    Case(
        "x_refused", "Scrap above 5200", "SELECT machine FROM lots WHERE missing_qty > 5200", False
    ),
    Case(
        "x_not_allowed", "Lots above 5200 removed", "DELETE FROM lots WHERE scrap_qty > 5200", False
    ),
    Case(
        "x_limit_without_order", "The top 10 machines", "SELECT machine FROM lots LIMIT 10", False
    ),
    Case(
        "x_not_compared",
        "Scrap was 5,200 last week",
        "SELECT machine, scrap_qty FROM lots WHERE scrap_qty > 0",
        False,
    ),
    Case(
        "x_30_days_by_date",
        "Lots from the last 30 days",
        f"{_PER} WHERE day >= DATE '2026-11-28' GROUP BY machine",
        False,
    ),
    Case(
        "x_dotted_date",
        "Lots on 29.12.2026",
        f"{_PER} WHERE day = DATE '2026-12-29' GROUP BY machine",
        False,
    ),
    Case(
        "x_version",
        "Line version v1.2.3",
        f"{_PER} WHERE machine = 'PRS-03' GROUP BY machine",
        False,
    ),
    Case(
        "zh_x_total",
        "报废总数是 5,200",
        "SELECT SUM(scrap_qty) AS scrap FROM lots",
        False,
        language="zh",
    ),
    Case(
        "zh_x_output",
        "目标 5200 件",
        "SELECT machine, 5200 AS target FROM lots",
        False,
        language="zh",
    ),
    Case(
        "zh_x_dotted",
        "共 1.250.000 件",
        "SELECT machine FROM lots WHERE scrap_qty > 0",
        False,
        language="zh",
    ),
    Case(
        "ms_x_total",
        "Jumlah sisa ialah 5,200",
        "SELECT SUM(scrap_qty) AS scrap FROM lots",
        False,
        language="ms",
    ),
    Case(
        "ms_x_output",
        "Sasaran 5200 keping",
        "SELECT machine, 5200 AS target FROM lots",
        False,
        language="ms",
    ),
]


def test_the_pack_is_half_false_and_half_fair_in_three_languages() -> None:
    assert len(CASES) >= 40
    assert sum(c.fair for c in CASES) == sum(not c.fair for c in CASES)
    assert {c.language or "en" for c in CASES} == {"en", "zh", "ms"}
    assert len({c.name for c in CASES}) == len(CASES)


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_a_choice_shows_only_when_its_statement_compares_with_its_number(
    case: Case, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = Model()
    client = build_client(model, monkeypatch, tmp_path)
    model.readings = [*_ANCHORS, {"text": case.text, "sql": case.sql}]
    model.language = case.language
    env = ask(client, case.question)
    cards = shown(env)
    assert [a["text"] for a in _ANCHORS] == list(cards)[:2], env["text"]
    if case.fair:
        assert case.text in cards, f"fair choice lost: {case.name}"
        assert cards[case.text] == case.line
    else:
        assert case.text not in cards, f"false choice shown: {case.name}"
        assert "5200" not in json.dumps(env) and "5,200" not in json.dumps(env)
    assert all(cards[a["text"]] == "" for a in _ANCHORS)


# Point 1: a number that cannot be read never ends the question.


@pytest.mark.parametrize("dotted", ["28.12.2026", "1.250.000", "v1.2.3"])
def test_a_dotted_number_in_the_message_is_not_held_and_ends_nothing(
    dotted: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = Model()
    model.readings = list(_ANCHORS)
    model.message = f"Do you mean scrap per machine as of {dotted}?"
    env = ask(build_client(model, monkeypatch, tmp_path))
    assert env["text"] == "This question can be read more than one way. Which do you mean?"
    assert list(shown(env)) == [a["text"] for a in _ANCHORS]


def test_weather_on_a_dotted_date_is_a_question_back_not_a_general_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = Model()
    model.why = "not_in_data"
    model.readings = []
    model.message = "The data holds no weather for 28.12.2026."
    env = ask(build_client(model, monkeypatch, tmp_path), "Weather on 28.12.2026?")
    assert env["abstained"] is True
    assert env["text"] == "The data holds no weather for 28.12.2026."


def test_a_dotted_number_in_a_text_value_of_a_statement_ends_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = Model()
    dotted = f"{_PER} WHERE machine = 'v1.2.3' GROUP BY machine"
    model.readings = [*_ANCHORS, {"text": "Machine v1.2.3 above 5200", "sql": dotted}]
    env = ask(build_client(model, monkeypatch, tmp_path))
    assert list(shown(env)) == [a["text"] for a in _ANCHORS]


# Point 3: the message is held only by the question and the choices shown.


def test_a_figure_in_the_message_falls_even_after_the_model_looked_it_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = Model()
    model.peek = "SELECT SUM(scrap_qty) * 1000 - 1800 AS scrap FROM lots"
    model.readings = list(_ANCHORS)
    model.message = "Scrap stands at 5,200. Which do you mean?"
    env = ask(build_client(model, monkeypatch, tmp_path))
    assert model.peeked and "5200" in model.seen[-1], "the model saw the value it looked up"
    assert env["text"] == "This question can be read more than one way. Which do you mean?"
    assert "5,200" not in json.dumps(env)


def test_a_message_is_held_by_a_shown_choice_and_not_by_a_fallen_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = Model()
    above = {
        "text": "Lots with more than 3 scrapped pieces",
        "sql": "SELECT machine, scrap_qty FROM lots WHERE scrap_qty > 3",
    }
    printed = {"text": "Scrap of 5,200 pieces", "sql": "SELECT machine, 5200 AS t FROM lots"}
    model.readings = [_ANCHORS[0], above, printed]
    model.message = "Above 3 pieces, or per machine?"
    env = ask(build_client(model, monkeypatch, tmp_path / "held"))
    assert env["text"] == "Above 3 pieces, or per machine?"
    model.message = "Per machine, or the 5,200 pieces?"
    env = ask(build_client(model, monkeypatch, tmp_path / "fallen"))
    assert env["text"] == "This question can be read more than one way. Which do you mean?"


def test_for_not_in_data_nothing_sent_along_holds_a_number(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = Model()
    model.why = "not_in_data"
    model.readings = [
        {"text": "Above 5200", "sql": "SELECT machine FROM lots WHERE scrap_qty > 5200"}
    ]
    model.message = "The data holds no target of 5200."
    env = ask(build_client(model, monkeypatch, tmp_path))
    assert env["text"] == "The granted data does not hold what this question asks for."
    assert "5200" not in json.dumps(env)


def test_a_dotted_date_on_the_connected_path_is_a_question_back(
    rig: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The connected path shares _asked: "Weather on 28.12.2026?" is told what is missing."""
    from dms_executor.inplace_ask import run_inplace_ask
    from fixtures.trading_company import build_trading_company_space

    fx = build_trading_company_space(rig.client, tmp_path)
    rig.as_person("mei_sg")

    said = {"message": ""}

    def chat(messages: list[dict[str, Any]], **_kwargs: Any) -> dict[str, Any]:
        args = {"why": "not_in_data", "readings": [], "closest_question": "", **said}
        return _call("ask_person", args)

    for question, text in [
        ("Weather on 28.12.2026?", "The data holds no weather for 28.12.2026."),
        ("Weather on v1.250.000?", "The data holds no weather for v1.250.000."),
    ]:
        said["message"] = text
        out = run_inplace_ask(
            question,
            warehouse=rig.lake,
            grantable=set(),
            dialect="duckdb",
            space_id=fx.space_id,
            asker="mei_sg",
            chat=chat,
        )
        # run_inplace_ask returns the envelope before the route stamps its badge.
        assert out.get("abstained") is True and not out.get("rows"), sorted(out)
        assert out["text"] == text, out["text"]

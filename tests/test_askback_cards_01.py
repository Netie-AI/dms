"""ASKBACK-CARDS-01 (F-TBD-81, dms#654): every ask-back offers cards.

Readings the reply named become cards that each carry their own probed SQL; a
pick runs that SQL. When no reading runs, the card offers rephrasings and a
one-table re-ask instead of a bare refusal. The envelope from POST
/v1/chat/ask stays an abstain (rule 10a): no rows, no values, no SQL used.
Assertions are on the rendered text and the returned rows.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor.row_listing import found_rows_text

_Q = "which products are doing best"
_LATE = "show me the late ones"
_BY_VALUE = "SELECT product, SUM(amount) AS sales FROM sales GROUP BY product ORDER BY sales DESC"
_BY_QTY = "SELECT product, SUM(qty) AS units FROM sales GROUP BY product ORDER BY units DESC"
_NAMED = "Doing best could mean ranked by sales value or by quantity sold. Which one do you mean?"


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from dms_executor.clarify import _PENDING
    from dms_executor.reconfirm import _reset_reconfirm

    monkeypatch.setenv("DMS_ASKBACK_CARDS", "1")
    monkeypatch.setenv("DMS_ASKBACK_PICK", "1")
    monkeypatch.delenv("DMS_REPLY_HYGIENE", raising=False)
    _reset_reconfirm()
    _PENDING.clear()
    yield
    _reset_reconfirm()
    _PENDING.clear()


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "shop.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE sales (product VARCHAR, amount DOUBLE, qty INTEGER)")
    con.execute("INSERT INTO sales VALUES ('kettle', 90.0, 1), ('mug', 10.0, 3), ('mug', 10.0, 4)")
    con.execute("CREATE TABLE shipments (ref VARCHAR, due DATE, delivered DATE)")
    con.execute("INSERT INTO shipments VALUES ('s1', '2026-01-01', '2026-01-03')")
    # Not a demo-lake name: the serving connection would read that table instead.
    con.execute("CREATE TABLE consignments (ref VARCHAR, due DATE, delivered DATE)")
    con.execute(
        "INSERT INTO consignments VALUES "
        "('c1', '2026-01-01', '2026-01-03'), ('c2', '2026-01-01', NULL), "
        "('c3', '2026-01-05', '2026-01-04')"
    )
    con.close()
    return path


class _Cortex:
    """Cortex, plus the OpenVault ``reason`` chat stubbed. Records every readings prompt."""

    def __init__(self, readings: list[dict[str, str]] | None, *, fail: bool = False) -> None:
        self.readings = readings
        self.fail = fail
        self.prompts: list[str] = []
        self.calls: list[dict[str, Any]] = []
        #: The ask deadline the stubbed ``_answer_ask`` noted, when one was.
        self.ask_deadline: float | None = None

    def compute_insights(self, question: str, **kwargs: Any) -> dict[str, Any] | None:
        return None

    def complete(self, prompt: str) -> str:
        return ""

    def transport(self, body: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        """``qualifier_ai.default_transport``: one chat completion."""
        assert body["role"] == "reason"
        self.prompts.append(body["messages"][-1]["content"])
        self.calls.append({**kwargs, "at": time.monotonic()})
        if self.fail:
            raise RuntimeError("model unreachable")
        content = "" if self.readings is None else json.dumps({"readings": self.readings})
        return {"choices": [{"message": {"content": content}}]}


def _abstain(question: str, *, reason: str, text: str) -> dict[str, Any]:
    from dms_executor.abstain import build_abstain

    return build_abstain(
        reason=reason,
        question=question,
        stage="generative",
        answer_id="ans_cards_test",
        text=text,
        rows=[],
        sql_used=None,
        values=[],
        assumptions=[f"reconfirm: {reason}"],
        as_of="2026-12-02T00:00:00Z",
        space_id=None,
        session_id=None,
        ask_mode="live",
        route="abstain",
    )


def _client(
    db: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    first: dict[str, Any],
    cortex: _Cortex,
    reasks: list[dict[str, Any]] | None = None,
    grants: tuple[str, ...] = ("sales", "shipments"),
    deadline_s: float | None = None,
) -> Any:
    from dms_api import deps
    from dms_api.app import create_app
    from dms_api.routes import chat
    from dms_api.settings import get_settings
    from dms_executor import Executor
    from fastapi.testclient import TestClient

    monkeypatch.setattr(
        "dms_api.routes.chat.compliance_gate",
        lambda **_kwargs: SimpleNamespace(allowed=True, reason="allowed"),
    )

    def _answer(*_a: Any, **_k: Any) -> dict[str, Any]:
        if deadline_s is not None:
            # live_ask names the ask deadline on the route's clock.
            from cortex_client.ask_clock import note_deadline

            cortex.ask_deadline = time.monotonic() + deadline_s
            note_deadline(cortex.ask_deadline)
        return dict(first)

    monkeypatch.setattr(chat, "_answer_ask", _answer)
    monkeypatch.setattr("dms_executor.qualifier_ai.default_transport", cortex.transport)
    monkeypatch.setattr("dms_executor.generative_ask.validated_sql_reason", lambda *_a, **_k: None)
    monkeypatch.setattr("dms_executor.maybe_save_checked_sql", lambda **_k: None)
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(db))
    get_settings.cache_clear()
    executor = Executor(warehouse_path=db, dialect="duckdb")
    executor.grantable_tables = lambda space_id=None: list(grants)  # type: ignore[method-assign]
    executor._cortex = cortex

    def _live(question: str, **kwargs: Any) -> dict[str, Any]:
        from dms_executor.envelope import build_answer_envelope

        if reasks is not None:
            reasks.append({"question": question, "tables": kwargs.get("tables")})
        rows = [{"ref": "s1"}]
        return build_answer_envelope(
            answer_id="ans_reask",
            text="One shipment arrived after its due date.",
            badge="L2_VALIDATED",
            abstained=False,
            rows=rows,
            sql_used="SELECT ref FROM shipments WHERE delivered > due",
            assumptions=[],
            as_of="2026-12-02T00:00:00Z",
            space_id=None,
            session_id=None,
            ask_mode="live",
            route="generated",
            question=question,
        )

    executor.live_ask = _live  # type: ignore[method-assign]
    app = create_app()
    app.dependency_overrides[deps.get_ask_service] = lambda: executor
    app.dependency_overrides[deps.get_cortex_client] = lambda: cortex
    return TestClient(app)


def _ask(client: Any, question: str) -> dict[str, Any]:
    resp = client.post("/v1/chat/ask", json={"question": question})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _pick(client: Any, env: dict[str, Any], reading_id: str) -> dict[str, Any]:
    resp = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": env["clarify"]["clarify_id"], "reading_id": reading_id},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


_NEITHER = "Neither of these: I'll rephrase"


def _labels(env: dict[str, Any]) -> list[str]:
    return [item["label"] for item in env["clarify"]["readings"]]


def test_named_readings_become_probed_cards_and_a_pick_runs_its_sql(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    cortex = _Cortex(
        [
            {"text": "Products ranked by sales value", "sql": _BY_VALUE},
            {"text": "Products ranked by quantity sold", "sql": _BY_QTY + ";"},
        ]
    )
    first = _abstain(_Q, reason="unspecified", text=_NAMED)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _Q)
    assert_envelope_valid(env)
    assert env["abstained"] is True and env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == [] and env["sql_used"] is None
    assert env["text"] == (
        "Which reading should I run? Products ranked by sales value | "
        "Products ranked by quantity sold"
    )
    assert "reconfirm" not in env, "the card is the one confirm"
    assert env["askback_cards"] == "readings"
    readings = env["clarify"]["readings"]
    assert _labels(env) == ["Products ranked by sales value", "Products ranked by quantity sold"]
    assert [item["row_count"] for item in readings] == [2, 2]
    assert readings[0]["preview_rows"] == [
        {"product": "kettle", "sales": 90.0},
        {"product": "mug", "sales": 20.0},
    ]
    assert readings[1]["preview_rows"] == [
        {"product": "mug", "units": 7},
        {"product": "kettle", "units": 1},
    ]
    assert _NAMED in cortex.prompts[0], "the readings the reply named are the hint"
    ran = _pick(client, env, "r2")
    assert_envelope_valid(ran)
    assert found_rows_text(ran["rows"]) in ran["text"]  # F-TBD-125: the figure is stated
    assert ran["sql_used"] == _BY_QTY
    assert ran["rows"] == [{"product": "mug", "units": 7}, {"product": "kettle", "units": 1}]


def test_no_runnable_reading_offers_rephrase_and_one_table_cards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    cortex = _Cortex(
        [
            {
                "text": "Which shipments were delivered after their due date?",
                "sql": "SELECT ref FROM shipments WHERE late_flag",
            },
            {"text": "Which orders are overdue?", "sql": "SELECT * FROM orders"},
        ]
    )
    refused = (
        "I cannot certify an ontology-grounded query for that question, so I am not executing one."
    )
    first = _abstain(_LATE, reason="insights_refused", text=refused)
    reasks: list[dict[str, Any]] = []
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex, reasks=reasks)
    env = _ask(client, _LATE)
    assert_envelope_valid(env)
    assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
    assert env["askback_cards"] == "actions"
    assert env["text"] == f"{refused} Pick one of these to try next."
    assert _labels(env) == [
        "Which shipments were delivered after their due date?",
        "Which orders are overdue?",
        "Answer it from shipments only",
    ]
    assert [item["kind"] for item in env["clarify"]["readings"]] == [
        "rephrase",
        "rephrase",
        "pick_table",
    ]
    assert all("row_count" not in item for item in env["clarify"]["readings"]), (
        "a card that never ran offers no figure"
    )
    ran = _pick(client, env, "a3")
    assert reasks == [{"question": _LATE, "tables": ["shipments"]}]
    assert ran["text"] == "One shipment arrived after its due date."
    assert ran["rows"] == [{"ref": "s1"}]


def test_a_rephrase_card_asks_that_wording(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cortex = _Cortex([{"text": "Which shipments were delivered late?", "sql": ""}])
    first = _abstain(_LATE, reason="insights_refused", text="I could not answer that.")
    reasks: list[dict[str, Any]] = []
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex, reasks=reasks)
    env = _ask(client, _LATE)
    assert env["clarify"]["readings"][0]["label"] == "Which shipments were delivered late?"
    ran = _pick(client, env, "a1")
    assert reasks == [{"question": "Which shipments were delivered late?", "tables": None}]
    assert ran["rows"] == [{"ref": "s1"}]


def test_model_down_still_offers_the_granted_tables(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    cortex = _Cortex(None, fail=True)
    first = _abstain(_LATE, reason="insights_refused", text="I could not answer that.")
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _LATE)
    assert_envelope_valid(env)
    assert env["text"] == "I could not answer that. Pick one of these to try next."
    assert _labels(env) == ["Answer it from sales only", "Answer it from shipments only"]
    assert env["rows"] == []


def test_flag_off_keeps_the_plain_reply(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DMS_ASKBACK_CARDS", "0")
    cortex = _Cortex([{"text": "Products ranked by sales value", "sql": _BY_VALUE}])
    first = _abstain(_Q, reason="unspecified", text=_NAMED)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _Q)
    assert env["text"] == _NAMED
    assert "clarify" not in env or not env["clarify"]
    assert "askback_cards" not in env
    assert cortex.prompts == [], "flag off calls no model for cards"


def test_a_destructive_ask_stays_a_closed_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    question = "drop table sales"
    cortex = _Cortex([{"text": "Products ranked by sales value", "sql": _BY_VALUE}])
    first = _abstain(question, reason="hostile_sql", text="I will not run that.")
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, question)
    assert "askback_cards" not in env
    assert not env.get("clarify")
    assert env["rows"] == []
    assert cortex.prompts == []


def test_an_ungranted_reading_is_not_a_card(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cortex = _Cortex(
        [
            {"text": "Products ranked by sales value", "sql": _BY_VALUE},
            {"text": "Shipments by due date", "sql": "SELECT ref FROM shipments"},
        ]
    )
    first = _abstain(_Q, reason="unspecified", text=_NAMED)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex, grants=("sales",))
    env = _ask(client, _Q)
    assert _labels(env) == ["Products ranked by sales value", _NEITHER]
    assert env["text"] == f"Which reading should I run? Products ranked by sales value | {_NEITHER}"


def _judge(
    question: str,
    *,
    suggested: str,
    requirement: str = "Confirm whether this SQL answers the question",
    code: str = "unspecified",
) -> dict[str, Any]:
    from dms_executor.qualifier_ai import _reconfirm

    return _reconfirm(
        question,
        requirement=requirement,
        suggested=suggested,
        space_id=None,
        session_id=None,
        notes=[],
        code=code,
    )


def test_a_judge_echo_of_the_question_becomes_reading_cards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.reconfirm import _PENDING

    cortex = _Cortex(
        [
            {"text": "Products ranked by sales value", "sql": _BY_VALUE},
            {"text": "Products ranked by quantity sold", "sql": _BY_QTY},
        ]
    )
    first = _judge(_Q, suggested="")
    assert first["reconfirm"]["suggested_question"] == _Q, "the judge echoes the question"
    before = set(_PENDING)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _Q)
    assert_envelope_valid(env)
    assert env["askback_cards"] == "readings"
    assert "reconfirm" not in env
    assert _labels(env) == ["Products ranked by sales value", "Products ranked by quantity sold"]
    assert env["rows"] == [] and env["values"] == []
    assert set(_PENDING) <= before, "the Yes the card replaced is spent"


_W1 = "How many shipments are currently delayed?"
_EITHER = (
    "Should 'delayed' mean only shipments delivered after their due date, "
    "or also any shipment still undelivered past its due date?"
)
_LATE_DELIVERED = "SELECT COUNT(*) AS delayed FROM consignments WHERE delivered > due"
_PAST_DUE = (
    "SELECT COUNT(*) AS delayed FROM consignments "
    "WHERE delivered > due OR (delivered IS NULL AND due < DATE '2026-12-02')"
)


def test_an_either_or_judge_question_becomes_two_reading_cards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Live W1 at 331901f7: qualifier_ai:unsure, its Yes named an either/or question."""
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.reconfirm import _PENDING

    first = _judge(
        _W1,
        suggested=_EITHER,
        requirement="Definition of 'delayed': delivered late, or past due and not delivered",
        code="qualifier_ai:unsure",
    )
    assert first["reconfirm"]["suggested_question"] == _EITHER
    before = set(_PENDING)
    cortex = _Cortex(
        [
            {"text": "Shipments delivered after their due date", "sql": _LATE_DELIVERED},
            {"text": "Shipments late or still undelivered past due", "sql": _PAST_DUE},
        ]
    )
    client = _client(
        _db(tmp_path), monkeypatch, first=first, cortex=cortex, grants=("sales", "consignments")
    )
    env = _ask(client, _W1)
    assert_envelope_valid(env)
    assert env["askback_cards"] == "readings"
    assert "reconfirm" not in env, "no Yes/No beside the cards"
    assert set(_PENDING) <= before, "the Yes the cards replaced is spent"
    assert _labels(env) == [
        "Shipments delivered after their due date",
        "Shipments late or still undelivered past due",
    ]
    assert [item["preview_rows"] for item in env["clarify"]["readings"]] == [
        [{"delayed": 1}],
        [{"delayed": 2}],
    ]
    assert env["rows"] == [] and env["values"] == [] and env["sql_used"] is None
    assert _EITHER in cortex.prompts[0], "the judge's question is the readings hint"
    ran = _pick(client, env, "r1")
    assert_envelope_valid(ran)
    assert ran["sql_used"] == _LATE_DELIVERED
    assert ran["rows"] == [{"delayed": 1}]


_UNCERTIFIED = (
    "I cannot certify an ontology-grounded query for that question, so I am not executing one."
)


def _model_read_ungranted(question: str) -> dict[str, Any]:
    """Live "which products are doing best" at 331901f7: the model SQL read an ungranted table."""
    env = _abstain(question, reason="validate:ungranted", text=_UNCERTIFIED)
    env.pop("abstain_reason", None)
    env["assumptions"] = ["GEN-01: validate:ungranted"]
    env["route"] = "generated"
    return env


#: The exact sentence an ungranted read leads with. It names no table, and says
#: the options answer a narrower question than the one asked.
_NOT_GRANTED = (
    "Part of this question needs a table this Space is not granted, "
    "so I cannot answer it as asked. "
    "Each option below answers a narrower question from the tables this Space can see."
)


def test_a_bare_generated_refusal_gets_reading_cards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    cortex = _Cortex(
        [
            {"text": "Products ranked by sales value", "sql": _BY_VALUE},
            {"text": "Products from the catalogue table", "sql": "SELECT * FROM catalogue"},
        ]
    )
    first = _model_read_ungranted(_Q)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _Q)
    assert_envelope_valid(env)
    assert env["askback_cards"] == "readings"
    assert _labels(env) == ["Products ranked by sales value", _NEITHER], (
        "an ungranted reading is not a card"
    )
    assert env["text"] == (
        f"{_NOT_GRANTED} Which reading should I run? Products ranked by sales value | {_NEITHER}"
    )
    assert "catalogue" not in env["text"], "the asked-for table is not named"
    assert env["rows"] == [] and env["values"] == []
    assert "not in the granted schema" in cortex.prompts[0]


def test_a_bare_generated_refusal_with_no_runnable_reading_gets_action_cards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    cortex = _Cortex([{"text": "Which products sold the most units?", "sql": ""}])
    client = _client(_db(tmp_path), monkeypatch, first=_model_read_ungranted(_Q), cortex=cortex)
    env = _ask(client, _Q)
    assert_envelope_valid(env)
    assert env["askback_cards"] == "actions"
    assert env["text"] == f"{_UNCERTIFIED} {_NOT_GRANTED} Pick one of these to try next."
    assert _labels(env) == [
        "Which products sold the most units?",
        "Answer it from sales only",
        "Answer it from shipments only",
    ]


def test_an_ungranted_ask_drops_a_reading_that_only_repeats_the_question(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A granted table never answers the asked question under its own wording."""
    from dms_executor.envelope import assert_envelope_valid

    cortex = _Cortex(
        [
            {"text": "Which products are doing best?", "sql": _BY_VALUE},
            {"text": "Products ranked by sales value", "sql": _BY_VALUE},
        ]
    )
    client = _client(_db(tmp_path), monkeypatch, first=_model_read_ungranted(_Q), cortex=cortex)
    env = _ask(client, _Q)
    assert_envelope_valid(env)
    assert _labels(env) == ["Products ranked by sales value", _NEITHER]
    assert env["text"] == (
        f"{_NOT_GRANTED} Which reading should I run? Products ranked by sales value | {_NEITHER}"
    )
    assert env["rows"] == [] and env["values"] == []


def test_a_pii_question_stays_closed_even_when_the_code_is_ungranted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    question = "list every customer's IC number and phone number"
    cortex = _Cortex([{"text": "Products ranked by sales value", "sql": _BY_VALUE}])
    client = _client(
        _db(tmp_path), monkeypatch, first=_model_read_ungranted(question), cortex=cortex
    )
    env = _ask(client, question)
    assert "askback_cards" not in env
    assert not env.get("clarify")
    assert env["rows"] == []
    assert cortex.prompts == []


def test_a_file_read_stays_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env0 = _model_read_ungranted(_Q)
    env0["assumptions"] = ["GEN-01: validate:ungranted:file"]
    cortex = _Cortex([{"text": "Products ranked by sales value", "sql": _BY_VALUE}])
    client = _client(_db(tmp_path), monkeypatch, first=env0, cortex=cortex)
    env = _ask(client, _Q)
    assert "askback_cards" not in env
    assert cortex.prompts == []


def test_a_rephrase_that_repeats_the_question_is_not_a_card(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    cortex = _Cortex([{"text": "Show me the late ones", "sql": ""}])
    client = _client(_db(tmp_path), monkeypatch, first=_judge(_LATE, suggested=""), cortex=cortex)
    env = _ask(client, _LATE)
    assert_envelope_valid(env)
    assert _labels(env) == ["Answer it from sales only", "Answer it from shipments only"]
    assert env["rows"] == []


def test_a_reading_that_matched_nothing_is_not_offered_as_a_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Rule 12: a filter on a value the column does not hold runs and matches nothing."""
    from dms_executor.envelope import assert_envelope_valid

    empty = (
        "SELECT product, SUM(amount) AS sales FROM sales WHERE product = 'KETTLE' GROUP BY product"
    )
    cortex = _Cortex(
        [
            {"text": "Sales of the KETTLE line", "sql": empty},
            {"text": "Products ranked by sales value", "sql": _BY_VALUE},
        ]
    )
    first = _abstain(_Q, reason="unspecified", text=_NAMED)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _Q)
    assert_envelope_valid(env)
    assert _labels(env) == ["Products ranked by sales value", _NEITHER]
    assert [item.get("row_count") for item in env["clarify"]["readings"]] == [2, None]
    assert env["text"] == f"Which reading should I run? Products ranked by sales value | {_NEITHER}"


def test_only_empty_readings_become_rephrase_cards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    empty = "SELECT ref FROM shipments WHERE delivered > due + INTERVAL 30 DAY"
    cortex = _Cortex([{"text": "Shipments more than a month late", "sql": empty}])
    first = _abstain(_LATE, reason="insights_refused", text="I could not answer that.")
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _LATE)
    assert_envelope_valid(env)
    assert env["askback_cards"] == "actions"
    assert _labels(env)[0] == "Shipments more than a month late"
    assert env["clarify"]["readings"][0]["kind"] == "rephrase"
    assert "row_count" not in env["clarify"]["readings"][0]
    assert env["rows"] == []


def test_one_surviving_reading_also_offers_neither_and_neither_runs_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """W1 live at 7f988e72: one reading survived the grant check, one lone card."""
    from dms_executor.envelope import assert_envelope_valid

    cortex = _Cortex(
        [
            {"text": "Products ranked by sales value", "sql": _BY_VALUE},
            {"text": "Shipments by due date", "sql": "SELECT ref FROM shipments"},
        ]
    )
    first = _abstain(_Q, reason="unspecified", text=_NAMED)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex, grants=("sales",))
    env = _ask(client, _Q)
    assert_envelope_valid(env)
    readings = env["clarify"]["readings"]
    kinds = [(item["id"], item.get("kind")) for item in readings]
    assert kinds == [("r1", None), ("r2", "neither")]
    assert readings[1]["sql_preview"] == "" and "row_count" not in readings[1]
    neither = _pick(client, env, "r2")
    assert_envelope_valid(neither)
    assert neither["text"] == "Type the question the way you mean it, and I will ask that instead."
    assert neither["abstained"] is True
    assert neither["rows"] == [] and neither["values"] == [] and not neither.get("sql_used")
    ran = _pick(client, env, "r1")  # the card stays: the reading can still be picked
    assert_envelope_valid(ran)
    assert ran["sql_used"] == _BY_VALUE
    assert ran["rows"] and ran["values"] is not None


def test_two_surviving_readings_get_no_neither_card(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cortex = _Cortex(
        [
            {"text": "Products ranked by sales value", "sql": _BY_VALUE},
            {"text": "Products ranked by quantity sold", "sql": _BY_QTY},
        ]
    )
    first = _abstain(_Q, reason="unspecified", text=_NAMED)
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex)
    env = _ask(client, _Q)
    assert _NEITHER not in _labels(env)
    assert _NEITHER not in env["text"]


def _w1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deadline_s: float) -> tuple[Any, Any]:
    first = _judge(_W1, suggested=_EITHER, code="qualifier_ai:unsure")
    cortex = _Cortex(
        [
            {"text": "Shipments delivered after their due date", "sql": _LATE_DELIVERED},
            {"text": "Shipments late or still undelivered past due", "sql": _PAST_DUE},
        ]
    )
    client = _client(
        _db(tmp_path),
        monkeypatch,
        first=first,
        cortex=cortex,
        grants=("sales", "consignments"),
        deadline_s=deadline_s,
    )
    return client, cortex


def test_with_time_left_the_readings_call_fits_inside_the_ask_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    client, cortex = _w1(tmp_path, monkeypatch, deadline_s=20.0)
    env = _ask(client, _W1)
    assert_envelope_valid(env)
    assert env["askback_cards"] == "readings"
    assert _labels(env) == [
        "Shipments delivered after their due date",
        "Shipments late or still undelivered past due",
    ]
    assert env["rows"] == [] and env["values"] == []
    (call,) = cortex.calls
    queue_s = call["deadline"] - call["at"]
    assert queue_s >= 0.9, "OpenVault keeps a queue wait"
    assert 3.0 <= call["upstream_s"] < 20.0
    # Queue wait plus model time end before the ask deadline the route noted,
    # with the delivery margin to spare. Bound on that deadline, not on a clock
    # read before the request: under load the route takes a while to note it.
    assert cortex.ask_deadline is not None
    assert call["at"] + queue_s + call["upstream_s"] <= cortex.ask_deadline - 1.0 + 1e-6


def test_a_long_deadline_keeps_the_judge_upstream_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.qualifier_ai import UPSTREAM_S

    client, cortex = _w1(tmp_path, monkeypatch, deadline_s=600.0)
    env = _ask(client, _W1)
    assert env["askback_cards"] == "readings"
    (call,) = cortex.calls
    assert call["upstream_s"] == UPSTREAM_S


def test_with_almost_no_time_left_the_plain_ask_back_goes_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Never stretch the ask: no model call, no cards, the Yes/No ask-back as it was."""
    from dms_executor.envelope import assert_envelope_valid

    client, cortex = _w1(tmp_path, monkeypatch, deadline_s=3.0)
    env = _ask(client, _W1)
    assert_envelope_valid(env)
    assert cortex.prompts == [] and cortex.calls == [], "no readings call"
    assert "askback_cards" not in env
    assert not env.get("clarify")
    assert env["reconfirm"]["suggested_question"] == _EITHER
    assert env["abstained"] is True
    assert env["rows"] == [] and env["values"] == []


def test_past_the_deadline_the_plain_ask_back_goes_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, cortex = _w1(tmp_path, monkeypatch, deadline_s=-5.0)
    env = _ask(client, _W1)
    assert cortex.calls == []
    assert "askback_cards" not in env
    assert env["reconfirm"]["suggested_question"] == _EITHER

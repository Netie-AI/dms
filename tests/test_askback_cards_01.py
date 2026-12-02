"""ASKBACK-CARDS-01 (F-TBD-81, dms#654): every ask-back offers cards.

Readings the reply named become cards that each carry their own probed SQL; a
pick runs that SQL. When no reading runs, the card offers rephrasings and a
one-table re-ask instead of a bare refusal. The envelope from POST
/v1/chat/ask stays an abstain (rule 10a): no rows, no values, no SQL used.
Assertions are on the rendered text and the returned rows.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest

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
    con.close()
    return path


class _Cortex:
    """Cortex, plus the OpenVault ``reason`` chat stubbed. Records every readings prompt."""

    def __init__(self, readings: list[dict[str, str]] | None, *, fail: bool = False) -> None:
        self.readings = readings
        self.fail = fail
        self.prompts: list[str] = []

    def compute_insights(self, question: str, **kwargs: Any) -> dict[str, Any] | None:
        return None

    def complete(self, prompt: str) -> str:
        return ""

    def transport(self, body: dict[str, Any]) -> dict[str, Any]:
        """``qualifier_ai.default_transport``: one chat completion."""
        assert body["role"] == "reason"
        self.prompts.append(body["messages"][-1]["content"])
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
    monkeypatch.setattr(chat, "_answer_ask", lambda *_a, **_k: dict(first))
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
    assert ran["text"] == "The reading you picked ran."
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
    assert _labels(env) == ["Products ranked by sales value"]
    assert env["text"] == "Which reading should I run? Products ranked by sales value"


def _judge(question: str, *, suggested: str) -> dict[str, Any]:
    from dms_executor.qualifier_ai import _reconfirm

    return _reconfirm(
        question,
        requirement="Confirm whether this SQL answers the question",
        suggested=suggested,
        space_id=None,
        session_id=None,
        notes=[],
        code="unspecified",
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


def test_a_judge_that_names_another_question_keeps_its_yes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    named = "Which products have the highest total sales value?"
    cortex = _Cortex([{"text": "Products ranked by sales value", "sql": _BY_VALUE}])
    client = _client(_db(tmp_path), monkeypatch, first=_judge(_Q, suggested=named), cortex=cortex)
    env = _ask(client, _Q)
    assert "askback_cards" not in env
    assert env["reconfirm"]["suggested_question"] == named
    assert env["reconfirm"]["token"]
    assert env["rows"] == []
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
        "SELECT product, SUM(amount) AS sales FROM sales "
        "WHERE product = 'KETTLE' GROUP BY product"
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
    assert _labels(env) == ["Products ranked by sales value"]
    assert [item["row_count"] for item in env["clarify"]["readings"]] == [2]
    assert env["text"] == "Which reading should I run? Products ranked by sales value"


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

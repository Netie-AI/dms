"""NL61 ask-back choices. Flag default off, digit 1 only.

A blanket join refusal becomes 2 to 4 model choices. A pick runs the stored
branch and does not call the model again. The output contract is the prompt
and a repair reason, not a rewritten SELECT.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor.row_listing import found_rows_text

_Q = "which products are doing best"
_BY_VALUE = "SELECT product, SUM(amount) AS sales FROM sales GROUP BY product ORDER BY sales DESC"
_BY_QTY = "SELECT product, SUM(qty) AS units FROM sales GROUP BY product ORDER BY units DESC"
_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from dms_executor.askback_choices import reset_output_contract
    from dms_executor.clarify import _PENDING
    from dms_executor.reconfirm import _reset_reconfirm

    monkeypatch.setenv("DMS_ASKBACK_CHOICES", "1")
    monkeypatch.delenv("DMS_ASKBACK_CARDS", raising=False)
    monkeypatch.delenv("DMS_REPLY_HYGIENE", raising=False)
    monkeypatch.delenv("DMS_TIE_PROJECTION", raising=False)
    _reset_reconfirm()
    _PENDING.clear()
    reset_output_contract()
    yield
    _reset_reconfirm()
    _PENDING.clear()
    reset_output_contract()


def _db(tmp_path: Path) -> Path:
    path = tmp_path / f"shop-{len(list(tmp_path.glob('shop-*.duckdb')))}.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE sales (product VARCHAR, amount DOUBLE, qty INTEGER)")
    con.execute("INSERT INTO sales VALUES ('kettle', 90.0, 1), ('mug', 10.0, 3), ('mug', 10.0, 4)")
    con.close()
    return path


class _Cortex:
    def __init__(self, choices: list[dict[str, str]] | None, *, fail: bool = False) -> None:
        self.choices = choices
        self.fail = fail
        self.bodies: list[dict[str, Any]] = []

    def compute_insights(self, question: str, **kwargs: Any) -> dict[str, Any] | None:
        return None

    def complete(self, prompt: str) -> str:
        return ""

    def transport(self, body: dict[str, Any]) -> dict[str, Any]:
        self.bodies.append(body)
        if self.fail:
            raise RuntimeError("model unreachable")
        payload = {"choices": self.choices or []}
        return {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "offer_choices",
                                    "arguments": json.dumps(payload),
                                }
                            }
                        ]
                    }
                }
            ]
        }


def _abstain(question: str, *, reason: str, text: str) -> dict[str, Any]:
    from dms_executor.abstain import build_abstain

    return build_abstain(
        reason=reason,
        question=question,
        stage="generative",
        answer_id="ans_choices_test",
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
    grants: list[str] | None = None,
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
    names = list(grants or ["sales"])
    executor.grantable_tables = lambda space_id=None: names  # type: ignore[method-assign]
    executor._cortex = cortex

    def _live(question: str, **kwargs: Any) -> dict[str, Any]:
        if reasks is not None:
            reasks.append({"question": question, "tables": kwargs.get("tables")})
        raise AssertionError("a choice pick must not recompute the plan")

    executor.live_ask = _live  # type: ignore[method-assign]
    app = create_app()
    app.dependency_overrides[deps.get_ask_service] = lambda: executor
    app.dependency_overrides[deps.get_cortex_client] = lambda: cortex
    return TestClient(app)


def _ask(
    client: Any,
    question: str,
    *,
    session_id: str | None = None,
    space_id: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"question": question}
    if session_id:
        body["session_id"] = session_id
    if space_id:
        body["space_id"] = space_id
    resp = client.post("/v1/chat/ask", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _pick(
    client: Any,
    env: dict[str, Any],
    reading_id: str,
    *,
    session_id: str | None = None,
    space_id: str | None = None,
    status: int = 200,
) -> Any:
    body: dict[str, Any] = {
        "clarify_id": env["clarify"]["clarify_id"],
        "reading_id": reading_id,
    }
    if session_id:
        body["session_id"] = session_id
    if space_id:
        body["space_id"] = space_id
    resp = client.post("/v1/chat/clarify/pick", json=body)
    assert resp.status_code == status, resp.text
    if status != 200:
        return resp.json()
    return resp.json()


def _model_choices() -> list[dict[str, str]]:
    return [
        {
            "kind": "reading",
            "text": "Products ranked by sales value",
            "uses": "sales.amount",
            "sql": _BY_VALUE,
        },
        {
            "kind": "reading",
            "text": "Products ranked by quantity sold",
            "uses": "sales.qty",
            "sql": _BY_QTY,
        },
    ]


@pytest.mark.parametrize(
    "reason",
    [
        "unverified_join:cte_over_join",
        "unverified_join:set_operation",
        "unverified_join:left_join_filter",
    ],
)
def test_blanket_refusal_becomes_model_choices_and_a_pick_runs_stored_sql(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reason: str
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    cortex = _Cortex(_model_choices())
    reasks: list[dict[str, Any]] = []
    first = _abstain(_Q, reason=reason, text="I cannot certify that.")
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex, reasks=reasks)
    env = _ask(client, _Q)
    assert_envelope_valid(env)
    assert env["abstained"] is True and env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == [] and env["sql_used"] is None
    assert env["askback_choices"] == "model"
    assert env["text"] == (
        "Products ranked by sales value (sales.amount) | "
        "Products ranked by quantity sold (sales.qty)"
    )
    readings = env["clarify"]["readings"]
    assert [item["kind"] for item in readings] == ["reading", "reading"]
    assert [item["uses"] for item in readings] == ["sales.amount", "sales.qty"]
    assert [item["label"] for item in readings] == [
        "Products ranked by sales value",
        "Products ranked by quantity sold",
    ]
    body = cortex.bodies[0]
    assert body["role"] == "reason"
    assert body["tool_choice"] == "auto"
    assert "model" not in body
    tool = body["tools"][0]
    assert tool["name"] == "offer_choices"
    assert tool["strict"] is True
    schema = tool["input_schema"]["properties"]["choices"]
    assert schema["minItems"] == 2 and schema["maxItems"] == 4
    user = body["messages"][-1]["content"]
    assert user.index("<schema>") < user.index("<examples>") < user.index("<question>")
    assert user.rstrip().endswith("</question>")
    assert reason in user
    assert _Q in user.split("<question>", 1)[1]
    calls = len(cortex.bodies)
    ran = _pick(client, env, "r2")
    assert_envelope_valid(ran)
    assert len(cortex.bodies) == calls, "a pick does not call the model"
    assert reasks == [], "a pick does not recompute the plan"
    assert found_rows_text(ran["rows"]) in ran["text"]  # F-TBD-125: the figure is stated
    assert ran["sql_used"] == _BY_QTY
    assert ran["rows"] == [{"product": "mug", "units": 7}, {"product": "kettle", "units": 1}]
    assert any(str(item).startswith("askback_choices:plan:") for item in ran["assumptions"])


def test_connect_and_define_picks_keep_the_plan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    cortex = _Cortex(
        [
            {
                "kind": "connect",
                "text": "Add a connector or upload the missing balances",
                "uses": "",
                "sql": "",
            },
            {
                "kind": "define",
                "text": "Give me the number or the definition of a full load",
                "uses": "full_load",
                "sql": "SELECT 1",
            },
        ]
    )
    reasks: list[dict[str, Any]] = []
    first = _abstain(_Q, reason="unverified_join:cte_over_join", text="I cannot certify that.")
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=cortex, reasks=reasks)
    env = _ask(client, _Q)
    assert_envelope_valid(env)
    assert [item["kind"] for item in env["clarify"]["readings"]] == ["connect", "define"]
    assert env["rows"] == [] and env["values"] == []
    plan = next(
        item for item in env["assumptions"] if str(item).startswith("askback_choices:plan:")
    )
    connect = _pick(client, env, "c1")
    assert_envelope_valid(connect)
    assert connect["abstained"] is True and connect["rows"] == [] and connect["sql_used"] is None
    assert connect["text"] == "Add a connector or upload the missing balances"
    assert plan in connect["assumptions"]
    assert "askback_choices:connect" in connect["assumptions"]
    assert reasks == []
    assert len(cortex.bodies) == 1


def test_one_choice_and_a_dead_model_leave_the_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    text = "I cannot certify that."
    first = _abstain(_Q, reason="unverified_join:set_operation", text=text)
    lone = _Cortex(_model_choices()[:1])
    env = _ask(_client(_db(tmp_path), monkeypatch, first=first, cortex=lone), _Q)
    assert env["text"] == text
    assert not env.get("clarify")
    down = _Cortex(None, fail=True)
    env = _ask(_client(_db(tmp_path), monkeypatch, first=dict(first), cortex=down), _Q)
    assert env["text"] == text
    assert not env.get("clarify")
    assert len(down.bodies) == 1


def test_flag_off_and_other_digits_do_not_call_the_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from cortex_client.compute import question_for_sql_writer
    from dms_executor.askback_choices import enabled, note_output_contract

    first = _abstain(_Q, reason="unverified_join:left_join_filter", text="I cannot certify that.")
    for digit in (" 1", "1 ", "true", "0", "yes", ""):
        monkeypatch.setenv("DMS_ASKBACK_CHOICES", digit)
        assert enabled() is False
        cortex = _Cortex(_model_choices())
        env = _ask(_client(_db(tmp_path), monkeypatch, first=first, cortex=cortex), _Q)
        assert env["text"] == "I cannot certify that."
        assert not env.get("clarify")
        assert cortex.bodies == []
        assert question_for_sql_writer(_Q) is _Q
        blob = json.dumps({"sql": "SELECT 1", "output_columns": ["n"]})
        assert note_output_contract({"query_sql": blob}, blob) is blob


def test_a_destructive_ask_stays_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cortex = _Cortex(_model_choices())
    first = _abstain("drop table sales", reason="hostile_sql", text="I will not run that.")
    env = _ask(_client(_db(tmp_path), monkeypatch, first=first, cortex=cortex), "drop table sales")
    assert env["text"] == "I will not run that."
    assert not env.get("clarify")
    assert cortex.bodies == []


def test_output_contract_is_a_repair_reason_not_a_rewrite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cortex_client.compute import question_for_sql_writer
    from dms_executor.askback_choices import note_output_contract, output_contract_reason

    asked = question_for_sql_writer("how many are active")
    assert "output_columns" in asked
    assert "name column" in asked
    assert asked.endswith("output_columns uses the name column.")
    sql = "SELECT city, country FROM offices"
    assert note_output_contract({"output_columns": ["city"], "query_sql": sql}, sql) == sql
    reason = output_contract_reason(sql)
    assert reason is not None
    assert "city, country" in reason
    assert "output_columns is city" in reason
    assert "SELECT city FROM" not in reason
    matched = "SELECT city FROM offices"
    note_output_contract({"output_columns": ["city"], "query_sql": matched}, matched)
    assert output_contract_reason(matched) is None
    blob = json.dumps({"sql": matched, "output_columns": ["city"]})
    assert note_output_contract({"query_sql": blob}, blob) == matched


_SPACE = "33333333-3333-3333-3333-333333333333"
_JOIN = "SELECT p.name FROM sales s JOIN products p ON s.sku = p.sku"


def _join_db(tmp_path: Path) -> Path:
    path = tmp_path / "joined.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE sales (sku VARCHAR, amount DOUBLE)")
    con.execute("CREATE TABLE products (sku VARCHAR, name VARCHAR)")
    con.execute("INSERT INTO sales VALUES ('m', 10.0)")
    con.execute("INSERT INTO products VALUES ('m', 'mug')")
    con.close()
    return path


def test_a_stored_plan_with_an_unverified_join_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.askback_specific import _probe
    from dms_executor.clarify import save_choice_plan
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.ontology import Ontology

    onto = Ontology()
    onto.add_object("sales", "sales", ["sku"])
    onto.add_object("products", "products", ["sku"])
    monkeypatch.setattr(
        "dms_executor.space_ontology.load_space_ontology", lambda *_a, **_k: onto
    )
    db = _join_db(tmp_path)
    turn = SimpleNamespace(
        warehouse=db,
        grantable={"sales", "products"},
        dialect="duckdb",
        space_id=_SPACE,
    )
    assert _probe(turn, [{"text": "product names", "sql": _JOIN}]) == []
    save_choice_plan(
        "clr_join",
        question="which products sold",
        plan_id="pln_join",
        readings=[
            {
                "id": "r1",
                "kind": "reading",
                "text": "Product names",
                "uses": "products.name",
                "sql": _JOIN,
            }
        ],
        space_id=_SPACE,
        session_id="ses-join",
        warehouse=str(db),
    )
    client = _client(
        db,
        monkeypatch,
        first=_abstain("which products sold", reason="unverified_join", text="held"),
        cortex=_Cortex([]),
        grants=["sales", "products"],
    )
    ran = _pick(
        client,
        {"clarify": {"clarify_id": "clr_join"}},
        "r1",
        session_id="ses-join",
        space_id=_SPACE,
    )
    assert_envelope_valid(ran)
    assert ran["abstained"] is True and ran["badge"] == "ABSTAIN"
    assert ran["rows"] == [] and ran["values"] == [] and ran["sql_used"] is None
    assert ran["badge"] != "L2_VALIDATED"
    blob = " ".join(str(item) for item in ran["assumptions"])
    assert "unverified_join" in blob
    assert "has no declared link" in blob


def test_a_choice_pick_from_another_session_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = _abstain(_Q, reason="unverified_join:cte_over_join", text="I cannot certify that.")
    client = _client(_db(tmp_path), monkeypatch, first=first, cortex=_Cortex(_model_choices()))
    env = _ask(client, _Q, session_id="ses-owner-a")
    assert env["clarify"]["readings"]
    missing = _pick(client, env, "r1", session_id="ses-owner-b", status=404)
    assert missing["detail"]["code"] == "clarify_unknown"
    ran = _pick(client, env, "r2", session_id="ses-owner-a")
    assert found_rows_text(ran["rows"]) in ran["text"]  # F-TBD-125: the figure is stated
    assert ran["rows"]


def test_choices_do_not_branch_on_the_three_gate_names() -> None:
    src = (_ROOT / "packages" / "executor" / "dms_executor" / "askback_choices.py").read_text(
        encoding="utf-8"
    )
    for code in ("cte_over_join", "left_join_filter", "set_operation"):
        assert f'"{code}"' not in src

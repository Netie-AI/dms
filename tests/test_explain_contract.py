"""EXPL-01: every abstain through build_abstain carries explain when the flag is 1.

Flag off (unset, true, yes, on, 0) is byte-identical to main: no explain key.
No model call. No question-text rule.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from dms_executor.abstain import build_abstain
from dms_executor.envelope import assert_envelope_valid, build_answer_envelope
from dms_executor.explain import FLAG, ExplainRecorder, explain_enabled, turn_recorder

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "contract" / "explain.v1.json"
_CLOCK = {"as_of", "engine_as_of", "engine_as_of_after"}


def _stable(env: dict[str, Any]) -> str:
    kept = {key: value for key, value in env.items() if key not in _CLOCK}
    return json.dumps(kept, sort_keys=True, default=str)


def _abstain(**kwargs: Any) -> dict[str, Any]:
    fields = {
        "reason": "no_path",
        "question": "stock value by category",
        "text": "I cannot certify an ontology-grounded query for that question.",
        "assumptions": ["no_path"],
        "answer_id": "ans_expl_01",
        "space_id": "space-expl",
        "session_id": "ses-expl",
        "stage": "generative",
    }
    fields.update(kwargs)
    return build_abstain(**fields)


def test_schema_validates_a_snapshot() -> None:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    rec = ExplainRecorder()
    rec.understood("Total stock value per product category.")
    rec.tables(["inventory", "products"])
    rec.attempt(
        sql="SELECT 1 FROM inventory",
        result="refused",
        reason_code="unverified_join:cte_over_join",
    )
    rec.note_check(
        "join_verifier",
        "refused",
        reason_code="unverified_join:cte_over_join",
    )
    rec.stop("unverified_join:cte_over_join")
    rec.next("retry")
    block = rec.snapshot(reason="unverified_join:cte_over_join", abstained=True)
    required = set(schema["required"])
    assert required <= set(block)
    assert block["version"] == schema["properties"]["version"]["const"]
    assert isinstance(block["understood"], str) and block["understood"].strip()
    assert isinstance(block["next"], dict) and block["next"]
    assert block["stopped_because"]["code"] == "unverified_join:cte_over_join"
    assert block["stopped_because"]["text"].strip()
    assert block["attempts"][0]["gate"] == "join_verifier"
    extra = set(block) - set(schema["properties"])
    assert not extra, extra


def test_flag_off_unset_or_true_matches_main_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    assert explain_enabled() is False
    unset = _abstain()
    assert_envelope_valid(unset)
    assert "explain" not in unset
    blob = _stable(unset)
    for token in ("true", "yes", "on", "TRUE", "0", ""):
        if token == "":
            monkeypatch.delenv(FLAG, raising=False)
        else:
            monkeypatch.setenv(FLAG, token)
        env = _abstain()
        assert explain_enabled() is False
        assert "explain" not in env
        assert_envelope_valid(env)
        assert _stable(env) == blob


def test_flag_on_abstain_carries_understood_stop_and_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(FLAG, "1")
    with turn_recorder() as rec:
        rec.understood("Total stock value per product category, current snapshot.")
        rec.ontology([{"kind": "measure", "id": "stock_value", "label": "Stock value"}])
        rec.tables(["inventory"])
        env = _abstain(reason="unverified_join:cte_over_join")
    assert_envelope_valid(env)
    block = env["explain"]
    assert block["version"] == 1
    assert "stock value" in block["understood"].lower()
    assert block["stopped_because"]["code"] == "unverified_join:cte_over_join"
    assert block["stopped_because"]["text"].strip()
    assert isinstance(block["next"], dict) and block["next"].get("kind")
    assert block["tables"] == ["inventory"]


def test_flag_on_answer_carries_explain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLAG, "1")
    env = build_answer_envelope(
        answer_id="ans_expl_ok",
        text="Stock is 12.",
        badge="L2_VALIDATED",
        values=[{"label": "n", "value": 12}],
        sql_used="SELECT 12 AS n FROM inventory",
        rows=[{"n": 12}],
        ask_mode="demo",
        question="stock value",
    )
    assert_envelope_valid(env)
    assert env["abstained"] is False
    block = env["explain"]
    assert block["version"] == 1
    assert block["understood"].strip()
    assert block["next"]["kind"] == "done"


def test_empty_explain_next_on_abstain_fails_assert(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(FLAG, "1")
    env = _abstain()
    env["explain"]["next"] = {}
    with pytest.raises(AssertionError, match="empty explain.next"):
        assert_envelope_valid(env)

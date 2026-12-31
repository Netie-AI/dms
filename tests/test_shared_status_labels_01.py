"""Two labels on one result never contradict. E1 itself lives in test_envelope.py."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

from dms_executor.confidence import classify
from dms_executor.envelope import build_answer_envelope

ROOT = Path(__file__).resolve().parents[1]


def _served(**over: object) -> dict:
    env = build_answer_envelope(
        answer_id="ans_c",
        text="The total is 10.",
        badge="L2_VALIDATED",
        abstained=False,
        values=[{"id": "v0", "value": 10, "label": "n"}],
        sql_used="SELECT 10 AS n",
        rows=[{"n": 10}],
        assumptions=[],
        ask_mode="live",
        route="ai",
    )
    env.update(over)
    return env


def test_an_abstain_is_never_checked_or_verified() -> None:
    env = _served(badge="ABSTAIN", abstained=True, values=[], sql_used=None, rows=[])
    label = classify(env)["label"]
    assert label not in {"checked", "verified"}, label


def test_stamp_contradiction_when_compile_and_a_served_model() -> None:
    path = str(ROOT / "scripts" / "verify")
    if path not in sys.path:
        sys.path.insert(0, path)
    grade52 = importlib.import_module("grade52")
    assert grade52.stamp_contradiction(
        {
            "served_model": "claude",
            "plan_origin": "ontology_compile",
            "plan_source": "ontology_plan",
        }
    )
    assert not grade52.stamp_contradiction(
        {"served_model": "", "plan_origin": "ontology_compile"}
    )

"""GOLD-LEAK-01 helper for the flag-off capture tests. Not a test module.

Until GOLD-LEAK-01 the ask path read ``tests/fixtures/curated_ceo``: five
graded ids served L1 from their oracle SQL, an exact match on those phrases
in a Space without the grant became a named "grants fail" refusal, and a
graded l0 abstain got the fixture-keyed "pack-metric miss" text. Captured
envelopes produced that way are not byte-pinned any more. Everything else in
those captures stays byte-pinned by the calling tests.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from dms_executor.demo_ask import normalize_ask_question

SCORE_IDS = (
    "cq_sku_count",
    "cq_sales_top3_volume",
    "cq_sku_count_by_category",
    "cq_supplier_ranking",
    "trap_categoty",
)
_PACK = Path(__file__).resolve().parent / "fixtures" / "curated_ceo" / "questions.yaml"


def _norm(question: str) -> str:
    return " ".join(normalize_ask_question(question).casefold().split())


def _pack_rows() -> list[dict[str, Any]]:
    doc = yaml.safe_load(_PACK.read_text(encoding="utf-8")) or {}
    return [row for row in doc.get("questions") or [] if isinstance(row, dict)]


def score_question_norms() -> frozenset[str]:
    rows = {str(row.get("id")): str(row.get("question") or "") for row in _pack_rows()}
    return frozenset(_norm(rows[qid]) for qid in SCORE_IDS)


def keyed_pack_ids() -> frozenset[str]:
    """Pack ids whose question text is one of the five score-pack phrases."""
    norms = score_question_norms()
    return frozenset(
        str(row.get("id"))
        for row in _pack_rows()
        if _norm(str(row.get("question") or "")) in norms
    )


def fixture_keyed(body: Any, question: str | None = None) -> bool:
    """True when this captured envelope came from reading the scoring fixture."""
    if question is not None and _norm(question) in score_question_norms():
        return True
    if not isinstance(body, dict):
        return False
    if "pack-metric miss" in str(body.get("text") or ""):
        return True
    marks = {f"governed metric {qid}" for qid in SCORE_IDS}
    return any(str(item) in marks for item in body.get("assumptions") or [])


def _served_fixture_sql(body: Any) -> bool:
    marks = {f"governed metric {qid}" for qid in SCORE_IDS}
    return isinstance(body, dict) and any(
        str(item) in marks for item in body.get("assumptions") or []
    )


def assert_not_fixture_served(label: str, live: Any, captured: Any) -> None:
    """The live envelope carries nothing from the fixture, and a captured
    abstain did not become an answer.

    A captured abstain that itself ran the fixture's oracle SQL (for example
    the shape-mismatch refusal of that SQL) is not carried over: that outcome
    was the leak, so it is no baseline.
    """
    assert isinstance(live, dict), label
    assert "pack-metric miss" not in str(live.get("text") or ""), label
    assert not _served_fixture_sql(live), label
    if (
        isinstance(captured, dict)
        and captured.get("abstained") is True
        and not _served_fixture_sql(captured)
    ):
        assert live.get("abstained") is True, label
        assert not live.get("rows"), label

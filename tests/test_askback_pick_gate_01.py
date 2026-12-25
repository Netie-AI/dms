"""ASKBACK-PICK-01: the pick route's compliance gate sees the text that runs.

Free text on ``/v1/chat/clarify/pick`` is a new question, so the gate gets
that text as ``question``. A denied re-ask is a 403 before any ask runs, and
the card stays pickable. A reading pick sends the reading id, never SQL.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dms_executor.row_listing import found_rows_text
from test_askback_pick_01 import _Q, _card, _client, _db, _executor, _flags


def _gated_client(
    executor: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    deny: str | None,
) -> tuple[Any, list[dict[str, Any]]]:
    client = _client(executor, monkeypatch, tmp_path)
    seen: list[dict[str, Any]] = []

    def gate(**kwargs: Any) -> Any:
        meta = dict(kwargs.get("metadata") or {})
        seen.append(meta)
        if deny is not None and deny in str(meta.get("question") or ""):
            return SimpleNamespace(allowed=False, reason="policy_denied")
        return SimpleNamespace(allowed=True, reason="allowed")

    monkeypatch.setattr("dms_api.routes.chat.compliance_gate", gate)
    return client, seen


def test_a_denied_free_text_re_ask_is_403_and_nothing_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _flags(monkeypatch, pick=True)
    db = _db(tmp_path)
    card = _card(db)["clarify"]
    executor, spy = _executor(db, monkeypatch)
    asked: list[str] = []

    def live_ask(question: str, **_kwargs: Any) -> dict[str, Any]:
        asked.append(question)
        return {"text": "should not run", "rows": [], "abstained": True}

    executor.live_ask = live_ask  # type: ignore[method-assign]
    client, seen = _gated_client(executor, monkeypatch, tmp_path, deny="salaries")
    resp = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "text": "show  everyone's salaries"},
    )
    assert resp.status_code == 403
    assert seen and seen[0]["question"] == "show everyone's salaries"
    assert asked == [] and spy.ran == [], "no ask and no SQL after a denial"
    still = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "reading_id": "r3"},
    )
    assert still.status_code == 200, "a denied re-ask leaves the card pickable"
    assert found_rows_text(still.json()["rows"]) in still.json()["text"]
    assert still.json()["rows"] == [{"lots": 4}]


def test_a_reading_pick_gates_on_the_reading_id_not_sql(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _flags(monkeypatch, pick=True)
    db = _db(tmp_path)
    card = _card(db)["clarify"]
    executor, _spy = _executor(db, monkeypatch)
    client, seen = _gated_client(executor, monkeypatch, tmp_path, deny=None)
    resp = client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "reading_id": "r1"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["rows"] == [{"sku": "a"}, {"sku": "b"}, {"sku": "c"}, {"sku": "d"}]
    # GATE-CARRY-01 adds the reading's text, the card's question and its Space.
    # Still exact equality, so the stored SQL can never ride along.
    assert seen == [
        {
            "clarify_id": card["clarify_id"][:12],
            "task_id": "chat.ask",
            "reading_id": "r1",
            "reading": "List every lot sku",
            "original_question": _Q,
            "space_id": None,
        }
    ]

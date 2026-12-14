"""FLOOR-DECLINE-01 (F-TBD-142): the floor's ASK or CANNOT is its answer, not a miss.

Found by the real-inference proof run 2026-12-04 (floor lane, PROVIDER: claude-cli).
The direct writer may answer ``ASK: <question>`` or ``CANNOT: <why>`` instead of SQL.
``run_direct`` kept those words as ``model_asks:`` / ``model_cannot:``, but the floor
read them as a failed attempt: it called the model again and listed the words under
"fix the cause; do not repeat them". That pushed the model into writing SQL for a
question it had said it could not answer, and the user never saw what it asked.

Now the first ASK or CANNOT ends the ask: one model call, no SQL, an abstain whose
text carries the model's words (masked). Words holding any digit but a year are
dropped for a fixed sentence: no query ran, so there is no figure to state.

Asserted on the POST /v1/chat/ask envelope (rules 10, 10a). No model: the writer's
replies are planted.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from dms_core import ov_chat
from dms_executor.envelope import assert_envelope_valid
from test_floor_total_guard_01 import _Cortex, _sql_reply
from test_ov_wait_01 import _OV, _SPACE, _ask_client, _reply

_STORED = "SELECT SUM(quantity_kg) AS parts_kg FROM inventory WHERE category = 'PARTS'"


def _text_reply(text: str) -> tuple[int, Any, dict[str, str]]:
    return (200, _reply(text), {})


def _ask(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    question: str,
    replies: list[tuple[int, Any, dict[str, str]]],
) -> tuple[dict[str, Any], _Cortex, _OV]:
    monkeypatch.setattr(ov_chat, "_sleep", lambda _s: None)
    cortex = _Cortex()
    ov = _OV(replies)
    monkeypatch.setattr(httpx, "post", ov)
    client = _ask_client(tmp_path, monkeypatch, cortex)  # type: ignore[arg-type]
    cortex.db = tmp_path / "ov_wait.duckdb"
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={"question": question, "space_id": _SPACE, "session_id": "ses_floor_decl"},
        )
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, dict)
    assert_envelope_valid(body)
    return body, cortex, ov


def _abstained(body: dict[str, Any]) -> None:
    assert body["abstained"] is True, body["text"]
    assert body["badge"] == "ABSTAIN"
    assert body["values"] == []
    assert body["rows"] == []
    assert body["sql_used"] is None


def test_the_models_question_ends_the_ask_and_reaches_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red on main: a second call forced SQL and served its sum."""
    body, cortex, ov = _ask(
        tmp_path,
        monkeypatch,
        "how much stock do we hold",
        [_text_reply("ASK: by weight in kg, or by number of SKUs?"), _sql_reply(_STORED)],
    )
    assert len(ov.calls) == 1
    assert cortex.submits == []
    _abstained(body)
    assert body["text"] == (
        "I need one more detail before I can answer: by weight in kg, or by number of SKUs?"
    )
    blob = " ".join(str(a) for a in body.get("assumptions") or [])
    assert "model_asks" in blob, blob


def test_the_models_cannot_ends_the_ask_with_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, cortex, ov = _ask(
        tmp_path,
        monkeypatch,
        "what is our staff headcount",
        [_text_reply("CANNOT: the granted tables hold no staff data."), _sql_reply(_STORED)],
    )
    assert len(ov.calls) == 1
    assert cortex.submits == []
    _abstained(body)
    assert body["text"] == (
        "I can't answer this from the data this Space grants: the granted tables hold "
        "no staff data. No figure was returned."
    )
    blob = " ".join(str(a) for a in body.get("assumptions") or [])
    assert "model_cannot" in blob, blob


def test_a_figure_in_the_models_words_is_not_repeated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, _cortex, ov = _ask(
        tmp_path,
        monkeypatch,
        "how many delayed shipments in 2026",
        [_text_reply("CANNOT: there are 140 delayed shipments but no carrier table.")],
    )
    assert len(ov.calls) == 1
    _abstained(body)
    assert "140" not in body["text"], body["text"]
    assert body["text"] == (
        "I can't answer this from the data this Space grants. No figure was returned."
    )


def test_a_year_in_the_models_question_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, _cortex, ov = _ask(
        tmp_path,
        monkeypatch,
        "how much did we buy last year",
        [_text_reply("ASK: calendar year 2025 or fiscal year 2025?")],
    )
    assert len(ov.calls) == 1
    _abstained(body)
    assert body["text"].endswith("calendar year 2025 or fiscal year 2025?"), body["text"]


def test_sql_is_still_served_first_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, cortex, ov = _ask(
        tmp_path, monkeypatch, "how many kg of parts do we hold", [_sql_reply(_STORED)]
    )
    assert len(ov.calls) == 1
    assert cortex.submits == [_STORED]
    assert body["abstained"] is False, body["text"]
    assert body["sql_used"] == _STORED
    assert len(body["rows"]) == 1

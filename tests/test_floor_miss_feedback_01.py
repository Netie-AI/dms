"""FLOOR-MISS-01 (F-TBD-140): the direct floor tells the writer why its SQL was refused.

Found by the real-inference proof run 2026-12-04 (floor lane, PROVIDER: claude-cli).
U012, U014, U022, U052 and T093 each resubmitted identical SQL three times until the
deadline. The floor's checks (currency, total guard, value check, the envelope's
demotion) refused a statement that had run. ``run_floor`` put the reason in the
catalog's ``tool_result``; the direct writer (``floor_compute``) ignored the catalog,
re-ran the statement and showed it as "ran, not yet accepted" with no reason. A
demotion with no named reason was fed back as the bare code ``coverage_invalid``.

Now the refusal is that attempt's error: the next prompt lists it under the attempts
that failed, with the checker's words, and the statement is not re-run. A demotion
carries the envelope's own sentence. Asserted on the POST /v1/chat/ask envelope and
on the prompt DMS sent (rules 10, 10a). No model: the writer's replies are planted.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from dms_core import ov_chat
from dms_executor.envelope import assert_envelope_valid
from test_floor_total_guard_01 import _Cortex, _sql_reply
from test_ov_wait_01 import _OV, _SPACE, _ask_client

_VALUE = "SUM(quantity_kg * unit_cost_myr)"
_AS_USD = f"SELECT {_VALUE} AS value_usd FROM inventory"
_AS_MYR = f"SELECT {_VALUE} AS value_myr FROM inventory"


def _ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, question: str, replies: list[str]
) -> tuple[dict[str, Any], _Cortex, _OV]:
    monkeypatch.setattr(ov_chat, "_sleep", lambda _s: None)
    cortex = _Cortex()
    ov = _OV([_sql_reply(sql) for sql in replies])
    monkeypatch.setattr(httpx, "post", ov)
    client = _ask_client(tmp_path, monkeypatch, cortex)  # type: ignore[arg-type]
    cortex.db = tmp_path / "ov_wait.duckdb"
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={"question": question, "space_id": _SPACE, "session_id": "ses_floor_miss"},
        )
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, dict)
    assert_envelope_valid(body)
    return body, cortex, ov


def _user_prompt(call: Any) -> str:
    messages = call["json"]["messages"]
    return str(messages[-1]["content"])


def test_the_refusal_reaches_the_next_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red on main: the retry showed the USD statement as "ran, not yet accepted"."""
    body, cortex, ov = _ask(
        tmp_path, monkeypatch, "What is our total inventory value in USD?", [_AS_USD, _AS_USD]
    )
    assert len(ov.calls) >= 2
    retry = _user_prompt(ov.calls[1])
    assert "EARLIER ATTEMPTS THAT FAILED" in retry, retry
    assert "EARLIER ATTEMPTS THAT RAN" not in retry, retry
    assert "checker: " in retry and "currency" in retry, retry
    assert _AS_USD in retry
    # Still no ringgit under a dollar label.
    assert cortex.submits == []
    assert body["abstained"] is True
    assert body["values"] == []
    assert body["rows"] == []


def test_a_repair_after_the_reason_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, cortex, ov = _ask(
        tmp_path, monkeypatch, "What is our total inventory value in MYR?", [_AS_MYR]
    )
    assert cortex.submits == [_AS_MYR]
    assert len(ov.calls) == 1
    assert "EARLIER ATTEMPTS" not in _user_prompt(ov.calls[0])
    assert body["abstained"] is False, body["text"]
    assert body["sql_used"] == _AS_MYR


def test_the_miss_is_read_off_the_floors_own_block() -> None:
    from dms_executor.ai_floor import _demotion_reason, _miss_of, _tool_error
    from dms_executor.ai_floor_direct import _mark_rejected

    block = _tool_error("SELECT 1 < 2 AS x", "currency_mismatch: no USD & <FX>")
    assert _miss_of(block) == {
        "sql": "SELECT 1 < 2 AS x",
        "error": "currency_mismatch: no USD & <FX>",
    }
    assert _miss_of("") is None
    assert _miss_of("not xml <") is None
    kept: list[dict[str, Any]] = [
        {"sql": "SELECT 0", "error": "BinderException"},
        {"sql": "SELECT 1 < 2 AS x"},
    ]
    _mark_rejected(kept, _miss_of(block))
    assert kept[1]["error"] == "checker: currency_mismatch: no USD & <FX>"
    assert kept[1]["rejected"] is True
    assert kept[0]["error"] == "BinderException"
    # A miss for other SQL marks nothing.
    other: list[dict[str, Any]] = [{"sql": "SELECT 2"}]
    _mark_rejected(other, {"sql": "SELECT 3", "error": "x"})
    assert "error" not in other[0]
    assert _demotion_reason({"text": "That total is not a figure I can\n stand behind."}) == (
        "coverage_invalid: That total is not a figure I can stand behind."
    )
    assert _demotion_reason({}) == "coverage_invalid"

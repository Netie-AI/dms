"""FLOOR-VALUE-01 (F-TBD-141): the AI floor refuses a filter whose value no row holds.

Found by the real-inference proof run 2026-12-04 (floor lane, PROVIDER: claude-cli).
T063 "fedex shipments - how many are delayed" counted ``carrier = 'FedEx'`` on a lake
with no FedEx carrier and served **0** under a green badge. The generative path has
refused that SQL since IMPOSSIBLE-FILTER-ZERO-01 (F-TBD-110): "Stored values of
carrier: DHL MY, GDEX, ..."; the floor's ``_vet_sql`` did not run the check.

Now ``missing_filter_value_reason`` runs on every floor statement after currency.
A miss is another attempt. If the model never writes a filter on a stored value,
the ask abstains with no figure and the receipt names the stored values. A stored
value is served as before. (On the direct floor the miss's reason does not yet reach
the model's next prompt: that is A8, F-TBD-140, a separate change.)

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
from test_ov_wait_01 import _OV, _SPACE, _ask_client

_ABSENT = "SELECT SUM(quantity_kg) AS forklift_kg FROM inventory WHERE category = 'FORKLIFTS'"
_STORED = "SELECT SUM(quantity_kg) AS parts_kg FROM inventory WHERE category = 'PARTS'"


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
            json={"question": question, "space_id": _SPACE, "session_id": "ses_floor_val"},
        )
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, dict)
    assert_envelope_valid(body)
    return body, cortex, ov


def test_a_filter_on_a_value_no_row_holds_is_never_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red on main: served an empty sum under a green badge (the T063 shape)."""
    body, cortex, ov = _ask(
        tmp_path, monkeypatch, "how many kg of forklifts do we hold", [_ABSENT]
    )
    assert cortex.submits == []
    assert len(ov.calls) >= 2  # the miss, with the stored values, went back to the model
    assert body["abstained"] is True, body["text"]
    assert body["badge"] == "ABSTAIN"
    assert body["values"] == []
    assert body["rows"] == []
    assert body["sql_used"] is None
    assert "not stating a figure" in body["text"], body["text"]
    blob = " ".join(str(a) for a in body.get("assumptions") or [])
    assert "value_not_found" in blob, blob
    assert "Stored values of category: CHEMICALS, PACKAGING, PARTS, RAW" in blob, blob


def test_the_repair_to_a_stored_value_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, cortex, ov = _ask(
        tmp_path, monkeypatch, "how many kg of parts do we hold", [_ABSENT, _STORED]
    )
    assert cortex.submits == [_STORED]
    assert len(ov.calls) == 2
    assert body["abstained"] is False, body["text"]
    assert body["sql_used"] == _STORED
    assert len(body["rows"]) == 1


def test_a_stored_value_is_served_first_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, cortex, ov = _ask(tmp_path, monkeypatch, "how many kg of parts do we hold", [_STORED])
    assert cortex.submits == [_STORED]
    assert len(ov.calls) == 1
    assert body["abstained"] is False, body["text"]
    assert body["sql_used"] == _STORED

"""F-TBD-104 floor check 2: the AI floor refuses a figure in an unasked currency.

Until this fix the floor (``DMS_AI_FLOOR=1``) served whatever the model
selected. Asked for a USD figure, a model that summed ``unit_cost_myr`` under
the alias ``value_usd`` served ringgit labelled as dollars. The generative path
has refused that since dms#261 (no FX is certified); the floor did not.

Now ``currency_mismatch_reason`` runs on every floor statement after the SQL
checks and TOTAL-GUARD-01. A mismatch is a miss the model is told about. If it
never writes a statement in the asked currency, the ask abstains with no
figure and says why. A question in the stored currency is served as before.

Every assertion is on the envelope from ``POST /v1/chat/ask`` (CLAUDE.md rules
10 and 10a): ``assert_envelope_valid``, the rendered ``text``, the returned
``rows`` and ``sql_used``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from dms_core import ov_chat
from dms_executor.demo_warehouse import execute_sql
from dms_executor.envelope import assert_envelope_valid
from test_floor_total_guard_01 import _Cortex, _sql_reply
from test_ov_wait_01 import _OV, _SPACE, _ask_client

_VALUE = "SUM(quantity_kg * unit_cost_myr)"
_AS_USD = f"SELECT {_VALUE} AS value_usd FROM inventory"
_AS_MYR = f"SELECT {_VALUE} AS value_myr FROM inventory"


def _ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, question: str, replies: list[str]
) -> tuple[dict[str, Any], _Cortex, _OV, float]:
    monkeypatch.setattr(ov_chat, "_sleep", lambda _s: None)
    cortex = _Cortex()
    ov = _OV([_sql_reply(sql) for sql in replies])
    monkeypatch.setattr(httpx, "post", ov)
    client = _ask_client(tmp_path, monkeypatch, cortex)  # type: ignore[arg-type]
    cortex.db = tmp_path / "ov_wait.duckdb"
    real = execute_sql(_AS_MYR, path=cortex.db, product=True)[0]["value_myr"]
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={"question": question, "space_id": _SPACE, "session_id": "ses_floor_ccy"},
        )
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, dict)
    assert_envelope_valid(body)
    return body, cortex, ov, float(real)


def _shown(text: str, value: float) -> bool:
    flat = text.replace(",", "")
    return any(f"{value:.{p}f}" in flat for p in (0, 1, 2))


def test_ringgit_labelled_as_dollars_is_never_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, cortex, ov, myr = _ask(
        tmp_path, monkeypatch, "What is our total inventory value in USD?", [_AS_USD]
    )
    # Nothing ran: no ringgit figure under a dollar label, in rows or text.
    assert cortex.submits == []
    assert len(ov.calls) >= 2  # the miss went back to the model
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["values"] == []
    assert body["rows"] == []
    assert body["sql_used"] is None
    assert not _shown(body["text"], myr)
    assert "currency you asked for" in body["text"]
    assert "No figure was returned." in body["text"]
    blob = " ".join(str(a) for a in body.get("assumptions") or [])
    assert "currency_mismatch" in blob, blob


def test_the_stored_currency_is_served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body, cortex, ov, myr = _ask(
        tmp_path, monkeypatch, "What is our total inventory value in MYR?", [_AS_MYR]
    )
    assert cortex.submits == [_AS_MYR]
    assert len(ov.calls) == 1
    assert body["abstained"] is False, body["text"]
    assert body["sql_used"] == _AS_MYR
    assert len(body["rows"]) == 1
    assert float(body["rows"][0]["value_myr"]) == pytest.approx(myr)
    assert _shown(body["text"], myr), body["text"]
    blob = " ".join(str(a) for a in body.get("assumptions") or [])
    assert "currency" in blob

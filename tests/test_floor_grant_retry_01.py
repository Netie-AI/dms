"""F-TBD-104 N3: a table outside the grant gets one named retry on the AI floor.

Main's blind run (Q07 "total kg we've successfully delivered so far", Q31
"freight to Penang Distribution, exclude cancelled") refused SQL that named a
table outside the grant, and stopped. A writer that picked the wrong table was
never told which tables it may read. Before this fix the floor did the same:
an ungranted statement ended the ask on the first try.

Now (behind ``DMS_AI_FLOOR``, default off):

1. The first ungranted refusal goes back to the writer once. The retry names
   the granted tables and says to decline when the question needs another one.
   A second ungranted refusal stops. A file path, PII or a destructive
   statement still stops at once.
2. The schema the writer sees lists granted tables only.
3. Every refused statement is on the receipt as ``ai_floor.refused_sql``, with
   ungranted names dropped, and ``ai_floor.retried`` says whether the retry was
   given.

Substitution is the risk: the asker wants data outside the grant and the retry
answers from a nearby granted table. Two mechanical rules stop it:

- When the question names the refused table's entity ("supplier names" for
  ``suppliers``), there is no retry: the ask stops at once.
- A retried answer whose columns are named for a refused table's entity
  (``supplier``) is refused as ``ungranted``, a direct stop no reconfirm card
  can offer back, with ``ai_floor.substitution`` on the receipt.

The receipt follows name_echo's rule: the caller never reads a relation name
this Space does not grant. ``refused_sql`` keeps each statement with those
names dropped; the ticket keeps them.

A retry that answers something else from granted data, with no such column,
is left to the decline line the writer is given.

Every assertion is on the envelope from ``POST /v1/chat/ask`` (CLAUDE.md rules
10 and 10a): ``assert_envelope_valid``, the rendered ``text``, the returned
``rows`` and ``sql_used``. The model is a stand-in OpenVault
(``DMS_AI_FLOOR_DIRECT=1``); submit runs on the seeded demo warehouse. The
Warehouse Ops Space grants ``locations``, ``inventory`` and ``shipments``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from dms_core import ov_chat
from dms_executor.demo_warehouse import execute_sql
from dms_executor.envelope import assert_envelope_valid
from test_floor_total_guard_01 import _Cortex
from test_ov_wait_01 import _OV, _ask_client, _reply

_OPS = "dddddddd-dddd-dddd-dddd-dddddddddddd"

# Q07-shaped: the writer reaches for a table this Space does not grant.
_DELIVERED_Q = "What is the total kg we've successfully delivered so far?"
_WRONG_TABLE = "SELECT SUM(quantity_kg) AS delivered_kg FROM transactions WHERE type = 'delivery'"
_DELIVERED = "SELECT SUM(quantity_kg) AS delivered_kg FROM shipments WHERE status = 'delivered'"

_SUPPLIER_JOIN = (
    "SELECT s.supplier_name, COUNT(*) AS late_shipments FROM shipments sh "
    "JOIN inventory i ON i.sku = sh.sku JOIN suppliers s ON s.supplier_id = i.supplier_id "
    "WHERE sh.status = 'delayed' GROUP BY 1"
)
# A supplier-shaped answer made from shipments alone.
_SWAPPED = (
    "SELECT destination_location_id AS supplier, COUNT(*) AS late_shipments "
    "FROM shipments WHERE status = 'delayed' GROUP BY 1"
)


def _text(sql_or_words: str) -> tuple[int, Any, dict[str, str]]:
    if sql_or_words.upper().startswith(("SELECT", "WITH")):
        return (200, _reply(f"```sql\n{sql_or_words}\n```"), {})
    return (200, _reply(sql_or_words), {})


def _ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, question: str, replies: list[str]
) -> tuple[dict[str, Any], _Cortex, _OV]:
    monkeypatch.setattr(ov_chat, "_sleep", lambda _s: None)
    cortex = _Cortex()
    ov = _OV([_text(r) for r in replies])
    monkeypatch.setattr(httpx, "post", ov)
    client = _ask_client(tmp_path, monkeypatch, cortex)  # type: ignore[arg-type]
    monkeypatch.setenv("DMS_SERVING_DEADLINE_S", "60")
    cortex.db = tmp_path / "ov_wait.duckdb"
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={"question": question, "space_id": _OPS, "session_id": "ses_floor_n3"},
        )
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, dict)
    assert_envelope_valid(body)
    return body, cortex, ov


def _prompt(ov: _OV, n: int) -> str:
    return json.dumps(ov.calls[n]["json"]["messages"])


def _receipt(env: dict[str, Any]) -> dict[str, Any]:
    floor = env.get("ai_floor")
    assert isinstance(floor, dict), env
    return floor


def test_wrong_table_gets_one_named_retry_and_the_granted_answer_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, cortex, ov = _ask(tmp_path, monkeypatch, _DELIVERED_Q, [_WRONG_TABLE, _DELIVERED])
    oracle = execute_sql(_DELIVERED, path=cortex.db, product=True)
    real = float(oracle[0]["delivered_kg"])

    assert len(ov.calls) == 2
    # The retry names the refusal and offers the decline.
    retry = _prompt(ov, 1)
    assert "ungranted" in retry
    assert "not granted to this Space" in retry
    assert "CANNOT" in retry
    assert cortex.submits == [_DELIVERED]
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["sql_used"] == _DELIVERED
    assert len(env["rows"]) == 1
    assert float(env["rows"][0]["delivered_kg"]) == pytest.approx(real)
    flat = env["text"].replace(",", "")
    assert any(f"{real:.{p}f}" in flat for p in (0, 1, 2)), env["text"]
    receipt = _receipt(env)
    assert receipt["retried"] is True
    assert receipt["substitution"] is False
    assert receipt["refused_sql"] == [_WRONG_TABLE.replace("transactions", "")]
    assert "transactions" not in json.dumps(env)


def test_question_naming_an_ungranted_entity_stops_without_a_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "supplier names" with suppliers ungranted: no answer from shipments, ever."""
    env, cortex, ov = _ask(
        tmp_path,
        monkeypatch,
        "List the supplier names for late shipments.",
        [_SUPPLIER_JOIN, _SWAPPED],
    )
    assert len(ov.calls) == 1
    assert cortex.submits == []
    assert env["abstained"] is True
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert env["sql_used"] is None
    assert "has not been granted to this Space" in env["text"]
    receipt = _receipt(env)
    assert receipt["retried"] is False
    assert receipt["refused_sql"] == [_SUPPLIER_JOIN.replace("JOIN suppliers s", "JOIN  s")]
    assert "suppliers" not in json.dumps(env)


def test_supplier_shaped_retry_from_shipments_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The question does not say "supplier"; the retry's columns do. Never served."""
    env, cortex, ov = _ask(
        tmp_path,
        monkeypatch,
        "Which vendors are behind our late shipments?",
        [_SUPPLIER_JOIN, _SWAPPED],
    )
    swapped_rows = execute_sql(_SWAPPED, path=cortex.db, product=True)
    assert swapped_rows

    assert len(ov.calls) == 2
    assert env["abstained"] is True, (env["text"], env.get("assumptions"))
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert env["sql_used"] is None
    for row in swapped_rows:
        assert str(row["supplier"]) not in env["text"]
    assert "has not been granted to this Space" in env["text"]
    blob = " ".join(str(a) for a in env.get("assumptions") or [])
    assert "substitution=1" in blob, blob
    receipt = _receipt(env)
    assert receipt["retried"] is True
    assert receipt["substitution"] is True
    assert receipt["refused_sql"] == [_SUPPLIER_JOIN.replace("JOIN suppliers s", "JOIN  s")]
    assert "suppliers" not in json.dumps(env)


def test_writer_that_declines_after_the_retry_ends_the_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, cortex, ov = _ask(
        tmp_path,
        monkeypatch,
        "Which vendors are behind our late shipments?",
        [_SUPPLIER_JOIN, "CANNOT: this Space has no supplier data."],
    )
    assert len(ov.calls) == 2
    assert cortex.submits == []
    assert env["abstained"] is True
    assert env["rows"] == [] and env["values"] == []
    assert "has not been granted to this Space" in env["text"]
    assert _receipt(env)["retried"] is True

    # The writer only ever saw granted tables (N3 item 2).
    first = _prompt(ov, 0)
    assert "shipments" in first
    for ungranted_column in ("supplier_name", "risk_score", "lead_time_days"):
        assert ungranted_column not in first


def test_second_ungranted_statement_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    again = "SELECT SUM(amount) AS delivered_kg FROM transactions"
    env, cortex, ov = _ask(tmp_path, monkeypatch, _DELIVERED_Q, [_WRONG_TABLE, again, _DELIVERED])
    assert len(ov.calls) == 2
    assert cortex.submits == []
    assert env["abstained"] is True
    assert env["rows"] == [] and env["values"] == []
    receipt = _receipt(env)
    assert receipt["retried"] is True
    assert receipt["refused_sql"] == [
        _WRONG_TABLE.replace("transactions", ""),
        again.replace("transactions", ""),
    ]

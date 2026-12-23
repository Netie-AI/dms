"""EXPL-02: demote keeps tried SQL in explain.attempts.

Granted names stay. Ungranted names are removed and counted in redacted.
Flag off still discards sql_used and adds no explain key.
"""

from __future__ import annotations

from typing import Any

import pytest
from dms_executor.abstain import build_abstain
from dms_executor.explain import FLAG
from dms_executor.name_echo import begin_grant_turn, end_grant_turn, note_turn_grants

SQL = "SELECT SUM(qty) AS n FROM inventory JOIN shipments ON true"
TRACE = [
    {
        "constraint_id": "c_sense",
        "type": "sense",
        "candidate": "stock",
        "binding": "bound",
        "evidence": ["pack"],
        "status": "CERTIFIED",
        "reasons": [],
    }
]


class _Owner:
    pass


def _demote(sql: str = SQL, **kwargs: Any) -> dict[str, Any]:
    env: dict[str, Any] = {
        "answer_id": "ans_expl_demote",
        "text": "Stock is 12.",
        "badge": "L2_VALIDATED",
        "abstained": False,
        "sql_used": sql,
        "constraint_trace": list(TRACE),
        "values": [{"label": "n", "value": 12}],
        "rows": [{"n": 12}],
        "assumptions": [],
        "space_id": "space-expl",
        "session_id": "ses-expl",
    }
    env.update(kwargs)
    return build_abstain(
        reason="shape_misfit",
        question="stock value by category",
        sql=sql,
        stage="shape",
        demote=env,
        text="I cannot certify that shape.",
        abstain_reason="shape_misfit",
    )


def test_flag_off_demote_discards_sql_and_adds_no_explain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    out = _demote()
    assert "explain" not in out
    assert out["sql_used"] is None
    assert out["constraint_trace"] == []
    assert out["badge"] == "ABSTAIN"
    assert out["abstained"] is True


def test_demote_keeps_granted_sql_and_lists_redacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(FLAG, "1")
    owner = _Owner()
    token = begin_grant_turn(owner, "space-expl")
    note_turn_grants(owner, "space-expl", {"inventory", "products"})
    try:
        out = _demote()
    finally:
        end_grant_turn(token)
    assert out["sql_used"] is None
    assert out["constraint_trace"] == []
    assert out["badge"] == "ABSTAIN"
    block = out["explain"]
    attempts = block["attempts"]
    assert attempts, "demote must keep what was tried"
    sql = str(attempts[0].get("sql") or "")
    assert "inventory" in sql
    assert "shipments" not in sql
    assert attempts[0].get("constraint_trace") == TRACE
    notes = " ".join(str(item) for item in block.get("redacted") or [])
    assert "ungranted" in notes
    assert "1 " in notes or "hidden" in notes
    assert "shipments" not in notes

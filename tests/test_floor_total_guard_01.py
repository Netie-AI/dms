"""F-TBD-104 floor check 1: TOTAL-GUARD-01 runs on the DMS AI floor too.

Until this fix the floor (``DMS_AI_FLOOR=1``) checked grant, read-only and
explain and then ran whatever the model wrote. A SUM over a window total reads
every input value once per row: on the demo inventory it served N times the
real stock as a figure. The generative path has refused that class since
dms#531; the floor did not.

Now the floor runs ``repeated_input_reason`` after the SQL checks. A statement
it refuses is a miss the model is told about and may repair. If the model never
writes a clean statement, the ask abstains with no figure.

Every assertion is on the envelope from ``POST /v1/chat/ask`` (CLAUDE.md rules
10 and 10a): ``assert_envelope_valid``, the rendered ``text``, the returned
``rows`` and ``sql_used``. The model is a stand-in OpenVault; submit runs the
SQL on the seeded demo warehouse.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from cortex_contract.execution import QueryResult
from dms_core import ov_chat
from dms_executor.demo_warehouse import execute_sql
from dms_executor.envelope import assert_envelope_valid
from test_ov_wait_01 import _OV, _SPACE, _ask_client, _reply

_QUESTION = "What is the total stock in kg across all inventory?"
# The window total, summed once per inventory row: N x the real figure.
_FANNED = (
    "SELECT SUM(w) AS total_kg FROM "
    "(SELECT SUM(quantity_kg) OVER () AS w FROM inventory)"
)
_CLEAN = "SELECT SUM(quantity_kg) AS total_kg FROM inventory"


class _Cortex:
    """Submit executes on the demo warehouse the ask client seeded."""

    def __init__(self) -> None:
        self.db: Path | None = None
        self.submits: list[str] = []
        self.calls: list[str] = []

    def compute_insights(self, question: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("compute_insights")
        return {"ontology": {"metrics": []}}

    def submit(self, req: Any) -> QueryResult:
        plan = getattr(req, "plan", None)
        kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
        if kind != "sql":
            return QueryResult(ok=True, status="bound", run_id="run_bind")
        body = getattr(req, "body", None)
        sql = body.get("sql") if isinstance(body, dict) else None
        assert isinstance(sql, str) and self.db is not None
        self.submits.append(sql)
        rows = execute_sql(sql, path=self.db, product=True)
        return QueryResult(ok=True, status="ok", run_id="run_floor_tg", output={"rows": rows})

    def ledger_append(self, req: Any) -> Any:
        from cortex_client.models import LedgerAppendResponse

        return LedgerAppendResponse(entry_id="led_floor_tg", hash="hash_floor_tg")

    def ask(self, req: Any) -> Any:
        raise AssertionError("contract ask must not run on the floor")


def _sql_reply(sql: str) -> tuple[int, Any, dict[str, str]]:
    return (200, _reply(f"```sql\n{sql}\n```"), {})


def _ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replies: list[str]
) -> tuple[dict[str, Any], _Cortex, _OV, float]:
    monkeypatch.setattr(ov_chat, "_sleep", lambda _s: None)
    cortex = _Cortex()
    ov = _OV([_sql_reply(sql) for sql in replies])
    monkeypatch.setattr(httpx, "post", ov)
    client = _ask_client(tmp_path, monkeypatch, cortex)  # type: ignore[arg-type]
    cortex.db = tmp_path / "ov_wait.duckdb"
    real = execute_sql(_CLEAN, path=cortex.db, product=True)[0]["total_kg"]
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={"question": _QUESTION, "space_id": _SPACE, "session_id": "ses_floor_tg"},
        )
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, dict)
    assert_envelope_valid(body)
    return body, cortex, ov, float(real)


def _figures(text: str) -> str:
    return text.replace(",", "")


def test_fanned_total_is_repaired_and_the_real_total_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, cortex, ov, real = _ask(tmp_path, monkeypatch, [_FANNED, _CLEAN])
    fanned = float(execute_sql(_FANNED, path=cortex.db, product=True)[0]["total_kg"])
    assert fanned > real * 2  # the demo has more than two inventory rows

    # The fanned statement never ran; the model was asked again and its clean
    # statement is the one served.
    assert _FANNED not in cortex.submits
    assert cortex.submits == [_CLEAN]
    assert len(ov.calls) == 2
    assert body["abstained"] is False, body["text"]
    assert body["sql_used"] == _CLEAN
    assert len(body["rows"]) == 1
    assert float(body["rows"][0]["total_kg"]) == pytest.approx(real)
    shown = _figures(body["text"])
    assert f"{fanned:.0f}" not in shown and f"{fanned:,.0f}".replace(",", "") not in shown
    assert any(f"{real:.{p}f}" in shown for p in (0, 1, 2)), body["text"]
    blob = " ".join(str(a) for a in body.get("assumptions") or [])
    assert "total_guard" in blob


def test_model_that_only_fans_out_abstains_with_no_figure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, cortex, _ov, _real = _ask(tmp_path, monkeypatch, [_FANNED])

    assert cortex.submits == []
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["values"] == []
    assert body["rows"] == []
    assert body["sql_used"] is None
    blob = " ".join(str(a) for a in body.get("assumptions") or [])
    assert "repeated_input" in blob, blob

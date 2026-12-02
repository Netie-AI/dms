"""SERVE-DEADLINE-01 (F135, regression of dms#317 GEN-TIMEOUT-01, dms#276 lane).

The whole-ask clock (``default_serving_deadline_s``) priced every Insights leg
at the 8s constant and ignored ``DMS_INSIGHTS_TIMEOUT_S``. Live at ebe65ccd,
with the leg timeout at 45s, ``POST /v1/chat/ask`` returned 200 after 40.4s
with abstain ``serving_deadline_reserve`` although Cortex had returned SQL.

The generate leg here takes 30s on a fake ask clock: the stub moves the
``time.monotonic`` that ``dms_executor`` and ``lake_registry`` read by 30s,
so the test does not sleep. Every assertion is on the customer envelope.
The wire is Cortex ``/v1/insights`` behind a fake ``httpx.Client``, run
through the real ``compute_insights``. The warehouse is a temp DuckDB file.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from cortex_client.compute import COMPUTE_PATH, compute_insights
from cortex_client.models import AskRequest, AskResponse, LedgerAppendRequest, LedgerAppendResponse
from cortex_contract.execution import Manifest, QueryResult
from dms_executor import Executor
from dms_executor.demo_warehouse import connect_file, ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.lake_registry import SERVING_DEADLINE_RESERVE_REASON
from dms_executor.manifest import ManifestMinter, SessionAcl

_BASE = "http://127.0.0.1:1"
_KEY = "fake-steward-key-for-serve-deadline-tests"
_Q = "How many locations do we have?"
_SQL = "SELECT COUNT(*) AS location_count FROM locations"
_SQL_WIRE = {
    "phase": "generate",
    "generative": {"sql": _SQL, "ok": True, "stamp": {"impl": "stub-f135"}},
    "served_provider": "prov-f135",
    "served_model": "model-f135",
}
#: The generate leg's duration on the fake clock. Above the old 24.55s
#: whole-ask default, inside one 45s leg.
_LEG_S = 30.0


class _Clock:
    """``time`` stand-in: ``monotonic`` runs ``offset`` seconds ahead."""

    def __init__(self) -> None:
        self.offset = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self.offset

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


class _Http:
    """Fake httpx.Client: each generate POST costs ``_LEG_S`` on the clock."""

    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.calls: list[str] = []

    def __call__(self, *a: Any, **k: Any) -> _Http:
        return self

    def __enter__(self) -> _Http:
        return self

    def __exit__(self, *a: Any) -> None:
        return None

    @staticmethod
    def _resp(body: dict[str, Any]) -> Any:
        return SimpleNamespace(status_code=200, json=lambda: body)

    def post(self, url: str, json: Any = None, headers: Any = None) -> Any:
        self.calls.append("POST " + url)
        if str(url).endswith(COMPUTE_PATH):
            raise AssertionError("ask lane must never POST /dms/query")
        self.clock.offset += _LEG_S
        return self._resp(_SQL_WIRE)

    def get(self, url: str, params: Any = None, headers: Any = None) -> Any:
        self.calls.append("GET " + url)
        return self._resp({"phase": "ontology", "ontology": {"metrics": []}})


@dataclass
class _Cortex:
    fake: _Http
    db: Path
    asks: list[AskRequest] = field(default_factory=list)

    def close(self) -> None:
        """The app lifespan closes ``app.state.cortex``; nothing is held."""

    def compute_insights(self, question: str, **kwargs: Any) -> dict[str, Any] | None:
        with patch("cortex_client.compute.httpx.Client", self.fake):
            return compute_insights(
                _BASE,
                question=question,
                session_id=kwargs.get("session_id"),
                space_id=kwargs.get("space_id"),
                ontology=kwargs.get("ontology"),
                api_key=_KEY,
            )

    def submit(self, req: Any) -> QueryResult:
        plan = getattr(req, "plan", None)
        kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
        body = getattr(req, "body", None)
        sql = body.get("sql") if isinstance(body, dict) else None
        if kind != "sql" or not sql:
            return QueryResult(ok=True, status="bound", run_id="run_f135_bind")
        con = connect_file(self.db)
        try:
            cur = con.execute(str(sql))
            cols = [str(c[0]) for c in (cur.description or [])]
            rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
        finally:
            con.close()
        return QueryResult(ok=True, status="ok", run_id="run_f135_sql", output={"rows": rows})

    def ledger_append(self, req: LedgerAppendRequest) -> LedgerAppendResponse:
        return LedgerAppendResponse(entry_id="led_f135", hash="hash_f135")

    def ask(self, req: AskRequest) -> AskResponse:
        self.asks.append(req)
        raise AssertionError("contract ask: the generate SQL should have answered")


@pytest.fixture()
def minter() -> ManifestMinter:
    m = ManifestMinter()

    def _mint(acl: SessionAcl) -> Manifest:
        return Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            pool_id=acl.pool_id,
            issuer_key_id="test-kid",
            allowed_paths=list(acl.allowed_paths),
            row_predicates=dict(acl.row_predicates),
            issued_at="2026-11-06T00:00:00+00:00",
            expires_at="2026-11-06T01:00:00+00:00",
            signature="dGVzdHNpZw",
        )

    m.mint_manifest = _mint  # type: ignore[method-assign]
    m.fetch_intermediate = lambda: None  # type: ignore[method-assign, assignment, misc]
    m.close = lambda: None  # type: ignore[method-assign]
    m.invalidate = lambda *_a, **_k: None  # type: ignore[method-assign]
    return m


def _chat_ask(
    tmp_path: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, Any], _Cortex, int]:
    from dms_api import settings as settings_mod
    from dms_api.app import create_app
    from fastapi.testclient import TestClient

    db = tmp_path / "f135.duckdb"
    ensure_demo_warehouse(db)
    con = connect_file(db)
    try:
        row = con.execute(_SQL).fetchone()
    finally:
        con.close()
    assert row is not None
    expected = int(row[0])

    clock = _Clock()
    monkeypatch.setattr("dms_executor.time", clock)
    monkeypatch.setattr("dms_executor.lake_registry.time", clock)
    monkeypatch.setenv("DMS_ASK_MODE", "live")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.setenv("CORTEX_API_KEY", _KEY)
    monkeypatch.delenv("DMS_SERVING_DEADLINE_S", raising=False)
    monkeypatch.delenv("DMS_INSIGHTS_CALL_CAP", raising=False)
    cortex = _Cortex(fake=_Http(clock), db=db)
    settings_mod.get_settings.cache_clear()
    try:
        app = create_app()
        app.state.ask_service = Executor(  # type: ignore[arg-type]
            cortex=cortex, minter=minter, warehouse_path=db
        )
        app.state.cortex = cortex
        res = TestClient(app).post(
            "/v1/chat/ask", json={"question": _Q, "session_id": "ses_f135"}
        )
    finally:
        settings_mod.get_settings.cache_clear()
    assert res.status_code == 200, res.text
    body = res.json()
    assert isinstance(body, dict)
    assert clock.offset >= _LEG_S, "the generate leg never ran"
    return body, cortex, expected


def test_raised_leg_timeout_serves_sql_cortex_returned_after_30s(
    tmp_path: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Must-fail on ebe65ccd: the envelope is ``serving_deadline_reserve``."""
    monkeypatch.setenv("DMS_INSIGHTS_TIMEOUT_S", "45")
    body, cortex, expected = _chat_ask(tmp_path, minter, monkeypatch)
    print(
        "CASE f135 timeout=45 leg=30s "
        f"abstained={body['abstained']} badge={body['badge']} "
        f"reason={body.get('abstain_reason')} "
        f"legs={body.get('generate_legs')} serving_deadline_s={body.get('serving_deadline_s')} "
        f"rows={body['rows']} text={body['text']!r}"
    )
    assert_envelope_valid(body)
    assert SERVING_DEADLINE_RESERVE_REASON not in str(body.get("abstain_reason"))
    assert SERVING_DEADLINE_RESERVE_REASON not in str(body.get("assumptions"))
    assert body["abstained"] is False, (body.get("abstain_reason"), body.get("text"))
    assert body["rows"] == [{"location_count": expected}]
    # The rendered sentence states the figure the returned row carries.
    assert f"location_count={expected}" in body["text"]
    assert body["generate_legs"]["legs"][0]["returned"] == "sql"
    assert cortex.asks == []


def test_unset_leg_timeout_keeps_the_24_55_clock(
    tmp_path: Path, minter: ManifestMinter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unset env: unchanged. A 30s leg is past 24.55, so the ask abstains named."""
    monkeypatch.delenv("DMS_INSIGHTS_TIMEOUT_S", raising=False)
    body, cortex, _expected = _chat_ask(tmp_path, minter, monkeypatch)
    assert_envelope_valid(body)
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body.get("abstain_reason") == SERVING_DEADLINE_RESERVE_REASON
    assert body.get("serving_deadline_s") == pytest.approx(24.55)
    assert body["rows"] == []
    assert not body.get("values")
    assert cortex.asks == []
    print(
        "CASE f135 timeout=unset leg=30s "
        f"abstained={body['abstained']} reason={body.get('abstain_reason')} "
        f"serving_deadline_s={body.get('serving_deadline_s')}"
    )

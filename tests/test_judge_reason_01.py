"""JUDGE-REASON-01: a QUALIFIER_AI ask-back always names why, on the customer envelope.

Live 52 on the VM (dms 7731396, dms#638): 14 ask-backs on answerable questions
read ``unspecified``. Some were the generic "Confirm whether this SQL answers
the question." on one-word rephrasings: the judge call had failed, and the
failure became a question about the SQL. Now a failed call is
``judge_unavailable:<code>`` and says the check could not run, an unreadable
reply is ``judge_unparseable``, and a real verdict is ``qualifier_ai:<kind>``.
Asserted on ``POST /v1/chat/ask`` (rules 10/10a).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

OPS_SPACE = "dddddddd-dddd-dddd-dddd-dddddddddddd"
ASKED = "How many SKUs do we have in inventory?"
SQL = "SELECT COUNT(DISTINCT sku) AS sku_count FROM inventory"
_CONFIRM = "Confirm whether this SQL answers the question."


def _ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    judge: Any,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """POST /v1/chat/ask with the judge on. The model SQL is planted; nothing is live."""
    from cortex_client import CortexClient
    from cortex_contract.execution import Manifest
    from dms_api.app import create_app
    from dms_api.settings import Settings, get_settings
    from dms_executor import Executor, qualifier_ai
    from dms_executor.demo_warehouse import ensure_demo_warehouse
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.manifest import ManifestMinter, SessionAcl
    from dms_executor.reconfirm import _reset_reconfirm

    _reset_reconfirm()
    monkeypatch.setenv("DMS_PIPELINE_FAILURE_JSONL", str(tmp_path / "failures.jsonl"))
    monkeypatch.setenv("DMS_QUALIFIER_AI", "1")
    bodies: list[dict[str, Any]] = []

    def transport(body: dict[str, Any]) -> Any:
        bodies.append(body)
        return judge()

    monkeypatch.setattr(qualifier_ai, "default_transport", transport)

    class _Product(CortexClient):
        def compute_insights(self, _question: str, **_kwargs: Any) -> dict[str, Any]:
            return {"query_sql": SQL, "plan_source": "ontology_plan"}

        def complete(self, _prompt: str) -> str:
            return ASKED

        def ask(self, _req: Any) -> Any:
            raise AssertionError("contract ask")

        def submit(self, _req: Any) -> Any:
            raise AssertionError("a judged-out SQL was submitted")

        def ledger_append(self, _req: Any) -> Any:
            raise AssertionError("an ask-back appended a ledger row")

    class _RouteCortex:
        def complete(self, _prompt: str) -> str:
            return ASKED

    db = ensure_demo_warehouse(tmp_path / "warehouse.duckdb")
    minter = ManifestMinter()

    def _mint(acl: SessionAcl) -> Manifest:
        return Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            pool_id=acl.pool_id,
            issuer_key_id="test-kid",
            allowed_paths=list(acl.allowed_paths),
            row_predicates=dict(acl.row_predicates),
            issued_at="2026-07-30T00:00:00+00:00",
            expires_at="2026-07-30T01:00:00+00:00",
            signature="dGVzdHNpZw",
        )

    monkeypatch.setattr(minter, "mint_manifest", _mint)
    monkeypatch.setattr(minter, "fetch_intermediate", lambda: None)
    monkeypatch.setattr(minter, "close", lambda: None)
    monkeypatch.setattr(minter, "invalidate", lambda *_a, **_k: None)
    product = _Product("http://127.0.0.1:9")
    try:
        app = create_app()
        app.state.ask_service = Executor(cortex=product, minter=minter, warehouse_path=db)
        app.state.cortex = _RouteCortex()
        app.dependency_overrides[get_settings] = lambda: Settings(
            _env_file=None,  # type: ignore[call-arg]
            dms_ask_mode="live",
            dms_demo_fallback=False,
        )
        response = TestClient(app).post(
            "/v1/chat/ask",
            json={"question": ASKED, "session_id": "ses_judge", "space_id": OPS_SPACE},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    body = response.json()
    assert_envelope_valid(body)
    return body, bodies


def _no_figure(env: dict[str, Any]) -> None:
    assert env["abstained"] is True
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == []
    assert env["values"] == []
    assert env["sql_used"] is None
    assert env.get("abstain_reason") != "unspecified"


def test_a_failed_judge_call_is_named_not_asked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.qualifier_ai import QualifierCallError

    def judge() -> Any:
        raise QualifierCallError("ov_http_429")

    env, bodies = _ask(monkeypatch, tmp_path, judge)
    assert len(bodies) == 1
    _no_figure(env)
    assert env["abstain_reason"] == "judge_unavailable:ov_http_429"
    text = str(env.get("text") or "")
    assert "could not run the answer check" in text
    assert _CONFIRM not in text


def test_an_unreadable_judge_reply_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env, _bodies = _ask(monkeypatch, tmp_path, lambda: {"verdict": "fine"})
    _no_figure(env)
    assert env["abstain_reason"] == "judge_unparseable"
    text = str(env.get("text") or "")
    assert "could not run the answer check" in text
    assert _CONFIRM not in text


def test_an_unsure_verdict_keeps_its_question_and_its_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked_back = "Should SKUs with zero quantity on hand be counted?"
    reply = {
        "requirements": [{"requirement": asked_back, "verdict": "unsure", "sql_fragment": None}],
        "suggested_question": "How many SKUs have stock on hand?",
    }
    env, _bodies = _ask(monkeypatch, tmp_path, lambda: json.loads(json.dumps(reply)))
    _no_figure(env)
    assert env["abstain_reason"] == "qualifier_ai:unsure"
    text = str(env.get("text") or "")
    assert asked_back in text
    assert _CONFIRM not in text

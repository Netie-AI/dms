"""ASKBACK-FIX-03: a slow, failed or down model says exactly that.

Found by the mock client sale: with the model lane down or slow the ask fell
through to other paths and ended in "could not complete", then Yes/No, then
"not found in the database". Assertions are on the envelope the chat route serves.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import duckdb
import pytest
from cortex_client.models import AskResponse
from cortex_contract import Manifest
from dms_core.ov_chat import OvCallError
from dms_executor import Executor
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter, SessionAcl
from dms_executor.reconfirm import apply_reconfirm

SENTENCE = "The AI model did not answer, so no figure was worked out and none was made up."
_Q = "How much stock is in each warehouse?"

class _Engine:
    """A Cortex that is up and finds nothing. Only the model is missing."""

    def ask(self, req: Any) -> AskResponse:
        return AskResponse(
            answer="I could not answer that.", badge="ABSTAIN", abstained=True, audit_id="aud_1"
        )

    def __getattr__(self, name: str) -> Any:
        def _nothing(*_args: Any, **_kwargs: Any) -> None:
            return None

        return _nothing


FAILURES = {
    "unreachable": OvCallError("ov_unreachable"),
    "too_slow": OvCallError("ov_timeout", timed_out=True),
    "server_error": OvCallError("ov_http_502", status=502),
}


def _minter() -> ManifestMinter:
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
            issued_at="2026-10-30T00:00:00+00:00",
            expires_at="2026-10-30T01:00:00+00:00",
            signature="dGVzdHNpZw",
        )

    minter.mint_manifest = _mint  # type: ignore[method-assign]
    minter.fetch_intermediate = lambda: None  # type: ignore[method-assign]
    return minter


def _ask(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception) -> dict[str, Any]:
    monkeypatch.setenv("DMS_PLAIN_PATH", "1")
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE stock (warehouse VARCHAR, qty INTEGER)")
    con.execute("INSERT INTO stock VALUES ('KL1', 120)")
    con.close()

    def _down(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise error

    monkeypatch.setattr("dms_executor.plain_path.ov_chat", _down)
    executor = Executor(warehouse_path=db, dialect="duckdb", cortex=_Engine(), minter=_minter())
    executor.grantable_tables = lambda space_id=None: ["stock"]  # type: ignore[method-assign]
    env = executor.live_ask(_Q, space_id="s", session_id="t")
    return executor.offer_reconfirm(env, question=_Q, space_id="s", session_id="t")


@pytest.mark.parametrize("kind", sorted(FAILURES))
def test_model_failure_is_said_and_offers_no_yes_no(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    env = _ask(tmp_path, monkeypatch, FAILURES[kind])
    assert_envelope_valid(env)
    text = str(env["text"])
    assert text.startswith(SENTENCE), text
    assert not re.search(r"\d", text), text
    assert env["abstained"] is True and env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and not env.get("values")
    assert "reconfirm" not in env and not env.get("clarify")


@pytest.mark.parametrize(
    "reason", ["serving_deadline_exceeded", "serving_deadline_reserve", "OvCallError"]
)
def test_a_time_or_model_failure_gets_no_yes_no(reason: str) -> None:
    from dms_executor.abstain import build_abstain

    env = build_abstain(
        reason=reason,
        question=_Q,
        stage="test",
        answer_id="ans_t",
        text="I can't answer this right now.",
        rows=[],
        assumptions=[reason],
        route="abstain",
        ask_mode="live",
    )
    out = apply_reconfirm(
        env,
        question=_Q,
        space_id="s",
        session_id="t",
        tables=None,
        ask_path=None,
        ontology="",
        schema="stock.qty",
        complete=lambda _p: "a suggestion",
    )
    assert "reconfirm" not in out
    assert out["text"] == "I can't answer this right now."

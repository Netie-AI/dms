"""JUDGE-PARSE-01: a judge reply that carries every verdict is read, loose wrapping and all.

A2's armed 52 on dms e0d9df22 (judge on, DMS_SCALE_BUDGET): 9 of 19 ask-backs
were ``judge_unparseable`` on answerable questions, while OpenVault showed the
model returning 200. The parser threw away a whole reply for prose around the
object, a fence that was not the first line, a number where text was asked
for, or one honored item with no wording.

The raw replies were not kept, so the shapes below are the harmless variants
the old parser refused, not the 9 replies themselves. A failed parse now
leaves one line in the pipeline failure JSONL (which check failed, the finish
reason, the reply's head and tail) so the next armed run shows the real ones.

The other half is unchanged: a missing or unknown verdict, a reply cut off
mid-object, or a partial pass never serves. Asserted on ``POST /v1/chat/ask``
(rules 10/10a).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient

OPS = "dddddddd-dddd-dddd-dddd-dddddddddddd"
ASKED = "How many SKUs do we have in inventory?"
SQL = "SELECT COUNT(DISTINCT sku) AS sku_count FROM inventory"

_HONORED = {
    "requirements": [
        {
            "requirement": "count each SKU once",
            "verdict": "honored",
            "sql_fragment": "COUNT(DISTINCT sku)",
        }
    ],
    "suggested_question": None,
    "fixed_sql": None,
}


def _chat(content: Any, finish: str = "stop") -> dict[str, Any]:
    """The OpenAI-shaped body OpenVault returns."""
    return {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish,
            }
        ]
    }


_OBJ = json.dumps(_HONORED)

#: Replies that carry every verdict, each honored. The old parser refused all of them.
READABLE: dict[str, Any] = {
    "prose_before": _chat("Here is my review of the SQL.\n\n" + _OBJ),
    "fence_after_prose": _chat("Review:\n```json\n" + _OBJ + "\n```"),
    "fence_then_prose": _chat("```json\n" + _OBJ + "\n```\nThe SQL counts each SKU once."),
    "text_parts": _chat([{"type": "text", "text": _OBJ[:20]}, {"type": "text", "text": _OBJ[20:]}]),
    "bare_list": _chat(json.dumps(_HONORED["requirements"])),
    "numeric_literal": _chat(
        json.dumps(
            {
                "requirements": [
                    {
                        "requirement": "every SKU, no stock filter",
                        "verdict": "honored",
                        "column": "inventory.quantity_kg",
                        "literal": 0,
                    }
                ]
            }
        )
    ),
    "fragment_as_list": _chat(
        json.dumps(
            {
                "requirements": [
                    {
                        "requirement": "count each SKU once",
                        "verdict": "honored",
                        "sql_fragment": ["COUNT(DISTINCT sku)", "FROM inventory"],
                    }
                ]
            }
        )
    ),
    "suggested_not_text": _chat(json.dumps({**_HONORED, "suggested_question": {}})),
    "honored_without_words": _chat(
        json.dumps(
            {
                "requirements": [
                    {"verdict": "honored"},
                    {"requirement": "count each SKU once", "verdict": "Honoured"},
                ]
            }
        )
    ),
}

#: Replies that must not serve, and the reason each one is named.
UNREADABLE: dict[str, tuple[Any, str]] = {
    "verdict_missing": (
        _chat(
            json.dumps(
                {
                    "requirements": [
                        {"requirement": "count each SKU once", "verdict": "honored"},
                        {"requirement": "only SKUs in stock"},
                    ]
                }
            )
        ),
        "judge_unparseable",
    ),
    "verdict_unknown": (
        _chat(json.dumps({"requirements": [{"requirement": "count SKUs", "verdict": "pass"}]})),
        "judge_unparseable",
    ),
    "cut_off": (_chat(_OBJ[: len(_OBJ) // 2], finish="length"), "judge_unparseable"),
    "prose_only": (_chat("The SQL looks right to me."), "judge_unparseable"),
    "empty_requirements": (_chat(json.dumps({"requirements": []})), "judge_unparseable"),
    "partial_pass": (
        _chat(
            json.dumps(
                {
                    "requirements": [
                        {"requirement": "only SKUs in stock", "verdict": "partially honored"}
                    ]
                }
            )
        ),
        "qualifier_ai:not_honored",
    ),
    "unworded_block": (
        _chat(
            json.dumps(
                {
                    "requirements": [
                        {"requirement": "count each SKU once", "verdict": "honored"},
                        {"verdict": "not_honored"},
                    ]
                }
            )
        ),
        "qualifier_ai:not_honored",
    ),
}


def _ask(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reply: Callable[[], Any]
) -> tuple[dict[str, Any], Path, list[str]]:
    """POST /v1/chat/ask with the judge on. The model SQL is planted; nothing is live."""
    from cortex_client import CortexClient
    from cortex_client.models import LedgerAppendResponse
    from cortex_contract.execution import Manifest, QueryResult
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
    monkeypatch.setattr(qualifier_ai, "default_transport", lambda _body: reply())
    db = ensure_demo_warehouse(tmp_path / "warehouse.duckdb")
    executed: list[str] = []

    class _Product(CortexClient):
        def compute_insights(self, _question: str, **_kwargs: Any) -> dict[str, Any]:
            return {"query_sql": SQL, "plan_source": "ontology_plan"}

        def complete(self, _prompt: str) -> str:
            return ASKED

        def ask(self, _req: Any) -> Any:
            raise AssertionError("contract ask")

        def submit(self, req: Any) -> QueryResult:
            sql = str((getattr(req, "body", None) or {}).get("sql") or "")
            plan = getattr(req, "plan", None)
            kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
            if kind != "sql":
                return QueryResult(ok=True, status="bound", run_id="run_bind")
            executed.append(sql)
            con = duckdb.connect(str(db), read_only=True)
            try:
                cur = con.execute(sql)
                cols = [str(c[0]) for c in cur.description or []]
                rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
            finally:
                con.close()
            return QueryResult(ok=True, status="ok", run_id="run_jp", output={"rows": rows})

        def ledger_append(self, _req: Any) -> LedgerAppendResponse:
            return LedgerAppendResponse(entry_id="led_jp", hash="hash_jp")

    class _RouteCortex:
        def complete(self, _prompt: str) -> str:
            return ASKED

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
            json={"question": ASKED, "session_id": "ses_jp", "space_id": OPS},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    env = response.json()
    assert_envelope_valid(env)
    return env, db, executed


def _count(db: Path) -> int:
    con = duckdb.connect(str(db), read_only=True)
    try:
        row = con.execute(SQL).fetchone()
    finally:
        con.close()
    assert row is not None
    return int(row[0])


def _records(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "failures.jsonl"
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


@pytest.mark.parametrize("name", sorted(READABLE))
def test_a_reply_that_carries_every_verdict_serves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    reply = READABLE[name]
    env, db, executed = _ask(monkeypatch, tmp_path, lambda: json.loads(json.dumps(reply)))
    assert env["abstained"] is False, (name, env.get("abstain_reason"), env.get("text"))
    expected = _count(db)
    assert env["rows"] == [{"sku_count": expected}], name
    assert executed == [SQL], name
    assert str(expected) in str(env.get("text") or ""), (name, env.get("text"))
    assert not [r for r in _records(tmp_path) if r.get("stage") == "judge_unparseable"], name


@pytest.mark.parametrize("name", sorted(UNREADABLE))
def test_a_missing_verdict_or_a_cut_reply_never_serves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    reply, reason = UNREADABLE[name]
    env, _db, executed = _ask(monkeypatch, tmp_path, lambda: json.loads(json.dumps(reply)))
    assert env["abstained"] is True, (name, env.get("text"))
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert executed == [], name
    assert env["abstain_reason"] == reason, (name, env.get("abstain_reason"))
    records = [r for r in _records(tmp_path) if r.get("stage") == "judge_unparseable"]
    if reason == "judge_unparseable":
        assert "could not run the answer check" in str(env.get("text") or "")
        assert records and records[0]["why"], (name, records)
        assert "SKUs in stock" not in json.dumps(records), (name, records)
    else:
        assert not records, (name, records)


def test_a_cut_off_reply_is_recorded_with_its_finish_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reply, _reason = UNREADABLE["cut_off"]
    _ask(monkeypatch, tmp_path, lambda: json.loads(json.dumps(reply)))
    (record,) = [r for r in _records(tmp_path) if r.get("stage") == "judge_unparseable"]
    assert record["finish_reason"] == "length"
    assert record["why"] == "not_json"
    # The shape of the cut, and no text from the reply: it can echo customer values.
    cut = _OBJ[: len(_OBJ) // 2]
    assert record["chars"] == len(cut)
    assert record["first_char"] == "{"
    assert record["open_braces"] > record["close_braces"]
    assert "count each SKU once" not in json.dumps(record)


def test_a_readable_object_with_a_missing_verdict_is_recorded_by_shape_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reply, _reason = UNREADABLE["verdict_missing"]
    _ask(monkeypatch, tmp_path, lambda: json.loads(json.dumps(reply)))
    (record,) = [r for r in _records(tmp_path) if r.get("stage") == "judge_unparseable"]
    assert record["why"] == "verdict_missing_or_unknown"
    assert record["top"] == "object" and record["items"] == 2
    assert record["verdicts"] == ["honored", "<missing>"]
    assert record["item_types"]["requirement"] == ["str"]
    blob = json.dumps(record)
    assert "only SKUs in stock" not in blob and "count each SKU once" not in blob

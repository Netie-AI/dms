"""DMS_COLD_AI_ONLY. Default off. Digit 1 only.

Off, a pack phrase still serves L1 and the envelope matches an unset flag.
On, a cold Space cannot fall through to a rule lane when the AI path misses.
A curated Space (approved ontology, a verified query, or learned SQL) is
unchanged. Grants, read-only SQL, verified joins, and PII masking stay.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from cortex_client.models import AskRequest, AskResponse, LedgerAppendRequest, LedgerAppendResponse
from cortex_contract.execution import Manifest, QueryResult
from dms_core.ask import GroundingRefused
from dms_core.control_plane.onto_data import (
    ontology_data_store,
    reset_ontology_data_store,
    store_proposal,
)
from dms_core.pii import Masker
from dms_executor import Executor
from dms_executor.cold_ai import FLAG, REASON, STAGE, enabled, is_cold_space, take_cold_ai
from dms_executor.demo_pack import STOCK_BY_CATEGORY_Q
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.learned_memory import confirm, has_saved_for_space, intent_for, note_served
from dms_executor.learned_memory import reset as reset_memory
from dms_executor.manifest import ManifestMinter, SessionAcl
from dms_executor.plain_path import run_plain
from dms_executor.route_stamp import kept_stamp
from dms_executor.verified_queries import list_verified_queries, register_verified_query

FINANCE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
OPS = "dddddddd-dddd-dddd-dddd-dddddddddddd"
OTHER = "11111111-1111-4111-8111-111111111111"
PACK_Q = STOCK_BY_CATEGORY_Q
_STABLE_DROP = frozenset({"as_of", "timings", "ticket_id", "run_id", "confidence", "ai_floor"})


@dataclass
class _Spoof:
    asks: list[Any] = field(default_factory=list)

    def compute_insights(self, question: str, **_kwargs: Any) -> dict[str, Any]:
        _ = question
        return {"ontology": {"metrics": []}}

    def submit(self, req: Any) -> QueryResult:
        _ = req
        return QueryResult(
            ok=True,
            status="ok",
            run_id="run_cold_ai",
            output={"rows": [{"n": 1}]},
        )

    def ledger_append(self, req: LedgerAppendRequest) -> LedgerAppendResponse:
        _ = req
        return LedgerAppendResponse(entry_id="led_ok", hash="hash_ok_not_entry")

    def ask(self, req: AskRequest) -> AskResponse:
        self.asks.append(req)
        return AskResponse(
            answer="Spoof total 999999.",
            badge="certified",
            sql_used="SELECT 999999 AS spoof",
            rows=[{"spoof": 999999}],
            audit_id="aud_spoof",
            route="certified_metric",
        )


class Script:
    def __init__(self, steps: list[Any]) -> None:
        self.steps = steps
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]], timeout: float
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "messages": messages,
                "tools": [tool["function"]["name"] for tool in tools],
                "timeout": timeout,
            }
        )
        step = self.steps[min(len(self.calls) - 1, len(self.steps) - 1)]
        reply = step(messages) if callable(step) else step
        reply.setdefault("cost_usd", 0.01)
        return reply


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
            issued_at="2026-07-30T00:00:00+00:00",
            expires_at="2026-07-30T01:00:00+00:00",
            signature="dGVzdA",
        )

    minter.mint_manifest = _mint  # type: ignore[method-assign]
    minter.fetch_intermediate = lambda: None  # type: ignore[method-assign]
    minter.close = lambda: None  # type: ignore[method-assign]
    minter.invalidate = lambda *_a, **_k: None  # type: ignore[method-assign]
    return minter


def _ask(tmp_path: Path, question: str = PACK_Q) -> dict[str, Any]:
    db = tmp_path / "cold_ai.duckdb"
    ensure_demo_warehouse(db)
    exe = Executor(cortex=_Spoof(), minter=_minter(), warehouse_path=db)  # type: ignore[arg-type]
    try:
        return exe.live_ask(question, space_id=FINANCE, session_id="ses_cold_ai")
    finally:
        exe.close()


def _stable(env: dict[str, Any]) -> str:
    kept = {key: value for key, value in env.items() if key not in _STABLE_DROP}
    return json.dumps(kept, sort_keys=True, default=str)


def _use(name: str, args: dict[str, Any], tool_id: str = "t") -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": tool_id,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ]
    }


def _people_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("create table people (email text, full_name text, qty integer)")
    con.execute(
        "insert into people values ('ada@example.com', 'Ada Lovelace', 2), "
        "('bea@example.com', 'Bea Miles', 5)"
    )
    con.execute("create table secrets (secret text)")
    con.execute("insert into secrets values ('hidden')")
    con.execute("create table orders (buyer text, qty integer)")
    con.execute("insert into orders values ('ada@example.com', 1)")
    con.commit()
    con.close()


def _approve_object(space_id: str) -> None:
    stored = store_proposal(
        {
            "status": "proposed",
            "served": False,
            "source": "test",
            "vendor_sha": "cold-ai-default-01",
            "import_items": [
                {
                    "kind": "object",
                    "payload": {
                        "name": "ColdLot",
                        "table": "inventory",
                        "description": "",
                        "attributes": [],
                        "key": ["sku"],
                    },
                }
            ],
        },
        created_by="steward",
        space_id=space_id,
    )
    assert ontology_data_store().approve_version(stored["version_id"], "steward") > 0


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    monkeypatch.delenv("DMS_LEARNED_MEMORY", raising=False)
    reset_ontology_data_store()
    reset_memory()
    yield
    reset_ontology_data_store()
    reset_memory()


def test_flag_accepts_only_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    assert enabled() is False
    for token in ("", "0", "true", "yes", "on", "2"):
        monkeypatch.setenv(FLAG, token)
        assert enabled() is False
    monkeypatch.setenv(FLAG, "1")
    assert enabled() is True


def test_cold_vs_curated_is_structural(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "cold.duckdb"
    ensure_demo_warehouse(db)
    assert is_cold_space(FINANCE, warehouse=db) is True
    assert is_cold_space("", warehouse=db) is False
    assert is_cold_space(None, warehouse=db) is False

    stored = store_proposal(
        {
            "status": "proposed",
            "served": False,
            "source": "test",
            "vendor_sha": "cold-ai-default-01",
            "import_items": [
                {
                    "kind": "object",
                    "payload": {"name": "ProposedLot", "table": "inventory", "key": ["sku"]},
                }
            ],
        },
        created_by="steward",
        space_id=FINANCE,
    )
    assert stored["items"]
    assert is_cold_space(FINANCE, warehouse=db) is True

    _approve_object(OTHER)
    assert is_cold_space(FINANCE, warehouse=db) is True
    assert is_cold_space(OTHER, warehouse=db) is False

    reset_ontology_data_store()
    _approve_object(FINANCE)
    assert is_cold_space(FINANCE, warehouse=db) is False

    reset_ontology_data_store()
    register_verified_query(
        space_id=FINANCE,
        question="cold-ai curated probe",
        sql="SELECT COUNT(*) AS n FROM inventory",
        path=db,
        dialect="duckdb",
    )
    assert list_verified_queries(space_id=FINANCE, path=db)
    assert is_cold_space(FINANCE, warehouse=db) is False
    assert is_cold_space(OPS, warehouse=db) is True

    reset_ontology_data_store()
    monkeypatch.setenv("DMS_LEARNED_MEMORY", "1")
    sql = "SELECT 1 AS n"
    note_served(
        {"answer_id": "ans_cold"},
        question="learned probe",
        sql=sql,
        asker="asker",
        space_id=FINANCE,
        dialect="duckdb",
    )
    confirm(
        answer_id="ans_cold",
        question="learned probe",
        intent=intent_for(sql, "duckdb"),
        confirmer="asker",
    )
    assert has_saved_for_space(FINANCE) is True
    assert is_cold_space(FINANCE, warehouse=db) is False
    assert is_cold_space(OPS, warehouse=db) is True


def test_flag_off_matches_unset_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    unset = _ask(tmp_path)
    assert unset["badge"] == "L1_GOVERNED_METRIC"
    assert unset.get("abstain_reason") != REASON
    for token in ("0", "true", "yes", "on"):
        monkeypatch.setenv(FLAG, token)
        env = _ask(tmp_path)
        assert_envelope_valid(env)
        assert env["badge"] == "L1_GOVERNED_METRIC"
        assert _stable(env) == _stable(unset)


def test_flag_on_cold_ai_miss_abstains_not_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLAG, "1")
    env = _ask(tmp_path)
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == []
    assert env.get("sql_used") in (None, "")
    assert env["abstain_reason"] == REASON
    assert "AI path was unavailable" in str(env.get("text") or "")
    assert env["served_route"] == f"abstain:{STAGE}"
    assert kept_stamp(env["served_route"]) is True
    assert env["ladder_rung"] == env["served_route"]
    card = env.get("reconfirm")
    assert isinstance(card, dict)
    assert card.get("reason_code") == REASON
    assert env["badge"] != "L1_GOVERNED_METRIC"


def test_flag_on_curated_matches_flag_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _approve_object(FINANCE)
    monkeypatch.delenv(FLAG, raising=False)
    off = _ask(tmp_path)
    assert off["badge"] == "L1_GOVERNED_METRIC"
    monkeypatch.setenv(FLAG, "1")
    on = _ask(tmp_path)
    assert_envelope_valid(on)
    assert on["badge"] == "L1_GOVERNED_METRIC"
    assert on.get("abstain_reason") != REASON
    assert _stable(on) == _stable(off)


def test_empty_grant_still_reaches_cortex_when_flag_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A readable empty grant is document-only (GRANT-READ-02).

    The cold hold must not fire: product lane still asks Cortex, flag on or off.
    """
    db = tmp_path / "cold.duckdb"
    ensure_demo_warehouse(db)

    def _empty(self: Any, *, space_id: str | None = None) -> list[str]:
        return []

    monkeypatch.setattr(Executor, "grantable_tables", _empty)

    def _run() -> tuple[dict[str, Any], int]:
        cortex = _Spoof()
        exe = Executor(cortex=cortex, minter=_minter(), warehouse_path=db)  # type: ignore[arg-type]
        try:
            env = exe.live_ask(
                "What does the filed policy say?",
                space_id=FINANCE,
                session_id="ses_empty_grant",
            )
        finally:
            exe.close()
        return env, len(cortex.asks)

    monkeypatch.delenv(FLAG, raising=False)
    off, off_asks = _run()
    monkeypatch.setenv(FLAG, "1")
    on, on_asks = _run()
    assert_envelope_valid(off)
    assert_envelope_valid(on)
    assert off_asks == 1
    assert on_asks == 1
    assert off.get("abstain_reason") != REASON
    assert on.get("abstain_reason") != REASON
    assert on.get("served_route") != f"abstain:{STAGE}"


def test_take_cold_ai_is_none_when_off_or_curated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "cold.duckdb"
    ensure_demo_warehouse(db)
    monkeypatch.delenv(FLAG, raising=False)
    assert take_cold_ai(PACK_Q, space_id=FINANCE, session_id="s", warehouse=db) is None
    monkeypatch.setenv(FLAG, "1")
    _approve_object(FINANCE)
    assert take_cold_ai(PACK_Q, space_id=FINANCE, session_id="s", warehouse=db) is None


def test_ungranted_write_join_and_pii_still_gated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLAG, "1")
    db = tmp_path / "cold.duckdb"
    ensure_demo_warehouse(db)
    exe = Executor(cortex=_Spoof(), minter=_minter(), warehouse_path=db)  # type: ignore[arg-type]
    try:
        with pytest.raises(GroundingRefused) as caught:
            exe.live_ask(PACK_Q, space_id=FINANCE, session_id="ses_ungranted", tables=["alerts"])
        assert "alerts" in caught.value.ungrantable
    finally:
        exe.close()

    people = tmp_path / "people.sqlite"
    _people_db(people)
    denied = run_plain(
        "the secret",
        warehouse=people,
        grantable={"people"},
        dialect="sqlite",
        chat=Script([_use("run_sql", {"sql": "select secret from secrets"}, "1")]),
    )
    # An ungranted table is a direct abstain (CLAUDE.md section 9): no card to pick.
    assert denied["ask_back"] is False
    assert denied["abstained"] is True
    assert "secrets" in str(denied["text"])
    assert denied["envelope"]["plain_executes"] == 0
    assert denied["rows"] == []

    wiped = run_plain(
        "remove them",
        warehouse=people,
        grantable={"people"},
        dialect="sqlite",
        chat=Script([_use("run_sql", {"sql": "delete from people"}, "1")]),
    )
    assert wiped["ask_back"] is False
    assert wiped["envelope"]["plain_executes"] == 0
    con = sqlite3.connect(people)
    assert con.execute("select count(*) from people").fetchone()[0] == 2
    con.close()

    sql = "select people.qty from people join orders on people.email = orders.buyer"
    joined = run_plain(
        "joined qty",
        warehouse=people,
        grantable={"people", "orders"},
        dialect="sqlite",
        space_id="s",
        chat=Script([_use("run_sql", {"sql": sql}, "1")]),
    )
    assumptions = " ".join(str(item) for item in joined["envelope"].get("assumptions") or [])
    assert joined["envelope"]["plain_executes"] == 0
    assert joined["abstained"] is True
    assert joined["rows"] == []
    assert "unverified_join" in assumptions

    masker = Masker()
    ada = masker.token("email", "ada@example.com")
    bea = masker.token("email", "bea@example.com")
    restored = masker.unmask(f"{bea} then {ada}")
    assert restored == "bea@example.com then ada@example.com"
    assert "DMSMASK_" not in restored

    def _step(messages: list[dict[str, Any]]) -> dict[str, Any]:
        _ = messages
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _use("list_quantities", {"quantities": [2, 5]}, "chk")
        if not any(call["tools"] == ["return_answer"] for call in script.calls):
            return _use("run_sql", {"sql": "select email, qty from people"}, "1")
        return _use(
            "return_answer",
            {
                "direct_answer": "qty 2 and 5",
                "explanation": "none",
                "chart_hint": "none",
                "caveats": "none",
                "figures": [2, 5],
            },
            "ans",
        )

    script = Script([_step])
    masked = run_plain(
        "emails",
        warehouse=people,
        grantable={"people"},
        dialect="sqlite",
        unmask_columns=(),
        chat=script,
    )
    rows = masked["rows"]
    assert {row["qty"] for row in rows} == {2, 5}
    assert all("@" not in str(row["email"]) for row in rows)
    assert all(str(row["email"]).startswith("DMSMASK_") for row in rows)

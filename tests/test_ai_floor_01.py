"""DMS_AI_FLOOR is off unless the value is the digit 1.

Off, a pack phrase still serves L1 and the envelope matches an unset flag.
On, the fixed lanes do not run. The model SQL is executed when grant,
read-only, EXPLAIN, and shape pass. Ungranted and destructive SQL abstain
on the first call. A checker miss is fed back once, then role escalate.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from cortex_client.models import AskRequest, AskResponse, LedgerAppendRequest, LedgerAppendResponse
from cortex_contract.execution import Manifest, QueryResult
from dms_executor import Executor
from dms_executor.ai_floor import _context, enabled, offline_label
from dms_executor.demo_pack import STOCK_BY_CATEGORY_Q
from dms_executor.demo_warehouse import DEMO_TABLES, SERVING_DIALECT, ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter, SessionAcl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "verify"))

import grade52  # noqa: E402

FINANCE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
SKU_Q = "How many SKUs do we have in inventory?"
# GOLD-LEAK-01: SKU_Q is a graded question and was a pack phrase only because
# the ask path read the scoring fixture. PACK_Q is an in-code base metric.
PACK_Q = STOCK_BY_CATEGORY_Q
GOOD_SQL = "SELECT COUNT(*) AS n FROM inventory"
BAD_SQL = "SELECT nope FROM inventory"
DROP_SQL = "DROP TABLE inventory"
UNGRADED_SQL = "SELECT COUNT(*) AS n FROM not_a_real_table"
_STABLE_DROP = {"as_of", "timings", "ai_floor"}


@dataclass
class _Spoof:
    bodies: list[dict[str, Any]] = field(default_factory=list)
    insights: list[str] = field(default_factory=list)
    kwargs: list[dict[str, Any]] = field(default_factory=list)
    asks: list[Any] = field(default_factory=list)

    def compute_insights(self, question: str, **kwargs: Any) -> dict[str, Any]:
        self.insights.append(question)
        self.kwargs.append(dict(kwargs))
        if not self.bodies:
            return {"ontology": {"metrics": []}}
        body = self.bodies[min(len(self.insights) - 1, len(self.bodies) - 1)]
        return dict(body)

    def submit(self, req: Any) -> QueryResult:
        return QueryResult(
            ok=True,
            status="ok",
            run_id="run_sql",
            output={"rows": [{"n": 4}]},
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


def _ask(tmp_path: Path, cortex: _Spoof, question: str = SKU_Q) -> dict[str, Any]:
    db = tmp_path / "ai_floor.duckdb"
    ensure_demo_warehouse(db)
    exe = Executor(cortex=cortex, minter=_minter(), warehouse_path=db)  # type: ignore[arg-type]
    try:
        return exe.live_ask(question, space_id=FINANCE, session_id="ses_ai_floor")
    finally:
        exe.close()


def _model_body(sql: str) -> dict[str, Any]:
    return {
        "query_sql": sql,
        "served_model": "ov-routed",
        "served_provider": "openvault",
    }


def _stable(env: dict[str, Any]) -> str:
    kept = {key: value for key, value in env.items() if key not in _STABLE_DROP}
    return json.dumps(kept, sort_keys=True, default=str)


def test_flag_accepts_only_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_AI_FLOOR", raising=False)
    assert enabled() is False
    for token in ("", "0", "true", "yes", "on", "2"):
        monkeypatch.setenv("DMS_AI_FLOOR", token)
        assert enabled() is False
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    assert enabled() is True


def test_flag_off_matches_unset_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_AI_FLOOR", raising=False)
    unset = _ask(tmp_path, _Spoof(), PACK_Q)
    assert unset["badge"] == "L1_GOVERNED_METRIC"
    assert "ai_floor" not in unset
    for token in ("0", "true", "yes", "on"):
        monkeypatch.setenv("DMS_AI_FLOOR", token)
        env = _ask(tmp_path, _Spoof(), PACK_Q)
        assert_envelope_valid(env)
        assert env["badge"] == "L1_GOVERNED_METRIC"
        assert "ai_floor" not in env
        assert _stable(env) == _stable(unset)


def test_floor_serves_checked_model_sql_in_one_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    cortex = _Spoof(bodies=[_model_body(GOOD_SQL)])
    env = _ask(tmp_path, cortex)
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["badge"] == "L2_VALIDATED"
    assert env["sql_used"] == GOOD_SQL
    assert env["rows"]
    assert env["served_model"] == "ov-routed"
    assert env["plan_origin"] == "generate_sql"
    assert env["ladder_rung"] == "generate_sql"
    assert grade52.serve_path(env, GOOD_SQL) == "ai"
    assert env["ai_floor"]["calls"] == 1
    assert env["ai_floor"]["executes"] == 1
    assert env["ai_floor"]["stage"] == "generate"
    assert isinstance(env["ai_floor"]["ms"], int)
    assert "context" in env["ai_floor"]["stages_ms"]
    assert "generate" in env["ai_floor"]["stages_ms"]
    assert "check" in env["ai_floor"]["stages_ms"]
    assert "run" in env["ai_floor"]["stages_ms"]
    assert env["ai_floor"]["checks"] == [
        "grant",
        "read_only",
        "explain",
        "total_guard",
        "join_rule",
        "currency",
        "stated_values",
        "shape",
    ]
    assert len(cortex.insights) == 1
    prompt = cortex.insights[0]
    assert prompt.index("<tools>") < prompt.index("<question>")
    assert "<schema>" in prompt and "</schema>" in prompt
    assert "<ontology>" in prompt and "</ontology>" in prompt
    assert "<examples>" in prompt and "</examples>" in prompt
    assert "<question>" in prompt and SKU_Q in prompt
    assert "run_sql" in prompt
    assert "inventory" in prompt.lower()
    assert "MEASURES" in prompt
    assert "JOINS" in prompt
    assert "<tool_result>" not in prompt
    assert "sql_feedback" not in cortex.kwargs[0]
    posted = json.dumps(cortex.kwargs[0].get("ontology") or {})
    assert "floor_cache" not in posted
    assert "sql_vote_messages" not in posted
    assert "sql_vote_system" not in posted
    assert "cache_control" not in posted
    assert "floor_timeout_s" not in posted
    assert cortex.asks == []
    assert "route_hint" not in cortex.kwargs[0]
    assert "model" not in cortex.kwargs[0]


def test_ungranted_sql_gets_one_named_retry_then_abstains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F-TBD-104 N3: one retry naming the granted tables, then stop (was: no retry)."""
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    cortex = _Spoof(bodies=[_model_body(UNGRADED_SQL)])
    env = _ask(tmp_path, cortex, "List rows from a table this Space does not have")
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert env["rows"] == []
    assert env["sql_used"] is None
    assert len(cortex.insights) == 2
    retry = json.dumps([cortex.insights[1], cortex.kwargs[1]], default=str)
    assert "The granted tables are:" in retry
    assert "do not write SQL" in retry
    assert env["ai_floor"]["retried"] is True
    scrubbed = UNGRADED_SQL.replace("not_a_real_table", "")
    assert env["ai_floor"]["refused_sql"] == [scrubbed, scrubbed]
    assumptions = " ".join(str(item) for item in env.get("assumptions") or [])
    assert "ungranted" in assumptions or "sql_relation_not_granted" in assumptions


def test_destructive_sql_abstains_without_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    cortex = _Spoof(bodies=[_model_body(DROP_SQL)])
    env = _ask(tmp_path, cortex, "Remove the inventory table")
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert env["rows"] == []
    assert len(cortex.insights) == 1
    assumptions = " ".join(str(item) for item in env.get("assumptions") or [])
    assert "statement_not_allowed" in assumptions or "hostile_sql" in assumptions


def test_explain_miss_is_fed_back_then_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    cortex = _Spoof(bodies=[_model_body(BAD_SQL), _model_body(GOOD_SQL)])
    env = _ask(tmp_path, cortex, "How many inventory rows are there")
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["sql_used"] == GOOD_SQL
    assert env["ai_floor"]["calls"] == 2
    assert env["ai_floor"]["stage"] == "repair"
    assert "sql_feedback" not in cortex.kwargs[1]
    assert "route_hint" not in cortex.kwargs[1]
    repair = cortex.insights[1]
    assert "<tool_result>" in repair
    assert "nope" in repair
    assert "Binder" in repair or "explain" in repair
    assert "<schema>" in repair


def test_third_call_sends_escalate_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_core.ask_stream import bind_ask, clear_asks, finish_ask, wait_events

    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    clear_asks()
    token = bind_ask("floorescalate1")
    cortex = _Spoof(
        bodies=[
            {"ontology": {"metrics": []}},
            _model_body(BAD_SQL),
            _model_body(GOOD_SQL),
        ]
    )
    try:
        env = _ask(tmp_path, cortex, "How many inventory rows are there")
    finally:
        finish_ask(token)
    batch, _done = wait_events("floorescalate1", 0, 0.01)
    clear_asks()
    assert "escalate" in [str(event["stage"]) for event in batch]
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["sql_used"] == GOOD_SQL
    assert env["ai_floor"]["calls"] == 3
    assert env["ai_floor"]["stage"] == "escalate"
    assert cortex.kwargs[2].get("route_hint") == "escalate"
    assert "model" not in cortex.kwargs[2]
    routed = json.dumps(cortex.kwargs)
    assert "claude" not in routed.lower()
    assert "gpt" not in routed.lower()


def test_offline_labels_need_no_network(tmp_path: Path) -> None:
    db = tmp_path / "offline.duckdb"
    ensure_demo_warehouse(db)
    grants = set(DEMO_TABLES)
    gold = GOOD_SQL
    assert (
        offline_label(db, gold, GOOD_SQL, grants, dialect=SERVING_DIALECT) == "correct"
    )
    assert (
        offline_label(
            db,
            gold,
            "SELECT COUNT(*) + 1 AS n FROM inventory",
            grants,
            dialect=SERVING_DIALECT,
        )
        == "wrong"
    )
    assert offline_label(db, gold, DROP_SQL, grants, dialect=SERVING_DIALECT) == "abstain"


def test_floor_streams_the_steps_it_actually_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Events are the harness steps. The question text is not a stage."""
    from dms_core.ask_stream import bind_ask, clear_asks, finish_ask, note_fetch, wait_events

    monkeypatch.delenv("DMS_ASK_STREAM", raising=False)
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    clear_asks()
    ask_id = "floorstream1"
    token = bind_ask(ask_id)
    assert token is not None
    note_fetch("not a table")
    try:
        env = _ask(tmp_path, _Spoof(bodies=[_model_body(GOOD_SQL)]))
    finally:
        finish_ask(token)
    batch, done = wait_events(ask_id, 0, 0.01)
    clear_asks()
    assert done is True
    assert env["sql_used"] == GOOD_SQL
    stages = [str(event["stage"]) for event in batch]
    assert stages[:2] == ["understand", "understand"]
    assert "find" in stages
    assert "write" in stages
    assert "run" in stages
    assert "check" in stages
    assert "escalate" not in stages
    fetched = [str(event.get("table")) for event in batch if event["stage"] == "fetch"]
    assert "inventory" in fetched
    assert set(fetched) <= set(DEMO_TABLES)
    blob = json.dumps(batch)
    assert SKU_Q not in blob
    assert "not a table" not in blob


def test_floor_off_does_not_open_a_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.ask_stream import (
        bind_ask,
        clear_asks,
        finish_ask,
        note_fetch,
        note_stage,
        wait_events,
    )

    monkeypatch.delenv("DMS_AI_FLOOR", raising=False)
    monkeypatch.delenv("DMS_ASK_STREAM", raising=False)
    clear_asks()
    token = bind_ask("flooroffstream1")
    assert token is None
    note_stage("understand", "started")
    note_fetch("inventory")
    finish_ask(token)
    batch, done = wait_events("flooroffstream1", 0, 0.01)
    assert batch == []
    assert done is False


def test_ask_lake_does_not_seed_a_missing_operator_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The floor does not create a custom lake. The shared seed still does."""
    from dms_executor.warehouse_identity import ask_lake

    missing = tmp_path / "not_the_fixture.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(missing))
    monkeypatch.delenv("CORTEX_WAREHOUSE_DB", raising=False)
    monkeypatch.delenv("DMS_ORACLE_WAREHOUSE", raising=False)
    monkeypatch.delenv("CORTEX_HOME", raising=False)
    got = ask_lake(None)
    assert not missing.is_file()
    assert got is None or got.resolve() != missing.resolve()


def test_default_wiring_uses_the_existing_lake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Executor._warehouse is None. The floor uses the existing ingest file.

    It does not reseed that file, and it does not abstain warehouse_missing.
    """
    import duckdb

    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    monkeypatch.delenv("CORTEX_WAREHOUSE_DB", raising=False)
    lake = tmp_path / "live.duckdb"
    ensure_demo_warehouse(lake)
    con = duckdb.connect(str(lake))
    con.execute("CREATE TABLE keep_me (id INTEGER)")
    con.execute("INSERT INTO keep_me VALUES (1)")
    con.close()
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(lake))
    cortex = _Spoof(bodies=[_model_body(GOOD_SQL)])
    exe = Executor(cortex=cortex, minter=_minter())  # type: ignore[arg-type]
    assert exe._warehouse is None
    try:
        env = exe.live_ask(SKU_Q, space_id=FINANCE, session_id="ses_ai_floor")
    finally:
        exe.close()
    assert_envelope_valid(env)
    blob = " ".join(str(item) for item in (env.get("assumptions") or []))
    assert "warehouse_missing" not in blob
    assert env["abstained"] is False
    assert env["sql_used"] == GOOD_SQL
    con = duckdb.connect(str(lake), read_only=True)
    try:
        kept = int(con.execute("SELECT COUNT(*) FROM keep_me").fetchone()[0])
    finally:
        con.close()
    assert kept == 1


def test_schema_prompt_keeps_join_and_measure_columns(tmp_path: Path) -> None:
    """A 480-token pack drops the join path. Ranking and trends then get no SQL."""
    db = tmp_path / "schema.duckdb"
    ensure_demo_warehouse(db)
    grants = set(DEMO_TABLES)
    ranking, _onto, _examples, _tables = _context(
        "Who are the top suppliers by number of shipments?",
        warehouse=db,
        grantable=grants,
        dialect=SERVING_DIALECT,
        space_id=FINANCE,
    )
    assert "shipments.sku = inventory.sku" in ranking
    assert "inventory.supplier_id = suppliers.supplier_id" in ranking
    assert "cost_myr" in ranking
    monthly, _onto_m, _examples_m, _names = _context(
        "Show monthly transaction totals",
        warehouse=db,
        grantable=grants,
        dialect=SERVING_DIALECT,
        space_id=FINANCE,
    )
    assert "quantity_kg" in monthly
    assert "ts " in monthly or "ts TIMESTAMP" in monthly


def test_run_sql_tool_text_is_the_sql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    tool = json.dumps({"name": "run_sql", "input": {"sql": GOOD_SQL}})
    cortex = _Spoof(
        bodies=[
            {
                "text": tool,
                "served_model": "ov-routed",
                "served_provider": "openvault",
            }
        ]
    )
    env = _ask(tmp_path, cortex)
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["sql_used"] == GOOD_SQL
    assert env["ai_floor"]["executes"] == 1


def test_explain_uses_the_executing_lake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EXPLAIN and the prompt use the file Cortex reads, not a reseeded demo."""
    import duckdb

    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    demo = tmp_path / "demo.duckdb"
    ensure_demo_warehouse(demo)
    lake = tmp_path / "engine.duckdb"
    con = duckdb.connect(str(lake))
    con.execute(
        "CREATE TABLE shipments (shipment_id VARCHAR, supplier_id VARCHAR, sku VARCHAR)"
    )
    con.execute("INSERT INTO shipments VALUES ('s1', 'SUP-99', 'sku1')")
    con.close()
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(demo))
    monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(lake))
    sql = "SELECT supplier_id FROM shipments"
    cortex = _Spoof(bodies=[_model_body(sql)])
    exe = Executor(cortex=cortex, minter=_minter())  # type: ignore[arg-type]
    assert exe._warehouse is None
    try:
        env = exe.live_ask(
            "Which supplier shipped this",
            space_id="dddddddd-dddd-dddd-dddd-dddddddddddd",
            session_id="ses_ai_floor",
        )
    finally:
        exe.close()
    assert_envelope_valid(env)
    assumptions = " ".join(str(item) for item in (env.get("assumptions") or []))
    assert "explain_binder_error" not in assumptions
    assert env["abstained"] is False
    assert env["sql_used"] == sql
    assert "supplier_id" in cortex.insights[0]
    con = duckdb.connect(str(lake), read_only=True)
    try:
        cols = [str(row[1]) for row in con.execute("PRAGMA table_info('shipments')").fetchall()]
    finally:
        con.close()
    assert "supplier_id" in cols
    con = duckdb.connect(str(demo), read_only=True)
    try:
        demo_cols = [
            str(row[1]) for row in con.execute("PRAGMA table_info('shipments')").fetchall()
        ]
    finally:
        con.close()
    assert "supplier_id" not in demo_cols


def test_first_failure_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    cortex = _Spoof(
        bodies=[
            _model_body(BAD_SQL),
            {"ontology": {"metrics": []}},
            {"insights_fail": "insights_timeout:generate"},
        ]
    )
    env = _ask(tmp_path, cortex, "How many inventory rows are there")
    assert env["abstained"] is True
    assumptions = " ".join(str(item) for item in (env.get("assumptions") or []))
    assert "explain_binder_error" in assumptions
    assert "GEN-01: no_sql" not in assumptions


def test_generate_timeout_is_not_renamed_no_sql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    cortex = _Spoof(
        bodies=[
            {"insights_fail": "insights_timeout:generate"},
            {"ontology": {"metrics": []}},
            {"ontology": {"metrics": []}},
        ]
    )
    env = _ask(tmp_path, cortex)
    assert env["abstained"] is True
    assumptions = " ".join(str(item) for item in (env.get("assumptions") or []))
    assert "generate_timeout" in assumptions
    assert "GEN-01: no_sql" not in assumptions


def test_generate_slice_stays_inside_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    monkeypatch.setenv("DMS_SERVING_DEADLINE_S", "33")
    monkeypatch.setenv("DMS_INSIGHTS_TIMEOUT_S", "60")
    cortex = _Spoof(bodies=[_model_body(GOOD_SQL)])
    env = _ask(tmp_path, cortex)
    assert env["abstained"] is False
    timeout = float(cortex.kwargs[0]["timeout"])
    assert 0 < timeout <= 8
    assert len(cortex.insights) >= 1
    assert isinstance(env["ai_floor"]["ms"], int)


def test_past_deadline_does_not_start_generate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from dms_executor.ai_floor import run_floor
    from dms_executor.lake_registry import bind_ask_deadline, reset_ask_deadline

    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    db = tmp_path / "late.duckdb"
    ensure_demo_warehouse(db)
    seen: list[dict[str, Any]] = []

    def _compute(catalog: dict[str, Any]) -> dict[str, Any]:
        seen.append(catalog)
        return _model_body(GOOD_SQL)

    tokens = bind_ask_deadline(time.monotonic() - 1)
    try:
        env = run_floor(
            SKU_Q,
            compute=_compute,
            submit=lambda _sql: None,
            ledger_append=lambda _payload: None,
            warehouse=db,
            grantable=set(DEMO_TABLES),
            dialect=SERVING_DIALECT,
            space_id=FINANCE,
            session_id="ses_ai_floor",
        )
    finally:
        reset_ask_deadline(tokens)
    assert seen == []
    assert env["abstained"] is True
    assumptions = " ".join(str(item) for item in (env.get("assumptions") or []))
    assert "serving_deadline_reserve" in assumptions


def test_static_prefix_does_not_change_with_the_question() -> None:
    from dms_executor.ai_floor import _catalog

    one = _catalog(
        "How many suppliers",
        "SCHEMA",
        "ONT",
        "EX",
        tool_result="",
        escalate=False,
        timeout=None,
    )
    two = _catalog(
        "Freight by country",
        "SCHEMA",
        "ONT",
        "EX",
        tool_result="",
        escalate=False,
        timeout=None,
    )
    assert one["sql_vote_prompt"].split("<question>", 1)[0] == two[
        "sql_vote_prompt"
    ].split("<question>", 1)[0]
    assert "floor_cache" not in one
    assert one["sql_vote_messages"][0]["content"][0]["cache_control"] == {
        "type": "ephemeral"
    }
    assert one["sql_vote_prompt"].index("<tools>") < one["sql_vote_prompt"].index("<question>")


def test_execute_sql_name_is_the_same_tool() -> None:
    from dms_executor.ai_floor import _tool_sql

    raw = json.dumps({"name": "execute_sql", "input": {"sql": GOOD_SQL}})
    assert _tool_sql({"text": raw}) == GOOD_SQL


def test_grade52_ai_floor_switch_is_main_only() -> None:
    with pytest.raises(SystemExit, match="--ai-floor is the stub switch for --main"):
        grade52.main(["--ai-floor"])
    with pytest.raises(SystemExit, match="does not combine"):
        grade52.main(["--main", "--ai-first", "--ai-floor"])

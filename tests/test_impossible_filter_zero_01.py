"""IMPOSSIBLE-FILTER-ZERO-01 (F-TBD-110, dms#876): a string filter that matches nothing.

Proof round 2 on the live VM (dms 4637a174, unchanged on main 90f37dfc) served two
confident zeros under ``L2_VALIDATED``:

- R09 "how many shipments currently in transit with DHL": ``UPPER(carrier)='DHL'``
  while the stored value is ``DHL MY``. Served 0; the reference is 477.
- R22 "how many shipments going to shah alam? cancelled ones dont count":
  ``destination_location_id ILIKE '%shah%alam%'`` on location codes. Served 0;
  the reference is 585.

A COUNT over a filter that matches no row is one row of 0, so every row-count rule
passed it, and STATED-VALUE-01 skips relations with the demo names (``shipments``,
``locations``) and never asks whether a literal in the SQL exists. The inverse is
the inflated total: ``status <> 'Cancelled'`` in the wrong case excludes nothing.

Now ``stated_values.missing_filter_value_reason`` runs beside every TOTAL-GUARD-01
call. Each string conjunct runs alone on the lake. One that matches nothing (or an
exclusion that removes nothing) is not served: the reason names the column and lists
its stored values, goes back to the writer for its repair, and is the customer text.
No flag.

The lake is the seeded demo warehouse with ``shipments`` and ``locations`` rebuilt in
the live encodings (status ``IN_TRANSIT``, carrier ``DHL MY``, a ``city`` per location).
The Space is Warehouse Ops, which grants exactly those names. Every case posts
``POST /v1/chat/ask`` and asserts the envelope (CLAUDE.md rules 10 and 10a):
``assert_envelope_valid``, badge, rendered text, rows and values. Doors: the first
generate, the extract loop (``DMS_CLOOP_B=1``) and the contract ask's ``sql_used``.
No live model: the model SQL is planted.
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
FINANCE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
DOORS = ("generate", "loop", "contract", "vq")

R09_Q = "how many shipmnts currently in transit with DHL"
R09 = (
    "SELECT COUNT(*) AS n FROM shipments "
    "WHERE LOWER(REPLACE(status, '_', ' ')) = 'in transit' AND UPPER(carrier) = 'DHL'"
)
R09_REF = "SELECT COUNT(*) AS n FROM shipments WHERE status = 'IN_TRANSIT' AND carrier = 'DHL MY'"
#: The writer's repair keeps its status filter and fixes the carrier value.
R09_FIXED = R09.replace("UPPER(carrier) = 'DHL'", "carrier = 'DHL MY'")
R22_Q = "how many shipments going to shah alam? cancelled ones dont count"
R22 = (
    "SELECT COUNT(*) AS n FROM shipments s "
    "WHERE s.destination_location_id ILIKE '%shah%alam%' "
    "AND COALESCE(LOWER(s.status), '') <> 'cancelled'"
)
_TO_SHAH_ALAM = (
    "SELECT COUNT(*) AS n FROM shipments s "
    "JOIN locations l ON s.destination_location_id = l.location_id "
    "WHERE l.city = 'Shah Alam' AND s.status <> '{}'"
)
R22_NOOP = _TO_SHAH_ALAM.format("Cancelled")
R22_REF = _TO_SHAH_ALAM.format("CANCELLED")
ZERO_Q = "How many cancelled shipments went with GDEX?"
#: Each conjunct matches rows; together they match none. A true 0 still serves.
ZERO = "SELECT COUNT(*) AS n FROM shipments WHERE status = 'CANCELLED' AND carrier = 'GDEX'"

_CARRIERS = ("DHL MY", "GDEX", "City-Link")
_STATUSES = ("IN_TRANSIT", "DELIVERED", "CANCELLED", "DELAYED")
_CITY = {"WH-A": "Shah Alam", "WH-B": "Penang", "WH-C": "Johor Bahru", "WH-D": "Ipoh"}


def _live_encodings(db: Path) -> None:
    """``shipments`` and ``locations`` as the live lake encodes them. Ids stay WH-x."""
    con = duckdb.connect(str(db))
    try:
        con.execute("ALTER TABLE locations ADD COLUMN IF NOT EXISTS city VARCHAR")
        for loc, city in _CITY.items():
            con.execute("UPDATE locations SET city = ? WHERE location_id = ?", [city, loc])
        con.execute("DELETE FROM shipments")
        con.execute("ALTER TABLE shipments ADD COLUMN IF NOT EXISTS carrier VARCHAR")
        rows = []
        for i in range(48):
            status = _STATUSES[i % 4]
            # No cancelled shipment goes with GDEX: the ZERO control is a real 0.
            carrier = _CARRIERS[(i // 4) % 3]
            if status == "CANCELLED" and carrier == "GDEX":
                carrier = "City-Link"
            loc = ("WH-A", "WH-B", "WH-C", "WH-D")[(i // 3) % 4]
            rows.append((f"SH-{i:03d}", "SKU-ALPHA", loc, 10.0 + i, status, 5.0, carrier))
        con.executemany(
            "INSERT INTO shipments (shipment_id, sku, destination_location_id, quantity_kg, "
            "status, cost_myr, carrier) VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    finally:
        con.close()


def _count(db: Path, sql: str) -> int:
    con = duckdb.connect(str(db), read_only=True)
    try:
        row = con.execute(sql).fetchone()
    finally:
        con.close()
    assert row is not None
    return int(row[0])


class _Asked:
    def __init__(self, env: dict[str, Any], db: Path, executed: list[str], seen: list[str]):
        self.env = env
        self.db = db
        self.executed = executed
        self.seen = seen


def _ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    asked: str,
    planted: list[str],
    door: str = "generate",
    before: Callable[[TestClient, Path], None] | None = None,
    space_id: str = OPS,
) -> _Asked:
    """POST /v1/chat/ask in the Ops Space, judge off. Each model call takes the next SQL."""
    from cortex_client import CortexClient
    from cortex_client.models import AskResponse, LedgerAppendResponse
    from cortex_contract.execution import Manifest, QueryResult
    from dms_api.app import create_app
    from dms_api.settings import Settings, get_settings
    from dms_executor import Executor
    from dms_executor.demo_warehouse import ensure_demo_warehouse
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.manifest import ManifestMinter, SessionAcl
    from dms_executor.reconfirm import _reset_reconfirm

    _reset_reconfirm()
    for name in ("DMS_AI_FIRST", "DMS_AI_FLOOR", "DMS_VQ_RAG", "DMS_VALUE_MATCH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DMS_PIPELINE_FAILURE_JSONL", str(tmp_path / "failures.jsonl"))
    monkeypatch.setenv("DMS_QUALIFIER_AI", "0")
    if door in ("loop", "readings"):
        monkeypatch.setenv("DMS_CLOOP_B", "1")
        monkeypatch.setenv("DMS_LANE_ONTOLOGY_RANKED", "0")
    if door == "readings":
        # SCALE-MISS on: a vague question asks back before any SQL (scale_miss.begin).
        # DMS_AI_INTENT off, so the rule decides vagueness, as on the VM.
        monkeypatch.setenv("DMS_SCALE_MISS", "1")
        monkeypatch.delenv("DMS_AI_INTENT", raising=False)
    elif door != "loop":
        monkeypatch.delenv("DMS_CLOOP_B", raising=False)
    db = ensure_demo_warehouse(tmp_path / "warehouse.duckdb")
    _live_encodings(db)
    own_file = door not in ("contract", "vq")
    if not own_file:
        # Production shape: the Executor names no file of its own. The probe reads
        # the file Cortex runs on (CORTEX_WAREHOUSE_DB), never the DMS default.
        monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(db))
        monkeypatch.setenv("DMS_WAREHOUSE_DB", str(db))
    if door == "vq":
        from dms_executor.verified_queries import register_verified_query

        register_verified_query(
            space_id=OPS, question=asked, sql=planted[0], path=db, dialect="duckdb"
        )
    executed: list[str] = []
    seen: list[str] = []
    queue = list(planted)

    def _run(sql: str) -> list[dict[str, Any]]:
        con = duckdb.connect(str(db), read_only=True)
        try:
            cur = con.execute(sql)
            cols = [str(c[0]) for c in cur.description or []]
            return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
        finally:
            con.close()

    class _Product(CortexClient):
        def compute_insights(self, _question: str, **kwargs: Any) -> dict[str, Any]:
            seen.append(json.dumps({**kwargs, "_asked": _question}, default=str))
            if door == "contract":
                return {}
            if door == "readings":
                # A vague question asks back for readings (scale_miss.begin); the
                # readings prompt replaces the question before the POST.
                if "The key readings is an array." in _question:
                    return {
                        "readings": [
                            {"text": f"Reading {i + 1}", "sql": sql}
                            for i, sql in enumerate(planted)
                        ]
                    }
                return {"answer": "I could not write that query."}
            sql = queue.pop(0) if len(queue) > 1 else queue[0]
            return {"query_sql": sql, "plan_source": "ontology_plan"}

        def complete(self, _prompt: str) -> str:
            return asked

        def ask(self, _req: Any) -> Any:
            if door != "contract":
                raise AssertionError("contract ask")
            sql = queue[0]
            rows = _run(sql)
            return AskResponse(
                answer=f"There are {rows[0]['n']} shipments.",
                abstained=False,
                badge="generated",
                route="generated",
                sql_used=sql,
                rows=rows,
            )

        def submit(self, req: Any) -> QueryResult:
            sql = str((getattr(req, "body", None) or {}).get("sql") or "")
            plan = getattr(req, "plan", None)
            kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
            if kind != "sql":
                return QueryResult(ok=True, status="bound", run_id="run_bind")
            executed.append(sql)
            return QueryResult(ok=True, status="ok", run_id="run_fz", output={"rows": _run(sql)})

        def ledger_append(self, _req: Any) -> LedgerAppendResponse:
            return LedgerAppendResponse(entry_id="led_fz", hash="hash_fz")

    class _RouteCortex:
        def complete(self, _prompt: str) -> str:
            return asked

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
        app.state.ask_service = Executor(
            cortex=product,
            minter=minter,
            warehouse_path=db if own_file else None,
        )
        app.state.cortex = _RouteCortex()
        app.dependency_overrides[get_settings] = lambda: Settings(
            _env_file=None,  # type: ignore[call-arg]
            dms_ask_mode="live",
            dms_demo_fallback=False,
        )
        client = TestClient(app)
        if before is not None:
            before(client, db)
        response = client.post(
            "/v1/chat/ask",
            json={"question": asked, "session_id": "ses_fz", "space_id": space_id},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    env = response.json()
    assert_envelope_valid(env)
    return _Asked(env, db, executed, seen)


def _not_served(env: dict[str, Any], *, figure: int, column: str, listed: str) -> str:
    """No figure, no row, no badge; the text names the column and its stored values."""
    assert env["abstained"] is True, (env.get("badge"), env.get("text"))
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert env.get("sql_used") is None
    assert not env.get("drillthrough_token")
    text = str(env.get("text") or "")
    assert "value_not_found" in text, text
    assert f"shipments.{column}" in text, text
    assert listed in text, text
    assert "Found 1 row" not in text and f"n={figure}" not in text, text
    assert f"There are {figure}" not in text, text
    return text


@pytest.mark.parametrize("door", DOORS)
def test_r09_carrier_value_that_is_not_stored_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    asked = _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[R09], door=door)
    served = _count(asked.db, R09)
    assert served == 0  # the live failure: a COUNT over nothing
    assert _count(asked.db, R09_REF) > 0
    text = _not_served(asked.env, figure=served, column="carrier", listed="DHL MY")
    # The status filter matches rows; the reason is the carrier, not the status.
    assert "shipments.status" not in text, text
    assert R09 not in asked.executed


def test_r09_repair_with_the_stored_value_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # One call for R09, one for the repair, one for the second reading. The default
    # cap (2) leaves the repair no second reading: it ends insights_call_cap there.
    monkeypatch.setenv("DMS_INSIGHTS_CALL_CAP", "3")
    asked = _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[R09, R09_FIXED], door="loop")
    truth = _count(asked.db, R09_REF)
    assert _count(asked.db, R09_FIXED) == truth
    env = asked.env
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["rows"] == [{"n": truth}]
    assert str(truth) in str(env["text"]), env["text"]
    assert asked.executed[-1] == R09_FIXED
    assert R09 not in asked.executed
    # The repair the writer got named the stored value.
    assert any("DHL MY" in s for s in asked.seen[1:]), asked.seen


@pytest.mark.parametrize("door", DOORS)
def test_r22_location_code_matched_as_a_city_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    asked = _ask(monkeypatch, tmp_path, asked=R22_Q, planted=[R22], door=door)
    served = _count(asked.db, R22)
    assert served == 0
    assert _count(asked.db, R22_REF) > 0
    _not_served(asked.env, figure=served, column="destination_location_id", listed="WH-A")
    assert R22 not in asked.executed


def test_r22_exclusion_that_excludes_nothing_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = _ask(monkeypatch, tmp_path, asked=R22_Q, planted=[R22_NOOP])
    inflated = _count(asked.db, R22_NOOP)
    truth = _count(asked.db, R22_REF)
    assert inflated > truth  # the cancelled ones were counted
    env = asked.env
    assert env["abstained"] is True, (env.get("badge"), env.get("text"))
    assert env["rows"] == [] and env["values"] == []
    text = str(env.get("text") or "")
    assert "shipments.status" in text and "CANCELLED" in text, text
    assert str(inflated) not in text, text
    assert R22_NOOP not in asked.executed


@pytest.mark.parametrize(
    ("question", "sql"),
    [(R09_Q, R09_REF), (R22_Q, R22_REF), (ZERO_Q, ZERO)],
    ids=["r09_reference", "r22_reference", "true_zero"],
)
def test_controls_are_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, question: str, sql: str
) -> None:
    asked = _ask(monkeypatch, tmp_path, asked=question, planted=[sql])
    truth = _count(asked.db, sql)
    env = asked.env
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["rows"] == [{"n": truth}]
    assert str(truth) in str(env["text"]), env["text"]
    assert asked.executed == [sql]
    if sql == ZERO:
        assert truth == 0  # a real zero still serves


#: A filter on a derived table or a CTE column is followed to its base column.
DERIVED = (
    "SELECT COUNT(*) AS n FROM (SELECT * FROM shipments) x "
    "WHERE x.status = 'IN_TRANSIT' AND x.carrier = 'DHL'"
)
CTE = (
    "WITH s AS (SELECT shipment_id, carrier AS courier, status FROM shipments "
    "WHERE status <> 'CANCELLED') "
    "SELECT COUNT(*) AS n FROM s WHERE UPPER(s.courier) = 'DHL'"
)


@pytest.mark.parametrize("sql", [DERIVED, CTE], ids=["derived", "cte"])
def test_derived_or_cte_filter_that_is_not_stored_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str
) -> None:
    asked = _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[sql])
    assert _count(asked.db, sql) == 0
    _not_served(asked.env, figure=0, column="carrier", listed="DHL MY")
    assert sql not in asked.executed


# -- the card pick door (DMS_ASKBACK_PICK=1, on the VM) ------------------------

_PICK_Q = "How many lots of the Z sku are on hand"
_PICK_MISS = "SELECT count(*) AS lots FROM lots WHERE sku = 'Z'"
_PICK_HIT = "SELECT count(*) AS lots FROM lots WHERE sku = 'a'"


@pytest.mark.parametrize("reading_id", ["r1", "r2"])
def test_a_picked_reading_whose_value_is_not_stored_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reading_id: str
) -> None:
    """A pick runs the reading's stored SQL locally: the probe runs on that file first."""
    from dms_executor.clarify import _PENDING
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.reconfirm import _reset_reconfirm
    from dms_executor.scale_miss import Turn, bind_turn, empty_sql_askback, reset_turn
    from test_askback_pick_01 import _client, _db, _executor
    from test_askback_pick_01 import _flags as _pick_flags

    _reset_reconfirm()
    _PENDING.clear()
    _pick_flags(monkeypatch, pick=True)
    db = _db(tmp_path)
    turn = Turn()
    turn.question = _PICK_Q
    turn.compute = lambda _ctx: {
        "readings": [
            {"text": "Lots of sku Z", "sql": _PICK_MISS},
            {"text": "Lots of sku a", "sql": _PICK_HIT},
        ]
    }
    turn.warehouse = db
    turn.grantable = {"lots"}
    turn.dialect = "duckdb"
    token = bind_turn(turn)
    try:
        card = empty_sql_askback(_PICK_Q)["clarify"]
    finally:
        reset_turn(token)
    executor, spy = _executor(db, monkeypatch)
    resp = _client(executor, monkeypatch, tmp_path).post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": card["clarify_id"], "reading_id": reading_id},
    )
    _PENDING.clear()
    assert resp.status_code == 200, resp.text
    env = resp.json()
    assert_envelope_valid(env)
    if reading_id == "r1":
        assert env["abstained"] is True, (env["badge"], env["rows"], env["text"])
        assert env["badge"] == "ABSTAIN"
        assert env["rows"] == [] and env["values"] == []
        assert env["sql_used"] is None
        text = str(env["text"])
        assert "0" not in text
        # The customer text names the column and lists its stored values.
        assert "lots.sku" in text and "value_not_found" in text, text
        assert "Stored values of sku: a, b, c, d." in text, text
        assert "did not pass the check" not in text, text
        assert spy.ran == []
    else:
        assert env["abstained"] is False, (env["text"], env.get("assumptions"))
        assert env["badge"] == "L2_VALIDATED"
        assert env["rows"] == [{"lots": 1}]
        assert env["sql_used"] == _PICK_HIT
        assert spy.ran == [_PICK_HIT]


# -- the agreeing-readings door (DMS_ASKBACK_SPECIFIC=1, DMS_ASKBACK_DIFF=1, on the VM) --


def test_readings_that_agree_on_an_impossible_zero_are_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ASKBACK-DIFF serves readings that agree at L2. Two zeros from a value the
    column does not store agree too: refused with the stored values instead.

    The card is built the way ``test_askback_pick_01`` builds it: a bound Turn and
    ``empty_sql_askback``, the call the extract loop makes when the writer returns
    no SQL (``sql_loop`` with ``DMS_SCALE_MISS=1``)."""
    from dms_executor.clarify import _PENDING
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.scale_miss import Turn, bind_turn, empty_sql_askback, reset_turn
    from test_askback_pick_01 import _db

    for name in ("DMS_ASKBACK_SPECIFIC", "DMS_ASKBACK_DIFF"):
        monkeypatch.setenv(name, "1")
    for name in ("DMS_ASKBACK_PICK", "DMS_PICK_MEMORY", "DMS_AI_CLARIFY", "DMS_ASK_LADDER"):
        monkeypatch.delenv(name, raising=False)
    _PENDING.clear()
    db = _db(tmp_path)
    question = "How many lots of sku z are on hand"
    agreeing = (
        "SELECT count(*) AS lots FROM lots WHERE sku = 'Z'",
        "SELECT count(*) AS lots FROM lots WHERE UPPER(sku) = 'Z'",
    )
    assert [_count(db, sql) for sql in agreeing] == [0, 0]
    turn = Turn()
    turn.question = question
    turn.compute = lambda _ctx: {
        "readings": [
            {"text": "Lots of sku Z", "sql": agreeing[0]},
            {"text": "Lots of sku z, any case", "sql": agreeing[1]},
        ]
    }
    turn.warehouse = db
    turn.grantable = {"lots"}
    turn.dialect = "duckdb"
    turn.space_id = "sp_fz"
    token = bind_turn(turn)
    try:
        env = empty_sql_askback(question)
    finally:
        reset_turn(token)
        _PENDING.clear()
    assert_envelope_valid(env)
    assert env["abstained"] is True, (env["badge"], env["rows"], env.get("text"))
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert env.get("sql_used") is None
    assert not env.get("drillthrough_token")
    text = str(env.get("text") or "")
    assert "value_not_found" in text and "lots.sku" in text, text
    assert "Stored values of sku: a, b, c, d." in text, text
    assert "The readings I considered all return this same result." not in text
    assert "lots=0" not in text and "There are 0" not in text, text


#: A vague ask (the rule's "just give me") asks back with readings before any SQL.
VAGUE_Q = "just give me how many shipments are in transit with DHL"


def test_agreeing_readings_through_the_ask_route_are_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The same door through POST /v1/chat/ask (rule 10a). A vague question asks back
    with the model's readings; both filter on a carrier value that is not stored and
    agree on 0. ASKBACK-DIFF served that 0 at L2, and no second reading follows."""
    for name in ("DMS_ASKBACK_SPECIFIC", "DMS_ASKBACK_DIFF"):
        monkeypatch.setenv(name, "1")
    for name in ("DMS_ASKBACK_PICK", "DMS_PICK_MEMORY", "DMS_AI_CLARIFY", "DMS_ASK_LADDER"):
        monkeypatch.delenv(name, raising=False)
    agreeing = [
        "SELECT COUNT(*) AS n FROM shipments WHERE carrier = 'DHL'",
        "SELECT COUNT(*) AS n FROM shipments WHERE UPPER(carrier) = 'DHL'",
    ]
    asked = _ask(monkeypatch, tmp_path, asked=VAGUE_Q, planted=agreeing, door="readings")
    assert [_count(asked.db, sql) for sql in agreeing] == [0, 0]
    asks = [str(json.loads(x)["_asked"]) for x in asked.seen]
    assert any("The key readings is an array." in a for a in asks), "the readings call was made"
    text = _not_served(asked.env, figure=0, column="carrier", listed="DHL MY")
    assert "The readings I considered all return this same result." not in text
    assert not any(sql in asked.executed for sql in agreeing)


# -- the remembered-pick replay (DMS_PICK_MEMORY=1) -----------------------------


def test_a_remembered_pick_through_the_ask_route_is_not_replayed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The replay door through POST /v1/chat/ask (rule 10a). The customer picks the
    GDEX reading from the vague ask's card; a re-upload then recodes GDEX. The same
    question again replays that pick, which now filters on a value the lake does not
    store."""
    for name in ("DMS_ASKBACK_DIFF", "DMS_AI_CLARIFY", "DMS_ASK_LADDER"):
        monkeypatch.delenv(name, raising=False)
    for name in ("DMS_ASKBACK_SPECIFIC", "DMS_ASKBACK_PICK", "DMS_PICK_MEMORY"):
        monkeypatch.setenv(name, "1")
    gdex = "SELECT COUNT(*) AS n FROM shipments WHERE carrier = 'GDEX'"
    every = "SELECT COUNT(*) AS n FROM shipments"
    picked: list[dict[str, Any]] = []

    def _pick_then_recode(client: TestClient, db: Path) -> None:
        first = client.post(
            "/v1/chat/ask", json={"question": VAGUE_Q, "session_id": "ses_fz", "space_id": OPS}
        )
        assert first.status_code == 200, first.text
        card = first.json()["clarify"]
        reading = next(r for r in card["readings"] if r["label"] == "Reading 1")  # gdex
        chosen = client.post(
            "/v1/chat/clarify/pick",
            json={"clarify_id": card["clarify_id"], "reading_id": reading["reading_id"]},
        )
        assert chosen.status_code == 200, chosen.text
        picked.append(chosen.json())
        con = duckdb.connect(str(db))
        try:
            con.execute("UPDATE shipments SET carrier = 'GDEX Express' WHERE carrier = 'GDEX'")
        finally:
            con.close()

    asked = _ask(
        monkeypatch,
        tmp_path,
        asked=VAGUE_Q,
        planted=[gdex, every],
        door="readings",
        before=_pick_then_recode,
    )
    assert picked and picked[0]["rows"] and picked[0]["rows"][0]["n"] > 0  # the pick served
    assert _count(asked.db, gdex) == 0
    text = _not_served(asked.env, figure=0, column="carrier", listed="GDEX Express")
    assert "pick_memory:remembered" in asked.env["assumptions"], asked.env["assumptions"]
    assert "You picked this reading" not in text


_A_LOTS = "SELECT count(*) AS lots FROM lots WHERE sku = 'a'"


def test_a_remembered_pick_whose_value_has_left_the_lake_is_not_replayed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """LEARN-PICKS-01 replays the Space's earlier pick at L2. When the picked value is
    gone from the lake (rows deleted, a re-upload recoded it), the replay would
    serve 0: it abstains with the stored values instead."""
    from dms_core.control_plane.onto_data import reset_ontology_data_store
    from dms_executor.clarify import _PENDING
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.reconfirm import _reset_reconfirm
    from dms_executor.scale_miss import Turn, bind_turn, empty_sql_askback, reset_turn
    from test_askback_pick_01 import _client, _db, _executor

    for name in ("DMS_ASKBACK_DIFF", "DMS_AI_CLARIFY", "DMS_ASK_LADDER", "DMS_VQ_RAG"):
        monkeypatch.delenv(name, raising=False)
    for name in ("DMS_ASKBACK_SPECIFIC", "DMS_ASKBACK_PICK", "DMS_PICK_MEMORY"):
        monkeypatch.setenv(name, "1")
    reset_ontology_data_store()
    _reset_reconfirm()
    _PENDING.clear()
    db = _db(tmp_path)
    question = "How many lots of sku a are on hand"

    def _card() -> dict[str, Any]:
        turn = Turn()
        turn.question = question
        turn.compute = lambda _ctx: {
            "readings": [
                {"text": "Lots of sku a", "sql": _A_LOTS},
                {"text": "Count the lots", "sql": "SELECT count(*) AS lots FROM lots"},
            ]
        }
        turn.warehouse = db
        turn.grantable = {"lots"}
        turn.dialect = "duckdb"
        turn.space_id = "sp_fz"
        token = bind_turn(turn)
        try:
            return empty_sql_askback(question)
        finally:
            reset_turn(token)

    try:
        card = _card()["clarify"]
        reading_id = next(r["reading_id"] for r in card["readings"] if r["text"] == "Lots of sku a")
        executor, _spy = _executor(db, monkeypatch)
        picked = _client(executor, monkeypatch, tmp_path).post(
            "/v1/chat/clarify/pick",
            json={"clarify_id": card["clarify_id"], "reading_id": reading_id},
        )
        assert picked.status_code == 200, picked.text
        assert picked.json()["rows"] == [{"lots": 1}]  # the pick ran and was kept

        con = duckdb.connect(str(db))
        con.execute("DELETE FROM lots WHERE sku = 'a'")
        con.close()
        assert _count_lots(db) == 0

        again = _card()
        assert_envelope_valid(again)
        assert again["abstained"] is True, (again["badge"], again["rows"], again["text"])
        assert again["badge"] == "ABSTAIN"
        assert again["rows"] == [] and again["values"] == []
        assert again.get("sql_used") is None
        text = str(again["text"])
        assert "lots.sku" in text and "Stored values of sku: b, c, d." in text, text
        assert "pick_memory:remembered" in again["assumptions"]
    finally:
        _PENDING.clear()
        _reset_reconfirm()
        reset_ontology_data_store()


def _count_lots(db: Path) -> int:
    con = duckdb.connect(str(db), read_only=True)
    try:
        return int(con.execute(_A_LOTS).fetchone()[0])
    finally:
        con.close()


def test_cte_repair_of_the_renamed_column_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The miss names shipments.carrier; the CTE calls it courier. The writer may change
    that value; the CTE's own status exclusion stays protected."""
    monkeypatch.setenv("DMS_INSIGHTS_CALL_CAP", "3")  # repair + second reading
    fixed = CTE.replace("UPPER(s.courier) = 'DHL'", "s.courier = 'DHL MY'")
    asked = _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[CTE, fixed], door="loop")
    truth = _count(asked.db, fixed)
    assert truth > 0
    env = asked.env
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["rows"] == [{"n": truth}]
    assert str(truth) in str(env["text"]), env["text"]
    assert asked.executed[-1] == fixed
    assert CTE not in asked.executed


# -- PR1c: a value inside a list, an OR, a CASE WHEN or a FILTER (P0 class, dms#876) --
#
# Clause 1 probed each top-level AND conjunct as a whole. One live IN member hid a dead
# one, and a condition under OR, CASE WHEN or FILTER was never probed, so each served a
# figure that left out (or failed to exclude) what the question named.

_HOLES = {
    "in_member": (
        "SELECT COUNT(*) AS n FROM shipments "
        "WHERE status IN ('{}', 'DELAYED') AND carrier = 'DHL MY'"
    ),
    "not_in_member": "SELECT COUNT(*) AS n FROM shipments WHERE status NOT IN ('{}', 'DELAYED')",
    "or_branch": "SELECT COUNT(*) AS n FROM shipments WHERE status = '{}' OR status = 'DELAYED'",
    "case_when": (
        "SELECT ROUND(100.0 * AVG(CASE WHEN status = '{}' THEN 1 ELSE 0 END), 2) AS n "
        "FROM shipments"
    ),
    "case_operand": "SELECT SUM(CASE status WHEN '{}' THEN 1 ELSE 0 END) AS n FROM shipments",
    "filter": "SELECT COUNT(*) FILTER (WHERE status = '{}') AS n FROM shipments",
    # A list inside CASE WHEN is probed per member too, as in WHERE (Grok review of
    # ebd3773f): only a declared alias group is excused, and this one is not declared.
    "case_in_member": (
        "SELECT SUM(CASE WHEN status IN ('{}', 'DELAYED') THEN 1 ELSE 0 END) AS n "
        "FROM shipments"
    ),
    "case_not_in_member": (
        "SELECT SUM(CASE WHEN status NOT IN ('{}', 'DELAYED') THEN 1 ELSE 0 END) AS n "
        "FROM shipments"
    ),
}
#: The written value per shape, and the stored one the question meant.
_WRITTEN = {
    "not_in_member": ("Cancelled", "CANCELLED"),
    "case_not_in_member": ("Cancelled", "CANCELLED"),
}
_DEFAULT_WRITTEN = ("In Transit", "IN_TRANSIT")


def _one(db: Path, sql: str) -> Any:
    con = duckdb.connect(str(db), read_only=True)
    try:
        row = con.execute(sql).fetchone()
    finally:
        con.close()
    assert row is not None
    return row[0]


@pytest.mark.parametrize("door", ["generate", "loop"])
@pytest.mark.parametrize("shape", sorted(_HOLES))
def test_a_value_inside_a_list_or_condition_that_is_not_stored_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shape: str, door: str
) -> None:
    written, stored = _WRITTEN.get(shape, _DEFAULT_WRITTEN)
    sql = _HOLES[shape].format(written)
    asked = _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[sql], door=door)
    served = _one(asked.db, sql)
    truth = _one(asked.db, _HOLES[shape].format(stored))
    assert served != truth  # the figure clause 1 let through was wrong
    env = asked.env
    assert env["abstained"] is True, (env.get("badge"), env.get("text"))
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert env.get("sql_used") is None
    assert not env.get("drillthrough_token")
    text = str(env.get("text") or "")
    assert "value_not_found" in text and "shipments.status" in text, text
    # One value among others: the figure is wrong, not empty. A Title-Case value is
    # withheld by the mask (it could be a name); the stored values are listed.
    verb = "removes no row" if shape.endswith("not_in_member") else "matches no row"
    assert f"shipments.status {verb} for one of its values" in text, text
    assert written not in text, text
    assert "Stored values of status: CANCELLED, DELAYED, DELIVERED, IN_TRANSIT." in text, text
    assert str(served) not in text and str(truth) not in text, text
    assert sql not in asked.executed


@pytest.mark.parametrize("shape", sorted(_HOLES))
def test_the_same_shapes_with_stored_values_are_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shape: str
) -> None:
    _written, stored = _WRITTEN.get(shape, _DEFAULT_WRITTEN)
    sql = _HOLES[shape].format(stored)
    asked = _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[sql])
    truth = _one(asked.db, sql)
    env = asked.env
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["rows"] == [{"n": truth}]
    assert asked.executed == [sql]


def test_an_or_branch_repair_is_served(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The writer may change the OR that names the miss: it is not a dropped filter."""
    monkeypatch.setenv("DMS_INSIGHTS_CALL_CAP", "3")  # repair + second reading
    dead = _HOLES["or_branch"].format("In Transit")
    fixed = _HOLES["or_branch"].format("IN_TRANSIT")
    asked = _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[dead, fixed], door="loop")
    truth = _count(asked.db, fixed)
    assert truth > _count(asked.db, dead)
    env = asked.env
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["rows"] == [{"n": truth}]
    assert asked.executed[-1] == fixed
    assert dead not in asked.executed
    assert any("matches no row for one of its values" in s for s in asked.seen), asked.seen


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FILTER (WHERE status = 'CANCELLED' AND carrier = 'GDEX') AS n "
        "FROM shipments",
        "SELECT SUM(CASE WHEN status = 'CANCELLED' AND carrier = 'GDEX' THEN 1 ELSE 0 END) AS n "
        "FROM shipments",
        "SELECT COUNT(*) AS n FROM shipments "
        "WHERE (status = 'CANCELLED' OR status = 'DELAYED') AND carrier = 'GDEX' "
        "AND status IN ('CANCELLED')",
    ],
    ids=["filter", "case_when", "or_and_in"],
)
def test_a_true_zero_from_stored_values_inside_a_condition_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str
) -> None:
    """Every literal is stored; together they match no row. A real 0 still serves."""
    asked = _ask(monkeypatch, tmp_path, asked=ZERO_Q, planted=[sql])
    assert _one(asked.db, sql) == 0
    env = asked.env
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["rows"] == [{"n": 0}]
    assert asked.executed == [sql]


def _people(_client: TestClient, db: Path) -> None:
    """A personal column and a plain one on the granted shipments relation."""
    con = duckdb.connect(str(db))
    try:
        con.execute("ALTER TABLE shipments ADD COLUMN IF NOT EXISTS customer_email VARCHAR")
        con.execute("ALTER TABLE shipments ADD COLUMN IF NOT EXISTS tier VARCHAR")
        con.execute(
            "UPDATE shipments SET customer_email = CASE WHEN shipment_id < 'SH-024' "
            "THEN 'a@x.my' ELSE 'b@x.my' END, tier = CASE WHEN shipment_id < 'SH-024' "
            "THEN 'gold' ELSE 'silver' END"
        )
    finally:
        con.close()


def test_a_masked_columns_written_value_is_withheld(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A personal column's written value stays out of the text, as its stored ones do."""
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE customer_email IN ('c@x.my', 'a@x.my')"
    asked = _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[sql], before=_people)
    env = asked.env
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("text")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    text = str(env.get("text") or "")
    assert "shipments.customer_email matches no row for one of its values" in text, text
    assert "c@x.my" not in text and "a@x.my" not in text and "b@x.my" not in text, text
    assert sql not in asked.executed


def test_a_raw_written_value_is_named(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A value the mask leaves raw is named, so the customer sees which member missed."""
    sql = "SELECT COUNT(*) AS n FROM shipments WHERE tier IN ('GOLD', 'silver')"
    asked = _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[sql], before=_people)
    env = asked.env
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("text")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    text = str(env.get("text") or "")
    assert "shipments.tier matches no row for 'GOLD'" in text, text
    assert "Stored values of tier: gold, silver." in text, text
    assert sql not in asked.executed


# -- Declared alias groups (amendment 2026-12-03d) --
#
# A measure may declare, as data, that two spellings name one concept on a column
# (demo ``outbound_kg``: txn_type ('OUT', 'outbound'), one per lake). An IN list whose
# literals are exactly a union of declared groups needs one stored member per group.
# Any other list is probed per member, in WHERE and CASE alike, whoever wrote it.

_GROUP = ("IN_TRANSIT", "In Transit")
_GROUP_SUM = "SUM(CASE WHEN status IN ('IN_TRANSIT', 'In Transit') THEN 1 ELSE 0 END)"


def _measure(groups: dict[str, Any], expression: str, onto: Any = None) -> Any:
    """``onto`` (a bare one by default) with a shipments measure declaring ``groups``."""
    from dms_executor.ontology import Ontology

    onto = onto if onto is not None else Ontology()
    if "shipment" not in onto.objects:
        onto.add_object("shipment", "shipments", ["shipment_id"])
    onto.add_measure("in_transit", "shipment", expression, value_groups=groups)
    return onto


def _declare(
    monkeypatch: pytest.MonkeyPatch,
    groups: dict[str, Any],
    expression: str,
    *,
    spaces: tuple[str, ...] = (OPS,),
    measure: Callable[[dict[str, Any], str, Any], Any] = _measure,
) -> dict[str, Any]:
    """The demo ontology an ask in one of ``spaces`` loads declares ``groups``.

    The returned state is read on every ask: change it and the next ask loads the
    changed ontology (a replaced or revoked declaration)."""
    from dms_executor import Executor
    from dms_executor.ontology import demo_ontology

    state: dict[str, Any] = {"groups": groups, "expression": expression}

    def _turn(self: Any, space_id: str | None) -> Any:
        onto = demo_ontology(Path(self._engine_lake()))
        if space_id in spaces and state["groups"]:
            measure(state["groups"], state["expression"], onto)
        return onto

    monkeypatch.setattr(Executor, "_demo_turn_ontology", _turn)
    return state


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT {_GROUP_SUM} AS n FROM shipments",
        "SELECT COUNT(*) AS n FROM shipments WHERE status IN ('In Transit', 'IN_TRANSIT')",
        "SELECT COUNT(*) AS n FROM shipments "
        "WHERE status IN ('In Transit', 'DELAYED', 'IN_TRANSIT')",
    ],
    ids=["case", "where_model_order", "union_of_two_groups"],
)
def test_a_declared_alias_group_serves_with_one_member_stored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str
) -> None:
    expression = f"{_GROUP_SUM} + SUM(CASE WHEN status = 'DELAYED' THEN 1 ELSE 0 END)"
    _declare(monkeypatch, {"status": [_GROUP, ("DELAYED",)]}, expression)
    asked = _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[sql])
    truth = _one(asked.db, sql)
    assert truth > 0
    env = asked.env
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED", env["badge"]
    assert env["rows"] == [{"n": truth}]
    assert asked.executed == [sql]


@pytest.mark.parametrize(
    ("groups", "expression", "sql", "verb"),
    [
        # Every member of a declared group absent: still asks back.
        (
            {"status": [("In Transit", "In-Transit")]},
            "SUM(CASE WHEN status IN ('In Transit', 'In-Transit') THEN 1 ELSE 0 END)",
            "SELECT SUM(CASE WHEN status IN ('In Transit', 'In-Transit') THEN 1 ELSE 0 END) "
            "AS n FROM shipments",
            "matches no row",
        ),
        # Part of a group with another group: not an exact union, probed per member.
        (
            {"status": [_GROUP, ("DELAYED",)]},
            f"{_GROUP_SUM} + SUM(CASE WHEN status = 'DELAYED' THEN 1 ELSE 0 END)",
            "SELECT COUNT(*) AS n FROM shipments WHERE status IN ('In Transit', 'DELAYED')",
            "matches no row",
        ),
        # No declaration: the same encoding list inside CASE is probed per member.
        (
            {},
            _GROUP_SUM,
            f"SELECT {_GROUP_SUM} AS n FROM shipments",
            "matches no row",
        ),
        # A declaration the expression does not bear out is ignored.
        (
            {"status": [_GROUP]},
            "SUM(CASE WHEN status = 'IN_TRANSIT' THEN 1 ELSE 0 END)",
            f"SELECT {_GROUP_SUM} AS n FROM shipments",
            "matches no row",
        ),
        # NOT IN of a partial union: the dead member excludes nothing.
        (
            {"status": [_GROUP, ("DELAYED",)]},
            f"{_GROUP_SUM} + SUM(CASE WHEN status = 'DELAYED' THEN 1 ELSE 0 END)",
            "SELECT COUNT(*) AS n FROM shipments WHERE status NOT IN ('In Transit', 'DELAYED')",
            "removes no row",
        ),
    ],
    ids=["group_all_absent", "partial_union", "undeclared", "declaration_ignored", "not_in"],
)
def test_a_list_that_is_not_an_exact_declared_union_is_not_served(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    groups: dict[str, Any],
    expression: str,
    sql: str,
    verb: str,
) -> None:
    _declare(monkeypatch, groups, expression)
    asked = _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[sql])
    env = asked.env
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("text")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    assert not env.get("drillthrough_token")
    text = str(env.get("text") or "")
    assert f"shipments.status {verb} for one of its values" in text, text
    assert "Stored values of status: CANCELLED, DELAYED, DELIVERED, IN_TRANSIT." in text, text
    assert sql not in asked.executed


@pytest.mark.parametrize(
    ("groups", "expression"),
    [
        ({"status": [_GROUP]}, "SUM(CASE WHEN status = 'IN_TRANSIT' THEN 1 ELSE 0 END)"),
        ({"status": [_GROUP, ("IN_TRANSIT",)]}, _GROUP_SUM),
        ({"status": [_GROUP, ()]}, _GROUP_SUM),
        ({"carrier": [_GROUP]}, _GROUP_SUM),
        ({"status": "IN_TRANSIT"}, _GROUP_SUM),
    ],
    ids=["member_not_in_expression", "member_in_two_groups", "empty_group", "wrong_column",
         "not_a_list"],
)
def test_the_load_check_ignores_a_declaration_the_expression_does_not_bear_out(
    groups: dict[str, Any], expression: str
) -> None:
    from dms_executor.stated_values import value_groups_of

    onto = _measure(groups, expression)
    assert onto.measures["in_transit"].value_groups == ()
    assert value_groups_of(onto) == {}


def test_a_kept_declaration_is_read_from_the_measures_in_hand() -> None:
    from dms_executor.stated_values import value_groups_of

    onto = _measure({"status": [_GROUP]}, _GROUP_SUM)
    assert onto.measures["in_transit"].value_groups == (("status", (_GROUP,)),)
    assert value_groups_of(onto) == {("shipments", "status"): frozenset({frozenset(_GROUP)})}


@pytest.mark.parametrize(
    "later",
    [{}, {"status": [("IN_TRANSIT",), ("In Transit",)]}],
    ids=["revoked", "replaced_by_two_concepts"],
)
def test_a_revoked_or_replaced_declaration_excuses_nothing_on_the_next_ask(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, later: dict[str, Any]
) -> None:
    """Groups are the ontology this ask loaded, replaced per ask, never kept from an
    earlier one (Grok review of a88c4d97: a process-global registry kept them)."""
    sql = f"SELECT {_GROUP_SUM} AS n FROM shipments"
    state = _declare(monkeypatch, {"status": [_GROUP]}, _GROUP_SUM)
    first = _ask(monkeypatch, tmp_path / "a", asked=R09_Q, planted=[sql])
    truth = _one(first.db, sql)
    assert first.env["abstained"] is False and first.env["rows"] == [{"n": truth}]
    state["groups"] = later
    second = _ask(monkeypatch, tmp_path / "b", asked=R09_Q, planted=[sql])
    env = second.env
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("text")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    text = str(env.get("text") or "")
    assert "shipments.status matches no row for one of its values" in text, text
    assert sql not in second.executed


_CITY_GROUP = ("Penang", "PENANG")
_CITY_SQL = "SELECT COUNT(*) AS n FROM locations WHERE city IN ('Penang', 'PENANG')"


def _city_measure(groups: dict[str, Any], expression: str, onto: Any) -> Any:
    onto.add_measure("penang_sites", "location", expression, value_groups=groups)
    return onto


def test_one_spaces_declaration_excuses_nothing_in_another_space(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Finance's ontology declares ('Penang', 'PENANG') on locations.city; Warehouse Ops'
    does not. Both Spaces read locations. The list serves in Finance only."""
    _declare(
        monkeypatch,
        {"city": [_CITY_GROUP]},
        "SUM(CASE WHEN city IN ('Penang', 'PENANG') THEN 1 ELSE 0 END)",
        spaces=(FINANCE,),
        measure=_city_measure,
    )
    declared = _ask(monkeypatch, tmp_path / "fin", asked=R09_Q, planted=[_CITY_SQL],
                    space_id=FINANCE)
    truth = _one(declared.db, _CITY_SQL)
    assert truth > 0
    assert declared.env["abstained"] is False, declared.env.get("text")
    assert declared.env["rows"] == [{"n": truth}]
    other = _ask(monkeypatch, tmp_path / "ops", asked=R09_Q, planted=[_CITY_SQL])
    env = other.env
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("text")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    assert "locations.city matches no row for one of its values" in str(env.get("text"))
    assert _CITY_SQL not in other.executed


def test_the_demo_measures_declare_their_encoding_groups(tmp_path: Path) -> None:
    """outbound_kg serves on the thin seed (outbound only). net_movement_kg declares
    WRITE_OFF as its own concept, which the thin seed does not store: it asks back."""
    from dms_executor.demo_warehouse import ensure_demo_warehouse
    from dms_executor.ontology import demo_ontology
    from dms_executor.stated_values import _ASK_GROUPS, filter_value_misses, value_groups_of

    db = ensure_demo_warehouse(tmp_path / "seed.duckdb")
    onto = demo_ontology(db)
    sql = f"SELECT {onto.measures['outbound_kg'].expression} AS v FROM transactions f"
    # Unbound (no ontology loaded for an ask): the list is probed per member, OUT missing.
    assert [m.value for m in filter_value_misses(sql, db, dialect="duckdb") or []] == ["OUT"]
    token = _ASK_GROUPS.set(value_groups_of(onto))
    out = onto.measures["outbound_kg"]
    assert out.value_groups == (("txn_type", (("OUT", "outbound"),)),)
    net = onto.measures["net_movement_kg"]
    assert net.value_groups == (
        ("txn_type", (("IN", "inbound"), ("OUT", "outbound"), ("WRITE_OFF",))),
    )
    try:
        assert filter_value_misses(sql, db, dialect="duckdb") == []
        misses = filter_value_misses(
            f"SELECT {net.expression} AS v FROM transactions f", db, dialect="duckdb"
        )
    finally:
        _ASK_GROUPS.reset(token)
    assert misses is not None and [(m.column, m.value) for m in misses] == [
        ("txn_type", "WRITE_OFF")
    ]


def test_a_repair_that_drops_a_sibling_or_branch_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Minor 2, through the route: after a miss on status, the writer may not drop the
    carrier branch of the same OR. The repair is refused; nothing is served."""
    monkeypatch.setenv("DMS_INSIGHTS_CALL_CAP", "3")
    dead = (
        "SELECT COUNT(*) AS n FROM shipments "
        "WHERE (status = 'In Transit' OR carrier = 'GDEX') AND sku = 'SKU-ALPHA'"
    )
    dropped = (
        "SELECT COUNT(*) AS n FROM shipments WHERE status = 'IN_TRANSIT' AND sku = 'SKU-ALPHA'"
    )
    asked = _ask(monkeypatch, tmp_path, asked=R09_Q, planted=[dead, dropped], door="loop")
    assert _one(asked.db, dropped) != _one(asked.db, dead.replace("In Transit", "IN_TRANSIT"))
    env = asked.env
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", (env.get("text"), env["rows"])
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    assert dropped not in asked.executed and dead not in asked.executed
    assert any("matches no row for one of its values" in s for s in asked.seen), asked.seen


def test_an_or_with_a_sibling_column_stays_protected() -> None:
    """Minor 2: after a miss on status, an OR that also filters carrier is not freed."""
    from dms_executor.stated_values import repair_protected_sql

    reason = (
        "value_not_found:The filter on shipments.status matches no row for one of its "
        "values, so the figure would leave out what you asked for."
    )
    mixed = (
        "SELECT COUNT(*) FROM shipments "
        "WHERE (status = 'In Transit' OR carrier = 'DHL MY') AND sku = 'SKU-ALPHA'"
    )
    kept = repair_protected_sql(mixed, reason, "duckdb")
    assert "carrier = 'DHL MY'" in kept and "status = 'In Transit'" in kept, kept
    only = (
        "SELECT COUNT(*) FROM shipments "
        "WHERE (status = 'In Transit' OR status = 'DELAYED') AND sku = 'SKU-ALPHA'"
    )
    freed = repair_protected_sql(only, reason, "duckdb")
    assert "status" not in freed and "sku = 'SKU-ALPHA'" in freed, freed

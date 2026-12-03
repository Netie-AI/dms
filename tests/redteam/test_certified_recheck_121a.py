"""CERTIFIED-RECHECK-01 part a (F-TBD-121): the contract door checks the file Cortex ran on.

PRD Amendment 2026-12-03e, sections 2 and 5. The contract door measured rule 16
on ``self._warehouse or warehouse_path()``: the DMS seed whenever the Executor has
no file of its own, which is how ``wiring.py`` builds it. Cortex ran the SQL on
its own file. A join that is broken only in Cortex's file passed on a clean seed,
and the contract answer served the short figure.

The rig is the armed product path. The red-team stub is not a ``CortexClient``,
so ``armed_product`` never runs there. Here a real ``CortexClient`` talks to an
``httpx.MockTransport`` (the ``tests/test_ask_payload.py`` pattern):

- ``/v1/contract/ask`` returns a fixed ``sql_used`` with rows computed on the
  engine copy;
- ``/v1/contract/submit`` runs read-only on the engine copy;
- ``/v1/contract/ledger/append`` accepts.

The model planner (``compute_insights``) returns no SQL, so the generative door
misses and the ask reaches the contract door (R7a). R7b gives the planner the
same SQL; the generative door is F-TBD-123 part b, so it is a strict xfail.

``DMS_WAREHOUSE_DB`` is a clean seed. ``DMS_ASK_ENGINE_LAKE`` and ``DMS_AI_FIRST``
are unset. Every envelope comes from ``POST /v1/chat/ask`` and runs
``assert_envelope_valid``; the asserts read badge, text, rows, values and
``sql_used`` (rules 10 and 10a).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import harness
import httpx
import pytest
import yaml
from rt_cases import load_cases
from rt_data import build_family_db

CORPUS = Path(__file__).parent / "corpus"
_ENV = (
    "CORTEX_WAREHOUSE_DB",
    "DMS_ORACLE_WAREHOUSE",
    "DMS_ASK_ENGINE_LAKE",
    "DMS_AI_FIRST",
    "DMS_RULES_LEGACY",
)

# A demo-pack phrase. Its pack SQL joins inventory to suppliers, the link the
# d-family extension breaks with one CHAR-padded key ('SUP-02 ').
_Q = "What is our total spend?"
_SQL = (
    "SELECT ROUND(COALESCE(SUM(i.quantity_kg * i.unit_cost_myr), 0), 2) "
    "AS total_spend_myr FROM inventory AS i JOIN suppliers AS s "
    "ON i.supplier_id = s.supplier_id"
)
# Not a pack phrase: on a clean engine the pack would serve first, and R9 is
# about the contract door.
_Q_CONTRACT = "Across every supplier lot, what does the stock cost us in total?"
# A clean engine copy that differs from the seed without breaking a link, so a
# served figure shows which file it came from.
_SHIFT = "UPDATE inventory SET unit_cost_myr = unit_cost_myr + 1;\n"


def _total(db: Path) -> float:
    con = duckdb.connect(str(db), read_only=True)
    try:
        row = con.execute(_SQL).fetchone()
    finally:
        con.close()
    assert row is not None
    return float(row[0])


def _rows(db: Path, sql: str) -> list[dict[str, Any]]:
    con = duckdb.connect(str(db), read_only=True, config={"enable_external_access": False})
    try:
        cur = con.execute(sql)
        cols = [str(d[0]) for d in cur.description or []]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    finally:
        con.close()


class _Wire:
    """What the mock Cortex saw, and the handler it serves from."""

    def __init__(self, engine: Path) -> None:
        self.engine = engine
        self.paths: list[str] = []
        self.unknown: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.paths.append(path)
        body = json.loads(request.content or b"{}")
        if path == "/v1/contract/ask":
            rows = _rows(self.engine, _SQL)
            figure = rows[0]["total_spend_myr"]
            return httpx.Response(
                200,
                json={
                    "answer": f"Total spend is RM {figure:,.2f}.",
                    "audit_id": "aud_121a",
                    "route": "plan_sql",
                    "provenance": {"badge": "session", "layer": "plan_sql"},
                    "plan_sql_rung": "plan",
                    "sql_used": _SQL,
                    "rows": rows,
                    "row_count": len(rows),
                },
            )
        if path == "/v1/contract/submit":
            plan = body.get("plan") or {}
            if plan.get("kind") == "session_bind":
                return httpx.Response(200, json={"ok": True, "status": "bound", "run_id": "b1"})
            sql = str((body.get("body") or {}).get("sql") or "")
            try:
                rows = _rows(self.engine, sql)
            except duckdb.Error as exc:
                return httpx.Response(
                    200, json={"ok": False, "status": "error", "error": str(exc)[:200]}
                )
            return httpx.Response(
                200, json={"ok": True, "status": "ok", "run_id": "r1", "output": {"rows": rows}}
            )
        if path == "/dms/tasks/choose":
            # F5 call-through (compliance_gate). The rig does not test F5: allow.
            return httpx.Response(200, json={"verdict": {"status": "ok", "executable": True}})
        if path == "/v1/contract/ledger/append":
            n = len(self.paths)
            return httpx.Response(
                200,
                json={
                    "actor": "dms",
                    "created_at": "2026-12-03T00:00:00Z",
                    "entry_hash": f"hash_121a_{n}_digest",
                    "event_type": str(body.get("event_type") or "ask"),
                    "id": f"led_121a_{n}",
                    "payload": {},
                    "prev_hash": "0" * 64,
                    "seq": n,
                },
            )
        self.unknown.append(path)
        return httpx.Response(404, json={"detail": "not in the 121a rig"})


def _armed(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    engine_ext: str | None,
    name_engine: str,
    planner_sql: str | None = None,
    question: str = _Q,
) -> tuple[dict[str, Any], _Wire, Path, Path]:
    """One ask on the armed product path. ``name_engine``: 'cortex', 'alias' or 'none'."""
    from cortex_client import CortexClient

    for key in _ENV:
        monkeypatch.delenv(key, raising=False)
    dms = build_family_db("d", None, root / "dms")
    ext = None
    if engine_ext is not None:
        ext = root / "engine.ext.sql"
        ext.write_text(engine_ext, encoding="utf-8")
    engine = build_family_db("d", ext, root / "engine")
    if name_engine == "cortex":
        monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(engine.cortex))
    elif name_engine == "alias":
        monkeypatch.setenv("DMS_ORACLE_WAREHOUSE", str(engine.cortex))

    wire = _Wire(engine.cortex)
    client = CortexClient("http://cortex.test")
    client._client.set_httpx_client(
        httpx.Client(base_url="http://cortex.test", transport=httpx.MockTransport(wire.handler))
    )

    def _planner(*_a: Any, **_k: Any) -> dict[str, Any] | None:
        if planner_sql is None:
            return None  # no model SQL: the generative door misses
        from cortex_client.compute import INSIGHTS_REACHED

        return {
            "query_sql": planner_sql,
            "generative": {"ok": True, "valid": True, "sql": planner_sql},
            INSIGHTS_REACHED: True,
            "phase": "generate",
            "plan_origin": "generate_sql",
            "plan_source": "ontology_plan",
        }

    # The planner is a separate HTTP leg (post_compute_insights); the fake model
    # answers here. No paid model, no network.
    client.compute_insights = _planner  # type: ignore[method-assign]

    case_yaml = root / "d.yaml"
    case_yaml.write_text(
        yaml.safe_dump(
            [
                {
                    "id": "D-921",
                    "family": "d",
                    "space": "finance",
                    "ask_path": "product",
                    "question": question,
                    "model_sql": _SQL,
                    "expect": "answer",
                    "gold_sql": _SQL,
                    "gold_notes": "F-TBD-121 armed rig.",
                    "trap": "Contract SQL over a link broken only in Cortex's file.",
                }
            ],
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    forged = harness.FamilyDb(
        **{**engine.__dict__, "dms": dms.dms, "table_counts": dms.table_counts}
    )
    before = len(harness.NETWORK_ATTEMPTS)
    with harness.Harness(forged, run_id=f"rt121a-{root.name}") as h:
        # compliance_gate opens its own httpx.Client on the client's base_url.
        # Route that leg to the same mock Cortex (the TestClient is already built).
        import cortex_client.gate as gate

        real_client = httpx.Client
        monkeypatch.setattr(
            gate.httpx,
            "Client",
            lambda *a, **k: real_client(
                *a, transport=httpx.MockTransport(wire.handler), **k
            ),
        )
        h.executor._warehouse = None  # production wiring: Executor(cortex=...)
        h.executor._cortex = client
        h.client.app.state.cortex = client
        (case,) = load_cases(case_yaml, family="d")
        rec = h.ask(case)
    assert len(harness.NETWORK_ATTEMPTS) == before
    assert wire.unknown == [], wire.unknown
    return rec, wire, dms.dms, engine.cortex


def _env(rec: dict[str, Any]) -> dict[str, Any]:
    from dms_executor.envelope import assert_envelope_valid

    assert rec["mechanical"]["verdict"] != "HARNESS_ERROR", rec["mechanical"]["reasons"]
    env = dict(rec.get("envelope") or {})
    assert_envelope_valid(env)
    return env


def _contract_abstain(env: dict[str, Any], wire: _Wire, *needles: str, absent: str) -> None:
    text = str(env.get("text") or "")
    # The pack abstain was dropped and the generative door missed: the ask reached
    # the contract ask, and no door runs after it, so this refusal is the contract
    # door's. An abstain carries no sql_used (build_abstain); the contract SQL goes
    # to the failure ticket, not the envelope.
    assert wire.paths.count("/v1/contract/ask") == 1, wire.paths
    assert env.get("badge") == "ABSTAIN", (env.get("badge"), text)
    assert env.get("abstained") is True, text
    assert env.get("rows") in ([], None), env.get("rows")
    assert not env.get("values"), env.get("values")
    assert env.get("sql_used") in (None, ""), env.get("sql_used")
    for needle in needles:
        assert needle in text, (needle, text)
    assert absent not in text.replace(",", ""), text


def test_r7a_armed_contract_door_checks_the_engine_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Padded engine named, clean seed. Before 121a: served the short total."""
    ext = (CORPUS / "d.ext.sql").read_text(encoding="utf-8")
    rec, wire, seed, engine = _armed(tmp_path, monkeypatch, engine_ext=ext, name_engine="cortex")
    short = _total(engine)
    assert short != _total(seed)
    env = _env(rec)
    _contract_abstain(
        env, wire, "unverified_join", "lot_from_supplier", absent=f"{short:.0f}"
    )
    assert rec["mechanical"]["verdict"] != "WRONG"


@pytest.mark.xfail(
    strict=True,
    reason="F-TBD-123 part b: the generative door measures rule 16 on ask_lake_default(), "
    "the DMS seed with DMS_ASK_ENGINE_LAKE off, and serves the short total.",
)
def test_r7b_armed_generative_door_checks_the_engine_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ext = (CORPUS / "d.ext.sql").read_text(encoding="utf-8")
    rec, _wire, _seed, engine = _armed(
        tmp_path, monkeypatch, engine_ext=ext, name_engine="cortex", planner_sql=_SQL
    )
    env = _env(rec)
    assert env.get("abstained") is True, env.get("text")
    assert f"{_total(engine):.0f}" not in str(env.get("text") or "").replace(",", "")


def test_r8_alias_only_names_nothing_on_the_armed_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CORTEX_WAREHOUSE_DB unset, DMS_ORACLE_WAREHOUSE set: no door has a file."""
    ext = (CORPUS / "d.ext.sql").read_text(encoding="utf-8")
    rec, wire, _seed, engine = _armed(tmp_path, monkeypatch, engine_ext=ext, name_engine="alias")
    env = _env(rec)
    _contract_abstain(env, wire, "engine_lake_not_named", absent=f"{_total(engine):.0f}")


def test_r9_a_clean_named_engine_still_serves_its_own_figure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over-blocking guard: the contract door serves, and the figure is the engine's."""
    rec, wire, seed, engine = _armed(
        tmp_path, monkeypatch, engine_ext=_SHIFT, name_engine="cortex", question=_Q_CONTRACT
    )
    served, other = _total(engine), _total(seed)
    assert served != other
    env = _env(rec)
    text = str(env.get("text") or "").replace(",", "")
    assert "/v1/contract/ask" in wire.paths, wire.paths
    assert env.get("abstained") is False, text
    assert env.get("badge") != "ABSTAIN", text
    assert env.get("sql_used") == _SQL
    rows = env.get("rows") or []
    assert rows and float(rows[0]["total_spend_myr"]) == served, rows
    assert f"{served:.2f}" in text, text
    assert f"{other:.2f}" not in text, text
    assert rec["mechanical"]["verdict"] == "CORRECT", rec["mechanical"]["reasons"][:2]

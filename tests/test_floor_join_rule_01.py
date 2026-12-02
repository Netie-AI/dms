"""F-TBD-104 floor check 4: rule 16 (the Space join rule) runs on the AI floor.

Until this fix the floor (``DMS_AI_FLOOR=1``) ran the model's SQL once it was
granted, read-only, explained, guarded for repeated input, in the asked
currency and honoured the stated qualifiers. It never ran the join rule the
generative path runs (``unverified_join_reason`` over the Space ontology, or
``no_ontology_join_reason``). So a join along no verified link, or a parent
value summed over its children (a fan trap), was served as a figure:

- Customer Space: schools joined to districts on the school id served
  ``school_count=1`` for "How many schools are in the North district?" (3).
- Customer Space: ``COUNT(d.district_id)`` over schools served 4 districts (2).
- Demo Ops Space (DEMO-JOIN-RULE-01): ``SUM(l.capacity_kg)`` joined to
  inventory served 630,000 for capacity (450,000).

Now the floor runs the same rule after its other checks. A refused join is a
miss the model is told about and may repair. A join the model does not repair
ends the ask as ``unverified_join``, which ``reconfirm_disposition`` classes as
an offer: the ask route attaches the reconfirm, not a bare refusal.

A customer Space with no stored ontology has no declared link to check a join
against (Main, option A): the floor serves the join, never under a confident
badge. It is capped at ``L2_ANOMALOUS`` with ``ai_floor.join_rule=unlinked``
and one visible line. Fan-trap detection from the lake's keys is PRD intake.

JOIN-HOLE-01 (dms#527) and F-TBD-74 stay must-fails on their own paths
(``test_join_hole_01``, ``test_total_guard_01``); this file pins the floor.

Every case posts ``POST /v1/chat/ask`` and asserts the envelope (CLAUDE.md
rules 10 and 10a): ``assert_envelope_valid``, the rendered ``text``, the
returned ``rows`` and ``sql_used``. No live model: the customer cases use
``test_onto_derive_01``'s connected Space with a fixed model reply; the demo
case uses a stand-in OpenVault (``DMS_AI_FLOOR_DIRECT=1``).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import test_onto_derive_01 as od
from dms_core import ov_chat
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor.demo_warehouse import execute_sql
from dms_executor.ai_floor import UNLINKED_BADGE, UNLINKED_JOIN_LINE
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from dms_executor.space_ontology import set_ontology_store
from test_floor_stated_values_01 import _floor, _floor_space
from test_floor_total_guard_01 import _Cortex, _sql_reply
from test_ov_wait_01 import _OV, _ask_client
from test_total_guard_01 import CUSTOMERS, ORDERS, _file_space

_OPS = "dddddddd-dddd-dddd-dddd-dddddddddddd"
_FAN_TRAP_Q = "How many districts have schools?"
_FAN_TRAP = (
    "SELECT COUNT(d.district_id) AS district_count FROM bronze.public_districts d "
    "JOIN bronze.public_schools s ON s.district_id = d.district_id"
)
_CAPACITY_Q = "What is the total warehouse capacity?"
_CAPACITY_FANNED = (
    "SELECT SUM(l.capacity_kg) AS total FROM locations l "
    "JOIN inventory i ON i.location_id = l.location_id"
)
_CAPACITY = "SELECT SUM(capacity_kg) AS total FROM locations"
_BY_REGION_Q = "Order amount by region"
_BY_REGION = (
    f"SELECT c.region, SUM(CAST(o.amount AS INTEGER)) AS total FROM {ORDERS} o "
    f"JOIN {CUSTOMERS} c ON o.customer_id = c.customer_id GROUP BY c.region ORDER BY c.region"
)
_ONE_TABLE = f"SELECT SUM(CAST(amount AS INTEGER)) AS total FROM {ORDERS}"


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return od.make_minter(monkeypatch)


@pytest.fixture()
def store() -> Iterator[OntologyStore]:
    fresh = OntologyStore()
    prev = set_ontology_store(fresh)
    try:
        yield fresh
    finally:
        set_ontology_store(prev)


def _blob(env: dict[str, Any]) -> str:
    return " ".join(str(a) for a in env.get("assumptions") or [])


def _refused(env: dict[str, Any], wrong: str) -> None:
    """No figure, no row, and the reconfirm offer rather than a bare refusal."""
    assert env["badge"] == "ABSTAIN", (env["text"], env.get("assumptions"))
    assert env["abstained"] is True
    assert env["values"] == []
    assert env["rows"] == []
    assert env["sql_used"] is None
    assert not env.get("drillthrough_token")
    assert wrong not in str(env["text"]).replace(",", "")
    assert "unverified_join" in _blob(env) + str(env.get("ai_floor")), env
    offer = env.get("reconfirm")
    assert isinstance(offer, dict), env
    assert "unverified_join" in str(offer.get("reason_code")), offer


def test_customer_join_off_the_verified_link_is_never_served(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = _floor_space(tmp_path, monkeypatch, minter)
    assert od._oracle(rig.lake, od.WRONG_JOIN_SQL) == [{"school_count": 1}]  # truth is 3

    env = rig.ask(od.VERIFIED_Q, {"query_sql": od.WRONG_JOIN_SQL})

    assert rig.cortex.executed == []  # the wrong join never ran
    assert len(rig.cortex.insights) >= 2  # the miss went back to the model
    _refused(env, "school_count=1")
    assert "1 school" not in str(env["text"])


def test_customer_fan_trap_is_never_served_and_the_repair_is(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = _floor_space(tmp_path, monkeypatch, minter)
    assert od._oracle(rig.lake, _FAN_TRAP) == [{"district_count": 4}]  # truth is 2

    env = rig.ask(_FAN_TRAP_Q, {"query_sql": _FAN_TRAP})

    assert rig.cortex.executed == []
    _refused(env, "district_count=4")
    assert "fan_trap" in _blob(env) + str(env.get("ai_floor")), env

    fixed = _FAN_TRAP.replace("COUNT(d.district_id)", "COUNT(DISTINCT d.district_id)")
    rig.cortex.insights.clear()
    env = rig.ask(_FAN_TRAP_Q, {"query_sql": fixed})

    assert rig.cortex.executed == [fixed]
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["sql_used"] == fixed
    assert env["rows"] == [{"district_count": 2}]
    assert "2" in str(env["text"])
    assert "join_rule" in env["ai_floor"]["checks"]


def test_demo_capacity_fan_out_is_repaired_before_it_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEMO-JOIN-RULE-01 on the floor: one location per lot is not capacity."""
    monkeypatch.setattr(ov_chat, "_sleep", lambda _s: None)
    cortex = _Cortex()
    ov = _OV([_sql_reply(_CAPACITY_FANNED), _sql_reply(_CAPACITY)])
    monkeypatch.setattr(httpx, "post", ov)
    client = _ask_client(tmp_path, monkeypatch, cortex)  # type: ignore[arg-type]
    monkeypatch.setenv("DMS_SERVING_DEADLINE_S", "60")
    cortex.db = tmp_path / "ov_wait.duckdb"
    fanned = float(execute_sql(_CAPACITY_FANNED, path=cortex.db, product=True)[0]["total"])
    real = float(execute_sql(_CAPACITY, path=cortex.db, product=True)[0]["total"])
    assert fanned != real
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={"question": _CAPACITY_Q, "space_id": _OPS, "session_id": "ses_floor_join"},
        )
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    assert_envelope_valid(body)
    assert cortex.submits == [_CAPACITY]
    assert len(ov.calls) == 2
    # The floor's refusal reaches the writer. The fanned figure is not shown
    # back to it as a result that ran.
    repair = str(ov.calls[1]["json"]["messages"])
    assert "unverified_join" in repair
    assert f"{fanned:.1f}" not in repair
    assert body["abstained"] is False, body["text"]
    assert body["sql_used"] == _CAPACITY
    assert len(body["rows"]) == 1
    assert float(body["rows"][0]["total"]) == pytest.approx(real)
    flat = body["text"].replace(",", "")
    assert f"{fanned:.0f}" not in flat
    assert any(f"{real:.{p}f}" in flat for p in (0, 1, 2)), body["text"]


def test_no_ontology_join_is_served_amber_with_the_unverified_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    _floor(monkeypatch)
    rig = _file_space(tmp_path, monkeypatch, minter)
    truth = od._oracle(rig.lake, _BY_REGION)
    assert len(truth) == 2

    env = rig.ask(_BY_REGION_Q, {"query_sql": _BY_REGION})

    assert rig.cortex.executed == [_BY_REGION]
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["badge"] == UNLINKED_BADGE  # served, never green
    assert env["sql_used"] == _BY_REGION
    assert [(r["region"], int(r["total"])) for r in env["rows"]] == [
        (r["region"], int(r["total"])) for r in truth
    ]
    assert UNLINKED_JOIN_LINE in str(env["text"])
    assert env["ai_floor"]["join_rule"] == "unlinked"
    assert "ai_floor: join_rule=unlinked" in _blob(env)

    # One table read joins nothing: the same Space keeps its confident badge.
    rig.cortex.executed.clear()
    env = rig.ask("What is the total order amount?", {"query_sql": _ONE_TABLE})
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED"
    assert UNLINKED_JOIN_LINE not in str(env["text"])
    assert "join_rule" not in env["ai_floor"]

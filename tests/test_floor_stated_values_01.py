"""F-TBD-104 floor check 3: a value the question states must restrict the floor's SQL.

Until this fix the floor (``DMS_AI_FLOOR=1``) ran the model's SQL as long as
it was granted, read-only and explained. Asked "How many kg of inventory do we
hold at warehouse WH-A?", SQL with no ``location_id`` filter served the whole
stock. The generative path refuses that through ``unhonored_qualifier_reason``
(the qualifier guard: named filters, rank windows, time grains); the floor did
not.

Now the floor runs that guard after the SQL checks, TOTAL-GUARD-01 and
currency. A dropped qualifier is a miss the model is told about.

Option A (Main, 2026-12-02): STATED-VALUE-01 (``dropped_stated_value_reason``,
the data-backed check on customer tables) stays OFF the floor. On the floor it
refused Harborline gold q04 ("late-delivery rate" read as the stored value
"Late delivery") and probed every granted table per statement, about 160 s for
three attempts on a 50-table Space. The fix is routed to PRD intake with the
round-2 value-literal P0s. Until it lands, the customer-table case below is a
strict xfail: it names the gap and flips when the floor gains the check.

Every case posts ``POST /v1/chat/ask`` and asserts the envelope (CLAUDE.md
rules 10 and 10a): ``assert_envelope_valid``, the rendered ``text``, the
returned ``rows`` and ``sql_used``. The customer cases use a connected non-demo
Space (``test_onto_derive_01``'s rig); the demo case uses the Finance Space.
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
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from dms_executor.space_ontology import set_ontology_store
from test_floor_total_guard_01 import _Cortex, _sql_reply
from test_ov_wait_01 import _OV, _SPACE, _ask_client

_DROPPED = (
    "SELECT COUNT(*) AS school_count FROM bronze.public_schools s "
    "JOIN bronze.public_districts d ON s.district_id = d.district_id"
)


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


def _floor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    monkeypatch.delenv("DMS_AI_FLOOR_DIRECT", raising=False)
    monkeypatch.delenv("DMS_QUALIFIER_AI", raising=False)


def _floor_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> od._Space:
    """The connected Space. Insights records the floor's catalog as it comes.

    The derive rig parses a Cortex ontology body; the floor sends its own
    catalog, so the model seam here records it unparsed.
    """
    _floor(monkeypatch)
    rig = od._space(tmp_path, monkeypatch, minter)
    cortex = rig.cortex

    def _insights(question: str, **kw: Any) -> dict[str, Any]:
        cortex.insights.append({"question": question, **kw})
        return dict(cortex.payload)

    monkeypatch.setattr(cortex, "compute_insights", _insights)
    return rig


@pytest.mark.xfail(
    strict=True,
    reason=(
        "F-TBD-104 check 3 option A: STATED-VALUE-01 is off the floor until its "
        "q04 false refusal and probe cost are fixed (PRD intake)"
    ),
)
def test_customer_value_dropped_by_the_sql_is_never_served(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = _floor_space(tmp_path, monkeypatch, minter)
    every = od._oracle(rig.lake, _DROPPED)
    assert every == [{"school_count": 4}]

    env = rig.ask(od.VERIFIED_Q, {"query_sql": _DROPPED})

    # The unfiltered count never ran and never reached the asker.
    assert rig.cortex.executed == []
    assert len(rig.cortex.insights) >= 2  # the miss went back to the model
    assert env["badge"] == "ABSTAIN", (env["text"], env.get("assumptions"))
    assert env["abstained"] is True
    assert env["values"] == []
    assert env["rows"] == []
    assert env["sql_used"] is None
    assert "school_count=4" not in str(env["text"])
    assert "No figure" in str(env["text"]) or "not stating a figure" in str(env["text"])
    blob = " ".join(str(a) for a in env.get("assumptions") or [])
    assert "named_filter=North" in blob, blob


def test_customer_value_the_sql_filters_is_served(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = _floor_space(tmp_path, monkeypatch, minter)

    env = rig.ask(od.VERIFIED_Q, {"query_sql": od.VERIFIED_SQL})

    assert rig.cortex.executed == [od.VERIFIED_SQL]
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["sql_used"] == od.VERIFIED_SQL
    assert env["rows"] == [{"school_count": 3}]
    assert "3" in str(env["text"])
    blob = " ".join(str(a) for a in env.get("assumptions") or [])
    assert "stated_values" in blob


def test_demo_warehouse_named_in_the_question_must_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The demo tables keep the vocabulary guard: "warehouse WH-A" is a filter."""
    monkeypatch.setattr(ov_chat, "_sleep", lambda _s: None)
    unfiltered = "SELECT SUM(quantity_kg) AS kg FROM inventory"
    filtered = "SELECT SUM(quantity_kg) AS kg FROM inventory WHERE location_id = 'WH-A'"
    cortex = _Cortex()
    ov = _OV([_sql_reply(unfiltered), _sql_reply(filtered)])
    monkeypatch.setattr(httpx, "post", ov)
    client = _ask_client(tmp_path, monkeypatch, cortex)  # type: ignore[arg-type]
    monkeypatch.setenv("DMS_SERVING_DEADLINE_S", "60")
    cortex.db = tmp_path / "ov_wait.duckdb"
    whole = execute_sql(unfiltered, path=cortex.db, product=True)[0]["kg"]
    at_a = execute_sql(filtered, path=cortex.db, product=True)[0]["kg"]
    assert whole != at_a
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={
                "question": "How many kg of inventory do we hold at warehouse WH-A?",
                "space_id": _SPACE,
                "session_id": "ses_floor_sv",
            },
        )
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    assert_envelope_valid(body)
    assert cortex.submits == [filtered]
    assert len(ov.calls) == 2
    assert body["abstained"] is False, body["text"]
    assert body["sql_used"] == filtered
    assert len(body["rows"]) == 1
    assert float(body["rows"][0]["kg"]) == pytest.approx(float(at_a))
    flat = body["text"].replace(",", "")
    assert f"{float(whole):.0f}" not in flat

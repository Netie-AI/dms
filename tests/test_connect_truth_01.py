"""CONNECT-TRUTH-01 (#762, under #178): cut-off or old data is never served as whole and current.

Journey audit 2026-12-02 (readiness section 6 item 5), routed through
prd-agent intake (F-TBD-69 / F-TBD-70):

- A SQL source table that hit its landing row cap is a prefix of the source.
  A total, count or ranking over it abstains and names the table. A
  key-filtered row read is served, never above L2, with the cut-off named.
- ``as_of`` is the oldest ``extracted_at`` of the cited sources, so a pull
  from last week is not stamped as now.

Every case lands through ``POST /v1/studio/sources/sql`` and asks through
``POST /v1/chat/ask``, asserting the customer envelope's text and rows
(rule 10a).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor.envelope import _reads_the_whole_table, assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from dms_executor.space_ontology import set_ontology_store
from test_db_connector import _FakeConnection, _install
from test_ingest_fixes_277 import DATA, FKS, PKS, SUM_Q, SUM_SQL, TABLES, TYPES, _Rig
from test_onto_derive_01 import _multiset, make_minter

LOOKUP_Q = "What is the budget of the Birch school?"
LOOKUP_SQL = "SELECT name, budget FROM bronze.public_schools WHERE name = 'Birch'"


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return make_minter(monkeypatch)


@pytest.fixture()
def store() -> Iterator[OntologyStore]:
    fresh = OntologyStore()
    prev = set_ontology_store(fresh)
    try:
        yield fresh
    finally:
        set_ontology_store(prev)


def _land(rig: _Rig, space_id: str, *, max_rows: int | None = None) -> dict[str, Any]:
    _install(
        rig.monkeypatch,
        _FakeConnection(TABLES, DATA, pks=PKS, fks=FKS, column_types=TYPES),
    )
    body: dict[str, Any] = {
        "kind": "postgresql",
        "host": "db.example.net",
        "database": "schools",
        "user": "reader",
        "password": "pw-never-echoed",
        "space_id": space_id,
    }
    if max_rows is not None:
        body["max_rows"] = max_rows
    r = rig.client.post("/v1/studio/sources/sql", json=body)
    assert r.status_code == 200, r.text
    return dict(r.json())


def _table(receipt: dict[str, Any], name: str) -> dict[str, Any]:
    return next(t for t in receipt["tables"] if t["bronze_table"] == name)


def _assumptions(env: dict[str, Any]) -> str:
    return " ".join(str(a) for a in env.get("assumptions") or [])


def test_a_total_over_a_cut_off_table_abstains_and_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter, store: OntologyStore
) -> None:
    rig = _Rig(tmp_path, monkeypatch, minter)
    space = rig.space("Capped schools")
    receipt = _land(rig, space, max_rows=3)
    # The landing receipt already said so. The answer did not.
    assert _table(receipt, "bronze.public_schools")["truncated"] is True
    assert _table(receipt, "bronze.public_districts")["truncated"] is False

    env = rig.ask(space, SUM_Q, SUM_SQL)
    assert_envelope_valid(env)
    text = str(env.get("text") or "")
    # Main served 300.75, the North total of the 3 landed rows, as the answer.
    assert env["abstained"] is True, (env["badge"], text)
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == []
    assert "300.75" not in text and "310.75" not in text
    assert "public_schools" in text and "cut off" in text, text
    assert "public_districts" not in text, text
    assert "cut_off_source: public_schools (landed 3 rows)" in _assumptions(env)


def test_a_key_lookup_on_a_cut_off_table_is_served_below_green_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter, store: OntologyStore
) -> None:
    rig = _Rig(tmp_path, monkeypatch, minter)
    space = rig.space("Capped lookup")
    _land(rig, space, max_rows=3)

    env = rig.ask(space, LOOKUP_Q, LOOKUP_SQL)
    assert_envelope_valid(env)
    text = str(env.get("text") or "")
    assert env["abstained"] is False, text
    assert env["badge"] not in {"L0_CERTIFIED", "L1_GOVERNED_METRIC"}
    assert _multiset(env["rows"]) == _multiset([{"name": "Birch", "budget": 200.25}])
    assert "public_schools" in text and "cut off" in text, text
    assert "may be missing" in text, text


def test_a_whole_landing_answers_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter, store: OntologyStore
) -> None:
    rig = _Rig(tmp_path, monkeypatch, minter)
    space = rig.space("Whole schools")
    receipt = _land(rig, space)
    assert all(t["truncated"] is False for t in receipt["tables"])

    env = rig.ask(space, SUM_Q, SUM_SQL)
    assert_envelope_valid(env)
    text = str(env.get("text") or "")
    assert env["badge"] == "L2_VALIDATED" and env["abstained"] is False, text
    assert _multiset(env["rows"]) == _multiset([{"total_budget": 310.75}])
    assert "310.75" in text
    assert "cut off" not in text
    assert "cut_off_source" not in _assumptions(env)
    assert not any("truncated" in s for s in env.get("sources") or [])


def test_as_of_is_when_the_data_was_pulled_not_when_it_was_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter, store: OntologyStore
) -> None:
    rig = _Rig(tmp_path, monkeypatch, minter)
    space = rig.space("Dated schools")
    receipt = _land(rig, space)
    pulled = {t["bronze_table"]: t["extracted_at"] for t in receipt["tables"]}
    assert all(isinstance(v, str) and v for v in pulled.values()), pulled

    one = rig.ask(space, LOOKUP_Q, LOOKUP_SQL)
    assert_envelope_valid(one)
    assert one["abstained"] is False, one.get("text")
    assert _multiset(one["rows"]) == _multiset([{"name": "Birch", "budget": 200.25}])
    # Main stamped the ask's wall clock here.
    assert one["as_of"] == pulled["bronze.public_schools"], (one["as_of"], pulled)

    both = rig.ask(space, SUM_Q, SUM_SQL)
    assert_envelope_valid(both)
    assert _multiset(both["rows"]) == _multiset([{"total_budget": 310.75}])
    assert both["as_of"] == min(pulled.values(), key=_instant), (both["as_of"], pulled)
    assert _instant(both["as_of"]) <= datetime.now(UTC)


def _instant(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@pytest.mark.parametrize(
    ("sql", "whole"),
    [
        ("SELECT SUM(budget) FROM bronze.t", True),
        ("SELECT COUNT(*) FROM bronze.t WHERE id = 1", True),
        ("SELECT region, budget FROM bronze.t GROUP BY region, budget", True),
        ("SELECT DISTINCT region FROM bronze.t WHERE id > 1", True),
        ("SELECT name FROM bronze.t WHERE id > 1 ORDER BY budget DESC LIMIT 3", True),
        ("SELECT name, rank() OVER (ORDER BY budget) FROM bronze.t WHERE id = 1", True),
        ("SELECT name FROM bronze.t", True),
        ("not sql at all (", True),
        (None, True),
        ("SELECT name, budget FROM bronze.t WHERE id = 2", False),
    ],
)
def test_only_a_filtered_row_read_counts_as_not_needing_every_row(
    sql: str | None, whole: bool
) -> None:
    assert _reads_the_whole_table(sql) is whole

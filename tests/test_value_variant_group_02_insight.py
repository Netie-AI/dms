"""F-TBD-117 phase 2 - a label stored in several spellings is never proven or replayed.

``insight_proof`` groups a measure by a label and states a share of it. When the
label stores one value in several spellings (``North``, ``'north '``, ``NORTH``,
or ``''`` beside ``'  '``), each spelling is its own row, so the
share splits that value. Before any submit the run and the pin replay read the
statement as written beside its merged reading (``value_variants``); when they
differ the candidate refuses with the closed code ``label_split``. It is never
served at L0 or L1, and nothing of it is submitted.

Routes only: ``POST /v1/insight-proof/run`` and ``POST /v1/insight-proof/pins/
{asset_id}/replay`` with ``DMS_INSIGHT_PROOF=1`` on the approved store. Asserts
are on the rendered text, the rows and the badge (hard rules 10 and 10a).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from dms_executor import insight_proof as ip
from dms_executor import insight_register as ir
from dms_executor.envelope import assert_envelope_valid

from tests import test_insight_proof_03_register as _reg
from tests.test_insight_proof_01 import _seed_sales
from tests.test_insight_proof_03_register import (
    _B_GRANTS,
    _B_HEADLINE,
    _build,
    _pin,
    _update,
    _World,
)

# The INS-PROOF-03 fixtures: flag on, a fresh approved store, the Sales lake.
flag_on = _reg.flag_on
world = _reg.world
_fresh_store = _reg._fresh_store

_LABEL = "Territory.name"
#: The alias the wrapper gives the label column of this candidate.
_LABEL_ALIAS = "Territory_name"
_SPLITS = {
    "trailing-space-lower": "UPDATE Sales.Territory SET name = 'north ' WHERE territory_id = 3",
    "upper": "UPDATE Sales.Territory SET name = 'NORTH' WHERE territory_id = 3",
    # Two blank spellings fold to one blank; a lone '' beside NULL is no split (phase 1).
    "two-blank-spellings": (
        "UPDATE Sales.Territory SET name = CASE territory_id WHEN 3 THEN '' ELSE '  ' END "
        "WHERE territory_id IN (3, 4)"
    ),
}


def _world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *edits: str) -> _World:
    wh = _seed_sales(tmp_path / "lake_split.duckdb")
    for sql in edits:
        _update(wh, sql)
    return _build(monkeypatch, wh, approved_store=True, grants=_B_GRANTS)


def _label_insights(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [i for i in body["insights"] if _LABEL in i["envelope"]["text"]]


def _label_submits(w: _World) -> list[str]:
    return [s for s in w.cortex.submits if _LABEL_ALIAS in s]


@pytest.mark.parametrize("edit", sorted(_SPLITS))
def test_a_run_refuses_a_label_stored_in_several_spellings(
    flag_on: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edit: str
) -> None:
    w = _world(tmp_path, monkeypatch, _SPLITS[edit])
    res = w.run()
    assert res.status_code == 200, res.text
    body = res.json()
    assert _label_insights(body) == []
    for item in body["insights"]:
        assert_envelope_valid(item["envelope"])
        assert "North" not in item["envelope"]["text"]
    refused = [r for r in body["refused"] if _LABEL in r["candidate"]]
    assert [r["code"] for r in refused] == ["label_split"]
    text = refused[0]["text"]
    assert text == ip.REFUSALS["label_split"]
    assert not re.search(r"\d", text)
    for token in ("North", "north", "Territory", "Sales"):
        assert token not in text
    # Refused before any submit: no statement grouping by the label reached Cortex.
    assert _label_submits(w) == []
    assert body["counts"] == {"proven": len(body["insights"]), "refused": len(body["refused"])}


def test_one_spelling_twice_is_one_label_and_still_proves(
    flag_on: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = _world(
        tmp_path, monkeypatch, "UPDATE Sales.Territory SET name = 'North' WHERE territory_id = 3"
    )
    body = w.run().json()
    hits = _label_insights(body)
    assert hits, [i["envelope"]["text"] for i in body["insights"]]
    env = hits[0]["envelope"]
    assert env["badge"] in ("L1_GOVERNED_METRIC", "L0_CERTIFIED")
    assert env["abstained"] is False
    north = [r for r in env["rows"] if r["label"] == "North"]
    assert len(north) == 1 and north[0]["value"] == 930.0
    assert not [r for r in body["refused"] if r["code"] == "label_split"]
    assert_envelope_valid(env)


def test_the_unsplit_lake_still_serves_the_approved_headline(world: _World) -> None:
    body = world.run().json()
    texts = [i["envelope"]["text"] for i in _label_insights(body)]
    assert _B_HEADLINE in texts
    assert "9.1 pct of order_amount lands on rows with no Territory.name value" in texts
    assert not [r for r in body["refused"] if r["code"] == "label_split"]


@pytest.mark.parametrize("edit", sorted(_SPLITS))
def test_a_replay_refuses_once_the_label_gains_a_spelling(world: _World, edit: str) -> None:
    asset_id, pre, _ = _pin(world)
    assert pre["envelope"]["text"] == _B_HEADLINE
    _update(world.wh, _SPLITS[edit])
    before = list(world.cortex.submits)
    res = world.replay(asset_id)
    assert res.status_code == 200, res.text
    body = res.json()
    env = body["envelope"]
    assert env["abstained"] is True
    assert env["badge"] == "ABSTAIN"
    assert env["badge"] not in ("L0_CERTIFIED", "L1_GOVERNED_METRIC")
    assert env["values"] == [] and env["rows"] == []
    assert env["text"] == ir.TEXTS["label_split"]
    for token in ("North", "86.4", "Unchanged since"):
        assert token not in env["text"]
    assert_envelope_valid(env)
    assert world.cortex.submits == before
    assert body["proof"]["code"] == "label_split"
    assert world.cortex.events("insight.replayed")[-1].payload["verdict"] == "refused"


def test_a_replay_is_served_again_once_the_spellings_agree(world: _World) -> None:
    asset_id, _pre, _ = _pin(world)
    _update(world.wh, _SPLITS["upper"])
    assert world.replay(asset_id).json()["envelope"]["badge"] == "ABSTAIN"
    _update(world.wh, "UPDATE Sales.Territory SET name = 'East' WHERE territory_id = 3")
    env = world.replay(asset_id).json()["envelope"]
    assert env["badge"] == "L0_CERTIFIED"
    assert "carry 86.4 pct of order_amount" in env["text"]
    assert_envelope_valid(env)


def _lake_will_not_open(monkeypatch: pytest.MonkeyPatch) -> None:
    def _locked(*_a: Any, **_k: Any) -> Any:
        raise OSError("lake locked")

    monkeypatch.setattr("dms_executor.value_variants.connect_serving", _locked)


def test_a_run_whose_check_cannot_finish_refuses_without_claiming_a_split(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lake_will_not_open(monkeypatch)
    body = world.run().json()
    assert _label_insights(body) == []
    refused = [r for r in body["refused"] if _LABEL in r["candidate"]]
    assert [r["code"] for r in refused] == ["label_unchecked"]
    text = refused[0]["text"]
    assert text == ip.REFUSALS["label_unchecked"]
    assert text.startswith("I could not check whether")
    assert _label_submits(world) == []


def test_a_replay_whose_check_cannot_finish_refuses_without_claiming_a_split(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset_id, _pre, _ = _pin(world)
    _lake_will_not_open(monkeypatch)
    before = list(world.cortex.submits)
    body = world.replay(asset_id).json()
    env = body["envelope"]
    assert env["abstained"] is True and env["badge"] == "ABSTAIN"
    assert env["values"] == [] and env["rows"] == []
    assert env["text"] == ir.TEXTS["label_unchecked"]
    assert "now stores" not in env["text"] and "Revoke" not in env["text"]
    assert_envelope_valid(env)
    assert world.cortex.submits == before
    assert body["proof"]["code"] == "label_unchecked"


# -- the label check reads the file the SQL runs on, never the DMS seed ------------------


def _seed_and_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, named: bool, engine_edits: tuple[str, ...]
) -> _World:
    """Production shape: the Executor names no file of its own. ``DMS_WAREHOUSE_DB`` is
    the DMS seed (clean); Cortex submits on the engine file, named by
    ``CORTEX_WAREHOUSE_DB`` only when ``named``."""
    seed = _seed_sales(tmp_path / "seed.duckdb")
    engine = _seed_sales(tmp_path / "engine.duckdb")
    for sql in engine_edits:
        _update(engine, sql)
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(seed))
    if named:
        monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(engine))
    else:
        monkeypatch.delenv("CORTEX_WAREHOUSE_DB", raising=False)
    w = _build(monkeypatch, seed, approved_store=True, grants=_B_GRANTS)
    w.cortex.warehouse = engine  # every submit runs on the engine file
    w.client.app.state.ask_service._warehouse = None
    return w


def test_a_split_only_in_the_engine_file_is_refused_on_the_run(
    flag_on: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = _seed_and_engine(tmp_path, monkeypatch, named=True, engine_edits=(_SPLITS["upper"],))
    body = w.run().json()
    assert _label_insights(body) == [], [i["envelope"]["text"] for i in body["insights"]]
    refused = [r for r in body["refused"] if _LABEL in r["candidate"]]
    assert [r["code"] for r in refused] == ["label_split"]
    assert refused[0]["text"] == ip.REFUSALS["label_split"]
    assert _label_submits(w) == []


def test_an_engine_file_dms_cannot_name_refuses_unchecked_not_the_seed(
    flag_on: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = _seed_and_engine(tmp_path, monkeypatch, named=False, engine_edits=())
    body = w.run().json()
    assert _label_insights(body) == []
    refused = [r for r in body["refused"] if _LABEL in r["candidate"]]
    assert [r["code"] for r in refused] == ["label_unchecked"]
    assert refused[0]["text"] == ip.REFUSALS["label_unchecked"]
    assert _label_submits(w) == []


def test_a_replay_reads_the_engine_file_for_a_new_spelling(
    flag_on: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = _seed_and_engine(tmp_path, monkeypatch, named=True, engine_edits=())
    asset_id, pre, _ = _pin(w)
    assert pre["envelope"]["text"] == _B_HEADLINE
    _update(w.cortex.warehouse, _SPLITS["upper"])  # the engine file only; the seed is clean
    before = list(w.cortex.submits)
    body = w.replay(asset_id).json()
    env = body["envelope"]
    assert env["badge"] == "ABSTAIN" and env["abstained"] is True
    assert env["text"] == ir.TEXTS["label_split"]
    assert env["rows"] == [] and env["values"] == []
    assert_envelope_valid(env)
    assert w.cortex.submits == before
    assert body["proof"]["code"] == "label_split"

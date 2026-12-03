"""BIG-SCHEMA-ROW-CAP-01 (F-TBD-126 provisional, under #178): a cut result never reads as whole.

With ``DMS_BIG_SCHEMA=1`` the floor bounds model SQL. Before, the bound was
``LIMIT 200``: a 300-group ``GROUP BY`` was served ``L2_VALIDATED`` as "Found 200
row(s)" and the 100 groups it dropped held the maximum. The bound now fetches one
row past the cap. A result with more than 200 rows is never served: the model is
told (``result_truncated``) and may write SQL that fits; if it does not, the floor
stops as it does for any repeated miss.

Every case posts ``POST /v1/chat/ask`` on a one-Space lake, asserts the envelope
with ``assert_envelope_valid`` and asserts the rendered text and the rows (rules
10 and 10a). The model is the scripted Cortex stub. Every oracle comes from the
CSV constants below, never from the lake.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import test_bronze_space_name_01 as bsn
from dms_api.settings import Settings, get_settings
from dms_executor import Executor
from dms_executor import demo_warehouse as dw
from dms_executor.big_schema import ROW_CAP
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from fastapi.testclient import TestClient
from test_onto_derive_01 import _gate_allows, make_minter

Q = "What is revenue by region?"
TOP = 1000  # region r000; revenue falls by one per region


def _regions(n: int) -> list[tuple[str, int]]:
    return [(f"r{i:03d}", TOP - i) for i in range(n)]


def _csv(rows: list[tuple[str, int]]) -> bytes:
    return ("region,revenue\n" + "".join(f"{r},{v}\n" for r, v in rows)).encode()


def _by_region(table: str, tail: str = "") -> str:
    return (
        f"SELECT region, SUM(CAST(revenue AS INTEGER)) AS total FROM {table} "
        f"GROUP BY region ORDER BY total ASC{tail}"
    )


@dataclass
class _ScriptCortex(bsn._DrillCortex):
    """Each generate call returns the next scripted SQL; the last one repeats."""

    script: list[str] = field(default_factory=list)
    seen: list[dict[str, Any]] = field(default_factory=list)

    def compute_insights(self, question: str, **kw: Any) -> dict[str, Any]:
        self.seen.append({"question": question, **kw})
        sql = self.script[min(len(self.seen), len(self.script)) - 1]
        return {"query_sql": sql, "plan_source": "ontology_plan"}


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return make_minter(monkeypatch)


@pytest.fixture(autouse=True)
def _flags(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "DMS_CLOOP_B",
        "DMS_LANE_ONTOLOGY_RANKED",
        "DMS_ONTO_FROM_DATA",
        "DMS_DEF_VALIDATE",
        "DMS_RECONFIRM_RUN_HELD",
        "DMS_AI_FIRST",
        "DMS_VQ_RAG",
        "DMS_SCHEMA_CONTEXT",
        "DMS_PLAIN_PATH",
        "DMS_SELF_CONSISTENCY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    monkeypatch.setenv("DMS_BIG_SCHEMA", "1")
    from dms_executor.reconfirm import _reset_reconfirm

    _reset_reconfirm()


@dataclass
class _Rig:
    client: TestClient
    cortex: _ScriptCortex
    lake: bsn._Lake

    def load(self, n: int) -> tuple[str, str]:
        space = self.lake.space("row_cap")
        [f] = self.lake.upload(space, ("sales.csv", _csv(_regions(n)), "text/csv"))
        return space, str(f["table"])

    def ask(self, space: str, *script: str) -> dict[str, Any]:
        self.cortex.script = list(script)
        self.cortex.seen.clear()
        r = self.client.post("/v1/chat/ask", json={"question": Q, "space_id": space})
        assert r.status_code == 200, r.text
        env = r.json()
        assert_envelope_valid(env)
        return env


@pytest.fixture()
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter) -> _Rig:
    from dms_api.app import create_app

    path = tmp_path / "row_cap.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(path))
    dw._SEEDED.clear()
    ensure_demo_warehouse(path)
    get_settings.cache_clear()
    _gate_allows(monkeypatch)
    cortex = _ScriptCortex(warehouse=path, payload={})
    app = create_app()
    app.state.ask_service = Executor(cortex=cortex, minter=minter, warehouse_path=path)  # type: ignore[arg-type]
    app.state.cortex = cortex
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        dms_ask_mode="live",
        dms_demo_fallback=False,
    )
    app.dependency_overrides[get_settings] = lambda: settings
    client = TestClient(app)
    return _Rig(client, cortex, bsn._Lake(client, cortex, app, path))


def _not_served(env: dict[str, Any]) -> None:
    text = str(env.get("text") or "")
    assert env["abstained"] is True, (env.get("badge"), text)
    assert env["badge"] != "L2_VALIDATED", env["badge"]
    assert env["rows"] == []
    assert env["values"] == []
    assert f"Found {ROW_CAP}" not in text, text
    assert str(TOP) not in text, text


def _told(cortex: _ScriptCortex) -> bool:
    return any("result_truncated" in str(call) for call in cortex.seen[1:])


def test_300_groups_are_not_served_as_200(rig: _Rig) -> None:
    """Red on main: L2_VALIDATED, 200 rows, "Found 200 row(s)", r000 missing."""
    space, table = rig.load(300)
    env = rig.ask(space, _by_region(table))
    _not_served(env)
    assert _told(rig.cortex), "the model was not told the result was cut"
    assert env["ai_floor"]["executes"] >= 1


def test_201_groups_are_not_served(rig: _Rig) -> None:
    space, table = rig.load(ROW_CAP + 1)
    _not_served(rig.ask(space, _by_region(table)))


def test_told_the_model_writes_sql_that_fits_and_that_is_served(rig: _Rig) -> None:
    space, table = rig.load(300)
    fits = (
        f"SELECT region, SUM(CAST(revenue AS INTEGER)) AS total FROM {table} "
        "GROUP BY region ORDER BY total DESC LIMIT 3"
    )
    env = rig.ask(space, _by_region(table), fits)
    text = str(env.get("text") or "")
    assert env["abstained"] is False, (env.get("badge"), text)
    assert env["rows"] == [
        {"region": "r000", "total": TOP},
        {"region": "r001", "total": TOP - 1},
        {"region": "r002", "total": TOP - 2},
    ]
    assert str(TOP) in text, text
    assert _told(rig.cortex)
    assert env["ai_floor"]["calls"] == 2


def test_exactly_200_groups_are_served_whole(rig: _Rig) -> None:
    space, table = rig.load(ROW_CAP)
    env = rig.ask(space, _by_region(table))
    text = str(env.get("text") or "")
    assert env["abstained"] is False, (env.get("badge"), text)
    assert len(env["rows"]) == ROW_CAP
    assert {"region": "r000", "total": TOP} in env["rows"]
    assert f"Found {ROW_CAP} row(s)" in text, text
    assert env["ai_floor"]["calls"] == 1


def test_the_models_own_limit_is_kept_and_not_called_a_cut(rig: _Rig) -> None:
    space, table = rig.load(300)
    env = rig.ask(space, _by_region(table, " LIMIT 150"))
    assert env["abstained"] is False, (env.get("badge"), env.get("text"))
    assert len(env["rows"]) == 150
    assert env["rows"][0] == {"region": "r299", "total": TOP - 299}
    assert env["ai_floor"]["calls"] == 1
    assert not _told(rig.cortex)


def test_flag_off_serves_every_group(rig: _Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_BIG_SCHEMA")
    space, table = rig.load(300)
    env = rig.ask(space, _by_region(table))
    assert env["abstained"] is False, (env.get("badge"), env.get("text"))
    assert len(env["rows"]) == 300
    assert {"region": "r000", "total": TOP} in env["rows"]
    assert "result_truncated" not in str(rig.cortex.seen)


def test_the_vote_never_serves_a_cut_result(rig: _Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """DMS_SELF_CONSISTENCY: three agreeing runs of a cut result are still not a reading."""
    monkeypatch.setenv("DMS_SELF_CONSISTENCY", "1")
    space, table = rig.load(300)
    _not_served(rig.ask(space, _by_region(table)))

"""#950 / #940 on the no-LIMIT design (#1005): a figure is served only from the whole result.

#950 (plain path) and #940 (``DMS_BIG_SCHEMA`` door) found results cut at 200 rows
served as whole. #1005 replaced the cut: the SQL runs unchanged, every row is
stored as Parquet (``result_store``), and the model sees a labelled preview plus
the exact ``row_count``. This file pins the defect class on that design:

* a figure is never served unless it is in the complete result, and
* nothing in the envelope or the text presents a preview as the whole result.

The 300-group repro is the issues' own: ``sales(region, amount)``, regions
r000..r299, amount = 1000 + i. The true top is r299 at 1299; r199 at 1199 is the
top of the first 200. Whether "1199 is the top" is false is a judgement DMS does
not make (DR-0012: no rule reads the claim). What the check can know is whether a
figure is in the stored rows, so that is what is asserted: a figure in none of
the rows is refused; a figure in the rows is allowed, and served beside every row.

Every answer-path case posts ``POST /v1/chat/ask`` and asserts the envelope with
``assert_envelope_valid`` plus the rendered text and rows (rules 10, 10a). The
model is scripted; no provider is called.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
import test_bronze_space_name_01 as bsn
from dms_api.settings import Settings, get_settings
from dms_core import ov_chat
from dms_executor import Executor, plain_path
from dms_executor import demo_warehouse as dw
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from dms_executor.result_store import get, page, reset
from fastapi.testclient import TestClient
from test_onto_derive_01 import _gate_allows, make_minter
from test_ov_wait_01 import _SPACE, _ask_client, _Cortex
from test_plain_path_01 import Script, _answer, _quantities, _use

GROUPS = 300
CUT = 200  # the old cap the issues measured; the true top lies past it
TRUE_TOP = ("r299", 1299)
HEAD_TOP = ("r199", 1199)  # the top of the first 200 rows only
ABSENT = 1377  # in none of the 300 rows
GROUP_SQL = "select region, sum(amount) as total from sales group by region order by region"
QUESTION = "What are the total sales for each region?"


def _sales(n: int) -> list[tuple[str, int]]:
    return [(f"r{i:03d}", 1000 + i) for i in range(n)]


@pytest.fixture()
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "results"
    monkeypatch.setenv("DMS_RESULT_STORE", str(root))
    reset(root)
    yield root
    reset()


# ---------------------------------------------------------------- plain path (#950)


def _plain_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dialect: str, n: int) -> Any:
    """The plain-path chat/ask client (test_ov_wait_01) with a granted ``sales`` table.

    DuckDB: the table lands in the serving lake. SQLite: the executor reads a
    SQLite file with dialect ``sqlite``, the plain path's other dialect.
    """
    from dms_executor import demo_grants

    monkeypatch.setattr(ov_chat, "_sleep", lambda _s: None)

    def _no_network(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("no provider call in this test")

    monkeypatch.setattr(httpx, "post", _no_network)
    label, tables = demo_grants.DEMO_SPACE_GRANTS[_SPACE]
    monkeypatch.setitem(demo_grants.DEMO_SPACE_GRANTS, _SPACE, (label, (*tables, "sales")))
    client = _ask_client(tmp_path, monkeypatch, _Cortex())
    rows = _sales(n)
    if dialect == "duckdb":
        con = duckdb.connect(str(tmp_path / "ov_wait.duckdb"))
        try:
            con.execute("create table sales (region varchar, amount integer)")
            con.executemany("insert into sales values (?, ?)", rows)
        finally:
            con.close()
    else:
        db = tmp_path / "sales.sqlite"
        lite = sqlite3.connect(db)
        lite.execute("create table sales (region text, amount integer)")
        lite.executemany("insert into sales values (?, ?)", rows)
        lite.commit()
        lite.close()
        service = client.app.state.ask_service
        service._warehouse = db
        service.dialect = "sqlite"
    return client


def _plain_model(text: str, figure: float) -> Script:
    """run_sql the grouped query, then state ``figure`` and list it in the check."""

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([figure])
        if tools == ["return_answer"]:
            return _answer(text, (figure,))
        return _use("run_sql", {"sql": GROUP_SQL}, "sql_groups")

    script = Script([_step])
    return script


def _plain_ask(client: Any, monkeypatch: pytest.MonkeyPatch, script: Script) -> dict[str, Any]:
    monkeypatch.setenv(plain_path.FLAG, "1")
    monkeypatch.setattr(plain_path, "ov_chat", script)
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={"question": QUESTION, "space_id": _SPACE, "session_id": "ses_950"},
        )
    finally:
        get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, dict)
    assert_envelope_valid(body)
    return body


def _assert_whole(body: dict[str, Any], n: int) -> None:
    """The envelope carries every row and the true count; nothing says a cut."""
    rows = body["rows"]
    assert len(rows) == n
    assert rows[0] == {"region": "r000", "total": 1000}
    assert rows[-1] == {"region": f"r{n - 1:03d}", "total": 1000 + n - 1}
    result = body["result"]
    assert result["row_count"] == n
    stored = get(result["id"])
    assert stored.row_count == n
    assert stored.sha256 == result["sha256"]
    tail = page(result["id"], offset=n - 1, limit=5)["rows"]
    assert tail == [{"region": f"r{n - 1:03d}", "total": 1000 + n - 1}]
    text = body["text"].lower()
    for cut in ("truncat", "capped", f"first {CUT}"):
        assert cut not in text, body["text"]
    if n != CUT:
        assert f"{CUT} row" not in text, body["text"]


def _compose_call(script: Script) -> dict[str, Any]:
    return next(c for c in script.calls if c["tools"] == ["return_answer"])


def _tool_payload(script: Script) -> dict[str, Any]:
    tool_msg = next(m for m in _compose_call(script)["messages"] if m.get("role") == "tool")
    payload = json.loads(tool_msg["content"])
    assert isinstance(payload, dict)
    return payload


@pytest.mark.parametrize("dialect", ["duckdb", "sqlite"])
def test_plain_true_maximum_of_300_is_served_with_300_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: Path, dialect: str
) -> None:
    """#950 repro, true figure: served, and the envelope reports all 300 rows."""
    region, top = TRUE_TOP
    client = _plain_client(tmp_path, monkeypatch, dialect, GROUPS)
    body = _plain_ask(
        client, monkeypatch, _plain_model(f"The top region is {region} with {{f1}}.", top)
    )
    assert body["abstained"] is False, body["text"]
    assert body["badge"] == "AI_SQL_RAN", body["text"]
    assert f"The top region is {region} with" in body["text"], body["text"]
    assert str(top) in body["text"].replace(",", ""), body["text"]
    _assert_whole(body, GROUPS)
    assert {"region": region, "total": top} in body["rows"]
    assert body["sql_used"].strip() == GROUP_SQL


@pytest.mark.parametrize("dialect", ["duckdb", "sqlite"])
def test_plain_model_is_told_the_exact_count_of_300(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: Path, dialect: str
) -> None:
    """The run_sql tool result names 300 rows, the stored result id, and no cut."""
    region, top = TRUE_TOP
    client = _plain_client(tmp_path, monkeypatch, dialect, GROUPS)
    script = _plain_model(f"The top region is {region} with {{f1}}.", top)
    body = _plain_ask(client, monkeypatch, script)
    payload = _tool_payload(script)
    assert payload["row_count"] == GROUPS
    assert payload["truncated"] is False
    assert payload["preview_rows"] == len(payload["rows"]) == GROUPS
    assert payload["result_id"] == body["result"]["id"]
    assert {"region": region, "total": top} in payload["rows"]


@pytest.mark.parametrize("dialect", ["duckdb", "sqlite"])
def test_plain_figure_in_none_of_300_rows_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: Path, dialect: str
) -> None:
    """A figure in none of the 300 stored rows is never served as fact."""
    client = _plain_client(tmp_path, monkeypatch, dialect, GROUPS)
    body = _plain_ask(
        client, monkeypatch, _plain_model("The top region is r299 with {f1}.", ABSENT)
    )
    assert str(ABSENT) not in body["text"].replace(",", ""), body["text"]
    assert "The top region is r299 with" not in body["text"], body["text"]
    # The executed rows may still be shown: all 300 of them, never a cut.
    if body["rows"]:
        _assert_whole(body, GROUPS)


@pytest.mark.parametrize("dialect", ["duckdb", "sqlite"])
def test_plain_head_figure_is_allowed_and_served_beside_all_300_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: Path, dialect: str
) -> None:
    """#950's wrong answer: "The top region is r199 with 1199."

    1199 is a cell of the whole result (r199's total), so the figure check, which
    can only know whether a figure is in the rows, allows it. Whether "top" is
    true is a judgement DMS does not make (DR-0012). What #950 found is closed:
    the envelope no longer carries the first 200 rows as the whole. It carries all
    300 and reports 300, r299 at 1299 is in it, and the model was shown 300 rows.
    """
    region, figure = HEAD_TOP
    client = _plain_client(tmp_path, monkeypatch, dialect, GROUPS)
    script = _plain_model(f"The top region is {region} with {{f1}}.", figure)
    body = _plain_ask(client, monkeypatch, script)
    assert body["abstained"] is False, body["text"]
    assert str(figure) in body["text"].replace(",", ""), body["text"]
    _assert_whole(body, GROUPS)
    assert {"region": "r299", "total": 1299} in body["rows"]
    payload = _tool_payload(script)
    assert payload["row_count"] == GROUPS
    assert {"region": "r299", "total": 1299} in payload["rows"]


@pytest.mark.parametrize("dialect", ["duckdb", "sqlite"])
def test_plain_check_reads_rows_the_model_preview_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: Path, dialect: str
) -> None:
    """600 rows: the compose preview is 400 head + 100 tail, labelled as a preview.

    r450 at 1450 was not in the model's preview. The check reads every executed
    row, so the figure is backed and served, and the envelope carries all 600.
    A figure in none of the 600 is refused (``test_plain_figure_in_none_...``).
    """
    n = 600
    hidden, value = "r450", 1450
    client = _plain_client(tmp_path, monkeypatch, dialect, n)
    script = _plain_model(f"Region {hidden} totals {{f1}}.", value)
    body = _plain_ask(client, monkeypatch, script)
    payload = _tool_payload(script)
    assert payload["row_count"] == n
    assert payload["truncated"] is False
    preview = plain_path.COMPOSE_ROW_PREVIEW
    assert payload["preview_rows"] == len(payload["rows"]) == preview < n
    assert {"region": hidden, "total": value} not in payload["rows"]
    compose = json.dumps(_compose_call(script))
    assert f"<row_count>{n}</row_count>" in compose
    assert f"preview of {preview} of the {n} stored rows" in compose
    assert body["abstained"] is False, body["text"]
    assert body["badge"] == "AI_SQL_RAN", body["text"]
    assert str(value) in body["text"].replace(",", ""), body["text"]
    _assert_whole(body, n)
    assert {"region": hidden, "total": value} in body["rows"]


@pytest.mark.parametrize("dialect", ["duckdb", "sqlite"])
def test_plain_exactly_200_rows_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: Path, dialect: str
) -> None:
    region, figure = HEAD_TOP
    client = _plain_client(tmp_path, monkeypatch, dialect, CUT)
    script = _plain_model(f"The top region is {region} with {{f1}}.", figure)
    body = _plain_ask(client, monkeypatch, script)
    assert body["abstained"] is False, body["text"]
    assert body["badge"] == "AI_SQL_RAN", body["text"]
    assert str(figure) in body["text"].replace(",", ""), body["text"]
    _assert_whole(body, CUT)
    assert _tool_payload(script)["row_count"] == CUT


# ------------------------------------------------- DMS_BIG_SCHEMA floor door (#940)


def _csv(rows: list[tuple[str, int]]) -> bytes:
    return ("region,amount\n" + "".join(f"{r},{v}\n" for r, v in rows)).encode()


def _group_sql(table: str, tail: str = " ORDER BY region") -> str:
    return (
        f"SELECT region, SUM(CAST(amount AS INTEGER)) AS total FROM {table} GROUP BY region{tail}"
    )


@dataclass
class _ScriptCortex(bsn._DrillCortex):
    """Each generate call returns the next scripted SQL; the last one repeats."""

    script: list[str] = field(default_factory=list)
    seen: list[dict[str, Any]] = field(default_factory=list)
    #: The model's own ``ambiguous`` flag; True opens the self-consistency vote.
    ambiguous: bool = False

    def compute_insights(self, question: str, **kw: Any) -> dict[str, Any]:
        self.seen.append({"question": question, **kw})
        sql = self.script[min(len(self.seen), len(self.script)) - 1]
        out: dict[str, Any] = {"query_sql": sql, "plan_source": "ontology_plan"}
        if self.ambiguous:
            out["ambiguous"] = True
        return out


@dataclass
class _Rig:
    client: TestClient
    cortex: _ScriptCortex
    lake: bsn._Lake

    def load(self, n: int) -> tuple[str, str]:
        space = self.lake.space("complete_rows")
        [f] = self.lake.upload(space, ("sales.csv", _csv(_sales(n)), "text/csv"))
        return space, str(f["table"])

    def ask(self, space: str, *script: str) -> dict[str, Any]:
        self.cortex.script = list(script)
        self.cortex.seen.clear()
        r = self.client.post("/v1/chat/ask", json={"question": QUESTION, "space_id": space})
        assert r.status_code == 200, r.text
        env = r.json()
        assert_envelope_valid(env)
        return env


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return make_minter(monkeypatch)


@pytest.fixture()
def rig(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: Path, minter: ManifestMinter
) -> Iterator[_Rig]:
    """One single-CSV Space through POST /v1/chat/ask on the AI floor (#940's rig)."""
    from dms_api.app import create_app
    from dms_executor.reconfirm import _reset_reconfirm

    for name in (
        "DMS_CLOOP_B",
        "DMS_LANE_ONTOLOGY_RANKED",
        "DMS_ONTO_FROM_DATA",
        "DMS_DEF_VALIDATE",
        "DMS_RECONFIRM_RUN_HELD",
        "DMS_AI_FIRST",
        "DMS_VQ_RAG",
        "DMS_SCHEMA_CONTEXT",
        "DMS_SELF_CONSISTENCY",
    ):
        monkeypatch.delenv(name, raising=False)
    # The floor door answers these asks, not the plain path.
    monkeypatch.setenv("DMS_PLAIN_PATH", "0")
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    monkeypatch.setenv("DMS_BIG_SCHEMA", "1")
    _reset_reconfirm()
    path = tmp_path / "complete_rows.duckdb"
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
    yield _Rig(client, cortex, bsn._Lake(client, cortex, app, path))
    get_settings.cache_clear()


def _floor_whole(env: dict[str, Any], n: int) -> None:
    """Served whole: every row, the true count in the text, every figure a cell."""
    text = str(env.get("text") or "")
    assert env["abstained"] is False, (env.get("badge"), text)
    rows = env["rows"]
    assert len(rows) == n
    top = n - 1
    assert rows[-1] == {"region": f"r{top:03d}", "total": 1000 + top}
    assert text.startswith(f"Found {n} row(s)."), text[:200]
    if n > CUT:
        assert f"Found {CUT} row(s)" not in text, text[:200]
    # A display listing names what it shows out of the whole.
    shown = text.count("\n  - ")
    if shown < n:
        assert f"Showing {shown} of {n}." in text, text[:200]
    cells = {float(row["total"]) for row in rows}
    for item in env.get("values") or []:
        assert float(item["value"]) in cells, item
    meta = env.get("big_schema")
    if meta is not None:
        assert meta.get("row_count") == n, meta
        assert meta.get("returned") == n, meta


def test_big_schema_300_groups_serves_300_with_the_true_maximum(rig: _Rig) -> None:
    """#940 repro. At 0672e3b: L2_VALIDATED, "Found 200 row(s)", r299 missing."""
    space, table = rig.load(GROUPS)
    env = rig.ask(space, _group_sql(table))
    _floor_whole(env, GROUPS)
    assert {"region": "r299", "total": 1299} in env["rows"]
    assert env["big_schema"]["row_count"] == GROUPS
    assert "LIMIT" not in str(env.get("sql_used") or "").upper()


def test_big_schema_exactly_200_groups_unchanged(rig: _Rig) -> None:
    space, table = rig.load(CUT)
    _floor_whole(rig.ask(space, _group_sql(table)), CUT)


def test_big_schema_models_own_limit_is_kept_and_not_called_a_cut(rig: _Rig) -> None:
    space, table = rig.load(GROUPS)
    env = rig.ask(space, _group_sql(table, " ORDER BY total DESC LIMIT 1"))
    assert env["abstained"] is False, env.get("text")
    assert env["rows"] == [{"region": "r299", "total": 1299}]
    text = str(env["text"])
    assert text.startswith("Found 1 row(s)."), text
    assert "1299" in text.replace(",", ""), text
    assert "Showing" not in text, text


def test_big_schema_flag_off_serves_every_group(rig: _Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_BIG_SCHEMA")
    space, table = rig.load(GROUPS)
    _floor_whole(rig.ask(space, _group_sql(table)), GROUPS)


def test_self_consistency_three_agreeing_runs_serve_the_whole_300(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DMS_SELF_CONSISTENCY=1: three agreeing runs over 300 rows serve all 300.

    The model flags the reading ambiguous, so the floor runs the vote: three
    diverse prompts, three runs of the same 300-group SQL, equal rows. What is
    served is the whole result, never a preview of it.
    """
    monkeypatch.setenv("DMS_SELF_CONSISTENCY", "1")
    rig.cortex.ambiguous = True
    space, table = rig.load(GROUPS)
    env = rig.ask(space, _group_sql(table))
    stamp = env.get("self_consistency") or {}
    assert stamp.get("agreed") is True, stamp
    assert stamp.get("n") == 3, stamp
    assert stamp.get("ran") == 3, stamp
    # The writer's own call, then the vote's three.
    assert len(rig.cortex.seen) == 4, len(rig.cortex.seen)
    _floor_whole(env, GROUPS)
    assert {"region": "r299", "total": 1299} in env["rows"]

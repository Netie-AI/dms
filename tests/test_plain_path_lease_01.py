"""Plain-path DuckDB serving leases must return after every ask.

_build_map and _execute used to call db.close() only when dialect == sqlite.
On DuckDB that leaked one serving lease per schema build and per run_sql.
After 32 leaks the next ask hit ServingLeaseCap and came back
schema_unavailable while the process was idle.

check_sql_against_space used connect_file (write) while the ask already held
a serving read, so every join waited out IngestWaitTimeout and abstained
unverified_join:check_unavailable.

No eval-pack text. The gender-label case uses a tiny invented warehouse.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.demo_warehouse import SERVING_DIALECT, connect_serving
from dms_executor.envelope import assert_envelope_valid
from dms_executor.lake_registry import (
    SERVING_LEASE_CAP_REASON,
    ServingLeaseCap,
    lease_refs,
    serving_read_holds,
)
from dms_executor.plain_path import (
    FLAG,
    _build_map,
    _execute,
    reset_cache,
    run_plain,
)
from dms_executor.space_ontology import Ontology, check_sql_against_space
from test_plain_path_01 import Script, _answer, _quantities, _use

N_ASKS = 100


def _duck(path: Path) -> None:
    con = duckdb.connect(str(path))
    con.execute("create table people (qty integer)")
    con.execute("insert into people values (2), (5)")
    con.execute("create table notes (qty integer)")
    con.execute("insert into notes values (1)")
    con.close()


def _hero(path: Path) -> None:
    """Lookup table plus a fact table. Counts are small and invented here."""
    con = duckdb.connect(str(path))
    con.execute("create table gender (id integer primary key, gender varchar)")
    con.execute("insert into gender values (1, 'Male'), (2, 'Female')")
    con.execute(
        "create table hero ("
        "id integer primary key, "
        "gender_id integer, "
        "foreign key (gender_id) references gender(id))"
    )
    con.execute("insert into hero select i, 1 from range(1, 8) t(i)")
    con.execute("insert into hero select i, 2 from range(8, 11) t(i)")
    con.close()


def _open(path: Path) -> tuple[int, int]:
    return lease_refs(path), serving_read_holds(path)


def _assert_idle(path: Path) -> None:
    refs, holds = _open(path)
    assert refs == 0, refs
    assert holds == 0, holds


def _ok_chat() -> Script:
    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([2, 5])
        if not any(call["tools"] == ["return_answer"] for call in script.calls):
            return _use("run_sql", {"sql": "select qty from people"}, "1")
        return _answer("qty 2 and 5", (2, 5))

    script = Script([_step])
    return script


def _sql_chat(sql: str, figures: tuple[float, ...], text: str) -> Script:
    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities(list(figures))
        if not any(call["tools"] == ["return_answer"] for call in script.calls):
            return _use("run_sql", {"sql": sql}, "1")
        return _answer(text, figures)

    script = Script([_step])
    return script


def _cap_in(result: dict[str, Any]) -> bool:
    env = result.get("envelope") if isinstance(result.get("envelope"), dict) else {}
    blob = " ".join(
        [
            str(result.get("text") or ""),
            str(env.get("reason_code") or ""),
            str(env.get("assumptions") or ""),
            str(env.get("text") or ""),
        ]
    )
    return (
        SERVING_LEASE_CAP_REASON in blob
        or "ServingLeaseCap" in blob
        or "schema_unavailable" in blob
    )


@pytest.fixture(autouse=True)
def _on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("DMS_LAKE_SERVING_LEASE_WAIT_S", "0.05")
    reset_cache()


def test_build_map_and_execute_release_duckdb_on_ok_and_raise(tmp_path: Path) -> None:
    path = tmp_path / "lake.duckdb"
    _duck(path)
    mapped = _build_map(path, {"people"}, dialect=SERVING_DIALECT, space_id=None, ontology_items=[])
    _assert_idle(path)
    assert mapped["dialect"] == SERVING_DIALECT
    rows, err = _execute(path, SERVING_DIALECT, "select qty from people")
    assert err is None and rows is not None
    _assert_idle(path)
    rows, err = _execute(path, SERVING_DIALECT, "select nope from people")
    assert rows is None and err
    _assert_idle(path)

    def _boom(*_a: Any, **_k: Any) -> list[str]:
        raise RuntimeError("sample failed")

    from dms_executor.ai_floor_direct import Db

    orig = Db.samples
    Db.samples = _boom  # type: ignore[method-assign]
    try:
        with pytest.raises(RuntimeError, match="sample failed"):
            _build_map(path, {"people"}, dialect=SERVING_DIALECT, space_id=None, ontology_items=[])
    finally:
        Db.samples = orig  # type: ignore[method-assign]
    _assert_idle(path)


def test_join_check_runs_while_a_serving_lease_is_held(tmp_path: Path) -> None:
    """Write connect_file here used to wait out ingest_wait and return check_unavailable."""
    path = tmp_path / "lake.duckdb"
    _duck(path)
    sql = "select people.qty from people join notes on people.qty = notes.qty"
    held = connect_serving(path)
    try:
        started = time.monotonic()
        why = check_sql_against_space(sql, Ontology(), path, ["people", "notes"])
        elapsed = time.monotonic() - started
    finally:
        held.close()
    assert elapsed < 2.0, elapsed
    assert why is None or not str(why).endswith("check_unavailable"), why
    _assert_idle(path)


def test_one_hundred_sequential_plain_asks_return_leases(tmp_path: Path) -> None:
    path = tmp_path / "lake.duckdb"
    _duck(path)
    capped = 0
    for i in range(N_ASKS):
        if i % 10 == 0:
            reset_cache()
        if i % 5 == 0:

            def _raise(*_a: Any, **_k: Any) -> dict[str, Any]:
                raise RuntimeError("model failed")

            result = run_plain(
                f"raise {i}",
                warehouse=path,
                grantable={"people"},
                dialect=SERVING_DIALECT,
                chat=_raise,
            )
        elif i % 2 == 0:
            result = run_plain(
                f"miss {i}",
                warehouse=path,
                grantable={"people"},
                dialect=SERVING_DIALECT,
                chat=Script([_use("run_sql", {"sql": "select nope from people"}, "1")]),
            )
        else:
            result = run_plain(
                f"qty {i}",
                warehouse=path,
                grantable={"people"},
                dialect=SERVING_DIALECT,
                chat=_ok_chat(),
            )
            assert result["abstained"] is False
            assert {row["qty"] for row in result["rows"]} == {2, 5}
            assert_envelope_valid(result["envelope"])
        _assert_idle(path)
        if _cap_in(result):
            capped += 1
    assert capped == 0
    _assert_idle(path)


def test_gender_label_join_is_deterministic(tmp_path: Path) -> None:
    """519 vs 203 on a live BIRD superhero ask is the SQL the model wrote.

    Male is gender_id 1, Female is 2. A COUNT that filters gender_id = 1
    is the other label's count. A JOIN on gender = 'Female' is the asked
    count. The harness does not rewrite either statement. No word rule.
    """
    path = tmp_path / "hero.duckdb"
    _hero(path)
    joined = (
        "select count(*) as n from hero h join gender g "
        "on h.gender_id = g.id where g.gender = 'Female'"
    )
    other_id = "select count(*) as n from hero where gender_id = 1"
    cartesian = "select count(*) as n from hero, gender where gender.gender = 'Female'"
    rows, err = _execute(path, SERVING_DIALECT, joined)
    assert err is None and rows is not None
    assert rows["rows"] == [{"n": 3}]
    rows, err = _execute(path, SERVING_DIALECT, other_id)
    assert err is None and rows is not None
    assert rows["rows"] == [{"n": 7}]
    rows, err = _execute(path, SERVING_DIALECT, cartesian)
    assert err is None and rows is not None
    assert rows["rows"] == [{"n": 10}]
    _assert_idle(path)

    served = run_plain(
        "how many female",
        warehouse=path,
        grantable={"hero", "gender"},
        dialect=SERVING_DIALECT,
        chat=_sql_chat(joined, (3,), "count 3"),
    )
    assert served["abstained"] is False
    assert served["rows"] == [{"n": 3}]
    assert_envelope_valid(served["envelope"])
    _assert_idle(path)

    other = run_plain(
        "how many female",
        warehouse=path,
        grantable={"hero", "gender"},
        dialect=SERVING_DIALECT,
        chat=_sql_chat(other_id, (7,), "count 7"),
    )
    # The figure is in the rows, so the harness serves it. Wrong SQL is not
    # rewritten. The live 519 was this shape: the other gender_id, not a race.
    assert other["abstained"] is False
    assert other["rows"] == [{"n": 7}]
    assert_envelope_valid(other["envelope"])
    _assert_idle(path)


def test_serving_lease_cap_is_not_raised_after_idle_asks(tmp_path: Path) -> None:
    path = tmp_path / "lake.duckdb"
    _duck(path)
    for _ in range(40):
        reset_cache()
        _build_map(path, {"people"}, dialect=SERVING_DIALECT, space_id=None, ontology_items=[])
        _execute(path, SERVING_DIALECT, "select qty from people")
        _assert_idle(path)
    try:
        _build_map(path, {"people"}, dialect=SERVING_DIALECT, space_id=None, ontology_items=[])
    except ServingLeaseCap:
        pytest.fail("ServingLeaseCap after idle sequential builds")
    _assert_idle(path)

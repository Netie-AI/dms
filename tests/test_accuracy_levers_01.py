"""Accuracy levers on the AI floor. Each flag is off unless it is the digit 1.

Self-consistency samples three SQLs only after a sanity miss or an ambiguous
flag, and serves a majority. Value link profiles a database and injects
``<values>``. Learned memory stores a Yes only for the asker's own question
and intent, then re-executes that SQL.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.ai_floor import run_floor
from dms_executor.demo_warehouse import SERVING_DIALECT, ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.learned_memory import (
    MemoryDisabled,
    MemoryRefused,
    apply_fix,
    confirm,
    examples_context,
    intent_for,
    note_served,
    saved_sql,
)
from dms_executor.learned_memory import (
    enabled as memory_on,
)
from dms_executor.learned_memory import (
    reset as reset_memory,
)
from dms_executor.self_consistency import (
    _HEADS,
    candidate_catalog,
    candidate_prompt,
)
from dms_executor.self_consistency import (
    enabled as vote_on,
)
from dms_executor.sql_vote import prompts_differ_in_substance
from dms_executor.value_link import (
    cache_misses,
    values_context,
)
from dms_executor.value_link import (
    enabled as link_on,
)
from dms_executor.value_link import (
    reset as reset_link,
)

GOOD = "SELECT COUNT(*) AS n FROM inventory"
OTHER = "SELECT COUNT(*) AS n FROM suppliers"
THIRD = "SELECT COUNT(*) AS n FROM shipments"
BAD = "SELECT nope FROM inventory"
LITERAL = "SELECT 3 AS n"
ASKER = "ada"
SPACE = "spc_levers"
QUESTION = "How many SKUs do we have in inventory?"


class _Rows:
    def __init__(self, rows: list[dict[str, Any]], run_id: str = "run_lever") -> None:
        self.ok = True
        self.run_id = run_id
        self.output = {"rows": rows}


class _Ledger:
    entry_id = "led_lever"
    hash = "hash_lever_not_the_entry"


def _vote_index(catalog: dict[str, Any]) -> int | None:
    """Which self-consistency prompt this is. None is the floor's own call."""
    prompt = str(catalog.get("sql_vote_prompt") or "")
    for index, head in enumerate(_HEADS):
        if prompt.startswith(head):
            return index
    return None


def _body(sql: str, *, ambiguous: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {
        "query_sql": sql,
        "served_model": "ov-routed",
        "served_provider": "openvault",
    }
    if ambiguous:
        body["ambiguous"] = True
    return body


def _floor(
    tmp_path: Path,
    compute: Any,
    submit: Any | None = None,
    *,
    question: str = QUESTION,
    asker: str = ASKER,
) -> dict[str, Any]:
    warehouse = tmp_path / "lever.duckdb"
    ensure_demo_warehouse(warehouse)

    def _submit(sql: str) -> _Rows:
        if submit is not None:
            return submit(sql)
        return _Rows([{"n": 4}])

    return run_floor(
        question,
        compute=compute,
        submit=_submit,
        ledger_append=lambda _payload: _Ledger(),
        warehouse=warehouse,
        grantable={"inventory", "suppliers", "shipments"},
        dialect=SERVING_DIALECT,
        space_id=SPACE,
        session_id="ses_lever",
        asker=asker,
    )


def test_flags_accept_only_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, fn in (
        ("DMS_SELF_CONSISTENCY", vote_on),
        ("DMS_VALUE_LINK", link_on),
        ("DMS_LEARNED_MEMORY", memory_on),
    ):
        monkeypatch.delenv(name, raising=False)
        assert fn() is False
        for token in ("", "0", "true", "yes", "on", "2"):
            monkeypatch.setenv(name, token)
            assert fn() is False
        monkeypatch.setenv(name, "1")
        assert fn() is True


def test_prompts_differ_and_share_the_question() -> None:
    prompts = [candidate_prompt("same question", "schema", index) for index in range(3)]
    assert len(set(prompts)) == 3
    for left, right in ((0, 1), (0, 2), (1, 2)):
        assert prompts_differ_in_substance(prompts[left], prompts[right])


def test_sane_answer_stays_one_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    monkeypatch.setenv("DMS_SELF_CONSISTENCY", "1")
    seen: list[dict[str, Any]] = []

    def compute(catalog: dict[str, Any]) -> dict[str, Any]:
        seen.append(catalog)
        return _body(GOOD)

    env = _floor(tmp_path, compute)
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["sql_used"] == GOOD
    assert len(seen) == 1
    assert _vote_index(seen[0]) is None
    assert "self_consistency" not in env


def test_sanity_miss_keeps_the_majority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_SELF_CONSISTENCY", "1")
    seen: list[int | None] = []

    def compute(catalog: dict[str, Any]) -> dict[str, Any]:
        index = _vote_index(catalog)
        seen.append(index)
        if index is None:
            return _body(BAD)
        if index == 2:
            return _body(OTHER)
        return _body(GOOD)

    def submit(sql: str) -> _Rows:
        return _Rows([{"n": 4 if "inventory" in sql else 1}])

    env = _floor(tmp_path, compute, submit)
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["sql_used"] == GOOD
    assert env["rows"] == [{"n": 4}]
    assert "4" in env["text"]
    assert env["self_consistency"] == {"n": 3, "ran": 3, "agreed": True}
    assert "temperatures" not in env["self_consistency"]
    assert seen == [None, 0, 1, 2]


def test_disagreement_abstains_instead_of_serving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three results that ran and disagree state no figure. No dead clarify card."""
    monkeypatch.setenv("DMS_SELF_CONSISTENCY", "1")

    def compute(catalog: dict[str, Any]) -> dict[str, Any]:
        index = _vote_index(catalog)
        if index is None:
            return _body(BAD)
        return _body((GOOD, OTHER, THIRD)[index])

    def submit(sql: str) -> _Rows:
        if "inventory" in sql:
            return _Rows([{"n": 4}])
        if "suppliers" in sql:
            return _Rows([{"n": 2}])
        return _Rows([{"n": 9}])

    env = _floor(tmp_path, compute, submit)
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert env["rows"] == []
    assert env["sql_used"] is None
    assert env["values"] == []
    assert "clarify" not in env
    assert "reading 1" not in env["text"]
    assert env["self_consistency"] == {"n": 3, "ran": 3, "agreed": False}


def test_vote_that_ran_nothing_keeps_the_floor_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No candidate executed: the floor's own repair step still runs."""
    monkeypatch.setenv("DMS_SELF_CONSISTENCY", "1")
    seen: list[int | None] = []

    def compute(catalog: dict[str, Any]) -> dict[str, Any]:
        index = _vote_index(catalog)
        seen.append(index)
        if index is not None or len(seen) == 1:
            return _body(BAD)
        return _body(GOOD)

    env = _floor(tmp_path, compute)
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["sql_used"] == GOOD
    assert env["rows"] == [{"n": 4}]
    assert env["ai_floor"]["stage"] == "repair"
    assert seen == [None, 0, 1, 2, None]


def test_ambiguous_flag_votes_even_when_the_first_sql_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_SELF_CONSISTENCY", "1")

    def compute(catalog: dict[str, Any]) -> dict[str, Any]:
        index = _vote_index(catalog)
        if index is None:
            return _body(OTHER, ambiguous=True)
        if index == 2:
            return _body(OTHER)
        return _body(GOOD)

    def submit(sql: str) -> _Rows:
        return _Rows([{"n": 1 if "suppliers" in sql else 4}])

    env = _floor(tmp_path, compute, submit)
    assert_envelope_valid(env)
    assert env["sql_used"] == GOOD
    assert env["rows"] == [{"n": 4}]


def test_literal_majority_does_not_serve_a_figure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_SELF_CONSISTENCY", "1")

    def compute(catalog: dict[str, Any]) -> dict[str, Any]:
        if _vote_index(catalog) is None:
            return _body(BAD)
        return _body(LITERAL)

    env = _floor(tmp_path, compute, lambda _sql: _Rows([{"n": 3}]))
    assert_envelope_valid(env)
    assert env["abstained"] is True
    assert env["rows"] == []
    assert env["sql_used"] is None


def test_flag_off_still_repairs_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_SELF_CONSISTENCY", raising=False)
    seen: list[str] = []

    monkeypatch.delenv("DMS_VALUE_LINK", raising=False)
    monkeypatch.delenv("DMS_LEARNED_MEMORY", raising=False)
    prompts: list[str] = []

    def compute(catalog: dict[str, Any]) -> dict[str, Any]:
        seen.append(str(catalog.get("sql_vote_kind")))
        prompts.append(str(catalog.get("sql_vote_prompt")))
        if len(seen) == 1:
            return _body(BAD)
        return _body(GOOD)

    env = _floor(tmp_path, compute)
    assert_envelope_valid(env)
    assert env["sql_used"] == GOOD
    assert env["rows"] == [{"n": 4}]
    assert env["ai_floor"]["stage"] == "repair"
    assert len(seen) == 2
    assert "self_consistency" not in env
    assert "learned_memory" not in env
    assert all("<values>" not in prompt for prompt in prompts)
    assert all(_vote_index({"sql_vote_prompt": prompt}) is None for prompt in prompts)


def test_value_link_injects_real_values_and_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_link()
    db = tmp_path / "values.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE places (region VARCHAR, customer_name VARCHAR)")
    con.execute("INSERT INTO places VALUES ('Florida', 'Ada'), ('Georgia', 'Ben')")
    con.execute("CREATE TABLE amounts (amount INTEGER)")
    con.execute("INSERT INTO amounts VALUES (3), (9)")
    con.close()
    monkeypatch.delenv("DMS_VALUE_LINK", raising=False)
    empty = values_context(
        "Flordia amount",
        warehouse=db,
        grantable={"places", "amounts"},
        dialect="duckdb",
    )
    assert empty == ""
    monkeypatch.setenv("DMS_VALUE_LINK", "1")
    block = values_context(
        "Flordia amount",
        warehouse=db,
        grantable={"places", "amounts"},
        dialect="duckdb",
    )
    assert block.startswith("<values>")
    assert "Florida" in block
    assert "Ada" not in block
    assert "Ben" not in block
    assert "amounts.amount=" in block
    again = values_context(
        "Flordia amount",
        warehouse=db,
        grantable={"places", "amounts"},
        dialect="duckdb",
    )
    assert again == block
    assert cache_misses() == 1
    narrow = values_context(
        "Flordia amount",
        warehouse=db,
        grantable={"amounts"},
        dialect="duckdb",
    )
    assert "Florida" not in narrow
    assert cache_misses() == 2


def test_value_link_reads_no_personal_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A birth-date or salary range is personal. Only a cleared column is profiled.

    The PR's first draft sent ``staff.dob=1980-01-02..1999-03-04`` and
    ``staff.salary=5100..9900`` to the model.
    """
    reset_link()
    db = tmp_path / "people.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE staff (dob DATE, salary INTEGER, amount INTEGER)")
    con.execute("INSERT INTO staff VALUES ('1980-01-02', 5100, 3), ('1999-03-04', 9900, 9)")
    con.close()
    monkeypatch.setenv("DMS_VALUE_LINK", "1")
    for asked in ("what is the dob range", "what is the salary range"):
        block = values_context(asked, warehouse=db, grantable={"staff"}, dialect="duckdb")
        assert block == ""
    kept = values_context(
        "what is the amount range", warehouse=db, grantable={"staff"}, dialect="duckdb"
    )
    assert "staff.amount=3..9" in kept


def test_memory_binds_to_the_asker_question_and_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_memory()
    monkeypatch.setenv("DMS_LEARNED_MEMORY", "1")
    monkeypatch.setenv("DMS_SELF_CONSISTENCY", "0")
    calls: list[str] = []

    def compute(catalog: dict[str, Any]) -> dict[str, Any]:
        calls.append("compute")
        return _body(GOOD)

    def submit(sql: str) -> _Rows:
        calls.append(sql)
        return _Rows([{"n": 4}])

    env = _floor(tmp_path, compute, submit)
    assert_envelope_valid(env)
    block = env["learned_memory"]
    with pytest.raises(MemoryRefused, match="generic_reading"):
        confirm(
            answer_id=block["answer_id"],
            question="a generic reading of that",
            intent=block["intent"],
            confirmer=ASKER,
        )
    with pytest.raises(MemoryRefused, match="not_own_confirm"):
        confirm(
            answer_id=block["answer_id"],
            question=QUESTION,
            intent=block["intent"],
            confirmer="someone_else",
        )
    with pytest.raises(MemoryRefused, match="intent_mismatch"):
        confirm(
            answer_id=block["answer_id"],
            question=QUESTION,
            intent="reading:generic",
            confirmer=ASKER,
        )
    lake = tmp_path / "lever.duckdb"
    assert saved_sql(QUESTION, space_id=SPACE, asker=ASKER, warehouse=lake) == []
    saved = confirm(
        answer_id=block["answer_id"],
        question=QUESTION,
        intent=block["intent"],
        confirmer=ASKER,
    )
    assert saved["sql"] == GOOD
    assert "<examples>" in examples_context(
        QUESTION, space_id=SPACE, asker=ASKER, warehouse=lake
    )
    assert (
        examples_context(QUESTION, space_id=SPACE, asker="someone_else", warehouse=lake)
        == ""
    )

    def live(sql: str) -> _Rows:
        calls.append("live:" + sql)
        return _Rows([{"n": 9}])

    rerun = _floor(tmp_path, compute, live)
    assert_envelope_valid(rerun)
    assert rerun["sql_used"] == GOOD
    assert rerun["rows"] == [{"n": 9}]
    assert rerun["learned_memory_rerun"] is True
    assert calls.count("compute") == 1


def test_two_intents_clarify_and_fix_reruns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_memory()
    monkeypatch.setenv("DMS_LEARNED_MEMORY", "1")
    warehouse = tmp_path / "fix.duckdb"
    con = duckdb.connect(str(warehouse))
    con.execute("CREATE TABLE inventory (sku VARCHAR)")
    con.execute("INSERT INTO inventory VALUES ('a'), ('b')")
    con.close()
    first = {"answer_id": "ans_a", "audit_id": "ans_a"}
    second = {"answer_id": "ans_b", "audit_id": "ans_b"}
    note_served(
        first,
        question=QUESTION,
        sql=GOOD,
        asker=ASKER,
        space_id=SPACE,
        dialect="duckdb",
        warehouse=warehouse,
    )
    note_served(
        second,
        question=QUESTION,
        sql=OTHER,
        asker=ASKER,
        space_id=SPACE,
        dialect="duckdb",
        warehouse=warehouse,
    )
    confirm(
        answer_id="ans_a",
        question=QUESTION,
        intent=first["learned_memory"]["intent"],
        confirmer=ASKER,
    )
    confirm(
        answer_id="ans_b",
        question=QUESTION,
        intent=second["learned_memory"]["intent"],
        confirmer=ASKER,
    )

    prompts: list[str] = []

    def compute(catalog: dict[str, Any]) -> dict[str, Any]:
        prompts.append(str(catalog.get("sql_vote_prompt")))
        return _body(GOOD)

    env = run_floor(
        QUESTION,
        compute=compute,
        submit=lambda _sql: _Rows([{"n": 1}]),
        ledger_append=lambda _payload: _Ledger(),
        warehouse=warehouse,
        grantable={"inventory", "suppliers", "shipments"},
        dialect=SERVING_DIALECT,
        space_id=SPACE,
        session_id="ses_lever",
        asker=ASKER,
    )
    # Two intents pick no stored SQL. Both reach the model as examples, and
    # the served answer is the one the floor wrote and checked now.
    assert_envelope_valid(env)
    assert len(prompts) == 1
    assert GOOD in prompts[0] and OTHER in prompts[0]
    assert "reading 1" not in prompts[0]
    assert env["abstained"] is False
    assert env["sql_used"] == GOOD
    assert env["rows"] == [{"n": 1}]
    assert "learned_memory_rerun" not in env

    fixed = "SELECT COUNT(*) AS n FROM inventory"
    out = apply_fix(
        answer_id="ans_a",
        question=QUESTION,
        intent=intent_for(GOOD, "duckdb"),
        confirmer=ASKER,
        sql=fixed,
        warehouse=warehouse,
        grantable={"inventory"},
        dialect="duckdb",
        interpretation="drop the table",
        space_id=SPACE,
    )
    assert out["rows"] == [{"n": 2}]
    assert out["sql"] == fixed
    with pytest.raises(MemoryRefused, match="space_mismatch"):
        apply_fix(
            answer_id="ans_a",
            question=QUESTION,
            intent=intent_for(GOOD, "duckdb"),
            confirmer=ASKER,
            sql=fixed,
            warehouse=warehouse,
            grantable={"inventory"},
            dialect="duckdb",
            space_id="spc_other",
        )
    with pytest.raises(MemoryRefused):
        apply_fix(
            answer_id="ans_a",
            question=QUESTION,
            intent=intent_for(GOOD, "duckdb"),
            confirmer=ASKER,
            sql="DROP TABLE inventory",
            warehouse=warehouse,
            grantable={"inventory"},
            dialect="duckdb",
            space_id=SPACE,
        )


def test_memory_off_stores_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    reset_memory()
    monkeypatch.delenv("DMS_LEARNED_MEMORY", raising=False)
    env: dict[str, Any] = {"answer_id": "ans_off", "audit_id": "ans_off"}
    note_served(env, question=QUESTION, sql=GOOD, asker=ASKER, space_id=SPACE, dialect="duckdb")
    assert "learned_memory" not in env
    with pytest.raises(MemoryDisabled):
        confirm(answer_id="ans_off", question=QUESTION, intent="answer:x", confirmer=ASKER)
    assert examples_context(QUESTION, space_id=SPACE, asker=ASKER) == ""


def _route_paths(app: Any) -> set[str]:
    found: set[str] = set()
    for route in app.routes:
        original = getattr(route, "original_router", None)
        routes = original.routes if original is not None else [route]
        for inner in routes:
            path = getattr(inner, "path", "")
            if isinstance(path, str) and path:
                found.add(path)
    return found


def test_router_is_absent_until_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_LEARNED_MEMORY", raising=False)
    from dms_api.app import create_app

    app = create_app()
    paths = _route_paths(app)
    assert "/v1/chat/ask" in paths
    assert "/v1/chat/learned/confirm" not in paths
    assert "/v1/chat/learned/fix" not in paths
    monkeypatch.setenv("DMS_LEARNED_MEMORY", "1")
    paths_on = _route_paths(create_app())
    assert "/v1/chat/learned/confirm" in paths_on
    assert "/v1/chat/learned/fix" in paths_on


def test_vote_catalog_carries_no_temperature_or_model() -> None:
    """The vote sends a prompt only. No temperature is claimed or posted."""
    from dms_executor import _insights_compute_seam

    assert set(candidate_catalog("How many", "schema", 1)) == {
        "sql_vote_prompt",
        "sql_vote_kind",
    }
    seen: list[dict[str, Any]] = []

    class _Cortex:
        def compute_insights(self, question: str, **kwargs: Any) -> dict[str, Any]:
            seen.append({"question": question, **kwargs})
            return {"query_sql": GOOD}

    catalog = candidate_catalog("How many", "schema", 1)
    out = _insights_compute_seam(
        _Cortex(),
        "How many",
        session_id="s",
        space_id="p",
        ontology=catalog,
    )
    assert out is not None
    assert seen[0]["question"].startswith(_HEADS[1])
    onto = seen[0].get("ontology") or {}
    assert not [key for key in [*seen[0], *onto] if "temperature" in str(key)]
    assert "model" not in seen[0]


def test_wiring_reaches_memory_through_the_executor_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``dms_api.wiring`` may import only ``dms_executor`` (the import contract)."""
    from dms_api import wiring
    from fastapi import HTTPException

    reset_memory()
    monkeypatch.delenv("DMS_LEARNED_MEMORY", raising=False)
    with pytest.raises(HTTPException) as off:
        wiring.confirm_learned(
            answer_id="ans_x", question=QUESTION, intent="answer:x", confirmer=ASKER
        )
    assert off.value.status_code == 404
    monkeypatch.setenv("DMS_LEARNED_MEMORY", "1")
    with pytest.raises(HTTPException) as refused:
        wiring.confirm_learned(
            answer_id="ans_x", question=QUESTION, intent="answer:x", confirmer=ASKER
        )
    assert refused.value.status_code == 400
    assert refused.value.detail == "not_governed"

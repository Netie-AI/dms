"""ONTO-VERIFY-MEMO-01: a Space ontology is measured once per lake state, not per ask.

Answer-path cases assert the customer envelope (``assert_envelope_valid``),
the rendered text and the returned rows (CLAUDE.md rules 10/10a), not the
memo's counters alone. The counters say how many measurements ran; the
envelope says the answer did not change because of it.

PROVIDER: none. No model call: the generated SQL is a canned payload.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import verify_memo
from dms_executor.envelope import assert_envelope_valid
from dms_executor.generative_ask import (
    cached_verify_violations,
    declared_ontology_violations,
    load_verified_ontology,
    maybe_generative_ask,
)
from dms_executor.ontology import Ontology

from tests.test_hostile_schema_a2 import (
    CASES,
    GRANTS,
    ORACLE,
    QUESTIONS,
    _ledger,
    _ontology,
    _row_tuple,
    _seed,
    _submitter,
)

CONTROL = CASES["control"]
ORPHAN_ROW = "INSERT INTO orders VALUES (14,99,1000)"


@pytest.fixture(autouse=True)
def _fresh_memo(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.delenv(verify_memo.FLAG, raising=False)
    monkeypatch.delenv("DMS_FK_ORPHAN_DISCLOSE", raising=False)
    monkeypatch.delenv(verify_memo.TTL_ENV, raising=False)
    verify_memo.reset()
    yield
    verify_memo.reset()


@pytest.fixture
def memo_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(verify_memo.FLAG, "1")


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Counts real ``Ontology.verify`` runs (each one scans every object and link)."""
    calls: list[int] = []
    real = Ontology.verify

    def counted(self: Ontology, con: Any) -> Any:
        calls.append(1)
        return real(self, con)

    monkeypatch.setattr(Ontology, "verify", counted)
    return calls


def _lake(tmp_path: Path, name: str = "control") -> Path:
    lake = tmp_path / f"{name}.duckdb"
    _seed(lake, CONTROL)
    return lake


def _write(lake: Path, sql: str) -> None:
    con = duckdb.connect(str(lake))
    try:
        con.execute(sql)
    finally:
        con.close()


def _ask(lake: Path, qid: str = "revenue_by_region") -> dict[str, Any]:
    question, _plan, sql = QUESTIONS[qid]
    payload = {"query_sql": sql.format(amount=CONTROL.amount, line_fk=CONTROL.line_fk)}
    env = maybe_generative_ask(
        question,
        warehouse=lake,
        grantable=set(GRANTS),
        compute=lambda _ctx: payload,
        submit=_submitter(lake),
        ledger_append=_ledger,
        ontology=_ontology(CONTROL),
        dialect="duckdb",
    )
    assert env is not None
    assert_envelope_valid(env)
    return env


def _rows(env: dict[str, Any]) -> Counter[tuple[Any, ...]]:
    return Counter(_row_tuple(r) for r in env.get("rows") or [] if isinstance(r, dict))


def _said(env: dict[str, Any]) -> str:
    return " ".join([str(env.get("text") or ""), *map(str, env.get("assumptions") or [])])


# --------------------------------------------------------------------------
# flag off: today's behaviour
# --------------------------------------------------------------------------


def test_flag_off_measures_every_ask(tmp_path: Path, scans: list[int]) -> None:
    lake = _lake(tmp_path)
    first = _ask(lake)
    second = _ask(lake)
    assert len(scans) == 2
    assert verify_memo.stats()["hit"] == 0
    assert verify_memo.stats()["entries"] == 0
    for env in (first, second):
        assert env["abstained"] is False, env.get("text")
        assert _rows(env) == Counter(ORACLE["control"]["revenue_by_region"])


@pytest.mark.parametrize("value", ["true", "yes", " 2", "0", ""])
def test_only_the_digit_one_turns_it_on(
    tmp_path: Path, scans: list[int], monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(verify_memo.FLAG, value)
    lake = _lake(tmp_path)
    for _ in range(3):
        load_verified_ontology(lake, _ontology(CONTROL))
    assert len(scans) == 3


# --------------------------------------------------------------------------
# flag on: same answer, one measurement
# --------------------------------------------------------------------------


def test_unchanged_lake_is_measured_once_and_answers_the_same(
    tmp_path: Path, scans: list[int], memo_on: None
) -> None:
    lake = _lake(tmp_path)
    envs = [_ask(lake) for _ in range(5)]
    assert len(scans) == 1, f"{len(scans)} full scans for 5 asks on one lake state"
    want = Counter(ORACLE["control"]["revenue_by_region"])
    for env in envs:
        assert env["abstained"] is False, env.get("text")
        assert env["text"], "no rendered text"
        assert _rows(env) == want
        # GROUP BY without ORDER BY: row order varies run to run, memo or not.
        assert "400" in env["text"] and "600" in env["text"], env["text"]
    assert verify_memo.stats()["hit"] == 4


def test_replayed_verdict_leaves_the_ontology_as_a_measured_run_does(
    tmp_path: Path, memo_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Orphan lake: same violations, same link cardinalities, same evidence slots."""
    lake = tmp_path / "orphan.duckdb"
    _seed(lake, CASES["orphan"])
    monkeypatch.setenv(verify_memo.FLAG, "0")
    measured = load_verified_ontology(lake, _ontology(CASES["orphan"]))
    monkeypatch.setenv(verify_memo.FLAG, "1")
    load_verified_ontology(lake, _ontology(CASES["orphan"]))  # kept
    replayed = load_verified_ontology(lake, _ontology(CASES["orphan"]))
    assert verify_memo.stats()["hit"] == 1
    assert measured is not None and replayed is not None
    assert replayed.verified is measured.verified is False
    assert replayed.links == measured.links
    assert replayed.links["order_customer"].cardinality == "unverified"
    assert [(v.check, v.subject, v.detail) for v in cached_verify_violations(replayed) or []] == [
        (v.check, v.subject, v.detail) for v in cached_verify_violations(measured) or []
    ]
    assert replayed.__dict__["_column_cache"] == measured.__dict__["_column_cache"]


def test_a_caller_cannot_edit_the_kept_verdict(tmp_path: Path, memo_on: None) -> None:
    lake = tmp_path / "orphan.duckdb"
    _seed(lake, CASES["orphan"])
    first = declared_ontology_violations(lake, _ontology(CASES["orphan"]))
    first[0].detail = "tampered"
    first.clear()
    again = declared_ontology_violations(lake, _ontology(CASES["orphan"]))
    assert again and all(v.detail != "tampered" for v in again)


# --------------------------------------------------------------------------
# what changes the key
# --------------------------------------------------------------------------


def test_a_write_that_breaks_a_link_is_refused_on_the_next_ask(
    tmp_path: Path, scans: list[int], memo_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The case the memo must never get wrong: a link breaks after it was kept."""
    lake = _lake(tmp_path)
    before = _ask(lake)
    assert before["abstained"] is False
    assert _rows(before) == Counter(ORACLE["control"]["revenue_by_region"])
    assert len(scans) == 1

    _write(lake, ORPHAN_ROW)  # order 14 -> customer 99, who does not exist
    after = _ask(lake)
    assert len(scans) == 2, "the write did not invalidate the kept verdict"
    assert after["abstained"] is True or after["badge"] == "ABSTAIN", after.get("text")
    said = _said(after).lower()
    assert "order_customer" in said or "does not exist" in said, said
    assert not after.get("rows") or _rows(after) != Counter(ORACLE["control"]["revenue_by_region"])

    # Byte-for-byte the refusal an unmemoized ask gives on the same lake.
    monkeypatch.setenv(verify_memo.FLAG, "0")
    plain = _ask(lake)
    assert after["text"] == plain["text"]
    assert after.get("assumptions") == plain.get("assumptions")
    assert after.get("rows") == plain.get("rows")


def test_a_write_that_mends_the_link_answers_again(
    tmp_path: Path, scans: list[int], memo_on: None
) -> None:
    lake = tmp_path / "orphan.duckdb"
    _seed(lake, CASES["orphan"])
    refused = _ask(lake)
    assert refused["abstained"] is True or refused["badge"] == "ABSTAIN"
    _write(lake, "DELETE FROM orders WHERE order_id = 14")
    answered = _ask(lake)
    assert len(scans) == 2
    assert answered["abstained"] is False, answered.get("text")
    assert _rows(answered) == Counter(ORACLE["control"]["revenue_by_region"])


def test_another_process_writing_is_seen_by_the_file_state(
    tmp_path: Path, scans: list[int], memo_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer outside this process bumps no generation; the file and WAL still move."""
    lake = _lake(tmp_path)
    load_verified_ontology(lake, _ontology(CONTROL))
    import dms_executor.lake_registry as reg

    monkeypatch.setattr(reg, "_bump_write_generation", lambda _key: None)
    _write(lake, ORPHAN_ROW)
    loaded = load_verified_ontology(lake, _ontology(CONTROL))
    assert len(scans) == 2
    assert loaded is not None
    assert "fk_intact" in [v.check for v in cached_verify_violations(loaded) or []]


def test_a_changed_claim_is_measured(tmp_path: Path, scans: list[int], memo_on: None) -> None:
    lake = _lake(tmp_path)
    load_verified_ontology(lake, _ontology(CONTROL))
    wrong = _ontology(CASES["fk_wrong_col"])  # line_order declared on line_id
    loaded = load_verified_ontology(lake, wrong)
    assert len(scans) == 2
    assert loaded is not None
    assert "fk_is_child_key" in [v.check for v in cached_verify_violations(loaded) or []]


def test_a_steward_orphan_ratio_is_part_of_the_key(
    tmp_path: Path, scans: list[int], memo_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_core import orphan_threshold as ot

    lake = tmp_path / "orphan.duckdb"
    _seed(lake, CASES["orphan"])
    monkeypatch.setenv("DMS_FK_ORPHAN_DISCLOSE", "1")
    ratios = iter([0.0, 0.5])
    monkeypatch.setattr(ot, "orphan_threshold_ratio", lambda space_id=None: next(ratios))
    load_verified_ontology(lake, _ontology(CASES["orphan"]))
    load_verified_ontology(lake, _ontology(CASES["orphan"]))
    assert len(scans) == 2


def test_ttl_is_a_ceiling(
    tmp_path: Path, scans: list[int], memo_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    lake = _lake(tmp_path)
    load_verified_ontology(lake, _ontology(CONTROL))
    load_verified_ontology(lake, _ontology(CONTROL))
    assert len(scans) == 1
    clock = [time.monotonic() + verify_memo.DEFAULT_TTL_S + 1]
    monkeypatch.setattr(verify_memo.time, "monotonic", lambda: clock[0])
    load_verified_ontology(lake, _ontology(CONTROL))
    assert len(scans) == 2


@pytest.mark.parametrize(
    "raw,want",
    [("", 300.0), ("abc", 300.0), ("-5", 300.0), ("nan", 300.0), ("60", 60.0), ("99999", 3600.0)],
)
def test_ttl_env(monkeypatch: pytest.MonkeyPatch, raw: str, want: float) -> None:
    monkeypatch.setenv(verify_memo.TTL_ENV, raw)
    assert verify_memo.ttl_s() == want


# --------------------------------------------------------------------------
# what is never kept
# --------------------------------------------------------------------------


def test_a_failed_read_is_not_kept(tmp_path: Path, scans: list[int], memo_on: None) -> None:
    """``relation_readable`` says the check could not run. The next ask measures again."""
    lake = _lake(tmp_path)
    onto = _ontology(CONTROL)
    onto.add_object("ghost", "no_such_table", ["id"])
    first = declared_ontology_violations(lake, onto)
    assert "relation_readable" in [v.check for v in first]
    again = _ontology(CONTROL)
    again.add_object("ghost", "no_such_table", ["id"])
    declared_ontology_violations(lake, again)
    assert len(scans) == 2
    assert verify_memo.stats()["not_kept"] == 2
    assert verify_memo.stats()["entries"] == 0


def test_a_run_cut_short_by_the_ask_is_not_kept(
    tmp_path: Path, scans: list[int], memo_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.lake_registry as reg

    lake = _lake(tmp_path)
    monkeypatch.setattr(reg, "serving_deadline_missed", lambda: True)
    load_verified_ontology(lake, _ontology(CONTROL))
    monkeypatch.setattr(reg, "serving_deadline_missed", lambda: False)
    load_verified_ontology(lake, _ontology(CONTROL))
    assert len(scans) == 2


def test_a_write_during_the_run_is_not_kept(
    tmp_path: Path, scans: list[int], memo_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    lake = _lake(tmp_path)
    real = verify_memo._measure

    def measure_then_write(onto: Any, connect: Any) -> Any:
        out = real(onto, connect)
        _write(lake, ORPHAN_ROW)
        return out

    monkeypatch.setattr(verify_memo, "_measure", measure_then_write)
    load_verified_ontology(lake, _ontology(CONTROL))
    assert verify_memo.stats()["entries"] == 0


@pytest.mark.parametrize(
    "relation",
    [
        "other_db.main.customers",
        "read_parquet('x.parquet')",
        "'data/customers.parquet'",
        "(SELECT * FROM read_csv('c.csv'))",
    ],
)
def test_a_relation_outside_the_lake_is_never_memoized(relation: str) -> None:
    onto = Ontology()
    onto.add_object("customer", relation, ["customer_id"])
    assert verify_memo.claims_fingerprint(onto) is None


@pytest.mark.parametrize(
    "relation",
    [
        "customers",
        "bronze.public_customers",
        '"bronze"."Customers"',
        "(SELECT * FROM customers WHERE region = 'North')",
    ],
)
def test_a_lake_relation_is_memoized(relation: str) -> None:
    onto = Ontology()
    onto.add_object("customer", relation, ["customer_id"])
    assert verify_memo.claims_fingerprint(onto) is not None


# --------------------------------------------------------------------------
# single flight
# --------------------------------------------------------------------------


def test_concurrent_cold_asks_run_one_measurement(
    tmp_path: Path, scans: list[int], memo_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    lake = _lake(tmp_path)
    real = verify_memo._measure
    gate = threading.Event()

    def slow(onto: Any, connect: Any) -> Any:
        gate.wait(5)
        return real(onto, connect)

    monkeypatch.setattr(verify_memo, "_measure", slow)
    results: list[Any] = []
    errors: list[BaseException] = []

    def one() -> None:
        try:
            results.append(load_verified_ontology(lake, _ontology(CONTROL)))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=one) for _ in range(8)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + 5
    while verify_memo.stats()["waited"] < 7 and time.monotonic() < deadline:
        time.sleep(0.01)
    gate.set()
    for t in threads:
        t.join(10)
    assert not errors
    assert len(scans) == 1, f"{len(scans)} measurements for 8 concurrent cold asks"
    assert len(results) == 8
    assert all(r is not None and r.verified for r in results)


def test_a_waiter_measures_itself_when_the_leader_keeps_nothing(
    tmp_path: Path, scans: list[int], memo_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.lake_registry as reg

    lake = _lake(tmp_path)
    real = verify_memo._measure
    gate = threading.Event()

    def slow(onto: Any, connect: Any) -> Any:
        gate.wait(5)
        return real(onto, connect)

    monkeypatch.setattr(verify_memo, "_measure", slow)
    monkeypatch.setattr(reg, "serving_deadline_missed", lambda: True)  # nothing is kept
    threads = [
        threading.Thread(target=lambda: load_verified_ontology(lake, _ontology(CONTROL)))
        for _ in range(3)
    ]
    for t in threads:
        t.start()
    deadline = time.monotonic() + 5
    while verify_memo.stats()["waited"] < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    gate.set()
    for t in threads:
        t.join(10)
    assert len(scans) == 3


# --------------------------------------------------------------------------
# the plain lane's join gate (ai_floor rule 16)
# --------------------------------------------------------------------------


def _space_shaped() -> Ontology:
    """A stored Space ontology names each object by the relation it reads."""
    onto = Ontology()
    onto.add_object("customers", "customers", ["customer_id"])
    onto.add_object("orders", "orders", ["order_id"])
    onto.add_link("order_customer", "orders", ["customer_id"], "customers", ["customer_id"])
    return onto


def _floor_refusals(lake: Path, monkeypatch: pytest.MonkeyPatch, asks: int) -> list[str | None]:
    from dms_executor import ai_floor, space_ontology

    monkeypatch.setattr(space_ontology, "load_space_ontology", lambda _sid: _space_shaped())
    sql = QUESTIONS["revenue_by_region"][2].format(amount="amount_myr", line_fk="order_id")
    out: list[str | None] = []
    for _ in range(asks):
        check = ai_floor._join_rule(
            space_id="space-of-a-customer",
            warehouse=lake,
            grantable=set(GRANTS),
            dialect="duckdb",
        )
        out.append(check(sql))
    return out


def test_plain_join_gate_measures_once_and_still_refuses_a_broken_link(
    tmp_path: Path, scans: list[int], memo_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    lake = _lake(tmp_path)
    assert _floor_refusals(lake, monkeypatch, 3) == [None, None, None]
    assert len(scans) == 1, f"{len(scans)} full scans for 3 plain-lane asks"
    _write(lake, ORPHAN_ROW)
    memoized = _floor_refusals(lake, monkeypatch, 2)
    monkeypatch.setenv(verify_memo.FLAG, "0")
    plain = _floor_refusals(lake, monkeypatch, 1)
    assert plain[0] is not None
    assert memoized == [plain[0], plain[0]]

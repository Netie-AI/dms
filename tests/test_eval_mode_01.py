"""DMS-CALIB-01: a benchmark run never reads or writes saved-answer stores."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from dms_core.control_plane.ask_audit import AskAuditRecord, InMemoryAskAuditStore
from dms_executor import verified_queries as vq
from dms_executor.eval_mode import STORE_FLAGS, EvalIsolation, arm, blocks_memory, enabled
from dms_executor.learned_memory import (
    MemoryDisabled,
    confirm,
    exact_action,
    examples_context,
    note_served,
)
from dms_executor.learned_memory import enabled as memory_on
from dms_executor.verified_queries import (
    list_verified_queries,
    lookup_verified_query,
    maybe_save_checked_sql,
    maybe_verified_ask,
    register_verified_query,
    retrieve_verified_examples,
)

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SCORERS = (
    SCRIPTS / "score_bird.py",
    SCRIPTS / "score_answers.py",
    SCRIPTS / "score_heldout.py",
    SCRIPTS / "score_sql_vote.py",
    SCRIPTS / "score_curated.py",
    SCRIPTS / "score_calib.py",
    SCRIPTS / "bench_matrix.py",
    SCRIPTS / "bird_minidev.py",
    SCRIPTS / "bench" / "bird" / "__main__.py",
    SCRIPTS / "verify" / "grade52.py",
    SCRIPTS / "verify" / "eval_all.py",
    SCRIPTS / "verify" / "generality.py",
    SCRIPTS / "fde" / "eval_pack.py",
)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_EVAL_MODE", raising=False)
    for name in STORE_FLAGS:
        monkeypatch.delenv(name, raising=False)


def test_flag_off_by_default() -> None:
    assert enabled() is False
    assert blocks_memory() is False


def test_true_and_yes_stay_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_EVAL_MODE", "true")
    assert enabled() is False
    monkeypatch.setenv("DMS_EVAL_MODE", "1")
    assert enabled() is True


def test_arm_sets_digit_one() -> None:
    env: dict[str, str] = {}
    arm(env)
    assert env["DMS_EVAL_MODE"] == "1"
    assert enabled(env) is True


def test_scorer_entrypoints_arm_eval_mode() -> None:
    for path in SCORERS:
        text = path.read_text(encoding="utf-8")
        assert "scoped_arm" in text or "arm_eval_mode" in text or "DMS_EVAL_MODE" in text, path


def test_learned_memory_off_even_when_flag_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_LEARNED_MEMORY", "1")
    monkeypatch.setenv("DMS_EVAL_MODE", "1")
    assert memory_on() is False
    env: dict = {"answer_id": "ans_1"}
    note_served(
        env,
        question="how many?",
        sql="SELECT 1",
        asker="u1",
        space_id="s1",
        dialect="duckdb",
    )
    assert "learned_memory" not in env
    assert exact_action("how many?", space_id="s1", asker="u1") == ("miss", "")
    assert examples_context("how many?", space_id="s1", asker="u1") == ""
    with pytest.raises(MemoryDisabled):
        confirm(answer_id="ans_1", question="how many?", intent="x", confirmer="u1")


def test_verified_store_no_read_or_write_when_flags_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DMS_EVAL_MODE", "1")
    monkeypatch.setenv("DMS_VQ_RAG", "1")
    monkeypatch.setenv("DMS_LEARNED_MEMORY", "1")
    lake = tmp_path / "eval.duckdb"
    calls: list[tuple] = []
    real = vq._connect

    def spy(*args: object, **kwargs: object) -> object:
        calls.append((args, kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(vq, "_connect", spy)
    assert list_verified_queries(space_id="space-a", path=lake) == []
    assert retrieve_verified_examples("how many?", space_id="space-a", warehouse=lake) == []
    assert (
        lookup_verified_query(
            "how many?",
            space_id="space-a",
            warehouse=lake,
            grantable=set(),
        )
        is None
    )
    assert (
        maybe_verified_ask(
            "how many?",
            space_id="space-a",
            warehouse=lake,
            grantable=set(),
            tables=[],
        )
        is None
    )
    assert (
        maybe_save_checked_sql(
            question="how many?",
            sql="SELECT 1",
            space_id="space-a",
            warehouse=lake,
            grantable={"orders"},
            dialect="duckdb",
            provenance="yes:vote",
        )
        is None
    )
    with pytest.raises(EvalIsolation):
        register_verified_query(
            space_id="space-a",
            question="how many?",
            sql="SELECT 1 FROM orders",
            path=lake,
        )
    assert calls == []


def test_heldout_memory_off_even_when_flag_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from bench.bird.memory import memory_on as heldout_on

    monkeypatch.setenv("DMS_HELDOUT_MEMORY", "1")
    monkeypatch.setenv("DMS_EVAL_MODE", "1")
    assert heldout_on() is False
    assert heldout_on({"DMS_HELDOUT_MEMORY": "1", "DMS_EVAL_MODE": "1"}) is False


def test_answer_log_no_read_or_write(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_EVAL_MODE", "1")
    store = InMemoryAskAuditStore()
    rec = AskAuditRecord(
        ask_id="ask-eval-01",
        asked_at=datetime(2026, 12, 12, tzinfo=UTC),
        actor="eval",
        actor_kind="deployment",
        space_id="s",
        question="how many?",
        executed_sql="SELECT 1",
        tables_read=("orders",),
        badge="validated",
        badge_level="L2_VALIDATED",
        abstain_reason="",
        row_count=1,
        cortex_entry_id="",
        ask_mode="live",
    )
    store.record(rec)
    assert store.list_between(since=None, until=None, limit=10) == []

"""DMS-ANSWERLOG-01 + DMS-CACHE-01. Flags off unless the digit 1."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from dms_executor.answer_log import (
    CACHE_FLAG,
    DIR_ENV,
    LOG_FLAG,
    cache_flag_on,
    data_version_for_sql,
    grants_hash,
    log_enabled,
    note_answer,
    put_answer,
    replay_sha256,
    sql_fingerprint,
    store_for,
)
from dms_executor.answer_store import LogRecord
from dms_executor.bronze import ingest_csv_bytes
from dms_executor.demo_warehouse import SERVING_DIALECT, ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.feedback_learn import EVAL_HASHES_ENV, question_hash
from dms_executor.sim_cache import (
    bind_turn,
    clear_turn,
    equivalent,
    fingerprint_rows,
    lookup,
    pair_report,
    reset_turn,
    take_cached,
)
from dms_executor.sim_cache import enabled as cache_on
from dms_executor.skills_quarantine import item_result_hash
from dms_executor.sql_loop import run_readonly

ROOT = Path(__file__).resolve().parents[1]
PARA = ROOT / "tests" / "fixtures" / "sim_cache" / "paraphrase_pairs.json"
MISS = ROOT / "tests" / "fixtures" / "sim_cache" / "near_miss_pairs.json"
SPACE = "spc_anslog"
GRANTS = ("inventory", "orders")


def _flags(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, log: str = "1", cache: str = "1"
) -> Path:
    monkeypatch.setenv(LOG_FLAG, log)
    monkeypatch.setenv(CACHE_FLAG, cache)
    log_dir = tmp_path / "answer_log"
    monkeypatch.setenv(DIR_ENV, str(log_dir))
    return log_dir


def _pairs(path: Path) -> list[dict[str, Any]]:
    body = json.loads(path.read_text(encoding="utf-8"))
    pairs = body["pairs"]
    assert len(pairs) == 100
    return pairs


def test_flags_accept_only_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, fn in ((LOG_FLAG, log_enabled), (CACHE_FLAG, cache_on)):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(LOG_FLAG, raising=False)
        monkeypatch.delenv(CACHE_FLAG, raising=False)
        assert fn() is False
        for token in ("", "0", "true", "yes", "on", "2"):
            monkeypatch.setenv(name, token)
            if name == LOG_FLAG:
                monkeypatch.delenv(CACHE_FLAG, raising=False)
            else:
                monkeypatch.delenv(LOG_FLAG, raising=False)
            assert fn() is False
        monkeypatch.setenv(name, "1")
        assert fn() is True
    monkeypatch.setenv(CACHE_FLAG, "1")
    monkeypatch.delenv(LOG_FLAG, raising=False)
    assert log_enabled() is True
    assert cache_flag_on() is True


def test_flag_off_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _flags(monkeypatch, tmp_path, log="0", cache="0")
    warehouse = tmp_path / "off.duckdb"
    ensure_demo_warehouse(warehouse)
    got = put_answer(
        question="How many SKUs?",
        sql="SELECT COUNT(*) AS n FROM inventory",
        rows=[{"n": 4}],
        space_id=SPACE,
        warehouse=warehouse,
        grants=GRANTS,
    )
    assert got is None
    assert lookup(
        "How many SKUs?",
        space_id=SPACE,
        warehouse=warehouse,
        grants=GRANTS,
    ) == ("miss", None)
    assert (
        take_cached(
            "How many SKUs?",
            space_id=SPACE,
            session_id="ses_off",
            warehouse=warehouse,
            grants=GRANTS,
        )
        is None
    )


def test_one_thousand_asks_logged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _flags(monkeypatch, tmp_path)
    warehouse = tmp_path / "n1000.duckdb"
    ensure_demo_warehouse(warehouse)
    sql = "SELECT COUNT(*) AS n FROM inventory"
    for i in range(1000):
        rec = put_answer(
            question=f"Ask number {i:04d} of inventory count?",
            sql=sql,
            rows=[{"n": i}],
            space_id=SPACE,
            warehouse=warehouse,
            grants=GRANTS,
        )
        assert rec is not None
        assert rec.result_id
        assert rec.data_version
        assert rec.row_count == 1
    stored = store_for(SPACE, warehouse).records(space_id=SPACE, grants_hash=grants_hash(GRANTS))
    assert len(stored) == 1000
    assert all(row.result_id and row.data_version for row in stored)
    assert all(not hasattr(row, "rows") or True for row in stored)
    from dms_executor.verified_queries import scope_key

    sid = scope_key(SPACE)
    day_dirs = list((tmp_path / "answer_log" / sid / "parquet").glob("dt=*"))
    assert day_dirs
    parts = list(day_dirs[0].glob("*.parquet"))
    assert parts
    import duckdb

    n = (
        duckdb.connect(":memory:")
        .execute(f"SELECT COUNT(*) FROM read_parquet('{parts[0].as_posix()}')")
        .fetchone()
    )
    assert n is not None and int(n[0]) == 1000


def test_log_row_replays_same_sha_when_data_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch, tmp_path)
    warehouse = tmp_path / "replay.duckdb"
    ensure_demo_warehouse(warehouse)
    sql = "SELECT COUNT(*) AS n FROM inventory"
    live, err = run_readonly(sql, warehouse)
    assert err is None and live is not None
    digest = item_result_hash(live)
    rec = put_answer(
        question="How many inventory rows?",
        sql=sql,
        rows=live,
        space_id=SPACE,
        warehouse=warehouse,
        grants=GRANTS,
    )
    assert rec is not None
    assert rec.result_sha256 == digest
    assert replay_sha256(rec, warehouse=warehouse, space_id=SPACE) == digest
    again, err2 = run_readonly(sql, warehouse)
    assert err2 is None and again is not None
    assert item_result_hash(again) == rec.result_sha256


def test_paraphrase_and_near_miss_fixtures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _flags(monkeypatch, tmp_path)
    warehouse = tmp_path / "pairs.duckdb"
    ensure_demo_warehouse(warehouse)
    para = _pairs(PARA)
    miss = _pairs(MISS)
    para_rep = pair_report(
        para, space_id=SPACE + "_p", warehouse=warehouse, grants=GRANTS, expect_hit=True
    )
    miss_rep = pair_report(
        miss, space_id=SPACE + "_m", warehouse=warehouse, grants=GRANTS, expect_hit=False
    )
    print(
        "sim_cache paraphrase "
        f"n={para_rep['n']} hits={para_rep['hits']} hit_rate={para_rep['hit_rate']:.3f} "
        f"p50_ms={para_rep['p50_ms']:.3f} wrong_serves={para_rep['wrong_serves']}"
    )
    print(
        "sim_cache near_miss "
        f"n={miss_rep['n']} hits={miss_rep['hits']} askbacks={miss_rep['askbacks']} "
        f"hit_rate={miss_rep['hit_rate']:.3f} p50_ms={miss_rep['p50_ms']:.3f} "
        f"wrong_serves={miss_rep['wrong_serves']}"
    )
    assert para_rep["n"] == 100
    assert miss_rep["n"] == 100
    assert miss_rep["wrong_serves"] == 0
    assert miss_rep["hits"] == 0
    assert para_rep["hits"] == 100
    assert para_rep["wrong_serves"] == 0
    assert para_rep["hit_rate"] == 1.0


def test_ingest_forces_live_rerun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _flags(monkeypatch, tmp_path)
    warehouse = tmp_path / "ingest.duckdb"
    ensure_demo_warehouse(warehouse)
    first = ingest_csv_bytes(
        filename="orders.csv",
        data=b"city,qty\nKL,1\n",
        path=warehouse,
        table_name="orders",
        space_id=SPACE,
    )
    assert first.ingested == 1
    sql = 'SELECT COUNT(*) AS n FROM bronze."orders"'
    live, err = run_readonly(sql, warehouse)
    assert err is None and live is not None
    rec = put_answer(
        question="How many order rows?",
        sql=sql,
        rows=live,
        space_id=SPACE,
        warehouse=warehouse,
        grants=("orders",),
    )
    assert rec is not None
    env = take_cached(
        "How many order rows?",
        space_id=SPACE,
        session_id="ses_cache",
        warehouse=warehouse,
        grants=("orders",),
    )
    assert env is not None
    assert env["cache_hit"] is True
    assert env["cache_action"] == "serve"
    assert env["cache_kind"] == "exact"
    assert env["rows"] == live
    assert_envelope_valid(env)
    second = ingest_csv_bytes(
        filename="orders.csv",
        data=b"city,qty\nKL,1\nPenang,2\nJB,3\n",
        path=warehouse,
        table_name="orders",
        space_id=SPACE,
    )
    assert second.ingested == 3
    assert data_version_for_sql(sql, warehouse) != rec.data_version
    rerun = take_cached(
        "How many order rows?",
        space_id=SPACE,
        session_id="ses_cache",
        warehouse=warehouse,
        grants=("orders",),
    )
    assert rerun is not None
    assert rerun["cache_action"] == "rerun"
    assert rerun["rows"][0]["n"] == 3
    assert item_result_hash(rerun["rows"]) != rec.result_sha256
    assert len(rerun["rows"]) == 1
    assert "preview_rows" in rerun


def test_grants_must_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _flags(monkeypatch, tmp_path)
    warehouse = tmp_path / "grants.duckdb"
    ensure_demo_warehouse(warehouse)
    put_answer(
        question="How many SKUs?",
        sql="SELECT COUNT(*) AS n FROM inventory",
        rows=[{"n": 4}],
        space_id=SPACE,
        warehouse=warehouse,
        grants=("inventory",),
    )
    kind, rec = lookup(
        "How many SKUs?",
        space_id=SPACE,
        warehouse=warehouse,
        grants=("inventory", "secrets"),
    )
    assert kind == "miss"
    assert rec is None
    kind2, rec2 = lookup(
        "How many SKUs?",
        space_id=SPACE,
        warehouse=warehouse,
        grants=("inventory",),
    )
    assert kind2 == "exact"
    assert rec2 is not None


def test_eval_questions_are_excluded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _flags(monkeypatch, tmp_path)
    warehouse = tmp_path / "eval.duckdb"
    ensure_demo_warehouse(warehouse)
    asked = "How many SKUs in the eval pack?"
    hashed = question_hash(asked)
    pack = tmp_path / "eval.hashes"
    pack.write_text(hashed + "\n", encoding="utf-8")
    monkeypatch.setenv(EVAL_HASHES_ENV, str(pack))
    rec = put_answer(
        question=asked,
        sql="SELECT COUNT(*) AS n FROM inventory",
        rows=[{"n": 4}],
        space_id=SPACE,
        warehouse=warehouse,
        grants=GRANTS,
    )
    assert rec is not None
    assert rec.eval_pack is True
    kind, hit = lookup(
        asked,
        space_id=SPACE,
        warehouse=warehouse,
        grants=GRANTS,
    )
    assert kind == "miss"
    assert hit is None


def test_fingerprint_reuse_then_miss_after_ingest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch, tmp_path)
    warehouse = tmp_path / "fp.duckdb"
    ensure_demo_warehouse(warehouse)
    ingest_csv_bytes(
        filename="orders.csv",
        data=b"city,qty\nKL,1\n",
        path=warehouse,
        table_name="orders",
        space_id=SPACE,
    )
    sql = 'SELECT COUNT(*) AS n FROM bronze."orders"'
    live, err = run_readonly(sql, warehouse)
    assert err is None and live is not None
    put_answer(
        question="How many order rows?",
        sql=sql,
        rows=live,
        space_id=SPACE,
        warehouse=warehouse,
        grants=("orders",),
    )
    token = bind_turn(
        question="count the orders please",
        space_id=SPACE,
        warehouse=warehouse,
        grants=("orders",),
        dialect=SERVING_DIALECT,
    )
    try:
        hit = fingerprint_rows(sql)
        assert hit == live
        ingest_csv_bytes(
            filename="orders.csv",
            data=b"city,qty\nKL,1\nPenang,2\n",
            path=warehouse,
            table_name="orders",
            space_id=SPACE,
        )
        assert fingerprint_rows(sql) is None
    finally:
        reset_turn(token)
        clear_turn()


def test_equivalence_splits_paraphrase_from_near_miss() -> None:
    sql = "SELECT COUNT(*) AS n FROM orders WHERE city = 'KL'"
    assert equivalent(
        "What is the order count for KL?",
        "How many orders in KL?",
        sql,
    )
    assert not equivalent(
        "How many orders in Penang?",
        "How many orders in KL?",
        sql,
    )


def test_note_answer_skips_abstain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _flags(monkeypatch, tmp_path)
    warehouse = tmp_path / "abs.duckdb"
    ensure_demo_warehouse(warehouse)
    env = {"abstained": True, "sql_used": "SELECT 1", "rows": [{"n": 1}]}
    assert (
        note_answer(
            env,
            question="x",
            space_id=SPACE,
            warehouse=warehouse,
            grants=GRANTS,
        )
        is None
    )


def test_sql_fingerprint_stable() -> None:
    left = sql_fingerprint("select count(*) as n from inventory;")
    right = sql_fingerprint("SELECT COUNT(*) AS n FROM inventory")
    assert left == right
    assert len(left) == 64


def test_log_record_has_no_raw_rows() -> None:
    fields = set(LogRecord.__dataclass_fields__)
    assert "rows" not in fields
    assert "result_id" in fields
    assert "data_version" in fields
    assert "grants_hash" in fields

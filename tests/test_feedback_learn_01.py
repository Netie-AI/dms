"""FEEDBACK-LEARN-01 (dms#652). Learn SQL shapes from feedback, never figures.

Answer-path assertions are on the ``/v1/chat/ask`` envelope's rows and text
(CLAUDE.md rules 10, 10a). Cortex is a fake; the lake is a real DuckDB file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.envelope import assert_envelope_valid
from dms_executor.feedback_learn import (
    EVAL_HASHES_ENV,
    EXPLAIN_FAILED,
    LEARN_ENV,
    eval_exclusion,
    feedback_learn_enabled,
    list_quarantine,
    question_hash,
)
from dms_executor.manifest import ManifestMinter, SessionAcl
from dms_executor.verified_queries import (
    lookup_verified_query,
    register_verified_query,
    retrieve_verified_examples,
)
from test_vq02_verified_register import (
    FINANCE,
    QUESTION,
    SQL,
    _live_client,
    _MarkerCortex,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def warehouse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from dms_api.settings import get_settings
    from dms_executor import demo_warehouse as dw

    path = tmp_path / "learn.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(path))
    dw._SEEDED.clear()
    dw.ensure_demo_warehouse(path)
    get_settings.cache_clear()
    return path


@pytest.fixture()
def minter() -> ManifestMinter:
    from cortex_contract.execution import Manifest

    m = ManifestMinter()

    def _mint(acl: SessionAcl) -> Manifest:
        return Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            pool_id=acl.pool_id,
            issuer_key_id="test-kid",
            allowed_paths=list(acl.allowed_paths),
            row_predicates=dict(acl.row_predicates),
            issued_at="2026-07-30T00:00:00+00:00",
            expires_at="2026-07-30T01:00:00+00:00",
            signature="dGVzdHNpZw",
        )

    m.mint_manifest = _mint  # type: ignore[method-assign]
    m.fetch_intermediate = lambda: None  # type: ignore[method-assign]
    m.close = lambda: None  # type: ignore[method-assign]
    m.invalidate = lambda *_a, **_k: None  # type: ignore[method-assign]
    return m
OTHER_Q = "VQ-02 steward: capacity of every warehouse?"
OTHER_SQL = "SELECT name, capacity_kg FROM locations ORDER BY name"


def _register(path: Path, question: str = QUESTION, sql: str = SQL) -> None:
    register_verified_query(
        space_id=FINANCE, question=question, sql=sql, path=path, dialect=SERVING_DIALECT
    )


def _break_capacity_column(path: Path) -> None:
    from dms_executor.demo_warehouse import connect_file

    con = connect_file(path, write=True)
    try:
        con.execute("ALTER TABLE locations RENAME COLUMN capacity_kg TO capacity_kg_old")
    finally:
        con.close()


def _examples(path: Path, question: str) -> list[str]:
    rows = retrieve_verified_examples(
        question, space_id=FINANCE, warehouse=path, force=True, dialect=SERVING_DIALECT
    )
    return [row["question"] for row in rows]


def _sql_submits(cortex: _MarkerCortex) -> list[str]:
    out = []
    for req in cortex.submits:
        plan = getattr(req, "plan", None)
        if isinstance(plan, dict) and plan.get("kind") == "sql":
            body = req.body
            out.append(body.get("sql") if isinstance(body, dict) else getattr(body, "sql", ""))
    return out


@pytest.mark.parametrize("raw", [None, "", "0", "true", "yes"])
def test_flag_accepts_only_the_digit_one(monkeypatch: pytest.MonkeyPatch, raw: str | None) -> None:
    if raw is None:
        monkeypatch.delenv(LEARN_ENV, raising=False)
    else:
        monkeypatch.setenv(LEARN_ENV, raw)
    assert feedback_learn_enabled() is False
    monkeypatch.setenv(LEARN_ENV, "1")
    assert feedback_learn_enabled() is True


def test_a_confirmed_sql_is_re_executed_and_its_rows_are_today_s(
    warehouse: Path, minter: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(LEARN_ENV, "1")
    _register(warehouse)
    cortex = _MarkerCortex(
        sql_output={"rows": [{"name": "Warehouse A", "capacity_kg": 123456.0}]}
    )
    client = _live_client(warehouse, minter, monkeypatch, cortex)
    env = client.post(
        "/v1/chat/ask", json={"question": QUESTION, "space_id": FINANCE, "session_id": "s1"}
    ).json()
    assert_envelope_valid(env)
    assert env["sql_used"] == SQL
    assert _sql_submits(cortex) == [SQL], "the stored SQL is executed, not a stored figure"
    assert env["rows"] == [{"name": "Warehouse A", "capacity_kg": 123456.0}]
    assert "123" in env["text"]


def test_an_example_that_fails_explain_is_quarantined_not_served(
    warehouse: Path, minter: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(LEARN_ENV, "1")
    _register(warehouse)
    _break_capacity_column(warehouse)
    cortex = _MarkerCortex()
    client = _live_client(warehouse, minter, monkeypatch, cortex)
    env = client.post(
        "/v1/chat/ask", json={"question": QUESTION, "space_id": FINANCE, "session_id": "s2"}
    ).json()
    assert_envelope_valid(env)
    assert SQL not in _sql_submits(cortex), "a quarantined example is never replayed"
    assert env.get("sql_used") != SQL
    assert not any(
        isinstance(r, dict) and r.get("name") == "Warehouse A" for r in env.get("rows") or []
    )
    marks = list_quarantine(warehouse, FINANCE)
    assert [m["reason"] for m in marks] == [EXPLAIN_FAILED]
    assert "capacity_kg" in str(marks[0]["detail"])
    assert _examples(warehouse, QUESTION) == []


def test_flag_off_keeps_today_s_store(warehouse: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(LEARN_ENV, raising=False)
    _register(warehouse)
    _break_capacity_column(warehouse)
    assert lookup_verified_query(
        QUESTION, space_id=FINANCE, warehouse=warehouse, dialect=SERVING_DIALECT
    ) is not None
    assert list_quarantine(warehouse, FINANCE) == []


def test_an_eval_question_s_own_example_is_excluded(
    warehouse: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(LEARN_ENV, "1")
    _register(warehouse)
    _register(warehouse, OTHER_Q, OTHER_SQL)
    with eval_exclusion(()):
        assert sorted(_examples(warehouse, QUESTION)) == sorted([QUESTION, OTHER_Q])
        assert lookup_verified_query(
        QUESTION, space_id=FINANCE, warehouse=warehouse, dialect=SERVING_DIALECT
    )
    with eval_exclusion({question_hash(QUESTION)}):
        assert _examples(warehouse, QUESTION) == [OTHER_Q]
        assert lookup_verified_query(
        QUESTION, space_id=FINANCE, warehouse=warehouse, dialect=SERVING_DIALECT
    ) is None


def test_the_hashes_file_drives_the_scored_run(
    warehouse: Path, minter: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(LEARN_ENV, "1")
    _register(warehouse)
    hashes = tmp_path / "eval_hashes.txt"
    hashes.write_text(question_hash(QUESTION) + "\n", encoding="utf-8")
    monkeypatch.setenv(EVAL_HASHES_ENV, str(hashes))
    cortex = _MarkerCortex()
    client = _live_client(warehouse, minter, monkeypatch, cortex)
    env = client.post(
        "/v1/chat/ask", json={"question": QUESTION, "space_id": FINANCE, "session_id": "s3"}
    ).json()
    assert_envelope_valid(env)
    assert env.get("sql_used") != SQL
    assert SQL not in _sql_submits(cortex)


@pytest.mark.parametrize("content", [None, "", "not-a-hash\n"])
def test_an_unusable_hashes_file_fails_closed(
    warehouse: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: str | None
) -> None:
    monkeypatch.setenv(LEARN_ENV, "1")
    _register(warehouse, OTHER_Q, OTHER_SQL)
    path = tmp_path / "hashes.txt"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    monkeypatch.setenv(EVAL_HASHES_ENV, str(path))
    assert _examples(warehouse, QUESTION) == []
    assert lookup_verified_query(
        OTHER_Q, space_id=FINANCE, warehouse=warehouse, dialect=SERVING_DIALECT
    ) is None


def test_the_leakage_report_compares_on_and_off(
    warehouse: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import importlib.util

    monkeypatch.delenv(LEARN_ENV, raising=False)
    _register(warehouse)
    _register(warehouse, OTHER_Q, OTHER_SQL)
    pack = tmp_path / "pack.yaml"
    pack.write_text(
        "spaces:\n  finance: " + FINANCE + "\nquestions:\n"
        f"  - id: q1\n    space: finance\n    question: \"{QUESTION}\"\n",
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location(
        "feedback_leakage_report", ROOT / "scripts" / "feedback_leakage_report.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = tmp_path / "leakage.json"
    hashes = tmp_path / "hashes.txt"
    code = mod.main(
        ["--pack", str(pack), "--warehouse", str(warehouse), "--out", str(out),
         "--write-hashes", str(hashes)]
    )
    report = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0
    assert report["questions"] == 1
    assert report["leakage_on"] == {"questions_with_leak": 1, "leaked_examples": 1, "replays": 1}
    assert report["leakage_off"] == {"questions_with_leak": 0, "leaked_examples": 0, "replays": 0}
    assert report["scored_run_uses"] == "leakage_off"
    assert hashes.read_text(encoding="utf-8").split() == [question_hash(QUESTION)]
    assert os.environ.get(LEARN_ENV) is None, "the report restores the flag"


def test_no_new_word_rule_site() -> None:
    import importlib
    import sys

    path = str(ROOT / "scripts" / "verify")
    if path not in sys.path:
        sys.path.insert(0, path)
    inv = importlib.import_module("rule_inventory")
    sites = inv.scan_file(
        ROOT / "packages" / "executor" / "dms_executor" / "feedback_learn.py",
        rel="packages/executor/dms_executor/feedback_learn.py",
    )
    assert sites == [], [site.display() for site in sites]

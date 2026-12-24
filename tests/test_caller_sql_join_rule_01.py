"""RULE-16-CALLER-SQL-01. SQL a Studio caller or a skill hands in runs the model-SQL checks.

``wiring.run_gated_sql`` serves the skill runner (#1044) and the workflow cards (#1045).
It used to check grants and EXPLAIN only, so a join on no verified link returned
fanned-out rows. ``model_checks=True`` now runs rule 16 and the other plain-door checks.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dms_api import wiring
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.verified_queries import run_gated_sql
from test_skill_runner_nl110 import _write_pack

OPS = "dddddddd-dddd-dddd-dddd-dddddddddddd"
FAN = "select count(*) as n from shipments a, shipments b"


def test_a_cross_join_is_refused() -> None:
    ensure_demo_warehouse()
    with pytest.raises(ValueError, match="join"):
        wiring.run_gated_sql(space_id=None, sql=FAN)


def test_a_one_table_count_still_runs() -> None:
    ensure_demo_warehouse()
    out = wiring.run_gated_sql(space_id=None, sql="select count(*) as n from shipments")
    assert out["ok"] is True and out["rows"] == [{"n": 5}]


def test_an_ungranted_read_is_still_refused() -> None:
    ensure_demo_warehouse()
    with pytest.raises(ValueError, match="ungranted"):
        wiring.run_gated_sql(space_id=None, sql="select * from query_table('suppliers')")


def test_skill_runner_does_not_verify_a_fan_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_core.skills.runner import run_skill

    db = ensure_demo_warehouse(tmp_path / "caller_sql.duckdb")
    pack = _write_pack(tmp_path)
    monkeypatch.setenv("DMS_SKILL_PACKS_DIR", str(pack))
    monkeypatch.setenv("DMS_SKILL_RUNNER_LOG_DIR", str(tmp_path / "runs"))

    def chat(_prompt: str) -> str:
        return json.dumps(
            {
                "answer_markdown": "There are 25 pairs.",
                "verified_sql": [FAN],
            }
        )

    def execute(sql: str, space_id: str) -> dict[str, object]:
        try:
            return run_gated_sql(
                sql=sql, space_id=space_id, path=db, model_checks=True
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)[:200]}

    result = run_skill(
        pack_id="pack-alpha",
        skill_id="inspect-schema",
        space_id=OPS,
        question="How many pairs?",
        schema_context="granted tables:\nshipments (shipment_id)",
        chat=chat,
        execute=execute,
    )
    assert result.verified_sql == []
    assert result.proof is False
    assert "25" not in result.answer_markdown
    assert result.steps[3].status == "failed"

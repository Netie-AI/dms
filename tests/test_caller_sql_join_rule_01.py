"""Caller and skill SQL run rule 16 before rows (hard rule 16).

``run_gated_sql`` was grant/hostile/EXPLAIN only, so a cartesian self-join
on the demo lake served 25 from five ``shipments`` rows. The generate door
already refuses that shape. The Studio caller path and the skill runner
share ``run_gated_sql``, so the join rule lives there once.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.verified_queries import run_gated_sql
from test_skill_runner_nl110 import _write_pack

OPS = "dddddddd-dddd-dddd-dddd-dddddddddddd"
ONE = "SELECT COUNT(*) AS n FROM shipments"
FAN = "select count(*) as n from shipments a, shipments b"
CHILD = (
    "SELECT l.name, SUM(s.quantity_kg) AS kg FROM shipments s "
    "JOIN locations l ON s.destination_location_id = l.location_id "
    "GROUP BY l.name"
)


def _lake(tmp_path: Path) -> Path:
    return ensure_demo_warehouse(tmp_path / "caller_sql.duckdb")


def test_cartesian_self_join_does_not_return_rows(tmp_path: Path) -> None:
    db = _lake(tmp_path)
    with pytest.raises(ValueError) as refused:
        run_gated_sql(sql=FAN, space_id=OPS, path=db)
    assert "unverified_join" in str(refused.value)
    one = run_gated_sql(sql=ONE, space_id=OPS, path=db)
    assert one["ok"] is True
    assert one["rows"] == [{"n": 5}]


def test_declared_child_to_parent_join_still_runs(tmp_path: Path) -> None:
    db = _lake(tmp_path)
    out = run_gated_sql(sql=CHILD, space_id=OPS, path=db)
    assert out["ok"] is True
    assert out["rows"]
    assert all("kg" in row for row in out["rows"])


def test_skill_runner_does_not_verify_a_fan_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_core.skills.runner import run_skill

    db = _lake(tmp_path)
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
            return run_gated_sql(sql=sql, space_id=space_id, path=db)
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

"""FM-11/FM-08: workflow recorder and replayer (DMS_WORKFLOW_RECORDER=1)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dms_executor import workflow_recorder as wr


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_WORKFLOW_RECORDER", "1")


def _full(rec: wr.WorkflowRecorder) -> None:
    rec.record("connect", {"kind": "postgres", "host": "h", "password": "hunter2"},
               step_id="c", outputs={"source": "src1"})
    rec.record("ingest", {"source": "${c.source}", "tables": ["a", "b"]}, step_id="i")
    rec.record("clean", {"dedup": True})
    rec.record("ontology", action="propose", step_id="op", outputs={"proposal": "p1"})
    rec.record("ontology", {"proposal": "${op.proposal}"}, action="approve")
    rec.record("ontology", action="serve")
    rec.record("ask", {"question": "any question"}, step_id="q")
    rec.record("ml", {"target": "col"})
    rec.record("deck", {"title": "t"})


def test_default_off_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("DMS_WORKFLOW_RECORDER", raising=False)
    assert wr.enabled() is False
    with pytest.raises(wr.WorkflowRecorderDisabled):
        wr.WorkflowRecorder()
    with pytest.raises(wr.WorkflowRecorderDisabled):
        wr.replay({}, {})
    with pytest.raises(wr.WorkflowRecorderDisabled):
        wr.load_manifest(tmp_path / "x.json")


@pytest.mark.parametrize("name", ["flow.json", "flow.yaml"])
def test_round_trip_file(on: None, tmp_path: Path, name: str) -> None:
    rec = wr.WorkflowRecorder(name="demo")
    _full(rec)
    path = rec.save(tmp_path / name)
    loaded = wr.load_manifest(path)
    assert loaded == rec.manifest()
    assert [s["stage"] for s in loaded["steps"]] == [
        "connect", "ingest", "clean", "ontology", "ontology", "ontology", "ask", "ml", "deck",
    ]
    assert [s.get("action") for s in loaded["steps"] if s["stage"] == "ontology"] == [
        "propose", "approve", "serve",
    ]


def test_secrets_never_written(on: None, tmp_path: Path) -> None:
    rec = wr.WorkflowRecorder()
    _full(rec)
    text = rec.save(tmp_path / "f.json").read_text()
    assert "hunter2" not in text
    assert "${env:PASSWORD}" in text


def test_replay_runs_in_order_with_refs_and_env(on: None) -> None:
    rec = wr.WorkflowRecorder()
    _full(rec)
    calls: list[tuple[str, dict[str, Any]]] = []

    def make(stage: str) -> Any:
        def handler(params: dict[str, Any], ctx: wr.ReplayContext) -> dict[str, Any]:
            calls.append((stage, params))
            return {"source": "S", "proposal": "P"}

        return handler

    handlers = {s: make(s) for s in wr.STAGES}
    report = wr.replay(rec.manifest(), handlers, env={"PASSWORD": "pw"})
    assert report.ok and len(report.ran) == 9
    assert [c[0] for c in calls][:3] == ["connect", "ingest", "clean"]
    assert calls[0][1]["password"] == "pw"
    assert calls[1][1]["source"] == "S"
    assert [c[1].get("action") for c in calls if c[0] == "ontology"] == [
        "propose", "approve", "serve",
    ]
    assert calls[4][1]["proposal"] == "P"


def test_replay_stops_at_failure(on: None) -> None:
    rec = wr.WorkflowRecorder()
    rec.record("connect", {}, step_id="c")
    rec.record("ingest", {}, step_id="i")
    rec.record("ask", {}, step_id="q")
    ran: list[str] = []

    def ok(p: dict[str, Any], c: wr.ReplayContext) -> int:
        ran.append("x")
        return 1

    def boom(p: dict[str, Any], c: wr.ReplayContext) -> int:
        raise RuntimeError("nope")

    report = wr.replay(rec.manifest(), {"connect": ok, "ingest": boom, "ask": ok})
    assert not report.ok and report.failed == "i" and "nope" in (report.error or "")
    assert report.ran == ["c"] and len(ran) == 1


def test_missing_handler_fails_before_any_step(on: None) -> None:
    rec = wr.WorkflowRecorder()
    rec.record("connect", {})
    rec.record("deck", {})
    seen: list[int] = []
    with pytest.raises(wr.WorkflowError, match="deck"):
        wr.replay(rec.manifest(), {"connect": lambda p, c: seen.append(1)})
    assert seen == []


def test_dry_run_calls_nothing(on: None) -> None:
    rec = wr.WorkflowRecorder()
    rec.record("connect", {})
    report = wr.replay(rec.manifest(), {"connect": lambda p, c: 1 / 0}, dry_run=True)
    assert report.ok and report.ran == ["connect-1"]


def test_order_and_ontology_rules(on: None) -> None:
    rec = wr.WorkflowRecorder()
    rec.record("ask", {})
    with pytest.raises(wr.WorkflowError):
        rec.record("connect", {})  # out of order
    with pytest.raises(wr.WorkflowError):
        rec.record("bogus", {})
    rec2 = wr.WorkflowRecorder()
    with pytest.raises(wr.WorkflowError, match="propose"):
        rec2.record("ontology", action="approve")  # approve before propose
    rec2.record("ontology", action="propose")
    with pytest.raises(wr.WorkflowError, match="approve"):
        rec2.record("ontology", action="serve")  # serve before approve
    with pytest.raises(wr.WorkflowError):
        rec2.record("ontology")  # no action
    with pytest.raises(wr.WorkflowError):
        wr.WorkflowRecorder().record("ask", {}, action="propose")


def test_unresolved_reference_is_a_step_failure(on: None) -> None:
    manifest = {
        "schema": wr.SCHEMA,
        "steps": [{"id": "a", "stage": "connect", "params": {"x": "${nope.y}"}}],
    }
    report = wr.replay(manifest, {"connect": lambda p, c: 1})
    assert not report.ok and report.failed == "a"


def test_bad_schema(on: None) -> None:
    with pytest.raises(wr.WorkflowError):
        wr.validate_manifest({"schema": "other", "steps": []})

"""SCALE-13: scale nightly workflow and gate thresholds."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(rel: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = _load("scripts/verify/scale_nightly_gate.py", "scale_nightly_gate")


def test_scale_nightly_workflow_has_schedule_dispatch_and_thresholds() -> None:
    workflow = ROOT / ".github/workflows/scale-nightly.yml"
    text = workflow.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in text
    assert "schedule:" in text
    assert "DMS_SCALE_LAKE: \"1\"" in text
    assert "DMS_SCALE_NIGHTLY_GATE: \"1\"" in text
    assert "SCALE_NIGHTLY_P95_MS_MAX" in text
    assert "scale_nightly_gate.py" in text
    assert "secrets.OPENVAULT" not in text


def test_only_the_digit_1_enables_the_nightly_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_SCALE_NIGHTLY_GATE", raising=False)
    assert gate.nightly_gate_enabled() is False
    for bad in ("true", "yes", "on", " 1", "0", ""):
        monkeypatch.setenv("DMS_SCALE_NIGHTLY_GATE", bad)
        assert gate.nightly_gate_enabled() is False
    monkeypatch.setenv("DMS_SCALE_NIGHTLY_GATE", "1")
    assert gate.nightly_gate_enabled() is True


def test_only_the_digit_1_enables_the_lake(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.lake_registry import scale_lake_enabled

    monkeypatch.delenv("DMS_SCALE_LAKE", raising=False)
    assert scale_lake_enabled() is False
    monkeypatch.setenv("DMS_SCALE_LAKE", "true")
    assert scale_lake_enabled() is False
    monkeypatch.setenv("DMS_SCALE_LAKE", "1")
    assert scale_lake_enabled() is True


def test_threshold_env_defaults() -> None:
    assert gate.DEFAULT_P95_MS == 1000.0
    assert gate.DEFAULT_P95_CONCURRENCY == 5
    assert gate.DEFAULT_RSS_BYTES == 1024**3
    assert gate.DEFAULT_ROWS == 1_000_000
    limits = gate.threshold_env()
    assert limits["p95_ms_max"] == 1000.0
    assert limits["p95_concurrency"] == 5
    assert limits["rss_bytes_max"] == 1024**3


def test_gate_fails_on_wrong_p95_and_rss() -> None:
    report = {
        "wrong": 1,
        "levels": {5: {"p95_ms": 1001.0}},
        "peak_rss_bytes": 1024**3 + 1,
    }
    limits = gate.threshold_env()
    fails = gate.check_report(report, limits)
    assert len(fails) == 3
    assert any("WRONG" in line for line in fails)
    assert any("p95" in line for line in fails)
    assert any("peak_rss" in line for line in fails)


def test_scale_nightly_gate_self_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_SCALE_NIGHTLY_GATE", "1")
    out = tmp_path / "scale_nightly.json"
    assert gate.main(["--self-check", "--out", str(out)]) == 0
    body = json.loads(out.read_text(encoding="utf-8"))
    assert body["ok"] is True
    assert body["wrong"] == 0
    assert body["levels"]["5"]["p95_ms"] < 1000.0
    assert body["peak_rss_bytes"] <= 1024**3

@pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="VmHWM is Linux /proc")
def test_scale_peak_rss_is_the_smokes_own_not_the_callers() -> None:
    """A caller holding 768 MiB (a busy pytest shard) must not count as DMS RSS.

    In-process, the report read the caller's lifetime peak, so the gate failed
    on whatever ran before it in the shard. The smoke now runs in its own
    interpreter and reads its own VmHWM.
    """
    smoke = _load("scripts/verify/scale_smoke.py", "scale_smoke_rss")
    ballast_bytes = 768 * 1024**2
    ballast = bytearray(ballast_bytes)
    ballast[:: 4096] = b"\x01" * len(range(0, ballast_bytes, 4096))  # touch every page
    report = smoke.run_isolated(200)
    assert report["wrong"] == 0
    assert set(report["levels"]) == {1, 5, 20}
    assert 0 < report["peak_rss_bytes"] < ballast_bytes
    del ballast

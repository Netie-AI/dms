"""Offline grader for the plain path and the pipeline. No live model."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "verify"))

import plain_vs_pipeline  # noqa: E402


def test_self_check() -> None:
    assert plain_vs_pipeline.self_check() == 0


def test_column_order_does_not_decide_a_match() -> None:
    assert plain_vs_pipeline.execution_match([{"b": 1, "a": "x"}], [["x", 1]])
    assert not plain_vs_pipeline.execution_match([{"a": 1}], [{"a": 2}])

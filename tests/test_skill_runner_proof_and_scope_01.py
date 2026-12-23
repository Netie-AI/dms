"""SKILL-PROOF-01: figures match a row value exactly, and history is per Space."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dms_core.skills.runner import figures_backed
from test_skill_runner_nl110 import _app, _write_pack

ROWS = [{"total": 1500, "rate": 33.3333, "loss": -5, "week": "2026-12-07", "sku": "SKU-100"}]


@pytest.mark.parametrize(
    "answer",
    [
        "The total is 150.",
        "The total is 15.",
        "The total is 500.",
        "Values 1500,20 and more.",
        "The rate is 33.34.",
        "The loss is 5.",
        "It was 100 units in week 2027.",
    ],
)
def test_a_figure_that_is_only_a_substring_is_not_backed(answer: str) -> None:
    assert figures_backed(answer, ROWS) is False


@pytest.mark.parametrize(
    "answer",
    [
        "The total is 1500.",
        "The total is 1,500.",
        "The rate is 33.33, about 33.",
        "The loss is -5.",
        "Week 2026-12-07 for SKU-100.",
    ],
)
def test_exact_values_and_rounding_to_shown_places_are_backed(answer: str) -> None:
    assert figures_backed(answer, ROWS) is True


def test_history_needs_a_space_and_its_grant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from cortex_client.gate import ComplianceDecision
    from fastapi.testclient import TestClient

    _write_pack(tmp_path)
    asked: list[tuple[str, str]] = []

    def gate(*, action: str, resource: str = "", **_: Any) -> ComplianceDecision:
        asked.append((action, resource))
        return ComplianceDecision(allowed=resource == "mine", reason="no_grant", action=action)

    app = _app(monkeypatch, tmp_path, on=True)
    monkeypatch.setattr("dms_api.routes.skill_runner.compliance_gate", gate)
    client = TestClient(app)
    assert client.get("/v1/studio/skill-runner/runs").status_code == 422
    denied = client.get("/v1/studio/skill-runner/runs", params={"space_id": "theirs"})
    assert denied.status_code == 403, denied.text
    assert "runs" not in denied.json()
    allowed = client.get("/v1/studio/skill-runner/runs", params={"space_id": "mine"})
    assert allowed.status_code == 200
    assert allowed.json() == {"runs": []}
    assert asked == [
        ("studio.skill_runner_runs", "theirs"),
        ("studio.skill_runner_runs", "mine"),
    ]

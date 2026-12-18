"""NL-110 Studio workflows: forecast action cards + one-click deck.

``DMS_STUDIO_WORKFLOWS`` is off unless it is the digit 1. Flag off, recommend
is 404. Flag on, the model writes cards from verified rows; empty evidence
abstains. No warehouse / retail / geography special case.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from cortex_client.gate import ComplianceDecision

ROOT = Path(__file__).resolve().parents[1]
FLAG = "DMS_STUDIO_WORKFLOWS"
_BANNED = (
    "warehouse",
    "retail",
    "malaysia",
    "sku",
    "supplier",
    "harborline",
    "northwind",
    "kuala",
)
_OWN = [
    ROOT / "packages/core/dms_core/studio_workflows",
    ROOT / "apps/api/dms_api/routes/studio_workflows.py",
    ROOT / "apps/ui/src/components/studio/ForecastActionPanel.tsx",
    ROOT / "apps/ui/src/components/studio/ForecastActionPanel.css",
    ROOT / "apps/ui/src/components/studio/ForecastActionPanel.test.tsx",
]


def _flag(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    if on:
        monkeypatch.setenv(FLAG, "1")
    else:
        monkeypatch.delenv(FLAG, raising=False)
    from dms_api import settings as settings_mod

    settings_mod.get_settings.cache_clear()


def _allow(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def allow(*, action: str, actor: str | None = None, **_: Any) -> ComplianceDecision:
        seen.setdefault("actions", []).append(action)
        seen["actor"] = actor
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    monkeypatch.setattr("dms_api.routes.studio_workflows.compliance_gate", allow)
    return seen


def _client(monkeypatch: pytest.MonkeyPatch, *, on: bool):
    pytest.importorskip("fastapi")
    _flag(monkeypatch, on)
    from dms_api.app import create_app
    from fastapi.testclient import TestClient

    return TestClient(create_app())


def _llm_cards() -> dict[str, Any]:
    return {
        "status": "ok",
        "cards": [
            {
                "id": "c1",
                "title": "Investigate the larger series",
                "priority": "high",
                "summary": "North is 1200 against South at 800.",
                "rationale_numbers": ["1200", "800"],
                "estimated_impact": "North at 1200 is the larger group.",
                "assumptions": ["The grouping in the verified SQL stays the same."],
                "suggested_next_step": "deck",
            },
            {
                "id": "c2",
                "title": "Confirm the smaller group",
                "priority": "medium",
                "summary": "South contributed 800.",
                "rationale_numbers": ["800"],
                "estimated_impact": "800 is the smaller verified group.",
                "assumptions": ["The 1200 and 800 readings stay comparable."],
                "suggested_next_step": "follow_up_sql",
            },
        ],
    }


def test_flag_accepts_only_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.studio_workflows.flag import enabled

    monkeypatch.delenv(FLAG, raising=False)
    assert enabled() is False
    for value in ("", "0", "true", "yes", "01"):
        monkeypatch.setenv(FLAG, value)
        assert enabled() is False
    monkeypatch.setenv(FLAG, "1")
    assert enabled() is True
    monkeypatch.setenv(FLAG, " 1 ")
    assert enabled() is True


def test_flag_off_status_is_false_and_recommend_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(monkeypatch, on=False)
    status = client.get("/v1/studio/workflows/status")
    assert status.status_code == 200
    body = status.json()
    assert body["enabled"] is False
    assert body["ml_studio"] is False
    assert body["create_docs"] is False
    posted = client.post(
        "/v1/studio/workflows/recommend",
        json={"space_id": "sp1", "question": "what next", "rows": [{"n": 1}]},
    )
    assert posted.status_code == 404
    deck = client.post("/v1/studio/create/docs/runs", json={"answers": [{"question": "q"}]})
    assert deck.status_code == 404


def test_empty_evidence_abstains_without_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[int] = []

    def boom(_messages: list[dict[str, str]]) -> str:
        called.append(1)
        raise AssertionError("model must not run on empty evidence")

    from dms_core.studio_workflows.recommend import recommend

    out = recommend(question="what should I do?", rows=[], complete=boom)
    assert out["status"] == "insufficient_evidence"
    assert out["cards"] == []
    assert called == []


def test_grounded_cards_from_mocked_llm() -> None:
    from dms_core.studio_workflows.recommend import recommend

    rows = [{"region": "North", "amount": 1200}, {"region": "South", "amount": 800}]
    payload = _llm_cards()
    out = recommend(
        question="what should I do with these groups?",
        verified_sql="SELECT region, SUM(amount) AS amount FROM t GROUP BY region",
        columns=["region", "amount"],
        rows=rows,
        complete=lambda _messages: json.dumps(payload),
    )
    assert out["status"] == "ok"
    assert len(out["cards"]) == 2
    assert out["cards"][0]["priority"] == "high"
    assert "1200" in out["cards"][0]["rationale_numbers"]
    assert out["cards"][1]["suggested_next_step"] == "follow_up_sql"


def test_invented_number_is_dropped() -> None:
    from dms_core.studio_workflows.recommend import recommend

    def complete(_messages: list[dict[str, str]]) -> str:
        return json.dumps(
            {
                "status": "ok",
                "cards": [
                    {
                        "id": "bad",
                        "title": "Invent a figure",
                        "priority": "high",
                        "summary": "Claim 99999 which is not in the rows.",
                        "rationale_numbers": ["99999"],
                        "estimated_impact": "99999 extra.",
                        "assumptions": [],
                        "suggested_next_step": "deck",
                    },
                    {
                        "id": "ok",
                        "title": "Stay on 12",
                        "priority": "medium",
                        "summary": "The verified reading is 12.",
                        "rationale_numbers": ["12"],
                        "estimated_impact": "12 is the only figure.",
                        "assumptions": [],
                        "suggested_next_step": "follow_up_sql",
                    },
                ],
            }
        )

    out = recommend(question="next step?", rows=[{"value": 12}], complete=complete)
    assert out["status"] == "ok"
    assert [card["id"] for card in out["cards"]] == ["ok"]


def test_flag_on_recommend_uses_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch)

    def _complete(_messages: list[dict[str, str]]) -> str:
        return json.dumps(_llm_cards())

    import importlib

    recommend_mod = importlib.import_module("dms_core.studio_workflows.recommend")
    monkeypatch.setattr(recommend_mod, "default_complete", _complete)
    client = _client(monkeypatch, on=True)
    status = client.get("/v1/studio/workflows/status")
    assert status.status_code == 200
    assert status.json()["enabled"] is True
    posted = client.post(
        "/v1/studio/workflows/recommend",
        json={
            "space_id": "sp1",
            "question": "what should I do with these groups?",
            "verified_sql": "SELECT region, SUM(amount) AS amount FROM t GROUP BY region",
            "columns": ["region", "amount"],
            "rows": [{"region": "North", "amount": 1200}, {"region": "South", "amount": 800}],
        },
    )
    assert posted.status_code == 200
    body = posted.json()
    assert body["status"] == "ok"
    assert 2 <= len(body["cards"]) <= 5
    assert body["cards"][0]["title"]


def test_deck_plan_without_model(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch)
    client = _client(monkeypatch, on=True)
    posted = client.post(
        "/v1/studio/create/docs/runs",
        json={
            "answers": [
                {
                    "question": "totals by group",
                    "text": "North was 1200. South was 800.",
                    "sql": "SELECT region, SUM(amount) AS amount FROM t GROUP BY region",
                    "rows": [
                        {"region": "North", "amount": 1200},
                        {"region": "South", "amount": 800},
                    ],
                }
            ],
            "action_cards": [
                {
                    "id": "c1",
                    "title": "Investigate the larger series",
                    "priority": "high",
                    "summary": "North is 1200 against South at 800.",
                    "rationale_numbers": ["1200"],
                    "estimated_impact": "A 400 gap.",
                    "assumptions": [],
                    "suggested_next_step": "deck",
                }
            ],
            "generate": False,
        },
    )
    assert posted.status_code == 200
    body = posted.json()
    assert body["run_id"]
    labels = [row["label"] for row in body["stages"]]
    assert labels == ["Outline", "Data Verify", "Slide Render"]
    kinds = {row["kind"] for row in body["artifacts"]}
    assert "web" in kinds
    web = next(row for row in body["artifacts"] if row["kind"] == "web")
    got = client.get(web["href"].replace("/api", "", 1))
    assert got.status_code == 200
    assert b"Board deck" in got.content or b"Investigate" in got.content


def test_new_files_have_no_domain_hardcoding() -> None:
    hits: list[str] = []
    files: list[Path] = []
    for path in _OWN:
        if path.is_dir():
            files.extend(sorted(path.glob("*.py")))
        elif path.exists():
            files.append(path)
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8").lower()
        for word in _BANNED:
            if word in text:
                hits.append(f"{path.relative_to(ROOT)}:{word}")
    assert hits == []


def test_route_module_stays_off_executor() -> None:
    text = (ROOT / "apps/api/dms_api/routes/studio_workflows.py").read_text(encoding="utf-8")
    assert "dms_executor" not in text
    assert "CortexOS" not in text

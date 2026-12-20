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


def _executed_rows() -> list[dict[str, Any]]:
    return [{"region": "North", "amount": 1200}, {"region": "South", "amount": 800}]


def _bind_sql(
    monkeypatch: pytest.MonkeyPatch,
    rows: list[dict[str, Any]] | None = None,
    *,
    error: str | None = None,
) -> dict[str, Any]:
    seen: dict[str, Any] = {"calls": []}

    def run(*, space_id: str, sql: str) -> dict[str, Any]:
        seen["calls"].append({"space_id": space_id, "sql": sql})
        if error:
            raise ValueError(error)
        return {"ok": True, "rows": list(rows if rows is not None else _executed_rows())}

    monkeypatch.setattr("dms_api.routes.studio_workflows.execute_space_sql", run)
    return seen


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


def test_client_summary_is_not_allowed_evidence() -> None:
    from dms_core.studio_workflows.recommend import recommend

    def complete(_messages: list[dict[str, str]]) -> str:
        return json.dumps(
            {
                "status": "ok",
                "cards": [
                    {
                        "id": "invented",
                        "title": "Cite the summary",
                        "priority": "high",
                        "summary": "The summary claimed 12345.",
                        "rationale_numbers": ["12345"],
                        "estimated_impact": "12345 extra.",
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

    out = recommend(
        question="next step?",
        rows=[{"value": 12}],
        forecast_summary="invented 12345",
        verified_sql="SELECT 99999 AS n",
        complete=complete,
    )
    assert out["status"] == "ok"
    assert [card["id"] for card in out["cards"]] == ["ok"]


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
    bound = _bind_sql(monkeypatch)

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
    assert body["evidence"]["rows"] == _executed_rows()
    assert bound["calls"]
    assert bound["calls"][0]["space_id"] == "sp1"


def test_client_invented_rows_are_not_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch)
    _bind_sql(monkeypatch, [{"n": 12}])

    def complete(_messages: list[dict[str, str]]) -> str:
        return json.dumps(
            {
                "status": "ok",
                "cards": [
                    {
                        "id": "from-client",
                        "title": "Cite the client payload",
                        "priority": "high",
                        "summary": "Client sent 99999 and invented 12345.",
                        "rationale_numbers": ["99999", "12345"],
                        "estimated_impact": "99999 extra.",
                        "assumptions": [],
                        "suggested_next_step": "deck",
                    },
                    {
                        "id": "from-rows",
                        "title": "Cite the executed row",
                        "priority": "medium",
                        "summary": "The executed reading is 12.",
                        "rationale_numbers": ["12"],
                        "estimated_impact": "12 is the executed figure.",
                        "assumptions": [],
                        "suggested_next_step": "follow_up_sql",
                    },
                ],
            }
        )

    import importlib

    recommend_mod = importlib.import_module("dms_core.studio_workflows.recommend")
    monkeypatch.setattr(recommend_mod, "default_complete", complete)
    client = _client(monkeypatch, on=True)
    posted = client.post(
        "/v1/studio/workflows/recommend",
        json={
            "space_id": "sp1",
            "question": "what next?",
            "verified_sql": "SELECT n FROM t",
            "forecast_summary": "invented 12345",
            "rows": [{"n": 99999}],
        },
    )
    assert posted.status_code == 200
    body = posted.json()
    assert body["status"] == "ok"
    assert [card["id"] for card in body["cards"]] == ["from-rows"]


def test_client_rows_without_sql_abstain(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch)
    called: list[int] = []

    def boom(_messages: list[dict[str, str]]) -> str:
        called.append(1)
        raise AssertionError("model must not run without executed rows")

    import importlib

    recommend_mod = importlib.import_module("dms_core.studio_workflows.recommend")
    monkeypatch.setattr(recommend_mod, "default_complete", boom)
    client = _client(monkeypatch, on=True)
    posted = client.post(
        "/v1/studio/workflows/recommend",
        json={
            "space_id": "sp1",
            "question": "what next?",
            "forecast_summary": "invented 12345",
            "rows": [{"n": 99999}],
        },
    )
    assert posted.status_code == 200
    body = posted.json()
    assert body["status"] == "insufficient_evidence"
    assert body["cards"] == []
    assert called == []


def test_ungranted_sql_abstains(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch)
    _bind_sql(monkeypatch, error="ungranted_table")
    client = _client(monkeypatch, on=True)
    posted = client.post(
        "/v1/studio/workflows/recommend",
        json={
            "space_id": "sp1",
            "question": "what next?",
            "verified_sql": "SELECT n FROM secret",
            "rows": [{"n": 12}],
        },
    )
    assert posted.status_code == 200
    body = posted.json()
    assert body["status"] == "insufficient_evidence"
    assert body["reason"] == "ungranted_table"
    assert body["cards"] == []


def test_deck_plan_without_model(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch)
    bound = _bind_sql(monkeypatch)
    client = _client(monkeypatch, on=True)
    posted = client.post(
        "/v1/studio/create/docs/runs",
        json={
            "space_id": "sp1",
            "answers": [
                {
                    "question": "totals by group",
                    "text": "North was 1200. South was 800.",
                    "sql": "SELECT region, SUM(amount) AS amount FROM t GROUP BY region",
                    "space_id": "sp1",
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
                    "estimated_impact": "North at 1200 is the larger group.",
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
    assert [row["status"] for row in body["stages"]][:2] == ["done", "done"]
    kinds = {row["kind"] for row in body["artifacts"]}
    assert "web" in kinds
    web = next(row for row in body["artifacts"] if row["kind"] == "web")
    got = client.get(web["href"].replace("/api", "", 1))
    assert got.status_code == 200
    assert b"Board deck" in got.content or b"Investigate" in got.content
    assert bound["calls"]


def test_deck_drops_ungrounded_action_cards(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch)
    _bind_sql(monkeypatch)
    client = _client(monkeypatch, on=True)
    posted = client.post(
        "/v1/studio/create/docs/runs",
        json={
            "space_id": "sp1",
            "answers": [
                {
                    "question": "totals by group",
                    "text": "North was 1200. South was 800.",
                    "sql": "SELECT region, SUM(amount) AS amount FROM t GROUP BY region",
                    "space_id": "sp1",
                    "rows": [{"region": "North", "amount": 1200}],
                }
            ],
            "action_cards": [
                {
                    "id": "gap",
                    "title": "Invent a gap",
                    "priority": "high",
                    "summary": "Claim a 400 gap that is not in the rows.",
                    "rationale_numbers": ["400"],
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
    web = next(row for row in body["artifacts"] if row["kind"] == "web")
    got = client.get(web["href"].replace("/api", "", 1))
    assert got.status_code == 200
    assert b"A 400 gap" not in got.content
    assert b"Invent a gap" not in got.content


def test_deck_without_sql_is_400(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch)
    _bind_sql(monkeypatch)
    client = _client(monkeypatch, on=True)
    posted = client.post(
        "/v1/studio/create/docs/runs",
        json={
            "space_id": "sp1",
            "answers": [
                {
                    "question": "totals",
                    "text": "invented 12345",
                    "rows": [{"n": 99999}],
                }
            ],
            "generate": False,
        },
    )
    assert posted.status_code == 400
    assert posted.json()["detail"] == "insufficient_evidence"


def test_deck_generate_uses_caller_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow(monkeypatch)
    _bind_sql(monkeypatch)
    seen: dict[str, Any] = {}

    def fake_produce(run: dict[str, Any], *, api_key: str, transport: Any = None) -> dict[str, Any]:
        seen["api_key"] = api_key
        seen["transport"] = transport
        return {
            "run_id": run.get("run_id") or "deck-key",
            "generated": True,
            "stopped": None,
            "sections": [],
            "spend": {},
            "versions": [],
        }

    monkeypatch.setattr("create_docs.harness.produce", fake_produce)
    client = _client(monkeypatch, on=True)
    posted = client.post(
        "/v1/studio/create/docs/runs",
        json={
            "space_id": "sp1",
            "answers": [
                {
                    "question": "totals by group",
                    "text": "North was 1200.",
                    "sql": "SELECT region, SUM(amount) AS amount FROM t GROUP BY region",
                    "space_id": "sp1",
                    "rows": [{"region": "North", "amount": 1200}],
                }
            ],
            "generate": True,
        },
        headers={"x-openvault-key": "ov_testkey123"},
    )
    assert posted.status_code == 200
    assert seen["api_key"] == "ov_testkey123"
    assert seen["api_key"] != "ov_direct"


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

"""DMS_ONTO_READINESS. Default off. Dataset-agnostic scorecard, rank, SQL, interchange.

NL-111 complementary ontology reliability. Not PASS.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from dms_core.onto_readiness.flag import FLAG, is_onto_readiness_enabled
from dms_core.onto_readiness.interchange import export_snapshot, import_snapshot
from dms_core.onto_readiness.metric_contract import MetricContractRegistry, validate_metric_contract
from dms_core.onto_readiness.models import (
    AuthorityEntry,
    AuthorityLevel,
    BusinessConcept,
    Cardinality,
    ColumnSnapshot,
    InterchangeFormat,
    MetricContract,
    Relationship,
    SloMeta,
    SpaceSnapshot,
    TableSnapshot,
    VerifiedQuery,
)
from dms_core.onto_readiness.ontorank import rank_entries
from dms_core.onto_readiness.planner import (
    PROVIDER_CURSOR,
    PROVIDER_NAS,
    PROVIDER_OFFLINE,
    SYSTEM_PROMPT,
    plan_actions,
    select_provider,
)
from dms_core.onto_readiness.scorer import assess_space
from dms_core.onto_readiness.sql_verifier import verify_sql

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packages/core/dms_core/onto_readiness"
_DOMAIN_MARKERS = (
    "northwind",
    "harborline",
    "shopify",
    "snowflake",
    "databricks",
    "salesforce",
    "sku-beta",
    "kuala lumpur",
)


def _col(name: str, typ: str | None = "VARCHAR", *, desc: str | None = None) -> ColumnSnapshot:
    samples = ["a"] if desc else []
    return ColumnSnapshot(name=name, data_type=typ, description=desc, sample_values=samples)


def _table(
    name: str,
    columns: list[ColumnSnapshot],
    *,
    key: list[str] | None = None,
    desc: str | None = None,
) -> TableSnapshot:
    return TableSnapshot(
        name=name,
        columns=columns,
        primary_key=key or [],
        grain=key or [],
        description=desc,
    )


def _rel(src: str, dst: str, src_col: str, dst_col: str) -> Relationship:
    return Relationship(
        from_table=src,
        from_columns=[src_col],
        to_table=dst,
        to_columns=[dst_col],
        cardinality=Cardinality.one_many,
        verified=True,
        authority=AuthorityLevel.steward_approved,
    )


def space_star() -> SpaceSnapshot:
    """Multi-table fact/dimension Space (structurally rich)."""
    fact = _table(
        "fact_event",
        [
            _col("event_id", "BIGINT", desc="row identity"),
            _col("entity_id", "BIGINT", desc="dimension key"),
            _col("item_id", "BIGINT", desc="item key"),
            _col("amount", "DECIMAL", desc="additive measure"),
            _col("event_day", "DATE", desc="grain day"),
        ],
        key=["event_id"],
        desc="additive events",
    )
    entity = _table(
        "dim_entity",
        [
            _col("entity_id", "BIGINT", desc="identity"),
            _col("entity_name", "VARCHAR", desc="display name"),
            _col("segment", "VARCHAR", desc="allowed dimension"),
        ],
        key=["entity_id"],
        desc="entity dimension",
    )
    item = _table(
        "dim_item",
        [
            _col("item_id", "BIGINT", desc="identity"),
            _col("item_name", "VARCHAR", desc="display name"),
        ],
        key=["item_id"],
        desc="item dimension",
    )
    loc = _table(
        "dim_place",
        [
            _col("place_id", "BIGINT", desc="identity"),
            _col("place_name", "VARCHAR", desc="display name"),
        ],
        key=["place_id"],
        desc="place dimension",
    )
    return SpaceSnapshot(
        space_id="space_star",
        tables=[fact, entity, item, loc],
        relationships=[
            _rel("dim_entity", "fact_event", "entity_id", "entity_id"),
            _rel("dim_item", "fact_event", "item_id", "item_id"),
            Relationship(
                from_table="fact_event",
                from_columns=["place_id"],
                to_table="dim_place",
                to_columns=["place_id"],
                cardinality=Cardinality.many_one,
                verified=True,
                authority=AuthorityLevel.steward_approved,
            ),
        ],
        concepts=[
            BusinessConcept(
                term="additive_amount",
                definition="Sum of event amount at event grain",
                aliases=["amount"],
                authority=AuthorityLevel.certified,
                owner="steward",
                related_tables=["fact_event"],
            )
        ],
        metrics=[
            MetricContract(
                name="amount_sum",
                formula="SUM(amount)",
                grain=["event_id"],
                allowed_dimensions=["entity_id", "item_id", "event_day", "segment"],
                owner="steward",
                verification_sql="SELECT SUM(amount) FROM fact_event",
                slo=SloMeta(freshness="PT24H", completeness=0.99),
                authority=AuthorityLevel.certified,
                description="additive sum",
                unit="1",
            )
        ],
        verified_queries=[
            VerifiedQuery(id="vq1", sql="SELECT SUM(amount) FROM fact_event"),
            VerifiedQuery(
                id="vq2",
                sql="SELECT entity_id, SUM(amount) FROM fact_event GROUP BY entity_id",
            ),
            VerifiedQuery(
                id="vq3",
                sql="SELECT event_day, SUM(amount) FROM fact_event GROUP BY event_day",
            ),
        ],
    )


def space_ledger() -> SpaceSnapshot:
    """Ledger-style Space: grain declared, some descriptions missing."""
    accounts = _table(
        "account",
        [
            _col("account_id", "BIGINT", desc="identity"),
            _col("plan_id", "VARCHAR"),
            _col("opened_at", "TIMESTAMP", desc="open time"),
        ],
        key=["account_id"],
        desc="account grain",
    )
    entries = _table(
        "ledger_entry",
        [
            _col("entry_id", "BIGINT", desc="identity"),
            _col("account_id", "BIGINT"),
            _col("qty", "DECIMAL", desc="signed qty"),
            _col("entry_day", "DATE"),
        ],
        key=["entry_id"],
    )
    plans = _table(
        "plan",
        [_col("plan_id", "VARCHAR", desc="identity"), _col("plan_name", "VARCHAR")],
        key=["plan_id"],
        desc="plan",
    )
    return SpaceSnapshot(
        space_id="space_ledger",
        tables=[accounts, entries, plans],
        relationships=[
            _rel("account", "ledger_entry", "account_id", "account_id"),
            Relationship(
                from_table="ledger_entry",
                from_columns=["plan_id"],
                to_table="plan",
                to_columns=["plan_id"],
                cardinality=Cardinality.many_one,
                verified=False,
                authority=AuthorityLevel.inferred,
            ),
        ],
        concepts=[
            BusinessConcept(
                term="signed_qty",
                definition="Ledger quantity",
                authority=AuthorityLevel.steward_approved,
                owner="steward",
            )
        ],
        metrics=[
            MetricContract(
                name="qty_sum",
                formula="SUM(qty)",
                grain=["account_id"],
                allowed_dimensions=["account_id", "plan_id", "entry_day"],
                owner="steward",
                verification_sql=(
                    "SELECT account_id, SUM(qty) FROM ledger_entry GROUP BY account_id"
                ),
                authority=AuthorityLevel.steward_approved,
            )
        ],
        verified_queries=[VerifiedQuery(id="vq1", sql="SELECT SUM(qty) FROM ledger_entry")],
    )


def space_files() -> SpaceSnapshot:
    """Unannotated file-shaped tables. Optional signals absent."""
    return SpaceSnapshot(
        space_id="space_files",
        tables=[
            TableSnapshot(
                name="file_one",
                columns=[
                    ColumnSnapshot(name="col_a"),
                    ColumnSnapshot(name="col_b"),
                    ColumnSnapshot(name="col_c"),
                ],
                source_kind="csv",
            ),
            TableSnapshot(
                name="file_two",
                columns=[ColumnSnapshot(name="col_a"), ColumnSnapshot(name="col_d")],
                source_kind="xlsx",
            ),
        ],
    )


def test_flag_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    assert is_onto_readiness_enabled() is False
    for value in ("", "0", "false", "FALSE", "true", "TRUE", "no", "01", "1 ", "yes"):
        monkeypatch.setenv(FLAG, value)
        assert is_onto_readiness_enabled() is False
    monkeypatch.setenv(FLAG, "1")
    assert is_onto_readiness_enabled() is True


def test_package_is_dataset_agnostic() -> None:
    for path in PKG.glob("*.py"):
        text = path.read_text(encoding="utf-8").lower()
        for marker in _DOMAIN_MARKERS:
            assert marker not in text, f"{path.name} hard-codes {marker}"


def test_seven_pillar_scorecard_three_shapes() -> None:
    rich = assess_space(space_star())
    ledger = assess_space(space_ledger())
    messy = assess_space(space_files())
    assert len(rich.pillars) == 7
    assert 0 <= messy.score <= rich.score <= 100
    assert 0 <= ledger.score <= 100
    assert rich.maturity_band.value in {"managed", "optimized"}
    assert rich.score >= 60
    assert ledger.score >= 40
    assert messy.score < 40
    assert messy.degraded is True
    assert messy.maturity_band.value in {"nascent", "emerging"}
    assert any(p.available is False for p in messy.pillars)
    for report in (rich, ledger, messy):
        names = [p.pillar.value for p in report.pillars]
        assert names == [
            "schema_coverage",
            "semantic_descriptions",
            "identity_grain",
            "join_graph",
            "metric_contracts",
            "authority_glossary",
            "verification_evidence",
        ]
        for pillar in report.pillars:
            assert 0 <= pillar.score <= 100
            assert isinstance(pillar.signals, list)
            assert isinstance(pillar.gaps, list)


def test_graceful_degradation_empty_snapshot() -> None:
    report = assess_space(SpaceSnapshot(space_id="empty"))
    assert report.score == 0
    assert report.degraded is True
    assert report.missing_signals
    assert report.maturity_band.value == "nascent"


def test_ontorank_certified_outranks_auto_learned() -> None:
    report = rank_entries(
        [
            AuthorityEntry(
                term="net_qty",
                definition="learned guess",
                formula="SUM(guess)",
                authority=AuthorityLevel.auto_learned,
                source="profile",
            ),
            AuthorityEntry(
                term="net_qty",
                definition="governed definition",
                formula="SUM(qty)",
                authority=AuthorityLevel.certified,
                source="steward",
            ),
            AuthorityEntry(
                term="other_term",
                definition="inferred",
                authority=AuthorityLevel.inferred,
            ),
        ]
    )
    winners = {item.term: item for item in report.winners}
    assert winners["net_qty"].authority is AuthorityLevel.certified
    assert winners["net_qty"].formula == "SUM(qty)"
    assert report.ranked[0].authority is AuthorityLevel.certified
    assert any(item.reason.startswith("conflicting_formula") for item in report.conflicts)
    clash = next(item for item in report.conflicts if item.term == "net_qty")
    assert "SUM(qty)" in clash.formulas
    assert "SUM(guess)" in clash.formulas


def test_metric_contract_registry_json(tmp_path: Path) -> None:
    contract = MetricContract(
        name="qty_sum",
        formula="SUM(qty)",
        grain=["account_id"],
        allowed_dimensions=["account_id", "plan_id"],
        owner="steward",
        verification_sql="SELECT SUM(qty) FROM ledger_entry",
        slo=SloMeta(completeness=0.95),
        authority=AuthorityLevel.certified,
    )
    assert validate_metric_contract(contract) == []
    bad = contract.model_copy(update={"grain": [], "verification_sql": "DELETE FROM t"})
    codes = {item["code"] for item in validate_metric_contract(bad)}
    assert "missing" in codes
    assert "not_select" in codes
    registry = MetricContractRegistry()
    assert registry.put(contract) == []
    path = tmp_path / "contracts.json"
    registry.save_json(path)
    loaded = MetricContractRegistry()
    assert loaded.load_json(path) == []
    got = loaded.get("qty_sum")
    assert got is not None
    assert got.formula == "SUM(qty)"
    assert got.grain == ["account_id"]


def _fanout_snapshot() -> SpaceSnapshot:
    return SpaceSnapshot(
        space_id="fanout",
        tables=[
            _table(
                "parent",
                [_col("id", "BIGINT"), _col("score", "DECIMAL")],
                key=["id"],
            ),
            _table(
                "child",
                [_col("id", "BIGINT"), _col("parent_id", "BIGINT"), _col("amount", "DECIMAL")],
                key=["id"],
            ),
        ],
        relationships=[
            Relationship(
                from_table="parent",
                from_columns=["id"],
                to_table="child",
                to_columns=["parent_id"],
                cardinality=Cardinality.one_many,
                verified=True,
            )
        ],
        metrics=[
            MetricContract(
                name="amount_sum",
                formula="SUM(amount)",
                grain=["parent_id"],
                allowed_dimensions=["parent_id", "id"],
                authority=AuthorityLevel.certified,
            )
        ],
    )


def test_sql_verifier_fanout_and_grain() -> None:
    snap = _fanout_snapshot()
    bad = verify_sql(
        "SELECT SUM(parent.score) FROM parent JOIN child ON parent.id = child.parent_id",
        snap,
    )
    assert bad.ok is False
    assert any(item.code == "fanout" for item in bad.diagnostics)

    good = verify_sql(
        "SELECT parent.id, SUM(child.amount) FROM parent "
        "JOIN child ON parent.id = child.parent_id GROUP BY parent.id",
        snap,
        metric_names=["amount_sum"],
    )
    assert good.ok is True
    assert not any(item.severity.value == "error" for item in good.diagnostics)

    grain = verify_sql(
        "SELECT region, SUM(child.amount) FROM parent "
        "JOIN child ON parent.id = child.parent_id GROUP BY region",
        snap,
        metric_names=["amount_sum"],
    )
    assert grain.ok is False
    assert any(item.code == "grain_mismatch" for item in grain.diagnostics)

    undeclared = verify_sql(
        "SELECT SUM(child.amount) FROM parent "
        "JOIN child ON parent.id = child.parent_id "
        "JOIN other ON other.id = parent.id",
        snap,
    )
    assert undeclared.ok is False
    assert any(item.code == "undeclared_join" for item in undeclared.diagnostics)


def test_interchange_round_trip() -> None:
    original = space_star()
    for fmt in (
        InterchangeFormat.jsonld,
        InterchangeFormat.turtle,
        InterchangeFormat.odcs_json,
        InterchangeFormat.odcs_yaml,
    ):
        payload = export_snapshot(original, fmt)
        loaded = import_snapshot(payload, fmt)
        assert loaded.space_id == original.space_id
        assert [c.term for c in loaded.concepts] == [c.term for c in original.concepts]
        assert [c.definition for c in loaded.concepts] == [c.definition for c in original.concepts]
        assert [m.name for m in loaded.metrics] == [m.name for m in original.metrics]
        assert [m.formula for m in loaded.metrics] == [m.formula for m in original.metrics]
        assert [m.grain for m in loaded.metrics] == [m.grain for m in original.metrics]
        got_rel = {(r.from_table, r.to_table, r.cardinality.value) for r in loaded.relationships}
        want_rel = {(r.from_table, r.to_table, r.cardinality.value) for r in original.relationships}
        assert got_rel == want_rel


def _clear_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "DMS_LLM_DIRECT",
        "CLAUDE_SHIM_URL",
        "CLAUDE_SHIM_CMD",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_API_URL",
        "CURSOR_SHIM_URL",
        "CURSOR_SHIM_CMD",
        "OPENVAULT_URL",
    ):
        monkeypatch.delenv(name, raising=False)


def test_planner_offline_and_provider_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    assert "do not invent" in SYSTEM_PROMPT.lower()
    for marker in _DOMAIN_MARKERS:
        assert marker not in SYSTEM_PROMPT.lower()
    primary, route, fallbacks = select_provider()
    assert primary == PROVIDER_OFFLINE
    assert route == "offline"
    assert fallbacks == []

    report = assess_space(space_files())
    plan = plan_actions(report)
    assert plan.provider == PROVIDER_OFFLINE
    assert plan.fallback_used is False
    assert plan.steps
    assert plan.provenance.get("openvault_required") is False
    report_gaps = {gap for pillar in report.pillars for gap in pillar.gaps}
    for step in plan.steps:
        assert step.action == ""
        for code in step.why.split(","):
            assert code in report_gaps

    monkeypatch.setenv("DMS_LLM_DIRECT", "1")
    monkeypatch.setenv("CLAUDE_SHIM_URL", "http://127.0.0.1:9/shim")
    monkeypatch.delenv("OPENVAULT_URL", raising=False)
    primary, route, fallbacks = select_provider()
    assert primary == PROVIDER_NAS
    assert "OPENVAULT" not in route
    assert PROVIDER_OFFLINE in fallbacks

    calls: list[tuple[str, str]] = []

    def complete(prompt: str, provider: str) -> str:
        calls.append((provider, prompt[:40]))
        assert "<report>" in prompt
        for marker in _DOMAIN_MARKERS:
            assert marker not in prompt.split("<report>")[0].lower()
        return json.dumps(
            {
                "steps": [
                    {
                        "id": "s1",
                        "priority": 1,
                        "pillar": "join_graph",
                        "action": "Declare verified join paths",
                        "why": "joins_unverified",
                        "depends_on": [],
                    }
                ]
            }
        )

    planned = plan_actions(report, complete=complete)
    assert planned.provider == PROVIDER_NAS
    assert planned.model == "sonnet"
    assert planned.fallback_used is False
    assert calls[0][0] == PROVIDER_NAS
    assert planned.steps[0].action == "Declare verified join paths"

    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-secret-test-key")
    primary, route, _fb = select_provider()
    assert primary == PROVIDER_OFFLINE
    planner_src = (PKG / "planner.py").read_text(encoding="utf-8")
    assert "ANTHROPIC_API_KEY" not in planner_src
    assert "api_key" not in planner_src

    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("CURSOR_SHIM_URL", "http://127.0.0.1:9/cursor")
    primary, route, _fb = select_provider()
    assert primary == PROVIDER_CURSOR


def test_planner_http_and_cli_transports(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("DMS_LLM_DIRECT", "1")
    monkeypatch.setenv("CLAUDE_SHIM_URL", "http://shim.example/v1")
    report = assess_space(space_files())
    seen: dict[str, Any] = {}

    def fake_post_chat(body: dict[str, Any], *, egress: object, **kwargs: object) -> dict[str, Any]:
        seen["body"] = body
        seen["egress"] = egress
        seen["url"] = kwargs.get("url")
        seen["auth"] = kwargs.get("auth")
        return {
            "text": json.dumps(
                {
                    "steps": [
                        {
                            "id": "s1",
                            "priority": 1,
                            "pillar": "identity_grain",
                            "action": "Declare grain",
                            "why": "grain_undeclared",
                            "depends_on": [],
                        }
                    ]
                }
            )
        }

    monkeypatch.setattr("dms_core.onto_readiness.planner.post_chat", fake_post_chat)
    plan = plan_actions(report)
    assert plan.provider == PROVIDER_NAS
    assert seen["url"] == "http://shim.example/v1"
    assert seen["auth"] is False
    assert seen["body"]["role"] == "reason"
    assert "<report>" in str(seen["body"])

    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("CURSOR_SHIM_CMD", "cursor-agent -p")
    seen.clear()

    def fake_cli_chat(body: dict[str, Any], *, egress: object, **kwargs: object) -> dict[str, Any]:
        del body, egress, kwargs
        return {
            "text": json.dumps(
                {
                    "steps": [
                        {
                            "id": "s1",
                            "priority": 1,
                            "pillar": "schema_coverage",
                            "action": "Add types",
                            "why": "columns_untyped",
                            "depends_on": [],
                        }
                    ]
                }
            )
        }

    monkeypatch.setattr("dms_core.onto_readiness.planner.post_chat", fake_cli_chat)
    cli_plan = plan_actions(report)
    assert cli_plan.provider == PROVIDER_CURSOR
    assert cli_plan.steps[0].why == "columns_untyped"


def test_planner_falls_back_when_primary_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("DMS_LLM_DIRECT", "1")
    monkeypatch.setenv("CLAUDE_SHIM_URL", "http://shim.example/v1")
    monkeypatch.setenv("CURSOR_SHIM_URL", "http://127.0.0.1:9/cursor")
    report = assess_space(space_files())

    def complete(prompt: str, provider: str) -> str:
        del prompt
        if provider == PROVIDER_NAS:
            raise RuntimeError("shim_down")
        return json.dumps(
            {
                "steps": [
                    {
                        "id": "s1",
                        "priority": 1,
                        "pillar": "metric_contracts",
                        "action": "Declare metric contracts",
                        "why": "metrics_missing",
                        "depends_on": [],
                    }
                ]
            }
        )

    plan = plan_actions(report, complete=complete)
    assert plan.provider == PROVIDER_CURSOR
    assert plan.fallback_used is True
    assert PROVIDER_NAS in plan.attempts
    assert PROVIDER_CURSOR in plan.attempts


def test_flag_off_routes_404(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    get_settings.cache_clear()
    client = TestClient(create_app())
    empty_report = {
        "space_id": "x",
        "score": 0,
        "maturity_band": "nascent",
        "pillars": [],
        "generated_at": "2026-01-01T00:00:00Z",
    }
    payloads = {
        "/api/onto-readiness/assess": {"snapshot": {"space_id": "x"}},
        "/api/onto-readiness/rank": {"entries": [{"term": "t", "authority": "inferred"}]},
        "/api/onto-readiness/verify-sql": {"sql": "SELECT 1", "snapshot": {"space_id": "x"}},
        "/api/onto-readiness/plan": {"report": empty_report},
        "/api/onto-readiness/export": {"snapshot": {"space_id": "x"}, "format": "jsonld"},
        "/api/onto-readiness/import": {"payload": "{}", "format": "jsonld"},
    }
    for path, body in payloads.items():
        response = client.post(path, json=body)
        assert response.status_code == 404, (path, response.status_code, response.text)
        assert response.json()["detail"] == "onto_readiness_disabled"


def test_flag_on_assess_and_rank_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLAG, "1")
    from cortex_client.gate import ComplianceDecision
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    def allow(*, action: str, actor: str | None = None, **_kwargs: object) -> ComplianceDecision:
        del actor
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    get_settings.cache_clear()
    monkeypatch.setattr("dms_api.routes.onto_readiness.compliance_gate", allow)
    client = TestClient(create_app())
    assessed = client.post(
        "/api/onto-readiness/assess",
        json={"snapshot": space_star().model_dump(mode="json")},
    )
    assert assessed.status_code == 200, assessed.text
    payload = assessed.json()
    assert payload["score"] >= 60
    assert len(payload["pillars"]) == 7
    ranked = client.post(
        "/api/onto-readiness/rank",
        json={
            "entries": [
                {
                    "term": "net_qty",
                    "definition": "learned",
                    "formula": "SUM(guess)",
                    "authority": "auto_learned",
                },
                {
                    "term": "net_qty",
                    "definition": "governed",
                    "formula": "SUM(qty)",
                    "authority": "certified",
                },
            ]
        },
    )
    assert ranked.status_code == 200, ranked.text
    assert ranked.json()["winners"][0]["authority"] == "certified"
    verified = client.post(
        "/api/onto-readiness/verify-sql",
        json={
            "sql": "SELECT parent.id, SUM(child.amount) FROM parent "
            "JOIN child ON parent.id = child.parent_id GROUP BY parent.id",
            "snapshot": _fanout_snapshot().model_dump(mode="json"),
            "metric_names": ["amount_sum"],
        },
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["ok"] is True
    exported = client.post(
        "/api/onto-readiness/export",
        json={"snapshot": space_star().model_dump(mode="json"), "format": "jsonld"},
    )
    assert exported.status_code == 200, exported.text
    imported = client.post(
        "/api/onto-readiness/import",
        json={"payload": exported.json()["payload"], "format": "jsonld"},
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["space_id"] == "space_star"
    planned = client.post("/api/onto-readiness/plan", json={"report": payload})
    assert planned.status_code == 200, planned.text
    providers = {PROVIDER_OFFLINE, PROVIDER_NAS, PROVIDER_CURSOR}
    assert planned.json()["provider"] in providers
    assert planned.json()["provenance"]["openvault_required"] is False

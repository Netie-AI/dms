"""DMS_ML_INSIGHTS_ENGINE. Digit 1 only. Synthetic tables, no live model."""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "packages" / "core" / "dms_core" / "ml_insights"
ROUTE = ROOT / "apps" / "api" / "dms_api" / "routes" / "ml_insights.py"
BANNED = (
    "warehouse",
    "northwind",
    "harborline",
    "saas",
    "mrr",
    "clinic",
    "hospital",
    "retail",
    "finance",
    "energy",
    "sensor",
    "sku",
    "kuala",
    "pharmacy",
    "bird",
    "openvault_url",
)


def _on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_ML_INSIGHTS_ENGINE", "1")


def _complete(
    task: str, target: str, time_index: str | None = None, groups: list[str] | None = None
):
    payload = {
        "task_type": task,
        "target_column": target,
        "time_index": time_index,
        "frequency": "D" if time_index else None,
        "grouping_keys": groups or [],
        "exclude_columns": [],
        "abstain": False,
        "reason": None,
    }

    def _fn(_prompt: str) -> str:
        return json.dumps(payload)

    return _fn


def test_flag_accepts_only_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.ml_insights.flag import is_ml_insights_enabled

    monkeypatch.delenv("DMS_ML_INSIGHTS_ENGINE", raising=False)
    assert is_ml_insights_enabled() is False
    for value in ("", "0", "false", "true", "yes", "on", "01", "1 ", " 1"):
        monkeypatch.setenv("DMS_ML_INSIGHTS_ENGINE", value)
        assert is_ml_insights_enabled() is False
    monkeypatch.setenv("DMS_ML_INSIGHTS_ENGINE", "1")
    assert is_ml_insights_enabled() is True


def test_flag_off_library_does_not_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_ML_INSIGHTS_ENGINE", raising=False)
    from dms_core.ml_insights.backtest import backtest_series
    from dms_core.ml_insights.bundle import assemble_bundle
    from dms_core.ml_insights.drivers import attribute_and_detect
    from dms_core.ml_insights.framer import frame_task
    from dms_core.ml_insights.verifier import verify_narrative

    rows = [{"t": i, "y": float(i)} for i in range(40)]
    framed = frame_task(
        goal="x", columns=["t", "y"], rows=rows, complete=_complete("forecast", "y", "t")
    )
    assert framed.abstained is True
    assert framed.reason == "flag_off"
    bt = backtest_series([float(i) for i in range(40)])
    assert bt.abstained is True
    assert bt.reason == "flag_off"
    assert bt.selected_model is None
    drv = attribute_and_detect(rows, measure="y", group="t", period="t")
    assert drv.abstained is True
    ver = verify_narrative("y 1", rows)
    assert ver.abstained is True
    bun = assemble_bundle(
        goal="x", columns=["t", "y"], rows=rows, complete=_complete("forecast", "y", "t")
    )
    assert bun.abstained is True
    assert bun.schema_version == "netie.insight_bundle.v1"


def test_library_has_no_domain_strings() -> None:
    blobs = [ROUTE.read_text(encoding="utf-8")]
    for path in LIB.glob("*.py"):
        blobs.append(path.read_text(encoding="utf-8").lower())
    joined = "\n".join(blobs).lower()
    hits = [word for word in BANNED if word in joined]
    assert hits == []
    # Intent is not a word test on the user goal.
    src = (LIB / "framer.py").read_text(encoding="utf-8")
    assert "in goal" not in src
    assert "goal.lower" not in src
    assert "OPENVAULT_URL" not in src
    assert "subprocess" not in src
    assert "shutil" not in src
    assert "claude -p" not in src
    assert "cursor-agent -p" not in src
    bundle_src = (LIB / "bundle.py").read_text(encoding="utf-8")
    assert "_row_backed_narrative" not in bundle_src


def test_flag_off_routes_404(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_ML_INSIGHTS_ENGINE", raising=False)
    from dms_api.app import create_app
    from fastapi.testclient import TestClient

    client = TestClient(create_app())
    body = {"columns": ["y"], "rows": [{"y": 1}]}
    for path in (
        "/api/ml-insights/frame",
        "/api/ml-insights/backtest",
        "/api/ml-insights/drivers",
        "/api/ml-insights/bundle",
    ):
        assert client.post(path, json=body).status_code == 404


@pytest.fixture
def gated_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[object]:
    from cortex_client.gate import ComplianceDecision
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    _on(monkeypatch)

    def allow(*, action: str, actor: str | None = None, **_kwargs: object) -> ComplianceDecision:
        del actor
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    get_settings.cache_clear()
    monkeypatch.setattr("dms_api.routes.ml_insights.compliance_gate", allow)
    client = TestClient(create_app())
    try:
        yield client
    finally:
        get_settings.cache_clear()


def test_flag_on_backtest_and_drivers_routes(gated_client: object) -> None:
    series = [{"y": float(i)} for i in range(30)]
    resp = gated_client.post(  # type: ignore[union-attr]
        "/api/ml-insights/backtest",
        json={"columns": ["y"], "rows": series, "measure": "y", "horizon": 3},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["abstained"] is False
    assert body["selected_model"]
    for point in body["intervals"]:
        assert point["p10"] <= point["p50"] <= point["p90"]

    rows = []
    for period in ("p0", "p1"):
        rows.append({"g": "a", "p": period, "y": 10.0 if period == "p0" else 14.0})
        rows.append({"g": "b", "p": period, "y": 5.0 if period == "p0" else 4.0})
    resp = gated_client.post(  # type: ignore[union-attr]
        "/api/ml-insights/drivers",
        json={
            "columns": ["g", "p", "y"],
            "rows": rows,
            "measure": "y",
            "group": "g",
            "period": "p",
        },
    )
    assert resp.status_code == 200
    delta = sum(item["contribution"] for item in resp.json()["contributions"])
    assert abs(delta - resp.json()["total_delta"]) < 1e-6


def _daily(n: int, start: date, fn) -> list[dict[str, object]]:
    rows = []
    for i in range(n):
        rows.append(
            {
                "ds": (start + timedelta(days=i)).isoformat(),
                "y": float(fn(i)),
                "ent": str(i),
            }
        )
    return rows


def test_three_unrelated_tables_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    from dms_core.ml_insights.bundle import assemble_bundle, dumps_bundle, validate_bundle

    # Three unrelated synthetic tables live only in this test, never in library code.
    tables = [
        (
            "forecast next 6 periods",
            ["ds", "y", "ent"],
            _daily(40, date(2022, 1, 1), lambda i: 100.0 + 2.5 * i + (5 if i % 7 == 0 else 0)),
            _complete("forecast", "y", "ds"),
            "SELECT y, ds FROM t",
        ),
        (
            "find what drove the drop",
            ["region", "period", "visits"],
            [
                {"region": "n", "period": "t0", "visits": 120.0},
                {"region": "s", "period": "t0", "visits": 80.0},
                {"region": "n", "period": "t1", "visits": 90.0},
                {"region": "s", "period": "t1", "visits": 85.0},
            ],
            _complete("driver_attribution", "visits", "period", ["region"]),
            "SELECT region, period, visits FROM t",
        ),
        (
            "detect anomalies",
            ["ts", "reading", "unit"],
            [
                {
                    "ts": (date(2021, 6, 1) + timedelta(days=i)).isoformat(),
                    "reading": 20.0 + math.sin(i / 3.0) + (40.0 if i == 20 else 0.0),
                    "unit": str(i),
                }
                for i in range(36)
            ],
            _complete("anomaly", "reading", "ts"),
            "SELECT ts, reading FROM t",
        ),
    ]
    for goal, columns, rows, complete, sql in tables:
        bundle = assemble_bundle(
            goal=goal, columns=columns, rows=rows, sql=sql, complete=complete, horizon=4
        )
        assert bundle.abstained is False, bundle.reason
        assert bundle.schema_version == "netie.insight_bundle.v1"
        assert bundle.data_sha256
        assert bundle.sql_sha256
        assert bundle.data_sha256 != bundle.sql_sha256
        again = dumps_bundle(bundle)
        assert again == dumps_bundle(validate_bundle(json.loads(again)))
        assert bundle.provider is not None
        assert bundle.provider.provider == "injected"
        assert bundle.findings == []


def test_rolling_origin_picks_lowest_oos_and_orders_intervals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _on(monkeypatch)
    from dms_core.ml_insights.backtest import backtest_series

    linear = [float(i) for i in range(1, 41)]
    result = backtest_series(linear, horizon=4, season=7)
    assert result.abstained is False
    assert result.selected_model
    by_name = {s.name: s for s in result.scores}
    assert "naive" in by_name
    winner = by_name[result.selected_model]
    naive = by_name["naive"]
    assert winner.selected is True
    assert naive.selected is False
    assert _metric(winner) <= _metric(naive)
    assert winner.rmse is not None and winner.mae is not None
    assert all(p.p10 <= p.p50 <= p.p90 for p in result.intervals)
    assert len(result.point_forecast) == 4
    assert result.holdout_residuals

    seasonal = [10.0, 20.0, 30.0, 40.0] * 12
    seas = backtest_series(seasonal, horizon=4, season=4)
    assert seas.abstained is False
    seas_scores = {s.name: s for s in seas.scores}
    assert _metric(seas_scores[seas.selected_model]) <= _metric(seas_scores["naive"])
    assert seas_scores["seasonal_naive"].mape is not None
    assert seas_scores["seasonal_naive"].mape < 1.0


def test_short_flat_nan_series(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    from dms_core.ml_insights.backtest import backtest_series

    short = backtest_series([1.0, 2.0, 3.0], horizon=2)
    assert short.abstained is True
    assert short.reason == "too_few_rows"

    flat = backtest_series([4.0] * 30, horizon=3)
    assert flat.abstained is False
    assert all(p.p10 <= p.p50 <= p.p90 for p in flat.intervals)

    with_nan = [float(i) if i % 5 else None for i in range(1, 31)]
    with_nan[2] = float("nan")
    filled = backtest_series(with_nan, horizon=3)
    assert filled.abstained is False
    assert filled.selected_model


def test_drivers_sum_and_five_sigma(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    from dms_core.ml_insights.drivers import attribute_and_detect, detect_anomalies

    rows = [
        {"g": "a", "p": 0, "y": 10.0, "q": 2.0},
        {"g": "b", "p": 0, "y": 30.0, "q": 3.0},
        {"g": "a", "p": 1, "y": 14.0, "q": 2.0},
        {"g": "b", "p": 1, "y": 22.0, "q": 2.0},
    ]
    result = attribute_and_detect(rows, measure="y", group="g", period="p", volume="q")
    assert result.abstained is False
    summed = sum(item.contribution for item in result.contributions)
    assert abs(summed - result.total_delta) < 1e-6
    assert abs(result.total_delta - ((14.0 + 22.0) - (10.0 + 30.0))) < 1e-6
    mix_rate = sum(
        (item.mix_effect or 0.0) + (item.rate_effect or 0.0) for item in result.contributions
    )
    assert abs(mix_rate - result.total_delta) < 1e-6

    base = [10.0] * 24
    std = 0.5
    series = [{"y": v + ((i % 5) - 2) * 0.05} for i, v in enumerate(base)]
    series[17]["y"] = 10.0 + 5.0 * std * 20
    flags = detect_anomalies(series, measure="y")
    keys = {item.key for item in flags}
    assert flags
    assert any(item.is_anomaly and item.value == series[17]["y"] for item in flags)
    assert keys


def test_verifier_rejects_fabricated_keeps_row_backed(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    from dms_core.ml_insights.verifier import verify_narrative

    rows = [{"g": "a", "y": 12.5}, {"g": "b", "y": 7.25}]
    ok = verify_narrative("Group a is 12.5 and b is 7.25.", rows)
    assert ok.abstained is False
    assert ok.unverified_count == 0
    assert all(c.verified for c in ok.checks)

    bad = verify_narrative("Group a is 12.5 but the secret total is 99999.5.", rows)
    assert bad.unverified_count >= 1
    assert bad.abstained is True
    assert bad.reason == "unverified_figures"
    assert "99999.5" not in bad.verified_narrative
    assert "12.5" in bad.verified_narrative


def test_bundle_contract_deterministic(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    from dms_core.ml_insights.bundle import (
        assemble_bundle,
        bundle_json_schema,
        dumps_bundle,
        validate_bundle,
    )
    from dms_core.ml_insights.models import SCHEMA_VERSION

    rows = _daily(28, date(2020, 3, 1), lambda i: 50.0 + i)
    sql = "SELECT ds, y FROM src"
    bundle = assemble_bundle(
        goal="forecast next 6 periods",
        columns=["ds", "y", "ent"],
        rows=rows,
        sql=sql,
        complete=_complete("forecast", "y", "ds"),
        horizon=3,
    )
    assert bundle.abstained is False
    assert bundle.schema_version == SCHEMA_VERSION
    text_a = dumps_bundle(bundle)
    text_b = dumps_bundle(validate_bundle(json.loads(text_a)))
    assert text_a == text_b
    payload = json.loads(text_a)
    assert payload["schema_version"] == "netie.insight_bundle.v1"
    assert len(bundle.data_sha256) == 64
    assert len(bundle.sql_sha256) == 64
    schema = bundle_json_schema()
    assert "properties" in schema
    assert bundle.chart_intents
    assert bundle.chart_intents[0].kind in {"line", "bar", "table", "scatter"}
    assert bundle.findings == []
    assert bundle.verifier is None

    lied = assemble_bundle(
        goal="forecast next 6 periods",
        columns=["ds", "y", "ent"],
        rows=rows,
        sql=sql,
        complete=_complete("forecast", "y", "ds"),
        horizon=3,
        narrative="Revenue will be 99999.5 next period.",
    )
    assert lied.abstained is True
    assert lied.reason == "unverified_figures"

    backed = assemble_bundle(
        goal="forecast next 6 periods",
        columns=["ds", "y", "ent"],
        rows=rows,
        sql=sql,
        complete=_complete("forecast", "y", "ds"),
        horizon=3,
        narrative="There are 28 rows.",
    )
    assert backed.abstained is False
    assert backed.findings
    assert "28" in backed.findings[0].text


def test_framer_abstains_when_too_short_or_flat(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    from dms_core.ml_insights.framer import frame_task

    short = [{"ds": f"2020-01-{i + 1:02d}", "y": float(i)} for i in range(4)]
    framed = frame_task(
        goal="forecast",
        columns=["ds", "y"],
        rows=short,
        complete=_complete("forecast", "y", "ds"),
        horizon=6,
    )
    assert framed.abstained is True
    assert framed.reason == "too_few_rows"

    # Distinct dates so the time index exists; values have no variance.
    flat = [{"ds": (date(2020, 1, 1) + timedelta(days=i)).isoformat(), "y": 3.0} for i in range(20)]
    framed = frame_task(
        goal="forecast",
        columns=["ds", "y"],
        rows=flat,
        complete=_complete("forecast", "y", "ds"),
        horizon=3,
    )
    assert framed.abstained is True
    assert framed.reason == "no_variance"


def test_leakage_unique_column_excluded(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    from dms_core.ml_insights.framer import frame_task

    rows = _daily(24, date(2019, 1, 1), lambda i: 8.0 + i)
    framed = frame_task(
        goal="forecast",
        columns=["ds", "y", "ent"],
        rows=rows,
        complete=_complete("forecast", "y", "ds"),
        horizon=3,
    )
    assert framed.abstained is False
    assert "ent" in framed.exclude_columns


def test_model_unavailable_does_not_keyword_route(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    from dms_core.ml_insights.framer import frame_task

    rows = _daily(24, date(2018, 1, 1), lambda i: float(i))
    framed = frame_task(goal="forecast next 6 periods", columns=["ds", "y", "ent"], rows=rows)
    assert framed.abstained is True
    assert framed.reason == "model_unavailable"
    assert framed.task_type is None


def test_provider_fallback_is_not_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    from dms_core.ml_insights import framer

    calls: list[str] = []

    def boom(_prompt: str) -> str:
        calls.append("primary")
        raise RuntimeError("down")

    def ok(prompt: str) -> str:
        calls.append("fallback")
        return json.dumps(
            {
                "task_type": "forecast",
                "target_column": "y",
                "time_index": "ds",
                "frequency": "D",
                "grouping_keys": [],
                "exclude_columns": [],
                "abstain": False,
            }
        )

    monkeypatch.setattr(
        framer,
        "_hop_plan",
        lambda: [("claude-code-shim", "primary", boom), ("anthropic-api", "fallback", ok)],
    )
    rows = _daily(24, date(2017, 1, 1), lambda i: 1.0 + i)
    result = framer.frame_task(goal="x", columns=["ds", "y", "ent"], rows=rows)
    assert result.abstained is False
    assert result.provider is not None
    assert result.provider.provider == "anthropic-api"
    assert result.provider.primary is False
    assert calls == ["primary", "fallback"]


def test_hop_plan_is_post_chat_only(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    from dms_core.ml_insights.framer import _hop_plan

    hops = _hop_plan()
    assert hops == [("ov-chat", "post_chat", hops[0][2])]
    assert len(hops) == 1


def test_table_in_caps_rows() -> None:
    from dms_api.routes.ml_insights import TableIn
    from pydantic import ValidationError

    TableIn(columns=["y"], rows=[{"y": 1}])
    with pytest.raises(ValidationError):
        TableIn(columns=["y"], rows=[{"y": 1}] * 10_001)


def test_route_module_stays_in_core() -> None:
    text = ROUTE.read_text(encoding="utf-8")
    assert "dms_executor" not in text
    assert "CortexOS" not in text


def _metric(score: object) -> float:
    mape = getattr(score, "mape")
    rmse = getattr(score, "rmse")
    if mape is None:
        return float("inf") if rmse is None else float(rmse)
    return float(mape)

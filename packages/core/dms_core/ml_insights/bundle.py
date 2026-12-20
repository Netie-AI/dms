"""Assemble a schema-versioned VerifiedInsightBundle for deck-engine / app-engine."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from dms_core.ml_insights.backtest import backtest_series
from dms_core.ml_insights.drivers import attribute_and_detect
from dms_core.ml_insights.flag import is_ml_insights_enabled
from dms_core.ml_insights.framer import CompleteFn, frame_task, profile_table
from dms_core.ml_insights.models import (
    SCHEMA_VERSION,
    BacktestResult,
    ChartIntent,
    DriverResult,
    FrameResult,
    VerifiedFinding,
    VerifiedInsightBundle,
    canonical_sha256,
)
from dms_core.ml_insights.verifier import verify_narrative


def assemble_bundle(
    *,
    goal: str,
    columns: Sequence[str],
    rows: Sequence[Mapping[str, Any]] | Sequence[Sequence[Any]],
    sql: str = "",
    narrative: str | None = None,
    dtypes: Mapping[str, str] | None = None,
    horizon: int = 6,
    measure: str | None = None,
    group: str | None = None,
    period: str | None = None,
    volume: str | None = None,
    season: int | None = None,
    complete: CompleteFn | None = None,
    extra_values: Sequence[float] | None = None,
) -> VerifiedInsightBundle:
    """Frame, backtest, attribute, verify, and pack one handoff JSON object."""
    if not is_ml_insights_enabled():
        return VerifiedInsightBundle(abstained=True, reason="flag_off")

    records = _records(columns, rows)
    schema = profile_table(columns, records, dtypes)
    data_hash = canonical_sha256({"columns": list(columns), "rows": records})
    sql_hash = canonical_sha256(sql)

    frame = frame_task(
        goal=goal,
        columns=columns,
        rows=records,
        dtypes=dtypes,
        horizon=horizon,
        complete=complete,
    )
    if frame.abstained:
        return VerifiedInsightBundle(
            abstained=True,
            reason=frame.reason,
            sql=sql,
            row_hash=data_hash,
            data_sha256=data_hash,
            sql_sha256=sql_hash,
            frame=frame,
            provider=frame.provider,
        )

    target = measure or frame.target_column
    backtest: BacktestResult | None = None
    if frame.task_type == "forecast":
        series = [_num(row.get(target)) for row in records] if target else []
        series_f = [v for v in series if v is not None]
        if series_f:
            backtest = backtest_series(
                series_f,
                horizon=frame.horizon or horizon,
                season=season or _season_from_freq(frame.frequency),
                sql=sql,
                data_payload={"columns": list(columns), "rows": records},
            )

    driver_group = group or (frame.grouping_keys[0] if frame.grouping_keys else None)
    driver_period = period or frame.time_index
    drivers: DriverResult | None = None
    if target and (driver_group or frame.task_type in {"driver_attribution", "anomaly"}):
        drivers = attribute_and_detect(
            records,
            measure=target,
            group=driver_group,
            period=driver_period,
            volume=volume,
            season=season or _season_from_freq(frame.frequency),
        )

    contribs = list(drivers.contributions) if drivers and not drivers.abstained else []
    anomalies = list(drivers.anomalies) if drivers and not drivers.abstained else []
    findings_src = narrative or _row_backed_narrative(frame, backtest, contribs, anomalies)
    extra = list(extra_values or [])
    if schema.row_count:
        extra.append(float(schema.row_count))
    extra.append(float(len(anomalies)))
    extra.append(float(len(contribs)))
    if backtest and backtest.selected_model is None and backtest.abstained:
        backtest_for_check = None
    else:
        backtest_for_check = backtest
    verifier = verify_narrative(
        findings_src,
        records,
        backtest=backtest_for_check,
        contributions=contribs,
        anomalies=anomalies,
        extra_values=extra,
    )
    if verifier.abstained:
        return VerifiedInsightBundle(
            abstained=True,
            reason=verifier.reason,
            sql=sql,
            row_hash=data_hash,
            data_sha256=data_hash,
            sql_sha256=sql_hash,
            frame=frame,
            backtest=backtest,
            drivers=contribs,
            anomalies=anomalies,
            provider=frame.provider,
            verifier=verifier,
        )

    findings = [
        VerifiedFinding(text=verifier.verified_narrative, checks=list(verifier.checks))
    ]
    return VerifiedInsightBundle(
        findings=findings,
        sql=sql,
        row_hash=data_hash,
        data_sha256=data_hash,
        sql_sha256=sql_hash,
        frame=frame,
        backtest=backtest,
        drivers=contribs,
        anomalies=anomalies,
        chart_intents=_chart_intents(frame, target, driver_group, driver_period),
        provider=frame.provider,
        verifier=verifier,
    )


def dumps_bundle(bundle: VerifiedInsightBundle) -> str:
    """Deterministic JSON: sorted keys, no extra whitespace."""
    payload = json.loads(bundle.model_dump_json())
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def validate_bundle(payload: Mapping[str, Any] | VerifiedInsightBundle) -> VerifiedInsightBundle:
    if isinstance(payload, VerifiedInsightBundle):
        data = json.loads(payload.model_dump_json())
    else:
        data = dict(payload)
    bundle = VerifiedInsightBundle.model_validate(data)
    if bundle.schema_version != SCHEMA_VERSION:
        raise ValueError("schema_version")
    return bundle


def bundle_json_schema() -> dict[str, Any]:
    return VerifiedInsightBundle.model_json_schema()


def _row_backed_narrative(
    frame: FrameResult,
    backtest: BacktestResult | None,
    contribs: Sequence[Any],
    anomalies: Sequence[Any],
) -> str:
    parts: list[str] = []
    if backtest and not backtest.abstained and backtest.selected_model:
        mape = None
        for score in backtest.scores:
            if score.selected:
                mape = score.mape
                break
        if backtest.point_forecast:
            p50 = backtest.intervals[0].p50 if backtest.intervals else backtest.point_forecast[0]
            parts.append(
                f"Selected {backtest.selected_model} with holdout MAPE {mape}. "
                f"Next point {p50}."
            )
    if contribs:
        total = sum(item.contribution for item in contribs)
        parts.append(f"Period change {total}.")
        for item in contribs[:8]:
            parts.append(f"{item.group_key} contributed {item.contribution}.")
    if anomalies:
        parts.append(f"{len(anomalies)} anomal" + ("y" if len(anomalies) == 1 else "ies") + ".")
        parts.append(f"First flagged value {anomalies[0].value}.")
    if not parts and frame.target_column:
        parts.append(f"Framed {frame.task_type} on {frame.target_column}.")
    return " ".join(parts).strip()


def _chart_intents(
    frame: FrameResult,
    target: str | None,
    group: str | None,
    period: str | None,
) -> list[ChartIntent]:
    intents: list[ChartIntent] = []
    if frame.time_index and target:
        intents.append(ChartIntent(kind="line", x=frame.time_index, y=target, series=group))
    elif group and target:
        intents.append(ChartIntent(kind="bar", x=group, y=target, series=period))
    elif target:
        intents.append(ChartIntent(kind="table", y=target))
    else:
        intents.append(ChartIntent(kind="table"))
    return intents


def _season_from_freq(freq: str | None) -> int | None:
    if freq == "D":
        return 7
    if freq == "W":
        return 52
    if freq == "M":
        return 12
    if freq == "Q":
        return 4
    return None


def _records(
    columns: Sequence[str], rows: Sequence[Mapping[str, Any]] | Sequence[Sequence[Any]]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        if isinstance(row, Mapping):
            out.append({str(c): row.get(c) for c in columns})
        else:
            seq = list(row)
            out.append({columns[i]: seq[i] if i < len(seq) else None for i in range(len(columns))})
    return out


def _num(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

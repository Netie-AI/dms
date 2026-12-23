# ML insights engine (`DMS_ML_INSIGHTS_ENGINE`)

Default off. Exact digit `1` only. Unset, `0`, `false`, `true`, and padded values stay off.

A dataset-agnostic harness for framing, backtested forecasting, driver/anomaly
tables, figure verification, and a schema-versioned handoff bundle. The model
names the task from a schema profile. DMS checks sufficiency, runs rolling-origin
selection, and refuses unverified figures. It does not write the answer from a
domain rule, a warehouse template, or a slide layout.

Swap: turn the flag off. Product ask, Studio, and existing ML studio routes are
unchanged. This package is a separate engine from `insight_evidence`,
`stock_forecast`, and `studio_workflows`.

## What it does when the flag is on

1. **Frame** (`frame_task`): schema profile (kinds from values, never names) plus
   the user goal go to the model. The model returns task type, target, time
   index, frequency, grouping keys, and leakage columns. Too few rows, no time
   index, or no variance abstains with a reason.
2. **Backtest** (`backtest_series`): rolling-origin holdout across naive,
   seasonal naive, damped trend / linear+seasonal, and ridge (GBRT when
   sklearn is installed). The winner is the lowest out-of-sample MAPE, then
   RMSE, then MAE. Intervals are residual quantiles with `p10 <= p50 <= p90`.
3. **Drivers / anomalies**: period-over-period contributions that sum to the
   total delta (optional mix-rate split when a volume column is present). Robust
   z, IQR, and seasonal-residual flags on any numeric measure.
4. **Verifier**: every number in a narrative must match an executed cell,
   backtest statistic, or driver/anomaly value within tolerance. Unverified
   numbers are stripped; strict mode abstains.
5. **Bundle**: `VerifiedInsightBundle` with `schema_version: netie.insight_bundle.v1`,
   SHA-256 data and SQL lineage, chart-intent column names only. Deck-engine and
   app-engine consume this JSON. They are not called from this package.

## Model hops

HTTP hops go through `dms_core.ov_chat.post_chat` (egress declared: role
`reason`, schema + question). Direct / shim mode (`DMS_LLM_DIRECT=1` or
`CLAUDE_SHIM_URL`) does not need the vault URL and does not put the prompt
on argv. The hop that answered is stamped on `provider`. A fallback is
never silent (`primary: false`).

Findings prose is supplied by the caller or the model. DMS verifies figures
against rows; it does not write the executive narrative.

Tests inject `complete=` and never open a network hop.

## Routes

Mounted on the API always. Each POST 404s when the flag is off, then calls
`compliance_gate` (fail closed).

| Method | Path |
|--------|------|
| POST | `/api/ml-insights/frame` |
| POST | `/api/ml-insights/backtest` |
| POST | `/api/ml-insights/drivers` |
| POST | `/api/ml-insights/bundle` |

The body is columns + rows (any schema) plus an optional goal, SQL, and
narrative. No Space, no lake, no executor. Callers that already ran SQL pass the
rows and the statement for lineage hashes.

## Limits (checks, not answers)

| Task | Abstain when |
|------|----------------|
| forecast | `< 8 + horizon` rows, no time index, non-numeric target, zero variance |
| anomaly | `< 8` rows, non-numeric target, zero variance |
| driver_attribution | no grouping key, non-numeric measure |
| classification_risk | `< 20` rows, target not a class |
| segmentation | `< 20` rows, no numeric column |

Row-unique columns (n_unique == n) are excluded as leakage. That is a structural
guard, not a name list.

## Run

```
DMS_ML_INSIGHTS_ENGINE=1
# optional hops
DMS_LLM_DIRECT=1
CLAUDE_SHIM_URL=http://127.0.0.1:8091/v1
```

```
pytest tests/test_ml_insights_engine_nl111.py -q
```

Not PASS. Live shim unmeasured on this change.

# Forecast path (`DMS_FORECAST_PATH`)

Default off. Only the exact digit `1` turns it on. Off, `/v1/forecast` is not mounted and nothing else changes.

## What it answers

For every item in a Space's granted data: usage over the next 4, 8 and 12 weeks, the day its level runs out, the latest day to order given the lead time, and a reorder point with a suggested quantity. The code is the same for any dataset. Item, level, usage and lead time are roles the model maps onto the dataset's own tables. The product code has no table names, column names or keywords.

## How

1. **Plan.** The model gets the Space's granted schema (PII columns left out) and writes up to four read-only SELECTs, each aliased to fixed role columns:

   | Role | Columns | Required |
   |------|---------|----------|
   | `usage_sql` | `item, day, quantity`: one row per item per day | yes |
   | `level_sql` | `item, quantity`: level now (rows are summed) | no |
   | `inbound_sql` | `item, day, quantity`: open scheduled additions | no |
   | `lead_time_sql` | `item, days` (the longest wins) | no |

   A plan may give one `lead_time_days` instead. A caller (the app, the deck, an FDE) may send its own `plan`. It passes the same checks.
2. **Check.** Each statement must be one read-only SELECT over granted tables and must name no PII column. Result columns are checked against PII too. Anything else is refused with a code (`unknown_table`, `statement_not_allowed`, `pii_column`, `role_columns_missing`).
3. **Read.** Each statement runs on the serving cursor with no LIMIT. Every row is read and stored (`result_store`). `sql_used` lists each statement with its row count and sha256.
4. **Fit.** For each item, missing days count as zero. History runs up to `as_of`, which is the latest usage day unless the request sets it. The last 28 days are held out. Two methods are scored by MAE: `moving_average` (mean of the last 28 days) and `seasonal_naive` (the last 7 days, repeated). The lower MAE wins; a tie goes to the moving average. The winner is refitted on the whole history. An item with fewer than 56 days abstains with `history_too_short` and an explanation that gives the numbers.
5. **Project.** The simulation runs day by day. Opening level plus that day's inbound, minus forecast usage. The stockout day is the first day the closing level falls below zero. An open receipt dated on or before `as_of` lands on day 1.
6. **Reorder.** Reorder point = forecast usage over the lead time + 1.65 × held-out error SD × √lead time (95% service). Position = level + inbound due within the lead time. When position ≤ reorder point, the suggested quantity is ceil(reorder point + next 28 days' usage − position).

Every figure is `{value, formula, inputs}`. A number on a slide or in an app can show where it came from.

## Call

```
POST /v1/forecast/runs
{"question": "...", "space_id": "...", "lead_time_days": 7, "as_of": "2026-03-01", "plan": {...}}
```

`compliance_gate` (`forecast.run`) runs before anything else. The response is synchronous.

## Limits (ponytails)

- One synchronous request runs every SQL and every fit. Upgrade: the query-jobs queue once a history read outlives an HTTP request.
- Daily grain only, with a 7-day season. Upgrade: a `grain` key with weekly and monthly seasons.
- No model explanation paragraph. The card is figures only.
- Not measured on a live model or a customer dataset. Not PASS.

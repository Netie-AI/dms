# BIRD: voting over saved runs, offline

Date: 2026-12-23. Writer: Claude family (Claude Code). Not PASS. Not verified by a second session.
No model calls. DEV only, 177 questions that all seven runs answered.

## Method

Six Sonnet DMS runs (dev-r2, dev-r3, gates off and on, fan-help off and on) and one raw run. The
code differs slightly between the six. Each served SQL was run again on the SQLite files (read
only) and answers were grouped by identical result set: rows as a set, numbers to 6 decimals,
text case-folded. Gold is never used to group. Check: 4 of 231 groups held members with different
verdicts; 7 statements would not run again (those fell back to the saved first rows). "Served"
is the final answer after ask-back. Combinations share runs, so the ranges are not independent.

## Voting (mean [min-max] of 177)

| Rule | Right | Wrong | Not served |
|---|---|---|---|
| One run | 103 [96-115] | 37 [35-40] | 37 [22-46] |
| Majority of 3 | 101 [96-114] | 33 [30-36] | 43 [28-49] |
| Majority of 5 | 97 [96-98] | 32 [31-33] | 48 [46-50] |
| Two runs must agree | 93 [89-108] | 25 [19-30] | 60 [43-69] |
| One run must agree with raw | 96 [90-105] | 27 [25-30] | 54 [46-60] |
| Two runs + raw, majority | 110 [100-116] | 31 [27-35] | 37 [27-49] |

In the last row a result is served only when a DMS run produced it, so it passed every DMS gate.
The raw SQL only votes. It was not itself run through the gates.

## Agreement as confidence

| All agree | Share of questions | Right when all agree | Right, each answer when split |
|---|---|---|---|
| 2 runs | 66% | 79% | 46% |
| 3 runs | 61% | 82% | 47% |
| 5 runs | 57% | 84% | 47% |
| 6 runs | 55% | 85% | 48% |

About one agreed answer in six is still graded wrong (some gold is doubtful). Agreement is a good
signal to flag disagreement, and not good enough for a "verified" badge.

## Cost

Seconds per question: DMS run mean 43 to 64 (p50 42 to 54), raw 23 (p50 21), shim load included.
Model calls were not logged per question; one window of shim logs suggests about 5 per DMS run
(estimate). Raw is 1.

## Recommended design (not built)

1. Ask once through DMS, and in parallel one plain SQL draft (1 call), both under the same grant.
2. Same result set: serve the DMS answer (about 70% of questions).
3. Different: run DMS once more; serve a DMS result that two of the three share.
4. Still split: ask back with up to three readings, plain words and row counts, no values.
5. Flag off by default; every figure still comes from one executed, gated statement.

Steps 1 to 3 give the last table row at about 7.5 calls instead of 11 (estimate).

## Code to reuse

- `dms_executor/self_consistency.py` `run_vote`: three candidates, majority or abstain
  (`DMS_SELF_CONSISTENCY`, off; wired into `ai_floor.py`, not the plain or connected path).
- `dms_executor/sql_vote.py` `result_key`, `rows_equal`, `reconfirm_envelope`.
- Cortex `plan_sql/readings.py`: split readings held and picked (`CORTEX_PLAN_SQL_READINGS`).

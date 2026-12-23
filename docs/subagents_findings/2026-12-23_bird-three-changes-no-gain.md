# BIRD: three harness changes, no gain, and where the ceiling is

Date: 2026-12-23. Writer: Claude family (Claude Code). Not PASS. Not verified by a second session.
Lane: CLI shim on the NAS. BIRD Mini-Dev DEV split only (200). Held-out not touched.

## Paired results (right / wrong after ask-back, one round each)

| Change | Paired n | Off | On |
|---|---|---|---|
| DMS_JUDGE_GATES + DMS_PROVEN_JOINS (#1078) | 190 | 103 / 39 | 106 / 41 |
| DMS_FAN_HELP (#1079) | 190 | 104 / 42 | 102 / 42 |

The third is the harness-parity merge (#1071): 116 to 112 right on 186 paired, first answer.
All three flags stay off. Join and fan-out refusals went 18 to 14 with DMS_FAN_HELP, with no
more right answers. Whether the hint fired in each case was not logged.

The six-company set was not run for DMS_FAN_HELP: it needs two more containers, which the
session was not allowed to start. The full test suite was not completed for #1079, and CI
does not run it for a pull request against this base.

## Ceiling from saved runs

Eleven DEV runs (raw model, Sonnet and Haiku arms, flags off and on), 200 questions.

| | n |
|---|---|
| Right in at least one run | 162 |
| Never right | 38 |
| of which always wrong | 12 (9 with doubtful gold) |
| of which wrong in some runs, refused in others | 25 (8 with doubtful gold) |
| of which only refused | 1 |

"Doubtful gold" is the 22 ids judged by one reader in the 2026-12-23 causes finding. Ids never
judged are not counted. Five of those 22 were graded right in some run. "Right in any run"
picks with hindsight, so it is an upper bound and not a reachable score.

## What moves it

Six Sonnet DMS runs (final answer): right every time 88, right some of the time 54, never 58.
The raw model (one run) has 138 right, 15 of them among DMS's 58. DMS refused 12 of those 15
every time (unverified join, PII, a word gate, empty result).

- Run-to-run variation (54 of 200) is larger than any change measured here (a few questions).
  One paired round cannot see a gain of that size. Choosing among several samples is the
  largest lever to try next, and it is untested.
- Stable losses to refusals are about 12 to 17 questions.
- Doubtful gold covers at least 17 of the 38 never-right.

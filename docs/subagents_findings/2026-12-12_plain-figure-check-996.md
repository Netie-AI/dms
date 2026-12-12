# PLAIN-CHECK-SILENT-01 (#996)

Keywords: figure_not_in_rows, figure_check_unavailable, list_quantities, quantities.md, rounding, percentage, recover, BIRD, #996

Main idea: A figure the rows back was refused as `figure_not_in_rows` when the check could not run, or when the narrative used a rounding, a percentage, or a one-cell aggregate. The check now matches with rounding and percent-vs-fraction. A check exception is logged. Missing `quantities.md` degrades `/health`. After a failed check, the executed rows are shown with a sentence whose figures come from the cells. Invented figures are still dropped. Not PASS.

PREFLIGHT: HIT `docs/subagents_findings/2026-12-02_plain-path-01.md`, `2026-12-12_plain-path-default.md`

## Root causes

1. `_stated` swallowed every check exception (`except Exception: return None, 0.0`). `_drop` then cleared the answer, so `_envelope` hit `not checked` and wrote "I can't state a figure that is not in the query result." Two real causes looked the same: missing `quantities.md` (`DMS_PLAIN_PROMPT_DIR`) and `OvCallError`.
2. `_numbers_in_rows` used `renders_figure` only. 0.25 in the rows did not support 25 (25%). An extra number in the narrative (unit conversion, restated total) failed the whole answer.
3. After the one repair turn, the path abstained even when the query had returned rows.

## What this does

- Match a literal against row figures with the existing half-ulp rounding, thousands grouping, and 100x when the row value is a fraction in (0, 1). A count of 1 does not match 100.
- Log the exception class when the check cannot run.
- `figure_check_unavailable` has its own plain sentence.
- `/health` is `degraded` when a required plain prompt file is missing or empty.
- Prefer a row-backed sentence ("The result is 8." / "Here are the query results.") over refusing. The model text is dropped. 999 over rows 2 and 5 is not served.

Overlap: PR 993 (tool-using agent) also calls `settle` and edits `plain_path.py` `_compose`. Recover runs in `_envelope`, so both paths get it. PR 1003 (lease close) is a different region of `plain_path.py`.

## Tests

`tests/test_plain_figure_check_996.py`: count 8 with a dead check, average 1.234 written 1.23, 50% of 0.5, one-cell COUNT, hallucinated 999 dropped, recover-off uses the check-unavailable sentence, missing `quantities.md` degrades health. `tests/test_plain_figure_words_01.py` now expects the rows, not an abstain, when the model figure is not in the rows.

Live BIRD 98 not remeasured (no key, no Claude spend). Not PASS.

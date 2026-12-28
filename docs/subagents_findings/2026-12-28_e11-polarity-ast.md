# E11 polarity AST + DMS_JUDGE_GATES default-on

Keywords: E11, FF-02, E10, E12, DMS_JUDGE_GATES, sqlglot, NOT IS, CASE WHEN, polarity

Main idea: `_sql_filter_polarity` treated any overlapping positive atom as a mismatch, so `NOT col IS 'val'` next to a related positive literal sharing that token false-demoted. Parse with sqlglot: Not, NEQ, NOT IN, NOT LIKE, EXCEPT, IS NULL, and CASE WHEN THEN 0 ELSE 1 are negated; a covering negative wins. E10 skips ungrouped Agg/N (SQL AST, no new question regex). E12 skips grouped column-only lookups; CTE/MEAN/MODE rankings still demote. `DMS_JUDGE_GATES` on unless 0; pytest pins 0. Not PASS.

PREFLIGHT: PARTIAL. bird-500-causes and harness-precision-01 named E10/E11/E12 word-gate false abstains. No prior AST polarity walk.

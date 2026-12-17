# 2026-12-17 E2E-LAND-01 land #1013 onto main

Keywords: E2E-LAND-01, #1013, date-cell year, copula measure, is in, is for year, FY2023, H1, word-form year, order_date_utc, createdBy, unverified_join, first_unbacked_literal

Main idea: Carry PR #1013 onto current main 49243f3a without pushing the source branch. Ten merge conflicts keep both sides' intent. A date-cell year backs a token only when it is a period reference and the sentence does not frame it as a measure value (copula, colon, just over, up to, over, sold). Period marks (in/from/for/Qn/FY/year) are peeled so a copula before FY2023/H1 still counts as a measure frame. Newlines are sentence breaks. Default unbacked. `( order_date )` is a year filter. Word-form years must spell the full year. Date heads plus utc/at/on affixes are year filters; `day_count`/`createdBy` are not. Unverified inferred links stay abstain/ask-back. Not PASS.

PREFLIGHT: HIT. 2026-12-13_e2e-api-proof.md, nas-shim-join-figures, plain-figure-check-996.

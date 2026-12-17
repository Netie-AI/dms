# 2026-12-17 E2E-LAND-01 land #1013 onto main

Keywords: E2E-LAND-01, #1013, date-cell year, copula measure, is in, is for year, FY2023, H1, word-form year, order_date_utc, createdBy, unverified_join, first_unbacked_literal

Main idea: Carry PR #1013 onto current main 49243f3a without pushing the source branch. Ten merge conflicts keep both sides' intent. A date-cell year backs a token only in an allowlisted period construct (in/during/since/as of/as at/FY/Qn/Hn including glued FY2023; for <year> when another figure is row-backed; sentence-initial <year> <noun> total/sum). Copula measure slots ("is 2023 months", "is for 2023", "is in 2023", "is for year 2023", "comes in 2023"), total/count/sum labels before "<year> months/years", and sentence-initial year+noun counts stay unbacked. Word-form years must spell the full year. Date heads plus utc/at/on affixes are year filters; `day_count`/`createdBy` are not. Unverified inferred links stay abstain/ask-back. Not PASS.

PREFLIGHT: HIT. 2026-12-13_e2e-api-proof.md, nas-shim-join-figures, plain-figure-check-996.

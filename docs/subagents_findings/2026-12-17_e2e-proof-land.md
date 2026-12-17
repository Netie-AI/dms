# 2026-12-17 E2E-LAND-01 land #1013 onto main

Keywords: E2E-LAND-01, #1013, date-cell year, copula measure, H1, in 2023, word-form year, order_date_utc, last_updated, day_count, createdBy, datetime, YYYYMM sku, unverified_join, first_unbacked_literal, _year_in_sql

Main idea: Carry PR #1013 onto current main 49243f3a without pushing the source branch. Ten merge conflicts keep both sides' intent. A date-cell year backs a token only in an allowlisted period construct (in/during/since/as of/as at/FY/Qn/Hn; for <year> when another figure is row-backed; sentence-initial <year> <noun> total/sum). Copula measure slots ("is 2023 months", "is for 2023", "comes in 2023") and sentence-initial year+noun counts ("2023 units were sold") stay unbacked even with another figure in the same comma/and/newline span. Word-form years must spell the full year ("two thousand five"), not a bare small number ("twenty five" for 2005). Date heads plus utc/at/on affixes (`order_date_utc`, `created_at_utc`) are year filters; `day_count`/`createdBy` are not. Unverified inferred links stay abstain/ask-back. Not PASS.

PREFLIGHT: HIT. 2026-12-13_e2e-api-proof.md, nas-shim-join-figures, plain-figure-check-996.

# 2026-12-17 E2E-LAND-01 land #1013 onto main

Keywords: E2E-LAND-01, #1013, date-cell year, YYYYMM sku, unverified_join, plausible_links, _evaluate_join_and_union, first_unbacked_literal, _year_in_sql

Main idea: Carry PR #1013 onto current main 49243f3a without pushing the source branch. Ten merge conflicts keep both sides' intent. Three reviewer gates: a year taken from a date cell does not back a measure figure ("The total is 2023." unbacked; "Orders in 2023 total 20.50." still passes); YYYYMM/YYYYMMDD in a non-date column is not a 2023 year filter; a strict unverified join does not pass because plausible_links is non-empty and _evaluate_join_and_union returned no error from fewer than two physical tables. Unverified inferred links stay abstain/ask-back. Grant check stays `allow_gen and (granted or has_ops)`. Not PASS.

PREFLIGHT: HIT. 2026-12-13_e2e-api-proof.md, nas-shim-join-figures, plain-figure-check-996.

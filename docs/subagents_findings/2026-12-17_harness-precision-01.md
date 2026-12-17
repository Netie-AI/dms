# 2026-12-17 HARNESS-PRECISION-01 fewer false refusals, exact projections

Keywords: HARNESS-PRECISION-01, projection_trim_reason, PII over-refusal, E12 list vs total, week_ending, mask_token_leak, E4 prose recover, BIRD Mini-Dev

Main idea: NAS 17 Dec BIRD Mini-Dev first 100 cold was 33/100. Live extra: distributor 2/8 then 6/8; pharmacy q03 served 2x gold after a join fan-out. Harness fixes: projection trim; hard-PII whole-answer only; week_ending typed date; list/plural-which/every multi-row; recover on mask_token_leak and one E4 hop; place/org names not personal; one run_sql nudge; thin empty/no-SQL does not ask for table names; aggregate-over-join with a non-unique dimension is fanout_refused (one rewrite then abstain). Year pad not this change. WRONG gates unchanged. Unit tests only. Not PASS.

PREFLIGHT: PARTIAL. Hits on e2e-api-proof, plain-figure-check-996, nas-summary-format, bird-ties-projection-01. Reused #1023 list/which/for-every and _ending date cue; did not copy that branch.

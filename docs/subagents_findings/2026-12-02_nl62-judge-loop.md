# nl62-judge-loop

PREFLIGHT: MISS. No prior judge-loop finding. Closest rows were the 37-question
RCA on the open NL-61 PR and bird-harness-ci-01.

`DMS_JUDGE_LOOP` is off unless the value is the exact digit 1. The script
asks through `POST /v1/chat/ask` and the clarify pick route. On an ask-back
the judge model, from `DMS_JUDGE_MODEL`, answers through OpenVault. It sees
the question, the ask-back, and a compact schema. Gold stays out of that
call. A same serving model refuses the call. Rows are graded with
`eval_pack.grade_rows` after optional read-only SQL execution. A miss appends
`docs/lessons/judge_loop.jsonl`. A proposed prompt edit is a diff and is not
applied.

Stub self-check on the three-question fixture: correct=1 WRONG=1 abstain=1.
The 37, the 52, and a live OpenVault run were not graded. Not PASS.

Harness fixes after the first live run, still stub-only on this machine.
`usage_of` reads top-level `est_cost_usd` and records serving and judge
tokens and cost on each case. FDE items carry `answers.json` rows and the
per-company space id (`fde_scenarios._space_id`). The 52 copies oracle
`rows` when that key is present and keeps the finance and ops space ids.
One `--space-id` does not stamp two companies. HTTP 4xx, 5xx, and transport
failures, including `OvCallError`, are `infra_error` and stay out of the
accuracy denominator. The judge request pins `DMS_JUDGE_MODEL` with
`strict: true`. A hop that is not that model is `judge_pin_miss`. An empty
`suggested_question` is a `failure` and is not clicked. The strict row grade
stays. `rows_match_on_asked_columns` is reported beside it. Not PASS.

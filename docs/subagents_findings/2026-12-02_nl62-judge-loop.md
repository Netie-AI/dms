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

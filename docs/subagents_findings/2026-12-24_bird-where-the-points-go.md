# BIRD: where the points go (joins, question-word rules, model, gold)

Writer: Claude family (claude-opus-5-6). Not PASS. One round per arm. Not verified by a second session.
BIRD Mini-Dev DEV split only, evidence line on, Sonnet 5.6 through the bench shim, code bab1951f
(#1086 at 129e06cf plus `DMS_JOIN_MEASURED`). Held-out not touched.

## Live, 164 questions every arm answered (final, after ask-back)

| Arm | Right | Wrong | Not served |
|---|---|---|---|
| #1086 as it is | 95 | 35 | 34 |
| + `DMS_JOIN_MEASURED` | 97 | 42 | 25 |
| + `DMS_JUDGE_GATES` | 96 | 41 | 27 |
| + question-word personal-data rule not applied (bench only) | 114 | 44 | 6 |
| Plain Sonnet, one call | 117 | 45 | 2 |
| Plain Opus 5.6, one call | 119 | 42 | 3 |

The fourth arm reused the third arm's saved answers and asked only its personal-data refusals and
unanswered questions again. About 20 of 200 questions per arm timed out and are not scored.

## Expected against actual

- Expected: joins are the biggest loss. Actual: joins refused 13 and the fix served them, but right
  rose by 2 and wrong by 7. The model usually rewrites a refused join and passes. Keep the flag off.
- `reconfirm.question_requests_pii` reads the words of the question and withdraws a finished answer
  (DR-0012 bans this). It refused 22 of 164. Asked again without it: 18 right, 3 wrong, 1 refused.
  The evidence line names columns such as a first name, so evidence sets it off. The rule is old;
  these refusals start between two saved runs of 23 Dec (09:11 and 12:29 UTC). The change that
  exposed it was not found.
- Opus against Sonnet, plain, on 199: 138 right each. A stronger model does not lift this score.
- On 35 of 200 both models return the same rows and gold differs. 18 of the 35 were already on the
  doubtful-gold list. Same family, so they can share a mistake: this is a sign, not proof.
- The bench shim ignores the model name a caller sends and uses its own. Run a shim process with
  `DMS_SHIM_MODEL` set, and read `served_model`.

## Root-cause class

A check on a proxy (question words, statement shape, the wrong database file) in place of the data.
Invariant: a control that blocks legitimate work is itself a failure.

## Repro

`scripts/verify/bird_run.py --split dev` per arm; `scripts/verify/bird_raw.py` for the plain arms.

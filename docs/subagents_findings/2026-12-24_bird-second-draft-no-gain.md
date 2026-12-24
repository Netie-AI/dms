# BIRD: a plain second draft as a vote gave no gain (keep off)

`DMS_SECOND_DRAFT` (PR 1081), code a98ebb93 on base 2b5de9e9. BIRD Mini-Dev DEV, two paired
rounds, Sonnet through the bench shim.

| Round (paired) | Arm | First answer: right / wrong / asked / refused | After ask-back: right / wrong / not served | Mean s |
|---|---|---|---|---|
| 1 (195) | off | 100 / 33 / 27 / 35 | 107 / 38 / 50 | 58 |
| 1 (195) | on | 88 / 24 / 54 / 29 | 107 / 34 / 54 | 81 |
| 2 (194) | off | 102 / 33 / 25 / 34 | 109 / 37 / 48 | 42 |
| 2 (194) | on | 92 / 26 / 47 / 29 | 108 / 39 / 47 | 68 |

Verdict: right does not rise. The vote trades right first answers for asks. Calls per question:
about 6.2 on (envelope count, first ask), about 4.3 off (lane log, includes retries and the
simulated client). Agreed answers were right 81% and 79% of the time, so agreement is not
verification.

## Why it did worse than the offline estimate (110 right / 31 wrong)

- Offline, the plain draft ran ungated. Live, it must pass every `run_sql` check. Replaying the
  197 saved raw statements through those checks, with no model calls: 109 execute (55%), and 83
  of the 138 right ones (60%). Most refusals are the join rule; 9 timed out at 30 s; 9 did not parse.
  The replay uses SQL from the separate raw prompt, so the live draft's rate may differ.
- So the first run and the draft agreed on only 73/195 and 82/194 questions. The rest paid for a
  second run and often ended split or with neither run answering.
- Offline graded after ask-back, over 177 questions from runs with different code.

## Also

- The lane proxy used here (at most 3 calls per shim, retry on 502) served both arms.
- Do not rerun on 2b5de9e9: it asks back on plain questions through a prompt line that
  claude/onto-build 621faa5c narrows (coordinator's six-company rerun, not checked here).

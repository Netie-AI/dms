# TRIAL-01 round 2: after the fixes (2026-12-24)

Writer: Claude family (Claude Code). Sonnet for every role. Script grades unless said.

## Kelopak rerun, not blind (code 374a6c48, steward date 2026-11-30)

| Outcome | Blind first pass | Rerun |
|---|---|---|
| right, or right after asking | 22 | 20 |
| asked well | 1 | 1 |
| refused rightly | 4 | 4 |
| refused wrongly | 7 | 7 (b10, f1, f2, f9, s6, s7, o6) |
| differs from truth | 6 | 8 (b5, b6, s1, s2, s4, s8, o3, o4) |

- Ontology: 125 items drafted, 98 approved, 27 rejected (first pass 102 / 83 / 19).
- The rerun is not better on the script grade. One run each: model variation is part of the difference.
- f1, f2, s6 fail after an ask-back: the person picks a reading and the second ask ends in no answer
  ("I could not complete a query"). The envelope does not record why. Open, the largest single cause.
- f9, o6 are still refused as "one total" (E12). The question-word check reads the picked reading's
  text. Only the month-series case is fixed; DMS_JUDGE_GATES=1 (off) is the replacement for these gates.
- s7 needs targets and sales together with no approved link between them: the refusal is correct.
- b10 is a model call that did not answer.
- The stated-date line now appears on date-counted answers.

## Old demo and buyers, rerun once (code 9bbf3403)

| Outcome, 28 questions | Baseline (2b5de9e9) | This run |
|---|---|---|
| Right, or right after asking | 15 | 17 |
| Asked well | 1 | 1 |
| Refused rightly | 5 | 5 |
| Refused wrongly | 3 | 2 |
| Graded wrong by the script | 3 | 2 |
| Needs review | 1 | 1 |

The two graded wrong (o3, f6) split receipts by the currency of the matched invoice, say so,
and give the unallocated part apart. Their figures were not rechecked against the truth.
All four simulated buyers said NOT YET. One run each, so the differences may be variation.

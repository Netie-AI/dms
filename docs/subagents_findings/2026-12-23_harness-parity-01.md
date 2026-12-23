# HARNESS-PARITY-01: the harness against the raw model

Date: 2026-12-23. Writer: Claude family (Claude Code). Not PASS. Not verified by a second session.
Lane: CLI shim on the NAS. Six invented companies (25 questions each) and the rehearsal demo.

## Six companies, one full sample (DMS "after" is 594240b4, "before" is bird-500 8216a2d)

Right / wrong served, strict grading. The rest of each 25 was asked back or abstained.

| Company | Raw model | DMS before | DMS after |
|---|---|---|---|
| warehouse | 24 / 1 | 17 / 7 | 17 / 3 |
| saas | 24 / 0 | 18 / 4 | 21 / 0 |
| startup | 25 / 0 | 19 / 6 | 25 / 0 |
| fnb | 23 / 1 | 20 / 3 | 22 / 0 |
| lcc airline | 21 / 4 | 21 / 2 | 22 / 1 |
| fsc airline | 24 / 1 | 20 / 4 | 21 / 2 |
| total (150) | 141 / 7 | 115 / 26 | 128 / 6 |

Target "right >= raw" is missed by 13. "Wrong <= raw" is met.

Noise, three samples of the 32 questions that changed (right / wrong):
raw 28/2, 28/2, 27/4. Before 6/21, 7/17, 8/16. After 19/1, 19/1, 17/3.

## Rehearsal demo, 28 questions, twice, on 0d0bfaa5

No false figure in either run (the three graded "wrong" in run 1 were read by hand: correct figures
split by currency, or a narrower reading the person had accepted and the answer states).

| | Run 1 | Run 2 |
|---|---|---|
| Right, or right after asking | 11 | 13 |
| Asked well | 1 | 1 |
| Refused rightly | 5 | 5 |
| Refused wrongly | 7 | 8 |
| Graded wrong | 3 | 0 |
| Needs review | 1 | 1 |

All four simulated buyers said NOT YET after run 2, mainly for refused everyday questions.

## Not fixed

- The 2025 billing total in ringgit is refused: the model does not ask about void invoices, groups
  by currency, and the envelope refuses a grouped result for a one-number question.
- The model lane returned 502 several times; those questions count as refused.

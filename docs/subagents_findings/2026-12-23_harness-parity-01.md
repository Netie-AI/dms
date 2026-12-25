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

## Rehearsal demo with #1077 merged, twice, on f1257e0f

Rig: DMS_ONTO_PG=1, the steward declares the currency+month link and tags `state` non_personal,
the serving file is named for the engine (CORTEX_WAREHOUSE_DB).

| | Run 1 | Run 2 |
|---|---|---|
| Right, or right after asking | 15 | 14 |
| Asked well | 1 | 1 |
| Refused rightly | 5 | 5 |
| Refused wrongly | 2 | 5 |
| Graded wrong | 4 | 2 |
| Needs review | 1 | 1 |

No false figure in either run. Every graded "wrong" was checked: all five debtor amounts exact and
one twin company written in its other spelling; credit notes and collections split by currency,
adding up to the expected totals; the state spelling list shows true counts and says some
spellings are withheld. The 2025 billing total is now right in both runs (RM 29,336,948.63, void
left out, asked first). All four simulated buyers still said NOT YET.

Still open: the model lane answered 502 at times (run 2 top debtors); the `state` tag was accepted
(200) but the plain path still withholds some state spellings.

## One more demo run after the verifier fixes, on e7501028

13 right or right after asking, 1 asked well, 5 refused rightly, 6 refused wrongly, 2 graded wrong,
1 needs review (28). No false figure: the two graded wrong are credit notes and collections split
by currency, adding up to the expected totals. The state spelling list is now right (the steward
tag is honoured). Of the 6 wrong refusals, 3 are the model lane or the serving deadline (billing
total, top debtors, one finance question), and 3 are gates (unlinked receipts and rates, a year
filter, an uncited figure). CI green on this head.

## Not fixed on 0d0bfaa5 (before #1077)

- The 2025 billing total in ringgit is refused: the model does not ask about void invoices, groups
  by currency, and the envelope refuses a grouped result for a one-number question.
- The model lane returned 502 several times; those questions count as refused.

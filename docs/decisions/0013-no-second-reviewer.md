---
status: accepted
date: 2026-12-25
decision-makers: founder
outcome: No merge waits for a second reviewer or a second model. Green CI on the exact head decides. Supersedes DR-0006 points 2 and 4.
---

# DR-0013 - No second reviewer

## Context

The founder wrote on 2026-12-25: "remove the rules hat need seocnd reviewer everywhere". Finished and tested
work had been waiting for a Grok or Cursor review that nobody was running.

## Decision

1. A PR merges on green CI on its exact head. No `AGREE`, `CLEAR` or opposite-family review is needed.
2. Claude, Grok and Cursor may each merge their own work.
3. CI, protected paths, one writer per branch, the revert rule and the founder's go for live updates stay.

## Cost

DR-0006 lists six heads where a review by another model family found a blocker that the first one missed. On
2026-12-25 an independent check again found a double email and a stuck queue before release. With no
required review, the defence is tests: each found defect becomes a failing test first. An independent check is
still worth running on `tier:full` work, and it does not hold up the merge.

## Retired

`scripts/check_writer_family.py` and its test are in `attic/`.

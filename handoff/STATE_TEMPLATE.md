# handoff/STATE.md hand-part template

Copy this block over the hand part of STATE.md (everything above the MACHINE markers) at every handoff and at the daily close-out. Keep the machine block between the markers untouched: `python scripts/handoff/update_state.py` rewrites it. No secret, IP or hostname. No em dashes. Keep the GOAL block word for word: `--lint` fails STATE.md without it.

```markdown
# handoff/STATE.md

**Hand part last updated:** YYYY-MM-DD HH:MM SGT by <lead|claude>

## GOAL (founder, 2026-12-02 14:15 SGT)

> **GOAL = build connectors and a harness shell so the FDE and the customer together reach correct business insights, then generate apps, decks, docs and research on top. Correct SQL fetch is the core: correctness first. Keep improving the harness by learning from DeepSeek and from the founder's existing harness files.**

This update serves: <which part of the GOAL, one line>.

## Takeover

Status: <none | outgoing <name> since <time> | incoming <name> since <time>>
Reason: <usage at about 90 percent | silent more than N hours | founder | takeover label>
Read first: NORTHSTAR.md, CONTRACT.md, RULES.md, LESSONS.md, this file, LOG.md, the PR list below.

## Done since the last update

- <ticket> <PR> merged at <sha8>: <what, in one line>

## In flight (one line per branch or PR, every one has a ticket)

| Ticket | Branch | PR | Head | CI | Writer | Reviewers | Next step | Owner |
|---|---|---|---|---|---|---|---|---|
| #N | <branch> | #N | <sha8> | green/red/running | <family> | <r1: pending/agree, r2: pending/agree> | <one line> | <lead|claude> |

## Blocked

- <ticket>: waiting on <founder item | CI | review | other>

## Next (top three, concrete)

1. <ticket>: <action>
2. <ticket>: <action>
3. <ticket>: <action>

## Founder owes

- <decision, key, access or approval, with the date it was asked>

## Drift check (answer each in one line)

- Does every in-flight item serve the GOAL?
- Any new ticket started while an older one of mine is open and unblocked?
- Any branch or PR with no STATE line?
- Anything promised to the founder that is not written down here?
```

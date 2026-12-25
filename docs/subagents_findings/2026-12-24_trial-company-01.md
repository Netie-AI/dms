# TRIAL-01: a company DMS had never seen

Date: 2026-12-24. Writer: Claude family (Claude Code). Not PASS. Not verified by a second session.
Sonnet for every role, including the buyers, the steward and the person answering ask-backs.
Lane: CLI shim on the NAS, loopback. Code: claude/trial-company at f4295ed3.

## Baseline on the old demo (2b5de9e9 plus test-script changes), 28 questions, one run

Right 13, right after asking 2, asked well 1, refused rightly 5, refused wrongly 3, graded
"wrong" 3, needs review 1. No unstated false figure: the two balance answers left credit notes
out and said so; the third listed receipts by month and currency with no total. All four
simulated buyers said NOT YET.

## Kelopak Hospitality Supplies (invented)

17 ERP tables plus 2 Excel sheets, 24 months, no declared keys, mixed state spellings, void
invoices that keep amounts, credit notes stored positive, three currencies, delivery lines with
no item row, personal data. The truth (19 links, 10 measures, 10 PII columns, 40 questions with
gold SQL) was committed in 4c136ee6 before it was connected.

Product flags on for this engagement, both off by default: DMS_SPACE_KNOWLEDGE, DMS_GROUND_DEFS.
The company's four documents were approved as steward notes. Eight verified examples were
drafted by the model and are none of the forty questions.

### Blind first pass, as scored

| Outcome | Script grade | After reading the six "differs" by hand |
|---|---|---|
| Right, or right after asking | 22 | 26 |
| Asked well | 1 | 1 |
| Refused rightly | 4 | 4 |
| Refused wrongly | 7 | 7 |
| Differs from the truth | 6 | 2 |

The two that differ: gross margin counted delivery charges as sales with no cost, which the
company's notes exclude (the answer says delivery lines have no item record); the aging split
used the real date (2026-12-24) instead of the company's month end, and did not say so.

The seven wrong refusals: credit notes joined back to their invoice (2, "no confirmed link"
for a self-join), targets against salesmen (2), one grouped-by-month answer judged to be a
request for one total, one serving deadline, one model call that failed. The NAS load was
15 to 30 during the run.

### Ontology against the truth

| | Drafted by AI compile | After steward |
|---|---|---|
| Objects (17) | 17 | 16 |
| Links (19) | 18, all right, recall 0.95 | 19 of 19 |
| Measures | 21 | 8 approved |
| PII columns (10) | 5 found, 5 missed | |

The steward also approved four currency-and-month links to the rate table and one link from
the target sheet to the salesman code. All five are real; the truth file had left them out.
The key check declared no link by itself. PII missed: staff names, contact person, salary,
gross and net pay. PII over-flagged: 11 date columns whose names end in `_dt` are treated as
dates of birth. Left as it is: changing it loosens a privacy mask and needs the owner.

### Studio, in a headless browser on the NAS

- A clarification showed the demo pack's questions (SKUs, supplier country) under a
  customer's answer. Fixed in 57338ca3.
- The same clarification also printed "This question needs a table this Space has not
  granted", which is not true of it.
- No Ontology or Studio entry in the navigation with this rig's flags.
- The Space card says 1 source after two workbooks were uploaded to it.
- Some answers are a raw row dump starting "5 rows:".
- Screenshots: `/mnt/cache/netie-apps/client-sim/shots/` on the NAS.

### Found by the baseline and fixed before the trial

The AI compile marked a link one_to_one when the sample had no repeat yet. The steward
rejected three real links for that reason. Fixed in f4295ed3: one_to_one only when the column
is the child's own key.

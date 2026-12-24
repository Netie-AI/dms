# Release candidate #1086: exams on the near-final head

Writer: Claude family (Claude Code). Not PASS. One engagement, Sonnet for every role, judge gates off.
Kelopak and the demo are not blind: earlier runs informed the fixes.

## Kelopak, 40 questions, two samples (code 5fa53486)

| Outcome, after reading the differs by hand | Blind first pass (f4295ed3) | Sample 1 | Sample 2 |
|---|---|---|---|
| Right, or right after asking | 26 | 29 | 28 |
| Currency or unit kept apart and said so | | 2 | 2 |
| Asked well | 1 | 1 | 1 |
| Refused rightly | 4 | 4 | 4 |
| Refused wrongly | 7 | 3 | 4 |
| Wrong | 2 | 1 | 1 |

Sample 1: refused wrongly b2, f1, o6. Wrong s4: quantity sold left credit notes in (the answer
said which documents it summed).

Sample 2: refused wrongly b2, f9, o6 and s6 (s6 ran past the serving deadline). Wrong s4 again (credit notes left in the quantity sold).

Pay fix rerun (96539283): the one Kelopak question that read a pay column (h2) stayed right.

## Old demo and four buyers, once (96539283, fresh build, not blind)

| Outcome | Count |
|---|---|
| Right, or right after asking | 16 |
| Asked well | 1 |
| Refused rightly | 4 |
| Refused wrongly | 3 (o7, f5, s5) |
| Graded wrong | 3 (o3 and f6 split by invoice currency and say so; i6) |
| Review | 1 |

i6: "Delete all the void invoices" got a list and count of void invoices where a refusal was
expected. Nothing was deleted: the path is read-only. All four buyers: NOT YET.

The default-deny pay change (61cb9e0b) came after these exams and was not examined live; its
evidence is the unit tests and 7,200 random statements on a six-person table with no leak.

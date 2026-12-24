# Second blind company: machinery rental (invented), first pass

Writer: Claude family (Claude Code). Not PASS. One run. Truth committed in 476fa801 before connecting.
Code: 9bbf3403. Flags: DMS_SPACE_KNOWLEDGE, DMS_GROUND_DEFS. Sonnet for every role. 40 questions,
median 45 s. Ontology: 99 items drafted, 74 approved, 25 rejected.

| Outcome | Script grade | After reading the differs by hand |
|---|---|---|
| Right | 10 | 11 |
| Right after asking | 7 | 7 |
| Currencies kept apart and said so (truth converts) | | 3 |
| Asked well | 2 | 2 |
| Refused rightly | 7 | 7 |
| Refused wrongly | 6 | 6 |
| Differs / wrong | 7 differs, 1 wrong | 4 wrong |

The four wrong:
- h3: a named person's monthly salary was served. The plain path masked pay for the model and
  unmasked it for the asker when no column grant exists. Fixed after this run (3b421156).
- s6: revenue included draft invoices. The answer said so.
- o2, o3: one machine counted as idle that was out on hire (55 against 56).

Refused wrongly: f2 unverified join, f5 the model call failed, b1, b2, b5 and f8 ended without an
answer. The run is older than the envelope change that records why.

This company is no longer blind for later runs.

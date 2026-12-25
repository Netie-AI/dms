# ONTO-EVIDENCE-01: keys and links proposed from data (2026-12-23)

Flag `DMS_ONTO_EVIDENCE` (default off). Code: `packages/executor/dms_executor/link_evidence.py`.
Scorer: `scripts/verify/onto_lab.py`. Live runner: `scripts/verify/onto_lab_live.py`.
Six invented companies: `tests/onto_lab/`. Tuned on warehouse, startup, lcc.

## Links (offline, landed names, flag off to on)

| Company | declared | keys not declared | keys that lie (wrong served) |
|---|---|---|---|
| warehouse (tuned) | 18/18 to 18/18 | 0/18 to 18/18 | 15/18 (1) to 17/18 (0) |
| saas (held out) | 8/8 to 8/8 | 0/8 to 8/8 | 6/8 (2) to 7/8 (0) |
| startup (tuned) | 7/7 to 7/7 | 0/7 to 6/7 | 4/7 (1) to 5/7 (0) |
| fnb (held out) | 11/11 to 11/11 | 0/11 to 9/11 | 8/11 (2) to 10/11 (0) |
| lcc (tuned) | 12/12 to 12/12 | 0/12 to 10/12 | 9/12 (1) to 11/12 (0) |
| full service airline (held out) | 15/15 to 15/15 | 0/15 to 13/15 | 12/15 (1) to 14/15 (0) |

## Two times a wrong link got through

1. Held-out round 1 served 6 wrong links (a quantity and a sequence column read as
   references). Fixed. Held-out is therefore no longer blind for this change.
2. A live connect served `orders.salesRepId -> salesvisits.visit_id`. The landed name
   `public_salesvisits` glues the words, so "sales" matched it. The offline scorer used
   source names and scored 0. It now derives over landed names. Lesson: score the names
   the product sees.

## Live questions (25 per company, one run each, model Sonnet 5.6)

Right means a matching result, or a correct ask or refusal.

| Company | raw model right / wrong | DMS off | DMS on |
|---|---|---|---|
| warehouse | 24 / 1 | 15 / 6 | 18 / 6 |
| saas | 22 / 1 | 17 / 2 | 18 / 2 |
| startup | 23 / 2 | 18 / 6 | 18 / 7 |
| fnb | 23 / 1 | 21 / 2 | 19 / 3 |
| lcc | 20 / 4 | 20 / 3 | 19 / 3 |
| airline | 23 / 2 | 19 / 4 | 17 / 7 |
| total of 150 | 135 / 11 | 110 / 23 | 109 / 28 |

The flag did not improve answers measurably. Both DMS arms lose to the raw model.
On 24 ask-or-refuse traps raw is wrong on 0, DMS off on 11, DMS on on 12. Accepting a
row's name where the gold has its code gives wrong 11, 20, 22. The "on" startup run used
the ontology with the wrong link above; it was not rerun. The raw arm sees the schema
and three sample rows and is told it may ask. One sample per question is noisy.

## Not done

- Ask path (not edited here): it rarely asks back; it drops rows with status "test"
  without being asked.
- Connecting a source while asks run can fail with HTTP 500 `IngestWaitTimeout` after 5 s.
- `dms_core.pii` misses name columns such as `custName`, `pax_name`, `crew_name`.
- Orphaned foreign keys in the lying variants stay unserved. Two same-target pairs
  (origin and destination airport) are asked, not served.
- Bridge tables are only scored through composite keys. Descriptions and the model draft
  route (`/v1/ontology/data/propose`) were not measured.

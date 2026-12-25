# ONTO-VERIFY-MEMO-01: measure the Space ontology once per lake state

PREFLIGHT: PARTIAL. SCALE-01 (2026-11-28) covered the model leg, parse caching and the
lake parent. Nothing on file covered `Ontology.verify` running on every ask.

PROVIDER: none. No model call anywhere in this slice.

## The defect

For a customer Space, the ask path runs `Ontology.verify()` against the lake on every
question: `generative_ask.load_verified_ontology` and `declared_ontology_violations`.
`verify()` runs one `COUNT(DISTINCT key)` per object and one orphan anti-join per link,
so every ask scans every table its ontology names. Only the demo ontology was cached
(`_demo_join_ontology`, by file mtime and size).

Measured with `scripts/verify/onto_verify_memo_bench.py` on this laptop. The schema is
one fact table and N dimension tables, with one link from the fact to each dimension.

| Lake | Memo off, per ask | Memo on, first ask | Memo on, every later ask |
|------|-------------------|--------------------|--------------------------|
| fact 200,000 rows, 20 dimensions of 10,000 rows | p50 719.8 ms | 620.9 ms | p50 0.6 ms |
| fact 2,000,000 rows, 60 dimensions of 10,000 rows | p50 3,290.0 ms, p95 3,699.6 ms | 3,530.3 ms | p50 1.3 ms |

At 3.3 s for 61 tables, one serving lease is held for the whole scan, and 20 concurrent
asks run 20 copies of it. The ask deadline (24.55 s on the SCALE-01 setup) runs out at a
few hundred tables. The ask then refuses `unverified_join:check_unavailable` on a join
that is sound.

## The fix

`DMS_ONTO_VERIFY_MEMO`, default off, digit 1 only. Code: `packages/executor/dms_executor/verify_memo.py`.

- The verdict is kept and replayed while nothing it rests on has changed.
- The key has three parts:
  - The declared claims: objects, links (including the cardinality each arrived with), and `truncated`.
  - The orphan-disclosure flag and the steward ratio for the ask.
  - The lake state: the resolved file and its `.wal`, each by size, mtime and file id, plus a write generation. `lake_registry` bumps that generation when an `open_lake(write=True)` lease is taken and when it is given back.
- A committed write through any connection, in this process or another, moves the file or the WAL. So a link that broke after the verdict was kept is measured again and refused, with the same text an unmemoized ask gives. Two tests and the bench prove this.
- A run is kept only when it is a measurement. These runs are returned but never kept, and the next ask measures again:
  - The run reports `relation_readable` or `link_readable`, or a business-key read raised.
  - The lake moved during the run.
  - The ask deadline passed, or the ask disconnected.
- Concurrent cold asks for one key run one measurement (single-flight). A waiter measures for itself if the leader keeps nothing, or takes longer than the waiter's own deadline (capped at 30 s).
- A relation with a catalog part, a table function or a file path is never memoized. Serving cursors run with external access off, so a relation over an outside file fails as `relation_readable` and is not kept anyway.
- `DMS_ONTO_VERIFY_MEMO_TTL_S` caps how old a kept verdict can be: default 300 s, at most 3600. The TTL is only a ceiling. Invalidation comes from the lake state.
- With the flag off, the path opens the lake and verifies exactly as before.
- 2026-12-24, on merge with `main`: the plain lane's join gate (`ai_floor._join_rule`) gained its own per-ask `verify`. It goes through the same memo. The confirmed-definitions view (`onto_view.build_view`) also verifies on each call, behind its own flag, and is not memoized here.

## What the Databricks sources taught, and where each item went

The founder pointed at OntoBricks, Ontos, genie-ontology-readiness, the Unity Ontology
blog and Unity Catalog OSS. The PRD Agent split the request on 2026-12-20. There is no
new epic and no PRD widening.

| Learning | Source | DMS slice | Route |
|----------|--------|-----------|-------|
| A large ontology needs a single-flight cache and build-time indexes, not a recompute per read | OntoBricks (graph cache, BuildScheduler, concurrency gate) | (a) this PR | Build now, flag off |
| Approved mappings drift when the source renames or drops a column | OntoBricks schema-drift warnings | (c) A drift check: an approved item names a relation or column the lake no longer has. Show it as `stale`, never drop it silently | Next, existing work |
| Context inherits permissions: a snippet shows only if the caller can read every table it links | Unity Ontology, UC OSS ontology | (e) Ontology items that name ungranted tables never reach a prompt | EPIC-003 / F5, its own PR |
| A sync that would remove more than 10 items and more than 75% of them is refused | UC OSS snippet fail-safe | (d) A re-derive fail-safe for steward-approved items | Needs a DR to name the thresholds (hard rule 6) |
| Readiness is pillars with remediation, and a pillar it cannot read is "unavailable", never 0 | genie-ontology-readiness | (b) A Space readiness report measured on rows, under FDE-ADVISOR-01. This PR takes only the "unavailable, never 0" rule: an unread check is never kept | Later. No 0-100 headline score (F60/F66 class) |
| Agents only draft; stewards publish one active version | Unity Ontology, OntoBricks | Already on main (proposed/approved/revoked items, one active version per source) | No work |
| A catalog product, Ontos roles and contracts, OWL/R2RML export, an MCP ontology server | Ontos, OntoBricks | None | Declined (F60, F66, F88) |

## Not proven

- The 2M x 60 bench ran on one laptop with DuckDB 1.5.6, not on the VM or against a customer lake.
- No live Space ask was run with the flag on. The answer-path tests use the hostile-schema fixtures (`tests/test_hostile_schema_a2.py`) through `maybe_generative_ask`.
- The memo is per process. Several API processes serving one lake each measure once.
- `_orphan_decision` swallows a failed child count and keeps `fk_intact`. Under a transient error that stricter verdict can be kept until the next write or the TTL. It refuses; it never answers wrong.

Not PASS: no live run.

# Ontology readiness at scale

Default-off harness (`DMS_ONTO_READINESS`). Unset, `0`, and `false` keep every
new route returning `404 onto_readiness_disabled`. Existing ask, ingest, and
Studio paths are unchanged.

This package does not write answers, SQL templates, or dataset-specific rules.
It scores whatever Space snapshot it is given, ranks competing definitions by
authority, checks candidate SQL against declared contracts, and turns scorecard
gaps into a sequenced plan.

## Flag

`DMS_ONTO_READINESS=1` (exact digit) enables the routes. Any other value is off.

## Routes

Mounted at `/api/onto-readiness`:

- `POST /assess` -- 7-pillar read-only scorecard (0-100 plus maturity band)
- `POST /rank` -- OntoRank plus conflict diagnostics
- `POST /verify-sql` -- sqlglot AST checks against join graph and metric contracts
- `POST /plan` -- model-written remediation plan; without a model hop, the
  scorecard gap codes in score order (no action prose)
- `POST /export` and `POST /import` -- JSON-LD, Turtle, ODCS JSON/YAML

Assess, rank, verify, export, and plan are reads (`compliance_gate` with
`mutation=False`). Import is a mutation.

## Seven pillars

Equal weight. Missing optional signals mark that pillar `available=false` and
score 0; the rollup still returns.

1. `schema_coverage` -- tables, columns, types
2. `semantic_descriptions` -- table and column descriptions / business names
3. `identity_grain` -- primary keys or declared grain
4. `join_graph` -- verified relationships vs a spanning tree
5. `metric_contracts` -- formula, grain, optional SLO
6. `authority_glossary` -- governed terms; conflicts penalize
7. `verification_evidence` -- verified queries, verification SQL, samples

Bands: nascent (0-19), emerging (20-39), defined (40-59), managed (60-79),
optimized (80-100).

## OntoRank

Order: `certified > steward_approved > verified_query > auto_learned > inferred`.
The higher-authority definition of a term wins. Disagreeing formulas or
definitions still emit a `ConflictDiagnostic`.

## SQL verifier

sqlglot parse (DuckDB, then Postgres, then Spark, then generic). Diagnostics:

- `undeclared_join` -- join pair missing from the snapshot relationship graph
- `fanout` -- aggregate of a one-side column over a many-side join
- `grain_mismatch` -- GROUP BY outside grain union allowed dimensions
- `metric_formula_mismatch` -- warning when the contract formula is absent

## Planner routing

Never requires `OPENVAULT_URL`. Does not read or pass provider keys
(`ANTHROPIC_API_KEY` included). Provenance is always on the plan (`provider`,
`route`, `fallback_used`, `attempts`).

1. NAS Claude Code Sonnet shim: `DMS_LLM_DIRECT=1` / `CLAUDE_SHIM_URL` / `CLAUDE_SHIM_CMD`
2. Cursor shim: `CURSOR_SHIM_URL` / `CURSOR_SHIM_CMD`
3. No model hop: return the report's gap codes in score order (`action` empty)

A failed primary is recorded and the next hop is tried. The swap is never silent.
The model writes action text. The no-model path does not.

## Boundary

Does not touch `packages/executor/dms_executor/{generative_ask,lake_registry,verify_memo,ontology}.py`
or the live ontology memo session. Complementary to that work: this package is a
read-only scorecard, ranker, contract check, and interchange layer.

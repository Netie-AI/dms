# DMS_COLD_AI_ONLY

Keywords: DMS_COLD_AI_ONLY, cold start, unseen database, rule_served, take_plain, fall-through, ai_path_unavailable, NL-107

Main idea: Default-off flag. On, a Space with no approved structural ontology, no verified queries, and no learned SQL cannot be served by L1 / compile / word lanes after the AI path misses. Named abstain `ai_path_unavailable`. Flag off is byte-identical to main. Live accuracy unmeasured. Not PASS.

PREFLIGHT: PARTIAL. Hits `2026-12-12_plain-path-default.md` and `2026-11-28_slim-rules-legacy.md`. No prior cold-AI-only flag.

## Stores

Cold is store-shaped, not question words. Approved ontology uses
`has_approved_ontology_for_space` (this Space or tenant_wide; not pii tags).
Verified queries: `list_verified_queries` on the serving file. Learned SQL:
`has_saved_for_space` when `DMS_LEARNED_MEMORY=1`. Eval mode cannot prove cold.

## Gap on main

`DMS_PLAIN_PATH` already runs first. `take_plain` returns None on no model /
dead first hop, then `DMS_RULES_LEGACY` (default on) serves. Generality counts
that as `rule_served`.

The hold runs only inside `if allow_gen and granted` after take_plain /
floor miss. An empty grant on the product lane still reaches Cortex
(GRANT-READ-02). Putting it after that block abstained document-only
Spaces as `ai_path_unavailable` and skipped the Cortex ask.

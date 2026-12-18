# DMS-HYBRID-RETRIEVE-01

`DMS_HYBRID_RETRIEVE` is off unless the value is the digit 1. This PR is a library plus a CLI. It is not wired into `/ask`, `plain_path`, or `ai_floor`. Flag off and flag on, `build_schema_context` bytes match.

Retrieval indexes granted tables, columns, and values the value_link PII gate positively clears. Ungranted tables never enter the index. DuckDB FTS and VSS are LOAD-only (never INSTALL). Missing extensions or weights fall to `token_bm25`. FlagEmbedding (MIT) and sentence-transformers (Apache-2.0) are optional extras; weights load only from a local path. Offline eval: `python scripts/bench/hybrid_retrieve_eval.py --self-check`. Live BIRD Mini-Dev unmeasured here. Not PASS.

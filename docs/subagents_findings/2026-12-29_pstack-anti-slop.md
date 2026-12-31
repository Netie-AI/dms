# pstack anti-slop (DMS)

**Keywords:** pstack, shrink-only, bug_log, lookup_ingest_watermarks, python-pptx, SQLite, DuckDB, double-count, empty-count, abstain badge

Main idea: Port the deck-engine pstack idea (not its deck rules) to DMS. Rank recurring agent mistakes, make each one impossible by architecture or types first, then an AST lint whose message says how to fix it, plus a prove fixture. Existing hits are listed; the set can only shrink. `bug_log.py` from #1146 checks BUGS.md. Fast CI job `pstack`; lint-type-test still waits. Not PASS.

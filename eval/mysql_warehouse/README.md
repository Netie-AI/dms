# MySQL warehouse question pack (cold, 40 questions)

Management questions a Malaysian warehouse operator asks of a live MySQL 8 database,
with gold SQL in **MySQL dialect** and gold answers computed by running that SQL on the
deterministic seed in [`scripts/demo/mysql_warehouse/`](../../scripts/demo/mysql_warehouse/README.md).
Eval fixture only: nothing in `packages/` or `apps/` reads it.

| File | Content |
|------|---------|
| `tuning/questions.yaml` | 25 questions: id, category, question, gold SQL |
| `heldout/questions.yaml` | 15 held-out questions, same shape |
| `tuning/gold_answers.json`, `heldout/gold_answers.json` | columns, row count and rows per id, plus the engine that produced them |
| `SPLIT.json` | the held-out ids, the split method and its seed |
| `seed_fingerprint.json` | row count and sha256 of every seed table, and the dump's sha256 |
| `MANIFEST.json` | sha256 of every file above, and a root hash |
| `gold.py` | reproduce or check the gold, verify the split |
| `dialect_probe.py` | the measurements behind `docs/eval/MYSQL_DIALECT_GAPS.md` |

Categories: stock on hand, inventory value, slow movers, stockout risk, supplier lead time,
order fill rate, inventory accuracy (cycle counts and adjustments), movement trends.

## Held-out rule

The 15 held-out questions are **score-only**. Never use their text, SQL or answers to tune
prompts, context, ontology, verified examples or code, and never quote them in a PR, review,
finding or commit (CLAUDE.md, Claude Code sessions, rule 3). Tune on `tuning/` only.
The split is `gold.heldout_split`: stratified by category with largest-remainder quotas,
then `random.Random(20261218).sample` within each category over sorted ids. Every category
has held-out coverage. `MANIFEST.json` freezes the files; any edit shows.

This pack sits inside the repo because the ticket asked for it there. The repo's own
precedent for a scored held-out pack is an external repo frozen by a manifest
(`scripts/score_heldout.py`). Moving `heldout/` out of the tree is a Lead decision.

## Commands

```bash
# Gold reproduces from the seed (DuckDB; MySQL gold SQL transpiled by sqlglot). Exit 1 on drift.
python eval/mysql_warehouse/gold.py --engine duckdb --check

# Split and manifest
python eval/mysql_warehouse/gold.py --verify-split

# On a loaded MySQL 8 (scripts/demo/mysql_warehouse/README.md): fingerprint first, then
# the gold SQL exactly as written
MYSQL_WH_PASSWORD=... python eval/mysql_warehouse/gold.py --engine mysql --check

# Re-cut the gold after a deliberate seed or SQL change (rewrites the MANIFEST too)
python eval/mysql_warehouse/gold.py --engine duckdb --write
```

## How far the gold is proven

- `verified_on_mysql` is `false`: the gold was computed on DuckDB 1.5.6 from the MySQL SQL
  via sqlglot 27.29.0, because the builder sandbox has no MySQL server.
- `tests/demo/test_mysql_warehouse.py` recomputes several tuning answers in plain Python
  from the generated rows, with no SQL and no transpiler, and they agree.
- The gold SQL avoids the constructs that the transpile gets wrong (see the gaps doc). It
  keeps ONLY_FULL_GROUP_BY-clean grouping and fixed dates (no `CURRENT_DATE`).
- The Lead's `--engine mysql --check` is the step that sets `verified_on_mysql`. A mismatch
  there is a dialect finding for ticket 97, recorded before any gold is re-cut.

Numbers are compared with `scripts/oracle_row_match.rows_mismatch_reason`: scale from the
SQL's `ROUND`, order only when the SQL has `ORDER BY ... LIMIT`.

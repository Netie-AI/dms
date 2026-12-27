# UNION ALL SELECT * column-order wrong total

Keywords: UNION ALL, SELECT *, column order, BY NAME, ingest grouping, 460, 1120

Main idea: DuckDB binds `UNION ALL SELECT *` by position. Two monthly files with the same names in a different order then mix columns, so `SUM(amount)` can return 460 for a true 1,120. Ingest grouped by ordered headers and projected by index, so the same mix could land in `bronze.<stem>`. Fix: group by the sorted name set and project by name; rewrite a star union to `UNION ALL BY NAME` on DuckDB execute (`run_readonly`, plain `_execute`, `Db.run`, `execute_space_sql` lake/federated, `demo_warehouse.execute_sql`). Fast skip is `union` in the text. A comment-aware scan turns `FROM t` and `TABLE t` arms into `SELECT * FROM t` before parse; `(` after a function name is not an arm (so `TRIM(FROM ident)` stays). Dollar-quoted strings are skipped. An unparseable DuckDB UNION is rewritten to `BY NAME` with a trailing space, never run positionally. Explicit-column unions stay positional. Only a CTE union whose right arm reads that CTE is left as a recursive union.

Not PASS: live customer files unmeasured.

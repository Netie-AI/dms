# UNION ALL SELECT * column-order wrong total

Keywords: UNION ALL, SELECT *, column order, BY NAME, ingest grouping, 460, 1120

Main idea: DuckDB binds `UNION ALL SELECT *` by position. Two monthly files with the same names in a different order then mix columns, so `SUM(amount)` can return 460 for a true 1,120. Ingest grouped by ordered headers and projected by index, so the same mix could land in `bronze.<stem>`. Fix: group by the sorted name set and project by name; rewrite a star union to `UNION ALL BY NAME` on the DuckDB execute path. Explicit-column unions stay positional. Recursive CTEs are not rewritten.

Not PASS: live customer files unmeasured.

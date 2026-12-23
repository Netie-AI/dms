# MySQL vs DuckDB dialect gaps that can break DMS answers

Ticket 96 (audit only). **Nothing here is fixed in this change; ticket 97 owns the fixes.**
Line references are to `main` at 49243f3a. The fixture that exercises these gaps is
`scripts/demo/mysql_warehouse/` (seed) and `eval/mysql_warehouse/` (40-question pack).

## How to reproduce

```
python eval/mysql_warehouse/dialect_probe.py
```

The probe runs each statement on DuckDB 1.5.6, shows what sqlglot 27.29.0 emits in each
direction (sqlglot is the only translation layer DMS has), and prints the MySQL 8.0 result
next to it. The MySQL column is documented MySQL 8.0 behaviour. It was **not** run: this
sandbox has no MySQL server. The Lead can confirm it with the live MySQL leg in
`scripts/demo/mysql_warehouse/README.md`.

## Where MySQL SQL meets DMS

DMS reaches a MySQL source on four paths. Each gap below says which one it hits.

| Path | What runs where | Dialect of the SQL | Code |
|------|-----------------|--------------------|------|
| **L** Landed (extract) | MySQL rows are pulled as text, typed, and landed in DuckDB bronze. Answers run on DuckDB | DuckDB (`SERVING_DIALECT`) | `db_connector.py:797` (every cell `str(v)`), `bronze.py:1589` (`duckdb_type_for`) |
| **C** Connect live read | Caller SQL is guard-checked, then run on MySQL inside a paging wrapper | MySQL (parsed `read="mysql"`) | `connectors.py:312` (`_dialect`), `connectors.py:328` (`guarded_reason`), `connectors.py:1048` (page wrapper) |
| **P** In-place pushdown | Model SQL is parsed as DuckDB, then sqlglot writes MySQL for the parts pushed to the source; the results are rejoined in DuckDB | DuckDB in, MySQL out | `inplace_query.py:1283` (parse as DuckDB), `inplace_query.py:1530`, `:1871`, `:1892` (`.sql(dialect=dialect)`) |
| **V** Verified queries and gold | Steward-approved SQL is stored and replayed in DuckDB dialect | DuckDB | `apps/api/dms_api/wiring.py:260` (`dialect=SERVING_DIALECT`) |

A customer on live MySQL usually writes their existing reports in MySQL. Path V and path L
expect DuckDB, so their SQL either fails to parse or, worse, parses and means something
else.

## Gaps

Status: **handled** (DMS gets it right today), **partial**, **missed** (no handling found).
"Silent" means it returns a plausible wrong number rather than an error, which is the
failure mode CLAUDE.md rule 12 and rule 13 call the most dangerous.

| # | Difference | MySQL 8.0 | DuckDB | Paths | DMS today | Status |
|---|------------|-----------|--------|-------|-----------|--------|
| 1 | Backtick identifiers | `` `a` `` quotes an identifier | parser error | C, P, L | Guard parses with `read="mysql"` (`connectors.py:344`). Pushdown and extract quote with backticks (`inplace_query.py:465`, `db_connector.py:753`). On L and V, MySQL-written SQL with backticks fails to parse in DuckDB; the error is fed back, not translated | handled on C/P, missed on L/V (error, not silent) |
| 2 | `DATE_FORMAT(d, fmt)` | MySQL format codes (`%b`, `%c`, `%e`, `%i` = minutes) | no `date_format`; `strftime` with C codes (`%M` = minutes, `%i` invalid) | L, V, P | No MySQL to DuckDB translation on L/V. sqlglot maps it to `STRFTIME` (probe `date_format`) but fails on a string literal argument and does not remap every format code. P (DuckDB to MySQL) maps `STRFTIME` back to `DATE_FORMAT` | missed on L/V |
| 3 | `DATE_ADD` / `DATE_SUB` / `INTERVAL` | returns `DATE` for a `DATE` input; `'2026-01-31' + 1 MONTH` = `2026-02-28` | `d - INTERVAL` returns `TIMESTAMP` | L, P | sqlglot output returns `TIMESTAMP` (probe `date_sub_type`). A grouped or displayed date becomes `2026-02-26 00:00:00`; an equality against a `DATE` column still matches. The gold runner normalises midnight timestamps to dates (`eval/mysql_warehouse/gold.py`, `norm_cell`) because of this | partial (display and type drift, values agree) |
| 4 | `ONLY_FULL_GROUP_BY` | on by default in 8.0: a non-aggregated column not in `GROUP BY` is error 1055. Off on many older or tuned servers, where MySQL returns an arbitrary row's value | always strict (binder error) | C, P | DMS never reads `@@sql_mode` (no match for `sql_mode` in `packages/` or `apps/`). Error 1055 is not in the MySQL error map (`schema_retry.py:62`), so the repair loop sees kind `other` and gets no column name to fix. On a server with the mode off the same SQL returns an arbitrary value with no error (silent) | missed |
| 5 | Integer division and its precision | `7 / 2` = `3.5000` (DECIMAL, `div_precision_increment` = 4 extra digits); `DIV` is integer division | `7 / 2` = `3.5` (DOUBLE); `//` is integer division | C, P, L | Both engines return a fraction for `/`, so the old integer-truncation trap does not apply. Precision differs: MySQL rounds each intermediate quotient to 4 extra digits, so `x / (y / 90)` gives a different figure than DuckDB (the gold SQL in this pack writes `x * 90 / y` for that reason, see `mwh_14` and `mwh_19`). Pushed SUMs are materialised as `DOUBLE` (`inplace_query.py:1854`), so a MySQL `DECIMAL` money total loses exactness in DuckDB | partial |
| 6 | Collation and case | default `utf8mb4_0900_ai_ci`: `'Shah Alam' = 'shah alam'` is true, accents ignored, `ORDER BY` is case-insensitive | binary: `=` is case-sensitive, `'a' < 'B'` is false | C vs L, P | A filter value that matches on MySQL (C, and the pushed `WHERE` on P, `inplace_query.py:1866`) matches nothing after landing (L). The same question can return a figure on one path and zero rows on another (rule 12). Top-N with ties and "first alphabetically" order differently. No collation is read from the source catalog (`_COLUMN_TYPES_SQL`, `db_connector.py:832` reads type only) | missed (silent) |
| 7 | `LIMIT` syntax | `LIMIT offset, count` and `LIMIT n OFFSET m` | `LIMIT n OFFSET m` only | L, V, C | MySQL `LIMIT 1, 1` is a parser error in DuckDB (probe `limit_offset_comma`); sqlglot rewrites it correctly. On C the paging wrapper wraps the statement in a derived table (`connectors.py:1048`). MySQL may drop an inner `ORDER BY` without `LIMIT` in a derived table, so page order is not guaranteed, and a statement with two output columns of the same name (`SELECT a.id, b.id`) is error 1060 inside a derived table though valid on its own | partial |
| 8 | Boolean is `TINYINT(1)` | `BOOLEAN` is `TINYINT(1)`; values 0 to 127 are legal; `WHERE flag` is true for any non-zero | real `BOOLEAN` type | L | `tinyint` lands as `BIGINT` (`bronze.py:1540`, `:1594`), so `is_active = 1` works and `is_active = TRUE` compares a BIGINT with a BOOLEAN (DuckDB: `2 = TRUE` is false, `1 = TRUE` is true). `TRUE + 1` is an error in DuckDB (probe `boolean_literal`). `BIT(1)` is declared `BOOLEAN` (`bronze.py:1572`) but the extract writes `str(v)` (`db_connector.py:797`) and pymysql returns `BIT` as bytes, so the text is `b'\x01'`, which cannot convert; the column is expected to stay VARCHAR (not run against MySQL) | partial |
| 9 | `DAYOFWEEK` / `WEEKDAY` | `DAYOFWEEK` Sunday = 1; `WEEKDAY` Monday = 0 | `dayofweek` Sunday = 0; `weekday` same as `dayofweek` | L, P | sqlglot passes `DAYOFWEEK` through unchanged in both directions (probe `dayofweek`). A "sales on Saturdays" filter is off by one day with no error | missed (silent) |
| 10 | `WEEK` / `YEARWEEK` | `WEEK(d)` mode 0 (Sunday start, week 0 exists) | `week` is ISO | L, P | `WEEK('2026-01-01')` is 0 on MySQL and 1 after transpile (probe `week`). Weekly trends shift by a week at year boundaries | missed (silent) |
| 11 | `CONCAT` with NULL | `CONCAT('a', NULL)` is NULL | `'a'` | L, P | Unchanged by sqlglot (probe `concat_null`). A label built with CONCAT shows a value on DuckDB where MySQL shows NULL | missed (silent) |
| 12 | `COUNT(*) FILTER (WHERE ...)` | not supported | supported | P | sqlglot writes it unchanged for MySQL (probe `filter_clause`), so a pushed aggregate is a MySQL syntax error. Error, not silent | missed |
| 13 | `GROUP_CONCAT ... SEPARATOR` | supported | parser error | L, V | sqlglot maps it to `LISTAGG` correctly; no MySQL to DuckDB translation runs on L/V | missed on L/V (error) |
| 14 | `TIMESTAMPDIFF(MONTH, ...)` | whole months elapsed | `date_diff('month')` counts boundaries | L | After transpile the string-literal call fails to bind; on columns it would count month boundaries (Jan 31 to Feb 28 is 0 on MySQL, 1 on DuckDB) | missed (silent on columns) |
| 15 | Server read-only | `transaction_read_only` session variable | n/a | C, extract | Handled: `SET SESSION TRANSACTION READ ONLY` plus `START TRANSACTION READ ONLY` (`connectors.py:759`, `:761`; `inplace_query.py:277`, `:281`), and `transaction_read_only = 1` behind `DMS_HARNESS_SEC` (`harness_sec.py:400`, used by `db_connector.py:320`). The guard refuses writes, a second statement, `SELECT ... INTO` and `FOR UPDATE` (`connectors.py:328`). `scripts/demo/mysql_warehouse/connect_proof.py` proves all three layers | handled |
| 16 | `EXPLAIN FORMAT=JSON` cost | `query_block.cost_info.query_cost` | n/a | C | Read by `plan_cost` (`connectors.py:398`) and `_find_cost` (`query_cost` key). Handled | handled |

## What this means for the warehouse pack

- Every gold SQL in `eval/mysql_warehouse/` is MySQL dialect and avoids gaps 2 (string
  literals), 9, 10, 11 and 14 on purpose, so the DuckDB-transpiled gold equals what MySQL
  returns. The gaps are left in the questions themselves: a question asks "by day of
  week", "by month", "at Shah Alam DC". A model that writes `DAYOFWEEK`, `WEEK` or a
  lower-case warehouse name hits gaps 6, 9 and 10.
- Gold was computed on DuckDB (`verified_on_mysql: false` in each `gold_answers.json`).
  `gold.py --engine mysql --check` runs the same SQL untranslated on MySQL. Any mismatch it
  reports is a dialect finding for ticket 97 and must be recorded before gold is re-cut.
  Gap 5 is the most likely source: MySQL rounds intermediate quotients, and a
  half-way `ROUND` on DECIMAL can land one cent away from DuckDB's DOUBLE.

## Not a gap

- `IFNULL` maps to `COALESCE`, `STR_TO_DATE` to `STRPTIME`, `DATEDIFF` to `DATE_DIFF('DAY')`
  with the arguments swapped correctly, `LAST_DAY` exists in both on DATE columns.
- `ROUND(2.5)` is 3 on both for exact DECIMAL literals.
- `ILIKE` and `DATE_TRUNC` pushed to MySQL are rewritten to working MySQL (probe).

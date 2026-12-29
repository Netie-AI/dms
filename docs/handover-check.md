# Handover check

Proves, before an old system is switched off, that every record it holds
arrived in the new one. A forward-deployed engineer (FDE) runs it; a data
steward approves the mapping it uses.

It reads both systems and writes a report. It never writes to either system,
never moves data between them and never calls an AI model.

## Run it

1. Put the two sides in the engagement folder's `engagement.yaml`:

   ```yaml
   handover:
     mapping: handover_map.yaml
     old: {landed: old.duckdb}            # a landed DuckDB copy, or a live source:
     new: {kind: postgresql, host: 10.0.0.5, database: erp, user: ro_check,
           password_env: NEW_DB_PASSWORD}
     max_rows: 5000000                    # per table; a longer table is BLOCKED
     memory_limit: 2GB                    # DuckDB limit for the comparison
   ```

   A live side is read through the same read-only connector as `connect`
   (`dms_executor.db_connector`): SQL Server, PostgreSQL, MySQL, or SQLite under
   `DMS_SQLITE_SOURCE_ROOT`. Use a SELECT-only login. The password stays in the
   environment variable `password_env` names; never in a file.

2. Copy `scripts/fde/templates/handover_map.yaml` into the folder and fill it in
   with the steward: every old table and column to its new table and column, the
   key of each table, and any format rule. The steward then writes their name in
   `approved_by` and the date in `approved_at`.

3. Run:

   ```bash
   DMS_FDE_KIT=1 python scripts/fde/kit.py handover --engagement acme/
   DMS_FDE_KIT=1 python scripts/fde/kit.py handover --engagement acme/ --show-values
   ```

   `DMS_FDE_KIT` must be the digit `1`; anything else refuses and writes nothing.
   Exit 0 is PASS, 1 is FAIL, 3 is BLOCKED (a person must act), 2 is a config error.

4. Read `runs/<stamp>-handover/report.md`, then `findings/<nn>-<old>-<new>.csv`
   for each table and `findings/links.csv`. A live run leaves the landed copies
   in `work/`; delete that folder after the sign-off.

## What it checks

| Check | Passes when |
|---|---|
| K13.01 | The mapping is valid and names who approved it and when (not in the future). |
| K13.02 | Every table and column on both sides is mapped, or listed as `not_moved` / `new_only` (tables: `not_moved_tables` / `new_only_tables`) with a reason. Otherwise the report lists what is unmapped on each side and nothing is read. |
| K13.03 | Every mapped table was read in full. A table cut by `max_rows` or that could not be read is BLOCKED and claims no missing or extra row. |
| K13.10.nn | Per table, by key: no missing row, no extra row, no duplicate the move made, no changed value. |
| K13.20.nn | Per table, the total of each numeric column, per value of its declared `unit` column (currency or unit), and the row count behind it, are equal. |
| K13.30 | Every declared link that resolved in the old system still resolves in the new one. |
| K13.40 | A merged new table holds no row whose discriminator matches no declared old table. |

Finding kinds in the CSV:

- `missing_row`, `extra_row`, `changed_value`, `duplicate_row` (a key unique in
  old that appears more than once in new): the move's fault, FAIL.
- `old_duplicate_key`, `old_null_key`: already in the old system, reported as
  "already there". Their rows are compared as whole rows; only a difference
  (`duplicate_key_rows_differ`, `null_key_row_missing`, `null_key_row_extra`)
  fails.
- `blocked`: the table was not compared; the note says why.

A table with no declared key (`key: []`) is BLOCKED with that reason. The kit
never guesses a key.

## Format rules

Real migrations change formats. A difference matches only when the mapping
declares a rule for that column; the kit never guesses one. The report counts,
per column, the rows that matched only because of a rule (`matched_by_rule`).

| Rule | Effect, on both sides unless stated |
|---|---|
| `trim` | Leading and trailing space, tab, CR, LF and no-break space are ignored. |
| `{case: ignore}` | Upper and lower case are the same. |
| `leading_zeros` | `007` is `7`. |
| `{value_map: {"Y": "Active"}}` | The old value is read as the new one. Quote every key and value. |
| `{date_format: "%d/%m/%Y"}` or `{date_format: {old: "%d/%m/%Y"}}` | Text is read as a date with that format. A value that does not parse never matches. |
| `{scale: 2}` | Numbers are compared rounded to that many decimals. |

Without a rule, equal types compare as values (`10.5` equals `10.50`) and
different types compare as text (`7` equals `'7'`, not `'07'`).

`filter_old` / `filter_new` declare which rows were meant to move (for example
only open invoices). An old-side filter that keeps no row is BLOCKED: it is
most often a misspelt value.

## Personal data

By default the findings show keys, column names and counts only. Old and new
values are written only with `--show-values`. A column `dms_core.pii` reads as
personal (name, IC, email, phone, account, date of birth and the rest) is
masked as `DMSMASK_<kind>_<nn>` everywhere, keys and totals included, even with
`--show-values`. The same value gets the same token within one run. Treat the
`findings/` folder as customer data all the same.

A findings cell a spreadsheet would run as a formula (`=...`) is written with a
leading apostrophe. Long text is written whole; a spreadsheet may cut a cell
past 32,767 characters, so read long values with a CSV tool.

## What it does not check

- **Time zones.** A naive local time in the old system against the same instant
  stored in UTC is reported as changed. There is no time zone rule yet.
- **Unicode normalisation.** `é` as one code point and `e` plus a combining
  accent are reported as different. There is no normalisation rule yet.
- **NULL against empty text** is reported as changed; no rule maps one to the other.
- **Columns that were not mapped** are refused, not compared. A column listed as
  `not_moved` or `new_only` is not checked at all.
- **Rows the filters leave out** are counted but not compared.
- **Business meaning.** It proves the records match the mapping the steward
  approved. A wrong mapping that was approved is checked as written.
- **Changes after the read.** It compares what both systems held when they were
  read. Freeze the old system, or read both at a quiet moment.
- **The new system's own logic** (screens, workflows, reports) is out of scope.
- **Tables with no usable key** are BLOCKED; their rows are not compared.
- A link (`links`) is checked only when it is declared, and only on the new side
  against what already resolved in the old one.

## Scale

`scripts/fde/handover_scale.py` builds two 1,000,000-row by 12-column files with
planted faults and runs the check under a 2 GB DuckDB memory limit. It is a
measured run, not part of the test suite:

```bash
python scripts/fde/handover_scale.py --rows 1000000 --work /tmp/hv-scale
```

Spill files go under `handover.temp_dir`, or `runs/<stamp>-handover/work/spill`.

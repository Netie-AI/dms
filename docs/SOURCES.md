# Connected sources

What DMS can read, what was proven, on what, and when. **The table is what may be said to a customer. Nothing beyond it.** Change a row only with a test run that shows it.

"Proven" means: read through DMS and compared with the same figure worked out by SQL (or by the generator of the file) at the source. No model took part: the SQL was scripted, so this proves the path to the data, not how well a model writes SQL.

| Kind | Built | Proven against, and when | Limits | Missing |
|------|-------|--------------------------|--------|---------|
| PostgreSQL | Live and daily copy | Real PostgreSQL 16.15, 2026-12-23. 17 tables and views, 288,539 rows, two schemas | Copy: 5,000,000 rows a table, a longer one is cut and says so. Live: no row limit | Other versions, PgBouncer, a managed cloud service |
| MariaDB, and MySQL through the same driver | Live and daily copy | Real MariaDB 10.11.14, 2026-12-23, and MySQL 8.0.46, 2026-12-25. 16 tables and views, 287,762 rows | As PostgreSQL. One database for each source | TLS on MySQL 8.0, MySQL 5.7 and 8.4, a managed cloud service |
| Files in Amazon S3 (CSV, Parquet) | Live and daily copy, `DMS_CONNECT_S3` | moto (a stand-in for S3), 2026-12-23. Files of 209 MB and 215 MB, 2,400,000 rows, a folder of 2,300 files. Signature equal to botocore's | 512 MB a table (`DMS_OBJECT_TABLE_MB`), 100,000 objects a listing. Over either: refused by name, never a part total | **A real AWS account.** Temporary (session) keys, assumed roles, Excel and JSON files |
| Files in Azure Blob (CSV, Parquet) | Live and daily copy, `DMS_CONNECT_AZURE` | Azurite (Microsoft's own stand-in, which checks signatures), 2026-12-23. The same files, a folder of 5,100 files | As S3 | **A real Azure account.** SAS tokens, Entra ID. The Data Lake (`.dfs.`) list ran against a double only |
| SQL Server, Azure SQL | Daily copy and live | Live questions only: real SQL Server 2022 in CI, 2026-12-25, see below. The connect page and the copy were not run by hand | As PostgreSQL. Live: 2017 or later is asked whole questions | Azure SQL. Needs `pyodbc` and Microsoft's driver on the machine |
| Oracle | connect-v2 API only, `DMS_CONNECT_ORACLE` | **Not proven here.** | See [CONNECTORS_GAUSS_ORACLE.md](CONNECTORS_GAUSS_ORACLE.md) | Not on the page |
| GaussDB, openGauss | connect-v2 API only, `DMS_CONNECT_GAUSS` | **Not proven here.** | As above | Not on the page |
| Salesforce | connect-v2 API only, `DMS_CONNECT_SALESFORCE` | **Never run against a Salesforce org.** Recorded replies only | One page of 1,000 rows | Not on the page |
| SQLite file on the server | Daily copy and live | Unit tests | Only under `DMS_SQLITE_SOURCE_ROOT` | Not on the page |

Not built: Google Drive, SharePoint, BigQuery, Snowflake, SAP, Amazon Seller Central, and anything else not in the table.

## Turning it on

`DMS_SOURCES_PAGE=1` puts **Connected sources** in Studio in place of the older extract form, and starts the daily copies. Off (the default) neither exists. Migration `0018_source_settings` runs at start.

1. Studio, choose the Space, **Connected sources**.
2. Choose the kind. Type the address, the database, and a login that may only read.
3. **Test the connection**. A login that works is kept in OpenVault. DMS keeps its reference and never shows the login.
4. Tick the tables this Space may read. Only those can be asked about.
5. Live or a daily copy, a name, **Connect**.

A login that may only read, for the owner of the database to run:

```sql
-- PostgreSQL
CREATE ROLE dms_reader LOGIN PASSWORD '...';
GRANT USAGE ON SCHEMA public TO dms_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO dms_reader;
-- MySQL, MariaDB
CREATE USER 'dms_reader'@'%' IDENTIFIED BY '...';
GRANT SELECT ON books.* TO 'dms_reader'@'%';
```

## Live or daily

| | Live | Daily copy |
|---|---|---|
| The figure is from | this minute | the last copy; the page says when |
| Load on the source | each question | one read a day |
| Source is down | the answer says which source was not read, and gives no figure from it | answers go on from the last copy |
| Consistent | one statement sees one moment. A question over two servers sees two | every table of one copy is from one moment (PostgreSQL, MySQL, MariaDB). S3 and Azure: each file is whole |

A copy is read to local disk first and swapped in at once. If the line drops, the old copy stays. A failed copy is tried again within the hour.

## What a live question means

The model writes DuckDB SQL. DMS writes it again for the server, and only the forms that were compared with DuckDB on a real server are sent. Anything else (a median, `arg_max`, a regular expression) is worked out in DMS from the columns it needs, read with the filters that can be sent. Over 500,000 rows that read is refused, with what to write instead.

Compared on 2026-12-25 with `tests/fixtures/same_meaning_corpus.py`: over 200 questions for each server, on 90 made-up tickets full of NULLs, month ends, leap days, midnights, parts of a second and look-alike texts. The same rows were asked in DuckDB. The counts are questions.

| Server | | Same answer | Same value, other form | Wrong value | Error |
|---|---|---|---|---|---|
| MariaDB 11 | before | 90 | 18 | 76 | 28 |
| | now | 212 | 0 | 0 | 0 |
| MySQL 8.0 | before | 90 | 18 | 77 | 27 |
| | now | 212 | 0 | 0 | 0 |
| PostgreSQL 16 | before | 147 | 4 | 33 | 33 |
| | now | 217 | 0 | 0 | 0 |
| SQL Server 2022 | before | 88 | 1 | 46 | 78 |
| | now | 213 | 0 | 0 | 0 |

`fde-engines.yml` runs this on every change to it, with 600 random statements for each server. One wrong value fails the job. MariaDB 10.11 gives the same result as 11.

What a customer may notice:

* **Text is compared letter by letter, as in the copy.** `'Paid'` is not `'paid'` and not `'Paid '`, also on MySQL and SQL Server, where the server itself would say they are equal. `LOWER(x) = 'paid'` finds both.
* **A division by zero is refused** and the model is asked to write `NULLIF`. It was an empty cell.
* "Today" and "now" are the clock of the connected server when the question reads one server.
* A MySQL older than 8.0.17 and a MariaDB older than 10.2 are asked no text comparison: the text column is read and compared here. **No such server was run.**

## What happens to values

* A whole number past 2^53, and a decimal with more digits than a float holds, is text in an answer's rows, so no digit is lost on the way to a browser. An answer that states such a figure rounded is refused.
* A column gets the type the source declares while every value fits. The first that does not makes the whole column text, and the receipt names it. Nothing is rounded.
* CSV has no types. `00123` stays a code, `03/04/2025` stays text (nobody said which part is the month), `1.50` is a decimal, `2025-04-03` is a date.
* A time with a zone keeps it as text in a copy. A MySQL `TIMESTAMP` is on the server's own clock.
* `infinity` dates and `0000-00-00` stay as text. Binary is shown as hex.

## The encrypted line

On the page: checked certificate (default), encrypted without the check, or not encrypted. The check uses the machine's own list of authorities. For a company's own authority, add it to that list, or point `SSL_CERT_FILE` at it.

The connect-v2 API has only on (encrypted, not checked) and off.

## Running the proof

```
DMS_TEST_SOURCES_PG='{"host":"localhost","port":5432,"user":"postgres","password":"..."}' \
DMS_TEST_SOURCES_MY='{"host":"localhost","port":3306,"user":"root","password":"..."}' \
DMS_TEST_SOURCES_CA=/path/ca.crt DMS_TEST_AZURITE_PORT=10000 DMS_TEST_OBJECTS_BIG=1 \
python -m pytest tests/test_sources_live.py tests/test_sources_page.py tests/test_object_sources.py -q
```

An admin login of a throwaway server: the tests make a company (`tests/fixtures/trading_seed.py`), a read-only login and a login with no rights, and drop them. Without the variables the live cases skip. S3 needs `moto[s3,server]`; Azure needs Azurite (`npm i azurite`).

## Opening the lake file

A business page read the lake file once for every figure. It now keeps one reading lease (`lake_registry.hold_lake_reads`). Measured 2026-12-23 on a 424 MB file with 1,500 tables, median of 7: 33 openings and 5.2 s before, 1 opening and 0.9 s after. The lease is given up at once when a writer asks, and after one second with nothing running. `DMS_ASK_LAKE_HOLD=1` does the same for an ask; it is off because the ask path is `tier:full`.

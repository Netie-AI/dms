# BUGS

Bugs seen while doing something else. One line each, newest last. Not a backlog: a cause with
three open lines, or one that came back, becomes one GitHub issue and one fix at the root.

```
- [open] 2026-12-27 src/export.py:88 | empty-input | empty list exports no header, should export it
- [#412] ...                          one ticket for the whole cause
- [fixed: tests/test_export.py] ...   the test or lint that stops the cause coming back
```

No security holes, keys or customer data here. Keep fixed lines: they show a cause coming back.
What is due: `python D:\Netie\scripts\bug_log.py --repo .`
- [fixed: tests/test_conn_pool_01.py::_other_tests_do_not_pause_the_clock] 2026-12-27 tests/test_conn_pool_01.py:1638 | gc-pause-in-timed-test | the deadline probe timed out in 4 of 7 runs with five shards: one garbage collection over the 2.3 million objects of the whole shard stopped the process for 1.7 to 2.6 s
- [fixed: tests/test_sqlite_filter_probe_01.py] 2026-12-27 packages/executor/dms_executor/stated_values.py | sqlite-clause1-duckdb | a SQLite file's clause-1 probe used DuckDB serving connections (enable_external_access=false; image cannot INSTALL sqlite into /.duckdb) and ended in "I could not check"; stated_values now opens .sqlite with stdlib sqlite3
- [open] 2026-12-27 apps/api image, user 1200 | duckdb-extension-missing | DuckDB cannot load postgres or mysql there (it wants to create /.duckdb), should carry the extensions or say that this source cannot be asked
- [open] 2026-12-27 OpenVault route for DMS on the demo | rate-limited-asks | with 3 people asking at once 12 of 28 questions got "The AI service is busy" (429); one at a time none did, should queue or allow a small team
- [open] 2026-12-28 apps/api/dms_api/routes/health.py:240 | slow-liveness | /health asks Cortex, OpenVault and the database one after the other; it took 2 to 9 s on a busy NAS, so Docker's 5 s check called a working API unhealthy, should have a liveness route that asks nobody
- [open] 2026-12-28 packages/executor/dms_executor/plain_figures.py | open-prs-disagree | #1148 (which carries #1141) with #1151 fails 13 of their own tests, each passes alone; settle which rule wins for a month total before merging both
- [open] 2026-12-28 scripts/verify/mock_company/up.sh (#1110) | test-data-reloaded | it deletes and reloads both mock databases on every start, should start the ones that exist
- [open] 2026-12-30 packages/executor/dms_executor/plain_figures.py:1534 | clumsy-fallback | a right figure is led by "I could not check the figures in that answer, so I did not give it", then gives it; seen once in 28 live asks, should say the figure comes straight from the query

- [open] 2026-12-27 tests/test_plain_path_01.py:683 | wall-clock | test_no_model_existing_path_still_answers asserts < 5.0 s; 8.4 s on a loaded shared host (seen on unchanged code), passed on rerun; fails on main too (9.2 s, run 2026-12-27)
- [open] 2026-12-27 apps/ui/src/lib/publicEnv.test.ts | shell-escape | "escapes quotes and a script closer" gets a\"b\c, wants a\"b\\c on this host; files untouched by COMPANY-RULES-01, base run not done
- [open] 2026-12-27 apps/api/dms_api/auth_sso.py:937 | no-sentence | with DMS_SSO=1 a non-steward's POST gets 403 {"code": "role_forbidden"} and no message; each page must map the code itself (the rules page does, companyRules.ts)


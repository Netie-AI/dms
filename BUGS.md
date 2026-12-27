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
- [open] 2026-12-27 OpenVault route for DMS on the demo | rate-limited-asks | with 3 people asking at once 12 of 28 questions got "The AI service is busy" (429); one at a time none did, should queue or allow a small team
- [fixed: tests/test_sqlite_filter_probe_01.py] 2026-12-27 packages/executor/dms_executor/stated_values.py | sqlite-clause1-duckdb | a SQLite file's clause-1 probe used DuckDB serving connections (enable_external_access=false; image cannot INSTALL sqlite into /.duckdb) and ended in "I could not check"; stated_values now opens .sqlite with stdlib sqlite3
- [open] 2026-12-27 apps/api image, user 1200 | duckdb-extension-missing | DuckDB cannot load postgres or mysql there (it wants to create /.duckdb), should carry the extensions or say that this source cannot be asked

- [open] 2026-12-27 tests/test_plain_path_01.py:683 | wall-clock | test_no_model_existing_path_still_answers asserts < 5.0 s; 8.4 s on a loaded shared host (seen on unchanged code), passed on rerun; fails on main too (9.2 s, run 2026-12-27)
- [open] 2026-12-27 apps/ui/src/lib/publicEnv.test.ts | shell-escape | "escapes quotes and a script closer" gets a\"b\c, wants a\"b\\c on this host; files untouched by COMPANY-RULES-01, base run not done
- [open] 2026-12-27 apps/api/dms_api/auth_sso.py:937 | no-sentence | with DMS_SSO=1 a non-steward's POST gets 403 {"code": "role_forbidden"} and no message; each page must map the code itself (the rules page does, companyRules.ts)

- [open] 2026-12-27 tests/test_plain_path_01.py:683 | wall-clock | `elapsed < 5.0` fails on a loaded shared host (5.7 s on unchanged main, 8.7 s in a 38 min run); a timing bound in a unit test
- [fixed: tests/test_date_writings_02.py::test_a_suffixed_amount_not_in_the_rows_is_refused] 2026-12-27 packages/core/dms_core/pii.py:738 | unread-suffix | NUMBER_LITERAL stops at a letter; the figure check now reads lowercase k/m/b (and uppercase K/M/B after a currency mark) and ignores other digit+letter tokens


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
- [open] 2026-12-28 apps/api/dms_api/routes/health.py:240 | slow-liveness | /health asks Cortex, OpenVault and the database one after the other; it took 2 to 9 s on a busy NAS, so Docker's 5 s check called a working API unhealthy, should have a liveness route that asks nobody
- [open] 2026-12-28 packages/executor/dms_executor/plain_figures.py | open-prs-disagree | #1148 (which carries #1141) with #1151 fails 13 of their own tests, each passes alone; settle which rule wins for a month total before merging both
- [open] 2026-12-28 scripts/verify/mock_company/up.sh (#1110) | test-data-reloaded | it deletes and reloads both mock databases on every start, should start the ones that exist
- [open] 2026-12-30 packages/executor/dms_executor/plain_figures.py:1534 | clumsy-fallback | a right figure is led by "I could not check the figures in that answer, so I did not give it", then gives it; seen once in 28 live asks, should say the figure comes straight from the query
- [open] 2026-12-31 packages/executor/dms_executor/inplace_ask.py:752 | false-not-unique-on-connected-source | with DMS_JOIN_MEASURED off, _handle_run_sql passes measure=None, so join_fanout_reason in plain_path.py:1759 checks key uniqueness in the Space lake file via _unique_among_keys, not in the connected source; invoice_no, country_id and customer_id in sales.duckdb and machine_id and customer_id in factory.duckdb are unique, but asks were refused as fanout_refused not unique. Do not loosen the check; measure uniqueness on the connected source.

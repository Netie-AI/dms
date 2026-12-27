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

- [open] 2026-12-27 tests/test_plain_path_01.py:683 | wall-clock | `elapsed < 5.0` fails on a loaded shared host (5.7 s on unchanged main, 8.7 s in a 38 min run); a timing bound in a unit test
- [open] 2026-12-27 packages/core/dms_core/pii.py:738 | unread-suffix | NUMBER_LITERAL stops at a letter, so the digit scan never reads "250k" or "1.2m": "Sales were about RM 250k." passes first_unbacked_literal on main (run, all four month-cell forms)

- [fixed: tests/test_conn_pool_01.py::_other_tests_do_not_pause_the_clock] 2026-12-27 tests/test_conn_pool_01.py:1638 | gc-pause-in-timed-test | the deadline probe timed out in 4 of 7 runs with five shards: one garbage collection over the 2.3 million objects of the whole shard stopped the process for 1.7 to 2.6 s
- [open] 2026-12-27 OpenVault route for DMS on the demo | rate-limited-asks | with 3 people asking at once 12 of 28 questions got "The AI service is busy" (429); one at a time none did, should queue or allow a small team

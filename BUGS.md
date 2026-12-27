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
- [open] 2026-12-27 tests/test_conn_pool_01.py:1638 | timing-on-slow-runner | the deadline probe failed main d15e441a at 8.98 s on one CI runner, should hold on a slow runner or measure relative to it
- [open] 2026-12-27 OpenVault route for DMS on the demo | rate-limited-asks | with 3 people asking at once 12 of 28 questions got "The AI service is busy" (429); one at a time none did, should queue or allow a small team

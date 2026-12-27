# BUGS

Bugs seen while doing something else. One line each, newest last. Not a backlog: a cause with
three open lines, or one that came back, becomes one GitHub issue and one fix at the root.

```
- [open] 2026-12-27 src/export.py:88 | empty-input | empty list exports no header, should export it
- [#412] ...                          one ticket for the whole cause
- [fixed: tests/test_export.py] ...   the test or lint that stops the cause coming back
```

No security holes, keys or customer data here. Keep fixed lines: they show a cause coming back.

- [open] 2026-12-27 apps/ui/docker-entrypoint.d/40-write-env.sh | host-sh | publicEnv.test.ts "escapes quotes and a script closer" gets `a\"b\c` for `a\"b\\c` under this host's `sh`; script and test unchanged from fdd6f9b6
What is due: `python D:\Netie\scripts\bug_log.py --repo .`


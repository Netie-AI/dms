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

- [open] 2026-12-27 tests/test_plain_path_01.py:683 | wall-clock | test_no_model_existing_path_still_answers asserts < 5.0 s; 8.4 s on a loaded shared host (seen on unchanged code), passed on rerun; fails on main too (9.2 s, run 2026-12-27)
- [open] 2026-12-27 apps/ui/src/lib/publicEnv.test.ts | shell-escape | "escapes quotes and a script closer" gets a\"b\c, wants a\"b\\c on this host; files untouched by COMPANY-RULES-01, base run not done
- [open] 2026-12-27 apps/api/dms_api/auth_sso.py:937 | no-sentence | with DMS_SSO=1 a non-steward's POST gets 403 {"code": "role_forbidden"} and no message; each page must map the code itself (the rules page does, companyRules.ts)


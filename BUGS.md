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
- [fixed: tests/test_nl190_fixes_01.py] 2027-01-01 tools/cli_shim/server.py | shim-unparseable-tool-replies | NL188 had 48 empty_reply failures and NL190 had 26 unparseable_reply retries (14 HTTP 502) without capturing raw replies or logging served_model on retries/502s, and sent a blank-turn repair prompt on non-empty replies; parser now scans balanced JSON, captures redacted raw replies, uses a parse-repair prompt, and logs served_model on 100% of calls
- [fixed: tests/test_nl190_fixes_01.py] 2027-01-01 packages/executor/dms_executor/__init__.py | silent-120s-deadline-clamp | NL190 set DMS_SERVING_DEADLINE_S=240 but lake_registry.py silently clamped it to 120 s, ending 7 of 40 asks at serving_deadline_exceeded; __init__.py now honors configured deadlines up to 600 s and logs a warning if capped
- [fixed: tests/test_nl190_fixes_01.py] 2027-01-01 packages/executor/dms_executor/playbook_agent.py | partial-rows-and-extra-turns | NL190 averaged 5.50-16.50 calls/right and served entity-only rows that dropped supporting numeric figures; prompt/review now steer to 2-3 batched calls with budget hints and return checks reject entity-only or inconsistent rows, refusing honestly if unrepaired
- [fixed: tests/test_nl190_fixes_01.py] 2027-01-01 tools/eval_guard.py | runner-missing-5pct-stop | NL190 crossed 5% provider_failed at Factory Q4 without stopping automatically; ProviderFailureGuard now enforces the 5% stop rule and writes the stop file automatically
- [fixed: tests/test_nl190_fixes_01.py] 2027-01-01 tools/eval_guard.py | stale-agent-handoff-reports | cloud agent bc-e84dea93 kept waking on CI watch and re-sending stale d9d50286 green reports 5 times after box fixes moved head to 0899d2a; prevention: one writer per branch, archive previous agent on handoff, and verify_pr_head_fresh refuses to report a SHA that does not match the live PR head

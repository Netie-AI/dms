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
- [fixed: tests/test_fde_model_pin_01.py] 2027-01-02 packages/core/dms_core/fde_kit/harness.py | fde-silent-model-fallback | the FDE kit moved between three model routes and recorded placeholder model names instead of checking the served model
- [fixed: scripts/verify/rules_gate.py --check] 2027-01-02 CLAUDE.md | contradictory-fde-and-agent-guides | rule files disagreed on file count, on-site agent and model selection; Cursor rules also pinned stale models and machine-specific paths
- [open] 2027-01-02 tests/test_rules_gate_01.py | push-without-local-ruff | #1168 was pushed without running ruff and failed CI on two overlong lines; run ruff before every push
- [open] 2027-01-02 process | push-after-failed-commit | an unchained shell command pushed the empty #1168 branch after the commit failed because git identity was missing; chain commit and push with && and check the live head
- [open] 2027-01-02 packages/core/dms_core/universal_connectors/harness.py | universal-connectors-model-fallback | a separate universal connectors harness still tries the shim, OpenVault and Cursor shim in order; outside the FDE kit change
- [open] 2027-01-02 tools/cli_shim/server.py | shim-internal-fallback-and-unreported-model | the shim can fail over from Claude to Cursor, chooses the backend from the model name, and reports the requested model when the CLI names none; the FDE kit rejects mismatches it can see, but the live shim was not changed

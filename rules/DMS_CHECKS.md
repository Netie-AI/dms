# DMS checks for shared rules

The rules are [SHARED_RULES.md](SHARED_RULES.md). Each row names the command or
test that fails in CI, or `not enforced yet`.

| # | Enforced by |
|---|---|
| 1 | `scripts/bug_log.py check` (`[fixed: path]` or `[fixed: path::node]`; missing file or missing node fails) |
| 2 | `scripts/bug_log.py check` (malformed line fails; three open of one cause warn, never exit 1) |
| 3 | runtime `tests/invariants/test_envelope.py` E1; `tests/test_shared_status_labels_01.py`. TypedDict not yet |
| 4 | runtime E2/E3/E9 in `tests/invariants/test_envelope.py`. except-return-empty AST: not enforced yet |
| 5 | `scripts/verify/tool_call_keep_gate.py --check`; `tests/test_shared_tool_protocol_01.py` (parse id/name/args). extra_content round-trip is #1139; list_spellings ending the question is #1143. Busy retry: not enforced yet |
| 6 | `scripts/verify/wall_clock_assert_gate.py --check` (shrink-only allowlist) |
| 7 | `scripts/verify/rule_inventory.py --check`; `tests/test_no_word_rules_ast.py` |
| 8 | `scripts/verify/test_weaken_gate.py --check` (shrink-only skip / xfail without strict=True) |
| 9 | `.github/workflows/gitleaks.yml`; `scripts/verify/eval_leak_gate.py --check` |

Passing tables: `tests/test_shared_join_corpus_01.py`, `tests/test_shared_date_encoding_01.py`, `tests/test_shared_masking_01.py`. Holes not in those tables (a strict xfail would break the fix PR): #1131 column-list alias, #1141 month-name false pass, #1139 extra_content round-trip, #1143 list_spellings ending the question.

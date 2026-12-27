# Shared-rules CI index and shrink-only gates

Keywords: SHARED_RULES, bug_log, DMS_CHECKS, wall-clock, join corpus, date encoding, masking, extra_content, Dependabot

PREFLIGHT: PARTIAL. Join gates, figure checks, envelope E1-E9, word-rule allowlist, eval_leak_gate already on file. No per-repo index mapping SHARED_RULES to a DMS check. No shrink-only wall-clock baseline. bug_log.py lived only on Netie.

Main idea: Agent memory is the check, not more prose. `rules/SHARED_RULES.md` is unchanged. `rules/DMS_CHECKS.md` names the exact command per rule. `scripts/bug_log.py` is the Netie#92 checker. Wall-clock, unconditional skip/xfail-without-strict, and tool_calls rebuilds that drop extra_content are shrink-only allowlists. Join shapes are one corpus table. Date/number encodings are one property table. Masking is one table. AGENTS.md and CLAUDE.md were not edited (#1142). Not PASS: live BUGS.md `[fixed: path::node]` fails the shared checker; proposed type on `packages/executor/dms_executor/envelope.py` is a discriminated union so abstained implies badge=ABSTAIN; `_assistant_message` should keep extra_content (#1139).

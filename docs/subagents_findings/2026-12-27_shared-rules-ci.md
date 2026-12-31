# Shared-rules CI index and shrink-only gates

Keywords: SHARED_RULES, bug_log, DMS_CHECKS, wall-clock, join corpus, date encoding, masking, extra_content, Dependabot

PREFLIGHT: PARTIAL. Join gates, figure checks, envelope E1-E9, word-rule allowlist, eval_leak_gate already on file. No per-repo index mapping SHARED_RULES to a DMS check. No shrink-only wall-clock baseline. bug_log.py lived only on Netie.

Main idea: Agent memory is the check, not more prose. `rules/SHARED_RULES.md` is unchanged. `scripts/bug_log.py` is Netie#92 head 9f40673c (path::node, no .md/.txt guards). Live BUGS.md check is green. Shrink-only identity is path + qualname + snippet; a path-only move is allowed only when the old path is gone. Ceilings are SHA256-pinned; `--dump` does not rewrite them. Passing join/date/masking/tool-parse tables stay. Removed strict xfails for #1131, #1141, #1139, #1143 so those fix PRs are not XPASS-blocked. AGENTS.md and CLAUDE.md were not edited (#1142).

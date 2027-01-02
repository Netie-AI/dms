# handoff/RULES.md

Short pointer copy of the shared DMS rules for Grok Bot (Netie Lead), Claude Code (Claude Duet), and Cursor. The single canonical law is [CLAUDE.md](../CLAUDE.md). If this file and `CLAUDE.md` disagree, `CLAUDE.md` wins and CI (`scripts/verify/rules_gate.py`) fails until they match.

## Product

Frame (founder 2026-11-30, DR-0012): DMS is a governed harness. The provider model reasons, writes the SQL and writes the answer. DMS builds only context, prompts (`docs/PROMPT_GUIDE.md`), tools, limits, the judge and the surfaces. Before you write anything, ask: is this context, a tool, a limit or a check, or does it write the answer? Do not merge solution logic, whatever it scores.

1. WRONG=0. When unsure, reconfirm with Yes. Do not abstain where a reconfirm would work. Never declare PASS.
2. No hand-coded word or phrase rules. The AI writes the SQL. Confirmed SQL is only a retrieved example for the AI, never a stored answer.
3. Flags default off. Flag off must be byte-identical to before.
4. Model routing lives only in OpenVault. DMS does not route provider keys. No Gemini API key.
5. Strict model pin: requested model must equal served model on every call, with no silent fallback.
6. Every DMS PR reports AI-vs-rules counts on the 52, copied from a run you did, never invented. If you did not run it, write "not run".
7. Never quote or commit scored-pack, held-out, or customer data (questions, gold SQL, ids, totals, rows) in a PR, test, finding, commit or this directory. Test fixtures must be synthetic invented data.

## Process

8. One writer per branch. One fresh, unused branch per ticket. Draft PR first. Never touch another writer's held branch.
9. Archive the previous agent on handoff before a new writer takes over, so stale agents cannot re-send old reports.
10. Every status report, review, eval and merge must check and cite the live PR head SHA. Refuse stale SHAs.
11. DR-0013 stays: no DMS PR waits for a second reviewer or a second-model AGREE. Merge requires founder go, green CI on the exact live head (`gh pr merge N --squash --match-head-commit <sha>`), and zero conflicts.
12. DMS writers: the DMS Claude Duet (one Claude Code session building, one fresh Claude Code session reviewing, both pinned to `claude-opus-5-6` with no fallback) builds on the founder's subscription within the 75% / 92-93% weekly usage bands and <= 3 concurrent Claude sessions total (including the eval shim). Grok Bot and Cursor may take separate tickets on their own branches. A Claude-written PR states `Writer: Claude family (Claude Code Duet)` in its body.
13. Log every bug or process mistake as one line in `BUGS.md`. Third open line with the same cause, or a recurring cause, becomes one GitHub issue with a test or lint.
14. AGENTS.md is a slim index pointer only. No code dumps in docs. Generated test code lives in `tests/` and `scripts/verify/`.
15. Do not close or delete any branch or PR without the founder's go.
16. No em dashes anywhere. Plain hyphens, colons and commas.

## Security

17. Keep security items (vulnerabilities, secrets, keys, tokens, customer data) out of public PRs, `BUGS.md`, `handoff/`, and commits. Report them directly to the founder.
18. No secrets, no deletes, and no prove-pin moves without the founder. Never print a key value. Never rotate a key or raise a limit on your own.
19. Extra API keys come in only through the secret form or the vault, never in chat, never in this repo.
20. A live update or prove-host redeploy needs the founder's go.

## This directory

21. `handoff/` never contains a secret value, a token, a password, a key id prefix, an admin file path with contents, or a private IP or hostname beyond what is already in `STATE.md`.
22. `LOG.md` and `LESSONS.md` are append-only. Never edit or delete an earlier line or entry. Fix a mistake with a new line or entry.
23. Read `LESSONS.md` before starting work. After any failure or correction, append one lesson: date (SGT), what went wrong, root cause, and the fix folded in (prompt, test, CI gate, or rule).
24. File law is six files per repo: the original five plus `BUGS.md` (Netie `DR-0005`). `handoff/` is the approved separate shared directory ([DR-0007](../docs/decisions/0007-handoff-directory-exception.md)), not a seventh file.
25. Before reporting a service as deployed, read the live process SHA, a health endpoint, and one test call. A merge commit is not a deploy.

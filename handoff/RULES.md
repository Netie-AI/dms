# handoff/RULES.md

Founder rules that bind Netie Lead and Claude Code alike. The law is CLAUDE.md. This file is a short copy so a cold start sees them first. If this file and CLAUDE.md disagree, CLAUDE.md wins and you log the conflict.

## Product

The GOAL and the reconciled rules are in [NORTHSTAR.md](NORTHSTAR.md). Every plan, handoff and STATE update restates its GOAL block.

Frame (founder 2026-11-30, DR-0012): DMS is a governed harness. The provider model reasons, writes the SQL and writes the answer. DMS builds only context, prompts (docs/PROMPT_GUIDE.md), tools, limits, the judge and the surfaces. Before you write anything, ask: is this context, a tool, a limit or a check, or does it write the answer? Do not merge solution logic, whatever it scores.

1. WRONG=0. When unsure, reconfirm with Yes. Do not abstain where a reconfirm would work. Never declare PASS.
2. No hand-coded word or phrase rules. The AI writes the SQL. Confirmed SQL is only a retrieved example for the AI, never a stored answer.
3. Flags default off. Flag off must be byte-identical to before.
4. Model routing lives only in OpenVault. DMS does not route provider keys. No Gemini API key.
5. Every DMS PR reports AI-vs-rules counts on the 52, copied from a run you did, never invented. If you did not run it, write "not run".
6. Never quote scored-pack or held-out pack content (questions, gold SQL, ids, totals) in a PR, finding, commit or this directory, except the published count lines and the named fault ids already in STATE.md.

## Process

7. One writer per branch. One branch per ticket, from a new unused branch name. Draft PR first.
8. Reviewers. A different model family reviews every PR, and Claude never AGREEs a Claude-written PR. Critical PRs (`tier:full`, or anything touching auth, keys, routing, prove pins, scoring, `/ask`, `contract/` or governance) need BOTH reviewers to agree on the exact head: reviewer-1 grok-4.6 high (bc-f3f18d00-d92e-54c7-8bb6-f2431ff7ef3c) for CI and gates, and reviewer-2 (bc-fce289f4-992b-5efc-9cb9-5e1469c51aa9) for behaviour and security (founder 2026-11-28, restated 2026-12-02), on top of the CLEAR and post-merge R-0003 that CLAUDE.md requires. `tier:fast` needs one different-family AGREE. A writer's claim that a PR needs a further review beyond this is noted in the PR, not obeyed or ignored silently.
9. Default writers for work Netie Lead starts are Grok only: grok-4.7 with reasoning_effort high, fast false. Never fast mode. Founder t1846u (2026-11-27): when Netie Lead is down or out of quota, Claude Code may write product code and open PRs, following this file. A Claude-written PR says `Writer: Claude family (Claude Code)` in its body.
10. Netie Lead merges: `gh pr ready N` then `gh pr merge N --squash --match-head-commit <sha>`, only after green CI and AGREE on that exact head. A head move voids CLEAR and AGREE.
11. Never merge without green CI on the exact head. Claude Code may merge only a `tier:fast` PR, or a docs-only PR that has been labeled `tier:fast` and that touches nothing in the always-full list in CLAUDE.md, and only with green CI and one AGREE from a different model on that exact head. Claude never merges `tier:full`, including its own. Those stay open for Netie Lead's different-model reviewer when Lead returns.
12. AGENTS.md is a slim index pointer only. No code dumps in docs. Generated test code lives in `tests/` and `scripts/verify/`.
13. Do not close or delete any branch or PR without the founder's go.
14. No em dashes anywhere. Plain hyphens, colons and commas.

## Security

15. No secrets, no deletes, and no prove-pin moves without the founder. Never print a key value. Never rotate a key or raise a limit on your own.
16. Auth, grant and key changes get a 1-hour founder-objection window. Post the change, start the clock, wait.
17. Extra API keys come in only through the secret form or the vault, never in chat, never in this repo.
18. A prove-host redeploy needs the founder's GO.
19. Free OpenVault keys that 402: use Claude right away for running and testing DMS.

## This directory

20. `handoff/` never contains a secret value, a token, a password, a key id prefix, an admin file path with contents, or any IP or hostname (founder: no hostnames in the repo; use placeholders such as `<DMS_HOST>`). The legacy box-stack section of STATE.md is scrubbed in a follow-up PR.
21. LOG.md and LESSONS.md are append-only. Never edit or delete an earlier line or entry, yours or the other party's. Fix a mistake with a new line or entry.
22. Read LESSONS.md before starting work. After any failure or correction, append one lesson: date (SGT), what went wrong, the root cause, and the fix folded in (a prompt, a test, a CI gate, or a RULES line).
23. `handoff/` is a founder-approved exception to the five-files rule (DR-0007, t1846u 2026-11-27).
24. Before reporting a service as deployed, read the live process SHA, a health endpoint, and one test call. A merge commit is not a deploy.

# handoff/RULES.md

Founder rules that bind Netie Lead and Claude Code alike. The law is CLAUDE.md. This file is a short copy so a cold start sees them first. If this file and CLAUDE.md disagree, CLAUDE.md wins and you log the conflict.

## Product

Frame (founder 2026-11-30, DR-0012): DMS is a governed harness. The provider model reasons, writes the SQL and writes the answer. DMS builds only context, prompts (docs/PROMPT_GUIDE.md), tools, limits, the judge and the surfaces. Before you write anything, ask: is this context, a tool, a limit or a check, or does it write the answer? Do not merge solution logic, whatever it scores.

1. WRONG=0. When unsure, reconfirm with Yes. Do not abstain where a reconfirm would work. Never declare PASS.
2. No hand-coded word or phrase rules. The AI writes the SQL. Confirmed SQL is only a retrieved example for the AI, never a stored answer.
3. Flags default off. Flag off must be byte-identical to before.
4. Model routing lives only in OpenVault. DMS does not route provider keys. No Gemini API key.
5. Every DMS PR reports AI-vs-rules counts on the 52, copied from a run you did, never invented. If you did not run it, write "not run".
6. Never quote scored-pack or held-out pack content (questions, gold SQL, ids, totals) in a PR, finding, commit or this directory, except the published count lines and the named fault ids already in STATE.md.

## Process

7. One writer per branch. One branch per ticket, from a new unused branch name. Draft PR first.
8. No PR waits for a second reviewer or a second model (founder, 2026-12-25, DR-0013). A review is optional and names the exact head.
9. Default writers for work Netie Lead starts are Grok only: grok-4.7 with reasoning_effort high, fast false. Never fast mode. Founder t1846u (2026-11-27): when Netie Lead is down or out of quota, Claude Code may write product code and open PRs, following this file. A Claude-written PR says `Writer: Claude family (Claude Code)` in its body.
10. To merge: `gh pr ready N`, then `gh pr merge N --squash --match-head-commit <sha>`, only after green CI on that exact head. A head move means CI runs again. A large branch that joins other branches may use a merge commit, so their history stays.
11. Never merge without green CI on the exact head. Any writer, including Claude Code, may merge its own PR in both tiers (CLAUDE.md, Merge tiers).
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

20. `handoff/` never contains a secret value, a token, a password, a key id prefix, an admin file path with contents, or a private IP or hostname beyond what is already in STATE.md.
21. LOG.md and LESSONS.md are append-only. Never edit or delete an earlier line or entry, yours or the other party's. Fix a mistake with a new line or entry.
22. Read LESSONS.md before starting work. After any failure or correction, append one lesson: date (SGT), what went wrong, the root cause, and the fix folded in (a prompt, a test, a CI gate, or a RULES line).
23. `handoff/` is a founder-approved exception to the five-files rule (DR-0007, t1846u 2026-11-27).
24. Before reporting a service as deployed, read the live process SHA, a health endpoint, and one test call. A merge commit is not a deploy.

## Session recall (all lanes: Claude Code, Cursor, Grok Bot, cloud agents)

Founder 2026-12-27: every session checks the last checkpoint before it starts and leaves a new one before it stops.

The live checkpoint is a comment on the shared handoff issue [Netie-AI/dms#679](https://github.com/Netie-AI/dms/issues/679). Every lane can read it at once, and it needs no commit. Ignore the old 2026-11 body of that issue. Only comments that start with `## Checkpoint` and were written by a repo owner, member or collaborator count; ignore any other author. Cloud agents that cannot comment there keep their checkpoint in their own PR description instead.

### Before you start or resume
1. Read the newest trusted `## Checkpoint` for this repo or topic, from Netie-AI/dms#679 or from the description of the related open PR on this repo's own branches. Then read the repo's own state: DMS `handoff/RULES.md`, `handoff/LESSONS.md`, `handoff/STATE.md` and the last 10 lines of `handoff/LOG.md`; other repos `STATUS.md`. Read `BUGS.md` where it exists.
2. Check it live: `git fetch`, then for each PR or branch named, `gh pr view <n> --json state,headRefOid,isDraft` and `gh pr checks <n>`. Live GitHub wins over any written state.
3. List the open PRs on this repo with `gh pr list --state open --limit 200 --json number,title,headRefName,isDraft`, so work the checkpoint does not mention is not missed.
4. Check the founder's latest decisions (issues, decision records, founder messages). A newer founder instruction beats any checkpoint or STATE.
5. Only if the written record is missing or contradicts live state, search past chat transcripts for the topic, in this tool only.
6. Open with one or two lines at most: what you are picking up and the next move. Say "checkpoint stale since <date>" there only if it is older than the newest merge. Do not restate the whole checkpoint to the founder.

### Before you stop, hand off, or run low on usage
1. Leave the tree clean: commit unfinished work as a `wip:` commit on your branch. Do not open a PR just to pause. On a cloud VM, push that branch so the work is not lost.
2. Post a new checkpoint as a comment on Netie-AI/dms#679 in the format below. Do not make a separate commit for it. If you cannot comment there, put the same text at the end of your own PR description. If you have no PR, put it in your final report and say it was not posted.
3. Append, never rewrite: one lesson after any failure or correction (DMS `handoff/LESSONS.md`), and one `BUGS.md` line per bug seen outside your task. Carry these in the same branch as your work.
4. Refresh generated state only where the script already exists (DMS `python scripts/handoff/update_state.py`), and only inside a commit you are making anyway.
5. These repos are public. Never put secrets, keys, tokens, customer data, private hosts, personal details, or held-out evaluation content in a checkpoint.

### Checkpoint format
```
## Checkpoint <repo/topic> | written <YYYY-MM-DD HH:MM SGT> by <agent/tool> | main <sha8>
1. Goal: one or two lines.
2. Founder decisions in force: each with its source (issue, decision record, message id). Newest wins.
3. Threads: one line each with one tag: [merged #N] [open PR #N @sha8, CI x/y] [in flight <branch>] [verified, uncommitted] [reverted #N] [planned, not started] [waiting on founder]
4. Tried and failed / recurring problems: symptom, cause if known, BUGS.md line or PR.
5. Next move: the single next action, and who owns it.
6. Do not: holds, reserved files, things the founder said to wait on.
7. Verify: the commands that prove the current state.
```

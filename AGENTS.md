# AGENTS.md - index

Cursor and Claude Code start here. This file is an index only. The law is [CLAUDE.md](CLAUDE.md).

| Read | For |
|------|-----|
| [CLAUDE.md](CLAUDE.md) | Hard rules and the product frame: DMS is a governed harness, the model writes the SQL and the answer |
| [DR-0012](docs/decisions/0012-dms-is-a-governed-harness.md) | Build harness, not solutions. Appendix A lists the hand-built mechanisms to retire |
| [docs/PROMPT_GUIDE.md](docs/PROMPT_GUIDE.md) | How every prompt, tool and judge is written and reviewed (Anthropic's official guidance) |
| [docs/fde/README.md](docs/fde/README.md) | FDE guide: land a customer with Claude Code and the `/fde-deploy` and `/fde-ontologise` skills |
| [STATUS.md](STATUS.md) | What is true right now |
| [tests/](tests/) | Tests |
| [scripts/verify/](scripts/verify/) | The 52 pack: `capture_layout.py --layout copy-only` captures it, `grade52.py` grades it (the number of record) |
| [CHANGELOG.md](CHANGELOG.md) / [PARKING_LOT.md](PARKING_LOT.md) | What shipped / deferred work |
| [handoff/NORTHSTAR.md](handoff/NORTHSTAR.md) | The goal and rules that do not move. Every plan and handoff restates the GOAL |
| [handoff/CONTRACT.md](handoff/CONTRACT.md) | Grok Bot and Claude: who does what, takeover protocol, task hygiene, skills and tools map |
| [handoff/](handoff/) | Netie Lead and Claude Code handoff: RULES, STATE, CLAUDE_CONTINUE, LOG, LESSONS |
| [docs/ACTIVE.md](docs/ACTIVE.md) | Pointer to STATUS.md and GitHub issues |
| [.cursorrules](.cursorrules) | Cursor boundary summary |
| [docs/PRODUCT_ROLES.md](docs/PRODUCT_ROLES.md) | Who owns what across DMS / Cortex / OpenVault |
| [docs/decisions/](docs/decisions/) | DR-NNNN decision records |
| [docs/subagents_findings/INDEX.md](docs/subagents_findings/INDEX.md) | past findings by keyword. Search before non-trivial work, file one after |
| [GitHub issues](https://github.com/Netie-AI/dms/issues) | Live tickets. The source of truth |
| [docs/archive/](docs/archive/) | retired doc text, incl. the [pre-index AGENTS.md](docs/archive/2026-10-06_AGENTS_pre-index.md) |

Protected: `tests/invariants/**` and `.importlinter` need `INVARIANT-CHANGE:` in the commit body. See CLAUDE.md, Protected paths.
Merge tiers (`tier:fast` / `tier:full`): see [CLAUDE.md](CLAUDE.md#merge-tiers).

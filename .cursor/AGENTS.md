# Cursor Agent Roles - DMS

Grok Bot, Claude Code, and Cursor all follow the single canonical rule set in root `CLAUDE.md` (enforced by `scripts/verify/rules_gate.py`). See also `.cursorrules` and `AGENTS.md`.

- DMS consumer app; Cortex is HTTP engine (never import CortexOS).
- Protected: `tests/invariants/**`, `.importlinter` need `INVARIANT-CHANGE:`.
- Merge gates (DR-0013 stays): founder go, green CI on the exact live head, zero conflicts; no wait for a second-model AGREE.
- Writers: DMS Claude Duet (`claude-opus-5-6` builder + reviewer, pinned, no fallback); Grok Bot and Cursor may take separate tickets on their own branches.

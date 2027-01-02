#!/usr/bin/env python3
"""Deterministic CI gate for the shared DMS agent rules (Grok Bot, Claude, Cursor).

Checks:
1. CLAUDE.md contains the canonical shared-rules contract (DR-0013, Duet model pin,
   one writer per branch, live head SHA, archive at handoff, BUGS.md, no held-out data,
   security out of public PRs).
2. Pointer files (AGENTS.md, .cursor/AGENTS.md, handoff/RULES.md, .cursorrules)
   defer to CLAUDE.md, do not contradict DR-0013 or the Duet writer rule, and carry
   no em dashes in pointer docs.
3. BUGS.md entries match the required schema, [fixed: ...] names a test or lint,
   no cause has 3+ [open] lines without a GitHub issue, and no secret patterns appear
   in BUGS.md or handoff/.
4. Provides reusable runtime guards assert_model_pin() and assert_live_head_match()
   with --self-check deliberate-failure tests.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

REQUIRED_CLAUDE_MARKERS = (
    "## Shared agent rules (Grok Bot, Claude, Cursor)",
    "DR-0013",
    "claude-opus-5-6",
    "One writer per branch",
    "Archive previous agent at handoff",
    "Live PR head SHA",
    "BUGS.md",
    "No held-out questions or customer data in git",
    "Keep security items out of public PRs",
)

POINTER_FILES = (
    "AGENTS.md",
    ".cursor/AGENTS.md",
    "handoff/RULES.md",
    ".cursorrules",
)

NO_EM_DASH_FILES = (
    "AGENTS.md",
    ".cursor/AGENTS.md",
    "handoff/RULES.md",
)

FORBIDDEN_POINTER_PATTERNS = (
    (
        re.compile(r"(?<!no )(?<!not )(?<!never )waits? for a second[- ]model AGREE", re.I),
        "contradicts DR-0013 (must not wait for second-model AGREE)",
    ),
    (
        re.compile(r"Default writers for work Netie Lead starts are Grok only", re.I),
        "contradicts DMS Claude Duet writer rule",
    ),
)

BUG_LINE_RE = re.compile(
    r"^- \[(open|#[0-9]+|fixed:\s*[^\]]+)\] (\d{4}-\d{2}-\d{2}) ([^|]+?) \| ([^|]+?) \| (.+)$"
)

SECRET_PATTERNS = (
    re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(
        r"(?i)(?:api_key|secret_key|password|oauth_token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-]{16,}",
    ),
)


def assert_model_pin(requested: str, served: str) -> None:
    """Fail loudly on any model mismatch or empty served model (no silent fallback)."""
    req = (requested or "").strip()
    srv = (served or "").strip()
    if not req or not srv or req != srv:
        raise ValueError(f"model_pin_mismatch: requested={req!r} served={srv!r}")


def assert_live_head_match(reported_sha: str, live_sha: str) -> None:
    """Refuse to report or merge against a stale PR head SHA."""
    rep = (reported_sha or "").strip().lower()
    live = (live_sha or "").strip().lower()
    if not rep or not live or not (live.startswith(rep) or rep.startswith(live)):
        raise ValueError(f"stale_head_sha: reported={rep!r} live={live!r}")


def check_claude_md(text: str) -> list[str]:
    errors: list[str] = []
    for marker in REQUIRED_CLAUDE_MARKERS:
        if marker not in text:
            errors.append(f"CLAUDE.md missing required shared-rule marker: {marker!r}")
    return errors


def check_pointer_text(rel_path: str, text: str) -> list[str]:
    errors: list[str] = []
    if "CLAUDE.md" not in text:
        errors.append(f"{rel_path} must point to CLAUDE.md as the canonical rule source")
    for pat, reason in FORBIDDEN_POINTER_PATTERNS:
        if pat.search(text):
            errors.append(f"{rel_path}: {reason}")
    if rel_path in NO_EM_DASH_FILES and "\u2014" in text:
        errors.append(f"{rel_path}: contains em dash (use plain hyphens, colons, or commas)")
    return errors


def check_bugs_md(text: str) -> list[str]:
    errors: list[str] = []
    in_fence = False
    open_causes: dict[str, int] = {}
    for idx, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped.startswith("- "):
            continue
        m = BUG_LINE_RE.match(stripped)
        if not m:
            errors.append(f"BUGS.md:{idx}: invalid bug entry format")
            continue
        status, _date, _loc, cause, _summary = m.groups()
        cause_key = cause.strip()
        if status.startswith("fixed:"):
            proof = status.split(":", 1)[1].strip()
            if not proof:
                errors.append(f"BUGS.md:{idx}: fixed entry must name a test or lint")
        elif status == "open":
            open_causes[cause_key] = open_causes.get(cause_key, 0) + 1
    for cause_key, count in sorted(open_causes.items()):
        if count >= 3:
            errors.append(
                f"BUGS.md: cause {cause_key!r} has {count} open entries without a GitHub issue"
            )
    return errors


def check_no_secrets(rel_path: str, text: str) -> list[str]:
    errors: list[str] = []
    for pat in SECRET_PATTERNS:
        if pat.search(text):
            errors.append(f"{rel_path}: matched forbidden secret pattern ({pat.pattern[:32]}...)")
    return errors


GUIDE_CONTRADICTIONS = (
    ("CLAUDE.md", re.compile(r"five files per repo", re.I), "file law is six files"),
    ("handoff/RULES.md", re.compile(r"five.files|five files", re.I), "file law is six files"),
    (
        ".cursor/rules/netie-system.mdc",
        re.compile(r"five files per repo", re.I),
        "file law is six files",
    ),
    (
        "docs/fde/README.md",
        re.compile(r"You run \*\*Claude Code\*\*", re.I),
        "the customer's Grok Bot agent installs and operates DMS",
    ),
    (
        "docs/FDE_20_DAY_PLAYBOOK.md",
        re.compile(r"Hop order:", re.I),
        "the FDE kit uses one selected model and no fallback",
    ),
    (
        ".cursor/rules/agent-model-routing.mdc",
        re.compile(r"Grok 4\.5|Composer 2\.5", re.I),
        "stale model pin",
    ),
    (
        ".cursor/rules/netie-system.mdc",
        re.compile(r"Grok 4\.5|Composer 2\.5", re.I),
        "stale model pin",
    ),
    ("CLAUDE.md", re.compile(r"Grok 4\.5|Composer 2\.5", re.I), "stale model pin"),
)


def check_guide_text(rel_path: str, text: str) -> list[str]:
    errors = [
        f"{rel_path}: {reason}"
        for name, pattern, reason in GUIDE_CONTRADICTIONS
        if name == rel_path and pattern.search(text)
    ]
    if rel_path.startswith(".cursor/rules/") and re.search(r"\b[A-Za-z]:[\\/]", text):
        errors.append(f"{rel_path}: contains a machine-specific Windows path")
    return errors


def run_repo_checks(repo_root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    claude_path = repo_root / "CLAUDE.md"
    if not claude_path.is_file():
        return ["CLAUDE.md not found"]
    errors.extend(check_claude_md(claude_path.read_text(encoding="utf-8")))

    for rel in POINTER_FILES:
        p = repo_root / rel
        if not p.is_file():
            errors.append(f"missing pointer file: {rel}")
            continue
        errors.extend(check_pointer_text(rel, p.read_text(encoding="utf-8")))

    guide_files = {name for name, _, _ in GUIDE_CONTRADICTIONS}
    guide_files.update(
        str(p.relative_to(repo_root)).replace("\\", "/")
        for p in (repo_root / ".cursor" / "rules").glob("*.mdc")
    )
    for rel in sorted(guide_files):
        p = repo_root / rel
        if not p.is_file():
            errors.append(f"missing guide file: {rel}")
            continue
        errors.extend(check_guide_text(rel, p.read_text(encoding="utf-8")))

    bugs_path = repo_root / "BUGS.md"
    if not bugs_path.is_file():
        errors.append("BUGS.md not found")
    else:
        bugs_text = bugs_path.read_text(encoding="utf-8")
        errors.extend(check_bugs_md(bugs_text))
        errors.extend(check_no_secrets("BUGS.md", bugs_text))

    handoff_dir = repo_root / "handoff"
    if handoff_dir.is_dir():
        for p in sorted(handoff_dir.glob("*.md")):
            rel = str(p.relative_to(repo_root))
            errors.extend(check_no_secrets(rel, p.read_text(encoding="utf-8", errors="ignore")))

    return errors


def run_self_check() -> None:
    """Deliberate-failure proofs that every guard catches its violation."""
    # 1. Model pin mismatch must fail
    assert_model_pin("claude-opus-5-6", "claude-opus-5-6")
    try:
        assert_model_pin("claude-opus-5-6", "claude-sonnet-5-6")
    except ValueError:
        pass
    else:
        raise AssertionError("assert_model_pin failed to reject silent swap")

    # 2. Stale head SHA must fail
    assert_live_head_match("02d0258", "02d0258ff83d1de1a7e19551d1874943d7cf5cb7")
    try:
        assert_live_head_match("d9d5028", "02d0258ff83d1de1a7e19551d1874943d7cf5cb7")
    except ValueError:
        pass
    else:
        raise AssertionError("assert_live_head_match failed to reject stale SHA")

    # 3. Pointer contradiction + em dash must fail
    bad_ptr = check_pointer_text(
        "handoff/RULES.md",
        "See CLAUDE.md. Every PR waits for a second-model AGREE \u2014 always.",
    )
    assert len(bad_ptr) == 2, f"expected 2 pointer errors, got {bad_ptr}"

    # 4. BUGS.md 3x open cause + bad format must fail
    bad_bugs = "\n".join(
        [
            "- [open] 2027-01-02 a.py:1 | repeat-bug | first",
            "- [open] 2027-01-02 a.py:2 | repeat-bug | second",
            "- [open] 2027-01-02 a.py:3 | repeat-bug | third",
            "- [fixed: ] 2027-01-02 a.py:4 | no-proof | missing test name",
        ]
    )
    bug_errs = check_bugs_md(bad_bugs)
    assert any("repeat-bug" in e for e in bug_errs), bug_errs
    assert any("invalid bug entry" in e or "must name a test" in e for e in bug_errs), bug_errs

    assert check_guide_text("CLAUDE.md", "File law - five files per repo")
    assert check_guide_text(".cursor/rules/local-test-bootstrap.mdc", "E:/DMS/test")

    # 5. Secret leak must fail
    sec_errs = check_no_secrets("BUGS.md", "leaked token sk-ant-oat01-aaaaaaaaaaaaaaaaaaaaaaaa")
    assert sec_errs, "secret check failed to catch synthetic token"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Shared DMS rules gate")
    parser.add_argument("--check", action="store_true", help="Check repository rule files")
    parser.add_argument(
        "--self-check", action="store_true", help="Run deliberate-failure self-checks"
    )
    args = parser.parse_args(argv)
    if not args.check and not args.self_check:
        args.check = True
    if args.self_check:
        run_self_check()
        print("rules_gate self-check: OK")
    if args.check:
        errs = run_repo_checks(ROOT)
        if errs:
            for e in errs:
                print(f"FAIL: {e}", file=sys.stderr)
            return 1
        print("rules_gate check: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

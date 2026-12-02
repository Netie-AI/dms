"""Handoff helper for Netie Lead and Claude Code. Docs only. Never edits code or CI.

    update_state.py                       rewrite the machine block of handoff/STATE.md
    update_state.py --stdout              print the machine block, touch nothing
    update_state.py --append-log claude "what I did"
    update_state.py --log-since lead      print LOG entries after the last one by lead
    update_state.py --check-takeover      read-only: is a takeover due? (--hours N, --strict)
    update_state.py --lint                scan handoff/ for hosts, IPs, keys, dashes, GOAL
(run it as python scripts/handoff/update_state.py)

Reads GitHub through the gh CLI (logged in, or GH_TOKEN set). A repo that gh cannot read is
reported as unreadable and the script still exits 0. No secret value is read or written.
Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / "handoff" / "STATE.md"
LOG = ROOT / "handoff" / "LOG.md"
BEGIN = "<!-- MACHINE:BEGIN -->"
END = "<!-- MACHINE:END -->"
REPOS = ("Netie-AI/dms", "Netie-AI/Cortex", "Netie-AI/OpenVault")
SGT = timezone(timedelta(hours=8), "SGT")
MAX_PRS = 60
PRIMARY_REPO = "Netie-AI/dms"
GOAL_MARK = "GOAL = build connectors and a harness shell"
USAGE_ALERT = "near its weekly Grok Bot usage limit"
SILENT_HOURS = 6
# Files that must restate the GOAL, and legacy files that are only warned about.
NEEDS_GOAL = ("STATE.md", "STATE_TEMPLATE.md", "NORTHSTAR.md")
LEGACY = ("STATE.md", "LOG.md", "LESSONS.md", "CLAUDE_CONTINUE.md")
ALLOWED_HOSTS = (
    "github.com",
    "api.cursor.com",
    "docs.github.com",
    "claude.ai",
    "anthropic.com",
    "deepseek.com",
    "ipserverone.com",
    "cursor.com",
    "claude.com",
)
ALLOWED_EXACT = ("netie.ai",)  # the public site only, never a subdomain


def now_sgt() -> str:
    return datetime.now(SGT).strftime("%Y-%m-%d %H:%M SGT")


def gh_json(args: list[str]) -> object | None:
    try:
        out = subprocess.run(["gh", *args], capture_output=True, text=True, check=False, timeout=90)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    try:
        return json.loads(out.stdout)
    except ValueError:
        return None


def ci_summary(rollup: list[dict] | None) -> str:
    if not rollup:
        return "no checks"
    ok = bad = wait = 0
    for item in rollup:
        verdict = (item.get("conclusion") or item.get("state") or "").upper()
        status = (item.get("status") or "").upper()
        if status and status != "COMPLETED":
            wait += 1
        elif verdict in ("SUCCESS", "NEUTRAL", "SKIPPED"):
            ok += 1
        elif verdict in ("PENDING", "EXPECTED", ""):
            wait += 1
        else:
            bad += 1
    parts = [f"{ok} ok"]
    if bad:
        parts.append(f"{bad} FAIL")
    if wait:
        parts.append(f"{wait} running")
    return ", ".join(parts)


def esc(text: str) -> str:
    return text.replace("|", "/").replace("\n", " ").strip()


def repo_block(repo: str) -> list[str]:
    lines = [f"### {repo}", ""]
    main = gh_json(["api", f"repos/{repo}/commits/main"])
    if not isinstance(main, dict):
        return [*lines, "unreadable with this token (no data written)", ""]
    sha = str(main.get("sha", ""))
    subject = str((main.get("commit") or {}).get("message", "")).splitlines()[0]
    lines.append(f"main: `{sha[:8]}` {esc(subject)[:100]}")
    lines.append("")
    prs = gh_json(
        [
            "pr",
            "list",
            "-R",
            repo,
            "--state",
            "open",
            "--limit",
            str(MAX_PRS),
            "--json",
            "number,title,isDraft,headRefName,headRefOid,labels,statusCheckRollup",
        ]
    )
    if not isinstance(prs, list):
        return [*lines, "open PRs unreadable", ""]
    lines.append(f"open PRs: {len(prs)} (cap {MAX_PRS})")
    lines.append("")
    if prs:
        lines += ["| PR | draft | head | tier | CI on head | title |", "|---|---|---|---|---|---|"]
    for pr in prs:
        tiers = [
            x["name"] for x in pr.get("labels", []) if str(x.get("name", "")).startswith("tier:")
        ]
        lines.append(
            f"| #{pr['number']} | {'y' if pr.get('isDraft') else 'n'} | "
            f"`{str(pr.get('headRefOid', ''))[:8]}` | {','.join(tiers) or '-'} | "
            f"{ci_summary(pr.get('statusCheckRollup'))} | {esc(str(pr.get('title', '')))[:80]} |"
        )
    lines.append("")
    return lines


def machine_block() -> str:
    lines = [
        BEGIN,
        f"Generated {now_sgt()} by scripts/handoff/update_state.py. Do not hand-edit.",
        "",
    ]
    for repo in REPOS:
        lines += repo_block(repo)
    lines.append(END)
    return "\n".join(lines)


def write_state() -> int:
    text = STATE.read_text(encoding="utf-8")
    pattern = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END), re.S)
    if not pattern.search(text):
        print(f"no machine block markers in {STATE}", file=sys.stderr)
        return 1
    block = machine_block()
    STATE.write_text(pattern.sub(lambda _m: block, text, count=1), encoding="utf-8")
    print(f"updated {STATE.relative_to(ROOT)}")
    return 0


def append_log(author: str, message: str) -> int:
    author = author.strip().lower()
    if author not in ("lead", "claude"):
        print("author must be lead or claude", file=sys.stderr)
        return 2
    clean = esc(message)
    mine = [x for x in LOG.read_text(encoding="utf-8").splitlines() if f"| author={author} |" in x]
    if mine and mine[-1].split(" | ", 2)[-1] == clean:
        print(f"skipped: identical to the last {author} entry")
        return 0
    line = f"- {now_sgt()} | author={author} | {clean}\n"
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(line)
    print(line.rstrip())
    return 0


def log_since(author: str) -> int:
    entries = [x for x in LOG.read_text(encoding="utf-8").splitlines() if x.startswith("- 20")]
    tag = f"| author={author.strip().lower()} |"
    last = max((i for i, x in enumerate(entries) if tag in x), default=-1)
    for entry in entries[last + 1 :]:
        print(entry)
    if last == len(entries) - 1:
        print(f"(no entries after the last by {author})")
    return 0


def parse_log(text: str) -> list[tuple[datetime, str, str]]:
    """Return (time, author, message) for each well-formed LOG line."""
    out = []
    pat = re.compile(r"^- (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) SGT \| author=(\w+) \| (.*)$")
    for line in text.splitlines():
        m = pat.match(line)
        if m:
            when = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=SGT)
            out.append((when, m.group(2), m.group(3)))
    return out


def silent_hours(
    entries: list[tuple[datetime, str, str]], author: str, now: datetime
) -> float | None:
    """Hours since the author's last real entry. Automatic usage alerts are not work."""
    real = [e for e in entries if e[1] == author and USAGE_ALERT not in e[2]]
    if not real:
        return None
    return (now - max(e[0] for e in real)).total_seconds() / 3600


def has_closeout(entries: list[tuple[datetime, str, str]], today: str) -> bool:
    return any(
        e[0].strftime("%Y-%m-%d") == today and e[2].lower().startswith("closeout:") for e in entries
    )


def pr_links_ticket(body: str) -> bool:
    return bool(re.search(r"\b(refs?|closes?|fix(es)?|resolves?)\s+(\S+)?#\d+", body or "", re.I))


def check_takeover(hours: float, strict: bool) -> int:
    now = datetime.now(SGT)
    reasons: list[str] = []
    notes: list[str] = []
    entries = parse_log(LOG.read_text(encoding="utf-8")) if LOG.exists() else []
    alerts = [e for e in entries if e[1] == "lead" and USAGE_ALERT in e[2]]
    if alerts and (now - alerts[-1][0]).total_seconds() < 3 * 3600:
        reasons.append(f"lead usage alert at {alerts[-1][0]:%Y-%m-%d %H:%M} SGT (usage trigger)")
    for who, other in (("lead", "claude"), ("claude", "lead")):
        hrs = silent_hours(entries, who, now)
        if hrs is None:
            notes.append(f"{who}: no work entry in LOG.md")
        elif hrs > hours:
            reasons.append(
                f"{who} silent {hrs:.1f} h (limit {hours:g} h); {other} takes over if work is open"
            )
        else:
            notes.append(f"{who}: last work entry {hrs:.1f} h ago")
    labeled = gh_json(
        [
            "issue",
            "list",
            "-R",
            PRIMARY_REPO,
            "--label",
            "takeover",
            "--state",
            "open",
            "--json",
            "number,title",
        ]
    )
    if isinstance(labeled, list) and labeled:
        reasons.append("open takeover issue(s): " + ", ".join(f"#{i['number']}" for i in labeled))
    elif labeled is None:
        notes.append("takeover label unreadable or not created yet; the pinned issue is the signal")
    pinned = gh_json(
        [
            "issue",
            "list",
            "-R",
            PRIMARY_REPO,
            "--search",
            "Handoff: Claude take over in:title",
            "--state",
            "open",
            "--json",
            "number,updatedAt",
        ]
    )
    if isinstance(pinned, list) and pinned:
        notes.append(
            f"pinned handoff issue #{pinned[0]['number']} updated {pinned[0]['updatedAt']}"
        )
    prs = gh_json(
        [
            "pr",
            "list",
            "-R",
            PRIMARY_REPO,
            "--state",
            "open",
            "--limit",
            str(MAX_PRS),
            "--json",
            "number,title,isDraft,createdAt,body,headRefName",
        ]
    )
    if isinstance(prs, list):
        old, unlinked = [], []
        for pr in prs:
            made = datetime.fromisoformat(pr["createdAt"].replace("Z", "+00:00"))
            if (now - made).total_seconds() > 24 * 3600:
                old.append(f"#{pr['number']}")
            if not pr_links_ticket(pr.get("body", "")):
                unlinked.append(f"#{pr['number']}")
        notes.append(f"open PRs: {len(prs)}; older than 1 day: {', '.join(old) or 'none'}")
        notes.append(f"PRs with no ticket link: {', '.join(unlinked) or 'none'}")
        heads = {p["headRefName"] for p in prs}
        branches = gh_json(["api", f"repos/{PRIMARY_REPO}/branches?per_page=100", "--paginate"])
        if isinstance(branches, list):
            extra = [b["name"] for b in branches if b["name"] != "main" and b["name"] not in heads]
            notes.append(
                f"remote branches with no open PR: {len(extra)} (report only, never delete)"
            )
    else:
        notes.append("open PRs unreadable with this token")
    if not has_closeout(entries, now.strftime("%Y-%m-%d")):
        notes.append("no 'closeout:' LOG line yet today")
    text = STATE.read_text(encoding="utf-8") if STATE.exists() else ""
    m = re.search(r"Hand part last updated:\*\*\s*(\d{4}-\d{2}-\d{2})", text)
    if m:
        age = (now.date() - datetime.strptime(m.group(1), "%Y-%m-%d").date()).days
        if age >= 1:
            notes.append(f"STATE.md hand part is {age} day(s) old")
    if GOAL_MARK not in text:
        notes.append("STATE.md does not restate the GOAL")
    print(f"TAKEOVER: {'yes' if reasons else 'no'}")
    for r in reasons:
        print(f"  reason: {r}")
    for n in notes:
        print(f"  note: {n}")
    return 2 if (reasons and strict) else 0


SECRET_PATTERNS = (
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    (
        "key-shaped token",
        re.compile(
            r"\b(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|AGE-SECRET-KEY-[A-Z0-9]+)\b"
        ),
    ),
    ("IPv4 address", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
    ("em or en dash", re.compile("[\u2013\u2014]")),
)
HOST_RE = re.compile(
    r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|io|ai|my|dev|app|cloud|local)\b", re.I
)


def lint_text(name: str, text: str) -> list[str]:
    found = []
    for label, pat in SECRET_PATTERNS:
        for m in pat.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            found.append(f"{name}:{line}: {label}")
    for m in HOST_RE.finditer(text):
        host = m.group(0).lower()
        ok = host in ALLOWED_EXACT or any(
            host == h or host.endswith("." + h) for h in ALLOWED_HOSTS
        )
        if not ok:
            line = text.count("\n", 0, m.start()) + 1
            found.append(f"{name}:{line}: hostname {host}")
    if name in NEEDS_GOAL and GOAL_MARK not in text:
        found.append(f"{name}: missing the GOAL block")
    return found


def lint() -> int:
    bad = 0
    for path in sorted((ROOT / "handoff").glob("*.md")):
        found = lint_text(path.name, path.read_text(encoding="utf-8"))
        legacy = path.name in LEGACY
        for item in found:
            print(("warn (legacy) " if legacy else "FAIL ") + item)
            bad += 0 if legacy else 1
    print("lint: clean" if bad == 0 else f"lint: {bad} problem(s) outside legacy files")
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--stdout", action="store_true")
    ap.add_argument("--append-log", nargs=2, metavar=("AUTHOR", "MESSAGE"))
    ap.add_argument("--log-since", metavar="AUTHOR")
    ap.add_argument("--check-takeover", action="store_true")
    ap.add_argument("--hours", type=float, default=SILENT_HOURS)
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--lint", action="store_true")
    args = ap.parse_args()
    if args.check_takeover:
        return check_takeover(args.hours, args.strict)
    if args.lint:
        return lint()
    if args.append_log:
        return append_log(*args.append_log)
    if args.log_since:
        return log_since(args.log_since)
    if args.stdout:
        print(machine_block())
        return 0
    return write_state()


if __name__ == "__main__":
    sys.exit(main())

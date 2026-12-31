"""SHARED_RULES.md numbered items must each have a DMS_CHECKS.md row.

    python scripts/verify/shared_rules_index.py --check
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "rules" / "SHARED_RULES.md"
INDEX = ROOT / "rules" / "DMS_CHECKS.md"
_RULE = re.compile(r"^(\d+)\. ", re.M)
_ROW = re.compile(r"^\| (\d+) \| (.+) \|$", re.M)
_TICK = re.compile(r"`([^`]+)`")


def rule_numbers(text: str) -> list[int]:
    return [int(n) for n in _RULE.findall(text)]


def index_rows(text: str) -> dict[int, str]:
    out: dict[int, str] = {}
    for match in _ROW.finditer(text):
        out[int(match.group(1))] = match.group(2).strip()
    return out


def paths_in(cell: str) -> list[str]:
    found: list[str] = []
    for tick in _TICK.findall(cell):
        token = tick.split()[0]
        if "/" in token or token.endswith((".py", ".yml", ".md", ".json", ".txt")):
            found.append(token)
    return found


def check(root: Path = ROOT) -> list[str]:
    rules = rule_numbers((root / "rules" / "SHARED_RULES.md").read_text(encoding="utf-8"))
    rows = index_rows((root / "rules" / "DMS_CHECKS.md").read_text(encoding="utf-8"))
    messages: list[str] = []
    if not rules:
        messages.append("SHARED_RULES.md has no numbered rules")
        return messages
    if set(rules) != set(rows):
        messages.append(
            f"DMS_CHECKS.md rows {sorted(rows)} do not match SHARED_RULES {rules}"
        )
    for number in rules:
        cell = rows.get(number, "")
        files = paths_in(cell)
        if not files and "not enforced yet" not in cell.lower():
            messages.append(f"rule {number}: name a check path, or say not enforced yet")
        for rel in files:
            if not (root / rel).exists():
                messages.append(f"rule {number}: {rel} does not exist")
    return messages


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", required=True)
    parser.parse_args(argv)
    messages = check()
    if messages:
        print("\n".join(messages), file=sys.stderr)
        return 1
    print("shared_rules_index ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

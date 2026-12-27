"""Shared shrink-only allowlist: found == allow, allow subset of ceiling."""

from __future__ import annotations


def load_keys(text: str) -> set[str]:
    return {
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.startswith("#")
    }


def violations(found: set[str], allow: set[str], ceiling: set[str]) -> list[str]:
    messages: list[str] = []
    for key in sorted(allow - ceiling):
        messages.append(f"allowlist key is not in the day-1 ceiling: {key}")
    for key in sorted(found - allow):
        messages.append(f"new site (not on the allowlist): {key}")
    for key in sorted(allow - found):
        messages.append(f"allowlist line is gone; remove it: {key}")
    return messages


def render(header: str, keys: set[str]) -> str:
    body = "\n".join(sorted(keys))
    return header.rstrip() + "\n" + body + ("\n" if body else "")

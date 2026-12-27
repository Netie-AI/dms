"""Shared shrink-only allowlist.

Identity is every tab field after the path, so a file move or a line
renumber is not a new site. A new identity still fails.
"""

from __future__ import annotations


def load_keys(text: str) -> set[str]:
    return {
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.startswith("#")
    }


def identity(line: str) -> str:
    """Drop the path column (first tab field)."""
    parts = line.split("\t", 1)
    return parts[1] if len(parts) == 2 else line


def _by_id(keys: set[str]) -> dict[str, str]:
    return {identity(key): key for key in keys}


def violations(
    found: set[str],
    allow: set[str],
    ceiling: set[str],
    *,
    new: str = (
        "{site}: new site. Remove it. Do not add a line to the allowlist."
    ),
    gone: str = "this allowlist line is gone from the code; delete it: {site}",
    extra_ceiling: str = (
        "do not add keys to the allowlist (the ceiling may only shrink). Remove: {site}"
    ),
) -> list[str]:
    found_ids = _by_id(found)
    allow_ids = _by_id(allow)
    ceiling_ids = _by_id(ceiling)
    messages: list[str] = []
    for ident in sorted(set(allow_ids) - set(ceiling_ids)):
        messages.append(extra_ceiling.format(site=allow_ids[ident]))
    for ident in sorted(set(found_ids) - set(allow_ids)):
        messages.append(new.format(site=found_ids[ident]))
    for ident in sorted(set(allow_ids) - set(found_ids)):
        messages.append(gone.format(site=allow_ids[ident]))
    return messages


def render(header: str, keys: set[str]) -> str:
    body = "\n".join(sorted(keys))
    return header.rstrip() + "\n" + body + ("\n" if body else "")

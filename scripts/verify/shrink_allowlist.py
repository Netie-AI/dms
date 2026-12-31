"""Shared shrink-only allowlist.

Identity is path + qualname + snippet. A path-only move is allowed only
when the old path is gone from the scan. Two sites must not share one
identity. A copied site in another file is a new site.

A listed site that is gone from the code is a warning, not a fail (a fix
PR must stay green). New sites, ceiling growth, and shared identities fail.
"""

from __future__ import annotations

import hashlib
import os
import sys
from collections import Counter, defaultdict


def load_keys(text: str) -> set[str]:
    return {
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.startswith("#")
    }


def identity(line: str) -> str:
    """path + qualname + snippet (the full key)."""
    return line


def path_of(line: str) -> str:
    return line.split("\t", 1)[0]


def rest_of(line: str) -> str:
    """Every tab field after the path (qualname + snippet, ...)."""
    parts = line.split("\t", 1)
    return parts[1] if len(parts) == 2 else ""


def ceiling_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def emit_warning(message: str) -> None:
    """Print to stderr. On GitHub Actions, also emit a ``::warning`` command."""
    print(message, file=sys.stderr)
    if os.environ.get("GITHUB_ACTIONS"):
        print(f"::warning::{message}", file=sys.stderr)


def classify(
    found: set[str] | list[str],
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
    shared: str = (
        "two sites share one identity. Each site needs its own allowlist line "
        "(path is part of identity): {site}"
    ),
) -> tuple[list[str], list[str]]:
    """Return (failures, gone_warnings).

    Failures: new sites, ceiling growth, shared identities.
    Gone lines are warnings only so a PR that fixes a listed site stays green.
    """
    failures: list[str] = []
    if isinstance(found, list):
        for site, count in sorted(Counter(found).items()):
            if count > 1:
                failures.append(shared.format(site=site))
        found_set = set(found)
    else:
        found_set = found

    found_paths = {path_of(key) for key in found_set}
    found_by_rest: dict[str, list[str]] = defaultdict(list)
    allow_by_rest: dict[str, list[str]] = defaultdict(list)
    for key in found_set:
        found_by_rest[rest_of(key)].append(key)
    for key in allow:
        allow_by_rest[rest_of(key)].append(key)

    matched_found: set[str] = set(found_set & allow)
    matched_allow: set[str] = set(found_set & allow)

    for key in found_set:
        if key in matched_found:
            continue
        rest = rest_of(key)
        if len(found_by_rest[rest]) != 1:
            continue
        candidates = [
            item
            for item in allow_by_rest.get(rest, [])
            if item not in matched_allow and path_of(item) not in found_paths
        ]
        if len(candidates) == 1:
            matched_found.add(key)
            matched_allow.add(candidates[0])

    for ident in sorted(allow - ceiling):
        failures.append(extra_ceiling.format(site=ident))
    for ident in sorted(found_set - matched_found):
        failures.append(new.format(site=ident))
    gone_msgs = [gone.format(site=ident) for ident in sorted(allow - matched_allow)]
    return failures, gone_msgs


def violations(
    found: set[str] | list[str],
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
    shared: str = (
        "two sites share one identity. Each site needs its own allowlist line "
        "(path is part of identity): {site}"
    ),
) -> list[str]:
    failures, _gone = classify(
        found,
        allow,
        ceiling,
        new=new,
        gone=gone,
        extra_ceiling=extra_ceiling,
        shared=shared,
    )
    return failures


def render(header: str, keys: set[str]) -> str:
    body = "\n".join(sorted(keys))
    return header.rstrip() + "\n" + body + ("\n" if body else "")

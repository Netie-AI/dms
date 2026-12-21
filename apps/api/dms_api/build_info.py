"""HEALTH-SHA-01: which build is running, resolved once per process.

``/health`` names the commit so anyone can say which build is live. The value
is resolved once (warmed in the app lifespan, cached after) and never per
request, so ``/health`` gains no subprocess.

Order:

1. ``DMS_BUILD_SHA``. Swap scenario (CLAUDE.md rule 6): an image build or a
   tarball install has no ``.git``, so the builder stamps the commit here. A
   value that is not 40 hex characters is reported as ``unknown:invalid``,
   never echoed back.
2. ``git rev-parse HEAD`` in the repo root, only when that root has a ``.git``
   (so an installed copy never reports some unrelated parent repository), no
   shell, short timeout.
3. ``unknown``. Never empty, never a crash.

``dirty`` is ``git status --porcelain --untracked-files=no`` at the same moment
on the git path: true when tracked files differ from HEAD. It is ``None`` when
the SHA did not come from git, because then nothing local can say.
"""

from __future__ import annotations

import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

ENV_KEY = "DMS_BUILD_SHA"
UNKNOWN = "unknown"
UNKNOWN_INVALID = "unknown:invalid"
GIT_TIMEOUT_S = 2.0

_SHA_RE = re.compile(r"[0-9a-f]{40}")

#: apps/api/dms_api/build_info.py -> repo root.
REPO_ROOT = Path(__file__).resolve().parents[3]


def _git(root: Path, *args: str) -> str | None:
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", str(root), *args],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def resolve_build(root: Path | None = None, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Uncached resolver. ``root`` and ``env`` are for tests."""
    environ = os.environ if env is None else env
    raw = (environ.get(ENV_KEY) or "").strip()
    if raw:
        sha = raw.lower()
        if _SHA_RE.fullmatch(sha):
            return {"sha": sha, "source": "env", "dirty": None}
        return {"sha": UNKNOWN_INVALID, "source": "env", "dirty": None}

    repo = REPO_ROOT if root is None else root
    if (repo / ".git").exists():
        out = _git(repo, "rev-parse", "HEAD")
        sha = (out or "").strip().lower()
        if _SHA_RE.fullmatch(sha):
            status = _git(repo, "status", "--porcelain", "--untracked-files=no")
            dirty = None if status is None else bool(status.strip())
            return {"sha": sha, "source": "git", "dirty": dirty}

    return {"sha": UNKNOWN, "source": "none", "dirty": None}


@lru_cache(maxsize=1)
def build_info() -> dict[str, Any]:
    """Cached for the life of the process. Call ``build_info.cache_clear()`` in tests."""
    return resolve_build()

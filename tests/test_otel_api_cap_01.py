"""DEPS-OTEL-CAP-01: every install of the API keeps opentelemetry-api below 1.46.

opentelemetry-api 1.46.0 made ``get_logger`` keyword-only and moved its proxy
logger provider. fastapi 0.142 to 0.165.1 then switches its native telemetry
on with nothing configured and calls ``get_logger`` positionally, so every
HTTP request raises TypeError (a 500 from /health in the API image).

The bound sits in two places because the API image never installs the root
project: root ``pyproject.toml`` and the main pip RUN in ``apps/api/Dockerfile``.
This fails when either file drops or widens the bound, and when the installed
library is 1.46 or later. Delete it, with both bounds, once a fastapi release
calls ``get_logger`` by keyword and recognises the 1.46 proxy provider.
"""

from __future__ import annotations

import re
import tomllib
from importlib.metadata import version
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

_REPO = Path(__file__).resolve().parents[1]
_NAME = "opentelemetry-api"
_BROKEN = Version("1.46.0")
_GOOD = Version("1.45.3")


def _holds(req: Requirement) -> bool:
    return not req.specifier.contains(_BROKEN) and req.specifier.contains(_GOOD)


def test_root_pyproject_bounds_opentelemetry_api() -> None:
    data = tomllib.loads((_REPO / "pyproject.toml").read_text(encoding="utf-8"))
    reqs = [Requirement(raw) for raw in data["project"]["dependencies"]]
    bound = [req for req in reqs if req.name == _NAME]
    assert bound, f"{_NAME} has no bound in [project].dependencies"
    assert all(_holds(req) for req in bound), [str(req) for req in bound]


def _instructions(text: str) -> list[str]:
    """Dockerfile instructions, each with its backslash continuations joined."""
    out: list[str] = []
    current = ""
    for line in text.splitlines():
        if not current and (not line.strip() or line.lstrip().startswith("#")):
            continue
        current += line.rstrip("\\") + " "
        if not line.rstrip().endswith("\\"):
            out.append(current)
            current = ""
    if current:
        out.append(current)
    return out


def test_api_image_bounds_opentelemetry_api_where_it_installs_fastapi() -> None:
    text = (_REPO / "apps/api/Dockerfile").read_text(encoding="utf-8")
    runs = [run for run in _instructions(text) if run.startswith("RUN ") and '"fastapi' in run]
    assert runs, "no RUN installs fastapi in apps/api/Dockerfile"
    for run in runs:
        tokens = [Requirement(tok) for tok in re.findall(r'"([^"]+)"', run)]
        bound = [req for req in tokens if req.name == _NAME]
        assert bound, f"the RUN that installs fastapi has no {_NAME} bound"
        assert all(_holds(req) for req in bound), [str(req) for req in bound]


def test_installed_opentelemetry_api_is_below_the_break() -> None:
    assert Version(version(_NAME)) < _BROKEN, version(_NAME)

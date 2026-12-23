"""The API image holds every package of this repo that the API code imports.

``ao_vendor`` was imported inside a function and never installed in the image: the tests were
green and ``POST /v1/ontology/review/propose`` was a 500 on every appliance.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = (ROOT / "apps" / "api" / "Dockerfile").read_text(encoding="utf-8")
#: Folder under packages/ -> the names one can import from it.
OURS = {
    p.name: {m.name for m in p.iterdir() if (m / "__init__.py").is_file() and m.name != "tests"}
    for p in (ROOT / "packages").iterdir()
    if p.is_dir()
}
INSTALLED = {name for name in OURS if f"-e ./packages/{name} " in DOCKERFILE}


def _imported(folder: Path) -> set[str]:
    out: set[str] = set()
    for path in folder.rglob("*.py"):
        if "tests" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                out |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                out.add(node.module.split(".")[0])
    return out


def test_the_image_installs_every_own_package_it_imports() -> None:
    assert "executor" in INSTALLED, "this test no longer reads the Dockerfile right"
    used = _imported(ROOT / "apps" / "api")
    for name in INSTALLED:
        used |= _imported(ROOT / "packages" / name)
    missing = {name for name, modules in OURS.items() if modules & used} - INSTALLED
    assert missing == set(), f"imported by the API and not in its image: {missing}"
    path_line = next(x for x in DOCKERFILE.splitlines() if x.startswith("ENV PYTHONPATH="))
    assert {n for n in INSTALLED if f"/app/packages/{n}" not in path_line} == set()

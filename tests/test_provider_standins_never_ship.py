"""The provider stand-ins are test tools: no DMS image, wheel or product module carries them.

The claude-cli shim answers on a developer's own plan login. It must never ship in a
build or serve other users. It lives under tests/provider_standins/, and these checks
fail if a build step or a product import ever reaches it.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STANDIN_NAMES = ("provider_standins", "claude_cli_messages", "mock_anthropic")


def _dockerfiles() -> list[Path]:
    found = [p for p in ROOT.rglob("Dockerfile*") if "node_modules" not in p.parts]
    return [p for p in found if not {"archive", "attic"} & set(p.relative_to(ROOT).parts)]


def test_no_image_copies_tests_or_the_whole_tree() -> None:
    dockerfiles = _dockerfiles()
    assert dockerfiles, "expected at least the API Dockerfile"
    offenders: list[str] = []
    for path in dockerfiles:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            m = re.match(r"\s*(COPY|ADD)\s+(?:--\S+\s+)*(.+)", line, re.IGNORECASE)
            if not m:
                continue
            sources = m.group(2).split()[:-1]
            for src in sources:
                if src in (".", "./", "*") or src.rstrip("/").split("/")[0] == "tests":
                    offenders.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()}")
    assert offenders == []


def test_the_wheel_finds_no_package_under_tests() -> None:
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    find = cfg["tool"]["setuptools"]["packages"]["find"]
    assert all(not w.startswith("tests") for w in find["where"])
    assert all("standin" not in inc and "test" not in inc for inc in find.get("include", []))


def test_no_product_module_names_a_stand_in() -> None:
    offenders: list[str] = []
    for base in ("apps", "packages"):
        for path in (ROOT / base).rglob("*"):
            if path.suffix not in {".py", ".ts", ".tsx", ".toml", ".json", ".yml", ".yaml"}:
                continue
            if "node_modules" in path.parts or "generated" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if any(name in text for name in STANDIN_NAMES):
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_the_stand_ins_live_under_tests() -> None:
    standins = ROOT / "tests" / "provider_standins"
    assert (standins / "claude_cli_messages.py").is_file()
    assert (standins / "mock_anthropic.py").is_file()
    text = (standins / "claude_cli_messages.py").read_text(encoding="utf-8")
    assert '"--bare"' not in text
    assert "require_loopback" in text

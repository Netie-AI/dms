"""OV-ROLES-01: every role DMS sends to OpenVault is one OpenVault accepts.

OpenVault refuses a role outside its ``ROUTE_ROLES`` with 422
``openvault_unknown_role`` before any model runs. Three DMS callers named
roles it never had (``sql_verify``, ``rank``, ``create``), so their model
step could not run: the qualifier verifier turned every candidate into a
reconfirm, and the other two fell back or failed. ``_OV_ROLES`` in
``dms_core.create_generator`` is DMS's one copy of that list.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from dms_core.create_generator import _OV_ROLES

ROOT = Path(__file__).resolve().parents[1] / "packages"
_CONST = re.compile(r'^\s*(?:ROLE|ROLE_ALIAS)\s*=\s*"([^"]*)"', re.M)
_ENV_DEFAULT = re.compile(r'environ\.get\(\s*"[A-Z_]*OV_ROLE"\s*,\s*"([^"]*)"\s*\)')


def _declared() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for path in sorted(ROOT.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for pattern in (_CONST, _ENV_DEFAULT):
            for match in pattern.finditer(text):
                found.append((path.relative_to(ROOT).as_posix(), match.group(1)))
    return found


def test_the_scan_sees_the_callers_that_were_wrong() -> None:
    files = {name for name, _ in _declared()}
    for name in (
        "executor/dms_executor/qualifier_ai.py",
        "executor/dms_executor/space_knowledge.py",
        "core/dms_core/create_app/harness.py",
        "core/dms_core/create_generator.py",
    ):
        assert name in files, name


@pytest.mark.parametrize(("where", "role"), _declared())
def test_every_declared_role_is_one_openvault_routes(where: str, role: str) -> None:
    assert role in _OV_ROLES, f"{where} sends role {role!r}; OpenVault answers 422"


def test_the_runtime_roles_match(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.create_app import harness
    from dms_executor import qualifier_ai, space_knowledge

    monkeypatch.delenv("DMS_CREATE_APP_OV_ROLE", raising=False)
    assert harness._role() in _OV_ROLES
    assert qualifier_ai.ROLE_ALIAS in _OV_ROLES
    assert space_knowledge.ROLE in _OV_ROLES

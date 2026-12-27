"""APP-SWITCHER-01: the Netie apps of this install, for the menu behind the tile at the top left.

One small file lists them. The installer writes it, or an owner does on Netie Crew's page "Netie
apps". ``DMS_SUITE_FILE`` names it. Swap: a site that runs DMS alone leaves it unset, and then this
route is not mounted and Studio shows its own mark. The file is read again on every look, so a
change needs no restart.

The contract is docs/SUITE.md of Netie Crew. ``suite_list.py`` is its reader: a copy that is never
edited here (tests/test_app_switcher_01.py compares it). It lets clean apps through and nothing
else.

Read-only, so it does not call the compliance gate. It says names and addresses of apps, by role. No
Space, no question and no row passes through here, and each app keeps its own sign-in.
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter

from dms_api import auth_sso, suite_list
from dms_api.deps import SettingsDep

router = APIRouter(prefix="/v1/suite", tags=["suite"])

HERE = "dms"
#: Everybody else gets the apps that were opened to viewers, also a role that nobody knows.
_SEES_ALL = frozenset({"admin", "steward", "analyst"})
_health = suite_list.Health()


def _file() -> str:
    return os.environ.get("DMS_SUITE_FILE", "").strip()


def enabled() -> bool:
    return bool(_file())


@router.get("")
def read_suite(settings: SettingsDep) -> dict[str, Any]:
    guest = False  # of the public demo: a viewer, but the company's own addresses are not for them
    if auth_sso.enabled():
        person = auth_sso.current_principal()
        role = person.role if person is not None else ""
        guest = person is not None and person.guest_demo
    else:  # DR-0004: without sign-in everybody is the one actor the server was given
        role = settings.dms_actor_role or "steward"
    viewer = role.strip().lower() not in _SEES_ALL
    apps = suite_list.read(_file()).apps
    seen = [a for a in apps if a.id == HERE or not guest and (a.viewers or not viewer)]
    here = next((a for a in seen if a.id == HERE), None)
    up = _health.look([a for a in seen if a.id != HERE], here=here)
    return {"here": HERE, "apps": suite_list.public(seen, up, here=HERE, viewer=viewer)}

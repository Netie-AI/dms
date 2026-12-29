# ruff: noqa: E501
"""TEAM-2: a second member of the same Space reuses what an answer handed out.

Run in the runner: ``python scripts/fde/team/probe2.py``. Also times the first
progress event of an ask, and reads it as the other member.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from typing import Any

import common as c


def stages(who: c.Person, ask_id: str, t0: float, out: list[float]) -> None:
    """Seconds from ``t0`` to each stage event ``who`` is sent."""
    with who.http.stream("GET", f"/v1/studio/ask/{ask_id}/events") as res:
        if res.status_code != 200:
            return
        for line in res.iter_lines():
            if '"stage"' in line:
                out.append(round(time.time() - t0, 1))


def main() -> None:
    spaces = json.loads((c.WORK / "state.json").read_text())["spaces"]
    owner, finance, admin = c.Person("owner"), c.Person("finance"), c.Person("itadmin")
    for p in (owner, finance, admin):
        print("login", p.who, p.login())
    ask_id = str(uuid.uuid4())
    mine: list[float] = []
    theirs: list[float] = []
    t0 = time.time()
    listeners = [threading.Thread(target=stages, args=(owner, ask_id, t0, mine)),
                 threading.Thread(target=stages, args=(finance, ask_id, t0, theirs))]
    for t in listeners:
        t.start()
    code, env = owner.call("POST", "/v1/chat/ask", headers={"x-dms-ask-id": ask_id},
                           json={"question": "List the suppliers and their payment terms in days.",
                                 "space_id": spaces["anchor"], "session_id": ask_id})
    took = round(time.time() - t0, 1)
    for t in listeners:
        t.join(timeout=320)
    env = env if isinstance(env, dict) else {}
    result = env.get("result") or {}
    print("ask", code, "seconds", took, "rows", len(env.get("rows") or []))
    print("progress owner first", mine[:1], "events", len(mine), "| other member events", len(theirs))
    handles: list[tuple[str, str, str, dict[str, Any]]] = []
    if env.get("drillthrough_token"):
        handles.append(("drill", "POST", "/v1/chat/drillthrough", {"json": {"token": env["drillthrough_token"]}}))
    if result.get("id"):
        handles.append(("page", "GET", f"/v1/results/{result['id']}", {}))
        handles.append(("download", "GET", f"/v1/results/{result['id']}/download?format=csv", {}))
    card = (env.get("reconfirm") or {}).get("token")
    if card:
        handles.append(("card", "POST", "/v1/chat/ask/confirm", {"json": {"token": card, "yes": "yes"}}))

    def each(who: c.Person, label: str) -> None:
        for name, method, path, kw in handles:
            got, _ = who.call(method, path, **kw)
            print(label, name, got)

    each(finance, "other member")
    each(owner, "asker")
    code, out = admin.call("POST", "/v1/space-members",
                           json={"email": c.email("owner"), "space_id": spaces["anchor"], "member": False})
    print("remove", code, str(out)[:120])
    each(owner, "asker after removal")
    code, _ = admin.call("POST", "/v1/space-members",
                         json={"email": c.email("owner"), "space_id": spaces["anchor"], "member": True})
    print("add back", code)


if __name__ == "__main__":
    main()

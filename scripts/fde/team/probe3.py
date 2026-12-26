# ruff: noqa: E501
"""TEAM-2: a signed-in steward grants, takes back and defines, with no operator.

Run in the runner: ``python scripts/fde/team/probe3.py``.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import common as c


def show(label: str, got: tuple[int, Any]) -> Any:
    code, out = got
    detail = out.get("detail") if isinstance(out, dict) and code >= 400 else ""
    print(label, code, str(detail)[:90])
    return out if isinstance(out, dict) else {}


def main() -> None:
    state = json.loads((c.WORK / "state.json").read_text())
    sid = state["spaces"]["rimbun"]
    source, tables = state["sources"]["rimbun"], state["tables"]["rimbun"]
    who = {n: c.Person(n) for n in ("steward", "hr", "owner", "clerk")}
    for p in who.values():
        p.login()
    steward = who["steward"]
    invoices = [t for t in tables if "invoice" in t] or tables[:1]
    path = f"/v1/studio/sources/{source}"

    def ask(label: str) -> None:
        code, env = who["clerk"].call("POST", "/v1/chat/ask", json={
            "question": "How many invoices do we have?", "space_id": sid, "session_id": str(uuid.uuid4())})
        env = env if isinstance(env, dict) else {}
        print(label, code, "rows", len(env.get("rows") or []), "abstained", env.get("abstained"),
              str(env.get("text") or env.get("answer"))[:90].replace("\n", " "))

    show("analyst grants", who["owner"].call("POST", path + "/grants", json={"tables": invoices}))
    show("other Space's steward grants", who["hr"].call("POST", path + "/grants", json={"tables": invoices}))
    ask("before")
    show("steward takes back", steward.call("POST", path + "/revoke", json={"tables": invoices}))
    ask("after revoke")
    show("steward grants", steward.call("POST", path + "/grants", json={"tables": invoices}))
    ask("after grant")

    note = show("definition proposed", steward.call("POST", "/v1/studio/knowledge", json={
        "space_id": sid, "body": "Team2 probe: sales means invoiced amount."})).get("note_id")
    if note:
        show("approved", steward.call("POST", f"/v1/studio/knowledge/{note}/approve"))
        edits = [show("revised", steward.call("POST", f"/v1/studio/knowledge/{note}/revise",
                      json={"body": f"Team2 probe {n}: sales means non-void invoiced amount."})).get("note_id") for n in (1, 2)]
        for edit in edits:
            show("revision approved", steward.call("POST", f"/v1/studio/knowledge/{edit}/approve"))

    out = show("ontology proposed", steward.call("POST", "/v1/ontology/data/propose", params={"space_id": sid}, timeout=900))
    items = out.get("items") or []
    if items:
        item = items[0]["id"]
        show("analyst approves item", who["owner"].call("POST", f"/v1/ontology/data/items/{item}/approve"))
        show("other Space's steward approves item", who["hr"].call("POST", f"/v1/ontology/data/items/{item}/approve"))
        show("steward approves item", steward.call("POST", f"/v1/ontology/data/items/{item}/approve"))


if __name__ == "__main__":
    main()

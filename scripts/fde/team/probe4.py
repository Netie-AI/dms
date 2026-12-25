# ruff: noqa: E501
"""TEAM-2: the two asks an earlier run refused wrongly, asked again three times each.

Run in the runner: ``python scripts/fde/team/probe4.py``.
"""

from __future__ import annotations

import json
import uuid

import common as c


def main() -> None:
    spaces = json.loads((c.WORK / "state.json").read_text())["spaces"]
    cases = (
        ("owner", "rimbun", ["Total invoiced in July 2026 for Rimbun, excluding void invoices?"]),
        ("purchaser", "anchor", ["那Saigon Fasteners的付款账期是多少天？", "那它2026年的发货总金额是多少？"]),
    )
    for who, space, questions in cases:
        person = c.Person(who)
        person.login()
        for turn in range(3):
            session = str(uuid.uuid4())
            for question in questions:
                code, env = person.call("POST", "/v1/chat/ask", json={
                    "question": question, "space_id": spaces[space], "session_id": session})
                env = env if isinstance(env, dict) else {}
                print(who, turn, code, "abstained", env.get("abstained"), "rows", str(env.get("rows"))[:60],
                      "|", str(env.get("text") or env.get("answer"))[:80].replace("\n", " "))


if __name__ == "__main__":
    main()

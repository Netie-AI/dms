#!/usr/bin/env python3
"""Offline playbook-agent check on an invented mill company.

Gold is the SQL result on that mill. Questions are invented for this fixture.
No held-out pack is read. ``--self-check`` uses a scripted model and needs no key.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "playbook_mill" / "millbrook.yaml"

QUESTIONS: list[dict[str, str]] = [
    {
        "id": "q_shipped",
        "question": "How many orders have shipped?",
        "sql": "SELECT COUNT(*) AS n FROM orders WHERE status = 'shipped'",
    },
    {
        "id": "q_net",
        "question": "What are net sales?",
        "sql": (
            "SELECT SUM(l.line_amount) AS n FROM order_lines l "
            "JOIN orders o ON o.order_id = l.order_id "
            "WHERE o.status <> 'cancelled'"
        ),
    },
    {
        "id": "q_staff",
        "question": "How many staff have an email on file?",
        "sql": "SELECT COUNT(*) AS n FROM staff WHERE email IS NOT NULL",
    },
]


def build_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE customers (
            customer_id INTEGER, name TEXT, city TEXT
        );
        CREATE TABLE orders (
            order_id INTEGER, customer_id INTEGER, status TEXT, ordered_on TEXT
        );
        CREATE TABLE order_lines (
            line_id INTEGER, order_id INTEGER, line_amount REAL
        );
        CREATE TABLE staff (
            staff_id INTEGER, email TEXT, full_name TEXT
        );
        INSERT INTO customers VALUES
            (1, 'North Mill', 'Ipoh'),
            (2, 'South Mill', 'Johor');
        INSERT INTO orders VALUES
            (10, 1, 'shipped', '2026-01-04'),
            (11, 1, 'cancelled', '2026-01-05'),
            (12, 2, 'shipped', '2026-02-01'),
            (13, 2, 'open', '2026-02-02');
        INSERT INTO order_lines VALUES
            (1, 10, 100.0),
            (2, 11, 40.0),
            (3, 12, 25.5),
            (4, 13, 10.0);
        INSERT INTO staff VALUES
            (1, 'ada.mill@example.com', 'Ada Mill'),
            (2, 'bea.mill@example.com', 'Bea Mill'),
            (3, NULL, 'Cy Mill');
        """
    )
    con.commit()
    con.close()


def gold(path: Path, sql: str) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(path)
    rows = list(con.execute(sql))
    con.close()
    return rows


class Script:
    """One run_sql of the gold statement, then return_answer with the gold figure."""

    def __init__(self, sql: str, text: str) -> None:
        self.sql = sql
        self.text = text
        self.step = 0
        self.prefixes: list[str] = []

    def __call__(self, messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        system = messages[0].get("content") if messages else None
        if isinstance(system, list) and system:
            self.prefixes.append(str(system[0].get("text") or ""))
            assert system[0].get("cache_control") == {"type": "ephemeral"}
        self.step += 1
        if self.step == 1:
            return _call("run_sql", {"sql": self.sql})
        return _call("return_answer", {"text": self.text})


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    import json

    return {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ]
                }
            }
        ]
    }


def run_self_check() -> int:
    os.environ["DMS_PLAYBOOK_AGENT"] = "1"
    os.environ["DMS_PLAYBOOK_DIR"] = str(FIXTURE.parent)
    os.environ["DMS_PLAIN_PATH"] = "0"
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.playbook_agent import run_playbook

    right = wrong = refused = 0
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "mill.sqlite"
        build_db(db)
        grants = {"customers", "orders", "order_lines", "staff"}
        for item in QUESTIONS:
            rows = gold(db, item["sql"])
            figure = rows[0][0]
            chat = Script(item["sql"], str(figure))
            env = run_playbook(
                item["question"],
                warehouse=db,
                grantable=grants,
                dialect="sqlite",
                space_id="millbrook",
                session_id="eval",
                chat=chat,
            )
            if env is None or env.get("abstained"):
                refused += 1
                print(f"{item['id']} REFUSED")
                continue
            assert_envelope_valid(env)
            served = env.get("rows") or []
            got = None
            if served and isinstance(served[0], dict) and served[0]:
                got = next(iter(served[0].values()))
            if str(got) == str(figure) and str(figure) in str(env.get("text") or ""):
                right += 1
                print(f"{item['id']} RIGHT {figure}")
            else:
                wrong += 1
                print(f"{item['id']} WRONG got={got!r} gold={figure!r} text={env.get('text')!r}")
            prefix = chat.prefixes[0] if chat.prefixes else ""
            if "Net sales exclude" not in prefix:
                print("playbook rule missing from prefix")
                return 1
    print(f"right={right} wrong={wrong} refused={refused}")
    return 0 if wrong == 0 and refused == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-check", action="store_true")
    args = parser.parse_args()
    if not args.self_check:
        parser.error("pass --self-check")
    return run_self_check()


if __name__ == "__main__":
    sys.exit(main())

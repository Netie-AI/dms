# ruff: noqa: E501
"""``setup.py users`` before the API starts; ``setup.py company`` after."""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
from typing import Any

import common as c
import world

TENANT = os.environ.get("DMS_TENANT_ID", "")
PG = ["rimbun", "payroll", "rep_aisyah", "rep_weiming"]
TYPES = {int: "BIGINT", float: "DECIMAL(14,2)", str: "VARCHAR(120)"}
KEYS = {"customers": "cust_no", "invoices": "inv_no", "receipts": "receipt_no", "products": "sku",
        "outlets": "outlet_code", "items": "sku", "sales": "sale_id", "purchase_orders": "po_no",
        "staff": "staff_no"}
DATES = {"inv_date", "due_date", "receipt_date", "sale_date", "po_date", "received_date", "join_date"}


def _columns(cols: list[str], rows: list[tuple[Any, ...]]) -> list[str]:
    out = []
    for i, name in enumerate(cols):
        sample = next(row[i] for row in rows if row[i] is not None)
        out.append(f"{name} {'DATE' if name in DATES else TYPES[type(sample)]}")
    return out


def _load(cur: Any, tables: dict[str, Any]) -> None:
    for name, (cols, rows) in tables.items():
        parts = _columns(cols, rows)
        if name in KEYS:
            parts.append(f"PRIMARY KEY ({KEYS[name]})")
        cur.execute(f"CREATE TABLE {name} ({', '.join(parts)})")
        cur.executemany(f"INSERT INTO {name} VALUES ({', '.join(['%s'] * len(cols))})", rows)


def users() -> None:
    import psycopg
    import pymysql

    # importing dms_api builds the app, which reads the users file this writes
    os.environ["DMS_SSO"] = "0"
    from dms_api.auth_sso import hash_password

    c.WORK.mkdir(exist_ok=True)
    for d in ("ctl", "inflight", "excel"):
        (c.WORK / d).mkdir(exist_ok=True)
    pw = {who: secrets.token_urlsafe(18) for who in c.PEOPLE}
    lines = [f"tenant {TENANT} {c.TENANT_NAME}"]
    for who, (role, _s, _l, _j) in c.PEOPLE.items():
        lines.append(f"user {c.email(who)} {role} {TENANT} {hash_password(pw[who])}")
    os.umask(0o077)
    (c.WORK / "users.json").write_text(json.dumps(pw))
    (c.WORK / "sso_users.txt").write_text("\n".join(lines) + "\n")
    data = world.build()
    ro = os.environ["SOURCE_PASSWORD"]
    root = os.environ["POSTGRES_PASSWORD"]
    with psycopg.connect(host="127.0.0.1", port=5546, user="dms", password=root, dbname="dms",
                         autocommit=True) as con:
        con.execute(f"CREATE ROLE source_ro LOGIN PASSWORD '{ro}'")  # noqa: S608 (hex)
        for db in PG:
            con.execute(f"CREATE DATABASE {db}")
    for db in PG:
        with psycopg.connect(host="127.0.0.1", port=5546, user="dms", password=root, dbname=db) as con:
            with con.cursor() as cur:
                _load(cur, data[db])
                cur.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO source_ro")
    my = pymysql.connect(host="127.0.0.1", port=5544, user="root",
                         password=os.environ["MARIADB_ROOT_PASSWORD"], autocommit=True, charset="utf8mb4")
    cur = my.cursor()
    cur.execute("CREATE DATABASE seri CHARACTER SET utf8mb4")
    cur.execute("USE seri")
    _load(cur, data["seri"])
    cur.execute("CREATE USER source_ro@'127.0.0.1' IDENTIFIED BY %s", (ro,))
    cur.execute("GRANT SELECT ON seri.* TO source_ro@'127.0.0.1'")
    my.close()
    from openpyxl import Workbook  # test fixture: the company's own spreadsheets

    for name, (cols, rows) in data["anchor"].items():
        wb = Workbook()
        ws = wb.active
        ws.title = name
        ws.append(cols)
        for row in rows:
            ws.append(list(row))
        wb.save(c.WORK / "excel" / f"{name}.xlsx")
    print("users and sources ready")


def _ok(label: str, code: int, out: Any) -> Any:
    if code not in (200, 201):
        print(label, "HTTP", code, json.dumps(out, default=str)[:600], flush=True)
    return out if isinstance(out, dict) else {}


def company() -> None:
    state: dict[str, Any] = {"spaces": {}, "setup": []}
    who = {name: c.Person(name) for name in ("steward", "hr")}
    for p in who.values():
        print("login", p.who, p.login())
    for key, name in c.SPACES.items():
        maker = who["hr" if key == "payroll" else "steward"]
        t = time.time()
        out = _ok("space " + key, *maker.call("POST", "/v1/spaces", json={"name": name}))
        sid = out["space"]["id"]
        state["spaces"][key] = sid
        for person, (_r, spaces, _l, _j) in c.PEOPLE.items():
            if key in spaces and person != maker.who:
                _ok("member", *maker.call("POST", "/v1/space-members",
                    json={"space_id": sid, "email": c.email(person), "member": True}))
        if key == "anchor":
            files = [("files", (f.name, f.read_bytes())) for f in sorted((c.WORK / "excel").glob("*.xlsx"))]
            got = _ok("excel", *maker.call("POST", "/v1/studio/ingest-batch", files=files,
                                           data={"space_id": sid}))
            print("excel", json.dumps(got)[:400])
        else:
            tables = list(world.build()["seri" if key == "seri" else key])
            body = {
                "kind": "mysql" if key == "seri" else "postgresql",
                "host": "127.0.0.1", "port": 5544 if key == "seri" else 5546,
                "database": key, "user": "source_ro", "password": os.environ["SOURCE_PASSWORD"],
                "tables": tables, "space_id": sid, "encrypt": False,
            }
            got = _ok("connect " + key, *maker.call("POST", "/v1/studio/sources/sql", json=body))
            names = [t["bronze_table"] for t in got.get("tables", [])]
            code, _out = maker.call("POST", f"/v1/studio/sources/{got.get('source_id')}/grants",
                                    json={"tables": names})
            state["setup"].append({"space": key, "steward_grant_http": code})
            _ok("operator grant", *c.operator().call(
                "POST", f"/v1/studio/sources/{got.get('source_id')}/grants", json={"tables": names}))
            state.setdefault("sources", {})[key] = got.get("source_id")
            state.setdefault("tables", {})[key] = names
        approve(maker, sid, key, state)
        state["setup"].append({"space": key, "seconds": round(time.time() - t)})
        print("ready", key, round(time.time() - t), "s", flush=True)
        (c.WORK / "state.json").write_text(json.dumps(state, indent=1))


def approve(maker: c.Person, sid: str, key: str, state: dict[str, Any]) -> None:
    """Derive the ontology, then the model, as the steward, decides each proposal."""
    _ok("derive", *maker.call("POST", f"/v1/spaces/{sid}/ontology/derive", json={}))
    if key.startswith("rep_"):
        return
    items: list[dict[str, Any]] = []
    for step in ("compile", "propose"):
        out = _ok(step, *maker.call("POST", f"/v1/ontology/data/{step}", params={"space_id": sid}, timeout=900))
        print(step, key, "status", out.get("status"), str(out.get("reason") or "")[:100], "items", len(out.get("items") or []))
        items.extend(out.get("items") or [])
    items = items[:48]
    approved = 0
    for start in range(0, len(items), 16):
        batch = items[start : start + 16]
        lines = []
        for n, item in enumerate(batch):
            payload = dict(item.get("payload") or {})
            payload.pop("attributes", None)
            lines.append(f"{n}: {item['kind']} {json.dumps(payload, default=str)[:600]}")
        said = c.model(
            "Proposed definitions for your company's data:\n" + "\n".join(lines)
            + '\n\nReply with only a JSON list, one object per number: {"n":0,"approve":true}. '
            "Reject anything you believe is wrong.",
            "You are the data steward of a trading group. You know your tables. Be careful.",
        )
        for d in c.json_in(said, "[", "]") or []:
            if d.get("approve") and 0 <= int(d.get("n", -1)) < len(batch):
                code, _ = c.operator().call("POST", f"/v1/ontology/data/items/{batch[int(d['n'])]['id']}/approve")
                approved += code == 200
    print("ontology", key, "items", len(items), "approved", approved)
    _ok("derive", *maker.call("POST", f"/v1/spaces/{sid}/ontology/derive", json={}))


def govern() -> None:
    """The model decisions again, over Spaces already connected."""
    state = json.loads((c.WORK / "state.json").read_text())
    who = {name: c.Person(name) for name in ("steward", "hr")}
    for p in who.values():
        p.login()
    for key, sid in state["spaces"].items():
        approve(who["hr" if key == "payroll" else "steward"], sid, key, state)
    print("governed")


if __name__ == "__main__":
    {"users": users, "company": company, "govern": govern}[sys.argv[1]]()

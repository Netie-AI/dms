"""Steps of the client rehearsal. Run through ``scripts/fde/rehearsal.sh``.

Each step prints what it saw and writes it to ``/work/state.json``. Nothing here
prints a password.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import rehearsal_client as client

WORK = Path("/work")
STATE = WORK / "state.json"
API = "http://127.0.0.1:8190"
ERP = {"host": "127.0.0.1", "port": 5544, "database": "teguh_erp", "user": "teguh_ro"}


def state() -> dict[str, Any]:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save(**kv: Any) -> None:
    s = state()
    s.update(kv)
    STATE.write_text(json.dumps(s, indent=1, default=str))


def guard() -> None:
    """Stop before the weekly model plan is used up."""
    path = Path("/guard/usage.txt")
    if path.exists():
        used = float(path.read_text().split()[0])
        if used >= 0.91:
            raise SystemExit(f"weekly plan guard: usage {used}")


def call(method: str, path: str, **kw: Any) -> tuple[int, Any]:
    with httpx.Client(base_url=API, timeout=kw.pop("timeout", 600)) as http:
        res = http.request(method, path, **kw)
    try:
        return res.status_code, res.json()
    except ValueError:
        return res.status_code, res.text[:500]


def model(prompt: str, system: str, name: str = "haiku") -> str:
    guard()
    res = httpx.post(
        os.environ["OPENVAULT_URL"] + "/v1/chat/completions",
        json={
            "model": name,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=300,
    )
    res.raise_for_status()
    return str(res.json()["choices"][0]["message"]["content"] or "").strip()


def step_seed() -> None:
    """Build the client's ERP and a SELECT-only login, as their DBA would."""
    import pymysql

    truth = client.Truth()
    con = pymysql.connect(
        host="127.0.0.1",
        port=5544,
        user="root",
        password=os.environ["MARIADB_ROOT_PASSWORD"],
        autocommit=True,
    )
    cur = con.cursor()
    cur.execute("DROP DATABASE IF EXISTS teguh_erp")
    cur.execute("CREATE DATABASE teguh_erp CHARACTER SET utf8mb4")
    cur.execute("USE teguh_erp")
    for table, (cols, pk, fks) in client.SCHEMA.items():
        parts = [f"`{n}` {t}" for n, t in cols]
        parts.append(f"PRIMARY KEY ({', '.join(pk)})")
        parts += [f"FOREIGN KEY ({c}) REFERENCES {t} ({k})" for c, t, k in fks]
        cur.execute(f"CREATE TABLE `{table}` ({', '.join(parts)})")
        marks = ", ".join(["%s"] * len(cols))
        cur.executemany(f"INSERT INTO `{table}` VALUES ({marks})", truth.d[table])
    cur.execute("DROP USER IF EXISTS teguh_ro@'127.0.0.1'")
    cur.execute(
        "CREATE USER teguh_ro@'127.0.0.1' IDENTIFIED BY %s",
        (os.environ["FDE_SOURCE_PASSWORD"],),
    )
    cur.execute("GRANT SELECT ON teguh_erp.* TO teguh_ro@'127.0.0.1'")
    con.close()
    print("seeded", {k: len(v) for k, v in truth.d.items()})


def step_provision() -> None:
    """The runbook command, run where the appliance would have to run it."""
    cmd = [
        sys.executable,
        "scripts/ops/provision_tenant.py",
        "--tenant-id",
        os.environ["DMS_TENANT_ID"],
        "--name",
        "Teguh Distribution",
    ]
    env = {**os.environ, "DMS_TENANT_PROVISION": "1"}
    for label in ("first", "again"):
        out = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)
        print(label, out.returncode, out.stdout.strip(), out.stderr.strip()[-300:])
    code, health = call("GET", "/health")
    print("health", code, json.dumps(health)[:700])
    save(health=health)
    _code, listed = call("GET", "/v1/spaces")
    have = [s for s in listed.get("spaces", []) if s["name"] == "Teguh AR"]
    if have:
        save(space_id=have[0]["id"])
        return
    code, body = call("POST", "/v1/spaces", json={"name": "Teguh AR"})
    print("space", code, json.dumps(body)[:300])
    if code != 201:
        raise SystemExit("space not created")
    save(space_id=body["space"]["id"])


def step_connect() -> None:
    body = {
        "kind": "mysql",
        **ERP,
        "password": os.environ["FDE_SOURCE_PASSWORD"],
        "tables": list(client.SCHEMA),
        "space_id": state()["space_id"],
        "encrypt": False,
    }
    code, out = call("POST", "/v1/studio/sources/sql", json=body)
    if code != 200:
        print("connect", code, json.dumps(out)[:900])
        raise SystemExit("connect failed")
    save(receipt=out)
    keep = ("source_id", "truncated", "untyped_columns", "skipped", "note", "granted_tables")
    print("receipt", {k: out.get(k) for k in keep if k in out})
    print("receipt keys", sorted(out))
    print("tables", json.dumps(out.get("tables"))[:600])
    onto = out.get("ontology") or {}
    print("links", [(k["from"], k["from_columns"], k["to"]) for k in onto.get("links", [])])
    print("proposed", json.dumps(onto.get("proposed_links"))[:1500])
    print("propose error", onto.get("link_propose_error"))
    names = [t["bronze_table"] for t in out.get("tables", [])]
    code, granted = call(
        "POST", f"/v1/studio/sources/{out.get('source_id')}/grants", json={"tables": names}
    )
    print("grant", code, json.dumps(granted)[:300])
    save(grant=granted, grant_code=code)


def step_excel() -> None:
    files = client.write_excels(str(WORK))
    handles = [("files", (Path(f).name, open(f, "rb"))) for f in files]  # noqa: SIM115
    code, out = call(
        "POST", "/v1/studio/ingest-batch", files=handles, data={"space_id": state()["space_id"]}
    )
    for _n, (_name, fh) in handles:
        fh.close()
    print("excel", code, json.dumps(out)[:1500])
    save(excel=out, excel_code=code)


def step_ontology() -> None:
    sid = state()["space_id"]
    code, out = call("POST", f"/v1/spaces/{sid}/ontology/derive", json={})
    print("derive", code, json.dumps(out)[:600])
    save(derive=out)
    code, out = call("GET", f"/v1/spaces/{sid}/ontology")
    print("ontology", code, json.dumps(out)[:600])
    save(ontology=out)
    guard()
    code, out = call("POST", "/v1/ontology/data/compile", params={"space_id": sid}, timeout=900)
    print("compile", code, json.dumps(out)[:900])
    save(compile=out)
    code, out = call("GET", "/v1/ontology/data/diff", params={"space_id": sid})
    print("diff", code, json.dumps(out)[:900])
    save(diff=out)


def step_show(key: str, at: str = "0") -> None:
    """Print 5,000 characters of one saved reply."""
    text = json.dumps(state().get(key), default=str)
    print(len(text), text[int(at) : int(at) + 5000])


def main() -> None:
    name, *args = sys.argv[1:] or ["help"]
    fn = globals().get(f"step_{name}")
    if fn is None:
        raise SystemExit("steps: " + " ".join(k[5:] for k in globals() if k.startswith("step_")))
    start = time.time()
    fn(*args)
    if name == "show":
        return
    took = round((time.time() - start) / 60, 2)
    timings = state().get("minutes", {})
    timings[" ".join([name, *args])] = took
    save(minutes=timings)
    print(f"[{name}: {took} min]")


if __name__ == "__main__":
    main()

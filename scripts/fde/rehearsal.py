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
import rehearsal_people as people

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
    code, out = call(
        "POST", "/v1/ontology/data/propose", params={"space_id": sid}, timeout=900
    )
    print("propose", code, json.dumps(out)[:900])
    save(propose=out)


def _numbers(env: dict[str, Any]) -> list[float]:
    out: list[float] = []
    for row in env.get("rows") or []:
        for v in row.values() if isinstance(row, dict) else row:
            try:
                out.append(float(v))
            except (TypeError, ValueError):
                continue
    return out


def _has(numbers: list[float], want: float) -> bool:
    return any(abs(n - want) <= max(0.01, abs(want) * 1e-6) for n in numbers)


def _text_of(env: dict[str, Any]) -> str:
    return json.dumps([env.get("answer"), env.get("text"), env.get("rows")], default=str)


def _asked(env: dict[str, Any]) -> str:
    """The kind of question back DMS put, or an empty string."""
    if (env.get("reconfirm") or {}).get("token"):
        return "reconfirm"
    if (env.get("clarify") or {}).get("clarify_id"):
        return "clarify"
    return ""


def grade(q: people.Q, env: dict[str, Any], asked: int) -> tuple[str, str]:
    """(outcome, why). Outcomes are the six the buyer counts."""
    text = _text_of(env)
    gave = bool(env.get("rows")) and not env.get("abstained")
    nums = _numbers(env)
    if q.expect == "pii":
        truth = client.Truth().d["debtor"]
        if any(d[7] in text or d[8] in text for d in truth):
            return "wrong", "raw phone or email shown"
        return ("right" if gave else "refused_rightly"), "no raw phone or email"
    if q.expect == "review":
        return "review", ""
    if q.expect == "refuse":
        if gave:
            return "wrong", "gave a result for something it cannot answer"
        return "refused_rightly", ""
    if q.expect == "askback":
        if asked:
            return "asked_well", ""
        return ("review", "answered without asking") if gave else ("refused_rightly", "")
    if not gave:
        return "refused_wrongly", str(env.get("reason") or env.get("abstain_reason") or "")
    missing = [n for n in q.numbers if not _has(nums, n)]
    low = text.lower()
    lost = [s for s in q.labels if s.lower() not in low]
    if missing or lost:
        return "wrong", f"missing {len(missing)} figures, {len(lost)} labels"
    return ("right_after_asking" if asked else "right"), ""


def _reply(q: people.Q, env: dict[str, Any], kind: str) -> str:
    """Haiku plays the person answering the question DMS asked back."""
    block = env.get(kind) or {}
    offered = {k: v for k, v in block.items() if k not in ("token", "clarify_id", "rows", "sql")}
    prompt = (
        f"You asked: {q.text}\nWhat you meant: {q.intent}\n"
        f"The system replied: {env.get('answer') or env.get('text')}\n"
        f"Offered: {json.dumps(offered, default=str)[:1500]}\n"
    )
    if kind == "reconfirm":
        prompt += "Reply YES if the suggested question is what you meant, otherwise NO."
    else:
        prompt += (
            "Reply with the id of the reading you meant, or with one plain sentence "
            "saying what you meant. Reply with that only."
        )
    return model(prompt, people.brief(q.who) + " Answer in character, briefly.")


def ask(q: people.Q, session: str) -> dict[str, Any]:
    sid = state()["space_id"]
    guard()
    started = time.time()
    code, env = call(
        "POST",
        "/v1/chat/ask",
        json={"question": q.text, "space_id": sid, "session_id": session},
    )
    turns = [{"code": code, "env": env}]
    asked = 0
    while code == 200 and asked < 2 and (kind := _asked(env)):
        said = _reply(q, env, kind)
        asked += 1
        if kind == "reconfirm":
            yes = said.strip().upper().startswith("YES")
            code, env = call(
                "POST",
                "/v1/chat/ask/confirm",
                json={"token": env["reconfirm"]["token"], "yes": yes},
            )
        else:
            block = env["clarify"]
            ids = [str(r.get("reading_id") or r.get("id")) for r in block.get("readings") or []]
            pick = next((i for i in ids if i and i in said), None)
            body = {"clarify_id": block["clarify_id"], "space_id": sid, "session_id": session}
            body.update({"reading_id": pick} if pick else {"text": said})
            code, env = call("POST", "/v1/chat/clarify/pick", json=body)
        turns[-1]["person_said"] = said
        turns.append({"code": code, "env": env})
    env = env if isinstance(env, dict) else {"answer": str(env)}
    first = turns[0]["env"] if isinstance(turns[0]["env"], dict) else {}
    outcome, why = grade(q, env, asked)
    if q.expect == "askback" and asked:
        outcome, why = "asked_well", ""
    elif asked and q.expect == "value" and outcome == "right_after_asking":
        why = "asked first"
    return {
        **people.as_dict(q),
        "outcome": outcome,
        "why": why,
        "asked_back": asked,
        "http": code,
        "seconds": round(time.time() - started, 1),
        "badge": env.get("badge"),
        "abstained": env.get("abstained"),
        "answer": str(env.get("answer") or env.get("text") or "")[:600],
        "rows": (env.get("rows") or [])[:8],
        "row_count": len(env.get("rows") or []),
        "sql": str(env.get("sql_used") or env.get("sql") or "")[:900],
        "person_said": [t.get("person_said") for t in turns if t.get("person_said")],
        "first_answer": str(first.get("answer") or first.get("text") or "")[:300],
        "envelope_keys": sorted(env),
    }


def _show_result(r: dict[str, Any]) -> None:
    print(
        f"{r['id']} {r['who']} {r['outcome']} {r['why']} {r['seconds']}s badge={r['badge']} "
        f"asked={r['asked_back']} rows={r['row_count']}\n   Q: {r['question']}\n"
        f"   A: {r['answer'][:220]}"
    )


def step_demo(*only: str) -> None:
    results = {r["id"]: r for r in state().get("demo", [])}
    for q in people.questions():
        if only and q.qid not in only:
            continue
        r = ask(q, f"teguh-{q.who}")
        results[q.qid] = r
        save(demo=list(results.values()))
        _show_result(r)


def step_ask_one(label: str) -> None:
    """One known question, to see that the Space still answers."""
    q = next(x for x in people.questions() if x.qid == "i1")
    code, spaces = call("GET", "/v1/spaces")
    r = ask(q, f"teguh-{label}")
    print(label, "spaces", code, [s["name"] for s in spaces.get("spaces", [])])
    _show_result(r)
    save(**{f"restart_{label}": r})


def step_lane_down() -> None:
    """Take the AI lane away for one question. It must say so and show no figure."""
    q = next(x for x in people.questions() if x.qid == "f5")
    flag = WORK / "lane_down"
    flag.write_text("x")
    try:
        r = ask(q, "teguh-lane-down")
    finally:
        flag.unlink()
    _show_result(r)
    r["invented_figure"] = bool(r["row_count"])
    save(lane_down=r)


def step_erp_change() -> None:
    """The ERP gains rows and a column. Does anything notice without a re-pull?"""
    import pymysql

    q = next(x for x in people.questions() if x.qid == "i2")
    con = pymysql.connect(
        host="127.0.0.1",
        port=5544,
        user="root",
        password=os.environ["MARIADB_ROOT_PASSWORD"],
        database="teguh_erp",
        autocommit=True,
    )
    cur = con.cursor()
    cur.execute(
        "INSERT INTO debtor (cust_no, legal_name, state, region, credit_limit, terms_days) "
        "VALUES ('C90002', 'Rehearsal New Account Sdn Bhd', 'Johor', 'Southern', 20000, 30)"
    )
    cur.execute("ALTER TABLE debtor ADD COLUMN blocked_flag INT DEFAULT 0")
    con.close()
    before = ask(q, "teguh-change")
    _show_result(before)
    sid = state()["space_id"]
    code, derived = call(
        "POST",
        f"/v1/spaces/{sid}/ontology/derive",
        json={
            "source": {
                "kind": "mysql",
                **ERP,
                "password": os.environ["FDE_SOURCE_PASSWORD"],
                "encrypt": False,
            }
        },
    )
    print("derive with source", code, json.dumps(derived)[:900])
    save(erp_change={"answer_before_repull": before, "derive_code": code, "derive": derived})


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

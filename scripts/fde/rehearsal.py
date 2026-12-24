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
from concurrent.futures import ThreadPoolExecutor, as_completed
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
    """Wait while the weekly model plan is at its stop line. The owner resets it."""
    path = Path("/guard/usage.txt")
    stop = float(os.environ.get("REHEARSAL_USAGE_STOP", "0.97"))
    while path.exists() and (used := float(path.read_text().split()[0])) >= stop:
        print(f"weekly plan guard: usage {used}, waiting 5 minutes", flush=True)
        time.sleep(300)


def call(method: str, path: str, **kw: Any) -> tuple[int, Any]:
    with httpx.Client(base_url=API, timeout=kw.pop("timeout", 600)) as http:
        res = http.request(method, path, **kw)
    try:
        return res.status_code, res.json()
    except ValueError:
        return res.status_code, res.text[:500]


def model(prompt: str, system: str, name: str = "claude") -> str:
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
    code, out = call("POST", "/v1/ontology/data/propose", params={"space_id": sid}, timeout=900)
    print("propose", code, json.dumps(out)[:900])
    save(propose=out)


def _numbers(env: dict[str, Any]) -> list[float]:
    out: list[float] = []
    for row in env.get("rows") or []:
        for v in row.values() if isinstance(row, dict) else row:
            if isinstance(v, str):  # a price kept as text: "RM 350.00"
                v = v.removeprefix("RM").removeprefix("MYR").strip().replace(",", "")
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
    """The model plays the person answering the question DMS asked back."""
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


def ask(q: people.Q, session: str, turns_allowed: int = 2) -> dict[str, Any]:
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
    while code == 200 and asked < turns_allowed and (kind := _asked(env)):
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
        "at": round(started, 2),
        "badge": env.get("badge"),
        "first_abstain_reason": str(
            (first.get("reconfirm") or {}).get("reason_code")
            or first.get("abstain_reason")
            or (first.get("assumptions") or [""])[0]
        )[:120],
        "suggested": str((first.get("reconfirm") or {}).get("suggested_question") or "")[:200],
        "abstained": env.get("abstained"),
        "final_reason": "; ".join(str(a) for a in env.get("assumptions") or [])[:300],
        "answer": str(env.get("answer") or env.get("text") or "")[:1500],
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


def _together(jobs: list[tuple[people.Q, str]]) -> Any:
    """Ask several questions at once; ``REHEARSAL_PARALLEL=1`` asks one by one."""
    width = int(os.environ.get("REHEARSAL_PARALLEL", "1"))
    with ThreadPoolExecutor(max_workers=max(1, width)) as pool:
        yield from pool.map(lambda job: ask(*job), jobs)


def step_demo(*only: str) -> None:
    results = {r["id"]: r for r in state().get("demo", [])}
    asked = [q for q in people.questions() if not only or q.qid in only]
    # A follow-up ("And how about Penang?") needs its own session's history.
    by_session: dict[str, list[people.Q]] = {}
    for q in asked:
        by_session.setdefault(f"teguh-{q.who}", []).append(q)
    width = int(os.environ.get("REHEARSAL_PARALLEL", "1"))
    with ThreadPoolExecutor(max_workers=max(1, width)) as pool:
        done = [
            pool.submit(lambda s, qs: [ask(q, s) for q in qs], session, qs)
            for session, qs in by_session.items()
        ]
        for future in as_completed(done):
            for r in future.result():
                results[r["id"]] = r
                _show_result(r)
            save(demo=list(results.values()))


#: The everyday questions a trading firm's demo stands on (docs/sales/DEMO_TRADING.md).
PACK = ("o1", "o2", "o3", "o6", "f1", "f3", "f5", "f6", "s5", "i6")


def step_pack(samples: str = "3") -> None:
    """Ask the everyday pack several times over. Every sample is kept."""
    done = state().get("pack", [])
    by_id = {q.qid: q for q in people.questions()}
    wanted = [
        (by_id[qid], n)
        for n in range(1, int(samples) + 1)
        for qid in PACK
        if not any(r["id"] == qid and r["sample"] == n for r in done)
    ]
    jobs = [(q, f"teguh-{q.who}-pack{n}-{q.qid}") for q, n in wanted]
    for (_q, n), answered in zip(wanted, _together(jobs), strict=True):
        r = {**answered, "sample": n}
        done.append(r)
        save(pack=done)
        _show_result(r)
    good = {"right", "right_after_asking", "refused_rightly"}
    for qid in PACK:
        mine = [r for r in done if r["id"] == qid]
        print(qid, sum(r["outcome"] in good for r in mine), "of", len(mine))
    print("median seconds", sorted(r["seconds"] for r in done)[len(done) // 2])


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
        # The person is played by the same lane, so nobody replies while it is down.
        r = ask(q, "teguh-lane-down", turns_allowed=0)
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


def _items() -> list[dict[str, Any]]:
    s = state()
    out: list[dict[str, Any]] = []
    for name in ("compile", "propose"):
        out.extend((s.get(name) or {}).get("items") or [])
    return out


def _declare_month_link() -> None:
    """The steward declares what no proposer drafts: currency and month give the rate."""
    from dms_core.control_plane.onto_data import ontology_data_store

    link = {
        "name": "invoice_rate",
        "from_object": "bronze.teguh_erp_ar_invoice",
        "from_columns": ["currency", "invoice_date"],
        "from_transforms": ["", "month"],
        "to_object": "bronze.teguh_erp_fx_rate",
        "to_columns": ["currency", "rate_month"],
    }
    stored = ontology_data_store().store_proposal(
        {
            "status": "proposed",
            "source": "steward",
            "import_items": [{"kind": "link", "payload": link}],
        },
        created_by="11111111-1111-4111-8111-111111111111",
        space_id=state()["space_id"],
        tenant_id=os.environ["DMS_TENANT_ID"],
    )
    code, out = call("POST", f"/v1/ontology/data/items/{stored['items'][0]['id']}/approve")
    print("declare currency+month link", code, json.dumps(out)[:200])


def _tag_state() -> None:
    """The steward marks the customer's state as not personal, after looking at it."""
    named = {
        "space_id": state()["space_id"],
        "table": "bronze.teguh_erp_debtor",
        "column": "state",
    }
    code, out = call("GET", "/v1/ontology/data/tags/non-personal/preview", params=named)
    if code == 200:
        code, out = call(
            "POST", "/v1/ontology/data/tags/non-personal", json={**named, "digest": out["digest"]}
        )
    print("tag state non_personal", code, json.dumps(out)[:200])


def step_steward() -> None:
    """The steward (played by the model with her brief) decides each proposed item."""
    items = _items()
    decisions: list[dict[str, Any]] = []
    for start in range(0, len(items), 12):
        batch = items[start : start + 12]
        lines = []
        for n, item in enumerate(batch):
            payload = dict(item.get("payload") or {})
            payload.pop("attributes", None)
            lines.append(f"{n}: {item['kind']} {json.dumps(payload, default=str)[:600]}")
        said = model(
            "Proposed definitions for your company's data:\n"
            + "\n".join(lines)
            + "\n\nReply with only a JSON list, one object per number: "
            '{"n":0,"approve":true,"why":"..."}. Reject anything you believe is wrong.',
            people.brief("steward"),
        )
        start_at, end_at = said.find("["), said.rfind("]")
        picked = {d["n"]: d for d in json.loads(said[start_at : end_at + 1])}
        for n, item in enumerate(batch):
            d = picked.get(n) or {"approve": False, "why": "no decision"}
            row = {
                "item_id": item["id"],
                "kind": item["kind"],
                "approve": bool(d.get("approve")),
                "why": str(d.get("why"))[:160],
                "by": "simulated steward",
                "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            if row["approve"]:
                code, out = call("POST", f"/v1/ontology/data/items/{item['id']}/approve")
                row["http"] = code
                if code != 200:
                    row["error"] = json.dumps(out)[:200]
            decisions.append(row)
    save(decisions=decisions)
    _declare_month_link()
    _tag_state()
    ok = [d for d in decisions if d["approve"] and d.get("http") == 200]
    print(
        "items",
        len(items),
        "approved",
        len(ok),
        "rejected",
        sum(1 for d in decisions if not d["approve"]),
        "errors",
        [d.get("error") for d in decisions if d.get("error")][:3],
    )
    for d in decisions:
        if not d["approve"]:
            print("  rejected", d["kind"], d["why"])
    sid = state()["space_id"]
    code, out = call("POST", f"/v1/spaces/{sid}/ontology/derive", json={})
    print("derive after review", code)
    save(derive_after=out)
    relations = {
        t["bronze_table"].split(".")[-1].replace("teguh_erp_", ""): t["bronze_table"]
        for t in state()["receipt"]["tables"]
    }
    for question, sql in people.EXAMPLES:
        code, out = call(
            "POST",
            "/v1/studio/verified-queries",
            json={"space_id": sid, "question": question, "sql": sql.format(**relations)},
        )
        print("verified example", code, json.dumps(out)[:200])


def _short(name: str) -> str:
    """``bronze.teguh_erp_ar_invoice`` and ``teguh_erp_ar_invoice`` are ``ar_invoice``."""
    tail = str(name).split(".")[-1].lower()
    for prefix in ("teguh_erp_", "retail_", "manufacturing_", "hr_", "saas_"):
        tail = tail.removeprefix(prefix)
    return tail


def _link_of(row: dict[str, Any]) -> tuple[str, str, str] | None:
    child = row.get("from") or row.get("child") or row.get("from_table") or row.get("from_object")
    parent = row.get("to") or row.get("parent") or row.get("to_table") or row.get("to_object")
    cols = row.get("from_columns") or row.get("from_column") or row.get("column")
    cols = cols if isinstance(cols, list) else [cols]
    if not child or not parent or not cols[0]:
        return None
    return _short(child), str(cols[0]).lower(), _short(parent)


def link_score(
    found: set[tuple[str, str, str]], truth: set[tuple[str, str, str]]
) -> dict[str, Any]:
    hit = found & truth
    wrong = found - truth
    return {
        "found": len(found),
        "correct": len(hit),
        "missed": sorted(".".join(x) for x in truth - found),
        "wrong": sorted(".".join(x) for x in wrong),
        "reversed": sum(1 for c, col, p in wrong if any(t[0] == p and t[2] == c for t in truth)),
        "precision": round(len(hit) / len(found), 2) if found else None,
        "recall": round(len(hit) / len(truth), 2) if truth else None,
    }


def step_score() -> None:
    """The stored ontology against what the generator knows."""
    from dms_core.pii import column_is_pii

    s = state()
    truth = {(c, col, p) for c, col, p, _pc, _d in client.TRUE_LINKS}
    derived = {
        k
        for row in (s.get("derive") or {}).get("ontologies", [{}])[0].get("links", [])
        if row.get("status") == "verified" and (k := _link_of(row))
    }
    drafted = {
        k for i in _items() if i["kind"] == "link" and (k := _link_of(i.get("payload") or {}))
    }
    approved_ids = {d["item_id"] for d in s.get("decisions", []) if d.get("http") == 200}
    approved = derived | {
        k
        for i in _items()
        if i["kind"] == "link"
        and i["id"] in approved_ids
        and (k := _link_of(i.get("payload") or {}))
    }
    objects = {
        _short(i["payload"].get("relation") or i["payload"].get("name") or "")
        for i in _items()
        if i["kind"] == "object"
    }
    keyed = {
        _short(o["name"])
        for o in (s.get("derive") or {}).get("ontologies", [{}])[0].get("objects", [])
    }
    measures = [i for i in _items() if i["kind"] in ("measure", "metric")]
    text = json.dumps([i.get("payload") for i in _items()], default=str).lower()
    spelled = sum(
        1 for forms in client.SPELLINGS.values() for f in forms[1:] if f'"{f.lower()}"' in text
    )
    truth_rows = client.Truth().d
    found_pii = set()
    for table, (cols, _pk, _fk) in client.SCHEMA.items():
        for n, (col, _t) in enumerate(cols):
            values = [str(r[n]) for r in truth_rows[table][:40] if r[n] is not None]
            if column_is_pii(col, values, table=f"bronze.teguh_erp_{table}"):
                found_pii.add((table, col))
    out = {
        "objects": {
            "truth": len(client.SCHEMA),
            "derived": len(keyed & set(client.SCHEMA)),
            "drafted": len(objects & set(client.SCHEMA)),
        },
        "links_derived_only": link_score(derived, truth),
        "links_drafted": link_score(derived | drafted, truth),
        "links_after_steward": link_score(approved, truth),
        "measures": [
            {k: v for k, v in (i.get("payload") or {}).items() if k != "attributes"}
            for i in measures
        ],
        "descriptions": sum(1 for i in _items() if (i.get("payload") or {}).get("description")),
        "items": len(_items()),
        "value_spellings_listed": f"{spelled}/{sum(len(v) - 1 for v in client.SPELLINGS.values())}",
        "pii_found": sorted(".".join(x) for x in found_pii & client.TRUE_PII),
        "pii_missed": sorted(".".join(x) for x in client.TRUE_PII - found_pii),
        "pii_extra": sorted(".".join(x) for x in found_pii - client.TRUE_PII),
    }
    save(score=out)
    print(json.dumps(out, indent=1)[:3500])


def _scenario_columns() -> dict[str, str]:
    return {
        "int": "BIGINT",
        "text": "VARCHAR(160)",
        "date": "DATE",
        "ts": "DATETIME",
        "dec": "DECIMAL(12,2)",
        "rate": "DECIMAL(12,6)",
    }


def step_others(*only: str) -> None:
    """The other four companies, no people: declared keys, then no keys at all."""
    import pymysql
    import scenarios

    kinds = _scenario_columns()
    scores = state().get("others", {})
    for company in only or ("retail", "manufacturing", "hr", "saas"):
        guard()
        ds = scenarios.build(company)
        truth = {(t.name, c.lower(), p) for t in ds.tables for c, p, _k in t.fks}
        con = pymysql.connect(
            host="127.0.0.1",
            port=5544,
            user="root",
            password=os.environ["MARIADB_ROOT_PASSWORD"],
            autocommit=True,
        )
        cur = con.cursor()
        result: dict[str, Any] = {"true_links": len(truth)}
        for mode in ("keys", "nokeys"):
            db = f"{company}_{mode}"
            cur.execute(f"DROP DATABASE IF EXISTS {db}")
            cur.execute(f"CREATE DATABASE {db} CHARACTER SET utf8mb4")
            cur.execute(f"USE {db}")
            cur.execute("SET FOREIGN_KEY_CHECKS=0")
            for t in ds.tables:
                parts = [f"`{n}` {kinds[k]}" for n, k in t.columns]
                parts.append(f"PRIMARY KEY ({', '.join(t.pk)})")
                if mode == "keys":
                    parts += [f"FOREIGN KEY ({c}) REFERENCES {p} ({k})" for c, p, k in t.fks]
                cur.execute(f"CREATE TABLE `{t.name}` ({', '.join(parts)})")
                marks = ", ".join(["%s"] * len(t.columns))
                cur.executemany(f"INSERT INTO `{t.name}` VALUES ({marks})", t.rows)
            cur.execute(f"GRANT SELECT ON {db}.* TO teguh_ro@'127.0.0.1'")
            code, space = call("POST", "/v1/spaces", json={"name": f"{company} {mode}"})
            sid = space["space"]["id"]
            code, receipt = call(
                "POST",
                "/v1/studio/sources/sql",
                json={
                    "kind": "mysql",
                    **ERP,
                    "database": db,
                    "space_id": sid,
                    "encrypt": False,
                    "password": os.environ["FDE_SOURCE_PASSWORD"],
                    "tables": [t.name for t in ds.tables],
                },
            )
            if code != 200:
                result[mode] = {"connect": code}
                continue
            onto = receipt.get("ontology") or {}
            names = [x["bronze_table"] for x in receipt["tables"]]
            call(
                "POST",
                f"/v1/studio/sources/{receipt.get('source_id')}/grants",
                json={"tables": names},
            )

            def strip(n: str, db: str = db) -> str:
                return _short(n).removeprefix(db + "_").removeprefix(mode + "_")

            def key(row: dict[str, Any]) -> tuple[str, str, str] | None:
                got = _link_of(row)
                return (strip(got[0]), got[1], strip(got[2])) if got else None

            declared = {
                k
                for row in onto.get("links", [])
                if row.get("status") == "verified" and (k := key(row))
            }
            result[mode] = {"links": link_score(declared, truth)}
            if mode == "nokeys":
                code, draft = call(
                    "POST", "/v1/ontology/data/propose", params={"space_id": sid}, timeout=900
                )
                items = draft.get("items") or []
                links = {
                    k for i in items if i["kind"] == "link" and (k := key(i.get("payload") or {}))
                }
                result[mode] = {
                    "propose": code,
                    "status": draft.get("status"),
                    "reason": draft.get("reason"),
                    "links": link_score(declared | links, truth),
                    "objects": sum(1 for i in items if i["kind"] == "object"),
                    "tables": len(ds.tables),
                    "measures": sum(1 for i in items if i["kind"] in ("measure", "metric")),
                    "dropped": len(draft.get("dropped") or []),
                }
        con.close()
        scores[company] = result
        save(others=scores)
        print(company, json.dumps(result, default=str)[:900])


def step_report() -> None:
    s = state()
    rows = s.get("demo", [])
    tally: dict[str, dict[str, int]] = {}
    for r in rows:
        tally.setdefault(r["who"], {}).setdefault(r["outcome"], 0)
        tally[r["who"]][r["outcome"]] += 1
    print("demo", json.dumps(tally))
    for who in people.BRIEFS:
        mine = [r for r in rows if r["who"] == who]
        if not mine:
            continue
        log = "\n".join(
            # The buyer sees the whole answer, as they would on screen.
            f"- {r['question']} -> {r['answer']!r} (checked: {r['outcome']})" for r in mine
        )
        said = model(
            f"You saw this demonstration:\n{log}\n\nA 'wrong' check means the figure was not "
            "true. Would you buy? Answer 'BUY' or 'NOT YET', then two short sentences on why.",
            people.brief(who),
        )
        print(who, "verdict:", said[:500])
        save(**{f"verdict_{who}": said})
    print("minutes", json.dumps(s.get("minutes")))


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

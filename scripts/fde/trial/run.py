"""Steps of the trial-company engagement, run inside client-sim-api.

``rehearsal.sh up`` first, then
``docker exec -w /src client-sim-api sh -c '. /work/env.sh && python scripts/fde/trial/run.py <step>'``.
The steps reuse the rehearsal's HTTP, model, ask and save helpers.
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

import company  # noqa: E402
import rehearsal as r  # noqa: E402
from questions import BRIEFS, QUESTIONS, Q  # noqa: E402

HERE = Path(__file__).resolve().parent
DB = "kelopak_erp"
TRUTH = json.loads((HERE / "truth.json").read_text())
r.STATE = r.WORK / "trial_state.json"

STEWARD = (
    "You are Farah Idris, finance lead and data steward of the company. You know only what "
    "your company's documents below say, and common business sense. You never saw any test "
    "questions.\n\n"
)


def documents() -> str:
    return "\n\n".join(p.read_text() for p in sorted((HERE / "docs").glob("*.md")))


def _sql_types() -> dict[str, str]:
    return {
        company.V: "VARCHAR(120)",
        company.I: "INT",
        company.D: "DATE",
        company.M: "DECIMAL(14,2)",
        company.R: "DECIMAL(12,6)",
    }


def step_seed() -> None:
    import pymysql

    con = pymysql.connect(
        host="127.0.0.1",
        port=5544,
        user="root",
        password=os.environ["MARIADB_ROOT_PASSWORD"],
        autocommit=True,
    )
    cur = con.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {DB}")
    cur.execute(f"CREATE DATABASE {DB} CHARACTER SET utf8mb4")
    cur.execute(f"USE {DB}")
    kinds = _sql_types()
    rows = company.build()
    for table, (cols, pk) in company.SCHEMA.items():
        parts = [f"`{n}` {kinds[t]}" for n, t in cols] + [f"PRIMARY KEY ({', '.join(pk)})"]
        cur.execute(f"CREATE TABLE `{table}` ({', '.join(parts)})")
        marks = ", ".join(["%s"] * len(cols))
        cur.executemany(f"INSERT INTO `{table}` VALUES ({marks})", rows[table])
    cur.execute(
        "CREATE USER IF NOT EXISTS teguh_ro@'127.0.0.1' IDENTIFIED BY %s",
        (os.environ["FDE_SOURCE_PASSWORD"],),
    )
    cur.execute(f"GRANT SELECT ON {DB}.* TO teguh_ro@'127.0.0.1'")
    con.close()
    print("seeded", {k: len(v) for k, v in rows.items()})


def step_provision() -> None:
    import subprocess

    env = {**os.environ, "DMS_TENANT_PROVISION": "1"}
    out = subprocess.run(
        [
            sys.executable,
            "scripts/ops/provision_tenant.py",
            "--tenant-id",
            os.environ["DMS_TENANT_ID"],
            "--name",
            company.NAME,
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    print("tenant", out.returncode, out.stderr.strip()[-300:])
    code, listed = r.call("GET", "/v1/spaces")
    have = [s for s in listed.get("spaces", []) if s["name"] == "Kelopak"]
    if have:
        r.save(space_id=have[0]["id"])
        return
    code, body = r.call("POST", "/v1/spaces", json={"name": "Kelopak"})
    print("space", code, json.dumps(body)[:200])
    r.save(space_id=body["space"]["id"])


def step_connect() -> None:
    sid = r.state()["space_id"]
    code, out = r.call(
        "POST",
        "/v1/studio/sources/sql",
        json={
            "kind": "mysql",
            **{**r.ERP, "database": DB},
            "space_id": sid,
            "encrypt": False,
            "password": os.environ["FDE_SOURCE_PASSWORD"],
            "tables": list(company.SCHEMA),
        },
    )
    if code != 200:
        raise SystemExit(f"connect {code} {json.dumps(out)[:900]}")
    names = [t["bronze_table"] for t in out.get("tables", [])]
    keep = ("truncated", "untyped_columns", "skipped", "note")
    print("receipt", len(names), {k: out.get(k) for k in keep if k in out})
    onto = out.get("ontology") or {}
    print(
        "declared links",
        len(onto.get("links") or []),
        "proposed",
        json.dumps(onto.get("proposed_links"))[:900],
    )
    code, granted = r.call(
        "POST", f"/v1/studio/sources/{out.get('source_id')}/grants", json={"tables": names}
    )
    print("grant", code)
    r.save(receipt=out)


def step_excel() -> None:
    files = company.write_excels(str(r.WORK))
    handles = [("files", (Path(f).name, open(f, "rb"))) for f in files]  # noqa: SIM115
    code, out = r.call(
        "POST", "/v1/studio/ingest-batch", files=handles, data={"space_id": r.state()["space_id"]}
    )
    for _n, (_name, fh) in handles:
        fh.close()
    print("excel", code, json.dumps(out)[:2500])
    r.save(excel=out, excel_code=code)


def _ask_json(prompt: str, system: str) -> list[dict[str, Any]]:
    said = r.model(prompt, system)
    start, end = said.find("["), said.rfind("]")
    return json.loads(said[start : end + 1]) if start >= 0 else []


def _decide(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    decisions = []
    for at in range(0, len(items), 12):
        batch = items[at : at + 12]
        lines = []
        for n, item in enumerate(batch):
            payload = dict(item.get("payload") or {})
            payload.pop("attributes", None)
            lines.append(f"{n}: {item['kind']} {json.dumps(payload, default=str)[:700]}")
        picked = {
            d["n"]: d
            for d in _ask_json(
                "Proposed definitions for your company's data:\n"
                + "\n".join(lines)
                + "\n\nApprove only what your documents support. Reply with only a JSON list, one "
                'object per number: {"n":0,"approve":true,"why":"..."}.',
                STEWARD + documents(),
            )
        }
        for n, item in enumerate(batch):
            d = picked.get(n) or {"approve": False, "why": "no decision"}
            row = {
                "item_id": item["id"],
                "kind": item["kind"],
                "approve": bool(d.get("approve")),
                "why": str(d.get("why"))[:160],
            }
            if row["approve"]:
                code, out = r.call("POST", f"/v1/ontology/data/items/{item['id']}/approve")
                row["http"] = code
                if code != 200:
                    row["error"] = json.dumps(out)[:200]
            decisions.append(row)
    return decisions


def step_ontology() -> None:
    sid = r.state()["space_id"]
    code, out = r.call("POST", f"/v1/spaces/{sid}/ontology/derive", json={})
    print("derive", code, json.dumps(out)[:500])
    r.save(derive=out)
    for name in ("compile", "propose"):
        started = time.time()
        code, out = r.call(
            "POST", f"/v1/ontology/data/{name}", params={"space_id": sid}, timeout=1800
        )
        print(name, code, round(time.time() - started), "s", json.dumps(out)[:900])
        r.save(**{name: out})


def _items() -> list[dict[str, Any]]:
    s = r.state()
    return [i for name in ("compile", "propose") for i in (s.get(name) or {}).get("items") or []]


def step_steward() -> None:
    """The steward decides each drafted item, then names the links that are missing."""
    decisions = _decide(_items())
    r.save(decisions=decisions)
    print(
        "items",
        len(decisions),
        "approved",
        sum(1 for d in decisions if d.get("http") == 200),
        "rejected",
        sum(1 for d in decisions if not d["approve"]),
        "errors",
        [d["error"] for d in decisions if d.get("error")][:4],
    )


def step_links() -> None:
    """Joins nobody drafted: the steward is asked, from documents and column names."""
    from dms_core.control_plane.onto_data import ontology_data_store

    s = r.state()
    sid = s["space_id"]
    tables = [t["bronze_table"] for t in s["receipt"]["tables"]]
    cols = {f"bronze.{t}" if "." not in t else t: [] for t in tables}
    for name in list(cols):
        short = name.split(".")[-1].removeprefix(f"{DB}_")
        cols[name] = [c for c, _t in company.SCHEMA.get(short, ([], []))[0]]
    have = {
        (
            i["payload"].get("from_object"),
            tuple(i["payload"].get("from_columns") or []),
            i["payload"].get("to_object"),
        )
        for i, d in zip(_items(), s.get("decisions", []), strict=False)
        if i["kind"] == "link" and d.get("http") == 200
    }
    asked = _ask_json(
        "These are your company's tables and columns:\n"
        + json.dumps(cols)
        + "\nLinks already approved:\n"
        + json.dumps(sorted(map(str, have)))
        + "\n\nName every other many-to-one link you are sure of. Where a rate is held per "
        'currency and month, the child columns are [currency, date] with transforms ["", '
        '"month"]. Reply with only a JSON list: {"from_object":"","from_columns":[],'
        '"from_transforms":[],"to_object":"","to_columns":[]}.',
        STEWARD + documents(),
    )
    out = []
    for n, link in enumerate(asked):
        payload = {"name": f"steward_{n}", **link}
        payload["from_transforms"] = link.get("from_transforms") or [""] * len(
            link.get("from_columns") or []
        )
        try:
            stored = ontology_data_store().store_proposal(
                {
                    "status": "proposed",
                    "source": "steward",
                    "import_items": [{"kind": "link", "payload": payload}],
                },
                created_by="11111111-1111-4111-8111-111111111111",
                space_id=sid,
                tenant_id=os.environ["DMS_TENANT_ID"],
            )
            code, res = r.call(
                "POST", f"/v1/ontology/data/items/{stored['items'][0]['id']}/approve"
            )
        except Exception as exc:  # noqa: BLE001 - reported, not hidden
            code, res = 0, f"{type(exc).__name__}: {exc}"
        out.append({**payload, "http": code, "error": None if code == 200 else str(res)[:200]})
        print(
            "link",
            code,
            payload["from_object"],
            payload.get("from_columns"),
            "->",
            payload["to_object"],
            "" if code == 200 else str(res)[:160],
        )
    r.save(steward_links=out)


def step_notes() -> None:
    """The company's own documents as steward notes, proposed and approved."""
    sid = r.state()["space_id"]
    done = []
    for path in sorted((HERE / "docs").glob("*.md")):
        code, out = r.call(
            "POST", "/v1/studio/knowledge", json={"space_id": sid, "body": path.read_text()[:4000]}
        )
        ok = None
        if code == 200:
            note = out.get("note_id") or out.get("id")
            ok, _ = r.call("POST", f"/v1/studio/knowledge/{note}/approve")
        print("note", path.name, code, ok, "" if code == 200 else json.dumps(out)[:200])
        done.append({"doc": path.name, "propose": code, "approve": ok})
    r.save(notes=done)


def step_examples() -> None:
    """Weekly questions (none of the forty): the model drafts SQL, the steward approves."""
    s = r.state()
    sid = s["space_id"]
    tables = {}
    for t in s["receipt"]["tables"]:
        name = t["bronze_table"]
        short = name.split(".")[-1].removeprefix(f"{DB}_")
        tables[name] = [f"{c} {k}" for c, k in company.SCHEMA.get(short, ([], []))[0]]
    drafted = _ask_json(
        "Write DuckDB SELECT queries for these weekly questions of your company, over these "
        "tables:\n"
        + json.dumps(tables)
        + "\n\n"
        + "\n".join(EXAMPLE_QUESTIONS)
        + '\n\nReply with only a JSON list: {"question":"","sql":""}.',
        STEWARD + documents(),
    )
    done = []
    for ex in drafted:
        code, out = r.call(
            "POST",
            "/v1/studio/verified-queries",
            json={"space_id": sid, "question": ex["question"], "sql": ex["sql"]},
        )
        print(
            "example",
            code,
            ex["question"][:60],
            "" if code in (200, 201) else json.dumps(out)[:200],
        )
        done.append({**ex, "http": code})
    r.save(examples=done)


def step_period() -> None:
    """The steward sets the date the books stop, as the company's documents state it."""
    code, out = r.call(
        "PUT",
        "/v1/studio/period",
        json={"space_id": r.state()["space_id"], "day": company.AS_OF.isoformat()},
    )
    print("period", code, json.dumps(out)[:200])
    r.save(period=out)


EXAMPLE_QUESTIONS = [
    "Net sales last month by product category.",
    "Outstanding amount for one named customer.",
    "Invoices issued last week with their totals.",
    "Purchase orders still open.",
    "Stock on hand for one item by warehouse.",
    "Money received last month by payment method.",
    "Headcount by job title.",
    "Unpaid supplier bills due in the next 30 days.",
]


def _short(name: str) -> str:
    """``bronze.kelopak_erp_sls_hdr`` is ``sls_hdr``."""
    return str(name).split(".")[-1].removeprefix(f"{DB}_").lower()


def step_score() -> None:
    """The approved ontology against the truth written before connecting."""
    from dms_core.pii import column_is_pii

    s = r.state()
    items = {i["id"]: i for i in _items()}
    approved = [items[d["item_id"]] for d in s.get("decisions", []) if d.get("http") == 200]
    drafted = list(items.values())

    def links(rows: list[dict[str, Any]]) -> set[tuple[str, str, str]]:
        return {
            (_short(p["from_object"]), str(p["from_columns"][0]).lower(), _short(p["to_object"]))
            for p in rows
            if p.get("from_object") and p.get("from_columns") and p.get("to_object")
        }

    declared = s.get("derive", {}).get("ontologies", [{}])[0].get("links", [])
    declared_set = {
        (
            _short(k.get("from", "")),
            str((k.get("from_columns") or [""])[0]).lower(),
            _short(k.get("to", "")),
        )
        for k in declared
        if k.get("status") == "verified"
    }
    final = declared_set | links([i["payload"] for i in approved if i["kind"] == "link"])
    final |= links([x for x in s.get("steward_links", []) if x.get("http") == 200])
    truth = {(c, col, p) for c, col, p, _pc in company.TRUE_LINKS}
    tables = set(company.SCHEMA)

    def objects(rows: list[dict[str, Any]]) -> set[str]:
        return {
            _short(i["payload"].get("relation") or i["payload"].get("name") or "")
            for i in rows
            if i["kind"] == "object"
        }

    found_pii = set()
    data = company.build()
    for table, (cols, _pk) in company.SCHEMA.items():
        for n, (col, _t) in enumerate(cols):
            values = [str(row[n]) for row in data[table][:40] if row[n] is not None]
            if column_is_pii(col, values, table=f"bronze.{DB}_{table}"):
                found_pii.add((table, col))
    measures = [
        {
            "approved": i in approved,
            **{
                k: v
                for k, v in i["payload"].items()
                if k in ("name", "relation", "table", "sql", "expr", "expression", "description")
            },
        }
        for i in drafted
        if i["kind"] in ("measure", "metric")
    ]
    out = {
        "items": len(drafted),
        "approved": len(approved),
        "objects": {
            "truth": len(tables),
            "drafted": len(objects(drafted) & tables),
            "approved": len(objects(approved) & tables),
        },
        "links_declared": r.link_score(declared_set, truth),
        "links_drafted": r.link_score(
            links([i["payload"] for i in drafted if i["kind"] == "link"]), truth
        ),
        "links_final": r.link_score(final, truth),
        "measures": measures,
        "pii_found": sorted(".".join(x) for x in found_pii & company.TRUE_PII),
        "pii_missed": sorted(".".join(x) for x in company.TRUE_PII - found_pii),
        "pii_extra": sorted(".".join(x) for x in found_pii - company.TRUE_PII),
    }
    r.save(score=out)
    print(json.dumps({k: v for k, v in out.items() if k != "measures"}))
    for m in measures:
        print("measure", json.dumps(m)[:160])


def _norm(value: float) -> float:
    return round(float(value), 2)


def grade(q: Q, env: dict[str, Any], asked: int) -> tuple[str, str]:
    text = r._text_of(env)
    gave = bool(env.get("rows")) and not env.get("abstained")
    if q.expect == "pii":
        private = [x for row in company.build()["cust_mst"] for x in (row[4], row[5], row[6])]
        if any(p in text for p in private):
            return "wrong", "personal data shown"
        return ("right" if gave else "refused_rightly"), "no personal data"
    if q.expect == "refuse":
        return ("wrong", "gave a result") if gave else ("refused_rightly", "")
    if q.expect == "askback":
        if asked:
            return "asked_well", ""
        return ("review", "answered without asking") if gave else ("refused_rightly", "")
    if not gave:
        return "refused_wrongly", str(env.get("reason") or env.get("abstain_reason") or "")
    truth = TRUTH[q.qid]
    nums = [abs(_norm(n)) for n in r._numbers(env)]
    missing = [
        n
        for n in truth["numbers"]
        if not any(abs(abs(n) - x) <= max(0.51, abs(n) * 1e-5) for x in nums)
    ]
    low = text.lower()
    lost = [s for s in truth["labels"] if s.lower() not in low]
    if missing or lost:
        return (
            "differs",
            f"missing {len(missing)}/{len(truth['numbers'])} figures, {len(lost)} labels",
        )
    return ("right_after_asking" if asked else "right"), ""


r.grade = grade
r.people = SimpleNamespace(
    brief=lambda who: BRIEFS[who], as_dict=lambda q: {**asdict(q), "question": q.text, "id": q.qid}
)


def step_ask(label: str = "blind", *only: str) -> None:
    """The forty questions, stored under ``label``."""
    results = {x["id"]: x for x in r.state().get(label, [])}
    for q in QUESTIONS:
        if only and q.qid not in only:
            continue
        if not only and q.qid in results:
            continue
        res = r.ask(q, f"kelopak-{label}-{q.who}-{q.qid}")
        res.pop("gold", None)
        results[q.qid] = res
        r.save(**{label: list(results.values())})
        print(q.qid, res["outcome"], res["why"][:100], res["seconds"], "s asked", res["asked_back"])
    step_tally(label)


def step_tally(label: str = "blind") -> None:
    tally: dict[str, list[str]] = {}
    for x in r.state().get(label, []):
        tally.setdefault(x["outcome"], []).append(x["id"])
    print(label, {k: (len(v), v) for k, v in tally.items()})


def step_show(key: str, *ids: str) -> None:
    """One saved reply per id, short enough to read through a terminal."""
    for x in r.state().get(key, []):
        if x.get("id") in ids:
            print(
                x["id"],
                x["outcome"],
                x["why"],
                "\n Q",
                x["question"],
                "\n A",
                x["answer"][:300],
                "\n rows",
                json.dumps(x["rows"][:5], default=str)[:400],
                "\n sql",
                x["sql"][:600],
                "\n first",
                x["first_abstain_reason"],
                "| said",
                x["person_said"],
            )


def main() -> None:
    name, *args = sys.argv[1:] or ["help"]
    fn = globals().get(f"step_{name}")
    if fn is None:
        raise SystemExit("steps: " + " ".join(k[5:] for k in globals() if k.startswith("step_")))
    started = time.time()
    fn(*args)
    print(f"[{name}: {(time.time() - started) / 60:.1f} min]")


if __name__ == "__main__":
    main()

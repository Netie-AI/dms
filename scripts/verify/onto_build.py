"""ONTO-BUILD: the full ontology a steward would leave, and its score.

Runs inside the lab API container, after ``onto_lab_live.py setup``. ``build``
drafts each company's Space (deterministic compile, then the AI propose route),
hands the drafts to a Sonnet steward who sees only the company handbook and the
table and column names, adds what the steward writes and approves what the
steward accepts, all through the product's own routes and store. ``score`` sets
the approved items and the derived facts against the generator's truth.

Environment: the lab's (``LAB_LANE``, ``LAB_OUT``, ``DMS_TENANT_ID``,
``DATABASE_URL``, ``DMS_ONTO_PG=1``). Nothing secret is printed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "onto_lab"))
sys.path.insert(0, str(ROOT / "scripts" / "verify"))

import blind  # noqa: E402,F401
import companies as lab  # noqa: E402
import httpx  # noqa: E402
import sqlglot  # noqa: E402
from documents import DEFINITIONS, HANDBOOK, SYNONYMS  # noqa: E402
from sqlglot import exp  # noqa: E402

OUT = Path(os.environ.get("LAB_OUT", "/work"))
ACTOR = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"

STEWARD = """You are the data steward of one company. Below are the company's handbook, its \
tables with their columns, and draft ontology items a tool proposed. Nothing is used until you \
accept it.

Accept a draft only if the handbook or the column names support it; reject a wrong or doubtful \
one (a link you cannot justify is rejected). Then add what the handbook states and the drafts \
lack: measures (an aggregate over columns of ONE table), other words people use for a table, \
and notes on a table that say how to read it (which rows to count, how values are spelled, \
what a column means). Write only what the handbook states. Do not define a term the handbook \
does not define. When each row carries its own unit or currency in a column, give the \
measure unit_column as table.column.

Reply with JSON only:
{"accept": [draft numbers], "measures": [{"name", "table", "expression", "unit", "description",
 "unit_column"}],
 "synonyms": [{"word", "table"}], "notes": [{"table", "note"}]}
Use the table names exactly as listed."""


def landed(table: str) -> str:
    return f"bronze.public_{table.lower()}"


def schema_text(company: Any) -> str:
    return "\n".join(
        f"{landed(t.name)}: " + ", ".join(f"{c} {k}" for c, k in t.columns) for t in company.tables
    )


def parse_json(text: str) -> dict[str, Any]:
    found = re.search(r"\{.*\}", text, re.DOTALL)
    got = json.loads(found.group(0)) if found else {}
    return got if isinstance(got, dict) else {}


def ask_steward(company: Any, drafts: list[dict[str, Any]]) -> dict[str, Any]:
    lane = os.environ.get("LAB_LANE", "http://127.0.0.1:8120/v1").rstrip("/")
    listed = "\n".join(
        f"{i}. {d['kind']}: "
        + json.dumps({k: v for k, v in d["payload"].items() if k not in ("evidence", "space_id")})
        for i, d in enumerate(drafts)
    )
    prompt = (
        f"<handbook>\n{HANDBOOK[company.company]}\n</handbook>\n\n"
        f"<tables>\n{schema_text(company)}\n</tables>\n\n<drafts>\n{listed}\n</drafts>"
    )
    for attempt in range(3):
        try:
            res = httpx.post(
                lane + "/chat/completions",
                timeout=900,
                json={
                    "model": "claude",
                    "messages": [
                        {"role": "system", "content": STEWARD},
                        {"role": "user", "content": prompt},
                    ],
                },
            )
            got = parse_json(res.json()["choices"][0]["message"]["content"])
            if "accept" in got:
                return got
        except Exception as exc:  # noqa: BLE001 - tried again
            print(company.company, "steward", attempt, type(exc).__name__)
    raise SystemExit(f"steward gave no reply for {company.company}")


def additions(company: Any, said: dict[str, Any]) -> list[dict[str, Any]]:
    """The steward's own items. One naming an unknown table or column is left out."""
    cols = {landed(t.name): {c.casefold() for c, _ in t.columns} for t in company.tables}
    words = {"sum", "count", "avg", "min", "max", "distinct", "case", "when", "then", "else"}
    words |= {"end", "and", "or", "not", "is", "null", "in", "lower", "upper", "coalesce", "trim"}
    words |= {"date_diff", "round", "nullif", "cast", "as", "filter", "where", "like"}
    out: list[dict[str, Any]] = []
    for row in said.get("measures") or []:
        table, expr = str(row.get("table")), str(row.get("expression"))
        bare = re.sub(r"'[^']*'", "", expr)
        used = {w.casefold() for w in re.findall(r"[A-Za-z_]\w*", bare)} - words
        if table in cols and row.get("name") and used <= cols[table]:
            keep = {k: str(row.get(k) or "") for k in ("name", "expression", "unit", "description")}
            unit_table, _, unit = str(row.get("unit_column") or "").rpartition(".")
            if unit.casefold() in cols.get(unit_table or table, set()):
                keep["unit_column"] = f"{unit_table or table}.{unit}"
            out.append({"kind": "measure", "payload": {**keep, "grain": table}})
    for row in said.get("synonyms") or []:
        if str(row.get("table")) in cols and str(row.get("word") or "").strip():
            out.append(
                {
                    "kind": "grain",
                    "payload": {"name": str(row["word"]).strip(), "object": row["table"]},
                }
            )
    for row in said.get("notes") or []:
        table, note = str(row.get("table")), str(row.get("note") or "").strip()
        if table in cols and note:
            payload = {"name": table, "relation": table, "key": [], "description": note}
            out.append({"kind": "object", "payload": payload})
    return out


def build(base: str, arm: str, name: str) -> None:
    from dms_core.control_plane.onto_data import ontology_data_store

    company = lab.build(name, "nokeys")
    space = json.loads((OUT / f"spaces-{arm}.json").read_text())[name]
    client = httpx.Client(base_url=base, timeout=900)
    drafts: list[dict[str, Any]] = []
    log: dict[str, Any] = {}
    for step in ("compile", "propose"):
        res = client.post(f"/v1/ontology/data/{step}", params={"space_id": space})
        body = res.json()
        items = body.get("items") or []
        log[step] = {
            "http": res.status_code,
            "status": body.get("status"),
            "items": len(items),
            "dropped": body.get("dropped"),
        }
        drafts.extend(items)
    said = ask_steward(company, drafts)
    accept = [drafts[i] for i in said.get("accept") or [] if 0 <= int(i) < len(drafts)]
    mine = additions(company, said)
    stored = ontology_data_store().store_proposal(
        {"status": "proposed", "source": "steward", "import_items": mine},
        created_by=ACTOR,
        space_id=space,
        tenant_id=os.environ["DMS_TENANT_ID"],
    )
    failed = 0
    for item in [*accept, *(stored.get("items") or [])]:
        got = client.post(f"/v1/ontology/data/items/{item['id']}/approve")
        failed += got.status_code != 200
    log.update(
        drafted=len(drafts), accepted=len(accept), added=len(mine), approve_failed=failed
    )
    (OUT / f"build-{name}.json").write_text(json.dumps({"log": log, "said": said}, default=str))
    print(name, json.dumps({k: v for k, v in log.items() if k not in ("compile", "propose")}))
    print(name, "compile", log["compile"]["status"], log["compile"]["items"],
          "propose", log["propose"]["status"], log["propose"]["items"])


# ------------------------------------------------------------------- score
def added_up(expr: str) -> set[str]:
    """The columns a SUM or AVG adds up. A column read only by a condition is not added."""
    try:
        tree = sqlglot.parse_one(expr, read="duckdb")
    except Exception:  # noqa: BLE001 - an unparsed measure fails when it is run
        return set()
    out: set[str] = set()
    for agg in tree.find_all(exp.Sum, exp.Avg):
        for col in agg.find_all(exp.Column):
            node: Any = col
            while node is not agg:
                if isinstance(node.parent, exp.If) and node.arg_key == "this":
                    break
                node = node.parent
            else:
                out.add(col.name.casefold())
    return out


def _pr(ok: int, found: int, truth_hit: int, truth: int) -> str:
    return f"{ok}/{found} {truth_hit}/{truth}"


def score(name: str, arm: str) -> dict[str, Any]:
    """Each part as ``correct/found  truth_covered/truth``. Approved items plus derived facts."""
    import duckdb
    import onto_lab
    from dms_core.control_plane.onto_data import approved_items

    company = lab.build(name)
    space = json.loads((OUT / f"spaces-{arm}.json").read_text())[name]
    items = approved_items(space)
    of = lambda kind: [i["payload"] for i in items if i["kind"] == kind]  # noqa: E731
    source = {landed(t.name): t.name for t in company.tables}
    bare = {t.name.casefold(): t.name for t in company.tables}

    def table_of(label: object) -> str:
        text = str(label or "")
        return source.get(text) or bare.get(text.split(".")[-1].removeprefix("public_"), text)

    derived = onto_lab.score(name, "nokeys", True)
    # objects: an approved object with a key, right when it is the table's key.
    keyed = {
        (table_of(p.get("relation")), tuple(sorted(p.get("key") or [])))
        for p in of("object")
        if p.get("key")
    }
    truth_keys = {(t, tuple(sorted(k))) for t, k in company.keys.items()}
    links = set()
    for p in of("link"):
        froms, tos = p.get("from_columns") or [], p.get("to_columns") or []
        if len(froms) == 1 and len(tos) == 1:
            links.add(
                (table_of(p.get("from_object")), froms[0], table_of(p.get("to_object")), tos[0])
            )
    truth_links = set(company.links)
    # measures: right when every column it adds up is a truth measure of its table.
    con = duckdb.connect()
    # empty tables: a measure only has to run
    empty = [replace(t, rows=[]) for t in company.tables]
    lab.load_duckdb(con, replace(company, tables=empty), "main")
    truth_cols = {(t, c.casefold()) for t, c, _ in company.measures}
    ok = runs = 0
    covered: set[tuple[str, str]] = set()
    wrong: list[str] = []
    for p in of("measure"):
        table = table_of(p.get("grain") or p.get("table"))
        expr = str(p.get("expression") or "")
        names = {c.casefold() for c, _ in company.table(table).columns} if table in bare.values() \
            else set()
        summed = {(table, c) for c in added_up(expr) if c in names}
        try:
            con.execute(f'SELECT {expr} FROM "{table}"').fetchall()
            runs += 1
        except Exception:  # noqa: BLE001 - a measure that cannot run is wrong
            wrong.append(f"{p.get('name')}: does not run")
            continue
        flags = {c for c in summed if c[1] in {"is_combo", "refundable", "is_own"}}
        if summed - truth_cols - flags:
            wrong.append(f"{p.get('name')}: {expr}")
        else:
            ok += 1
            covered |= summed
    text_of: dict[str, str] = {}
    for p in [*of("object"), *of("measure")]:
        table = table_of(p.get("relation") or p.get("grain") or p.get("table"))
        text_of[table] = text_of.get(table, "") + " " + json.dumps(p).casefold()
    defs = [
        (t, w) for t, w in DEFINITIONS[name]
        if all(word.casefold() in text_of.get(t, "") for word in w)
    ]
    said = {
        (str(p.get("name") or "").casefold().replace("_", " "), table_of(p.get("object")))
        for p in of("grain")
    }
    truth_syn = {(w, t) for w, t in SYNONYMS[name]}

    def plain(word: str, table: str) -> bool:
        forms = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", table).casefold().replace("_", " ")
        return word in (forms, forms.rstrip("s"), forms.replace(" ", ""))

    syn_ok = {(w, t) for w, t in said if (w, t) in truth_syn or plain(w, t)}
    pii = {(table_of(p.get("table") or p.get("relation")), p.get("column")) for p in of("pii")}
    return {
        "company": name,
        "objects": _pr(len(keyed & truth_keys), len(keyed), len(keyed & truth_keys),
                       len(truth_keys)),
        "links_approved": _pr(len(links & truth_links), len(links), len(links & truth_links),
                              len(truth_links)),
        "links_derived": derived["links"],
        "wrong_links": sorted(f"{a}.{b}->{c}.{d}" for a, b, c, d in links - truth_links)
        + derived["wrong_served"],
        "measures": _pr(ok, len(of("measure")), len(covered), len(truth_cols)),
        "wrong_measures": wrong,
        "definitions_recall": f"{len(defs)}/{len(DEFINITIONS[name])}",
        "synonyms": _pr(len(syn_ok), len(said), len(truth_syn & said), len(truth_syn)),
        "odd_synonyms": sorted(f"{w}={t}" for w, t in said - syn_ok),
        "pii_approved": _pr(len(pii & set(company.pii)), len(pii), len(pii & set(company.pii)),
                            len(company.pii)),
        "pii_derived": derived["pii"],
        "encodings_derived": derived["spellings"],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("step", choices=["build", "score"])
    ap.add_argument("--base", default="http://127.0.0.1:8330")
    ap.add_argument("--arm", default="after")
    ap.add_argument("--only", default="")
    ap.add_argument("--workers", type=int, default=2)
    args = ap.parse_args()
    names = [n for n in args.only.split(",") if n] or list(lab.COMPANIES)
    if args.step == "build":
        with ThreadPoolExecutor(args.workers) as pool:
            list(pool.map(lambda n: build(args.base, args.arm, n), names))
    else:
        out = [score(n, args.arm) for n in names]
        (OUT / "onto-score.json").write_text(json.dumps(out, indent=1, default=str))
        for row in out:
            print(json.dumps(row, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

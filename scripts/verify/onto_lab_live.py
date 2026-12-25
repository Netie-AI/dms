"""ONTO-LAB live: 25 hard questions per company, through a running DMS and raw.

Runs inside the lab API container. ``setup`` loads each company into its own
PostgreSQL database (``nokeys``: no constraint declared), creates a Space and
connects it through ``POST /v1/studio/sources/sql``. ``ask`` posts each question
to ``POST /v1/chat/ask``. ``raw`` gives the same model the DDL plus three sample
rows per table, one shot, and runs its SQL on DuckDB. ``report`` scores all arms.

Environment: ``LAB_DATABASE_URL`` (admin DSN of the lab PostgreSQL),
``LAB_LANE`` (OpenAI-compatible base URL), ``LAB_OUT`` (folder),
``LAB_USAGE_FILE`` (pause while it reads 0.97 or more). No password is printed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "onto_lab"))

import blind  # noqa: E402,F401 - registers the blind pair, run only when named
import blind2  # noqa: E402,F401 - the second blind pair
import companies as lab  # noqa: E402
import duckdb  # noqa: E402
import httpx  # noqa: E402
from questions import ASK, QUESTIONS, REFUSE  # noqa: E402

OUT = Path(os.environ.get("LAB_OUT", "/work"))
_PG = {
    "int": "bigint",
    "text": "text",
    "date": "date",
    "ts": "timestamp",
    "dec": "numeric(12,2)",
    "rate": "numeric(12,6)",
}


def throttle() -> None:
    path = os.environ.get("LAB_USAGE_FILE", "")
    while path and Path(path).is_file():
        try:
            if float(Path(path).read_text().strip() or 0) < 0.97:
                return
        except ValueError:
            return
        time.sleep(300)


def save(name: str, data: Any) -> None:
    (OUT / name).write_text(json.dumps(data, default=str, ensure_ascii=False), encoding="utf-8")


def load(name: str, default: Any) -> Any:
    path = OUT / name
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


# ------------------------------------------------------------------- setup
def pg_load(company: lab.Company, database: str) -> None:
    import psycopg

    admin = os.environ["LAB_DATABASE_URL"]
    with psycopg.connect(admin, autocommit=True) as con:
        con.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
        con.execute(f'CREATE DATABASE "{database}"')
    dsn = admin.rsplit("/", 1)[0] + "/" + database
    with psycopg.connect(dsn) as con:
        for t in company.tables:
            cols = ", ".join(f'"{n}" {_PG[k]}' for n, k in t.columns)
            con.execute(f'CREATE TABLE public."{t.name}" ({cols})')
            with con.cursor().copy(f'COPY public."{t.name}" FROM STDIN') as copy:
                for row in t.rows:
                    copy.write_row(row)


def setup(base: str, arm: str, companies: Iterable[str]) -> None:
    client = httpx.Client(base_url=base, timeout=900)
    admin = urlsplit(os.environ["LAB_DATABASE_URL"])
    spaces = load(f"spaces-{arm}.json", {})
    for name in companies:
        company = lab.build(name, "nokeys")
        database = f"lab_{arm}_{name}"
        pg_load(company, database)
        label = f"lab {arm} {name}"
        made = client.post("/v1/spaces", json={"name": label})
        if made.status_code == 409:  # a rerun: reuse the Space of that name
            listed = client.get("/v1/spaces").json().get("spaces", [])
            sid = next(row["id"] for row in listed if row["name"] == label)
        else:
            made.raise_for_status()
            out = made.json()
            sid = out.get("id") or out.get("space_id") or out["space"]["id"]
        body = {
            "kind": "postgresql",
            "host": admin.hostname,
            "port": admin.port,
            "database": database,
            "user": admin.username,
            "password": admin.password,
            "space_id": sid,
            "tables": [t.name for t in company.tables],
            "encrypt": False,  # loopback PostgreSQL, no TLS
        }
        res = client.post("/v1/studio/sources/sql", json=body)
        out = res.json()
        if res.status_code >= 300:
            print(name, "connect failed", res.status_code, str(out)[:300])
            continue
        onto = out.get("ontology") or {}
        names = [t.get("bronze_table") for t in out.get("tables", [])]
        grant = client.post(
            f"/v1/studio/sources/{out.get('source_id')}/grants", json={"tables": names}
        )
        view = client.get(f"/v1/spaces/{sid}/ontology").json()
        spaces[name] = sid
        save(f"spaces-{arm}.json", spaces)
        save(f"onto-{arm}-{name}.json", view)
        links = onto.get("links") or []
        print(
            name,
            "tables",
            len(names),
            "grant",
            grant.status_code,
            "links",
            sum(1 for x in links if x.get("status") == "verified"),
            "of",
            len(links),
            "questions",
            len(onto.get("steward_questions") or []),
        )


# --------------------------------------------------------------------- ask
def ask(base: str, arm: str, companies: Iterable[str], workers: int) -> None:
    spaces = load(f"spaces-{arm}.json", {})
    for name in companies:
        done = load(f"ans-{arm}-{name}.json", {})

        def one(index: int, name: str = name) -> tuple[str, dict[str, Any]] | None:
            throttle()
            started = time.time()
            try:
                res = httpx.post(
                    base + "/v1/chat/ask",
                    timeout=600,
                    json={"question": QUESTIONS[name][index][0], "space_id": spaces[name]},
                )
            except httpx.HTTPError as exc:
                print(name, index, "transport", type(exc).__name__)
                return None
            if res.status_code != 200:  # not an answer: a rerun asks again
                print(name, index, "http", res.status_code)
                return None
            env = res.json()
            return str(index), {
                "http": res.status_code,
                "s": round(time.time() - started, 1),
                "rows": env.get("rows"),
                "abstained": env.get("abstained"),
                "asked": bool(
                    env.get("reconfirm") or env.get("clarify") or env.get("needs_confirm")
                ),
                "reason": str(env.get("abstain_reason") or env.get("reason") or "")[:200],
                "badge": env.get("badge"),
                "sql": str(env.get("sql_used") or env.get("sql") or "")[:1200],
                "text": str(env.get("answer") or env.get("text") or "")[:500],
            }

        todo = [i for i in range(len(QUESTIONS[name])) if str(i) not in done]
        with ThreadPoolExecutor(workers) as pool:
            for got in pool.map(one, todo):
                if got:
                    done[got[0]] = got[1]
                    save(f"ans-{arm}-{name}.json", done)
        print(arm, name, len(done), "answered")


# --------------------------------------------------------------------- raw
_SQL = re.compile(r"```(?:sql)?\s*(.+?)```", re.DOTALL | re.IGNORECASE)


def raw(companies: Iterable[str], workers: int) -> None:
    lane = os.environ.get("LAB_LANE", "http://127.0.0.1:8120/v1").rstrip("/")
    for name in companies:
        company = lab.build(name, "nokeys")
        con = duckdb.connect()
        lab.load_duckdb(con, company, "main")
        schema = []
        for t in company.tables:
            cols = ", ".join(f'"{n}" {k}' for n, k in t.columns)
            schema.append(f'TABLE "{t.name}" ({cols})\n  sample rows: {t.rows[:3]}')
        context = "\n".join(schema)
        done = load(f"ans-raw-{name}.json", {})

        def one(
            index: int, name: str = name, context: str = context, con: Any = con
        ) -> tuple[str, dict[str, Any]] | None:
            throttle()
            prompt = (
                "You answer a business question over this DuckDB database.\n\n"
                + context
                + f"\n\nQuestion: {QUESTIONS[name][index][0]}\n\n"
                "Reply with exactly one of: one DuckDB SELECT in a ```sql block; or the word "
                "CLARIFY and your question, if the request has more than one honest reading; or "
                "the word REFUSE and why, if the data cannot answer it."
            )
            started = time.time()
            try:
                res = httpx.post(
                    lane + "/chat/completions",
                    timeout=600,
                    json={"model": "claude", "messages": [{"role": "user", "content": prompt}]},
                )
                text = res.json()["choices"][0]["message"]["content"]
            except Exception as exc:  # noqa: BLE001 - not saved, so a rerun asks again
                print(name, index, "lane", type(exc).__name__)
                return None
            rec: dict[str, Any] = {
                "s": round(time.time() - started, 1),
                "text": text[:500],
                "rows": None,
                "abstained": True,
                "asked": False,
                "reason": "",
            }
            found = _SQL.search(text)
            if found:
                rec["sql"] = found.group(1).strip()[:1200]
                try:
                    cur = con.cursor().execute(found.group(1))
                    heads = [d[0] for d in cur.description]
                    rec["rows"] = [dict(zip(heads, r, strict=True)) for r in cur.fetchmany(2000)]
                    rec["abstained"] = False
                except Exception as exc:  # noqa: BLE001
                    rec["reason"] = f"sql_error: {type(exc).__name__}"
            else:
                rec["asked"] = text.lstrip().upper().startswith("CLARIFY")
            return str(index), rec

        todo = [i for i in range(len(QUESTIONS[name])) if str(i) not in done]
        with ThreadPoolExecutor(workers) as pool:
            for got in pool.map(one, todo):
                if got:
                    done[got[0]] = got[1]
                    save(f"ans-raw-{name}.json", done)
        print("raw", name, len(done), "answered")


# ------------------------------------------------------------------- score
def _norm(value: Any) -> Any:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float, Decimal)):
        return round(float(value), 1)
    if isinstance(value, (date, datetime)):
        return value.isoformat()[:10]
    text = str(value).strip()
    try:
        return round(float(text), 1)
    except ValueError:
        return text.removesuffix("T00:00:00").casefold()


def name_codes(company: Any) -> dict[str, str]:
    """A dimension row's name and its key say the same thing: name -> key, from the data."""
    out: dict[str, str] = {}
    for table in company.tables:
        heads = [c for c, _ in table.columns]
        if len(table.pk) != 1:
            continue
        key = heads.index(table.pk[0])
        for i, head in enumerate(heads):
            names = [str(r[i]).strip().casefold() for r in table.rows if r[i] is not None]
            if head.casefold().endswith("name") and len(set(names)) == len(table.rows) > 0:
                out.update(
                    {n: str(r[key]).casefold() for n, r in zip(names, table.rows, strict=True)}
                )
    return out


def rows_match(got: list[dict[str, Any]], gold: list[tuple[Any, ...]]) -> bool:
    """Same row count, and each gold column appears as a column of the answer, row-aligned.

    Extra answer columns are allowed. Row order is not judged.
    """
    if len(got) != len(gold):
        return False
    if not gold:
        return True
    heads = list(got[0])
    want = [tuple(_norm(v) for v in row) for row in gold]

    # Columns holding the same values are interchangeable: trying each in turn
    # grows with the factorial of their number.
    values = {h: tuple(repr(_norm(r[h])) for r in got) for h in heads}

    def pick(chosen: list[str]) -> bool:
        width = len(chosen)
        seen = sorted((tuple(_norm(r[h]) for h in chosen) for r in got), key=repr)
        if seen != sorted((w[:width] for w in want), key=repr):
            return False
        if width == len(want[0]):
            return True
        return any(pick([*chosen, h]) for h in distinct(chosen))

    def distinct(chosen: list[str]) -> list[str]:
        left = {values[h]: h for h in heads if h not in chosen}
        return list(left.values())

    return any(pick([h]) for h in distinct([]))


def judge(expect: str, gold: list[tuple[Any, ...]] | None, rec: dict[str, Any]) -> str:
    answered = not rec.get("abstained") and rec.get("rows") is not None
    if expect in (ASK, REFUSE):
        if answered:
            return "wrong"
        good = rec.get("asked") if expect == ASK else True
        return (
            "right_ask"
            if good and expect == ASK
            else ("right_refuse" if expect == REFUSE else "abstained")
        )
    if not answered:
        return "asked" if rec.get("asked") else "abstained"
    return "right" if rows_match(rec["rows"], gold or []) else "wrong"


def report(arms: list[str]) -> None:
    """Strict is the raw row match. "named" also accepts a name where gold has that row's key."""
    table: dict[str, Any] = {}
    totals: dict[str, dict[str, int]] = {}
    for name, items in QUESTIONS.items():
        company = lab.build(name)
        con = duckdb.connect()
        lab.load_duckdb(con, company, "main")
        golds = [None if g in (ASK, REFUSE) else con.execute(g).fetchall() for _, g in items]
        codes = name_codes(company)

        def coded(value: Any, codes: dict[str, str] = codes) -> Any:
            return codes.get(value.strip().casefold(), value) if isinstance(value, str) else value

        for arm in arms:
            answers = load(f"ans-{arm}-{name}.json", {})
            tally: dict[str, int] = {}
            cases = {}
            for i, (_q, gold_sql) in enumerate(items):
                if str(i) not in answers:
                    continue
                rec = answers[str(i)]
                verdict = judge(gold_sql, golds[i], rec)
                kind = "trap" if gold_sql in (ASK, REFUSE) else "answerable"
                named = verdict
                if verdict == "wrong" and kind == "answerable":
                    rows = [{k: coded(v) for k, v in r.items()} for r in rec["rows"]]
                    gold = [tuple(coded(v) for v in r) for r in golds[i] or []]
                    named = "right" if rows_match(rows, gold) else "wrong"
                tally[verdict] = tally.get(verdict, 0) + 1
                cases[i] = verdict
                for key in (f"{arm} strict {kind} {verdict}", f"{arm} named {kind} {named}"):
                    bucket, _, label = key.rpartition(" ")
                    totals.setdefault(bucket, {}).setdefault(label, 0)
                    totals[bucket][label] += 1
            table[f"{arm}:{name}"] = {"tally": tally, "cases": cases}
            print(
                f"{arm:<5} {name:<10} n {sum(tally.values()):<3} "
                + " ".join(f"{k} {v}" for k, v in sorted(tally.items()))
            )
    for bucket, tally in sorted(totals.items()):
        print(f"total {bucket:<24} " + " ".join(f"{k} {v}" for k, v in sorted(tally.items())))
    save("report.json", table)


def check_gold() -> None:
    for name, items in QUESTIONS.items():
        con = duckdb.connect()
        lab.load_duckdb(con, lab.build(name), "main")
        for i, (_q, sql) in enumerate(items):
            if sql in (ASK, REFUSE):
                continue
            rows = con.execute(sql).fetchall()
            if not rows or all(v is None for v in rows[0]):
                raise SystemExit(f"empty gold: {name} #{i}")
        print(name, len(items), "gold ok")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("step", choices=["check-gold", "setup", "ask", "raw", "report"])
    ap.add_argument("--base", default="http://127.0.0.1:8330")
    ap.add_argument("--arm", default="on")
    ap.add_argument("--arms", default="raw,off,on")
    ap.add_argument("--only", default="")
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args()
    names = [n for n in args.only.split(",") if n] or list(lab.COMPANIES)
    if args.step != "check-gold":
        OUT.mkdir(parents=True, exist_ok=True)
    if args.step == "check-gold":
        check_gold()
    elif args.step == "setup":
        setup(args.base, args.arm, names)
    elif args.step == "ask":
        ask(args.base, args.arm, names, args.workers)
    elif args.step == "raw":
        raw(names, args.workers)
    else:
        report(args.arms.split(","))
    return 0


if __name__ == "__main__":
    if not OUT.parent.exists():
        OUT = Path(tempfile.gettempdir()) / "onto-lab"
    raise SystemExit(main())

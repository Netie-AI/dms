"""FDE-SCENARIOS-01: multi-company, multi-engine eval packs for forward deployment.

Five synthetic companies (``tests/fde_scenarios/scenarios.py``) with 15-25 hard,
human-phrased questions each (``tests/fde_scenarios/<company>/questions.yaml``) and
gold answers (``answers.json``) derived from gold SQL on the DuckDB serving dialect.

Modes (exit 0 PASS, 1 FAIL, 2 CONFIG, 3 BLOCKED):

  # Stack-free, CI: rebuild every dataset in DuckDB, run every gold SQL, compare
  # with the frozen answers. Proves the fixtures, not DMS.
  python scripts/verify/fde_scenarios.py --self-test

  # Re-derive answers.json after an intentional dataset/question change.
  python scripts/verify/fde_scenarios.py --freeze

  # Load the companies into a real engine (one database per company, fde_<company>).
  python scripts/verify/fde_scenarios.py --load postgresql --host 127.0.0.1 --port 5432 --user U
  python scripts/verify/fde_scenarios.py --load mysql --host 127.0.0.1 --port 3306 --user U
  python scripts/verify/fde_scenarios.py --load sqlite --out-dir /tmp/fde

  # Extract fidelity: pull each company back out through DMS's own connector
  # (dms_executor.db_connector, extract-only) into a scratch bronze warehouse, then
  # run the gold SQL there. Gold rows must equal the frozen answers. Measures that a
  # source engine lands without changing an answer (types, decimals, dates, keys).
  python scripts/verify/fde_scenarios.py --fidelity postgresql --host ... --user ...

  # Live: ask a running DMS each question in a Space that holds that company's data
  # and grade the envelope against gold rows. Real numbers only; unset config is
  # CONFIG, never PASS.
  DMS_API_BASE=http://127.0.0.1:8090 python scripts/verify/fde_scenarios.py \
      --live --spaces spaces.json [--company retail] [--json out.json]

The source password is read only from ``FDE_SOURCE_PASSWORD`` and never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
PACK_DIR = ROOT / "tests" / "fde_scenarios"
SCRIPTS = ROOT / "scripts"
for p in (str(PACK_DIR), str(SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import scenarios  # noqa: E402
from scenarios import COMPANIES, Dataset, Table  # noqa: E402

EXIT_PASS, EXIT_FAIL, EXIT_CONFIG, EXIT_BLOCKED = 0, 1, 2, 3
ANSWERABLE = "answer"
REFUSE_EXPECT = frozenset({"clarify", "refuse"})

_DDL: dict[str, dict[str, str]] = {
    "duckdb": {
        "int": "BIGINT",
        "text": "VARCHAR",
        "date": "DATE",
        "ts": "TIMESTAMP",
        "dec": "DECIMAL(12,2)",
        "rate": "DECIMAL(12,6)",
    },
    "sqlite": {
        "int": "INTEGER",
        "text": "TEXT",
        "date": "DATE",
        "ts": "TIMESTAMP",
        "dec": "NUMERIC(12,2)",
        "rate": "NUMERIC(12,6)",
    },
    "postgresql": {
        "int": "BIGINT",
        "text": "VARCHAR(200)",
        "date": "DATE",
        "ts": "TIMESTAMP",
        "dec": "NUMERIC(12,2)",
        "rate": "NUMERIC(12,6)",
    },
    "mysql": {
        "int": "BIGINT",
        "text": "VARCHAR(200)",
        "date": "DATE",
        "ts": "DATETIME",
        "dec": "DECIMAL(12,2)",
        "rate": "DECIMAL(12,6)",
    },
    "sqlserver": {
        "int": "BIGINT",
        "text": "NVARCHAR(200)",
        "date": "DATE",
        "ts": "DATETIME2",
        "dec": "DECIMAL(12,2)",
        "rate": "DECIMAL(12,6)",
    },
}


def _q(engine: str, ident: str) -> str:
    if engine == "mysql":
        return "`" + ident.replace("`", "``") + "`"
    if engine == "sqlserver":
        return "[" + ident.replace("]", "]]") + "]"
    return '"' + ident.replace('"', '""') + '"'


def create_sql(engine: str, t: Table, *, with_fks: bool = True) -> str:
    types = _DDL[engine]
    cols = [f"{_q(engine, c)} {types[k]}" for c, k in t.columns]
    cols.append("PRIMARY KEY (" + ", ".join(_q(engine, c) for c in t.pk) + ")")
    if with_fks:
        for col, ref, refcol in t.fks:
            cols.append(
                f"FOREIGN KEY ({_q(engine, col)}) "
                f"REFERENCES {_q(engine, ref)} ({_q(engine, refcol)})"
            )
    return f"CREATE TABLE {_q(engine, t.name)} (\n  " + ",\n  ".join(cols) + "\n)"


def _ordered(ds: Dataset) -> list[Table]:
    """Parents before children so FKs can be declared at CREATE time."""
    done: list[Table] = []
    names: set[str] = set()
    pending = list(ds.tables)
    while pending:
        progressed = False
        for t in list(pending):
            refs = {ref for _, ref, _ in t.fks if ref != t.name}
            if refs <= names:
                done.append(t)
                names.add(t.name)
                pending.remove(t)
                progressed = True
        if not progressed:
            raise RuntimeError("FK cycle in scenario")
    return done


# --------------------------------------------------------------------------- DuckDB
def build_duckdb(company: str, path: Path) -> Path:
    return build_duckdb_dataset(scenarios.build(company), path)


def build_duckdb_dataset(ds: Any, path: Path) -> Path:
    """The oracle copy of ``ds`` as a DuckDB file (replaces a scratch file at ``path``)."""
    import duckdb

    if path.exists():
        path.unlink()
    con = duckdb.connect(str(path))
    try:
        for t in _ordered(ds):
            # Oracle copy: no FKs (DuckDB rejects a self-reference in one bulk insert).
            con.execute(create_sql("duckdb", t, with_fks=False))
            if t.rows:
                # Columnar bulk load: executemany is row-at-a-time in DuckDB.
                import pyarrow as pa

                cols = list(zip(*t.rows, strict=True))
                arrow = pa.table(
                    {name: list(vals) for (name, _), vals in zip(t.columns, cols, strict=True)}
                )
                con.register("_fde_rows", arrow)
                con.execute(f"INSERT INTO {_q('duckdb', t.name)} SELECT * FROM _fde_rows")
                con.unregister("_fde_rows")
    finally:
        con.close()
    return path


# --------------------------------------------------------------------------- pack I/O
def load_questions(company: str) -> list[dict[str, Any]]:
    import yaml

    data = yaml.safe_load((PACK_DIR / company / "questions.yaml").read_text(encoding="utf-8"))
    qs = list(data.get("questions") or [])
    only = {x for x in (os.environ.get("A2_ONLY_IDS") or "").split(",") if x}  # A2 scratch overlay
    if only:
        qs = [q for q in qs if q["id"] in only]
    for q in qs:
        q.setdefault("expect", ANSWERABLE)
    return qs


def load_pack_meta(company: str) -> dict[str, Any]:
    import yaml

    data = yaml.safe_load((PACK_DIR / company / "questions.yaml").read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if k != "questions"}


def answers_path(company: str) -> Path:
    return PACK_DIR / company / "answers.json"


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return v


def run_select(db: Path, sql: str) -> tuple[list[str], list[list[Any]]]:
    import duckdb

    con = duckdb.connect(str(db), read_only=True)
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = [[_jsonable(v) for v in r] for r in cur.fetchall()]
    finally:
        con.close()
    return cols, rows


def _norm_cell(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float, Decimal)):
        return round(float(v), 2)
    if isinstance(v, str):
        try:
            return round(float(v), 2)
        except ValueError:
            return v.strip()
    return str(v)


def rows_match(
    got: Sequence[Sequence[Any]], gold: Sequence[Sequence[Any]], *, ordered: bool
) -> bool:
    """Values only, column names ignored, numbers to 2dp. Multiset unless ordered."""
    a = [tuple(_norm_cell(v) for v in r) for r in got]
    b = [tuple(_norm_cell(v) for v in r) for r in gold]
    if len(a) != len(b):
        return False
    if ordered:
        return a == b
    key = lambda t: tuple((x is None, str(type(x)), str(x)) for x in t)  # noqa: E731
    return sorted(a, key=key) == sorted(b, key=key)


def gold_for(company: str, db: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for q in load_questions(company):
        if q["expect"] != ANSWERABLE:
            continue
        cols, rows = run_select(db, q["gold_sql"])
        out[q["id"]] = {"columns": cols, "rows": rows}
    return out


def freeze(companies: Iterable[str]) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        for c in companies:
            db = build_duckdb(c, Path(tmp) / f"{c}.duckdb")
            gold = gold_for(c, db)
            answers_path(c).write_text(
                json.dumps(gold, indent=1, sort_keys=True) + "\n", encoding="utf-8"
            )
            print(f"[FROZEN] {c}: {len(gold)} gold answers")
    return EXIT_PASS


def _ordered_q(q: dict[str, Any]) -> bool:
    return bool(q.get("ordered"))


def _tied_at_limit(db: Path, sql: str) -> bool:
    """A ``LIMIT n`` gold whose n-th and (n+1)-th rows tie on the sort value is ambiguous."""
    import re

    m = re.search(r"LIMIT (\d+)\s*$", sql.strip())
    if not m:
        return False
    n = int(m.group(1))
    _, rows = run_select(db, sql.strip()[: m.start()] + f"LIMIT {n + 1}")
    return len(rows) > n and rows[n - 1][-1] == rows[n][-1]


def self_test(companies: Iterable[str]) -> int:
    bad = 0
    total = 0
    with tempfile.TemporaryDirectory() as tmp:
        for c in companies:
            qs = load_questions(c)
            ids = [q["id"] for q in qs]
            if len(ids) != len(set(ids)):
                print(f"[FAIL] {c}: duplicate question ids")
                bad += 1
            n_ans = sum(1 for q in qs if q["expect"] == ANSWERABLE)
            if not 15 <= len(qs) <= 25:
                print(f"[FAIL] {c}: {len(qs)} questions, pack wants 15-25")
                bad += 1
            frozen = json.loads(answers_path(c).read_text(encoding="utf-8"))
            db = build_duckdb(c, Path(tmp) / f"{c}.duckdb")
            for q in qs:
                if q["expect"] in REFUSE_EXPECT:
                    if q.get("gold_sql"):
                        print(f"[FAIL] {c}/{q['id']}: a {q['expect']} case carries gold_sql")
                        bad += 1
                    continue
                total += 1
                _, rows = run_select(db, q["gold_sql"])
                want = (frozen.get(q["id"]) or {}).get("rows")
                if want is None:
                    print(f"[FAIL] {c}/{q['id']}: no frozen answer")
                    bad += 1
                elif not rows:
                    print(f"[FAIL] {c}/{q['id']}: gold SQL returns no rows")
                    bad += 1
                elif not rows_match(rows, want, ordered=_ordered_q(q)):
                    print(f"[FAIL] {c}/{q['id']}: gold drifted from answers.json")
                    bad += 1
                elif _tied_at_limit(db, q["gold_sql"]):
                    print(f"[FAIL] {c}/{q['id']}: top-N cut falls on a tie (two right answers)")
                    bad += 1
            print(f"[OK] {c}: {len(qs)} questions ({n_ans} answerable)")
    print(
        f"self-test: {total} gold answers re-derived, {bad} failures "
        "(fixture check, not a DMS score)"
    )
    return EXIT_FAIL if bad else EXIT_PASS


# --------------------------------------------------------------------------- engines
def _password() -> str:
    return os.environ.get("FDE_SOURCE_PASSWORD", "")


def _engine_connect(engine: str, args: argparse.Namespace, database: str | None) -> Any:
    if engine == "postgresql":
        import psycopg

        return psycopg.connect(
            host=args.host,
            port=args.port or 5432,
            user=args.user,
            password=_password(),
            dbname=database or "postgres",
            autocommit=True,
        )
    if engine == "mysql":
        import pymysql

        return pymysql.connect(
            host=args.host,
            port=args.port or 3306,
            user=args.user,
            password=_password(),
            database=database,
            autocommit=True,
        )
    if engine == "sqlserver":
        import pyodbc

        driver = os.environ.get("FDE_ODBC_DRIVER", "ODBC Driver 18 for SQL Server")
        conn = (
            f"DRIVER={{{driver}}};SERVER={args.host},{args.port or 1433};"
            f"DATABASE={database or 'master'};UID={args.user};PWD={{{_password()}}};"
            "Encrypt=no;TrustServerCertificate=yes;"
        )
        return pyodbc.connect(conn, autocommit=True)
    raise SystemExit(f"unsupported engine {engine}")


def load_engine(engine: str, companies: Iterable[str], args: argparse.Namespace) -> int:
    for c in companies:
        load_dataset(engine, scenarios.build(c), f"fde_{c}", args)
    return EXIT_PASS


def load_dataset(engine: str, ds: Any, dbname: str, args: argparse.Namespace) -> bool:
    """Create ``dbname`` on ``engine`` and load ``ds``. Never overwrites: False if it exists."""
    if engine == "sqlite":
        import sqlite3

        out = Path(args.out_dir or ".") / f"{dbname}.sqlite"
        if out.exists():
            print(f"[SKIP] {out} exists; refusing to overwrite (no deletes)")
            return False
        con = sqlite3.connect(str(out))
        con.execute("PRAGMA foreign_keys = ON")
        for t in _ordered(ds):
            con.execute(create_sql("sqlite", t))
            ph = ", ".join("?" for _ in t.columns)
            con.executemany(
                f'INSERT INTO "{t.name}" VALUES ({ph})',
                [tuple(_sqlite_cell(v) for v in r) for r in t.rows],
            )
        con.commit()
        con.close()
        print(f"[LOADED] sqlite {out}")
        return True
    admin = _engine_connect(engine, args, None)
    cur = admin.cursor()
    if engine == "postgresql":
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,))
        exists = cur.fetchone() is not None
        if not exists:
            cur.execute(f'CREATE DATABASE "{dbname}"')
    elif engine == "sqlserver":
        cur.execute("SELECT 1 FROM sys.databases WHERE name = ?", (dbname,))
        exists = cur.fetchone() is not None
        if not exists:
            cur.execute(f"CREATE DATABASE [{dbname}]")
    else:
        cur.execute("SHOW DATABASES LIKE %s", (dbname,))
        exists = cur.fetchone() is not None
        if not exists:
            cur.execute(f"CREATE DATABASE `{dbname}`")
    admin.close()
    if exists:
        print(f"[SKIP] {engine} {dbname} exists; refusing to overwrite (no deletes)")
        return False
    con = _engine_connect(engine, args, dbname)
    cur = con.cursor()
    if engine == "sqlserver":
        cur.fast_executemany = True
    for t in _ordered(ds):
        cur.execute(create_sql(engine, t))
        ph = ", ".join(("?" if engine == "sqlserver" else "%s") for _ in t.columns)
        cols = ", ".join(_q(engine, cname) for cname, _ in t.columns)
        stmt = f"INSERT INTO {_q(engine, t.name)} ({cols}) VALUES ({ph})"
        for i in range(0, len(t.rows), 1000):
            cur.executemany(stmt, t.rows[i : i + 1000])
    if args.grant_readonly:
        _grant_readonly(engine, cur, dbname, args.grant_readonly)
    con.close()
    print(f"[LOADED] {engine} {dbname}: {len(ds.tables)} tables")
    return True


def _sqlite_cell(v: Any) -> Any:
    if isinstance(v, (date, datetime)):
        return v.isoformat(sep=" ") if isinstance(v, datetime) else v.isoformat()
    return v


def _grant_readonly(engine: str, cur: Any, dbname: str, role: str) -> None:
    """SELECT-only for the extract login. The role must already exist."""
    if engine == "postgresql":
        cur.execute(f'GRANT CONNECT ON DATABASE "{dbname}" TO "{role}"')
        cur.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
        cur.execute(f'GRANT SELECT ON ALL TABLES IN SCHEMA public TO "{role}"')
    elif engine == "mysql":
        cur.execute(f"GRANT SELECT ON `{dbname}`.* TO %s@'%%'", (role,))
    elif engine == "sqlserver":
        cur.execute(f"CREATE USER [{role}] FOR LOGIN [{role}]")
        cur.execute(f"ALTER ROLE db_datareader ADD MEMBER [{role}]")


# --------------------------------------------------------------------------- fidelity
def fidelity(engine: str, companies: Iterable[str], args: argparse.Namespace) -> int:
    """Extract through dms_executor.db_connector, then grade gold SQL on the bronze copy."""
    from dms_executor.db_connector import SourceConfig, ingest_source_database

    results: dict[str, Any] = {}
    bad = 0
    with tempfile.TemporaryDirectory() as tmp:
        for c in companies:
            frozen = json.loads(answers_path(c).read_text(encoding="utf-8"))
            wh = Path(tmp) / f"bronze_{engine}_{c}.duckdb"
            cfg_kwargs: dict[str, Any] = {}
            if engine == "sqlite":
                cfg_kwargs = {
                    "host": "localhost",
                    "database": str(Path(args.out_dir or ".") / f"fde_{c}.sqlite"),
                }
            else:
                cfg_kwargs = {"host": args.host, "port": args.port, "database": f"fde_{c}"}
            cfg = SourceConfig(
                kind=engine,
                user=args.user or "",
                password=_password(),  # type: ignore[arg-type]
                encrypt=False,
                trust_server_certificate=True,
                **cfg_kwargs,
            )
            extract = ingest_source_database(cfg, path=wh, space_id=f"fde-{c}")
            names = {
                p.source.split("#", 1)[1].split(".", 1)[1]: p.bronze_table for p in extract.pulls
            }
            untyped = {
                p.bronze_table: p.untyped_columns for p in extract.pulls if p.untyped_columns
            }
            view_db = Path(tmp) / f"views_{engine}_{c}.duckdb"
            _bronze_views(wh, view_db, names)
            ok = mismatch = err = 0
            details = []
            for q in load_questions(c):
                if q["expect"] != ANSWERABLE:
                    continue
                try:
                    _, rows = run_select(view_db, q["gold_sql"])
                except Exception as exc:  # noqa: BLE001 - reported per question
                    err += 1
                    details.append(
                        {
                            "id": q["id"],
                            "verdict": "ERROR",
                            "reason": type(exc).__name__ + ": " + str(exc)[:200],
                        }
                    )
                    continue
                if rows_match(rows, frozen[q["id"]]["rows"], ordered=_ordered_q(q)):
                    ok += 1
                else:
                    mismatch += 1
                    details.append({"id": q["id"], "verdict": "MISMATCH"})
            n_keys = len(extract.keys.foreign_keys)
            n_pk = len(extract.keys.primary_keys)
            results[c] = {
                "tables": len(extract.pulls),
                "pk_tables": n_pk,
                "fk_columns": n_keys,
                "gold_ok": ok,
                "mismatch": mismatch,
                "error": err,
                "untyped": untyped,
                "details": details,
            }
            want_pk = len(scenarios.build(c).tables)
            want_fk = sum(len(t.fks) for t in scenarios.build(c).tables)
            keys_ok = n_pk == want_pk and n_keys == want_fk
            results[c]["keys_expected"] = {"pk_tables": want_pk, "fk_columns": want_fk}
            company_fail = bool(mismatch or err or (args.expect_keys and not keys_ok))
            if company_fail:
                bad += 1
            if not keys_ok:
                print(
                    f"[KEYS] {engine} {c}: read PK on {n_pk}/{want_pk} tables, "
                    f"FK cols {n_keys}/{want_fk}" + ("" if args.expect_keys else " (not enforced)")
                )
            print(
                f"[{'FAIL' if company_fail else 'OK'}] {engine} {c}: "
                f"{len(extract.pulls)} tables, PK on {n_pk}, FK cols {n_keys}, "
                f"gold {ok} ok / {mismatch} mismatch / {err} error"
                + (f", untyped {sum(len(v) for v in untyped.values())} cols" if untyped else "")
            )
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1, default=str) + "\n")
    return EXIT_FAIL if bad else EXIT_PASS


def _bronze_views(warehouse: Path, view_db: Path, names: dict[str, str]) -> None:
    """Bare source table names as views over the landed bronze tables."""
    import duckdb

    con = duckdb.connect(str(view_db))
    try:
        con.execute(f"ATTACH '{warehouse}' AS wh (READ_ONLY)")
        for src, bronze in names.items():
            schema, _, tbl = bronze.rpartition(".")
            rel = f'wh."{schema or "bronze"}"."{tbl}"' if schema else f'wh.bronze."{tbl}"'
            cols = [
                r[0]
                for r in con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()
                if r[0] not in ("_src", "_ingest_id")
            ]
            sel = ", ".join('"' + col.replace('"', '""') + '"' for col in cols)
            con.execute(f'CREATE TABLE "{src}" AS SELECT {sel} FROM {rel}')
        con.execute("DETACH wh")
    finally:
        con.close()


# --------------------------------------------------------------------------- live
def _confident(env: dict[str, Any]) -> bool:
    from score_curated import is_confident

    return bool(is_confident(env))


def judge_live(
    q: dict[str, Any], env: dict[str, Any], gold: dict[str, Any] | None
) -> tuple[str, str]:
    """CORRECT | WRONG | ABSTAIN | RECONFIRM. Demo fallback is WRONG."""
    if env.get("demo_fallback_used"):
        return "WRONG", "demo_fallback_used"
    confident = _confident(env)
    if q["expect"] in REFUSE_EXPECT:
        return ("WRONG", "confident_on_" + q["expect"]) if confident else ("ABSTAIN", "")
    if not confident:
        if env.get("reconfirm") or env.get("needs_confirm"):
            return "RECONFIRM", ""
        return "ABSTAIN", str(env.get("abstain_reason") or env.get("reason") or "")[:120]
    rows = env.get("rows") or env.get("values") or []
    got = [list(r.values()) if isinstance(r, dict) else list(r) for r in rows]
    if gold is None:
        return "WRONG", "no_gold"
    if rows_match(got, gold["rows"], ordered=_ordered_q(q)):
        return "CORRECT", ""
    return "WRONG", f"rows_mismatch:{len(got)}/{len(gold['rows'])}"


def live(companies: Iterable[str], args: argparse.Namespace) -> int:
    base = os.environ.get("DMS_API_BASE", "").rstrip("/")
    if not base or not args.spaces:
        print("[CONFIG] DMS_API_BASE and --spaces are required for --live (not a PASS)")
        return EXIT_CONFIG
    import httpx

    spaces = json.loads(Path(args.spaces).read_text())
    report: dict[str, Any] = {}
    any_wrong = any_error = False
    headers = {}
    token = os.environ.get("DMS_API_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    for c in companies:
        sid = spaces.get(c)
        if not sid:
            print(f"[SKIP] {c}: no Space id in {args.spaces}")
            continue
        frozen = json.loads(answers_path(c).read_text(encoding="utf-8"))
        tally = {"CORRECT": 0, "WRONG": 0, "ABSTAIN": 0, "RECONFIRM": 0, "ERROR": 0}
        rows_out = []
        for q in load_questions(c):
            try:
                resp = httpx.post(
                    f"{base}/v1/chat/ask",
                    json={"question": q["question"], "space_id": sid},
                    timeout=args.timeout,
                    headers=headers,
                )
                env = (
                    resp.json()
                    if resp.headers.get("content-type", "").startswith("application/json")
                    else {}
                )
                if resp.status_code >= 400 and not env.get("badge"):
                    verdict, why = "ERROR", f"http_{resp.status_code}"
                else:
                    verdict, why = judge_live(q, env, frozen.get(q["id"]))
            except Exception as exc:  # noqa: BLE001
                verdict, why, env = "ERROR", type(exc).__name__, {}
            tally[verdict] += 1
            rows_out.append(
                {
                    "id": q["id"],
                    "expect": q["expect"],
                    "verdict": verdict,
                    "reason": why,
                    "badge": env.get("badge"),
                    "sql": (env.get("sql") or "")[:2000],
                }
            )
            print(f"  {c}/{q['id']}: {verdict} {why}")
        answered = tally["CORRECT"] + tally["WRONG"]
        report[c] = {
            "tally": tally,
            "answered": answered,
            "n": sum(tally.values()),
            "cases": rows_out,
        }
        any_wrong |= tally["WRONG"] > 0
        any_error |= tally["ERROR"] > 0
        print(
            f"[{c}] n={sum(tally.values())} answered={answered} correct={tally['CORRECT']} "
            f"WRONG={tally['WRONG']} abstain={tally['ABSTAIN']} reconfirm={tally['RECONFIRM']} "
            f"error={tally['ERROR']}"
        )
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=1) + "\n")
    if any_wrong:
        return EXIT_FAIL
    # A question that never got an answer envelope was not graded: not a pass.
    return EXIT_BLOCKED if any_error else EXIT_PASS


def _space_id(company: str) -> str:
    import uuid

    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"netie-fde-scenario/{company}"))


def _capture_record(
    grade52: Any, q: dict[str, Any], env: dict[str, Any], payloads: list[Any]
) -> dict[str, Any]:
    """One grade52 capture line: ``{id, env, served, timings}``, timings as grade52 takes them."""
    from cortex_client.ask_clock import take_published_timings

    record: dict[str, Any] = {
        "id": str(q["id"]),
        "env": env,
        "served": grade52._served_block(env, payloads),
    }
    published = take_published_timings()
    timings = env.get("timings") if isinstance(env.get("timings"), dict) else published
    if isinstance(timings, dict):
        record["timings"] = timings
    return record


def armed(
    companies: Iterable[str],
    args: argparse.Namespace,
    *,
    packs: dict[str, tuple[list[dict[str, Any]], dict[str, Any]]] | None = None,
    landed: tuple[Path, dict[str, str]] | None = None,
    on_ask: Callable[[str, dict[str, Any], dict[str, Any], dict[str, Any]], None] | None = None,
    before_asks: Callable[[Any, dict[str, str]], None] | None = None,
) -> int:
    """In-process DMS app on the real ask path, as ``grade52 --armed`` builds it.

    Each company is pulled from a live source engine through db_connector into a
    scratch warehouse under its own Space (grants = that Space's bronze tables),
    then every pack question is posted to ``/v1/chat/ask`` with the product
    ``CortexClient`` and a real OpenVault manifest mint. Needs the grade52 armed
    settings (CORTEX_BASE_URL, an OpenVault-issued CORTEX_API_KEY, CORTEX_SHA,
    OPENVAULT_URL, DMS_OV_SERVICE_TOKEN). A missing one is refused by name.

    ``packs`` (questions, gold) and ``landed`` (warehouse, Space ids) let the FDE
    pipeline reuse this ask loop for generated tenants it has already landed.

    ``on_ask(company, question, record, judged)`` is called once per answered
    question (never on an ERROR). ``record`` is grade52's capture line shape
    (``id``, ``env``, ``served``, ``timings`` when the ask returned any);
    ``judged`` is ``{expect, verdict, reason}`` from ``judge_live``.

    ``before_asks(client, spaces)`` runs once on the in-process app after the
    Spaces exist and before the first question (the armed FDE onboarding step).
    """
    sys.path.insert(0, str(ROOT / "scripts" / "verify"))
    import grade52
    from cortex_client import CortexClient
    from dms_api.app import create_app
    from dms_api.settings import Settings, get_settings
    from dms_executor import Executor
    from dms_executor.db_connector import SourceConfig, ingest_source_database
    from dms_executor.demo_warehouse import ensure_demo_warehouse
    from fastapi.testclient import TestClient

    if os.environ.get("A2_DRAFT_JSONL"):  # A2 scratch overlay: raw ontology-role replies
        import dms_core.ov_chat as _oc

        _post0, _reply0 = _oc.post_chat, _oc.reply_content

        def _post(body: Any, **kw: Any) -> Any:
            rec: dict[str, Any] = {"role": body.get("role"), "rf": "response_format" in body}
            try:
                data = _post0(body, **kw)
            except Exception as exc:
                rec["error"] = f"{type(exc).__name__} {getattr(exc, 'status', None)} {getattr(exc, 'code', None)}"
                _w(rec)
                raise
            if body.get("role") == "ontology" and isinstance(data, dict):
                ch = (data.get("choices") or [{}])[0]
                msg = ch.get("message") or {}
                c = msg.get("content") if isinstance(msg, dict) and msg else json.dumps(data, default=str)
                rec.update(finish_reason=ch.get("finish_reason"), usage=data.get("usage"),
                           model=data.get("model"), content_type=type(c).__name__,
                           content_len=len(c) if isinstance(c, str) else None,
                           content_head=c[:500] if isinstance(c, str) else str(c)[:500],
                           content_tail=c[-200:] if isinstance(c, str) else None)
                _w(rec)
            return data

        def _w(rec: dict[str, Any]) -> None:
            with open(os.environ["A2_DRAFT_JSONL"], "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, default=str) + chr(10))

        _oc.post_chat = _post
    cfg = grade52.armed_config()
    grade52.armed_preflight(cfg)
    # The armed scrub pops DMS_AI_FIRST (the stub's flag set). An arm that set it
    # (ablate's profile arm) keeps it, so the arm measures what its label says.
    ai_first = os.environ.get("DMS_AI_FIRST")
    grade52._prepare_armed_flags(all_flags=bool(args.all_flags))
    if ai_first == "1":
        os.environ["DMS_AI_FIRST"] = "1"
    companies = list(companies)
    if landed is not None:
        db, spaces = landed
    else:
        db = Path(tempfile.mkdtemp(prefix="fde-armed-")) / "warehouse.duckdb"
        ensure_demo_warehouse(db)
        spaces = {}
    for c in companies if landed is None else ():
        sid = _space_id(c)
        src = SourceConfig(
            kind=args.source,
            host=args.host,
            port=args.port,  # type: ignore[arg-type]
            database=f"fde_{c}",
            user=args.user or "",
            password=_password(),
            encrypt=False,
            trust_server_certificate=True,
        )
        ext = ingest_source_database(src, path=db, space_id=sid)
        spaces[c] = sid
        print(f"[LANDED] {args.source} {c}: {len(ext.pulls)} tables -> space {sid}")
    report: dict[str, Any] = {
        "source": args.source,
        "all_flags": bool(args.all_flags),
        "cortex_sha": cfg.cortex_sha,
        "companies": {},
    }
    any_wrong = any_error = False
    with grade52._env_value("CORTEX_URL", cfg.cortex_url):
        minter = grade52._armed_minter(cfg)

        class _Observed(CortexClient):
            """The product client; keeps each Insights payload for the served block."""

            payloads: list[Any]

            def compute_insights(self, question: str, **kwargs: Any) -> dict[str, Any] | None:
                got = super().compute_insights(question, **kwargs)
                self.payloads.append(got)
                sink = os.environ.get("A2_INSIGHTS_JSONL")  # A2 scratch overlay
                if sink:
                    gen = (got or {}).get("generative") if isinstance(got, dict) else None
                    gen = gen if isinstance(gen, dict) else {}
                    climb = gen.get("climb") if isinstance(gen.get("climb"), dict) else {}
                    rec = {
                        "question": question,
                        "payload_none": got is None,
                        "top_keys": sorted(got) if isinstance(got, dict) else None,
                        "served_reason": (got or {}).get("served_reason") if isinstance(got, dict) else None,
                        "generative.refuse_reason": gen.get("refuse_reason"),
                        "generative.climb.final": climb.get("final"),
                        "generative.check": gen.get("check"),
                        "generative.keys": sorted(gen),
                        "served_provider": (got or {}).get("served_provider") if isinstance(got, dict) else None,
                        "served_model": (got or {}).get("served_model") if isinstance(got, dict) else None,
                        "has_sql": bool(gen.get("sql") or (got or {}).get("sql")) if isinstance(got, dict) else False,
                    }
                    with open(sink, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(rec, default=str) + chr(10))
                return got

        cortex = (_Observed if on_ask else CortexClient)(
            cfg.cortex_url, timeout=args.timeout, api_key=cfg.api_key
        )
        cortex.payloads = []  # type: ignore[attr-defined]
        settings = Settings(
            _env_file=None,
            dms_ask_mode="live",
            dms_demo_fallback=False,  # type: ignore[call-arg]
            cortex_url=cfg.cortex_url,
            cortex_api_key=cfg.api_key,
            openvault_url=cfg.openvault_url,
        )
        app = create_app()
        # The ask route 404s a Space its catalog does not hold. These Spaces exist
        # only in this scratch warehouse, so the in-process app gets a memory
        # catalog naming exactly them (never the box's Postgres Spaces).
        from dms_api.store.memory import DemoSpaceStore
        from dms_core.control_plane.spaces import SpaceRecord

        app.state.space_store = DemoSpaceStore(
            _spaces=[
                SpaceRecord(id=sid, name=f"fde {c}", source_count=1, member_count=1)
                for c, sid in spaces.items()
            ]
        )
        app.state.ask_service = Executor(cortex=cortex, minter=minter, warehouse_path=db)
        app.state.cortex = cortex
        app.dependency_overrides[get_settings] = lambda: settings
        client = TestClient(app)
        try:
            if before_asks is not None:
                before_asks(client, dict(spaces))
            for c in companies:
                if packs is not None:
                    questions, frozen = packs[c]
                else:
                    questions = load_questions(c)
                    frozen = json.loads(answers_path(c).read_text(encoding="utf-8"))
                tally = {"CORRECT": 0, "WRONG": 0, "ABSTAIN": 0, "RECONFIRM": 0, "ERROR": 0}
                cases = []
                for q in questions:
                    cortex.payloads = []  # type: ignore[attr-defined]
                    try:
                        res = client.post(
                            "/v1/chat/ask", json={"question": q["question"], "space_id": spaces[c]}
                        )
                        env = res.json() if res.status_code == 200 else {}
                        if res.status_code != 200:
                            verdict, why = "ERROR", f"http_{res.status_code}"
                        else:
                            verdict, why = judge_live(q, env, frozen.get(q["id"]))
                            if on_ask is not None:
                                on_ask(
                                    c,
                                    q,
                                    _capture_record(grade52, q, env, cortex.payloads),  # type: ignore[attr-defined]
                                    {"expect": q["expect"], "verdict": verdict, "reason": why},
                                )
                    except Exception as exc:  # noqa: BLE001 - named per question
                        verdict, why, env = "ERROR", type(exc).__name__, {}
                    tally[verdict] += 1
                    cases.append(
                        {
                            "id": q["id"],
                            "expect": q["expect"],
                            "verdict": verdict,
                            "reason": why,
                            "badge": env.get("badge"),
                            "abstain_reason": env.get("abstain_reason"),
                            "layer": env.get("layer"),
                            "answer": str(env.get("answer") or "")[:300],
                            "reconfirm": env.get("reconfirm") or env.get("needs_confirm"),
                            "sql": (env.get("sql_used") or env.get("sql") or "")[:2000],
                        }
                    )
                    print(f"  {c}/{q['id']}: {verdict} {why}", flush=True)
                answered = tally["CORRECT"] + tally["WRONG"]
                any_wrong |= tally["WRONG"] > 0
                any_error |= tally["ERROR"] > 0
                report["companies"][c] = {"tally": tally, "answered": answered, "cases": cases}
                print(
                    f"[{args.source} {c}] n={sum(tally.values())} answered={answered} "
                    f"correct={tally['CORRECT']} WRONG={tally['WRONG']} "
                    f"abstain={tally['ABSTAIN']} reconfirm={tally['RECONFIRM']} "
                    f"error={tally['ERROR']}",
                    flush=True,
                )
        finally:
            cortex.close()
            minter.close()
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=1, default=str) + "\n")
    if any_wrong:
        return EXIT_FAIL
    # A question that never got an answer envelope was not graded: not a pass.
    return EXIT_BLOCKED if any_error else EXIT_PASS


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test", action="store_true")
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--build-duckdb", metavar="DIR")
    mode.add_argument("--load", choices=["postgresql", "mysql", "sqlserver", "sqlite"])
    mode.add_argument("--fidelity", choices=["postgresql", "mysql", "sqlserver", "sqlite"])
    mode.add_argument("--live", action="store_true")
    mode.add_argument(
        "--armed",
        action="store_true",
        help="in-process app, real Cortex + OpenVault mint (grade52 armed settings)",
    )
    ap.add_argument(
        "--source",
        choices=["postgresql", "mysql", "sqlserver"],
        default="postgresql",
        help="--armed: engine the companies are pulled from",
    )
    ap.add_argument("--all-flags", action="store_true", help="--armed: grade52 ARMED_ALL_FLAGS_ON")
    ap.add_argument("--company", action="append", choices=COMPANIES)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int)
    ap.add_argument("--user")
    ap.add_argument("--out-dir")
    ap.add_argument("--grant-readonly", metavar="ROLE")
    ap.add_argument("--spaces")
    ap.add_argument("--timeout", type=float, default=180.0)
    ap.add_argument("--json")
    ap.add_argument(
        "--expect-keys",
        action="store_true",
        help="--fidelity: FAIL unless every declared PK and FK column was read",
    )
    args = ap.parse_args(argv)
    companies = args.company or list(COMPANIES)
    if args.self_test:
        return self_test(companies)
    if args.freeze:
        return freeze(companies)
    if args.build_duckdb:
        out = Path(args.build_duckdb)
        out.mkdir(parents=True, exist_ok=True)
        for c in companies:
            print(build_duckdb(c, out / f"fde_{c}.duckdb"))
        return EXIT_PASS
    if args.load:
        return load_engine(args.load, companies, args)
    if args.fidelity:
        return fidelity(args.fidelity, companies, args)
    if args.armed:
        return armed(companies, args)
    return live(companies, args)


if __name__ == "__main__":
    raise SystemExit(main())

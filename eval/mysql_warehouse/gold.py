"""Gold answers for the Malaysia MySQL warehouse pack: one command, two engines.

The pack is 40 management questions with gold SQL written in MySQL 8 dialect
(``tuning/questions.yaml`` 25, ``heldout/questions.yaml`` 15). Gold answers are the
rows that SQL returns on the deterministic seed in ``scripts/demo/mysql_warehouse``.

  # Sandbox / CI: rebuild the seed in DuckDB, transpile each MySQL gold SQL with
  # sqlglot, run it, and compare with the committed gold. Exit 1 on any drift.
  python eval/mysql_warehouse/gold.py --engine duckdb --check

  # Lead, against a loaded MySQL 8 (see scripts/demo/mysql_warehouse/README.md).
  # Checks the loaded tables against seed_fingerprint.json first, then runs the
  # gold SQL as written, untranslated, and compares with the committed gold.
  MYSQL_WH_PASSWORD=... python eval/mysql_warehouse/gold.py --engine mysql --check \\
      --host 127.0.0.1 --port 3307 --database mwh --user dms_ro

  # Rewrite the committed gold (only after a deliberate seed or SQL change)
  python eval/mysql_warehouse/gold.py --engine duckdb --write

Held-out rule: the 15 held-out ids are chosen by ``heldout_split`` (stratified by
category, fixed RNG seed) and recorded in ``SPLIT.json``. They are never used to tune
prompts, context or examples. ``--verify-split`` recomputes the split and checks
SPLIT.json and the two files agree.

This is an eval fixture. Nothing under ``packages/`` or ``apps/`` imports it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
import tempfile
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SEED_DIR = ROOT / "scripts" / "demo" / "mysql_warehouse"
for _p in (ROOT / "scripts",):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("mysql_warehouse_seed", SEED_DIR / "seed.py")
assert _spec is not None and _spec.loader is not None
wh_seed = importlib.util.module_from_spec(_spec)
sys.modules["mysql_warehouse_seed"] = wh_seed
_spec.loader.exec_module(wh_seed)
from oracle_row_match import rows_mismatch_reason  # noqa: E402

SPLITS = ("tuning", "heldout")
SPLIT_SEED = 20261218
HELDOUT_N = 15
SPLIT_PATH = HERE / "SPLIT.json"
MANIFEST_PATH = HERE / "MANIFEST.json"
FINGERPRINT_PATH = HERE / "seed_fingerprint.json"


def questions_path(split: str) -> Path:
    return HERE / split / "questions.yaml"


def gold_path(split: str) -> Path:
    return HERE / split / "gold_answers.json"


def load_questions(split: str) -> list[dict[str, Any]]:
    import yaml

    doc = yaml.safe_load(questions_path(split).read_text(encoding="utf-8")) or {}
    return list(doc.get("questions") or [])


def all_questions() -> list[dict[str, Any]]:
    return [q for split in SPLITS for q in load_questions(split)]


# --------------------------------------------------------------------------------------
# Split
# --------------------------------------------------------------------------------------


def heldout_split(
    questions: Sequence[dict[str, Any]], n: int = HELDOUT_N, seed: int = SPLIT_SEED
) -> list[str]:
    """Stratified by category, largest remainder, then a seeded sample per category."""
    by_cat: dict[str, list[str]] = {}
    for q in questions:
        by_cat.setdefault(str(q["category"]), []).append(str(q["id"]))
    total = sum(len(v) for v in by_cat.values())
    quota = {c: len(ids) * n / total for c, ids in by_cat.items()}
    alloc = {c: int(v) for c, v in quota.items()}
    order = sorted(by_cat, key=lambda c: (-(quota[c] - alloc[c]), c))
    for c in order[: n - sum(alloc.values())]:
        alloc[c] += 1
    rng = random.Random(seed)
    picked: list[str] = []
    for c in sorted(by_cat):
        picked += rng.sample(sorted(by_cat[c]), alloc[c])
    return sorted(picked)


def verify_split() -> list[str]:
    problems: list[str] = []
    tuning = [str(q["id"]) for q in load_questions("tuning")]
    held = [str(q["id"]) for q in load_questions("heldout")]
    recorded = json.loads(SPLIT_PATH.read_text(encoding="utf-8"))
    if set(tuning) & set(held):
        problems.append("tuning and heldout share ids")
    if len(held) != HELDOUT_N or len(tuning) + len(held) != 40:
        problems.append(f"sizes tuning={len(tuning)} heldout={len(held)}")
    if sorted(held) != sorted(recorded["heldout_ids"]):
        problems.append("heldout/questions.yaml ids differ from SPLIT.json")
    if sorted(tuning) != sorted(recorded["tuning_ids"]):
        problems.append("tuning/questions.yaml ids differ from SPLIT.json")
    if heldout_split(all_questions()) != sorted(held):
        problems.append("heldout_split() no longer reproduces the recorded held-out ids")
    return problems


# --------------------------------------------------------------------------------------
# Engines
# --------------------------------------------------------------------------------------


def norm_cell(value: Any) -> Any:
    """JSON-safe, engine-neutral. A midnight timestamp is a date (MySQL DATE_SUB on a
    DATE returns DATE; DuckDB returns TIMESTAMP)."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        if (value.hour, value.minute, value.second, value.microsecond) == (0, 0, 0, 0):
            return value.date().isoformat()
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", "replace")
    return str(value)


def to_duckdb(sql: str) -> str:
    import sqlglot

    return sqlglot.transpile(sql, read="mysql", write="duckdb")[0]


class DuckEngine:
    def __init__(self, path: Path | None) -> None:
        import duckdb

        self._tmp: tempfile.TemporaryDirectory[str] | None = None
        if path is None or not path.exists():
            if path is None:
                self._tmp = tempfile.TemporaryDirectory(prefix="mwh_gold_")
                path = Path(self._tmp.name) / "mwh.duckdb"
            self.data = wh_seed.generate(wh_seed.DEFAULT_SEED)
            wh_seed.load_duckdb(self.data, path)
        self.con = duckdb.connect(str(path), read_only=True)
        self.label = self._label()

    @staticmethod
    def _label() -> str:
        import duckdb
        import sqlglot

        return f"duckdb {duckdb.__version__} via sqlglot {sqlglot.__version__} mysql->duckdb"

    def table_rows(self, table: wh_seed.Table) -> list[tuple[Any, ...]]:
        cols = ", ".join(f'"{c}"' for c in table.col_names)
        return self.con.sql(f'SELECT {cols} FROM "{table.name}"').fetchall()

    def run(self, sql: str) -> tuple[list[str], list[tuple[Any, ...]]]:
        rel = self.con.sql(to_duckdb(sql))
        return list(rel.columns), rel.fetchall()

    def close(self) -> None:
        self.con.close()
        if self._tmp is not None:
            self._tmp.cleanup()


class MySQLEngine:
    def __init__(self, *, host: str, port: int, database: str, user: str, password: str) -> None:
        import pymysql

        self.con = pymysql.connect(
            host=host,
            port=port,
            user=user,
            password=password,
            database=database,
            connect_timeout=10,
        )
        cur = self.con.cursor()
        try:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            cur.execute("SELECT VERSION(), @@SESSION.sql_mode")
            version, mode = cur.fetchone()
        finally:
            cur.close()
        self.label = f"mysql {version} sql_mode={mode}"

    def table_rows(self, table: wh_seed.Table) -> list[tuple[Any, ...]]:
        cols = ", ".join(f"`{c}`" for c in table.col_names)
        return self.run(f"SELECT {cols} FROM `{table.name}`")[1]

    def run(self, sql: str) -> tuple[list[str], list[tuple[Any, ...]]]:
        cur = self.con.cursor()
        try:
            cur.execute(sql)
            cols = [str(d[0]) for d in cur.description or ()]
            return cols, [tuple(r) for r in cur.fetchall()]
        finally:
            cur.close()

    def close(self) -> None:
        self.con.close()


def check_fingerprint(engine: Any) -> list[str]:
    """Every table matches seed_fingerprint.json: row count and canonical row hash."""
    expected = json.loads(FINGERPRINT_PATH.read_text(encoding="utf-8"))["tables"]
    problems = []
    for t in wh_seed.SCHEMA:
        n, digest = wh_seed.table_digest(t, engine.table_rows(t))
        want = expected[t.name]
        if n != want["rows"] or digest != want["sha256"]:
            problems.append(
                f"{t.name}: rows={n} want={want['rows']} sha_match={digest == want['sha256']}"
            )
    return problems


# --------------------------------------------------------------------------------------
# Gold
# --------------------------------------------------------------------------------------


def compute(engine: Any, questions: Sequence[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for q in questions:
        cols, rows = engine.run(q["sql"])
        out[q["id"]] = {
            "columns": cols,
            "row_count": len(rows),
            "rows": [[norm_cell(v) for v in r] for r in rows],
        }
    return out


def compare(
    gold: dict[str, Any], got: dict[str, Any], questions: Sequence[dict[str, Any]]
) -> list[str]:
    problems = []
    for q in questions:
        qid = q["id"]
        if qid not in gold:
            problems.append(f"{qid}: no committed gold")
            continue
        reason = rows_mismatch_reason(got[qid]["rows"], gold[qid]["rows"], sql=q["sql"])
        if reason:
            problems.append(f"{qid}: {reason}")
    return problems


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_manifest() -> None:
    files = [FINGERPRINT_PATH, SPLIT_PATH]
    for split in SPLITS:
        files += [questions_path(split), gold_path(split)]
    entries = {p.relative_to(HERE).as_posix(): sha256_file(p) for p in files}
    root = hashlib.sha256(
        "".join(f"{k}\t{v}\n" for k, v in sorted(entries.items())).encode("utf-8")
    ).hexdigest()
    MANIFEST_PATH.write_text(
        json.dumps({"files": entries, "root_sha256": root}, indent=2) + "\n", encoding="utf-8"
    )


def verify_manifest() -> list[str]:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    problems = []
    for rel, digest in manifest["files"].items():
        if sha256_file(HERE / rel) != digest:
            problems.append(f"{rel}: sha256 differs from MANIFEST.json")
    root = hashlib.sha256(
        "".join(f"{k}\t{v}\n" for k, v in sorted(manifest["files"].items())).encode("utf-8")
    ).hexdigest()
    if root != manifest["root_sha256"]:
        problems.append("MANIFEST.json root_sha256 does not match its files")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Gold answers for the MySQL warehouse pack")
    ap.add_argument("--engine", choices=("duckdb", "mysql"), default="duckdb")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="compare with committed gold")
    mode.add_argument("--write", action="store_true", help="rewrite committed gold")
    mode.add_argument("--verify-split", action="store_true")
    ap.add_argument("--duckdb", type=Path, help="reuse or create this DuckDB file")
    ap.add_argument("--host", default=os.environ.get("MYSQL_WH_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("MYSQL_WH_PORT", "3307")))
    ap.add_argument("--database", default=os.environ.get("MYSQL_WH_DATABASE", "mwh"))
    ap.add_argument("--user", default=os.environ.get("MYSQL_WH_USER", "dms_ro"))
    args = ap.parse_args(argv)

    if args.verify_split:
        problems = verify_split() + verify_manifest()
        for p in problems:
            print("FAIL", p)
        print(f"split_ok={not problems}")
        return 1 if problems else 0

    if args.engine == "mysql":
        if args.write:
            print("refused: --write is duckdb-only until MySQL gold is adopted by the Lead")
            return 2
        password = os.environ.get("MYSQL_WH_PASSWORD", "")
        engine: Any = MySQLEngine(
            host=args.host,
            port=args.port,
            database=args.database,
            user=args.user,
            password=password,
        )
    else:
        engine = DuckEngine(args.duckdb)
    print(f"engine={engine.label}")
    try:
        fp_problems = check_fingerprint(engine) if FINGERPRINT_PATH.exists() else ["no fingerprint"]
        if args.write and args.engine == "duckdb":
            data = getattr(engine, "data", None) or wh_seed.generate(wh_seed.DEFAULT_SEED)
            fp = wh_seed.fingerprint(data)
            fp["mysql_dump_sha256"] = wh_seed.dump_sha256(data)
            FINGERPRINT_PATH.write_text(json.dumps(fp, indent=2) + "\n", encoding="utf-8")
            fp_problems = check_fingerprint(engine)
        for p in fp_problems:
            print("FAIL fingerprint", p)
        print(f"fingerprint_ok={not fp_problems}")
        if fp_problems:
            return 1

        failures = 0
        for split in SPLITS:
            questions = load_questions(split)
            got = compute(engine, questions)
            if args.write:
                empty = sorted(qid for qid, ans in got.items() if not ans["row_count"])
                if empty:
                    # An empty gold cannot tell a right answer from an abstention.
                    print(f"refused: {split} gold has no rows for {', '.join(empty)}")
                    return 1
                doc = {
                    "split": split,
                    "seed": wh_seed.DEFAULT_SEED,
                    "engine": engine.label,
                    "dialect_of_gold_sql": "mysql",
                    "verified_on_mysql": False,
                    "answers": got,
                }
                gold_path(split).write_text(
                    json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
                )
                print(f"{split}: wrote {len(got)} answers")
                continue
            gold = json.loads(gold_path(split).read_text(encoding="utf-8"))["answers"]
            problems = compare(gold, got, questions)
            for p in problems:
                print(f"FAIL {split} {p}")
            failures += len(problems)
            print(f"{split}: {len(questions) - len(problems)}/{len(questions)} match")
        if args.write:
            write_manifest()
            print("manifest written")
        return 1 if failures else 0
    finally:
        engine.close()


if __name__ == "__main__":
    sys.exit(main())

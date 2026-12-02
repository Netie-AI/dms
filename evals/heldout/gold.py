"""Load held-out questions. Gold SQL stays in this module.

BIRD Mini-Dev is the official 500-question sqlite release. Spider 2.0-lite is
the pinned git archive; only databases that have a local sqlite file are
scored, which is a subset. A sector pack is an empty slot: a directory the
operator supplies, with no sector baked in.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

from evals.heldout.guard import refuse_runtime_import

refuse_runtime_import()

BIRD_N = 500
BIRD_DBS = 11
_SEALED_CUT = 51


class GoldError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def split_for(question_id: str) -> str:
    """Stable open/sealed cut. About one fifth is sealed. The learn loop skips it."""
    digest = hashlib.sha256(b"heldout-v1\0" + question_id.encode("utf-8")).digest()
    return "sealed" if digest[0] < _SEALED_CUT else "open"


def calculate_ex(predicted: Sequence[Any], gold: Sequence[Any]) -> int:
    """Official Mini-Dev EX: set of row tuples. Column order is the tuple order."""
    return int(set(predicted) == set(gold))


def _uri(path: Path) -> str:
    return f"file:{quote(str(path.resolve()))}?mode=ro"


def execute_readonly(path: Path, sql: str) -> tuple[list[tuple[Any, ...]] | None, str | None]:
    statement = sql.strip() if isinstance(sql, str) else ""
    if not statement:
        return None, "empty_sql"
    try:
        con = sqlite3.connect(_uri(path), uri=True)
    except sqlite3.Error:
        return None, "sqlite_open"
    try:
        try:
            con.execute("PRAGMA query_only = ON")
            cur = con.execute(statement)
        except sqlite3.Error as exc:
            text = str(exc).casefold()
            if "readonly" in text or "read-only" in text:
                return None, "destructive_sql"
            return None, "sqlite_error"
        if cur.description is None:
            return None, "no_result"
        return [tuple(row) for row in cur.fetchall()], None
    finally:
        con.close()


def schema_map(path: Path) -> str:
    """Table, column, type. No sample rows and no cell values."""
    con = sqlite3.connect(_uri(path), uri=True)
    try:
        con.execute("PRAGMA query_only = ON")
        names = [
            str(row[0])
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        lines: list[str] = []
        for name in names:
            ident = '"' + name.replace('"', '""') + '"'
            for col in con.execute(f"PRAGMA table_info({ident})"):
                lines.append(f"{name}\t{col[1]}\t{col[2]}")
        return "\n".join(lines)
    finally:
        con.close()


def locate_db(db_root: Path, db_id: str) -> Path:
    if not db_id or db_id in {".", ".."} or "/" in db_id or "\\" in db_id:
        raise GoldError("bad_db_id")
    candidates = (
        db_root / db_id / f"{db_id}.sqlite",
        db_root / f"{db_id}.sqlite",
        db_root / "resource" / "databases" / "spider2-localdb" / f"{db_id}.sqlite",
    )
    for path in candidates:
        if path.is_file():
            return path
    raise GoldError("db_missing")


def _safe_name(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    name = raw.strip()
    if not name or name in {".", ".."} or name != Path(name).name:
        return None
    return name


def question_from(row: Mapping[str, Any]) -> dict[str, Any]:
    qid = row.get("question_id", row.get("id", row.get("instance_id")))
    db_id = row.get("db_id", row.get("db"))
    question = row.get("question")
    gold = ""
    for key in ("SQL", "sql", "gold_sql"):
        raw = row.get(key)
        if isinstance(raw, str) and raw.strip():
            gold = raw.strip()
            break
    return {
        "id": "" if qid is None else str(qid),
        "db_id": "" if db_id is None else str(db_id),
        "question": question if isinstance(question, str) else "",
        "gold_sql": gold,
        "split": split_for("" if qid is None else str(qid)),
    }


def load_bird(root: Path) -> tuple[list[dict[str, Any]], Path]:
    """``(questions, db root)`` for an unpacked Mini-Dev zip. Refuses a short file."""
    candidates = (
        root / "minidev" / "MINIDEV" / "mini_dev_sqlite.json",
        root / "MINIDEV" / "mini_dev_sqlite.json",
        root / "mini_dev_sqlite.json",
    )
    questions_path = next((path for path in candidates if path.is_file()), None)
    if questions_path is None:
        raise GoldError("bird_questions_missing")
    rows = json.loads(questions_path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise GoldError("bird_questions_json")
    questions = [question_from(row) for row in rows if isinstance(row, dict)]
    if len(questions) != BIRD_N:
        raise GoldError(f"release_n:{len(questions)}")
    db_candidates = (
        root / "minidev" / "MINIDEV" / "dev_databases",
        root / "MINIDEV" / "dev_databases",
        root,
    )
    db_root = next(
        (
            path
            for path in db_candidates
            if path.is_dir() and (any(path.glob("*/*.sqlite")) or any(path.glob("*.sqlite")))
        ),
        None,
    )
    if db_root is None:
        raise GoldError("dev_databases")
    dbs = {row["db_id"] for row in questions if row["db_id"]}
    if len(dbs) != BIRD_DBS:
        raise GoldError(f"release_dbs:{len(dbs)}")
    return questions, db_root


def load_spider(root: Path) -> tuple[list[dict[str, Any]], Path, dict[str, int]]:
    """Sqlite subset of a Spider 2.0-lite unpack. Cloud databases are excluded."""
    jsonl = next(root.rglob("spider2-lite.jsonl"), None)
    if jsonl is None:
        raise GoldError("spider_questions_missing")
    gold_dirs = list(root.rglob("evaluation_suite"))
    gold_dir = gold_dirs[0] / "gold" / "sql" if gold_dirs else root / "missing"
    local = next(
        (path for path in root.rglob("spider2-localdb") if path.is_dir()),
        None,
    )
    questions: list[dict[str, Any]] = []
    excluded = 0
    gold_absent = 0
    for line in jsonl.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        row = json.loads(text)
        if not isinstance(row, dict):
            continue
        db_name = _safe_name(row.get("db"))
        qid = _safe_name(row.get("instance_id"))
        if db_name is None or qid is None or local is None:
            excluded += 1
            continue
        db_file = local / f"{db_name}.sqlite"
        if not db_file.is_file():
            excluded += 1
            continue
        gold_path = gold_dir / f"{qid}.sql"
        gold_sql = gold_path.read_text(encoding="utf-8").strip() if gold_path.is_file() else ""
        if not gold_sql:
            gold_absent += 1
        question = row.get("question")
        item = question_from(
            {
                "id": qid,
                "db_id": db_name,
                "question": question if isinstance(question, str) else "",
                "SQL": gold_sql,
            }
        )
        item["gold_missing"] = not bool(gold_sql)
        questions.append(item)
    if local is None:
        raise GoldError("spider_sqlite_missing")
    return questions, local, {
        "excluded": excluded,
        "gold_absent": gold_absent,
        "scored_candidates": len(questions),
    }


def load_sector(root: Path) -> tuple[list[dict[str, Any]], Path]:
    """A fresh sector directory. Nothing in the repo is a sector pack."""
    questions_path = root / "questions.jsonl"
    db_root = root / "sqlite"
    if not questions_path.is_file() or not db_root.is_dir():
        raise GoldError("sector_missing")
    gold_dir = root / "gold"
    questions: list[dict[str, Any]] = []
    for line in questions_path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        row = json.loads(text)
        if not isinstance(row, dict):
            continue
        item = question_from(row)
        if not item["gold_sql"]:
            side = gold_dir / f"{item['id']}.sql"
            if side.is_file():
                item["gold_sql"] = side.read_text(encoding="utf-8").strip()
                item["split"] = split_for(item["id"])
        questions.append(item)
    if not questions:
        raise GoldError("sector_empty")
    return questions, db_root

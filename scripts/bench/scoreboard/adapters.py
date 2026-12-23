"""Load synthetic, BIRD Mini-Dev, and Spider (dev) question files.

Corpora are never committed. The synthetic fixture is the only pack in git.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from bench.bird.corpus import (  # noqa: E402
    asked_text,
    db_id_of,
    gold_sql_of,
    load_questions,
    locate_release,
    question_id,
)
from bench.bird.gold import locate_db  # noqa: E402

SYNTHETIC = "synthetic"
BIRD = "bird"
SPIDER = "spider"
DEFAULT_FIXTURE = ROOT / "tests" / "fixtures" / "cold_scoreboard" / "fixture.json"


class AdapterError(ValueError):
    """The pack cannot be loaded as specified."""


def _safe_db_id(db_id: str) -> str:
    if not db_id or db_id in {".", ".."} or "/" in db_id or "\\" in db_id:
        raise AdapterError("bad_db_id")
    return db_id


def materialize_sqlite(databases: Mapping[str, str], dest: Path) -> dict[str, Path]:
    """Write tiny synthetic SQLite files from CREATE/INSERT scripts."""
    dest.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for db_id, script in databases.items():
        name = _safe_db_id(str(db_id))
        path = dest / f"{name}.sqlite"
        con = sqlite3.connect(path)
        try:
            con.executescript(script)
            con.commit()
        finally:
            con.close()
        paths[name] = path
    return paths


def load_fixture(path: Path, dest: Path) -> dict[str, Any]:
    """Synthetic questions plus recorded stub answers. Gold SQL stays on the pack."""
    parsed = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        raise AdapterError("fixture_json")
    databases = parsed.get("databases")
    questions = parsed.get("questions")
    if not isinstance(databases, dict) or not databases:
        raise AdapterError("fixture_databases")
    if not isinstance(questions, list) or not questions:
        raise AdapterError("fixture_questions")
    scripts = {str(key): str(value) for key, value in databases.items()}
    paths = materialize_sqlite(scripts, dest)
    rows: list[dict[str, Any]] = []
    for raw in questions:
        if not isinstance(raw, dict):
            raise AdapterError("fixture_question")
        qid = str(raw.get("id") or "")
        db_id = _safe_db_id(str(raw.get("db_id") or ""))
        gold = raw.get("gold_sql")
        question = raw.get("question")
        if not qid or db_id not in paths:
            raise AdapterError("fixture_question")
        if not isinstance(gold, str) or not gold.strip():
            raise AdapterError("fixture_gold")
        if not isinstance(question, str) or not question.strip():
            raise AdapterError("fixture_question_text")
        stub = raw.get("stub") if isinstance(raw.get("stub"), dict) else {}
        rows.append(
            {
                "id": qid,
                "dataset": SYNTHETIC,
                "db_id": db_id,
                "question": question.strip(),
                "gold_sql": gold.strip(),
                "db_path": paths[db_id],
                "stub": dict(stub),
            }
        )
    return {
        "id": SYNTHETIC,
        "kind": SYNTHETIC,
        "questions": rows,
        "db_paths": paths,
        "label": str(parsed.get("label") or "offline stub, not an accuracy score"),
    }


def _db_or_missing(db_root: Path, db_id: str) -> tuple[Path | None, str | None]:
    """Keep a loaded question even when its sqlite is absent."""
    try:
        return locate_db(db_root, db_id), None
    except (ValueError, FileNotFoundError):
        return None, "db_missing"


def load_bird(root: Path) -> dict[str, Any]:
    """BIRD Mini-Dev questions. Uses ``bench.bird.corpus``. Never downloads."""
    questions_path, db_root = locate_release(root)
    loaded = load_questions(questions_path)
    rows: list[dict[str, Any]] = []
    dbs: dict[str, Path] = {}
    for raw in loaded:
        qid = question_id(raw)
        db_id = db_id_of(raw)
        gold = gold_sql_of(raw)
        if not qid or not db_id or not gold:
            continue
        db_path, load_error = _db_or_missing(db_root, db_id)
        if db_path is not None:
            dbs[db_id] = db_path
        rows.append(
            {
                "id": qid,
                "dataset": BIRD,
                "db_id": db_id,
                "question": asked_text(raw, evidence=False),
                "gold_sql": gold,
                "db_path": db_path,
                "load_error": load_error,
                "stub": {},
            }
        )
    if not rows:
        raise AdapterError("bird_empty")
    return {
        "id": BIRD,
        "kind": BIRD,
        "questions": rows,
        "db_paths": dbs,
        "label": "bird mini-dev",
    }


def _spider_json(root: Path) -> Path:
    candidates = (
        root / "dev.json",
        root / "spider" / "dev.json",
        root / "spider_data" / "dev.json",
    )
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError("dev.json")


def _spider_db_root(root: Path) -> Path:
    candidates = (
        root / "database",
        root / "spider" / "database",
        root / "spider_data" / "database",
        root,
    )
    for path in candidates:
        if path.is_dir() and (any(path.glob("*/*.sqlite")) or any(path.glob("*.sqlite"))):
            return path
    raise FileNotFoundError("spider_database")


def _spider_gold(row: Mapping[str, Any]) -> str:
    for key in ("query", "SQL", "sql", "gold_sql"):
        raw = row.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


def load_spider(root: Path) -> dict[str, Any]:
    """Spider (dev) questions. The corpus is supplied at run time, never vendored."""
    questions_path = _spider_json(root)
    db_root = _spider_db_root(root)
    loaded = json.loads(questions_path.read_text(encoding="utf-8"))
    if not isinstance(loaded, list):
        raise AdapterError("spider_json")
    rows: list[dict[str, Any]] = []
    dbs: dict[str, Path] = {}
    for index, raw in enumerate(loaded):
        if not isinstance(raw, dict):
            continue
        db_id = db_id_of(raw)
        gold = _spider_gold(raw)
        question = raw.get("question")
        if not db_id or not gold or not isinstance(question, str) or not question.strip():
            continue
        db_path, load_error = _db_or_missing(db_root, db_id)
        if db_path is not None:
            dbs[db_id] = db_path
        qid = question_id(raw) or f"{db_id}-{index}"
        rows.append(
            {
                "id": qid,
                "dataset": SPIDER,
                "db_id": db_id,
                "question": question.strip(),
                "gold_sql": gold,
                "db_path": db_path,
                "load_error": load_error,
                "stub": {},
            }
        )
    if not rows:
        raise AdapterError("spider_empty")
    return {
        "id": SPIDER,
        "kind": SPIDER,
        "questions": rows,
        "db_paths": dbs,
        "label": "spider-dev",
    }


def datasets_from_paths(
    *,
    synthetic: Path | None = None,
    work: Path,
    bird: Path | None = None,
    spider: Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Load every requested pack. A missing corpus is ``not_run``, not a score."""
    packs: list[dict[str, Any]] = []
    absent: list[dict[str, str]] = []
    if synthetic is not None:
        packs.append(load_fixture(synthetic, work / "synthetic"))
    if bird is not None:
        try:
            packs.append(load_bird(bird))
        except (AdapterError, FileNotFoundError, OSError, ValueError) as exc:
            absent.append({"dataset": BIRD, "reason": str(exc) or "bird_missing"})
    if spider is not None:
        try:
            packs.append(load_spider(spider))
        except (AdapterError, FileNotFoundError, OSError, ValueError) as exc:
            absent.append({"dataset": SPIDER, "reason": str(exc) or "spider_missing"})
    return packs, absent

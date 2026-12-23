"""The raw-model arm reads the schema, parses a reply and scores like the run."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "verify"))

import bird_raw  # noqa: E402


def test_schema_parse_and_score(tmp_path: Path) -> None:
    db = tmp_path / "s.sqlite"
    con = sqlite3.connect(db)
    con.executescript(
        "create table t(a integer primary key, b text);"
        "insert into t values (1,'x'),(2,'y'),(3,'z'),(4,'w')"
    )
    con.close()
    text = bird_raw.schema_text(db)
    assert "create table t" in text.lower() and '"z"' in text and '"w"' not in text

    kind, sql = bird_raw.parse_answer("```sql\nSELECT b FROM t WHERE a = 1\n```")
    assert bird_raw.judge(db, kind, sql, [("x",)]) == "correct"
    assert bird_raw.judge(db, kind, sql, [("y",)]) == "wrong"
    assert bird_raw.judge(db, *bird_raw.parse_answer("ASK: which year?"), []) == "asked"
    assert bird_raw.judge(db, "sql", "DELETE FROM t", [("x",)]) == "error"

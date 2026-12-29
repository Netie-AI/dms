"""Shared set-up for the handover check tests: two DuckDB files, a mapping, one run."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Any

import duckdb
import yaml

ROOT = Path(__file__).resolve().parents[2]
FDE = ROOT / "scripts" / "fde"
if str(FDE) not in sys.path:
    sys.path.insert(0, str(FDE))

import handover_compare as hc  # noqa: E402
from kits import handover as kit  # noqa: E402

csv.field_size_limit(sys.maxsize)  # findings keep long text whole

APPROVAL = {"approved_by": "Steward on file", "approved_at": "2026-12-20"}


def make_db(path: Path, statements: list[str]) -> Path:
    con = duckdb.connect(str(path))
    try:
        for sql in statements:
            con.execute(sql)
    finally:
        con.close()
    return path


def run(
    tmp: Path,
    old: list[str],
    new: list[str],
    mapping: dict[str, Any],
    *,
    approved: bool = True,
    show_values: bool = False,
    section: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], Path]:
    """Build both files, write the mapping, run the kit. Returns the report and its folder."""
    eng = tmp / "eng"
    eng.mkdir(parents=True, exist_ok=True)
    make_db(eng / "old.duckdb", old)
    make_db(eng / "new.duckdb", new)
    body = {**(APPROVAL if approved else {}), **mapping}
    (eng / "handover_map.yaml").write_text(yaml.safe_dump(body, sort_keys=False), encoding="utf-8")
    data = {
        "name": "unit",
        "handover": {
            "mapping": "handover_map.yaml",
            "old": {"landed": "old.duckdb"},
            "new": {"landed": "new.duckdb"},
            "memory_limit": "512MB",
            **(section or {}),
        },
    }
    run_dir = eng / "runs" / "r"
    doc = kit.run(eng, data, run_dir, show_values=show_values)
    return doc, run_dir


def check(doc: dict[str, Any], cid: str) -> dict[str, Any]:
    hits = [c for c in doc["checks"] if c["id"] == cid]
    assert len(hits) == 1, (cid, [c["id"] for c in doc["checks"]])
    return hits[0]


def rows(run_dir: Path, index: int = 0) -> list[dict[str, Any]]:
    """Findings of mapping entry ``index`` (0-based), read back from its CSV."""
    files = sorted((run_dir / "findings").glob(f"{index:02d}-*.csv"))
    assert len(files) == 1, files
    with files[0].open(encoding="utf-8", newline="") as fh:
        out = list(csv.DictReader(fh))
    for r in out:
        r["key"] = json.loads(r["key"]) if r["key"] else None
    return out


def kinds(found: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in found:
        out[r["kind"]] = out.get(r["kind"], 0) + 1
    return out


__all__ = ["APPROVAL", "check", "hc", "kinds", "kit", "make_db", "rows", "run"]

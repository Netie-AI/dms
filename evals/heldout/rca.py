"""Per-question RCA for the frozen scorer. Failures are written as they happen.

Stage is taken from the pipeline trace (empty schema, missing SQL, a sqlite
error, a repair that still failed, rows that match gold with the wrong
decision, or a model-free row mismatch). The question text is not classified.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

STAGES = (
    "schema_context",
    "sql_gen",
    "execution_error",
    "self_repair",
    "answer_formatting",
    "judge",
)
FAIL_LABELS = frozenset({"wrong", "missed", "ask_back"})
ROW_CAP = 8
CELL_CAP = 80
_BEARER = re.compile(r"Bearer\s+\S+", re.I)
_OV_KEY = re.compile(r"\bov_[A-Za-z0-9_-]+")


def scrub(text: str) -> str:
    """Strip bearer tokens and ov_ keys. Values are never written."""
    cleaned = _BEARER.sub("Bearer [redacted]", text or "")
    return _OV_KEY.sub("ov_[redacted]", cleaned)


def cap_rows(rows: Sequence[Any] | None) -> list[list[str]]:
    """At most ROW_CAP rows, each cell cut to CELL_CAP characters."""
    if not rows:
        return []
    out: list[list[str]] = []
    for row in list(rows)[:ROW_CAP]:
        if isinstance(row, (list, tuple)):
            cells = list(row)
        else:
            cells = [row]
        out.append([scrub(str(cell))[:CELL_CAP] for cell in cells])
    return out


def classify_stage(trace: Mapping[str, Any], label: str) -> str:
    """One of STAGES. Empty schema is context. A leak or row miss is judge."""
    if not str(trace.get("schema") or "").strip():
        return "schema_context"
    sql = str(trace.get("sql") or "").strip()
    if not sql and label != "policy_refusal":
        return "sql_gen"
    if trace.get("exec_error") and trace.get("repair_used"):
        return "self_repair"
    if trace.get("exec_error"):
        return "execution_error"
    if label in {"ask_back", "missed"} and trace.get("rows_match"):
        return "answer_formatting"
    if label == "wrong":
        return "judge"
    return "sql_gen"


def write_rca(
    dest: Path,
    *,
    arm: str,
    qid: str,
    label: str,
    stage: str,
    sql: str,
    rows: Sequence[Any] | None,
    expected: Sequence[Any] | None,
    exec_error: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> Path:
    """Write ``rca/<arm>/<qid>.md`` and append one JSONL line. Returns the md path."""
    arm_dir = dest / "rca" / arm
    arm_dir.mkdir(parents=True, exist_ok=True)
    capped = cap_rows(rows)
    gold = cap_rows(expected)
    record = {
        "id": qid,
        "arm": arm,
        "label": label,
        "stage": stage,
        "sql": scrub(sql or ""),
        "rows": capped,
        "expected": gold,
        "exec_error": scrub(str(exec_error or "")),
    }
    if extra:
        for key, value in extra.items():
            if key in record:
                continue
            record[key] = value if not isinstance(value, str) else scrub(value)
    md = arm_dir / f"{qid}.md"
    lines = [
        f"# RCA {qid} {arm}",
        "",
        f"- label: {label}",
        f"- stage: {stage}",
        "- generated SQL:",
        "```",
        record["sql"] or "(empty)",
        "```",
        "- returned rows (capped):",
        "```",
        json.dumps(capped, ensure_ascii=True),
        "```",
        "- expected answer (capped rows):",
        "```",
        json.dumps(gold, ensure_ascii=True),
        "```",
    ]
    if record["exec_error"]:
        lines.extend(["- execution error:", record["exec_error"]])
    md.write_text(scrub("\n".join(lines) + "\n"), encoding="utf-8")
    line = json.dumps(record, ensure_ascii=True, sort_keys=True)
    with (dest / "rca" / f"{arm}.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    with (dest / "rca.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    return md


def tally_stages(records: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {name: 0 for name in STAGES}
    for row in records:
        stage = str(row.get("stage") or "")
        if stage in counts:
            counts[stage] += 1
    return counts

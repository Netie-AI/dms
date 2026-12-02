"""Per-question RCA for the frozen scorer. Failures are written as they happen.

Stage is taken from the pipeline trace. The question text is not classified.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

STAGES = (
    "plan",
    "schema-retrieval",
    "sql-gen",
    "execute",
    "self-check",
    "answer",
    "ask-back",
)
FAIL_LABELS = frozenset({"wrong", "missed", "ask_back"})
ROW_CAP = 8
CELL_CAP = 80
EXAMPLE_CAP = 5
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
    """One of STAGES. Empty schema is retrieval. A row miss is self-check."""
    if label == "ask_back":
        return "ask-back"
    if not str(trace.get("schema") or "").strip():
        return "schema-retrieval"
    sql = str(trace.get("sql") or "").strip()
    if not sql and label != "policy_refusal":
        if trace.get("plan_step") and not str(trace.get("plan") or "").strip():
            return "plan"
        return "sql-gen"
    if trace.get("exec_error") and trace.get("repair_used"):
        return "self-check"
    if trace.get("exec_error"):
        return "execute"
    if label == "missed" and trace.get("rows_match"):
        return "answer"
    if label == "wrong":
        return "self-check"
    return "sql-gen"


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


def group_by_stage(records: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Counts and example qids per stage. Example list is capped."""
    grouped: dict[str, dict[str, Any]] = {
        name: {"n": 0, "qids": []} for name in STAGES
    }
    for row in records:
        stage = str(row.get("stage") or "")
        if stage not in grouped:
            continue
        grouped[stage]["n"] += 1
        qid = str(row.get("id") or "")
        qids = grouped[stage]["qids"]
        if qid and qid not in qids and len(qids) < EXAMPLE_CAP:
            qids.append(qid)
    return grouped


def render_stage_groups(grouped: Mapping[str, Mapping[str, Any]]) -> list[str]:
    lines = ["rca_by_stage"]
    for name in STAGES:
        block = grouped.get(name) or {}
        n = int(block.get("n") or 0)
        qids = [str(item) for item in block.get("qids") or []]
        extra = f" examples={','.join(qids)}" if qids else ""
        lines.append(f"{name} n={n}{extra}")
    return lines

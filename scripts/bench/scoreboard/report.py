"""Aggregate EX, deltas, regression, and the public scoreboard files.

EX is official ``calculate_ex`` hits over n_total, stored as correct/total.
It is never rounded up. Public markdown has no gold SQL, no rows, no question
text, and no predicted SQL.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from bench.bird.ex import nearest_rank  # noqa: E402
from bench.scoreboard import OFFLINE_LABEL  # noqa: E402


def head_sha(root: Path = ROOT) -> str:
    """This checkout's HEAD. Empty when git cannot say. Never a guessed sha."""
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=root, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (subprocess.CalledProcessError, OSError):
        return ""
    if len(out) != 40 or any(ch not in "0123456789abcdef" for ch in out):
        return ""
    return out


def dms_version(root: Path = ROOT) -> str:
    """The project version line in pyproject.toml. Empty when it is not there."""
    path = root / "pyproject.toml"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("version"):
            _, _, rest = stripped.partition("=")
            value = rest.strip().strip('"').strip("'")
            if value:
                return value
            break
    return ""


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def ex_pair(correct: int, total: int) -> dict[str, int | None]:
    """Exact counts. Never a rounded ratio."""
    if total <= 0:
        return {"correct": 0, "total": 0}
    return {"correct": int(correct), "total": int(total)}


def format_ex(pair: Mapping[str, Any] | None) -> str:
    if not pair:
        return "n/a"
    total = pair.get("total")
    correct = pair.get("correct")
    if not isinstance(total, int) or total <= 0 or not isinstance(correct, int):
        return "n/a"
    return f"{correct}/{total}"


def ex_fraction(pair: Mapping[str, Any] | None) -> Fraction | None:
    if not pair:
        return None
    total = pair.get("total")
    correct = pair.get("correct")
    if not isinstance(total, int) or total <= 0 or not isinstance(correct, int):
        return None
    return Fraction(correct, total)


def drop_exceeds(
    old: Mapping[str, Any] | None, new: Mapping[str, Any] | None, tolerance: float
) -> bool:
    """True when new EX is lower than old by more than ``tolerance``.

    Comparison uses exact fractions. ``tolerance`` is a non-negative drop in
    EX (0 means any drop). A missing side is not a regression.
    """
    old_f = ex_fraction(old)
    new_f = ex_fraction(new)
    if old_f is None or new_f is None:
        return False
    drop = old_f - new_f
    if drop <= 0:
        return False
    # ponytail: Fraction vs float; ceil the float onto a 9-decimal Fraction so
    # a drop of exactly the tolerance is not a regression. Upgrade: take
    # tolerance as a Fraction from the CLI.
    allowed = Fraction(math.floor(float(tolerance) * 1_000_000_000), 1_000_000_000)
    return drop > allowed


def public_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Ids, outcomes, and latency. No SQL, no rows, no question text."""
    keys = (
        "id",
        "dataset",
        "db_id",
        "arm",
        "outcome",
        "ex",
        "path",
        "t_ms",
        "contaminated",
        "ts_ex",
        "ts_ex_status",
        "ts_ex_reason",
    )
    return {key: record.get(key) for key in keys}


def _bucket(record: Mapping[str, Any]) -> str:
    if record.get("contaminated"):
        return "error"
    outcome = str(record.get("outcome") or "")
    path = str(record.get("path") or "")
    if outcome == "CORRECT" and path == "rule":
        return "rule_served"
    if outcome == "CORRECT":
        return "correct"
    if outcome == "WRONG":
        return "wrong"
    if outcome in {"ABSTAIN", "ASKBACK"}:
        return "abstain"
    return "error"


def summarize_records(
    records: Sequence[Mapping[str, Any]],
    *,
    expected: int | None = None,
) -> dict[str, Any]:
    """Per dataset+arm and per-database EX plus counts. Partial is INCOMPLETE."""
    latest: dict[tuple[str, str, str], dict[str, Any]] = {}
    order: list[tuple[str, str, str]] = []
    for raw in records:
        key = (
            str(raw.get("dataset") or ""),
            str(raw.get("arm") or "dms"),
            str(raw.get("id") or ""),
        )
        if key not in latest:
            order.append(key)
        latest[key] = dict(raw)
    rows = [latest[key] for key in order]
    n_total = len(rows)
    infra = sum(1 for row in rows if row.get("contaminated"))
    missing_db = any(row.get("reason") == "db_missing" for row in rows)
    incomplete = infra > 0 or missing_db or (expected is not None and n_total != expected)

    by_dataset_arm: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_dataset_arm[(str(row.get("dataset") or ""), str(row.get("arm") or ""))].append(row)

    datasets: list[dict[str, Any]] = []
    for name, arm in sorted(by_dataset_arm):
        datasets.append(_group_summary(name, by_dataset_arm[(name, arm)], arm=arm))

    times = [
        float(row["t_ms"])
        for row in rows
        if isinstance(row.get("t_ms"), (int, float)) and not isinstance(row.get("t_ms"), bool)
    ]
    status = "INCOMPLETE" if incomplete else "COMPLETE"
    if n_total == 0:
        status = "INCOMPLETE"
    return {
        "status": status,
        "n_total": n_total,
        "infra_unscored": infra,
        "p50_ms": nearest_rank(times, 50),
        "p95_ms": nearest_rank(times, 95),
        "datasets": datasets,
        "cases": [public_record(row) for row in rows],
    }


def _group_summary(
    name: str, rows: Sequence[Mapping[str, Any]], *, arm: str = ""
) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    official = 0
    by_db: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    times: list[float] = []
    for row in rows:
        counts[_bucket(row)] += 1
        if row.get("ex") == 1:
            official += 1
        by_db[str(row.get("db_id") or "")].append(row)
        if isinstance(row.get("t_ms"), (int, float)) and not isinstance(row.get("t_ms"), bool):
            times.append(float(row["t_ms"]))
    databases = []
    for db_id in sorted(by_db):
        db_rows = by_db[db_id]
        db_counts: Counter[str] = Counter(_bucket(row) for row in db_rows)
        db_official = sum(1 for row in db_rows if row.get("ex") == 1)
        databases.append(
            {
                "db_id": db_id,
                "ex": ex_pair(db_official, len(db_rows)),
                "correct": db_counts["correct"],
                "wrong": db_counts["wrong"],
                "abstain": db_counts["abstain"],
                "rule_served": db_counts["rule_served"],
                "error": db_counts["error"],
                "n": len(db_rows),
            }
        )
    return {
        "id": name,
        "arm": arm,
        "ex": ex_pair(official, len(rows)),
        "correct": counts["correct"],
        "wrong": counts["wrong"],
        "abstain": counts["abstain"],
        "rule_served": counts["rule_served"],
        "error": counts["error"],
        "n": len(rows),
        "p50_ms": nearest_rank(times, 50),
        "p95_ms": nearest_rank(times, 95),
        "databases": databases,
    }


def _delta_key(row: Mapping[str, Any]) -> str:
    name = str(row.get("id") or "")
    arm = str(row.get("arm") or "")
    return f"{name}:{arm}" if arm else name


def delta_and_regression(
    current: Sequence[Mapping[str, Any]],
    baseline: Sequence[Mapping[str, Any]] | None,
    tolerance: float,
) -> tuple[list[dict[str, Any]], bool]:
    """Per dataset+arm EX delta. ``regressed`` is true when any row drops too far."""
    old_by_key: dict[str, Mapping[str, Any]] = {}
    old_by_id: dict[str, Mapping[str, Any]] = {}
    for row in baseline or []:
        name = str(row.get("id") or "")
        if not name:
            continue
        old_by_id.setdefault(name, row)
        old_by_key[_delta_key(row)] = row
    deltas: list[dict[str, Any]] = []
    regressed = False
    for row in current:
        name = str(row.get("id") or "")
        arm = str(row.get("arm") or "")
        prev = old_by_key.get(_delta_key(row))
        if prev is None and arm in {"", "stub"}:
            prev = old_by_id.get(name)
        drop = drop_exceeds(prev.get("ex") if prev else None, row.get("ex"), tolerance)
        if drop:
            regressed = True
        deltas.append(
            {
                "id": name,
                "arm": arm,
                "ex": row.get("ex"),
                "baseline_ex": prev.get("ex") if prev else None,
                "drop": drop,
            }
        )
    return deltas, regressed


def load_baseline(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.is_file():
        return None
    parsed = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        return None
    return parsed


def build_scoreboard(
    *,
    mode: str,
    label: str,
    records: Sequence[Mapping[str, Any]],
    expected: int | None,
    baseline: Mapping[str, Any] | None,
    tolerance: float,
    pin: str,
    not_run: Sequence[Mapping[str, str]] | None = None,
    reason: str = "",
) -> dict[str, Any]:
    summary = summarize_records(records, expected=expected)
    absent = [dict(row) for row in (not_run or [])]
    if absent and not records:
        summary["status"] = "not_run"
    elif absent:
        summary["status"] = "INCOMPLETE"
    if reason and summary["status"] == "COMPLETE":
        pass
    elif reason and summary["status"] != "not_run":
        summary["status"] = "INCOMPLETE"
    deltas, regressed = delta_and_regression(
        summary["datasets"],
        list(baseline.get("datasets") or []) if baseline else None,
        tolerance,
    )
    body: dict[str, Any] = {
        "mode": mode,
        "label": label,
        "commit": head_sha(),
        "timestamp": utc_now(),
        "dms_version": dms_version(),
        "pin": pin or dms_version(),
        "tolerance": float(tolerance),
        "status": summary["status"],
        "reason": reason,
        "n_total": summary["n_total"],
        "infra_unscored": summary["infra_unscored"],
        "p50_ms": summary["p50_ms"],
        "p95_ms": summary["p95_ms"],
        "datasets": summary["datasets"],
        "delta": deltas,
        "regressed": regressed,
        "not_run": absent,
        "cases": summary["cases"],
        "not_pass": True,
        "pass": False,
    }
    if mode == "offline":
        body["label"] = label or OFFLINE_LABEL
    return body


def render_md(board: Mapping[str, Any]) -> str:
    """Public markdown. No gold SQL, no rows, no predicted SQL, no questions."""
    lines = [
        "# Cold-start scoreboard",
        "",
        f"mode: {board.get('mode')}",
        f"label: {board.get('label')}",
        f"commit: {board.get('commit') or 'unknown'}",
        f"timestamp: {board.get('timestamp')}",
        f"dms_version: {board.get('dms_version') or 'unknown'}",
        f"pin: {board.get('pin') or 'unset'}",
        "grader: scripts/bench/bird/ex.py calculate_ex + scripts/fde/eval_pack.py grade_rows",
        "EX is correct/total. Never rounded up. Not PASS.",
        "",
        f"status: {board.get('status')}",
    ]
    if board.get("reason"):
        lines.append(f"reason: {board['reason']}")
    if board.get("mode") == "offline":
        lines.append("Offline stub, not an accuracy score.")
    lines.append(f"n_total: {board.get('n_total')}")
    lines.append(f"infra_unscored: {board.get('infra_unscored')}")
    p50 = board.get("p50_ms")
    p95 = board.get("p95_ms")
    p50_s = "n/a" if p50 is None else f"{p50:.3f}"
    p95_s = "n/a" if p95 is None else f"{p95:.3f}"
    lines.append(f"p50_ms: {p50_s}")
    lines.append(f"p95_ms: {p95_s}")
    lines.append(f"regressed: {str(bool(board.get('regressed'))).lower()}")
    lines.append("")
    lines.append(
        "| dataset | arm | EX | correct | wrong | abstain | rule-served | error | p50 ms | p95 ms |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in board.get("datasets") or []:
        p50_cell = "n/a" if row.get("p50_ms") is None else f"{row['p50_ms']:.3f}"
        p95_cell = "n/a" if row.get("p95_ms") is None else f"{row['p95_ms']:.3f}"
        lines.append(
            "| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                row.get("id"),
                row.get("arm") or "",
                format_ex(row.get("ex")),
                row.get("correct"),
                row.get("wrong"),
                row.get("abstain"),
                row.get("rule_served"),
                row.get("error"),
                p50_cell,
                p95_cell,
            )
        )
    lines.append("")
    lines.append("Per database")
    lines.append("")
    lines.append("| dataset | arm | db | EX | correct | wrong | abstain | rule-served | error |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in board.get("datasets") or []:
        for db in row.get("databases") or []:
            lines.append(
                "| {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                    row.get("id"),
                    row.get("arm") or "",
                    db.get("db_id"),
                    format_ex(db.get("ex")),
                    db.get("correct"),
                    db.get("wrong"),
                    db.get("abstain"),
                    db.get("rule_served"),
                    db.get("error"),
                )
            )
    if board.get("delta"):
        lines.append("")
        lines.append("Delta vs baseline")
        lines.append("")
        lines.append("| dataset | arm | EX | baseline EX | drop |")
        lines.append("| --- | --- | --- | --- | --- |")
        for row in board["delta"]:
            lines.append(
                f"| {row.get('id')} | {row.get('arm') or ''} | {format_ex(row.get('ex'))} | "
                f"{format_ex(row.get('baseline_ex'))} | {str(bool(row.get('drop'))).lower()} |"
            )
    absent = board.get("not_run") or []
    if absent:
        lines.append("")
        lines.append("Not run")
        lines.append("")
        for row in absent:
            lines.append(f"- {row.get('dataset') or row.get('arm')}: {row.get('reason')}")
    lines.append("")
    return "\n".join(lines) + "\n"


def write_outputs(directory: Path, board: Mapping[str, Any]) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / "scoreboard.json"
    md_path = directory / "scoreboard.md"
    json_path.write_text(json.dumps(board, indent=1) + "\n", encoding="utf-8")
    md_path.write_text(render_md(board), encoding="utf-8")
    return json_path, md_path

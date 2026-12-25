"""Score the plain path and the existing pipeline on the same gold rows.

Offline is the default: join captured JSONL on ``id``. A match is execution
equality on result sets, column order ignored, NULL equal to NULL.
``--live`` is for the founder or Lead. It reads a local gold file and does
not download BIRD. CI runs ``--self-check`` only.

No per-run dollar cap is set, and the OpenVault daily cap is not read or
written.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


def norm_cell(value: Any) -> tuple[Any, ...]:
    """One cell. Numbers compare as Decimal. Blank and NULL are the same."""
    if value is None:
        return ("z",)
    if isinstance(value, str) and not value.strip():
        return ("z",)
    if isinstance(value, bool):
        return ("n", Decimal(int(value)))
    if isinstance(value, (int, float, Decimal)):
        if isinstance(value, float) and value != value:
            return ("s", "nan")
        return ("n", Decimal(str(value)))
    if isinstance(value, str):
        raw = value.strip().replace(",", "")
        try:
            number = Decimal(raw)
        except InvalidOperation:
            return ("s", value.strip())
        return ("n", number)
    return ("s", str(value))


def row_key(row: Any) -> tuple[tuple[Any, ...], ...]:
    """Column-order-insensitive key. Duplicate cells still count."""
    if isinstance(row, Mapping):
        cells = list(row.values())
    elif isinstance(row, (list, tuple)):
        cells = list(row)
    else:
        cells = [row]
    return tuple(sorted(norm_cell(cell) for cell in cells))


def execution_match(predicted: Sequence[Any], gold: Sequence[Any]) -> bool:
    """True when the two result sets are the same multiset of rows."""
    return Counter(row_key(row) for row in predicted) == Counter(row_key(row) for row in gold)


def classify(predicted: Mapping[str, Any], gold: Mapping[str, Any]) -> str:
    """correct, wrong, or abstain. An ask-back is an abstain."""
    if predicted.get("abstained") is True or predicted.get("ask_back") is True:
        return "abstain"
    got = predicted.get("rows") if isinstance(predicted.get("rows"), list) else []
    expected = gold.get("rows") if isinstance(gold.get("rows"), list) else []
    if execution_match(got, expected):
        return "correct"
    return "wrong"


def _p50(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return float(statistics.median(values))


def score_arm(
    gold: Sequence[Mapping[str, Any]], predicted: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Counts, summed cost and p50 latency for one arm."""
    by_id = {str(row.get("id")): row for row in predicted}
    counts = {"correct": 0, "wrong": 0, "abstain": 0}
    cost = 0.0
    latency: list[float] = []
    for row in gold:
        item = by_id.get(str(row.get("id")))
        if item is None:
            counts["abstain"] += 1
            continue
        counts[classify(item, row)] += 1
        raw_cost = item.get("cost_usd")
        if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool):
            cost += float(raw_cost)
        raw_ms = item.get("latency_ms")
        if isinstance(raw_ms, (int, float)) and not isinstance(raw_ms, bool):
            latency.append(float(raw_ms))
    return {
        "correct": counts["correct"],
        "wrong": counts["wrong"],
        "abstain": counts["abstain"],
        "cost_usd": cost,
        "p50_ms": _p50(latency),
        "n": len(gold),
    }


def format_arm(name: str, report: Mapping[str, Any]) -> str:
    p50 = report.get("p50_ms")
    shown = "na" if p50 is None else f"{float(p50):.1f}"
    return (
        f"{name} correct={report['correct']} wrong={report['wrong']} "
        f"abstain={report['abstain']} cost_usd={float(report['cost_usd']):.4f} "
        f"p50_ms={shown}"
    )


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            item = json.loads(line)
            if isinstance(item, dict):
                rows.append(item)
    return rows


def grade_files(gold: Path, plain: Path, pipeline: Path) -> dict[str, Any]:
    gold_rows = load_jsonl(gold)
    return {
        "plain": score_arm(gold_rows, load_jsonl(plain)),
        "pipeline": score_arm(gold_rows, load_jsonl(pipeline)),
    }


def self_check() -> int:
    """Three captured rows. No database, no model, no network."""
    gold = [
        {"id": "order", "rows": [{"b": "x", "a": 1}]},
        {"id": "miss", "rows": [{"n": 3}]},
        {"id": "none", "rows": [{"n": 1}]},
    ]
    plain = [
        {
            "id": "order",
            "rows": [{"a": 1, "b": "x"}],
            "abstained": False,
            "cost_usd": 1,
            "latency_ms": 10,
        },
        {"id": "miss", "rows": [{"n": 4}], "abstained": False, "cost_usd": 2, "latency_ms": 30},
        {"id": "none", "abstained": True, "rows": [], "cost_usd": 0, "latency_ms": 20},
    ]
    pipeline = [
        {"id": "order", "rows": [[1, "x"]], "cost_usd": 0.05, "latency_ms": 40},
        {"id": "miss", "rows": [{"n": 3}], "cost_usd": 0.05, "latency_ms": 60},
        {"id": "none", "ask_back": True, "rows": [], "cost_usd": 0, "latency_ms": 50},
    ]
    plain_report = score_arm(gold, plain)
    pipe_report = score_arm(gold, pipeline)
    assert plain_report == {
        "correct": 1,
        "wrong": 1,
        "abstain": 1,
        "cost_usd": 3.0,
        "p50_ms": 20.0,
        "n": 3,
    }
    assert pipe_report["correct"] == 2 and pipe_report["wrong"] == 0 and pipe_report["abstain"] == 1
    assert execution_match([{"a": 1, "b": None}], [{"b": None, "a": 1.0}])
    assert not execution_match([{"a": 1}], [{"a": 1, "b": 2}])
    assert execution_match([], [])
    print(format_arm("plain", plain_report))
    print(format_arm("pipeline", pipe_report))
    print("self-check ok")
    return 0


def _gold_rows(db: Path, sql: str) -> list[dict[str, Any]]:
    from dms_executor.plain_path import _check, _execute

    why, _cited = _check(
        sql, "sqlite" if db.suffix in {".sqlite", ".db", ".sqlite3"} else "duckdb", set()
    )
    # Gold is the founder's file. An empty grant set would refuse every table,
    # so the check here only rejects a write. Granted names are not known yet.
    if why and not why.startswith("ungranted"):
        raise ValueError(why)
    result, err = _execute(
        db, "sqlite" if db.suffix in {".sqlite", ".db", ".sqlite3"} else "duckdb", sql
    )
    if err or result is None:
        raise ValueError(err or "gold_failed")
    return list(result["rows"])


def live(db: Path, gold_path: Path, dms_url: str) -> int:
    """Run the plain arm on a local database. The pipeline arm needs --dms-url.

    The founder or Lead runs this. It does not download a dataset and it does
    not set a spend cap.
    """
    from dms_executor.plain_path import run_plain

    gold_in = load_jsonl(gold_path)
    gold_scored: list[dict[str, Any]] = []
    plain_scored: list[dict[str, Any]] = []
    for row in gold_in:
        sql = str(row.get("gold_sql") or "")
        question = str(row.get("question") or "")
        expected = _gold_rows(db, sql) if sql else list(row.get("rows") or [])
        gold_scored.append({"id": row.get("id"), "rows": expected})
        result = run_plain(
            question,
            warehouse=db,
            grantable=set(row.get("grantable") or []),
            dialect=str(row.get("dialect") or ""),
        )
        plain_scored.append(
            {
                "id": row.get("id"),
                "rows": result.get("rows"),
                "abstained": result.get("abstained"),
                "ask_back": result.get("ask_back"),
                "cost_usd": result.get("cost_usd"),
                "latency_ms": result.get("latency_ms"),
            }
        )
    print(format_arm("plain", score_arm(gold_scored, plain_scored)))
    if not dms_url:
        print("pipeline not_run: pass --dms-url for the existing ask path")
        return 0
    import httpx

    pipe_scored = []
    for row in gold_in:
        body = {"question": row.get("question") or "", "space_id": row.get("space_id")}
        response = httpx.post(dms_url.rstrip("/") + "/v1/chat/ask", json=body, timeout=120)
        payload = response.json()
        pipe_scored.append(
            {
                "id": row.get("id"),
                "rows": payload.get("rows") if isinstance(payload, dict) else [],
                "abstained": payload.get("abstained") if isinstance(payload, dict) else True,
                "cost_usd": 0,
                "latency_ms": 0,
            }
        )
    print(format_arm("pipeline", score_arm(gold_scored, pipe_scored)))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--gold", type=Path)
    parser.add_argument("--plain", type=Path)
    parser.add_argument("--pipeline", type=Path)
    parser.add_argument("--db", type=Path)
    parser.add_argument("--dms-url", default="")
    args = parser.parse_args(argv)
    if args.self_check:
        return self_check()
    if args.live:
        if args.db is None or args.gold is None:
            raise SystemExit("plain_vs_pipeline: --live needs --db and --gold")
        return live(args.db, args.gold, args.dms_url)
    if not (args.gold and args.plain and args.pipeline):
        raise SystemExit("plain_vs_pipeline: pass --gold --plain --pipeline, or --self-check")
    report = grade_files(args.gold, args.plain, args.pipeline)
    print(format_arm("plain", report["plain"]))
    print(format_arm("pipeline", report["pipeline"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())

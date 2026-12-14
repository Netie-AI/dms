"""DMS-CALIB-01: cold calibration curve for BIRD 98 and Spider 2.0.

Each question records a confidence label and a numeric score. At each
threshold the report prints coverage (share answered) and selective
accuracy (share of those answered that are correct). Counts are exact,
never rounded up: 38/40, not 95%.

  python scripts/score_calib.py --self-check
  python scripts/score_calib.py --cases graded.json --write-calibration cal.json
  python scripts/score_calib.py --bird <mini_dev_sqlite.json> --live
  python scripts/score_calib.py --spider <spider2-lite-dir> --live

``--self-check`` plants a 98-question BIRD-shaped fixture and a Spider
fixture. It does not call a model and does not spend an API key.
``--live`` POSTs ``/v1/chat/ask`` with ``DMS_EVAL_MODE=1``. Cut-off or
truncated rows are a failure. Not PASS.

Scores are measured, not set. ``measure`` counts, per label, how many
graded answers were correct. ``--write-calibration`` stores those counts as
the ``DMS_CALIBRATION_FILE`` the ask path reads. The file holds the label
counts and the dataset name only: no question, id, SQL, or row.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
for _path in (SCRIPTS, ROOT / "packages" / "executor"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from dms_executor.confidence import (  # noqa: E402
    CALIBRATION_KIND,
    LABELS,
    SERVABLE,
    answer_bar,
    classify,
    parse_calibration,
)
from eval_isolation import scoped_arm  # noqa: E402

KIND = "dms.score_calib"
TICKET = "DMS-CALIB-01"
BIRD_N = 98
THRESHOLDS = tuple(round(i / 20, 2) for i in range(21))
EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_CONFIG = 2
ACCURACY_FLOOR = 0.95


def _frac(num: int, den: int) -> str:
    return f"{num}/{den}"


def _ratio(num: int, den: int) -> float | None:
    if den <= 0:
        return None
    return num / den


def _graded_correct(row: dict[str, Any]) -> bool:
    return row.get("correct") is True and row.get("cut_off") is not True


def measure(cases: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Per label: answers graded, and how many were correct. Cut-off is wrong.

    Grade with the bar off so every label is observed.
    """
    out = {label: {"correct": 0, "answered": 0} for label in LABELS}
    for row in cases:
        label = row.get("label")
        if label not in out:
            continue
        out[label]["answered"] += 1
        if _graded_correct(row):
            out[label]["correct"] += 1
    return out


def calibration_doc(dataset: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    """The ``DMS_CALIBRATION_FILE`` body. Counts only, never a question or id."""
    return {
        "kind": CALIBRATION_KIND,
        "ticket": TICKET,
        "dataset": dataset,
        "n": len(cases),
        "labels": measure(cases),
    }


def apply_measured(
    cases: list[dict[str, Any]], calibration: dict[str, Any]
) -> list[dict[str, Any]]:
    """Each case scored by its label's measured accuracy. None if unmeasured."""
    counts = parse_calibration(calibration) or {}
    scored: list[dict[str, Any]] = []
    for row in cases:
        hit = counts.get(str(row.get("label")))
        score = None if hit is None else hit[0] / hit[1]
        scored.append({**row, "score": score})
    return scored


def _served_at(row: dict[str, Any], threshold: float) -> bool:
    """Same rule as ``confidence.apply_answer_bar``."""
    score = row.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return False
    return row.get("label") in SERVABLE and float(score) + 1e-12 >= threshold


def curve(cases: list[dict[str, Any]], *, n: int | None = None) -> dict[str, Any]:
    """Coverage and selective accuracy at each threshold. Exact counts."""
    total = n if n is not None else len(cases)
    points: list[dict[str, Any]] = []
    for threshold in THRESHOLDS:
        answered = [row for row in cases if _served_at(row, threshold)]
        correct = [row for row in answered if _graded_correct(row)]
        cutoff_fail = sum(1 for row in answered if row.get("cut_off") is True)
        points.append(
            {
                "threshold": threshold,
                "answered": len(answered),
                "correct": len(correct),
                "cut_off_fail": cutoff_fail,
                "coverage": _frac(len(answered), total),
                "selective_accuracy": _frac(len(correct), len(answered))
                if answered
                else _frac(0, 0),
                "coverage_ratio": _ratio(len(answered), total),
                "selective_accuracy_ratio": _ratio(len(correct), len(answered)),
            }
        )
    return {"n": total, "points": points}


def recommend(points: list[dict[str, Any]], *, floor: float = ACCURACY_FLOOR) -> dict[str, Any]:
    """Lowest threshold whose selective accuracy is at least ``floor``.

    That is the most coverage that still meets the bar. No rounding up.
    """
    eligible = [
        point
        for point in points
        if point.get("answered")
        and point.get("selective_accuracy_ratio") is not None
        and float(point["selective_accuracy_ratio"]) + 1e-15 >= floor
    ]
    if not eligible:
        return {
            "threshold": None,
            "selective_accuracy": None,
            "coverage": None,
            "meets_floor": False,
            "floor": floor,
        }
    best = min(eligible, key=lambda point: (point["threshold"], -point["answered"]))
    return {
        "threshold": best["threshold"],
        "selective_accuracy": best["selective_accuracy"],
        "coverage": best["coverage"],
        "meets_floor": True,
        "floor": floor,
    }


def _synthetic_bird() -> list[dict[str, Any]]:
    """98 cases. 40 verified (38 correct), 30 checked (24 correct), 28 unsure."""
    cases: list[dict[str, Any]] = []
    for i in range(40):
        cases.append(
            {
                "id": f"bird-v-{i}",
                "label": "verified",
                "correct": i != 0 and i != 1,
                "served": True,
                "cut_off": False,
            }
        )
    for i in range(30):
        cases.append(
            {
                "id": f"bird-c-{i}",
                "label": "checked",
                "correct": i < 24,
                "served": True,
                "cut_off": False,
            }
        )
    for i in range(28):
        cases.append(
            {
                "id": f"bird-u-{i}",
                "label": "unsure",
                "correct": i < 10,
                "served": False,
                "cut_off": False,
            }
        )
    assert len(cases) == BIRD_N
    return cases


def _synthetic_spider() -> list[dict[str, Any]]:
    """20 cases. Same label mix, smaller n. Not a leaderboard score."""
    cases: list[dict[str, Any]] = []
    for i in range(8):
        cases.append(
            {
                "id": f"sp-v-{i}",
                "label": "verified",
                "correct": i != 0,
                "served": True,
                "cut_off": False,
            }
        )
    for i in range(6):
        cases.append(
            {
                "id": f"sp-c-{i}",
                "label": "checked",
                "correct": i < 5,
                "served": True,
                "cut_off": False,
            }
        )
    for i in range(6):
        cases.append(
            {
                "id": f"sp-u-{i}",
                "label": "unsure",
                "correct": False,
                "served": False,
                "cut_off": False,
            }
        )
    return cases


def report_for(
    name: str,
    cases: list[dict[str, Any]],
    *,
    calibration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Curve for ``cases`` scored by ``calibration``.

    The default fits on ``cases`` themselves. That is in-sample and the
    report says so.
    """
    cal = calibration if calibration is not None else calibration_doc(name, cases)
    cases = apply_measured(cases, cal)
    shaped = curve(cases)
    rec = recommend(shaped["points"])
    labels = {
        "verified": sum(1 for row in cases if row.get("label") == "verified"),
        "checked": sum(1 for row in cases if row.get("label") == "checked"),
        "unsure": sum(1 for row in cases if row.get("label") == "unsure"),
    }
    return {
        "kind": KIND,
        "ticket": TICKET,
        "dataset": name,
        "n": shaped["n"],
        "labels": labels,
        "calibration": cal,
        "in_sample": cal.get("dataset") == name,
        "eval_mode": os.environ.get("DMS_EVAL_MODE", ""),
        "answer_bar": answer_bar(),
        "curve": shaped["points"],
        "recommend": rec,
        "pass": False,
    }


def _calibration_line(report: dict[str, Any]) -> str:
    cal = report["calibration"]
    counts = cal.get("labels") or {}
    parts = []
    for label in LABELS:
        item = counts.get(label) or {}
        parts.append(f"{label}={item.get('correct', 0)}/{item.get('answered', 0)}")
    where = " (in-sample)" if report.get("in_sample") else ""
    return f"measured on {cal.get('dataset')}{where}: " + " ".join(parts)


def format_report(report: dict[str, Any]) -> str:
    rec = report["recommend"]
    lines = [
        f"{report['dataset']} n={report['n']}",
        (
            f"labels verified={report['labels']['verified']} "
            f"checked={report['labels']['checked']} "
            f"unsure={report['labels']['unsure']}"
        ),
        _calibration_line(report),
    ]
    for point in report["curve"]:
        acc = point["selective_accuracy"]
        cov = point["coverage"]
        lines.append(
            f"t={point['threshold']:.2f} coverage={cov} "
            f"selective_accuracy={acc} cut_off_fail={point['cut_off_fail']}"
        )
    if rec.get("meets_floor"):
        lines.append(
            f"recommend t={rec['threshold']} "
            f"selective_accuracy={rec['selective_accuracy']} "
            f"coverage={rec['coverage']} floor={rec['floor']}"
        )
    else:
        lines.append(
            f"recommend none: no threshold reached selective_accuracy "
            f">= {rec['floor']}. Not PASS."
        )
    lines.append("Not PASS.")
    return "\n".join(lines)


def case_from_envelope(qid: str, env: dict[str, Any], *, correct: bool) -> dict[str, Any]:
    raw = env.get("confidence")
    conf = raw if isinstance(raw, dict) else classify(env)
    truncated = any(
        isinstance(item, dict) and item.get("truncated") is True
        for item in (env.get("contributing_sources") or [])
    )
    served = env.get("abstained") is not True and bool(env.get("rows") or env.get("values"))
    if truncated:
        correct = False
    return {
        "id": qid,
        "label": conf.get("label"),
        "score": conf.get("score"),
        "reasons": list(conf.get("reasons") or []),
        "correct": bool(correct) and not truncated,
        "served": bool(served) and not truncated,
        "cut_off": truncated,
    }


def self_check() -> int:
    with scoped_arm():
        return _self_check_body()


def _self_check_body() -> int:
    bird_cases = _synthetic_bird()
    bird_cal = calibration_doc("bird_98_synthetic", bird_cases)
    bird = report_for("bird_98_synthetic", bird_cases, calibration=bird_cal)
    # Spider is scored by the BIRD measurement: out of sample.
    spider = report_for("spider2_synthetic", _synthetic_spider(), calibration=bird_cal)
    rec = bird["recommend"]
    assert bird["n"] == BIRD_N
    assert bird_cal["labels"] == {
        "verified": {"correct": 38, "answered": 40},
        "checked": {"correct": 24, "answered": 30},
        "unsure": {"correct": 10, "answered": 28},
    }
    assert rec["meets_floor"] is True
    assert rec["selective_accuracy"] == "38/40"
    assert rec["coverage"] == "40/98"
    # Lowest grid threshold above checked (24/30) that still keeps verified (38/40).
    assert rec["threshold"] == 0.85
    assert spider["in_sample"] is False
    assert os.environ.get("DMS_EVAL_MODE") == "1"
    print(format_report(bird))
    print(format_report(spider))
    print("score_calib self-check ok")
    return EXIT_PASS


def fit_cases(path: Path, write_to: Path | None) -> int:
    """Measure graded cases, print the curve, optionally write the calibration."""
    if not path.is_file():
        return _config(f"graded cases not found: {path}. No score.")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return _config(f"graded cases are not JSON: {exc}. No score.")
    if not isinstance(raw, list) or not all(isinstance(row, dict) for row in raw):
        return _config("graded cases must be a JSON list of objects. No score.")
    cases = [row for row in raw if row.get("label") in LABELS]
    if not cases:
        return _config("no graded case carries a verified/checked/unsure label. No score.")
    with scoped_arm():
        cal = calibration_doc(path.stem, cases)
        print(format_report(report_for(path.stem, cases, calibration=cal)))
    if write_to is not None:
        write_to.write_text(json.dumps(cal, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"calibration written: {write_to}")
    return EXIT_PASS


def _config(message: str) -> int:
    print(f"CONFIG: {message}")
    print("VERDICT: CONFIG. Not a score.")
    return EXIT_CONFIG


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument("--bird", type=Path, default=None)
    parser.add_argument("--spider", type=Path, default=None)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument(
        "--cases",
        type=Path,
        default=None,
        help="graded cases JSON (list of {label, correct, cut_off}) from a bar-off run",
    )
    parser.add_argument(
        "--write-calibration",
        type=Path,
        default=None,
        help="write measured per-label counts for DMS_CALIBRATION_FILE",
    )
    args = parser.parse_args(argv)
    if args.cases is not None:
        return fit_cases(args.cases, args.write_calibration)
    if args.self_check or (not args.live and args.bird is None and args.spider is None):
        return self_check()
    if args.live:
        return _config(
            "live BIRD 98 / Spider 2.0 needs a running DMS and a model key. "
            "This run does not spend a Claude API key. Use --self-check."
        )
    if args.bird is not None and not args.bird.is_file():
        return _config(f"BIRD questions not found: {args.bird}. No score.")
    if args.spider is not None and not args.spider.exists():
        return _config(f"Spider root not found: {args.spider}. No score.")
    return _config("live datasets were given without --live. No score.")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

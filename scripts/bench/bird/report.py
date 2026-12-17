"""Full Mini-Dev report: pinned release, per-database and per-difficulty EX.

EX is the official one (``bench.bird.ex.calculate_ex``, set of row tuples)
decided per record by ``bench.bird.score``. Every id in the question file is
a row of the denominator, so a run that is still going reports ``ran`` out of
the 500 and shows the rest as ``pending``. The report stores ids, counts and
hashes. It stores no question text, SQL, or rows.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from bench.bird.corpus import db_id_of, question_id
from bench.bird.score import OUTCOMES, latest_by_id, report

DIFFICULTIES = ("simple", "moderate", "challenging")

# sha256 of the question file as published. A file not listed here is
# reported as ``unknown``; the hash is still pinned in the report.
KNOWN_RELEASES: dict[str, dict[str, str]] = {
    "4ba5fa8de55856222f484d380d2ba872b380bf79d825de70478e2120cb0fc43b": {
        "release": "2024-06 official zip (minidev.zip, Last-Modified 2024-06-20), "
        "mini_dev_sqlite.json; repeats ids 137 and 138",
        "version": "2024-06",
        "date": "2024-06-20",
    },
    "926af2a0d1b47e5d0d15a7aa8a34d4721007f4550a881555b6a89496b54a2606": {
        "release": (
            "2026-10-28 update (HF data/mini_dev_sqlite.jsonl, "
            "revision colleague_review_fixes_20261025)"
        ),
        "version": "2026-update",
        "date": "2026-10-28",
    },
    "88ceb0710163cae46a256ecea8f0a8c98286599530b60587fda5c3cfe57d45d2": {
        "release": "2025-07-04 archive (HF archive/bird_mini_dev_2025-07-04)",
        "version": "2025-07-04",
        "date": "2025-07-04",
    },
}


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def release_pin(questions_path: Path, questions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    sha = file_sha256(questions_path)
    known = KNOWN_RELEASES.get(sha, {})
    return {
        "file": questions_path.name,
        "sha256": sha,
        "n_questions": len(questions),
        "n_databases": len({db_id_of(q) for q in questions} - {""}),
        "release": known.get("release", "unknown (hash not in KNOWN_RELEASES)"),
        "version": known.get("version", "unknown"),
        "date": known.get("date", "unknown"),
    }


def difficulty_of(row: Mapping[str, Any]) -> str:
    raw = str(row.get("difficulty") or "").strip().lower()
    return raw if raw in DIFFICULTIES else "unknown"


def _slice(rows: Sequence[Mapping[str, Any]], n_questions: int) -> dict[str, Any]:
    """``n_questions`` ids belong to the slice; ``rows`` are the ones with a record."""
    counts: Counter[str] = Counter()
    infra = 0
    for row in rows:
        if row.get("contaminated"):
            infra += 1
            continue
        counts[str(row.get("outcome") or "")] += 1
    correct = counts["CORRECT"]
    ran = len(rows)
    return {
        "n": n_questions,
        "ran": ran,
        "pending": n_questions - ran,
        "infra_unscored": infra,
        "outcomes": {name: int(counts.get(name, 0)) for name in OUTCOMES},
        "correct": correct,
        "correct_norm": sum(1 for r in rows if not r.get("contaminated") and r.get("ex_norm") == 1),
        "ex_of_ran": None if ran == 0 else round(correct / ran, 4),
        "ex_of_all": None if n_questions == 0 else round(correct / n_questions, 4),
    }


def build_report(
    records: Sequence[Mapping[str, Any]],
    questions: Sequence[Mapping[str, Any]],
    pin: Mapping[str, Any],
    *,
    arm: str = "",
    evidence: bool | None = None,
) -> dict[str, Any]:
    latest = {str(r.get("id")): r for r in latest_by_id(records)}
    wanted = {question_id(q): q for q in questions}
    by_db: dict[str, list[str]] = {}
    by_diff: dict[str, list[str]] = {}
    for qid, q in wanted.items():
        by_db.setdefault(db_id_of(q), []).append(qid)
        by_diff.setdefault(difficulty_of(q), []).append(qid)

    def group(ids: Sequence[str]) -> dict[str, Any]:
        return _slice([latest[i] for i in ids if i in latest], len(ids))

    in_scope = [latest[i] for i in wanted if i in latest]
    overall = _slice(in_scope, len(wanted))
    overall["status"] = (
        "COMPLETE"
        if overall["pending"] == 0 and overall["infra_unscored"] == 0
        else "INCOMPLETE"
    )
    extra_ids = sorted(set(latest) - set(wanted))
    return {
        "kind": "dms.bird_minidev_report",
        "release": dict(pin),
        "arm": arm,
        "evidence": evidence,
        "ex_definition": "official Mini-Dev EX: set(predicted_rows) == set(gold_rows)",
        "overall": overall,
        "by_db_id": {k: group(v) for k, v in sorted(by_db.items())},
        "by_difficulty": {
            k: group(by_diff[k]) for k in (*DIFFICULTIES, "unknown") if k in by_diff
        },
        "retry_ids": sorted(
            (str(r.get("id")) for r in in_scope if r.get("contaminated")), key=_id_key
        ),
        "records_outside_question_file": len(extra_ids),
        "scored_summary": report(in_scope),
        "pass": False,
        "target": None,
    }


def _id_key(value: str) -> tuple[int, str]:
    return (0, f"{int(value):09d}") if value.isdigit() else (1, value)


def _pct(num: int, den: int) -> str:
    return "n/a" if den == 0 else f"{100.0 * num / den:.1f}%"


def _row(label: str, s: Mapping[str, Any]) -> str:
    o = s["outcomes"]
    return (
        f"| {label} | {s['n']} | {s['ran']} | {s['correct']} | "
        f"{_pct(s['correct'], s['ran'])} | {_pct(s['correct'], s['n'])} | "
        f"{o['WRONG']} | {o['ASKBACK']} | {o['ABSTAIN']} | {o['ERROR']} | {s['infra_unscored']} |"
    )


_HEAD = (
    "| {0} | n | ran | CORRECT | EX of ran | EX of all n | WRONG | ASKBACK "
    "| ABSTAIN | ERROR | infra |\n"
    "|---|---|---|---|---|---|---|---|---|---|---|"
)


def render_markdown(rep: Mapping[str, Any]) -> str:
    pin = rep["release"]
    ov = rep["overall"]
    lines = [
        "# BIRD Mini-Dev report",
        "",
        f"Status: **{ov['status']}** ({ov['ran']} of {ov['n']} questions run, "
        f"{ov['pending']} pending, {ov['infra_unscored']} infra-unscored). "
        "Not PASS. No target.",
        "",
        "## Pinned release",
        "",
        f"- file: `{pin['file']}`",
        f"- sha256: `{pin['sha256']}`",
        f"- release: {pin['release']} (version `{pin['version']}`, date {pin['date']})",
        f"- questions: {pin['n_questions']} over {pin['n_databases']} databases",
        f"- arm: {rep.get('arm') or 'n/a'}, evidence: {rep.get('evidence')}",
        f"- EX: {rep['ex_definition']}",
        "",
        "EX of ran = CORRECT / ran. EX of all n = CORRECT / n (pending counts as not correct). "
        "Compare with a published score only on the EX of all n over a COMPLETE run.",
        "",
        "## Overall",
        "",
        _HEAD.format("slice"),
        _row("all", ov),
        "",
        "## By difficulty",
        "",
        _HEAD.format("difficulty"),
    ]
    lines += [_row(k, v) for k, v in rep["by_difficulty"].items()]
    lines += ["", "## By database", "", _HEAD.format("db_id")]
    lines += [_row(k, v) for k, v in rep["by_db_id"].items()]
    retry = rep.get("retry_ids") or []
    if retry:
        lines += ["", f"Infra-unscored ids (retry on the next run): {', '.join(retry)}"]
    return "\n".join(lines) + "\n"


def write_reports(rep: Mapping[str, Any], json_path: Path, md_path: Path) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(rep, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(rep), encoding="utf-8")

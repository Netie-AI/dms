"""Pilot scorecard: ask a customer's own questions and write one Excel file.

    DMS_FDE_KIT=1 python scripts/fde/kit.py scorecard \\
        --dms https://dms.example --space SPACE_ID --questions questions.csv \\
        [--out scorecard.xlsx] [--token-env DMS_API_TOKEN] [--limit N] [--retry-errors]

Every question goes to ``POST {dms}/v1/chat/ask`` with ``{question, space_id}``,
the same route the chat screen uses. No session is sent, so one answer never
leans on another. The envelope is graded by ``eval_pack.grade_envelope``, the
grader the K5 accuracy kit uses, then put in one of four outcomes:

* ``right``: a confident answer whose rows match the right answer, or a refusal
  or ask-back on a question the CSV marks ``should_refuse``;
* ``wrong``: a confident answer whose rows do not match, a confident answer to a
  ``should_refuse`` question, demo numbers, or an envelope that fails the DMS
  envelope checks (E1-E14), whatever its rows;
* ``refused``: DMS refused or asked back on a question that should be answered.
  A refusal is never ``right`` unless the CSV says the question should be refused;
* ``needs a person``: no right answer in the CSV, DMS gave no answer, or the
  right figure sits in a one-row answer next to other columns.

The CSV (UTF-8, Excel's BOM is fine) has a ``question`` column and, optionally,
``id``, ``right_answer``, ``should_refuse`` (yes/no) and ``ordered`` (yes/no).
``right_answer`` is one value (``1200``, ``1,200.50``, ``North``) or JSON rows
(``[["North", 1200], ["South", 900]]``; a flat JSON list is one value per row).

Stop and carry on: every answer is appended to ``<out>.progress.jsonl`` as soon
as it arrives. A rerun of the same command reads it and never asks a stored
question again. ``--retry-errors`` asks again only the questions DMS gave no
answer to. Grading happens when the file is written, so a right answer added
to the CSV later is graded on the next run without asking again.

Under 300 graded questions the file and the console show counts only, never a
percentage. The token is read from the env var named by ``--token-env`` and is
never written. Nothing here is tuned to a customer's names or tables.

Exit codes: 0 every question has an answer; 1 the file is written but some
questions are not asked yet or DMS gave no answer (rerun to carry on); 2 the
flag is off or the input is wrong (nothing is asked).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

_FDE = Path(__file__).resolve().parents[1]
if str(_FDE) not in sys.path:
    sys.path.insert(0, str(_FDE))

import report  # noqa: E402,F401  (puts packages/core on sys.path)

KIT, STAGE = "scorecard", "K12"
FLAG = "DMS_FDE_KIT"
EXIT_DONE, EXIT_PARTIAL, EXIT_CONFIG = 0, 1, 2
PERCENT_FROM = 300
PROGRESS_VERSION = 1

RIGHT, WRONG, REFUSED, NEEDS, NOT_ASKED = (
    "right",
    "wrong",
    "refused",
    "needs a person",
    "not asked yet",
)
OUTCOMES = (RIGHT, WRONG, REFUSED, NEEDS)

# The kit list shows these. The scorecard is a file, not a PASS/FAIL report.
CATALOGUE: tuple[tuple[str, str, str], ...] = (
    ("K12.01", "Questions CSV readable, ids unique, right answers parse", "high"),
    ("K12.02", "Every question asked once through POST /v1/chat/ask", "high"),
    ("K12.03", "Scorecard xlsx written (counts only under 300 questions)", "info"),
)

# Excel holds 32767 characters a cell. A part this long stays under it even
# after XML escaping makes every character six.
_PART = 5000
_TRUE = frozenset({"yes", "y", "true", "1"})
_FALSE = frozenset({"", "no", "n", "false", "0"})
_GROUPED = re.compile(r"[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_PLAIN = re.compile(r"[-+]?\d+(?:\.\d+)?")

# (url, json body, headers, timeout) -> (status code, JSON body or {}). 0 means no answer.
Poster = Callable[[str, dict[str, Any], dict[str, str], float], tuple[int, dict[str, Any]]]


class InputError(Exception):
    """A problem with the command or the CSV. Nothing has been asked."""


@dataclass(frozen=True)
class Question:
    number: int  # CSV data row, from 1
    key: str
    question: str
    right_answer: str
    gold: list[list[Any]] | None
    should_refuse: bool
    ordered: bool


# --------------------------------------------------------------------------- CSV


def _header(name: str) -> str:
    return re.sub(r"[\s-]+", "_", str(name or "").strip().lower())


def _yes_no(raw: str, column: str, row: int) -> bool:
    text = str(raw or "").strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise InputError(f"row {row}: {column} must be yes or no")


def parse_value(text: str) -> Any:
    """A number when the cell is plainly one, else the text with outer spaces removed."""
    value = text.strip()
    if _GROUPED.fullmatch(value):
        value = value.replace(",", "")
    if _PLAIN.fullmatch(value):
        return float(value) if "." in value else int(value)
    return value


def _json_cell(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip()
    return value


def parse_right_answer(raw: str, row: int) -> list[list[Any]] | None:
    """Gold rows for ``grade_envelope``, or None when the CSV gives no right answer."""
    text = str(raw or "").strip()
    if not text:
        return None
    if not text.startswith("["):
        return [[parse_value(text)]]
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise InputError(f"row {row}: right_answer starts with [ but is not JSON") from exc
    if not isinstance(data, list) or not data:
        raise InputError(f"row {row}: right_answer JSON must be a non-empty list")
    if all(isinstance(item, list) for item in data):
        return [[_json_cell(c) for c in item] for item in data]
    if any(isinstance(item, (list, dict)) for item in data):
        raise InputError(f"row {row}: right_answer JSON mixes rows and values")
    return [[_json_cell(item)] for item in data]


def load_questions(path: Path) -> list[Question]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f"{path.name}: cannot read it as UTF-8 text") from exc
    reader = csv.reader(text.splitlines())
    try:
        header = [_header(h) for h in next(reader)]
    except StopIteration as exc:
        raise InputError(f"{path.name}: the file is empty") from exc
    if "question" not in header:
        raise InputError(f"{path.name}: needs a column named question")
    if len(set(header)) != len(header):
        raise InputError(f"{path.name}: a column name is used twice")
    out: list[Question] = []
    seen: dict[str, int] = {}
    repeats: dict[str, int] = {}
    number = 0
    for cells in reader:
        if not any(str(c).strip() for c in cells):
            continue
        number += 1
        row = dict(zip(header, cells, strict=False))
        question = str(row.get("question") or "").strip()
        if not question:
            raise InputError(f"row {number}: question is empty")
        given = str(row.get("id") or "").strip()
        if given:
            key = given
        else:
            digest = hashlib.sha256(question.encode("utf-8")).hexdigest()[:12]
            repeats[digest] = repeats.get(digest, 0) + 1
            key = f"q-{digest}" + (f"-{repeats[digest]}" if repeats[digest] > 1 else "")
        if key in seen:
            raise InputError(f"row {number}: id {key!r} is also on row {seen[key]}")
        seen[key] = number
        right = str(row.get("right_answer") or "").strip()
        should_refuse = _yes_no(row.get("should_refuse", ""), "should_refuse", number)
        if should_refuse and right:
            raise InputError(f"row {number}: should_refuse is yes but a right_answer is given")
        out.append(
            Question(
                number=number,
                key=key,
                question=question,
                right_answer=right,
                gold=parse_right_answer(right, number),
                should_refuse=should_refuse,
                ordered=_yes_no(row.get("ordered", ""), "ordered", number),
            )
        )
    if not out:
        raise InputError(f"{path.name}: no questions")
    return out


# ---------------------------------------------------------------------- progress


def progress_path(out: Path) -> Path:
    return out.with_name(out.name + ".progress.jsonl")


def load_progress(path: Path) -> dict[str, dict[str, Any]]:
    """Stored answers by question key. A last line cut by a stop is ignored."""
    done: dict[str, dict[str, Any]] = {}
    if not path.is_file():
        return done
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and isinstance(rec.get("key"), str):
            done[rec["key"]] = rec  # a later line (a retry) replaces an earlier one
    return done


def _append(path: Path, rec: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def got_answer(rec: Mapping[str, Any] | None) -> bool:
    return bool(rec) and not rec.get("error") and isinstance(rec.get("envelope"), dict)


# ----------------------------------------------------------------------- grading


def _grader() -> Any:
    import eval_pack

    return eval_pack


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _same(a: Any, b: Any) -> bool:
    """One cell against one right value: numbers to the cent, text exactly."""
    if _is_number(a) and _is_number(b):
        return round(float(a), 2) == round(float(b), 2)
    return str(a).strip() == str(b).strip()


def _row_cells(row: Any) -> list[Any]:
    return list(row.values()) if isinstance(row, Mapping) else list(row or [])


def _wrong_reason(why: str) -> str:
    if why == "demo_fallback_used":
        return "DMS served demo numbers, not this Space's data"
    if why.startswith("envelope:"):
        return f"the answer failed the DMS answer check {why.split(':', 1)[1]}"
    if why.startswith("confident_on_"):
        return "DMS answered a question the CSV says should be refused"
    if why.startswith("rows_mismatch:"):
        got, _, want = why.split(":", 1)[1].partition("/")
        return f"rows differ from the right answer ({got} returned, {want} expected)"
    return why or "does not match the right answer"


def outcome(q: Question, rec: Mapping[str, Any] | None) -> tuple[str, str]:
    """(outcome, why in plain words) for one question and its stored answer."""
    if not rec:
        return NOT_ASKED, "not asked yet; rerun the same command to carry on"
    if not got_answer(rec):
        detail = rec.get("error") or f"http {rec.get('status')}"
        return NEEDS, f"DMS gave no answer ({detail}); rerun with --retry-errors"
    env = rec["envelope"]
    spec = {"expect": "refuse" if q.should_refuse else "answer", "ordered": q.ordered}
    gold = {"rows": q.gold} if q.gold is not None else None
    verdict, why = _grader().grade_envelope(spec, env, gold)
    if verdict == "CORRECT":
        return RIGHT, "matches another accepted reading" if why else "matches the right answer"
    if verdict in ("ABSTAIN", "RECONFIRM"):
        asked_back = verdict == "RECONFIRM"
        if q.should_refuse:
            return RIGHT, ("asked back" if asked_back else "refused") + ", as the CSV asks"
        if asked_back:
            return REFUSED, "DMS asked back instead of answering"
        return REFUSED, "DMS refused" + (f": {why}" if why else "")
    if why == "no_gold":
        return NEEDS, "no right answer in the CSV; a person must check this answer"
    rows = env.get("rows") or env.get("values") or []
    if (
        why.startswith("rows_mismatch:")
        and q.gold is not None
        and len(q.gold) == 1
        and len(q.gold[0]) == 1
        and len(rows) == 1
        and len(_row_cells(rows[0])) > 1
        and any(_same(cell, q.gold[0][0]) for cell in _row_cells(rows[0]))
    ):
        return NEEDS, "the right figure is in the answer row next to other columns; check it"
    return WRONG, _wrong_reason(why)


# -------------------------------------------------------------------------- asks


def _http_post() -> Poster:
    from kits.accuracy import http_post

    return http_post


def _shown_url(base: str) -> str:
    """The DMS address without any user or password in it."""
    parts = urlsplit(base)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def ask_all(
    questions: list[Question],
    done: dict[str, dict[str, Any]],
    *,
    base: str,
    space_id: str,
    headers: dict[str, str],
    timeout: float,
    progress: Path,
    limit: int | None = None,
    retry_errors: bool = False,
    post: Poster | None = None,
    say: Callable[[str], None] = print,
) -> int:
    """Ask every question without a stored answer. Returns how many were asked."""
    send = post or _http_post()
    asked = 0
    for q in questions:
        rec = done.get(q.key)
        if rec is not None and rec.get("question") != q.question:
            raise InputError(
                f"row {q.number}: id {q.key!r} was asked with different text; "
                "give it a new id or use a new --out file"
            )
        if rec is not None and (got_answer(rec) or not retry_errors):
            continue
        if limit is not None and asked >= limit:
            break
        status, env = send(
            f"{base}/v1/chat/ask", {"question": q.question, "space_id": space_id}, headers, timeout
        )
        error = ""
        if status == 0:
            error = str(env.get("error") or "no connection")
        elif status >= 400 and not env.get("badge"):
            error = f"http {status}"
        new = {
            "v": PROGRESS_VERSION,
            "key": q.key,
            "question": q.question,
            "status": status,
            "error": error,
            "envelope": {} if error else env,
            "asked_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        _append(progress, new)
        done[q.key] = new
        asked += 1
        say(f"[{asked}] {q.key} {'no answer: ' + error if error else 'answered'}")
    return asked


# ------------------------------------------------------------------------- Excel


def _parts(text: str) -> list[str]:
    return [text[i : i + _PART] for i in range(0, len(text), _PART)] or [""]


def _yn(flag: bool) -> str:
    return "yes" if flag else "no"


def counts(questions: list[Question], done: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    tally = dict.fromkeys((*OUTCOMES, NOT_ASKED), 0)
    needs: dict[str, int] = {}
    for q in questions:
        result, why = outcome(q, done.get(q.key))
        tally[result] += 1
        if result == NEEDS:
            reason = why.split(";", 1)[0].split(" (", 1)[0]
            needs[reason] = needs.get(reason, 0) + 1
    graded = sum(tally[o] for o in OUTCOMES)
    return {"tally": tally, "graded": graded, "total": len(questions), "needs": needs}


def show_percent(graded: int) -> bool:
    return graded >= PERCENT_FROM


def _pct(n: int, graded: int) -> str:
    return f"{100.0 * n / graded:.1f}%" if graded else ""


def build_sheets(
    questions: list[Question],
    done: Mapping[str, Mapping[str, Any]],
    *,
    dms: str,
    space_id: str,
    source: str,
    written_at: str,
) -> list[tuple[str, list[list[object]]]]:
    from dms_core.xlsx_export import cell_value, column_order

    c = counts(questions, done)
    tally, graded = c["tally"], c["graded"]
    pct = show_percent(graded)
    summary: list[list[object]] = [
        ["Pilot scorecard"],
        ["DMS", dms],
        ["Space", space_id],
        ["Questions file", source],
        ["Written at (UTC)", written_at],
        [],
        ["Outcome", "Count", *(["Share of graded"] if pct else [])],
    ]
    for name in OUTCOMES:
        summary.append([name, tally[name], *([_pct(tally[name], graded)] if pct else [])])
    summary += [
        ["graded", graded],
        [NOT_ASKED, tally[NOT_ASKED]],
        ["questions in the file", c["total"]],
        [],
    ]
    if not pct:
        summary.append(
            [f"Shares are shown from {PERCENT_FROM} graded questions. This file has {graded}."]
        )
    summary.append(["A refusal counts as right only when the CSV marks should_refuse yes."])
    if c["needs"]:
        summary += [[], ["Needs a person, by reason", "Count"]]
        summary += [[reason, n] for reason, n in sorted(c["needs"].items())]

    head = [
        "No.",
        "ID",
        "Question",
        "Outcome",
        "Why",
        "Answer",
        "Query (SQL)",
        "Right answer (CSV)",
        "Should refuse (CSV)",
        "Badge",
        "Rows returned",
        "Audit id",
        "Asked at (UTC)",
    ]
    grid: list[list[object]] = [head]
    long_text: list[list[object]] = [["ID", "Field", "Part", "Text"]]
    rows_sheet: list[list[object]] = [["ID", "Row", "Values, in the column order on its header"]]
    for q in questions:
        rec = done.get(q.key)
        result, why = outcome(q, rec)
        env = rec.get("envelope") if rec else None
        env = env if isinstance(env, dict) else {}
        cells: dict[str, object] = {}
        texts = (
            ("Answer", str(env.get("text") or "")),
            ("Query (SQL)", str(env.get("sql_used") or "")),
        )
        for field, text in texts:
            parts = _parts(text)
            cells[field] = parts[0] + (" [continues on sheet Long text]" if len(parts) > 1 else "")
            for i, part in enumerate(parts[1:], start=2):
                long_text.append([q.key, field, i, part])
        rows = [r for r in env.get("rows") or [] if isinstance(r, dict)]
        grid.append(
            [
                q.number,
                q.key,
                q.question,
                result,
                why,
                cells["Answer"],
                cells["Query (SQL)"],
                q.right_answer,
                _yn(q.should_refuse),
                str(env.get("badge") or ""),
                len(rows) if env else None,
                str(env.get("audit_id") or ""),
                str(rec.get("asked_at") or "") if rec else "",
            ]
        )
        if rows:
            cols = column_order(rows)
            rows_sheet.append([q.key, "columns", *cols])
            for i, row in enumerate(rows, start=1):
                rows_sheet.append([q.key, i, *(cell_value(row.get(col)) for col in cols)])
    sheets: list[tuple[str, list[list[object]]]] = [
        ("Counts", summary),
        ("Questions", grid),
        ("Returned rows", rows_sheet),
    ]
    if len(long_text) > 1:
        sheets.append(("Long text", long_text))
    return sheets


def write_scorecard(path: Path, sheets: list[tuple[str, list[list[object]]]]) -> None:
    from dms_core.xlsx_ooxml import xlsx_workbook_bytes

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(xlsx_workbook_bytes(sheets))
    os.replace(tmp, path)


def summary_lines(c: Mapping[str, Any]) -> list[str]:
    tally, graded = c["tally"], c["graded"]
    pct = show_percent(graded)
    lines = []
    for name in (*OUTCOMES, NOT_ASKED):
        share = f"  {_pct(tally[name], graded)}" if pct and name != NOT_ASKED else ""
        lines.append(f"  {name:<15} {tally[name]}{share}")
    if not pct:
        lines.append(f"  counts only: shares start at {PERCENT_FROM} graded questions")
    return lines


# -------------------------------------------------------------------------- main


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="kit.py scorecard", description="Pilot scorecard from a customer's own questions"
    )
    ap.add_argument("--dms", default="", help="DMS address; default: env DMS_API_BASE")
    ap.add_argument("--space", required=True, help="Space id to ask in")
    ap.add_argument("--questions", required=True, help="CSV with a question column")
    ap.add_argument("--out", default="", help="xlsx path; default <csv>-scorecard.xlsx")
    ap.add_argument("--token-env", default="DMS_API_TOKEN", help="env var holding the token")
    ap.add_argument("--timeout", type=float, default=120.0, help="seconds per question")
    ap.add_argument("--limit", type=int, default=None, help="ask at most N new questions")
    ap.add_argument("--retry-errors", action="store_true", help="ask again where DMS gave none")
    return ap


def main(argv: list[str] | None = None, *, post: Poster | None = None) -> int:
    args = _parser().parse_args(argv)
    if os.environ.get(FLAG) != "1":
        print("fde_kit_disabled", file=sys.stderr)
        return EXIT_CONFIG
    base = str(args.dms or os.environ.get("DMS_API_BASE") or "").strip().rstrip("/")
    space_id = str(args.space or "").strip()
    csv_path = Path(args.questions)
    out = Path(args.out) if args.out else csv_path.with_name(csv_path.stem + "-scorecard.xlsx")
    try:
        if not base or urlsplit(base).scheme not in ("http", "https"):
            raise InputError("--dms needs an http or https address (or set DMS_API_BASE)")
        if not space_id:
            raise InputError("--space is empty")
        if not str(args.token_env).isidentifier():
            raise InputError("--token-env must be an env var name")
        if args.limit is not None and args.limit < 0:
            raise InputError("--limit must be 0 or more")
        if args.timeout <= 0:
            raise InputError("--timeout must be more than 0")
        if out.suffix.lower() != ".xlsx":
            raise InputError("--out must end in .xlsx")
        questions = load_questions(csv_path)
    except InputError as exc:
        print(f"[CONFIG] {exc}", file=sys.stderr)
        return EXIT_CONFIG

    headers: dict[str, str] = {}
    token = os.environ.get(args.token_env) or ""
    if token:
        headers["Authorization"] = f"Bearer {token}"
    progress = progress_path(out)
    done = load_progress(progress)
    stopped = False
    try:
        asked = ask_all(
            questions,
            done,
            base=base,
            space_id=space_id,
            headers=headers,
            timeout=float(args.timeout),
            progress=progress,
            limit=args.limit,
            retry_errors=bool(args.retry_errors),
            post=post,
        )
    except InputError as exc:
        print(f"[CONFIG] {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except KeyboardInterrupt:
        stopped, asked = True, -1
    sheets = build_sheets(
        questions,
        done,
        dms=_shown_url(base),
        space_id=space_id,
        source=csv_path.name,
        written_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
    )
    write_scorecard(out, sheets)
    c = counts(questions, done)
    head = "stopped" if stopped else f"asked {asked} new"
    print(f"[SCORECARD] {out} ({head}, {c['total']} in the file)")
    for line in summary_lines(c):
        print(line)
    missing = sum(1 for q in questions if not got_answer(done.get(q.key)))
    if stopped or missing:
        print("  rerun the same command to carry on; stored answers are not asked again")
        return EXIT_PARTIAL
    return EXIT_DONE


if __name__ == "__main__":
    raise SystemExit(main())

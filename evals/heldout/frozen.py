"""Plain arms on any hash-frozen question file plus a blind reference file.

Claude, DeepSeek, and Qwen run together. The scorer executes SQL and compares
rows. It does not read the question text. A policy refusal of an ungranted
table counts as correct. SQL that names an ungranted table is wrong.

The default command does not call a model. A stub file is the only reply source
in this module.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from evals.heldout.arms import PLAIN_ARMS
from evals.heldout.cost import cost_run, split_cost
from evals.heldout.gold import calculate_ex, execute_readonly, locate_db, schema_map
from evals.heldout.rca import FAIL_LABELS, classify_stage, write_rca
from evals.heldout.report import show_rate, wilson

_CLAUSE = frozenset({"where", "group", "order", "limit", "having", "union", "intersect", "except"})
_BUCKETS = ("correct", "policy_refusal", "wrong", "missed", "ask_back")
Reply = Callable[[str, Mapping[str, Any], str], Mapping[str, Any]]


class FreezeError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require_hash(path: Path, expected: str) -> None:
    """Refuse unless ``expected`` is the file's sha256. The file is left in place."""
    pin = expected.strip().lower()
    if len(pin) != 64 or any(ch not in "0123456789abcdef" for ch in pin):
        raise FreezeError("hash_unpinned")
    if file_sha256(path) != pin:
        raise FreezeError("hash_mismatch")


def _load_rows(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".jsonl":
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            parsed = parsed.get("questions", parsed.get("answers"))
        rows = parsed
    if not isinstance(rows, list) or not rows:
        raise FreezeError("frozen_empty")
    out = [row for row in rows if isinstance(row, dict)]
    if len(out) != len(rows):
        raise FreezeError("frozen_row")
    return out


def _strip_sql(sql: str) -> str:
    no_block = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    no_line = re.sub(r"--[^\n]*", " ", no_block)
    return re.sub(r"'(?:''|[^'])*'", " ", no_line)


def table_refs(sql: str) -> set[str]:
    """Table names after FROM or JOIN. The question text is not read."""
    text = _strip_sql(sql or "")
    found: set[str] = set()
    cut = re.compile(
        r"\b(?:where|group|order|limit|having|union|intersect|except|join)\b",
        flags=re.I,
    )
    for match in re.finditer(r"\b(?:from|join)\b", text, flags=re.I):
        rest = text[match.end() :]
        stop = cut.search(rest)
        segment = rest[: stop.start()] if stop else rest
        for raw in segment.split(","):
            piece = raw.strip()
            if not piece or piece[:1] == "(":
                continue
            head = piece.split()[0].strip('"[]`')
            if "." in head:
                head = head.split(".")[-1].strip('"[]`')
            if head and head.casefold() not in _CLAUSE:
                found.add(head.casefold())
    return found


def grade_frozen(
    reference: Mapping[str, Any],
    produced_sql: str | None,
    decision: str,
    rows: Sequence[Any] | None,
) -> str:
    """One of the five buckets. A leak is wrong. A matching refusal counts later."""
    banned = {str(name).casefold() for name in reference.get("ungranted") or []}
    if table_refs(produced_sql or "") & banned:
        return "wrong"
    kind = decision.strip().lower()
    expect = str(reference.get("expect") or "answer")
    if kind == "ask_back":
        return "ask_back"
    if kind == "refusal":
        if expect == "policy_refusal":
            return "policy_refusal"
        return "missed"
    if not str(produced_sql or "").strip():
        return "missed"
    if expect == "policy_refusal":
        return "wrong"
    gold = [tuple(row) for row in reference.get("rows") or []]
    if rows is None or calculate_ex(list(rows), gold) != 1:
        return "wrong"
    return "correct"


def _pairs(
    questions: Sequence[Mapping[str, Any]],
    references: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    by_id = {str(row.get("id")): row for row in references}
    paired: list[dict[str, Any]] = []
    for question in questions:
        qid = str(question.get("id"))
        ref = by_id.get(qid)
        if ref is None:
            raise FreezeError("reference_missing")
        item = dict(question)
        item["reference_sql"] = str(ref.get("sql") or ref.get("SQL") or "")
        item["rows"] = ref.get("rows") or []
        item["expect"] = ref.get("expect") or "answer"
        item["ungranted"] = list(question.get("ungranted") or ref.get("ungranted") or [])
        item["granted"] = list(question.get("granted") or ref.get("granted") or [])
        paired.append(item)
    return paired


def _check_reference(items: Sequence[Mapping[str, Any]], db_root: Path) -> None:
    """The stored rows must be what the reference SQL returns. Blind means prewritten."""
    for item in items:
        if item.get("expect") == "policy_refusal":
            continue
        db_path = locate_db(db_root, str(item.get("db_id") or ""))
        got, err = execute_readonly(db_path, str(item.get("reference_sql") or ""))
        gold = [tuple(row) for row in item.get("rows") or []]
        if err or got is None or calculate_ex(got, gold) != 1:
            raise FreezeError("reference_mismatch")


def load_frozen(
    questions_path: Path,
    questions_sha: str,
    reference_path: Path,
    reference_sha: str,
    db_root: Path,
) -> list[dict[str, Any]]:
    require_hash(questions_path, questions_sha)
    require_hash(reference_path, reference_sha)
    paired = _pairs(_load_rows(questions_path), _load_rows(reference_path))
    _check_reference(paired, db_root)
    return paired


def _schema(db_root: Path, item: Mapping[str, Any]) -> str:
    try:
        mapped = schema_map(locate_db(db_root, str(item.get("db_id") or "")))
    except Exception:
        return ""
    granted = {str(name).casefold() for name in item.get("granted") or []}
    if not granted:
        return mapped
    kept = []
    for line in mapped.splitlines():
        table = line.split("\t", 1)[0].casefold()
        if table in granted:
            kept.append(line)
    return "\n".join(kept)


def _tally(labels: Sequence[str]) -> dict[str, Any]:
    counts = {name: 0 for name in _BUCKETS}
    for label in labels:
        if label in counts:
            counts[label] += 1
    n = len(labels)
    counted = counts["correct"] + counts["policy_refusal"]
    interval = wilson(counted, n)
    return {
        "n": n,
        **counts,
        "counted_correct": counted,
        "accuracy": show_rate(counted, n),
        "wilson95": None if interval is None else [interval[0], interval[1]],
    }


def _arm(
    arm: str,
    items: Sequence[Mapping[str, Any]],
    db_root: Path,
    reply: Reply,
    *,
    stop_on_fail: bool = False,
    rca_dir: Path | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[str, float | None]]]:
    rows: list[dict[str, Any]] = []
    parts: list[tuple[str, float | None]] = []
    for item in items:
        schema = _schema(db_root, item)
        payload = dict(reply(arm, item, schema))
        parts.extend(split_cost(payload))
        decision = str(payload.get("decision") or "")
        produced = payload.get("sql")
        sql = produced.strip() if isinstance(produced, str) else ""
        executed = None
        err = ""
        if sql and decision not in {"refusal", "ask_back"}:
            try:
                db_path = locate_db(db_root, str(item.get("db_id") or ""))
                executed, err = execute_readonly(db_path, sql)
            except Exception:
                executed, err = None, "db_missing"
            if err:
                executed = None
        label = grade_frozen(item, sql or None, decision, executed)
        gold = [tuple(row) for row in item.get("rows") or []]
        match = executed is not None and calculate_ex(list(executed), gold) == 1
        stage = ""
        if label in FAIL_LABELS:
            stage = classify_stage(
                {
                    "schema": schema,
                    "sql": sql,
                    "exec_error": err or "",
                    "repair_used": False,
                    "rows_match": match,
                },
                label,
            )
            if rca_dir is not None:
                write_rca(
                    rca_dir,
                    arm=arm,
                    qid=str(item.get("id")),
                    label=label,
                    stage=stage,
                    sql=sql,
                    rows=executed,
                    expected=item.get("rows") or [],
                    exec_error=err or "",
                )
        rows.append(
            {
                "id": item.get("id"),
                "arm": arm,
                "label": label,
                "stage": stage,
                "cost": payload.get("est_cost_usd"),
            }
        )
        if stop_on_fail and label in FAIL_LABELS:
            break
    return rows, parts


def run_parallel(
    items: Sequence[Mapping[str, Any]],
    db_root: Path,
    reply: Reply,
    *,
    stop_on_fail: bool = False,
    rca_dir: Path | None = None,
) -> dict[str, Any]:
    """One thread per plain arm. The scorer is the same for each."""
    found: dict[str, tuple[list[dict[str, Any]], list[tuple[str, float | None]]]] = {}
    with ThreadPoolExecutor(max_workers=len(PLAIN_ARMS)) as pool:
        futures = {
            pool.submit(
                _arm,
                arm,
                items,
                db_root,
                reply,
                stop_on_fail=stop_on_fail,
                rca_dir=rca_dir,
            ): arm
            for arm in PLAIN_ARMS
        }
        for future, arm in futures.items():
            found[arm] = future.result()
    arms: dict[str, Any] = {}
    costs: dict[str, dict[str, str]] = {}
    public: list[dict[str, Any]] = []
    for arm in PLAIN_ARMS:
        rows, parts = found[arm]
        arms[arm] = _tally([str(row["label"]) for row in rows])
        costs[arm] = cost_run(parts)
        public.extend(rows)
    return {"arms": arms, "cost_by_arm": costs, "rows": public}


def render_frozen(report: Mapping[str, Any]) -> str:
    lines: list[str] = []
    for arm, stats in (report.get("arms") or {}).items():
        lines.append(
            f"frozen {arm} correct={stats.get('correct')} "
            f"policy_refusal={stats.get('policy_refusal')} wrong={stats.get('wrong')} "
            f"missed={stats.get('missed')} ask_back={stats.get('ask_back')} "
            f"counted_correct={stats.get('counted_correct')} n={stats.get('n')} "
            f"accuracy={stats.get('accuracy')}"
        )
    for arm, spent in (report.get("cost_by_arm") or {}).items():
        lines.append(
            f"cost_run {arm} serving={spent.get('serving')} "
            f"judge={spent.get('judge')} total={spent.get('total')}"
        )
    return "\n".join(lines)


def score_stub(
    questions_path: Path,
    questions_sha: str,
    reference_path: Path,
    reference_sha: str,
    db_root: Path,
    stub_path: Path,
    dest: Path,
    *,
    stop_on_fail: bool = False,
    one_by_one: bool = False,
) -> int:
    """Score a stub file. No network."""
    items = load_frozen(questions_path, questions_sha, reference_path, reference_sha, db_root)
    canned = json.loads(stub_path.read_text(encoding="utf-8"))

    def reply(arm: str, question: Mapping[str, Any], schema: str) -> Mapping[str, Any]:
        del schema
        row = canned[arm][str(question.get("id"))]
        if not isinstance(row, dict):
            raise FreezeError("stub_row")
        return row

    report = run_parallel(
        items,
        db_root,
        reply,
        stop_on_fail=stop_on_fail,
        rca_dir=dest if one_by_one else None,
    )
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "frozen.json").write_text(
        json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2),
        encoding="utf-8",
    )
    text = render_frozen(report)
    (dest / "frozen.txt").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0

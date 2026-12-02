"""Score every arm on the same questions with the vault's own gold execution.

DMS badges do not decide correctness. A stamp only distinguishes a rule path
from a model path. The learn file receives open-split misses and nothing sealed.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from evals.heldout.arms import (
    ARMS,
    PLAIN_ARMS,
    PRIOR_BOX,
    cost_of,
    dbgpt_body,
    dms_body,
    enabled,
    missing_secrets,
    plain_body,
    sql_from_reply,
)
from evals.heldout.cost import cost_run, split_cost
from evals.heldout.gold import calculate_ex, execute_readonly, locate_db, schema_map
from evals.heldout.report import decide, hits, judge, log_miss, path_of, render, tally

Post = Callable[[str, dict[str, Any], dict[str, str]], tuple[int, Any]]


def _public(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "arm": row.get("arm"),
        "dataset": row.get("dataset"),
        "split": row.get("split"),
        "label": row.get("label"),
        "ms": row.get("ms"),
        "cost": row.get("cost"),
        "ex": row.get("ex"),
    }


def score_reply(
    question: Mapping[str, Any],
    *,
    arm: str,
    dataset: str,
    db_root: Path,
    produced_sql: str | None,
    path: str,
    ms: float,
    cost: float | None,
) -> dict[str, Any]:
    """One question. Correctness is gold execution, not the arm's own verdict."""
    row: dict[str, Any] = {
        "id": question.get("id"),
        "arm": arm,
        "dataset": dataset,
        "split": question.get("split"),
        "question": question.get("question"),
        "gold_sql": question.get("gold_sql"),
        "produced_sql": produced_sql,
        "ms": ms,
        "cost": cost,
        "ex": None,
        "label": "error",
    }
    if path == "abstain":
        row["label"] = "abstain"
        return row
    if question.get("gold_missing") or not str(question.get("gold_sql") or "").strip():
        row["label"] = "error"
        return row
    try:
        db_path = locate_db(db_root, str(question.get("db_id") or ""))
    except Exception:
        row["label"] = "error"
        return row
    gold_rows, gold_err = execute_readonly(db_path, str(question.get("gold_sql") or ""))
    if gold_err or gold_rows is None:
        row["label"] = "error"
        return row
    if not produced_sql:
        row["label"] = judge(ex=None, path=path, errored=True)
        return row
    predicted, pred_err = execute_readonly(db_path, produced_sql)
    if pred_err or predicted is None:
        row["label"] = "error"
        return row
    ex = calculate_ex(predicted, gold_rows)
    row["ex"] = ex
    row["label"] = judge(ex=ex, path=path, errored=False)
    return row


def summarize_set(
    dataset: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    seed: int = 0,
    reps: int = 2000,
) -> dict[str, Any]:
    arms: dict[str, Any] = {}
    sealed_hits: dict[str, list[int]] = {}
    for arm in ARMS:
        arm_rows = [row for row in rows if row.get("arm") == arm]
        if not arm_rows:
            continue
        full = tally(arm_rows)
        sealed = [row for row in arm_rows if row.get("split") == "sealed"]
        opened = [row for row in arm_rows if row.get("split") == "open"]
        full["sealed"] = tally(sealed)
        full["open"] = tally(opened)
        arms[arm] = full
        sealed_hits[arm] = hits(sealed)
    return {
        "dataset": dataset,
        "arms": arms,
        "sealed_hits": sealed_hits,
        "decision": decide(sealed_hits, seed=seed, reps=reps),
    }


def write_outputs(dest: Path, report: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    public_rows = [_public(row) for row in rows]
    body = dict(report)
    body["rows"] = public_rows
    (dest / "report.json").write_text(
        json.dumps(body, ensure_ascii=True, sort_keys=True, indent=2),
        encoding="utf-8",
    )
    (dest / "report.txt").write_text(render(report), encoding="utf-8")
    with (dest / "misses.jsonl").open("w", encoding="utf-8") as handle:
        for row in rows:
            log_miss(handle, row)


def post_json(url: str, body: dict[str, Any], headers: dict[str, str]) -> tuple[int, Any]:
    """POST JSON. The error text does not include headers."""
    data = json.dumps(body).encode("utf-8")
    header = {"Content-Type": "application/json"}
    header.update(headers)
    request = urllib.request.Request(url, data=data, headers=header, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=None) as response:
            raw = response.read()
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = int(exc.code)
    except urllib.error.URLError:
        return 0, {"error": "transport"}
    try:
        return status, json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError:
        return status, {"error": "not_json"}


def _bearer(env: Mapping[str, str]) -> dict[str, str]:
    key = str(env.get("OPENVAULT_API_KEY", "")).strip()
    if not key:
        return {}
    return {"Authorization": "Bearer " + key}


def live_reply(
    arm: str,
    question: Mapping[str, Any],
    schema: str,
    env: Mapping[str, str],
    post: Post,
) -> tuple[str | None, str, float, float | None, list[tuple[str, float | None]]]:
    """One live call. Returns sql, path, milliseconds, cost, and est_cost_usd parts."""
    started = time.perf_counter()
    if arm in PLAIN_ARMS:
        url = env["OPENVAULT_URL"].rstrip("/") + "/v1/chat/completions"
        body = plain_body(arm, str(question["question"]), schema)
        status, payload = post(url, body, _bearer(env))
        ms = (time.perf_counter() - started) * 1000
        parts = split_cost(payload)
        if status != 200:
            return None, "unattributed", ms, None, parts
        return sql_from_reply(payload) or None, "ai", ms, cost_of(payload), parts
    if arm == "dbgpt":
        url = env["DBGPT_API_BASE"].rstrip("/") + "/api/v1/chat/completions"
        body = dbgpt_body(str(question["question"]), str(question["db_id"]))
        status, payload = post(url, body, {})
        ms = (time.perf_counter() - started) * 1000
        parts = split_cost(payload)
        if status != 200:
            return None, "unattributed", ms, None, parts
        return sql_from_reply(payload) or None, "ai", ms, cost_of(payload), parts
    base = env["DMS_API_BASE"] if arm == "dms_off" else env["DMS_API_BASE_FLAGS_ON"]
    url = base.rstrip("/") + "/v1/chat/ask"
    space = str(question.get("space_id") or question.get("db_id") or "")
    status, payload = post(url, dms_body(str(question["question"]), space), {})
    ms = (time.perf_counter() - started) * 1000
    parts = split_cost(payload)
    if status != 200 or not isinstance(payload, dict):
        return None, "unattributed", ms, None, parts
    produced = payload.get("sql_used")
    sql = produced.strip() if isinstance(produced, str) and produced.strip() else None
    return sql, path_of(payload), ms, cost_of(payload), parts


def run_questions(
    questions: Sequence[Mapping[str, Any]],
    db_root: Path,
    *,
    dataset: str,
    env: Mapping[str, str],
    post: Post,
    seed: int = 0,
    reps: int = 2000,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    schemas: dict[str, str] = {}
    for question in questions:
        db_id = str(question.get("db_id") or "")
        if db_id not in schemas:
            try:
                schemas[db_id] = schema_map(locate_db(db_root, db_id))
            except Exception:
                schemas[db_id] = ""

    def _one(arm: str) -> tuple[list[dict[str, Any]], list[tuple[str, float | None]]]:
        arm_rows: list[dict[str, Any]] = []
        arm_parts: list[tuple[str, float | None]] = []
        for question in questions:
            db_id = str(question.get("db_id") or "")
            sql, path, ms, cost, call_parts = live_reply(arm, question, schemas[db_id], env, post)
            arm_parts.extend(call_parts)
            arm_rows.append(
                score_reply(
                    question,
                    arm=arm,
                    dataset=dataset,
                    db_root=db_root,
                    produced_sql=sql,
                    path=path,
                    ms=ms,
                    cost=cost,
                )
            )
        return arm_rows, arm_parts

    by_arm: dict[str, tuple[list[dict[str, Any]], list[tuple[str, float | None]]]] = {}
    with ThreadPoolExecutor(max_workers=len(ARMS)) as pool:
        futures = {pool.submit(_one, arm): arm for arm in ARMS}
        for future, arm in futures.items():
            by_arm[arm] = future.result()
    rows: list[dict[str, Any]] = []
    parts: list[tuple[str, float | None]] = []
    cost_by_arm: dict[str, dict[str, str]] = {}
    for arm in ARMS:
        arm_rows, arm_parts = by_arm[arm]
        rows.extend(arm_rows)
        parts.extend(arm_parts)
        cost_by_arm[arm] = cost_run(arm_parts)
    summary = summarize_set(dataset, rows, seed=seed, reps=reps)
    report = {
        "sets": {dataset: {"arms": summary["arms"]}},
        "decision": summary["decision"],
        "prior_box": dict(PRIOR_BOX),
        "missing_secrets": [],
        "pass": False,
        "cost_run": cost_run(parts),
        "cost_by_arm": cost_by_arm,
    }
    return report, rows


def nightly(dest: Path, env: Mapping[str, str] | None = None) -> int:
    """Download pinned gold and score every arm. Missing names fail before a call."""
    source = os.environ if env is None else env
    if not enabled(source):
        print("CONFIG: DMS_HELDOUT_VAULT is off. No ask was sent. Not a score.")
        return 2
    missing = missing_secrets(source)
    if missing:
        print("FAIL missing secrets: " + " ".join(missing))
        return 1
    from evals.heldout.fetch import FetchError, fetch_pinned, safe_zip
    from evals.heldout.gold import GoldError, load_bird

    dest.mkdir(parents=True, exist_ok=True)
    try:
        zip_path = fetch_pinned("bird_minidev", dest / "minidev.zip")
        safe_zip(zip_path, dest / "bird")
        questions, db_root = load_bird(dest / "bird")
    except (FetchError, GoldError) as exc:
        print(f"FAIL: {exc.code}")
        return 1
    report, rows = run_questions(questions, db_root, dataset="bird", env=source, post=post_json)
    report["skipped"] = ["spider2_sqlite"]
    write_outputs(dest, report, rows)
    print(render(report))
    print("pass=false")
    return 0

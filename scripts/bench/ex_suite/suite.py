"""Run BIRD 98 or Spider 2.0-Lite SQLite 135 for N repeats.

Official EX is the Mini-Dev set comparison. Completeness is whether the
returned row count matches gold fetchall (and the envelope, when present).
Artifacts store ids and counts, never question text, SQL, rows, or keys.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from bench.bird.corpus import asked_text, db_id_of, gold_sql_of, load_questions, question_id
from bench.bird.ex import calculate_ex, result_tuples
from bench.bird.gold import SAMPLE_ROWS, execute_readonly, locate_db, schema_block
from bench.bird.heldout import HeldoutConfig, load_spider
from bench.bird.score import classify, is_askback
from bench.ex_suite import (
    ARMS,
    BIRD98_IDS,
    BIRD98_N,
    DEFAULT_RUNS,
    EMPTY_SURFACE,
    FLAG,
    KIND,
    SPIDER_SQLITE_N,
    TICKET,
)
from bench.ex_suite.model import (
    Endpoint,
    chat_url,
    redact,
    request_body,
    request_headers,
    sql_from_reply,
    usage_of,
)
from bench.ex_suite.stats import (
    ci95_across_runs,
    ex_text,
    mean_ex_floor,
    mean_rate,
    nearest_rank,
)

ROOT = Path(__file__).resolve().parents[3]
PostFn = Callable[[str, dict[str, Any], dict[str, str]], tuple[int, Any]]
LEAK_KEYS = frozenset(
    {
        "rows",
        "values",
        "sql",
        "gold_sql",
        "question",
        "text",
        "answer",
        "evidence",
        "api_key",
        "password",
        "secret",
        "token",
        "authorization",
        "dsn",
        "content",
    }
)


def enabled(env: Mapping[str, str] | None = None) -> bool:
    raw = (env if env is not None else os.environ).get(FLAG, "")
    return str(raw).strip() == "1"


def surface() -> dict[str, Any]:
    return dict(EMPTY_SURFACE)


def git_sha() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return out.strip()[:12] or "unknown"


def _as_int_id(raw: Any) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def filter_bird98(questions: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Keep Mini-Dev ids 0 through 97, in that order. Missing ids refuse."""
    by_id: dict[int, dict[str, Any]] = {}
    for row in questions:
        if not isinstance(row, dict):
            continue
        qid = _as_int_id(row.get("question_id", row.get("id")))
        if qid is None or qid in by_id:
            continue
        by_id[qid] = row
    missing = [qid for qid in BIRD98_IDS if qid not in by_id]
    if missing:
        raise ValueError("bird98_ids")
    return [by_id[qid] for qid in BIRD98_IDS]


def load_dataset(
    dataset: str,
    *,
    questions_path: Path | None,
    db_root: Path | None,
    spider_root: Path | None,
    limit: int | None,
) -> tuple[list[dict[str, Any]], Path, str]:
    if dataset == "bird98":
        if questions_path is None or db_root is None:
            raise ValueError("bird98_paths")
        loaded = load_questions(questions_path)
        selected = filter_bird98(loaded)
        if limit is not None:
            if limit < 1:
                raise ValueError("limit")
            selected = selected[:limit]
        elif len(selected) != BIRD98_N:
            raise ValueError("bird98_n")
        return selected, db_root, "bird98"
    if dataset == "spider2_lite_sqlite":
        if spider_root is None:
            raise ValueError("spider_root")
        try:
            slice_ = load_spider(spider_root)
        except HeldoutConfig as exc:
            raise ValueError(exc.code) from exc
        selected = [row for row in slice_.questions if not row.get("gold_missing")]
        if limit is not None:
            if limit < 1:
                raise ValueError("limit")
            selected = selected[:limit]
        elif len(selected) != SPIDER_SQLITE_N:
            raise ValueError("spider_n")
        return selected, slice_.db_root, "spider2_lite_sqlite"
    raise ValueError("dataset")


def read_spaces(path: Path | None) -> dict[str, str]:
    if path is None:
        return {}
    parsed = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("spaces")
    out: dict[str, str] = {}
    for key, value in parsed.items():
        if isinstance(value, str) and value.strip():
            out[str(key)] = value.strip()
    return out


def completeness(
    *,
    gold_n: int | None,
    pred_n: int | None,
    envelope_n: int | None,
    truncated: bool,
) -> bool:
    """True when gold and predicted fetchall counts match and the envelope was not clipped."""
    if gold_n is None or pred_n is None:
        return False
    if truncated:
        return False
    if pred_n != gold_n:
        return False
    if envelope_n is not None and envelope_n != pred_n:
        return False
    return True


def _row_count(rows: Any) -> int | None:
    if not isinstance(rows, list):
        return None
    return len(rows)


def _truncated(env: Mapping[str, Any] | None) -> bool:
    if not isinstance(env, Mapping):
        return False
    return env.get("truncated") is True or env.get("row_cap_hit") is True


def _public_case(record: Mapping[str, Any]) -> dict[str, Any]:
    keep = (
        "id",
        "db_id",
        "arm",
        "run",
        "outcome",
        "ex",
        "complete",
        "gold_n",
        "pred_n",
        "envelope_n",
        "seconds",
        "prompt_tokens",
        "completion_tokens",
        "cost_usd",
        "http_status",
        "reason",
        "contaminated",
    )
    return {key: record.get(key) for key in keep}


def grade_one(
    question: Mapping[str, Any],
    *,
    arm: str,
    run_index: int,
    db_root: Path,
    space_id: str | None,
    post: PostFn,
    api_base: str,
    endpoint: Endpoint | None,
    endpoint_env: Mapping[str, str] | None,
) -> dict[str, Any]:
    qid = question_id(question)
    database = db_id_of(question)
    record: dict[str, Any] = {
        "id": qid,
        "db_id": database,
        "arm": arm,
        "run": run_index,
        "contaminated": False,
        "complete": False,
        "gold_n": None,
        "pred_n": None,
        "envelope_n": None,
        "prompt_tokens": None,
        "completion_tokens": None,
        "cost_usd": None,
    }
    started = time.perf_counter()
    try:
        path = locate_db(db_root, database)
    except (ValueError, FileNotFoundError):
        record.update(
            classify(
                http_status=200,
                error=None,
                envelope=None,
                predicted=None,
                gold_rows=None,
                pred_error="db_missing",
                gold_error=None,
            )
        )
        record["seconds"] = time.perf_counter() - started
        record["http_status"] = 200
        return _public_case(record)
    gold_sql = gold_sql_of(question)
    gold_rows, gold_err = execute_readonly(path, gold_sql) if gold_sql else (None, "empty_sql")
    record["gold_n"] = _row_count(gold_rows)
    text = asked_text(question, evidence=False)
    status = 0
    payload: Any = None
    envelope: Mapping[str, Any] | None = None
    pred_rows: list[Any] | None = None
    pred_err: str | None = None
    sql = ""
    if arm == "baseline":
        if endpoint is None:
            pred_err = "model_url"
            status = 0
            payload = {"error": "model_url"}
        else:
            body = request_body(endpoint, text, schema_block(path, sample_rows=SAMPLE_ROWS))
            headers = request_headers(endpoint, endpoint_env)
            status, payload = post(chat_url(endpoint.url, endpoint.kind), body, headers)
            sql = sql_from_reply(payload)
            if sql:
                pred_rows, pred_err = execute_readonly(path, sql)
            else:
                pred_err = "empty_sql"
    else:
        if not space_id:
            pred_err = "space_missing"
            status = 200
            payload = {"error": "space_missing"}
        else:
            status, payload = post(
                api_base.rstrip("/") + "/v1/chat/ask",
                {"question": text, "space_id": space_id},
                {},
            )
            if isinstance(payload, dict) and "choices" not in payload:
                envelope = payload
            used = envelope.get("sql_used") if isinstance(envelope, Mapping) else None
            if isinstance(used, str) and used.strip():
                sql = used.strip()
                pred_rows, pred_err = execute_readonly(path, sql)
            elif isinstance(envelope, Mapping) and isinstance(envelope.get("rows"), list):
                pred_rows = envelope["rows"]
                pred_err = None
            elif isinstance(envelope, Mapping) and (
                is_askback(envelope) or envelope.get("abstained") is True
            ):
                pred_err = None
            else:
                pred_err = pred_err or "empty_sql"
    record["seconds"] = time.perf_counter() - started
    record["http_status"] = status
    record["pred_n"] = _row_count(pred_rows)
    env_rows = envelope.get("rows") if isinstance(envelope, Mapping) else None
    record["envelope_n"] = _row_count(env_rows)
    graded = classify(
        http_status=status,
        error=payload.get("error") if isinstance(payload, dict) else None,
        envelope=envelope,
        predicted=result_tuples(pred_rows) if pred_rows is not None else None,
        gold_rows=result_tuples(gold_rows) if gold_rows is not None else None,
        pred_error=pred_err,
        gold_error=gold_err,
    )
    record.update(graded)
    if record.get("outcome") == "CORRECT" and pred_rows is not None and gold_rows is not None:
        # Official EX already decided CORRECT. Completeness is the count check.
        pass
    elif record.get("ex") is None and pred_rows is not None and gold_rows is not None:
        try:
            record["ex"] = calculate_ex(result_tuples(pred_rows), result_tuples(gold_rows))
        except TypeError:
            record["ex"] = 0
    record["complete"] = completeness(
        gold_n=record["gold_n"],
        pred_n=record["pred_n"],
        envelope_n=record["envelope_n"],
        truncated=_truncated(envelope),
    )
    usage = usage_of(payload, envelope)
    record["prompt_tokens"] = usage["prompt_tokens"]
    record["completion_tokens"] = usage["completion_tokens"]
    record["cost_usd"] = usage["cost_usd"]
    return _public_case(record)


def _sum_optional(values: Sequence[Any]) -> int | float | None:
    nums = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if not nums:
        return None
    if all(isinstance(v, int) for v in nums):
        return int(sum(nums))
    return float(sum(nums))


def summarise_arm(
    cases: Sequence[Mapping[str, Any]],
    *,
    arm: str,
    n_questions: int,
    n_runs: int,
    dataset: str,
    smoke: bool,
) -> dict[str, Any]:
    by_run: dict[int, list[Mapping[str, Any]]] = {}
    for row in cases:
        by_run.setdefault(int(row.get("run") or 0), []).append(row)
    run_correct: list[int] = []
    run_complete: list[int] = []
    run_texts: list[str] = []
    rates: list[float] = []
    seconds: list[float] = []
    for idx in range(n_runs):
        rows = by_run.get(idx, [])
        correct = sum(1 for row in rows if row.get("outcome") == "CORRECT")
        complete = sum(1 for row in rows if row.get("complete") is True)
        run_correct.append(correct)
        run_complete.append(complete)
        run_texts.append(ex_text(correct, n_questions))
        rates.append(0.0 if n_questions <= 0 else correct / n_questions)
        for row in rows:
            raw = row.get("seconds")
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                seconds.append(float(raw))
    ex_x, ex_n = mean_ex_floor(run_correct, n_questions)
    complete_x, complete_n = mean_ex_floor(run_complete, n_questions)
    interval = ci95_across_runs(rates)
    by_id: dict[str, list[Mapping[str, Any]]] = {}
    for row in cases:
        by_id.setdefault(str(row.get("id")), []).append(row)
    per_question = []
    for qid, rows in by_id.items():
        hits = sum(1 for row in rows if row.get("outcome") == "CORRECT")
        complete_hits = sum(1 for row in rows if row.get("complete") is True)
        per_question.append(
            {
                "id": qid,
                "ex_hits": hits,
                "ex_n": n_runs,
                "ex_text": ex_text(hits, n_runs),
                "complete_hits": complete_hits,
            }
        )
    return {
        "kind": KIND,
        "ticket": TICKET,
        "dataset": dataset,
        "arm": arm,
        "n_questions": n_questions,
        "n_runs": n_runs,
        "ex_x": ex_x,
        "ex_n": ex_n,
        "ex_text": ex_text(ex_x, ex_n),
        "ex_mean": mean_rate(run_correct, n_questions),
        "ex_runs": run_texts,
        "ci95": list(interval) if interval is not None else None,
        "complete_x": complete_x,
        "complete_n": complete_n,
        "complete_text": ex_text(complete_x, complete_n),
        "latency_p50": nearest_rank(seconds, 50),
        "latency_p95": nearest_rank(seconds, 95),
        "prompt_tokens": _sum_optional([row.get("prompt_tokens") for row in cases]),
        "completion_tokens": _sum_optional([row.get("completion_tokens") for row in cases]),
        "cost_usd": _sum_optional([row.get("cost_usd") for row in cases]),
        "questions": per_question,
        "smoke": smoke,
        "pass": False,
        "target": None,
    }


def markdown_report(doc: Mapping[str, Any]) -> str:
    """Human report. Secret values must already have been redacted."""
    lines = [
        f"# {TICKET}",
        "",
        "Not PASS. `pass` is false. `target` is null. EX is x/N and is never rounded up.",
        "",
        f"- git_sha: `{doc.get('git_sha')}`",
        f"- dataset: `{doc.get('dataset')}`",
        f"- n_runs: {doc.get('n_runs')}",
        f"- smoke: {doc.get('smoke')}",
        "",
    ]
    for arm in doc.get("arms") or []:
        if not isinstance(arm, Mapping):
            continue
        ci = arm.get("ci95")
        if isinstance(ci, list) and len(ci) == 2:
            ci_s = f"{ci[0]:.4f} to {ci[1]:.4f}"
        else:
            ci_s = "n/a"
        p50 = arm.get("latency_p50")
        p95 = arm.get("latency_p95")
        p50_s = "n/a" if p50 is None else f"{p50:.3f}s"
        p95_s = "n/a" if p95 is None else f"{p95:.3f}s"
        cost = arm.get("cost_usd")
        cost_s = "n/a" if cost is None else f"{float(cost):.6f}"
        lines.extend(
            [
                f"## arm `{arm.get('arm')}`",
                "",
                f"- EX: {arm.get('ex_text')} (mean rate {arm.get('ex_mean')})",
                f"- EX per run: {', '.join(str(x) for x in (arm.get('ex_runs') or []))}",
                f"- 95 percent interval across runs: {ci_s}",
                f"- completeness: {arm.get('complete_text')}",
                f"- latency p50/p95: {p50_s} / {p95_s}",
                (
                    f"- tokens prompt/completion: {arm.get('prompt_tokens')}"
                    f" / {arm.get('completion_tokens')}"
                ),
                f"- cost_usd: {cost_s}",
                "",
            ]
        )
    lines.append("This is not a score to quote as PASS.")
    lines.append("")
    return "\n".join(lines)


def _leak_keys(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).casefold() in LEAK_KEYS:
                found.append(str(key))
            found.extend(_leak_keys(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_leak_keys(item))
    return found


def build_doc(
    *,
    dataset: str,
    n_runs: int,
    n_questions: int,
    smoke: bool,
    arm_summaries: Sequence[Mapping[str, Any]],
    cases: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    doc = {
        "kind": KIND,
        "ticket": TICKET,
        "git_sha": git_sha(),
        "dataset": dataset,
        "n_runs": n_runs,
        "n_questions": n_questions,
        "smoke": smoke,
        "pass": False,
        "target": None,
        "arms": list(arm_summaries),
        "cases": [_public_case(row) for row in cases],
        "surface": surface(),
    }
    leaks = _leak_keys(doc)
    if leaks:
        raise ValueError("artifact_leak")
    return doc


def run_suite(
    questions: Sequence[Mapping[str, Any]],
    *,
    dataset: str,
    db_root: Path,
    spaces: Mapping[str, str],
    arms: Sequence[str],
    n_runs: int,
    post: PostFn,
    api_base: str,
    endpoint: Endpoint | None,
    endpoint_env: Mapping[str, str] | None,
    smoke: bool,
) -> dict[str, Any]:
    if n_runs < 1:
        raise ValueError("runs")
    n_questions = len(questions)
    cases: list[dict[str, Any]] = []
    for run_index in range(n_runs):
        for arm in arms:
            if arm not in ARMS:
                raise ValueError("arm")
            for question in questions:
                cases.append(
                    grade_one(
                        question,
                        arm=arm,
                        run_index=run_index,
                        db_root=db_root,
                        space_id=spaces.get(db_id_of(question)),
                        post=post,
                        api_base=api_base,
                        endpoint=endpoint,
                        endpoint_env=endpoint_env,
                    )
                )
    summaries = [
        summarise_arm(
            [row for row in cases if row.get("arm") == arm],
            arm=arm,
            n_questions=n_questions,
            n_runs=n_runs,
            dataset=dataset,
            smoke=smoke,
        )
        for arm in arms
    ]
    return build_doc(
        dataset=dataset,
        n_runs=n_runs,
        n_questions=n_questions,
        smoke=smoke,
        arm_summaries=summaries,
        cases=cases,
    )


def write_outputs(out: Path, doc: Mapping[str, Any], env: Mapping[str, str] | None = None) -> None:
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / "report.json"
    md_path = out / "report.md"
    raw_json = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    raw_md = markdown_report(doc)
    json_path.write_text(redact(raw_json, env), encoding="utf-8")
    md_path.write_text(redact(raw_md, env), encoding="utf-8")


def tiny_fixture(root: Path) -> tuple[list[dict[str, Any]], Path, dict[str, str]]:
    """Two-question sqlite pack. Not BIRD and not Spider."""
    db_dir = root / "db"
    db_dir.mkdir(parents=True, exist_ok=True)
    path = db_dir / "shop" / "shop.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE items (n INTEGER, name TEXT);
        INSERT INTO items VALUES (1, 'Alpha');
        INSERT INTO items VALUES (2, 'Beta');
        """
    )
    con.commit()
    con.close()
    questions = [
        {
            "question_id": "q1",
            "db_id": "shop",
            "question": "How many items?",
            "SQL": "SELECT COUNT(*) FROM items",
        },
        {
            "question_id": "q2",
            "db_id": "shop",
            "question": "List n",
            "SQL": "SELECT n FROM items ORDER BY n",
        },
    ]
    spaces = {"shop": "space-shop"}
    return questions, db_dir, spaces


def fake_model_post(
    gold_by_id: Mapping[str, str],
    *,
    clip_q2: bool = False,
) -> PostFn:
    """Offline model. Maps a question id to its gold SQL. Never a live provider."""

    def post(url: str, body: dict[str, Any], headers: dict[str, str]) -> tuple[int, Any]:
        question = ""
        if isinstance(body.get("question"), str):
            question = body["question"]
        else:
            messages = body.get("messages")
            if isinstance(messages, list) and messages:
                last = messages[-1]
                if isinstance(last, dict) and isinstance(last.get("content"), str):
                    try:
                        parsed = json.loads(last["content"])
                    except json.JSONDecodeError:
                        parsed = {}
                    if isinstance(parsed, dict) and isinstance(parsed.get("question"), str):
                        question = parsed["question"]
        qid = "q1" if "How many" in question else "q2"
        sql = gold_by_id[qid]
        usage = {"prompt_tokens": 4, "completion_tokens": 3, "cost": 0.01}
        if url.endswith("/v1/chat/ask"):
            rows: list[Any]
            if qid == "q1":
                rows = [[2]]
            elif clip_q2:
                rows = [[1]]
            else:
                rows = [[1], [2]]
            return 200, {
                "sql_used": sql,
                "rows": rows,
                "abstained": False,
                "truncated": bool(clip_q2 and qid == "q2"),
                "usage": usage,
            }
        return 200, {
            "choices": [{"message": {"content": sql}}],
            "usage": usage,
        }

    return post


def dry_run(*, n_runs: int = DEFAULT_RUNS, clip_q2: bool = False) -> dict[str, Any]:
    """Offline two-question fixture. No network. Not a BIRD or Spider score."""
    with tempfile.TemporaryDirectory(prefix="ex-suite-") as tmp:
        root = Path(tmp)
        questions, db_root, spaces = tiny_fixture(root)
        gold = {str(row["question_id"]): str(row["SQL"]) for row in questions}
        endpoint = Endpoint(
            url="http://model.example/v1",
            kind="openai",
            key_env="DMS_BENCH_FAKE_KEY",
            model="fake",
        )
        env = {"DMS_BENCH_FAKE_KEY": "sk-dry-run-not-a-real-key"}
        return run_suite(
            questions,
            dataset="dry-run",
            db_root=db_root,
            spaces=spaces,
            arms=ARMS,
            n_runs=n_runs,
            post=fake_model_post(gold, clip_q2=clip_q2),
            api_base="http://api.example",
            endpoint=endpoint,
            endpoint_env=env,
            smoke=True,
        )

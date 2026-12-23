"""Grade one scoreboard. Offline uses recorded stubs. Live posts /v1/chat/ask."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
FDE = SCRIPTS / "fde"
for _entry in (SCRIPTS, FDE):
    _text = str(_entry)
    if _text not in sys.path:
        sys.path.insert(0, _text)

from bench.bird.baseline import baseline_body, sql_from_reply  # noqa: E402
from bench.bird.ex import calculate_ex, result_tuples  # noqa: E402
from bench.bird.gold import execute_readonly, schema_block  # noqa: E402
from bench.bird.run import post_json  # noqa: E402
from bench.bird.score import classify, is_abstain, is_askback  # noqa: E402

Post = Callable[[str, dict[str, Any], dict[str, str]], tuple[int, Any]]

_AI = {
    "plan_origin": "generate_sql",
    "ladder_rung": "plan",
    "served_model": "stub",
    "abstained": False,
}
_RULE = {
    "badge": "L1_GOVERNED_METRIC",
    "plan_origin": "l1_governed_metric",
    "ladder_rung": "l1",
    "abstained": False,
}


def _eval_pack():
    import eval_pack

    return eval_pack


def _pack_bucket(gold_rows: Any, predicted: Any, decision: str) -> str | None:
    """Reuse eval_pack.grade_rows. A missing library is not a score."""
    try:
        pack = _eval_pack()
    except ImportError:
        return None
    if gold_rows is None:
        return pack.grade_rows(
            {"columns": [], "rows": [], "alt": [], "ordered": False}, None, decision
        )
    item = {
        "columns": [f"c{i}" for i in range(len(gold_rows[0]))] if gold_rows else [],
        "rows": gold_rows,
        "alt": [],
        "ordered": False,
        "tie_expanded": False,
    }
    return pack.grade_rows(item, predicted, decision)


def _envelope_for_stub(stub: Mapping[str, Any]) -> dict[str, Any]:
    decision = str(stub.get("decision") or "")
    if decision == "abstain":
        return {"abstained": True, "badge": "ABSTAIN"}
    if decision in {"reconfirm", "askback"}:
        return {
            "reconfirm": {
                "suggested_question": str(stub.get("suggested") or "closest reading"),
                "token": "stub-token",
            }
        }
    path = str(stub.get("serve_path") or "ai")
    if path in {"rule", "L1", "compile", "l1_governed_metric"}:
        return dict(_RULE)
    return dict(_AI)


def optional_ts_ex(
    eval_root: Path | None,
    db_path: Path,
    pred_sql: str | None,
    gold_sql: str,
) -> dict[str, Any]:
    """Extra column. Vendors nothing. Apache-2.0 tree is used only when supplied."""
    if eval_root is None:
        return {
            "ts_ex": None,
            "ts_ex_status": "not_run",
            "ts_ex_reason": "test-suite-sql-eval not supplied",
        }
    if not pred_sql:
        return {
            "ts_ex": None,
            "ts_ex_status": "not_run",
            "ts_ex_reason": "no predicted sql",
        }
    root = eval_root.resolve()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        import evaluation as ts_eval  # type: ignore[import-not-found]
    except ImportError:
        return {
            "ts_ex": None,
            "ts_ex_status": "not_run",
            "ts_ex_reason": "test-suite-sql-eval import failed",
        }
    matcher = getattr(ts_eval, "eval_exec_match", None)
    if matcher is None:
        return {
            "ts_ex": None,
            "ts_ex_status": "not_run",
            "ts_ex_reason": "eval_exec_match missing",
        }
    try:
        matched = matcher(str(db_path), pred_sql, gold_sql, False, False, False)
    except TypeError:
        try:
            matched = matcher(str(db_path), pred_sql, gold_sql)
        except Exception as exc:
            return {
                "ts_ex": None,
                "ts_ex_status": "not_run",
                "ts_ex_reason": type(exc).__name__,
            }
    except Exception as exc:
        return {
            "ts_ex": None,
            "ts_ex_status": "not_run",
            "ts_ex_reason": type(exc).__name__,
        }
    return {
        "ts_ex": 1 if matched else 0,
        "ts_ex_status": "scored",
        "ts_ex_reason": "",
    }


def db_missing(question: Mapping[str, Any]) -> bool:
    return question.get("load_error") == "db_missing" or not question.get("db_path")


def grade_db_missing(question: Mapping[str, Any], *, arm: str, t_ms: float = 0.0) -> dict[str, Any]:
    """Keep the id in the EX denominator. Same code bird.run uses."""
    graded = classify(
        http_status=200,
        error=None,
        envelope=None,
        predicted=None,
        gold_rows=None,
        pred_error="db_missing",
        gold_error=None,
    )
    return {
        "id": question["id"],
        "dataset": question["dataset"],
        "db_id": question["db_id"],
        "arm": arm,
        "t_ms": t_ms,
        "pack_bucket": None,
        "ts_ex": None,
        "ts_ex_status": "not_run",
        "ts_ex_reason": "db_missing",
        **graded,
    }


def grade_predicted(
    question: Mapping[str, Any],
    *,
    predicted: Any,
    pred_error: str | None,
    envelope: Mapping[str, Any] | None,
    http_status: int | None,
    error: str | None,
    model_sql: str | None,
    t_ms: float,
    arm: str,
    ts_eval_root: Path | None = None,
) -> dict[str, Any]:
    """One record. Official EX is calculate_ex via score.classify."""
    if db_missing(question):
        return grade_db_missing(question, arm=arm, t_ms=t_ms)
    db_path = Path(str(question["db_path"]))
    gold_sql = str(question["gold_sql"])
    gold_rows, gold_error = execute_readonly(db_path, gold_sql)
    graded = classify(
        http_status=http_status,
        error=error,
        envelope=envelope,
        predicted=predicted,
        gold_rows=gold_rows,
        pred_error=pred_error,
        gold_error=gold_error,
        model_sql=model_sql,
    )
    if graded.get("ex") is None and predicted is not None and gold_rows is not None:
        graded["ex"] = calculate_ex(result_tuples(predicted), result_tuples(gold_rows))
    pack_decision = "answer"
    if graded.get("outcome") in {"ABSTAIN", "ASKBACK"}:
        pack_decision = "abstain" if graded.get("outcome") == "ABSTAIN" else "reconfirm"
    pack_bucket = _pack_bucket(gold_rows, predicted, pack_decision)
    extra = optional_ts_ex(ts_eval_root, db_path, model_sql, gold_sql)
    record = {
        "id": question["id"],
        "dataset": question["dataset"],
        "db_id": question["db_id"],
        "arm": arm,
        "t_ms": t_ms,
        "pack_bucket": pack_bucket,
        **graded,
        **extra,
    }
    return record


def grade_stub(question: Mapping[str, Any], *, ts_eval_root: Path | None = None) -> dict[str, Any]:
    stub = question.get("stub") if isinstance(question.get("stub"), dict) else {}
    t_ms = stub.get("t_ms")
    latency = float(t_ms) if isinstance(t_ms, (int, float)) and not isinstance(t_ms, bool) else 0.0
    decision = str(stub.get("decision") or "")
    sql = stub.get("sql") if isinstance(stub.get("sql"), str) else None
    env = _envelope_for_stub(stub)
    db_path = Path(str(question["db_path"]))
    predicted: Any = None
    pred_error: str | None = None
    if decision == "error":
        pred_error = str(stub.get("error") or "stub_error")
    elif sql:
        predicted, pred_error = execute_readonly(db_path, sql)
    elif decision not in {"abstain", "reconfirm", "askback"}:
        pred_error = "empty_sql"
    return grade_predicted(
        question,
        predicted=predicted,
        pred_error=pred_error,
        envelope=env,
        http_status=200,
        error=None,
        model_sql=sql,
        t_ms=latency,
        arm="stub",
        ts_eval_root=ts_eval_root,
    )


def grade_offline(
    questions: list[dict[str, Any]], *, ts_eval_root: Path | None = None
) -> tuple[list[dict[str, Any]], int]:
    records = []
    expected = len(questions)
    for question in questions:
        stub = question.get("stub") if isinstance(question.get("stub"), dict) else {}
        if not stub:
            expected = len(questions)
            continue
        records.append(grade_stub(question, ts_eval_root=ts_eval_root))
    return records, expected


def _take_envelope(
    payload: Any, db_path: Path
) -> tuple[Any, str | None, dict[str, Any] | None, str | None]:
    if not isinstance(payload, dict):
        return None, "not_json", None, None
    env = payload
    used = env.get("sql_used")
    if isinstance(used, str) and used.strip():
        rows, err = execute_readonly(db_path, used)
        return rows, err, env, used
    if is_askback(env) or is_abstain(env):
        return None, None, env, None
    rows = env.get("rows")
    if isinstance(rows, list):
        return rows, None, env, None
    return None, "empty_sql", env, None


def grade_live_dms(
    question: Mapping[str, Any],
    *,
    post: Post,
    api_base: str,
    space_id: str,
    ts_eval_root: Path | None = None,
) -> dict[str, Any]:
    if db_missing(question):
        return grade_db_missing(question, arm="dms")
    started = time.perf_counter()
    body = {"question": question["question"], "space_id": space_id}
    status, payload = post(api_base.rstrip("/") + "/v1/chat/ask", body, {})
    t_ms = (time.perf_counter() - started) * 1000.0
    error = None
    if isinstance(payload, dict) and payload.get("error") == "transport":
        error = "transport"
    predicted, pred_error, env, sql = _take_envelope(payload, Path(str(question["db_path"])))
    return grade_predicted(
        question,
        predicted=predicted,
        pred_error=pred_error,
        envelope=env,
        http_status=status,
        error=error,
        model_sql=sql,
        t_ms=t_ms,
        arm="dms",
        ts_eval_root=ts_eval_root,
    )


def grade_live_plain(
    question: Mapping[str, Any],
    *,
    post: Post,
    ov_url: str,
    ov_headers: dict[str, str],
    ts_eval_root: Path | None = None,
) -> dict[str, Any]:
    if db_missing(question):
        return grade_db_missing(question, arm="plain")
    started = time.perf_counter()
    db_path = Path(str(question["db_path"]))
    body = baseline_body(str(question["question"]), schema_block(db_path))
    status, payload = post(ov_url.rstrip("/") + "/v1/chat/completions", body, ov_headers)
    t_ms = (time.perf_counter() - started) * 1000.0
    error = None
    if isinstance(payload, dict) and payload.get("error") == "transport":
        error = "transport"
    sql = sql_from_reply(payload) if isinstance(payload, dict) else ""
    predicted, pred_error = (None, "empty_sql")
    env: dict[str, Any] | None = None
    if sql.strip():
        predicted, pred_error = execute_readonly(db_path, sql)
        env = dict(_AI)
    return grade_predicted(
        question,
        predicted=predicted,
        pred_error=pred_error,
        envelope=env,
        http_status=status,
        error=error,
        model_sql=sql or None,
        t_ms=t_ms,
        arm="plain",
        ts_eval_root=ts_eval_root,
    )


def live_reachable(api_base: str, ov_url: str) -> tuple[bool, str]:
    if not api_base and not ov_url:
        return False, "no model reachable: DMS_API_BASE and OPENVAULT_URL empty"
    return True, ""


__all__ = [
    "db_missing",
    "grade_db_missing",
    "grade_offline",
    "grade_stub",
    "grade_live_dms",
    "grade_live_plain",
    "live_reachable",
    "post_json",
    "optional_ts_ex",
]

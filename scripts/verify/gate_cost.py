"""AI-FLOOR-01 gate cost: which DMS gate blocked an answer the raw model got right.

Two steps, one grader. Both arms are graded by ``grade52``'s own gold
(certified oracle SQL on a fresh ``ensure_demo_warehouse``) and its own
``compare_rows``. No second grader.

``raw`` is the control. One OpenVault call per question, role ``sql``. The
body names no provider and no model: OpenVault routes. The prompt is the
granted tables of the question's Space (columns, types, three sample rows)
and the question. The SQL that comes back runs read-only on the same fresh
warehouse the gold ran on. Prose, a non-SELECT, or a SQL error is ``ABSTAIN``
with its reason, not a guess.

``join`` reads a ``grade52`` artifact (the DMS arm) and the raw JSONL, and
writes ``gate_cost.json`` and ``gate_cost.md``. A gate-cost row is a question
where raw is CORRECT and DMS is not: the row names the DMS bucket and the
``abstain_reason`` code the envelope carried. With ``--capture`` (the armed
``grade52.armed.jsonl``) each row also carries the DMS SQL and the reconfirm
suggestion, so a case can be read, not only counted.

Traps (refusal_expected) and gold-broken questions are not gate cost: a DMS
refusal there is the product working. They are listed apart.

    python scripts/verify/gate_cost.py raw --out DIR [--pack DIR] [--only ID,...]
    python scripts/verify/gate_cost.py join --raw DIR/raw.jsonl --dms grade52.json \
        [--capture grade52.armed.jsonl] --out DIR

``raw`` needs ``OPENVAULT_URL`` and an ``ov_`` key in ``OPENVAULT_API_KEY`` or
``CORTEX_API_KEY``. Without them it exits 2 and writes nothing. The key is
never printed or written.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for _entry in (HERE, ROOT / "scripts"):
    if str(_entry) not in sys.path:
        sys.path.insert(0, str(_entry))

import grade52  # noqa: E402
from bench.bird.baseline import copied_model, reject_model_keys, sql_from_reply  # noqa: E402

ROLE = "sql"
#: OpenVault accepts these roles and 422s any other. The body never names a model.
OV_ROLES = frozenset({"sql", "tool", "reason", "summarize", "grain", "ontology"})
SAMPLE_ROWS = 3
EXIT_CONFIG = 2
RAW_CORRECT = grade52.BUCKET_CORRECT
# DMS buckets that count as the product answering right.
DMS_RIGHT = frozenset({grade52.BUCKET_CORRECT, grade52.BUCKET_CORRECT_AFTER_YES})
_SYSTEM = (
    "You write one DuckDB SELECT that answers the question from the schema. "
    "Use only the tables and columns shown. Return the SQL only, no prose."
)

PostJson = Callable[[str, dict[str, Any], dict[str, str]], tuple[int, Any]]


# ---------------------------------------------------------------- raw control


def schema_text(con: Any, tables: Sequence[str]) -> str:
    """Names, types and three sample rows per granted table. Nothing else."""
    blocks: list[str] = []
    for table in tables:
        cols = con.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name = ? ORDER BY ordinal_position",
            [table],
        ).fetchall()
        if not cols:
            continue
        head = f"TABLE {table} (" + ", ".join(f"{name} {kind}" for name, kind in cols) + ")"
        cur = con.execute(f'SELECT * FROM "{table}" LIMIT {SAMPLE_ROWS}')  # noqa: S608
        names = [str(item[0]) for item in cur.description or []]
        rows = [dict(zip(names, row, strict=True)) for row in cur.fetchall()]
        sample = json.dumps(rows, default=str, ensure_ascii=True)
        blocks.append(f"{head}\n-- sample rows: {sample}")
    return "\n\n".join(blocks)


def raw_body(question: str, schema: str, role: str = ROLE) -> dict[str, Any]:
    """One chat body for an OpenVault role. A provider or model key raises.

    MEASURE-ARMED-01 sends raw through the same role DMS generate uses, so both
    arms take the real route; ``served_model`` on each row proves it."""
    if role not in OV_ROLES:
        raise SystemExit(f"gate_cost: not an OpenVault role: {role}")
    body: dict[str, Any] = {
        "role": role,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {
                "role": "user",
                "content": f"<schema>\n{schema}\n</schema>\n<question>{question}</question>",
            },
        ],
    }
    reject_model_keys(body)
    return body


def _http_post(url: str, body: dict[str, Any], headers: dict[str, str]) -> tuple[int, Any]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json", **headers}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as res:  # noqa: S310 - operator URL
            raw, status = res.read(), int(res.status)
    except urllib.error.HTTPError as exc:
        raw, status = exc.read(), int(exc.code)
    except (urllib.error.URLError, TimeoutError):
        return 0, {"error": "transport"}
    try:
        return status, json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError:
        return status, {"error": "not_json"}


def is_select(sql: str) -> bool:
    """One statement that reads. The read-only connection is the real guard."""
    text = sql.strip().rstrip(";").strip()
    if not text or ";" in text:
        return False
    head = text.split(None, 1)[0].casefold()
    return head in {"select", "with"}


def _space_tables(space_id: str) -> tuple[str, ...]:
    grade52._bootstrap()
    from dms_executor.demo_grants import DEMO_SPACE_GRANTS

    entry = DEMO_SPACE_GRANTS.get(space_id)
    return tuple(entry[1]) if entry else ()


def grade_raw(
    con: Any,
    *,
    gold: list[dict[str, Any]] | None,
    gold_sql: str | None,
    sql: str,
    as_of: str,
) -> dict[str, Any]:
    """Run the raw SQL read-only and grade it with grade52.compare_rows."""
    if not is_select(sql):
        return {"bucket": grade52.BUCKET_ABSTAIN, "reason": "not_a_select", "n": 0}
    try:
        rows = grade52._execute(con, sql, as_of)
    except Exception as exc:  # noqa: BLE001 - the class name is the record
        return {
            "bucket": grade52.BUCKET_ABSTAIN,
            "reason": f"sql_error:{type(exc).__name__}",
            "n": 0,
        }
    if gold is None:
        return {"bucket": "UNGRADED", "reason": "no_gold", "n": len(rows)}
    keys = grade52.order_keys(gold_sql) if gold_sql else None
    bucket, reason = grade52.compare_rows(gold, rows, ordered=keys is not None, order_keys=keys)
    return {"bucket": bucket, "reason": reason, "n": len(rows)}


def run_raw(
    out: Path,
    *,
    ov_url: str,
    headers: dict[str, str],
    post: PostJson = _http_post,
    only: frozenset[str] = frozenset(),
    role: str = ROLE,
) -> Path:
    """One raw shot per question. Appends to ``out/raw.jsonl``; finished ids are skipped."""
    grade52._bootstrap()
    pack = grade52._load_yaml(grade52.PACK_PATH)
    oracle_doc = grade52._load_yaml(grade52.ORACLE_PATH).get("oracles") or {}
    spaces = pack.get("spaces") or {}
    out.mkdir(parents=True, exist_ok=True)
    dest = out / "raw.jsonl"
    prior = load_jsonl(dest) if dest.exists() else []
    roles = {str(row.get("role") or ROLE) for row in prior}
    if roles and roles != {role}:
        raise SystemExit(f"gate_cost raw: {dest} holds role {sorted(roles)}, not {role}")
    done = {row["id"] for row in prior}
    con, as_of, _ = grade52._open_warehouse(Path(tempfile.mkdtemp(prefix="gate-cost-")))
    try:
        for question in pack["questions"]:
            qid = str(question["id"])
            if qid in done or (only and qid not in only):
                continue
            oracle = oracle_doc.get(qid) if isinstance(oracle_doc, Mapping) else None
            trap = grade52._is_trap(question, oracle if isinstance(oracle, Mapping) else None)
            gold_sql = (
                None
                if trap
                else grade52._certified_sql(oracle if isinstance(oracle, Mapping) else None)
            )
            gold = grade52._execute(con, gold_sql, as_of) if gold_sql else None
            space_id = str(spaces.get(str(question["space"]), question["space"]))
            schema = schema_text(con, _space_tables(space_id))
            started = time.monotonic()
            status, payload = post(
                ov_url.rstrip("/") + "/v1/chat/completions",
                raw_body(str(question["question"]), schema, role),
                headers,
            )
            seconds = round(time.monotonic() - started, 2)
            record: dict[str, Any] = {
                "id": qid,
                "trap": trap,
                "gold_broken": gold_sql is None and not trap,
                "status": status,
                "seconds": seconds,
                "role": role,
                "served_model": copied_model(payload),
            }
            if status != 200:
                record.update(bucket="INFRA", reason=f"http_{status}", sql="", n=0)
            else:
                sql = sql_from_reply(payload)
                record["sql"] = sql
                record.update(grade_raw(con, gold=gold, gold_sql=gold_sql, sql=sql, as_of=as_of))
            usage = payload.get("usage") if isinstance(payload, dict) else None
            if isinstance(usage, dict):
                record["tokens"] = {
                    k: usage.get(k) for k in ("prompt_tokens", "completion_tokens") if k in usage
                }
            with dest.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, sort_keys=True, default=str) + "\n")
            print(f"raw {qid} {record['bucket']} {record.get('reason')} {seconds}s", flush=True)
    finally:
        con.close()
    return dest


# ---------------------------------------------------------------------- join


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            item = json.loads(line)
            if isinstance(item, dict):
                rows.append(item)
    return rows


def _capture_by_id(path: Path | None) -> dict[str, Mapping[str, Any]]:
    if path is None:
        return {}
    out: dict[str, Mapping[str, Any]] = {}
    for row in load_jsonl(path):
        if "id" in row and isinstance(row.get("env"), Mapping):
            out[str(row["id"])] = row
    return out


def _head_code(text: str) -> str:
    """``unknown_measure: no measure named 'x'`` -> ``unknown_measure``. A sentence stays."""
    head = text.strip().split(":", 1)[0].strip()
    return head if head and " " not in head else text.strip()


def gate_of(case: Mapping[str, Any], record: Mapping[str, Any] | None = None) -> str:
    """The blocking reason code.

    The envelope's ``reconfirm.reason_code`` when the capture has one (the
    route name ``generated`` is not a reason), then ``abstain_reason``, then
    the bucket.
    """
    env = (record or {}).get("env") if isinstance(record, Mapping) else None
    if isinstance(env, Mapping):
        reconfirm = env.get("reconfirm")
        code = reconfirm.get("reason_code") if isinstance(reconfirm, Mapping) else None
        if isinstance(code, str) and code.strip():
            return _head_code(code)
        code = env.get("abstain_reason")
        if isinstance(code, str) and code.strip():
            return _head_code(code)
    code = case.get("abstain_code")
    if isinstance(code, str) and code.strip() and code.strip() != "generated":
        return _head_code(code)
    return str(case.get("bucket") or "unknown")


def _dms_detail(record: Mapping[str, Any] | None) -> dict[str, Any]:
    if not record:
        return {}
    env = record.get("env") or {}
    reconfirm = env.get("reconfirm") if isinstance(env.get("reconfirm"), Mapping) else {}
    detail = {
        "dms_reason_full": str(
            (reconfirm or {}).get("reason_code") or env.get("abstain_reason") or ""
        ),
        "dms_reason_text": str((reconfirm or {}).get("reason_text") or "")[:300],
        "dms_sql": env.get("sql_used") or "",
        "dms_route": env.get("route"),
        "dms_suggested": (reconfirm or {}).get("suggested_question") or "",
        "dms_answer": str(env.get("answer") or env.get("text") or "")[:300],
    }
    return {key: value for key, value in detail.items() if value}


UNATTRIBUTED = "unattributed"
COST_UNKNOWN = "cost_unknown"
_CONTEXT_MISS = ("binder", "unknown_column", "referenced column", "does not exist")
_TIMEOUT = ("timeout", "deadline", "timed_out")


def served_models(env: Mapping[str, Any]) -> list[str]:
    """provider/model of every generate leg that reported one, else the envelope's."""
    legs = (env.get("generate_legs") or {}).get("legs") if isinstance(env, Mapping) else None
    out = [
        f"{leg.get('served_provider')}/{leg.get('served_model')}"
        for leg in legs or []
        if isinstance(leg, Mapping) and leg.get("served_model")
    ]
    if not out and isinstance(env, Mapping) and env.get("served_model"):
        out = [f"{env.get('served_provider')}/{env.get('served_model')}"]
    return out or [UNATTRIBUTED]


def ask_cost(env: Mapping[str, Any]) -> tuple[float | None, str]:
    """The envelope's stamped USD (COST-STAMP-01). Absent is cost_unknown, never 0."""
    value = env.get("cost_usd") if isinstance(env, Mapping) else None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value), "stamped"
    return None, COST_UNKNOWN


def wall_ms(record: Mapping[str, Any] | None) -> float | None:
    spans = ((record or {}).get("timings") or {}).get("spans_ms") or {}
    total = spans.get("total") if isinstance(spans, Mapping) else None
    return round(float(total), 1) if isinstance(total, (int, float)) else None


def failure_class(gate: str, record: Mapping[str, Any] | None) -> str:
    """context_miss (binder / unknown column), non_answer (all-NULL or capped rows),
    timeout, else the gate itself."""
    env = (record or {}).get("env") or {}
    text = " ".join(
        str(x)
        for x in (
            gate,
            env.get("abstain_reason"),
            (env.get("reconfirm") or {}).get("reason_code")
            if isinstance(env.get("reconfirm"), Mapping)
            else "",
            env.get("error"),
        )
        if x
    ).casefold()
    if any(hint in text for hint in _CONTEXT_MISS):
        return "context_miss"
    rows = env.get("rows")
    if (
        isinstance(rows, list)
        and rows
        and all(isinstance(row, Mapping) and all(v is None for v in row.values()) for row in rows)
    ):
        return "non_answer"
    if env.get("row_cap_hit") or env.get("truncated"):
        return "non_answer"
    if any(hint in text for hint in _TIMEOUT):
        return "timeout"
    return gate


def join(
    raw_rows: Sequence[Mapping[str, Any]],
    dms_report: Mapping[str, Any],
    capture: Mapping[str, Mapping[str, Any]] | None = None,
    questions: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Raw-correct and DMS-not-right, by gate. Traps and gold-broken stay apart."""
    raw_by = {str(row["id"]): row for row in raw_rows}
    dms_by = {str(case["id"]): case for case in dms_report.get("cases") or []}
    capture = capture or {}
    questions = questions or {}
    rows: list[dict[str, Any]] = []
    dms_only: list[str] = []
    excluded: list[str] = []
    missing = sorted(set(dms_by) ^ set(raw_by))
    dms_served: Counter[str] = Counter()
    raw_served: Counter[str] = Counter()
    both = raw_right = dms_right = 0
    for qid, case in dms_by.items():
        raw = raw_by.get(qid)
        if raw is None:
            continue
        if raw.get("trap") or raw.get("gold_broken"):
            excluded.append(qid)
            continue
        r_ok = raw.get("bucket") == RAW_CORRECT
        d_ok = case.get("bucket") in DMS_RIGHT
        raw_right += r_ok
        dms_right += d_ok
        both += r_ok and d_ok
        if d_ok and not r_ok:
            dms_only.append(qid)
        record = capture.get(qid)
        env = (record or {}).get("env") or {}
        served = served_models(env) if record else [UNATTRIBUTED]
        dms_served.update(served)
        if raw.get("served_model"):
            raw_served[str(raw["served_model"])] += 1
        if r_ok and not d_ok:
            gate = gate_of(case, record)
            cost, cost_status = ask_cost(env)
            rows.append(
                {
                    "id": qid,
                    "question": questions.get(qid, ""),
                    "gate": gate,
                    "class": failure_class(gate, record),
                    "dms_served": served,
                    "raw_served": raw.get("served_model"),
                    "wall_ms": wall_ms(record),
                    "cost_usd": cost,
                    "cost_status": cost_status,
                    "dms_bucket": case.get("bucket"),
                    "dms_reason": case.get("reason"),
                    "raw_sql": raw.get("sql", ""),
                    "raw_n": raw.get("n"),
                    **_dms_detail(capture.get(qid)),
                }
            )
    by_gate = Counter(row["gate"] for row in rows)
    same_model = set(raw_served) == set(dms_served) and UNATTRIBUTED not in dms_served
    return {
        "raw_served": dict(raw_served.most_common()),
        "dms_served": dict(dms_served.most_common()),
        "same_model": same_model,
        "by_class": dict(Counter(row["class"] for row in rows).most_common()),
        "cost_unknown": sum(1 for row in rows if row["cost_status"] == COST_UNKNOWN),
        "dms_sha": dms_report.get("dms_sha"),
        "cortex_sha": dms_report.get("cortex_sha"),
        "dms_run": dms_report.get("run"),
        "graded": sum(1 for qid in dms_by if qid in raw_by) - len(excluded),
        "raw_correct": raw_right,
        "dms_correct": dms_right,
        "both_correct": both,
        "gate_cost_n": len(rows),
        "dms_only": sorted(dms_only),
        "excluded_traps_or_gold_broken": sorted(excluded),
        "missing": missing,
        "by_gate": dict(by_gate.most_common()),
        "rows": sorted(rows, key=lambda row: (-by_gate[row["gate"]], row["gate"], row["id"])),
    }


def render_md(table: Mapping[str, Any]) -> str:
    lines = [
        f"gate_cost dms_sha={table.get('dms_sha')} cortex_sha={table.get('cortex_sha')}",
        "",
        f"graded={table['graded']} raw_correct={table['raw_correct']} "
        f"dms_correct={table['dms_correct']} both={table['both_correct']} "
        f"gate_cost={table['gate_cost_n']} dms_only={len(table['dms_only'])}",
        "",
        "| gate (abstain_reason or bucket) | n |",
        "|---|---|",
    ]
    lines += [f"| `{gate}` | {n} |" for gate, n in table["by_gate"].items()]
    served = (
        f"raw served: {table.get('raw_served') or '-'}; "
        f"DMS generate served: {table.get('dms_served') or '-'}"
    )
    if not table.get("same_model", True):
        served = "NOT SAME MODEL. " + served
    lines += ["", served, "", f"by class: {table.get('by_class') or {}}"]
    lines += [
        "",
        "| id | gate | class | DMS bucket | DMS served | wall ms | cost USD | raw SQL |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in table["rows"]:
        sql = " ".join(str(row.get("raw_sql") or "").split())
        cost = row.get("cost_usd") if row.get("cost_usd") is not None else row.get("cost_status")
        lines.append(
            f"| {row['id']} | `{row['gate']}` | {row.get('class')} | {row['dms_bucket']} "
            f"| {', '.join(row.get('dms_served') or [])} | {row.get('wall_ms')} | {cost} "
            f"| `{sql}` |"
        )
    if table["dms_only"]:
        lines += ["", "DMS right, raw not: " + ", ".join(table["dms_only"])]
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------- CLI


def _ov_headers() -> dict[str, str] | None:
    for name in ("OPENVAULT_API_KEY", "CORTEX_API_KEY"):
        raw = (os.environ.get(name) or "").strip()
        if raw.startswith("ov_"):
            return {"Authorization": "Bearer " + raw}
    return None


def _questions_text() -> dict[str, str]:
    pack = grade52._load_yaml(grade52.PACK_PATH)
    return {str(q["id"]): str(q.get("question") or "") for q in pack["questions"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    raw = sub.add_parser("raw")
    raw.add_argument("--out", type=Path, required=True)
    raw.add_argument("--pack", type=Path)
    raw.add_argument("--only", default="")
    raw.add_argument("--role", default=ROLE, help="OpenVault role; use the one DMS generate uses")
    jn = sub.add_parser("join")
    jn.add_argument("--raw", type=Path, required=True)
    jn.add_argument("--dms", type=Path, required=True)
    jn.add_argument("--capture", type=Path)
    jn.add_argument("--pack", type=Path)
    jn.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.pack is not None:
        grade52.use_pack(args.pack)
    if args.cmd == "raw":
        url = (os.environ.get("OPENVAULT_URL") or "").strip()
        headers = _ov_headers()
        if not url or headers is None:
            print("gate_cost raw: OPENVAULT_URL and an ov_ key are required", file=sys.stderr)
            return EXIT_CONFIG
        only = frozenset(item for item in args.only.split(",") if item)
        print(run_raw(args.out, ov_url=url, headers=headers, only=only, role=args.role))
        return 0
    table = join(
        load_jsonl(args.raw),
        json.loads(args.dms.read_text(encoding="utf-8")),
        _capture_by_id(args.capture),
        _questions_text(),
    )
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "gate_cost.json").write_text(
        json.dumps(table, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    md = render_md(table)
    (args.out / "gate_cost.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

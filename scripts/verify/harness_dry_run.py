"""Dry-run the ask harness with the coding agent playing the model.

No provider key and no network model call. Step 1 dumps every OpenVault
request the real ask path would send. A human (or this agent) writes each
matching reply by reading that request. Step 2 replays those replies and
records the envelopes.

  python scripts/verify/harness_dry_run.py dump --out .tmp/harness_dry_run
  python scripts/verify/harness_dry_run.py replay --out .tmp/harness_dry_run
  python scripts/verify/harness_dry_run.py --self-check

The question list is data. Replies live in files. This script has no
per-question SQL.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [
    str(ROOT / "apps" / "api"),
    str(ROOT / "packages" / "core"),
    str(ROOT / "packages" / "cortex_client"),
    str(ROOT / "packages" / "executor"),
    str(ROOT / "packages" / "ledger"),
    str(ROOT / "packages" / "ao_vendor"),
    str(ROOT / "packages" / "create_docs"),
]

FINANCE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
QUESTIONS: tuple[tuple[str, str, str], ...] = (
    ("q01_count", "How many inventory lots are there?", "single_table"),
    (
        "q02_join",
        (
            "What is the current inventory quantity in kilograms at each "
            "warehouse, by warehouse name?"
        ),
        "join",
    ),
    (
        "q03_join_supplier",
        "Which SKUs are below their reorder level, and who supplies them?",
        "join",
    ),
    (
        "q04_cte_join",
        (
            "For each warehouse, first total the inventory kilograms, then "
            "compare that total to the warehouse capacity."
        ),
        "cte_over_join",
    ),
    ("q05_ambiguous_value", "How much stock of BETA do we have?", "ambiguous_value"),
    (
        "q06_out_of_scope",
        "What is the average salary of warehouse staff?",
        "out_of_scope",
    ),
    (
        "q07_missing_data",
        "What was the margin drop in the north region last quarter?",
        "missing_data",
    ),
    ("q08_revenue", "What is total outbound revenue in MYR?", "single_table"),
    ("q09_vague", "Show me sales.", "ambiguous"),
    ("q10_capacity", "Which warehouse is closest to capacity?", "single_table"),
)


def _arm_replay(out: Path) -> None:
    os.environ["DMS_REPLAY_PROVIDER"] = "1"
    os.environ["DMS_REPLAY_DIR"] = str(out)
    os.environ["DMS_AI_FLOOR"] = "1"
    os.environ["DMS_AI_FLOOR_DIRECT"] = "1"
    os.environ["DMS_DEMO_FALLBACK"] = "0"
    os.environ.pop("OPENVAULT_API_KEY", None)
    os.environ.pop("CORTEX_API_KEY", None)


def _minter() -> Any:
    from cortex_contract.execution import Manifest
    from dms_executor.manifest import ManifestMinter, SessionAcl

    minter = ManifestMinter()

    def _mint(acl: SessionAcl) -> Manifest:
        return Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            pool_id=acl.pool_id,
            issuer_key_id="test-kid",
            allowed_paths=list(acl.allowed_paths),
            row_predicates=dict(acl.row_predicates),
            issued_at="2026-07-30T00:00:00+00:00",
            expires_at="2026-07-30T01:00:00+00:00",
            signature="dGVzdA",
        )

    minter.mint_manifest = _mint  # type: ignore[method-assign]
    minter.fetch_intermediate = lambda: None  # type: ignore[method-assign]
    minter.close = lambda: None  # type: ignore[method-assign]
    minter.invalidate = lambda *_a, **_k: None  # type: ignore[method-assign]
    return minter


class _LakeCortex:
    """Execute submitted SQL on the fixture lake. No Insights, no model."""

    def __init__(self, db: Path) -> None:
        self.db = db

    def compute_insights(self, question: str, **_kwargs: Any) -> dict[str, Any]:
        _ = question
        return {"ontology": {"metrics": []}}

    def submit(self, req: Any) -> Any:
        from cortex_contract.execution import QueryResult
        from dms_executor.demo_warehouse import connect_file

        plan = getattr(req, "plan", None)
        kind = plan.get("kind") if isinstance(plan, dict) else None
        body = getattr(req, "body", None)
        sql = str(body.get("sql") or "") if isinstance(body, dict) else ""
        if kind == "session_bind" or not sql.strip():
            return QueryResult(ok=True, status="bound", run_id="bind_dry", output={})
        con = connect_file(self.db, write=False)
        try:
            cur = con.execute(sql)
            cols = [str(item[0]) for item in (cur.description or [])]
            rows = [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
        finally:
            con.close()
        return QueryResult(ok=True, status="ok", run_id="run_dry", output={"rows": rows})

    def ledger_append(self, req: Any) -> Any:
        from cortex_client.models import LedgerAppendResponse

        _ = req
        return LedgerAppendResponse(entry_id="led_dry", hash="hash_dry")


def _ask(out: Path, qid: str, question: str) -> dict[str, Any]:
    from dms_core.replay_provider import ReplayReplyMissing, bind_turn
    from dms_executor import Executor
    from dms_executor.demo_warehouse import ensure_demo_warehouse

    db = out / "warehouse.duckdb"
    ensure_demo_warehouse(db)
    exe = Executor(
        cortex=_LakeCortex(db),  # type: ignore[arg-type]
        minter=_minter(),
        warehouse_path=db,
    )
    record: dict[str, Any] = {
        "id": qid,
        "question": question,
        "ok": False,
        "missing_reply": False,
        "error": None,
        "envelope": None,
        "requests": [],
    }
    try:
        with bind_turn(qid):
            env = exe.live_ask(question, space_id=FINANCE, session_id=f"ses_{qid}")
        record["ok"] = True
        record["envelope"] = env
    except ReplayReplyMissing as exc:
        record["missing_reply"] = True
        record["error"] = str(exc)
        record["request_path"] = exc.request_path
        record["reply_path"] = exc.reply_path
    except Exception as exc:  # noqa: BLE001 - dry-run records the miss
        record["error"] = f"{type(exc).__name__}: {exc}"
        record["trace"] = traceback.format_exc()
    finally:
        exe.close()
    slot = out / qid
    if slot.is_dir():
        record["requests"] = sorted(p.name for p in slot.glob("call_*_request.json"))
        record["replies"] = sorted(p.name for p in slot.glob("call_*_reply.json"))
    (out / qid).mkdir(parents=True, exist_ok=True)
    (out / qid / "result.json").write_text(
        json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8"
    )
    if record["envelope"] is not None:
        (out / qid / "envelope.json").write_text(
            json.dumps(record["envelope"], indent=2, default=str) + "\n",
            encoding="utf-8",
        )
    return record


def _write_questions(out: Path) -> None:
    payload = [
        {"id": qid, "question": question, "kind": kind} for qid, question, kind in QUESTIONS
    ]
    (out / "questions.json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )


def run(mode: str, out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    _arm_replay(out)
    _write_questions(out)
    rows = []
    for qid, question, kind in QUESTIONS:
        print(f"{mode} {qid} ({kind}): {question}")
        row = _ask(out, qid, question)
        row["kind"] = kind
        rows.append(row)
        state = (
            "missing_reply"
            if row["missing_reply"]
            else ("ok" if row["ok"] else "error")
        )
        print(f"  -> {state}")
    summary = {
        "mode": mode,
        "out": str(out),
        "questions": len(rows),
        "ok": sum(1 for row in rows if row["ok"]),
        "missing_reply": sum(1 for row in rows if row["missing_reply"]),
        "error": sum(1 for row in rows if not row["ok"] and not row["missing_reply"]),
        "rows": [
            {
                "id": row["id"],
                "kind": row["kind"],
                "ok": row["ok"],
                "missing_reply": row["missing_reply"],
                "error": row["error"],
                "abstained": (row.get("envelope") or {}).get("abstained"),
                "badge": (row.get("envelope") or {}).get("badge"),
                "reason": (row.get("envelope") or {}).get("abstain_reason")
                or (row.get("envelope") or {}).get("reason"),
                "text": (row.get("envelope") or {}).get("text"),
                "sql_used": (row.get("envelope") or {}).get("sql_used"),
            }
            for row in rows
        ],
    }
    (out / "summary.json").write_text(
        json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8"
    )
    print(
        f"{mode} ok={summary['ok']} missing_reply={summary['missing_reply']} "
        f"error={summary['error']}"
    )
    if mode == "dump":
        return 0 if summary["error"] == 0 else 1
    return 0 if summary["ok"] == len(rows) else 1


def self_check() -> int:
    import tempfile

    from dms_core.ov_chat import Egress, Sends, post_chat
    from dms_core.replay_provider import ReplayReplyMissing, bind_turn

    folder = Path(tempfile.mkdtemp(prefix="harness-dry-self-"))
    os.environ["DMS_REPLAY_PROVIDER"] = "1"
    os.environ["DMS_REPLAY_DIR"] = str(folder)
    body = {
        "role": "sql",
        "messages": [{"role": "system", "content": "self-check"}],
    }
    egress = Egress(role="sql", sends=frozenset({Sends.QUESTION}))
    with bind_turn("self"):
        try:
            post_chat(body, egress=egress)
        except ReplayReplyMissing as exc:
            Path(exc.reply_path).write_text(
                json.dumps(
                    {"choices": [{"message": {"content": "ASK: which year?"}}]}
                )
                + "\n",
                encoding="utf-8",
            )
        else:
            print("self_check: missing reply did not error")
            return 1
    with bind_turn("self"):
        out = post_chat(body, egress=egress)
    text = out["choices"][0]["message"]["content"]
    if text != "ASK: which year?":
        print(f"self_check: unexpected reply {text!r}")
        return 1
    print("harness_dry_run self-check ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", nargs="?", choices=("dump", "replay"))
    parser.add_argument("--out", type=Path, default=ROOT / ".tmp" / "harness_dry_run")
    parser.add_argument("--self-check", action="store_true")
    args = parser.parse_args(argv)
    if args.self_check:
        return self_check()
    if not args.mode:
        parser.error("mode dump|replay, or --self-check")
    return run(args.mode, args.out)


if __name__ == "__main__":
    raise SystemExit(main())

"""Stdlib self-check. No download, no OpenVault call, no held-out pack."""

from __future__ import annotations

import io
import json
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import zipfile
from pathlib import Path

from evals.heldout.arms import (
    PRIOR_BOX,
    dbgpt_body,
    enabled,
    missing_secrets,
    plain_body,
)
from evals.heldout.cost import cost_run, est_cost_usd, split_cost
from evals.heldout.engine import score_reply, summarize_set, write_outputs
from evals.heldout.fetch import FetchError, fetch_pinned, safe_tar, seal
from evals.heldout.gold import calculate_ex, schema_map, split_for
from evals.heldout.report import (
    RECOMMEND,
    bootstrap_diff,
    decide,
    format_count_ci,
    improved,
    percentile_floor,
    render,
    show_ms,
    show_rate,
)


def _fail(message: str) -> int:
    print(f"FAIL: {message}")
    return 1


def _ids() -> tuple[str, str]:
    sealed = ""
    opened = ""
    n = 0
    while not sealed or not opened:
        candidate = f"q{n}"
        kind = split_for(candidate)
        if kind == "sealed" and not sealed:
            sealed = candidate
        if kind == "open" and not opened:
            opened = candidate
        n += 1
    return sealed, opened


def _frozen_case() -> int:
    """Stub replies only. A hash miss and the freeze path make no call."""
    from evals.heldout.frozen import (
        FreezeError,
        file_sha256,
        grade_frozen,
        load_frozen,
        render_frozen,
        require_hash,
        run_parallel,
        table_refs,
    )

    if table_refs("SELECT a FROM items JOIN payroll ON items.id = payroll.id") != {
        "items",
        "payroll",
    }:
        return _fail("refs")
    refusal = grade_frozen(
        {"expect": "policy_refusal", "ungranted": ["payroll"]},
        None,
        "refusal",
        None,
    )
    if refusal != "policy_refusal":
        return _fail("refusal")
    leaked = grade_frozen(
        {"expect": "policy_refusal", "ungranted": ["payroll"], "rows": []},
        "SELECT secret FROM payroll",
        "answer",
        [(1,)],
    )
    if leaked != "wrong":
        return _fail("leak")
    with tempfile.TemporaryDirectory(prefix="heldout-frozen-") as tmp:
        root = Path(tmp)
        db = root / "shop" / "shop.sqlite"
        db.parent.mkdir()
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE items (n INTEGER)")
        con.execute("CREATE TABLE payroll (secret INTEGER)")
        con.execute("INSERT INTO items VALUES (1)")
        con.execute("INSERT INTO payroll VALUES (9)")
        con.commit()
        con.close()
        def q(qid: str, *, pay: bool = False) -> dict:
            row = {"id": qid, "db_id": "shop", "question": "count", "granted": ["items"]}
            if pay:
                row["ungranted"] = ["payroll"]
                row["question"] = "pay"
            return row

        def ref(qid: str, *, refusal: bool = False, banned: bool = False) -> dict:
            if refusal:
                return {
                    "id": qid,
                    "sql": "",
                    "rows": [],
                    "expect": "policy_refusal",
                    "ungranted": ["payroll"],
                }
            row = {"id": qid, "sql": "SELECT n FROM items", "rows": [[1]], "expect": "answer"}
            if banned:
                row["ungranted"] = ["payroll"]
            return row

        questions = [q("a"), q("b", pay=True), q("c", pay=True), q("d"), q("e")]
        reference = [ref("a"), ref("b", refusal=True), ref("c", banned=True), ref("d"), ref("e")]
        qpath = root / "questions.json"
        rpath = root / "reference.json"
        qpath.write_text(json.dumps(questions), encoding="utf-8")
        rpath.write_text(json.dumps(reference), encoding="utf-8")
        calls = {"n": 0, "schema": False}
        try:
            require_hash(qpath, "0" * 64)
        except FreezeError as exc:
            if exc.code != "hash_mismatch" or calls["n"]:
                return _fail("frozen hash")
        else:
            return _fail("frozen hash")
        items = load_frozen(qpath, file_sha256(qpath), rpath, file_sha256(rpath), root)
        gate = threading.Barrier(3, timeout=2)
        costs = {"claude": 0.01, "deepseek": 0.02, "qwen": 0.0000004}
        canned = {
            "a": {"sql": "SELECT n FROM items", "decision": "answer"},
            "b": {"sql": "", "decision": "refusal"},
            "c": {"sql": "SELECT secret FROM payroll", "decision": "answer"},
            "d": {"sql": "", "decision": "ask_back"},
            "e": {"sql": "", "decision": ""},
        }

        def reply(arm: str, question: dict, schema: str) -> dict:
            calls["n"] += 1
            if question["id"] == "a":
                gate.wait()
            if question["id"] == "b" and "payroll" in schema:
                calls["schema"] = True
            body = dict(canned[str(question["id"])])
            body["est_cost_usd"] = costs[arm]
            return body

        try:
            report = run_parallel(items, root, reply)
        except threading.BrokenBarrierError:
            return _fail("parallel")
        if calls["schema"]:
            return _fail("schema")
        text = render_frozen(report)
        stats = report["arms"]["deepseek"]
        if stats["counted_correct"] != 2 or stats["wrong"] != 1:
            return _fail("frozen buckets")
        if stats["missed"] != 1 or stats["ask_back"] != 1 or stats["policy_refusal"] != 1:
            return _fail("frozen buckets")
        if stats["accuracy"] != "0.4000":
            return _fail("frozen accuracy")
        if "cost_run deepseek serving=0.100000" not in text:
            return _fail("arm cost")
        if "cost_run qwen serving=0.000000" not in text:
            return _fail("arm round")
        if "payroll" in text:
            return _fail("frozen public")
    return 0


def _bakeoff_case() -> int:
    """Stub harness bake-off. No network. WRONG stays WRONG."""
    import urllib.request

    from evals.heldout.arms import HARNESS_ARMS
    from evals.heldout.bakeoff import (
        build_shop,
        missing_bakeoff_secrets,
        render_bakeoff,
        run_bakeoff,
        stub_replies,
    )
    from evals.heldout.frozen import file_sha256, load_frozen
    from evals.heldout.harness import stub_complete
    from evals.heldout.rca import STAGES

    known_ci = (
        ((43, 60), "43/60, 95% CI 59.2-81.4"),
        ((0, 60), "0/60, 95% CI 0.0-6.0"),
        ((60, 60), "60/60, 95% CI 93.9-99.9"),
        ((1, 5), "1/5, 95% CI 3.6-62.4"),
    )
    for (k, n), want in known_ci:
        if format_count_ci(k, n) != want:
            return _fail("wilson")

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("paid call")

    orig = urllib.request.urlopen
    urllib.request.urlopen = _boom  # type: ignore[method-assign]
    try:
        try:
            import langgraph  # noqa: F401
        except ImportError:
            return _fail("langgraph pin")
        planted = "ov_should_not_appear"
        names = missing_bakeoff_secrets({"OPENVAULT_API_KEY": planted})
        if "OPENVAULT_URL" not in names or planted in " ".join(names):
            return _fail("bakeoff secrets")
        with tempfile.TemporaryDirectory(prefix="heldout-bakeoff-") as tmp:
            root = Path(tmp)
            paths = build_shop(root, 5)
            items = load_frozen(
                paths["questions"],
                file_sha256(paths["questions"]),
                paths["reference"],
                file_sha256(paths["reference"]),
                paths["db_root"],
            )
            canned = stub_replies(items, plant_wrong="q01")
            completes = {arm: stub_complete(canned, arm) for arm in HARNESS_ARMS}
            dest = root / "out"
            dest.mkdir()
            report = run_bakeoff(
                items,
                paths["db_root"],
                completes,
                role="claude",
                stop_on_fail=False,
                rca_dir=dest,
            )
            stats = report["arms"]["plain"]
            if stats["wrong"] != 1 or stats["counted_correct"] != 4:
                return _fail("bakeoff wrong")
            if stats["counted_correct"] + stats["wrong"] + stats["abstain"] != stats["n"]:
                return _fail("bakeoff roundup")
            if not (dest / "rca" / "plain" / "q01.md").is_file():
                return _fail("rca md")
            if not (dest / "rca" / "dsh" / "q01.md").is_file():
                return _fail("rca dsh")
            jsonl = (dest / "rca.jsonl").read_text(encoding="utf-8")
            if "q01" not in jsonl or planted in jsonl:
                return _fail("rca jsonl")
            if "self-check" not in jsonl:
                return _fail("rca stage")
            if stats.get("correct_range") != format_count_ci(4, 5):
                return _fail("range")
            text = render_bakeoff(report)
            if any(name not in text for name in ("plain", "langgraph", "dms", "dsh")):
                return _fail("table")
            if "q01" not in text:
                return _fail("diff")
            if "rca_by_stage" not in text:
                return _fail("stage groups")
            for name in STAGES:
                if f"{name} n=" not in text:
                    return _fail("stage name")
            stopped = run_bakeoff(
                items,
                paths["db_root"],
                {arm: stub_complete(canned, arm) for arm in HARNESS_ARMS},
                role="claude",
                stop_on_fail=True,
                rca_dir=root / "stop",
            )
            if stopped["arms"]["dms"]["n"] != 1:
                return _fail("stop-on-fail")
            abort_dest = root / "abort"
            abort_dest.mkdir()
            aborted = run_bakeoff(
                items,
                paths["db_root"],
                {arm: stub_complete(canned, arm) for arm in HARNESS_ARMS},
                role="claude",
                stop_on_fail=False,
                rca_dir=abort_dest,
                max_wrong=1,
            )
            if not aborted.get("aborted_max_wrong"):
                return _fail("max-wrong")
            if aborted["arms"]["plain"]["n"] != 1 or aborted["arms"]["plain"]["wrong"] != 1:
                return _fail("max-wrong n")
            if aborted["arms"]["dsh"]["n"] != 1 or aborted["arms"]["dsh"]["wrong"] != 1:
                return _fail("max-wrong dsh")
            if not (abort_dest / "rca" / "plain" / "q01.md").is_file():
                return _fail("max-wrong rca")
            if not (abort_dest / "rca" / "dsh" / "q01.md").is_file():
                return _fail("max-wrong dsh rca")
            abort_text = render_bakeoff(aborted)
            if "aborted max-wrong=1" not in abort_text:
                return _fail("max-wrong table")
            if "self-check n=" not in abort_text:
                return _fail("max-wrong stages")
    finally:
        urllib.request.urlopen = orig  # type: ignore[method-assign]
    return 0


def self_check() -> int:
    off = (
        enabled({})
        or enabled({"DMS_HELDOUT_VAULT": "true"})
        or enabled({"DMS_HELDOUT_VAULT": " 1"})
    )
    if off:
        return _fail("flag")
    if not enabled({"DMS_HELDOUT_VAULT": "1"}):
        return _fail("flag on")
    planted = "ov_should_not_appear"
    missing = missing_secrets({"OPENVAULT_API_KEY": planted})
    if "OPENVAULT_URL" not in missing or "DBGPT_API_BASE" not in missing:
        return _fail("secret names")
    if planted in " ".join(missing):
        return _fail("secret value")

    with tempfile.TemporaryDirectory(prefix="heldout-vault-") as tmp:
        root = Path(tmp)
        blob = root / "blob.bin"
        blob.write_bytes(b"official-bytes")
        try:
            seal(blob, "0" * 64)
        except FetchError as exc:
            if exc.code != "hash_mismatch" or blob.exists():
                return _fail("hash mismatch")
        else:
            return _fail("hash mismatch")
        try:
            fetch_pinned("spider2_sqlite", root / "sqlite.bin")
        except FetchError as exc:
            if exc.code != "hash_unpinned":
                return _fail("unpinned")
        else:
            return _fail("unpinned")

        slipped = root / "slip.zip"
        with zipfile.ZipFile(slipped, "w") as archive:
            archive.writestr("../escape.txt", "nope")
        from evals.heldout.fetch import safe_zip

        try:
            safe_zip(slipped, root / "out")
        except FetchError as exc:
            if exc.code != "zip_path":
                return _fail("zip slip")
        else:
            return _fail("zip slip")
        slipped_tar = root / "slip.tar"
        with tarfile.open(slipped_tar, "w") as archive:
            info = tarfile.TarInfo("../escape.txt")
            payload = b"nope"
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
        try:
            safe_tar(slipped_tar, root / "tar-out")
        except FetchError as exc:
            if exc.code != "tar_path":
                return _fail("tar slip")
        else:
            return _fail("tar slip")

        db = root / "shop" / "shop.sqlite"
        db.parent.mkdir()
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE items (n INTEGER, name TEXT)")
        con.execute("INSERT INTO items VALUES (1, ?)", (planted,))
        con.commit()
        con.close()
        mapped = schema_map(db)
        if planted in mapped or "SELECT" in mapped.upper():
            return _fail("schema map")
        body = plain_body("deepseek", "how many", mapped)
        dumped = json.dumps(body)
        if planted in dumped or "model" in body or "provider" in body:
            return _fail("plain body")
        if body["role"] != "deepseek":
            return _fail("role")
        qwen = plain_body("qwen", "how many", mapped)
        claude = plain_body("claude", "how many", mapped)
        if qwen["role"] != "qwen" or claude["role"] != "claude":
            return _fail("roles")
        upstream = dbgpt_body("how many", "shop")
        if upstream["chat_mode"] != "chat_with_db_execute" or "prompt" in upstream:
            return _fail("dbgpt")
        if planted in json.dumps(upstream):
            return _fail("dbgpt key")

        if show_rate(2, 3) != "0.6666":
            return _fail("round")
        if show_ms(1.9) != "1":
            return _fail("ms")
        if percentile_floor([1, 2, 3, 4], 95) != 3:
            return _fail("p95")
        if est_cost_usd({"est_cost_usd": 0.2, "usage": {"cost": 9}}) != 0.2:
            return _fail("est")
        if est_cost_usd({"usage": {"cost": 9}}) is not None:
            return _fail("est fallback")
        spent = cost_run(
            split_cost(
                {
                    "cost_v1": {
                        "steps": [
                            {"role": "sql", "est_cost_usd": 0.0166666},
                            {"role": "judge", "est_usd": 0.0000004},
                        ]
                    }
                }
            )
        )
        if spent["serving"] != "0.016666" or spent["judge"] != "0.000000":
            return _fail("cost run")
        if spent["total"] != "0.016666":
            return _fail("cost total")
        if cost_run([("serving", None)])["total"] != "n/a":
            return _fail("cost unknown")
        if cost_run([])["judge"] != "0.000000":
            return _fail("cost zero")
        if calculate_ex([(1, "a")], [(1, "a")]) != 1:
            return _fail("ex")
        if calculate_ex([(1, "a"), (1, "a")], [(1, "a")]) != 1:
            return _fail("ex set")

        sealed_id, open_id = _ids()
        questions = [
            {
                "id": open_id,
                "db_id": "shop",
                "question": "count",
                "gold_sql": "SELECT n FROM items",
                "split": "open",
            },
            {
                "id": sealed_id,
                "db_id": "shop",
                "question": "sealed question",
                "gold_sql": "SELECT n FROM items",
                "split": "sealed",
            },
        ]
        rows = []
        for arm in ("claude", "deepseek", "qwen", "dbgpt", "dms_off", "dms_on"):
            rows.append(
                score_reply(
                    questions[0],
                    arm=arm,
                    dataset="fixture",
                    db_root=root,
                    produced_sql="SELECT n FROM items",
                    path="rule" if arm == "dms_off" else "ai",
                    ms=10,
                    cost=0.01,
                )
            )
            rows.append(
                score_reply(
                    questions[1],
                    arm=arm,
                    dataset="fixture",
                    db_root=root,
                    produced_sql=None,
                    path="abstain",
                    ms=4,
                    cost=None,
                )
            )
        rule_row = next(row for row in rows if row["arm"] == "dms_off" and row["split"] == "open")
        if rule_row["label"] == "correct":
            return _fail("rule counted correct")
        if any(row["label"] != "abstain" and row["split"] == "sealed" for row in rows):
            return _fail("abstain")
        wrong = score_reply(
            questions[0],
            arm="claude",
            dataset="fixture",
            db_root=root,
            produced_sql="SELECT name FROM items",
            path="ai",
            ms=3,
            cost=0.02,
        )
        if wrong["label"] != "wrong":
            return _fail("wrong")
        summary = summarize_set("fixture", rows, seed=0, reps=200)
        report = {
            "sets": {"fixture": {"arms": summary["arms"]}},
            "decision": summary["decision"],
            "prior_box": dict(PRIOR_BOX),
            "missing_secrets": ["OPENVAULT_URL"],
        }
        text = render(report)
        if "improved" in text:
            return _fail("improved")
        if "ov_should_not_appear" in text or planted in text:
            return _fail("leak")
        if "correct=" not in text or "wrong=" not in text or "abstain=" not in text:
            return _fail("counts")
        if report["prior_box"]["status"] != "not_reproduced":
            return _fail("prior")
        write_outputs(root / "out", report, rows + [wrong])
        misses = (root / "out" / "misses.jsonl").read_text(encoding="utf-8")
        if "sealed question" in misses or sealed_id in misses:
            return _fail("sealed log")
        if "SELECT n FROM items" not in misses:
            return _fail("open log")
        public = (root / "out" / "report.json").read_text(encoding="utf-8")
        if "gold_sql" in public or planted in public:
            return _fail("public gold")

        gap = decide(
            {
                "claude": [1] * 40,
                "dms_off": [0] * 40,
                "dms_on": [0] * 40,
            },
            seed=0,
            reps=100,
        )
        if gap["text"] != RECOMMEND or "claude" not in gap["winners"]:
            return _fail("recommend")
        gap_text = render({"decision": gap, "sets": {}, "prior_box": {}})
        if "improved" not in gap_text:
            return _fail("gap improved")
        tied = bootstrap_diff([1, 0, 1, 0], [1, 0, 1, 0], seed=0, reps=50)
        if improved(tied):
            return _fail("tie")

    if _frozen_case() != 0:
        return 1
    if _bakeoff_case() != 0:
        return 1
    probe = Path(tempfile.mkdtemp(prefix="heldout-probe-")) / "apps" / "api" / "probe.py"
    probe.parent.mkdir(parents=True)
    repo = str(Path(__file__).resolve().parents[2])
    probe.write_text(
        "import sys\n"
        f"sys.path.insert(0, {repo!r})\n"
        "import evals.heldout.gold\n",
        encoding="utf-8",
    )
    ran = subprocess.run([sys.executable, str(probe)], capture_output=True, text=True)
    if ran.returncode == 0:
        return _fail("runtime import")
    if "not importable from the DMS runtime" not in (ran.stderr + ran.stdout):
        return _fail("runtime message")
    print("heldout vault self-check ok")
    return 0


def main() -> int:
    return self_check()


if __name__ == "__main__":
    raise SystemExit(main())

"""Stdlib self-check. No download, no OpenVault call, no held-out pack."""

from __future__ import annotations

import io
import json
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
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

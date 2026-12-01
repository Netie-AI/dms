"""GRADER-VALUES-01. Served rows from envelopes, not the submit stub.

The buckets are disjoint and add up to 52. ops_spend_boundary is a certified
refusal, so it is not gold-broken. A submit-stub pack is not a score. The
exec-SQL stub is labelled stub-exec.

The number of record is ``test_grade52_copy_only_main``: real envelopes
captured from main on the COPY-only layout. ``test_grade52_synthetic_gold_as_served``
copies gold rows into envelopes. That plant is not a capture and not a score.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "verify"))

from grade52 import (  # noqa: E402
    _resolve_mode,
    grade_envelopes_path,
    grade_main,
    load_envelopes,
    path_counts,
    path_group,
    paths_line,
    product_sha,
    self_test,
    serve_path,
    stamp_contradiction,
    summary_line,
)

_GOLD_SERVED = [
    "cq_sales_top3_volume",
    "cq_sku_count",
    "cq_sku_count_by_category",
    "cq_supplier_ranking",
    "ops_sku_count",
    "ops_sku_count_by_category",
    "trap_categoty",
]
_MAIN_SHA = "57d85c529aa363825aaa566f12b8822fd76a4215"
# Not a product commit. Stamping main's sha here would quote this fixture as main.
_SYNTHETIC_SHA = "c" * 40
_SYNTHETIC_INCLUDED = (
    f"sha={_SYNTHETIC_SHA} pack_gold_served=included "
    "52: correct=23 wrong=0 reconfirm=0 clarify=0 abstain=20 refusal_ok=9 "
    "refusal_wrong=0 empty_gold=0 gold_broken=0 mode=served"
)
_SYNTHETIC_EXCLUDED = (
    f"sha={_SYNTHETIC_SHA} pack_gold_served=excluded "
    "45: correct=16 wrong=0 reconfirm=0 clarify=0 abstain=20 refusal_ok=9 "
    "refusal_wrong=0 empty_gold=0 gold_broken=0 mode=served"
)
_COPY_ONLY = ROOT / "tests" / "fixtures" / "ask_guide" / "copy_only_57d85c52.jsonl"
_COPY_ONLY_INCLUDED = (
    f"sha={_MAIN_SHA} layout=copy-only pack_gold_served=included "
    "52: correct=16 wrong=0 reconfirm=0 clarify=0 abstain=27 refusal_ok=9 "
    "refusal_wrong=0 empty_gold=0 gold_broken=0 mode=served"
)
_COPY_ONLY_EXCLUDED = (
    f"sha={_MAIN_SHA} layout=copy-only pack_gold_served=excluded "
    "45: correct=16 wrong=0 reconfirm=0 clarify=0 abstain=20 refusal_ok=9 "
    "refusal_wrong=0 empty_gold=0 gold_broken=0 mode=served"
)
_COPY_ONLY_PATHS = (
    "paths correct ai=0 rule=16 L1=16 unattributed=0 "
    "served ai=0 rule=16 L1=16 unattributed=0 stamp_contradiction=0"
)
_COPY_ONLY_CORRECT = [
    "cq_capacity_above_90",
    "cq_capacity_utilisation",
    "cq_cctv_wh_a",
    "cq_cold_storage",
    "cq_expired_items",
    "cq_low_stock_wh_a",
    "cq_spend_by_country",
    "cq_stock_value_by_category",
    "ops_capacity_above_90",
    "ops_capacity_utilisation",
    "ops_cctv_wh_a",
    "ops_cold_storage",
    "ops_expired_items",
    "ops_low_stock_wh_a",
    "ops_shipment_cost",
    "ops_stock_value",
]


def _buckets(report: dict) -> int:
    return (
        report["correct"]
        + report["wrong"]
        + report.get("reconfirm", 0)
        + report["abstain"]
        + report["refusal_ok"]
        + report["refusal_wrong"]
        + report["empty_gold"]
        + report["gold_broken"]
    )


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    return value


def test_grade52_self_test() -> None:
    plants = self_test()
    assert plants["renamed_column"] == "CORRECT"
    assert plants["dropped_row"] == "WRONG"
    assert plants["swapped_order"] == "WRONG"
    assert plants["ordered_shuffle"] == "WRONG"
    assert plants["unordered_shuffle"] == "CORRECT"
    assert plants["extra_column"] == "CORRECT"
    assert plants["duplicated_row"] == "WRONG"
    assert plants["tie_swap"] == "CORRECT"
    assert plants["tie_break"] == "WRONG"
    assert plants["limit_tie"] == "CORRECT"


def test_grade52_served_is_default() -> None:
    assert _resolve_mode(None) == "served"
    with pytest.raises(SystemExit, match="mode"):
        _resolve_mode("replay-only")
    with pytest.raises(SystemExit, match="add up"):
        summary_line(
            {
                "mode": "served",
                "dms_sha": "a" * 40,
                "pack_gold_served": "included",
                "n": 52,
                "correct": 23,
                "wrong": 0,
                "abstain": 21,
                "refusal_ok": 6,
                "refusal_wrong": 2,
                "empty_gold": 0,
                "gold_broken": 1,
            }
        )


def _abstain() -> dict[str, Any]:
    return {
        "badge": "ABSTAIN",
        "route": "abstain",
        "abstained": True,
        "rows": [],
    }


def _served(rows: Any) -> dict[str, Any]:
    """A served envelope that passes assert_envelope_valid around ``rows``."""
    from dms_executor.envelope import build_audit_receipt

    sql = "SELECT 1"
    badge = "L1_GOVERNED_METRIC"
    return {
        "badge": badge,
        "route": "governed_metric",
        "abstained": False,
        "rows": rows,
        "values": [{"label": "row_count", "value": len(rows)}],
        "sql_used": sql,
        "audit_id": "synthetic",
        "as_of": "2026-01-01T00:00:00Z",
        "audit_receipt": build_audit_receipt(
            abstained=False, badge=badge, rows=rows, sql_used=sql, assumptions=[]
        ),
    }


def _write_jsonl(path: Path, records: list[dict[str, Any]], sha: str) -> None:
    header = json.dumps({"dms_sha": sha})
    body = "".join(json.dumps(row) + "\n" for row in records)
    path.write_text(header + "\n" + body, encoding="utf-8")


def test_grade52_serve_path_stamps() -> None:
    """Contradictory stamps are unattributed. Compile with an empty model is rule.

    ``ontology_ranking`` and any ontology compile stamp are rule/compile,
    including when ``served_model`` is set.
    """
    contradictory = {
        "badge": "L1_GOVERNED_METRIC",
        "plan_origin": "generate_sql",
        "ladder_rung": "compile",
        "served_model": "some-model",
    }
    assert serve_path(contradictory) == "unattributed"
    assert serve_path({"served_model": "some-model"}) == "unattributed"
    compile_empty = {"ladder_rung": "compile", "served_model": ""}
    assert serve_path(compile_empty) == "compile"
    assert path_group(serve_path(compile_empty)) == "rule"
    ranking = {
        "badge": "L2_VALIDATED",
        "plan_origin": "ontology_ranking",
        "plan_source": "ontology_plan",
        "served_model": "some-model",
    }
    assert serve_path(ranking) == "compile"
    assert path_group(serve_path(ranking)) == "rule"
    assert serve_path({"plan_origin": "ontology_ranking"}) == "compile"
    assert (
        serve_path({"ladder_rung": "ontology_compile:where", "served_model": "some-model"})
        == "compile"
    )
    assert serve_path({"plan_source": "ontology_plan", "served_model": "some-model"}) == "compile"
    assert path_group("compile") == "rule"
    assert stamp_contradiction(ranking) is True
    assert stamp_contradiction({"plan_origin": "ontology_ranking"}) is False
    assert stamp_contradiction({"ladder_rung": "compile", "served_model": "m"}) is False
    line = paths_line(
        path_counts(
            [
                {
                    "bucket": "CORRECT",
                    "answered": True,
                    "serve_path": "compile",
                    "stamp_contradiction": True,
                },
                {
                    "bucket": "ABSTAIN",
                    "answered": False,
                    "serve_path": "unattributed",
                    "stamp_contradiction": True,
                },
            ]
        )
    )
    assert "compile=1" in line
    assert line.endswith("stamp_contradiction=2")
    assert serve_path(
        {
            "plan_origin": "ontology_ranking",
            "ladder_rung": "generate_sql",
            "served_model": "some-model",
        }
    ) == "unattributed"


def test_grade52_synthetic_gold_as_served(tmp_path: Path) -> None:
    """Synthetic gold-as-served. Not a POST /v1/chat/ask capture. Not main's score.

    Certified gold SQL is executed here and those rows are copied into
    ``env.rows``. The sha on the file is not the product commit.
    """
    import grade52

    grade52._bootstrap()
    pack = grade52._load_yaml(grade52.PACK_PATH)
    oracles = grade52._load_yaml(grade52.ORACLE_PATH)["oracles"]
    folder = tmp_path / "wh"
    folder.mkdir()
    con, as_of, _path = grade52._open_warehouse(folder)
    certified: list[tuple[str, list]] = []
    traps: list[str] = []
    broken: list[str] = []
    try:
        for question in pack["questions"]:
            qid = str(question["id"])
            oracle = oracles.get(qid)
            oracle_map = oracle if isinstance(oracle, dict) else None
            if grade52._is_trap(question, oracle_map):
                traps.append(qid)
                continue
            sql = grade52._certified_sql(oracle_map)
            if sql is None:
                broken.append(qid)
                continue
            certified.append((qid, grade52._execute(con, sql, as_of)))
    finally:
        con.close()
    assert len(certified) == 43
    assert len(traps) == 9
    assert broken == []
    assert "ops_spend_boundary" in traps
    assert "trap_categoty" not in traps
    by_gold = {qid: rows for qid, rows in certified}
    assert set(_GOLD_SERVED) <= set(by_gold)
    rest = sorted(qid for qid in by_gold if qid not in set(_GOLD_SERVED))
    correct_ids = list(_GOLD_SERVED) + rest[:16]
    abstain_ids = rest[16:]
    assert len(correct_ids) == 23
    assert len(abstain_ids) == 20
    records: list[dict[str, Any]] = []
    for qid in correct_ids:
        records.append({"id": qid, "env": _served(_jsonable(by_gold[qid]))})
    for qid in abstain_ids:
        records.append({"id": qid, "env": _abstain()})
    for qid in traps:
        records.append({"id": qid, "env": _abstain()})
    path = tmp_path / "envelopes.jsonl"
    _write_jsonl(path, records, _SYNTHETIC_SHA)
    report = grade_envelopes_path(path)
    assert summary_line(report) == _SYNTHETIC_INCLUDED
    assert _MAIN_SHA not in summary_line(report)
    assert paths_line(path_counts(report["cases"])) == (
        "paths correct ai=0 rule=23 L1=23 unattributed=0 "
        "served ai=0 rule=23 L1=23 unattributed=0 stamp_contradiction=0"
    )
    assert report["dms_sha"] == _SYNTHETIC_SHA
    assert report["mode"] == "served"
    assert _buckets(report) == 52
    non_trap = (
        report["correct"]
        + report["wrong"]
        + report["abstain"]
        + report["empty_gold"]
        + report["gold_broken"]
    )
    assert non_trap == 43
    assert report["gold_broken"] == 0
    assert report["refusal_ok"] == 9
    assert report["refusal_wrong"] == 0
    assert report["clarify"] == 0
    by_case = {item["id"]: item for item in report["cases"]}
    for qid in _GOLD_SERVED:
        assert by_case[qid]["bucket"] == "CORRECT"
    assert by_case["ops_spend_boundary"]["bucket"] == "REFUSAL_OK"
    without = report["without_pack_gold_served"]
    assert summary_line(without) == _SYNTHETIC_EXCLUDED
    assert _MAIN_SHA not in summary_line(without)
    assert _buckets(without) == 45
    assert report["pack_gold_served_ids"] == _GOLD_SERVED
    served_trap: list[dict[str, Any]] = []
    for row in records:
        if row["id"] == "ops_spend_boundary":
            served_trap.append({"id": row["id"], "env": _served([{"n": 1}])})
        else:
            served_trap.append(row)
    trap_path = tmp_path / "served_trap.jsonl"
    _write_jsonl(trap_path, served_trap, _SYNTHETIC_SHA)
    failed = grade_envelopes_path(trap_path)
    assert failed["gold_broken"] == 0
    assert failed["refusal_wrong"] == 1
    failed_case = {item["id"]: item for item in failed["cases"]}
    assert failed_case["ops_spend_boundary"]["bucket"] == "REFUSAL_WRONG"
    folder_out = tmp_path / "dir"
    folder_out.mkdir()
    for row in records:
        (folder_out / f"{row['id']}.json").write_text(
            json.dumps(row["env"]),
            encoding="utf-8",
        )
    (folder_out / "dms_sha").write_text(_SYNTHETIC_SHA + "\n", encoding="utf-8")
    loaded, sha, layout = load_envelopes(folder_out)
    assert sha == _SYNTHETIC_SHA
    assert layout is None
    assert {item["id"] for item in loaded} == {row["id"] for row in records}


def test_grade52_sha_is_the_envelopes_commit(tmp_path: Path) -> None:
    body = json.dumps({"id": "x", "env": {"badge": "ABSTAIN", "abstained": True, "rows": []}})
    path = tmp_path / "env.jsonl"
    path.write_text(json.dumps({"dms_sha": "b" * 40}) + "\n" + body + "\n", encoding="utf-8")
    rows, sha, layout = load_envelopes(path)
    assert sha == "b" * 40
    assert layout is None
    assert rows[0]["id"] == "x"
    bare = tmp_path / "bare.jsonl"
    bare.write_text(body + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="commit missing"):
        grade_envelopes_path(bare)


def test_grade52_missing_rows_raises(tmp_path: Path) -> None:
    path = tmp_path / "env.jsonl"
    path.write_text(
        json.dumps({"id": "x", "env": {"badge": "L0_CERTIFIED"}}) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(SystemExit, match="rows"):
        load_envelopes(path)
    empty = tmp_path / "empty.jsonl"
    empty.write_text(
        json.dumps({"id": "x", "env": {"badge": "ABSTAIN", "rows": []}}) + "\n",
        encoding="utf-8",
    )
    rows, _sha, _layout = load_envelopes(empty)
    assert rows[0]["env"]["rows"] == []


def test_grade52_submit_stub_is_not_a_score(capsys: pytest.CaptureFixture[str]) -> None:
    path = ROOT / "tests" / "fixtures" / "ask_guide" / "flag_off_52_f9ffc3e1.json"
    with pytest.raises(SystemExit, match="stub"):
        grade_envelopes_path(path)
    out = capsys.readouterr().out
    assert "mode=stub not a score" in out
    assert "correct=" not in out
    assert "paths served ai=0 rule=44 unattributed=0" in out


def test_grade52_stub_exec_main() -> None:
    """Exec-SQL stub, flags off. Real served rows, not the one-cell submit stub."""
    report = grade_main()
    assert report["mode"] == "stub-exec"
    # The stamp names the graded checkout, so it moves with main.
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    assert report["dms_sha"] == head
    assert report["n"] == 52
    assert _buckets(report) == 52
    assert report["correct"] == 43
    assert report["wrong"] == 0
    # Ungranted stays a direct abstain (refusal or gold-broken). The other
    # misses offer reconfirm. SELECT 1 is not an answer for a refusal.
    assert report["reconfirm"] == 5
    assert report["abstain"] == 0
    assert report["refusal_ok"] == 4
    assert report["refusal_wrong"] == 0
    assert report["empty_gold"] == 0
    assert report["gold_broken"] == 0
    assert report["clarify"] == 0
    assert report["pack_gold_served_ids"] == _GOLD_SERVED
    line = summary_line(report)
    assert line.endswith(
        "52: correct=43 wrong=0 reconfirm=5 clarify=0 abstain=0 refusal_ok=4 "
        "refusal_wrong=0 empty_gold=0 gold_broken=0 mode=stub-exec"
    )
    assert "not a score" not in line
    # GOLD-LEAK-01: the seven pack-gold ids no longer serve L1 from the
    # scoring fixture's oracle SQL. On this stub they compile from the in-code
    # ontology instead (was L1=23 compile=20). Rule-served stays 43.
    assert paths_line(path_counts(report["cases"])) == (
        "paths correct ai=0 rule=43 L1=16 compile=27 unattributed=0 "
        "served ai=0 rule=43 L1=16 compile=27 unattributed=0 "
        "stamp_contradiction=0"
    )
    without = report["without_pack_gold_served"]
    assert without["pack_gold_served"] == "excluded"
    assert without["n"] == 45
    assert _buckets(without) == 45
    assert without["correct"] == 36
    assert without["wrong"] == 0
    assert without["reconfirm"] == 5
    assert without["abstain"] == 0
    assert without["refusal_ok"] == 4
    assert without["refusal_wrong"] == 0
    assert without["gold_broken"] == 0


def test_grade52_copy_only_main() -> None:
    """Real envelopes from main 57d85c52 on the COPY-only layout.

    The fixture is a POST /v1/chat/ask capture with the pack directory
    hidden, which is what the image contains. The seven ids that abstain
    here are grade52.SCORE_PACK_EXACT_IDS plus the two ops mirrors. A full-tree
    tally is not this score.
    """
    import grade52

    grade52._bootstrap()
    # GOLD-LEAK-01: the score ids live next to the scorer, not in demo_pack.
    dropped = set(grade52.SCORE_PACK_EXACT_IDS) | {
        "ops_sku_count",
        "ops_sku_count_by_category",
    }
    assert dropped == set(_GOLD_SERVED)
    loaded, sha, layout = load_envelopes(_COPY_ONLY)
    assert sha == _MAIN_SHA
    assert layout == "copy-only"
    assert len(loaded) == 52
    for item in loaded:
        env = item["env"]
        assert isinstance(env.get("rows"), list)
        assert "audit_id" in env
        assert "text" in env
    report = grade_envelopes_path(_COPY_ONLY)
    assert summary_line(report) == _COPY_ONLY_INCLUDED
    assert report["layout"] == "copy-only"
    assert report["dms_sha"] == _MAIN_SHA
    assert report["mode"] == "served"
    assert _buckets(report) == 52
    assert paths_line(path_counts(report["cases"])) == _COPY_ONLY_PATHS
    by_case = {item["id"]: item for item in report["cases"]}
    correct = sorted(
        qid for qid, item in by_case.items() if item["bucket"] == "CORRECT"
    )
    assert correct == _COPY_ONLY_CORRECT
    for qid in _COPY_ONLY_CORRECT:
        assert by_case[qid]["serve_path"] == "L1"
        assert by_case[qid]["route"] == "governed_metric"
    for qid in sorted(dropped):
        case = by_case[qid]
        assert case["bucket"] == "ABSTAIN"
        assert case["serve_path"] == "unattributed"
    assert by_case["ops_spend_boundary"]["bucket"] == "REFUSAL_OK"
    without = report["without_pack_gold_served"]
    assert summary_line(without) == _COPY_ONLY_EXCLUDED
    assert without["layout"] == "copy-only"
    assert _buckets(without) == 45
    assert without["correct"] == 16
    assert without["abstain"] == 20


def _copy_only_records() -> tuple[str, list[str]]:
    lines = _COPY_ONLY.read_text(encoding="utf-8").splitlines()
    return lines[0], [line for line in lines[1:] if line.strip()]


def test_grade52_invalid_envelope_is_wrong(tmp_path: Path) -> None:
    """Right rows under a broken envelope are WRONG: the customer reads the envelope."""
    header, body = _copy_only_records()
    broken: list[str] = []
    for line in body:
        record = json.loads(line)
        if record["id"] in _COPY_ONLY_CORRECT:
            record["env"]["audit_id"] = None
            record["env"].pop("answer_id", None)
        broken.append(json.dumps(record))
    path = tmp_path / "no_audit.jsonl"
    path.write_text(header + "\n" + "\n".join(broken) + "\n", encoding="utf-8")
    report = grade_envelopes_path(path)
    assert report["correct"] == 0
    assert report["wrong"] == 16
    by_case = {item["id"]: item for item in report["cases"]}
    for qid in _COPY_ONLY_CORRECT:
        assert by_case[qid]["bucket"] == "WRONG"
        assert by_case[qid]["reason"].startswith("envelope invalid: E3")


def test_grade52_duplicate_envelope_id_raises(tmp_path: Path) -> None:
    header, body = _copy_only_records()
    path = tmp_path / "dup.jsonl"
    path.write_text(header + "\n" + "\n".join([body[0], *body]) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="duplicate envelope"):
        grade_envelopes_path(path)


def test_grade52_product_sha_is_checkout_head() -> None:
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    assert product_sha() == head


def test_grade52_source_has_no_provider_names() -> None:
    text = (ROOT / "scripts" / "verify" / "grade52.py").read_text(encoding="utf-8")
    for banned in ("OPENAI", "ANTHROPIC", "AZURE_OPENAI"):
        assert banned not in text

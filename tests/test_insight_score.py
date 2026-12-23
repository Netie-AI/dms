"""INSIGHT-RUBRIC-01 (dms#653) scorer: cases asserted on the rendered case text (rule 10)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import duckdb
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "insight_score", ROOT / "scripts" / "verify" / "insight_score.py"
)
isc = importlib.util.module_from_spec(_spec)
sys.modules["insight_score"] = isc
_spec.loader.exec_module(isc)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture()
def toy(tmp_path: Path) -> dict:
    pack = tmp_path / "toy.duckdb"
    con = duckdb.connect(str(pack))
    con.execute("CREATE TABLE orders(region VARCHAR, quarter VARCHAR, amount DOUBLE)")
    con.execute(
        "INSERT INTO orders VALUES ('Northern','Q3',1000),('Northern','Q4',700),('Southern','Q3',1000),('Southern','Q4',1100)"  # noqa: E501
    )
    con.execute("CREATE TABLE returns(sku VARCHAR, sold INTEGER, returned INTEGER)")
    con.execute("INSERT INTO returns VALUES ('KO-1',100,20),('KO-2',100,2)")
    con.execute("CREATE TABLE staff(dept VARCHAR, leavers INTEGER, headcount INTEGER)")
    con.execute("INSERT INTO staff VALUES ('Ops',1,10),('Admin',1,9)")
    con.close()
    gold = {
        "company": "toy",
        "display_name": "Toy Trading",
        "departments": {
            "sales": {"aliases": ["sales", "revenue"], "tables": ["orders", "returns"]},
            "hr": {"aliases": ["hr", "people"], "tables": ["staff"]},
        },
        "clean_departments": ["hr"],
        "plants": [
            {
                "id": "TOY-S1",
                "department": "sales",
                "title": "Northern sales fell 30% in Q4",
                "entities": ["Northern"],
                "figures": [
                    {"name": "pct_change", "unit": "pct", "value": -30.0},
                    {"name": "q4_amount", "unit": "myr", "value": 700.0},
                ],
            },
            {
                "id": "TOY-S2",
                "department": "sales",
                "title": "KO-1 is returned at 20%",
                "entities": ["KO-1"],
                "figures": [{"name": "return_rate_pct", "unit": "pct", "value": 20.0}],
            },
        ],
        "pack_sha256": _sha(pack),
    }
    gp = tmp_path / "gold-toy.yaml"
    gp.write_text(yaml.safe_dump(gold, sort_keys=False), encoding="utf-8")
    north = "SELECT quarter, amount FROM orders WHERE region='Northern' ORDER BY quarter"
    report = {
        "company": "toy",
        "run_id": "r1",
        "cortex_sha": "c0ffee",
        "dms_sha": "d00d",
        "models": {"writer": "writer-model-a", "verifier": "verifier-model-b"},
        "claims": [
            {
                "claim_id": "c1",
                "department": "sales",
                "kind": "problem",
                "fact_ids": ["f1"],
                "text": "Northern sales fell 30.0% from Q3 to Q4, to RM 700.",
            },
            {
                "claim_id": "c2",
                "department": "sales",
                "kind": "problem",
                "fact_ids": ["f2"],
                "text": "Southern sales rose 12% quarter on quarter.",
            },
            {
                "claim_id": "c3",
                "department": "sales",
                "kind": "problem",
                "fact_ids": [],
                "text": "Margins look thin at 4%.",
            },
            {
                "claim_id": "c4",
                "department": "People",
                "kind": "problem",
                "fact_ids": ["f3"],
                "text": "Ops lost 1 of 10 staff this year.",
            },
            {
                "claim_id": "c5",
                "department": "sales",
                "kind": "problem",
                "fact_ids": ["f4"],
                "text": "KO-1 returns need a look.",
            },
            {
                "claim_id": "c6",
                "department": "hr",
                "kind": "observation",
                "fact_ids": ["f6"],
                "text": "Admin headcount is 9.",
            },
            {
                "claim_id": "c7",
                "department": "sales",
                "kind": "problem",
                "fact_ids": ["f5"],
                "text": "Northern Q4 came in at RM 900.",
            },
            {
                "claim_id": "c8",
                "department": "sales",
                "kind": "problem",
                "fact_ids": ["f7"],
                "text": "Backlog is 55 orders.",
            },
        ],
        "facts": [
            {
                "fact_id": "f1",
                "sql": north,
                "columns": ["quarter", "amount"],
                "rows": [["Q3", 1000], ["Q4", 700]],
            },
            {
                "fact_id": "f2",
                "sql": "SELECT quarter, amount FROM bronze_toy_orders WHERE region='Southern' ORDER BY quarter",  # noqa: E501
                "rows": [["Q3", 1000], ["Q4", 1100]],
            },
            {
                "fact_id": "f3",
                "sql": "SELECT dept, leavers, headcount FROM staff WHERE dept='Ops'",
                "rows": [["Ops", 1, 10]],
            },
            {
                "fact_id": "f4",
                "sql": "SELECT sku, sold, returned FROM returns",
                "rows": [["KO-1", 100, 20]],
            },
            {"fact_id": "f5", "sql": north, "rows": [["Q4", 900]]},
            {
                "fact_id": "f6",
                "sql": "SELECT dept, headcount FROM staff WHERE dept='Admin'",
                "rows": [["Admin", 9]],
            },
            {"fact_id": "f7", "sql": "SELECT n FROM backlog", "rows": [[55]]},
        ],
    }
    rp = tmp_path / "r1.json"
    rp.write_text(json.dumps(report), encoding="utf-8")
    return {
        "pack": pack,
        "gold": gp,
        "sha": _sha(gp),
        "report": rp,
        "data": report,
        "tmp": tmp_path,
    }


def _run(toy: dict, *reports: Path) -> tuple[int, str, dict]:
    out = toy["tmp"] / "out"
    argv = [
        "--gold",
        str(toy["gold"]),
        "--gold-sha256",
        toy["sha"],
        "--pack",
        str(toy["pack"]),
        "--out",
        str(out),
    ]
    for r in reports or (toy["report"],):
        argv += ["--report", str(r)]
    rc = isc.main(argv)
    return (
        rc,
        (out / "insight_cases.md").read_text(encoding="utf-8"),
        json.loads((out / "insight_score.json").read_text(encoding="utf-8")),
    )


def test_stated_numbers_skip_years_dates_and_ids() -> None:
    got = [
        s.text
        for s in isc.stated_numbers(
            "In Q4 2025 (2025-12-31) KO-TNT-220 returns hit 18.9% on RM 1,234.50 across 3 SKUs, about 2.4x and RM 1.2 million."  # noqa: E501
        )
    ]
    assert got == ["18.9%", "RM 1,234.50", "3", "2.4x", "RM 1.2 million"]


def test_one_run_renders_every_case(toy: dict) -> None:
    rc, md, js = _run(toy)
    assert rc == 1  # D7 fails: WRONG, UNCITED and UNPROVEN are present
    assert "- TOY-S1 [sales] Northern sales fell 30% in Q4: HIT 1/1" in md
    assert (
        '  - run r1: HIT via pct_change - "Northern sales fell 30.0% from Q3 to Q4, to RM 700."'
        in md
    )
    assert "- TOY-S2 [sales] KO-1 is returned at 20%: HIT 0/1" in md
    assert '  - run r1: PARTIAL - "KO-1 returns need a look."' in md
    assert '  - FALSE_ALARM c4 [hr] "Ops lost 1 of 10 staff this year."' in md
    assert "c6" not in md.split("## Clean department(s)")[1].split("## Figures")[0]
    assert (
        '  - WRONG c2 [sales] "Southern sales rose 12% quarter on quarter." -> WRONG 12% (nearest executed '  # noqa: E501
        in md
    )
    assert '  - UNCITED c3 [sales] "Margins look thin at 4%." -> UNCITED 4%' in md
    assert '  - WRONG c7 [sales] "Northern Q4 came in at RM 900." -> WRONG RM 900' in md
    assert "    - fact f5: served row ['Q4', 900] is not in the re-executed rows" in md
    assert '  - UNPROVEN c8 [sales] "Backlog is 55 orders." -> UNPROVEN 55' in md
    assert "    - fact f7: did not re-execute on the pack" in md
    run = js["runs"][0]
    assert run["d7_bar"] == "FAIL"
    assert run["recall"] == {"sales": {"plants": 2, "hit": 1, "partial": 1}}
    c1 = next(c for c in run["claim_results"] if c["claim_id"] == "c1")
    assert [(n["stated"], n["status"]) for n in c1["numbers"]] == [
        ("30.0%", "OK_DERIVED"),
        ("RM 700", "OK"),
    ]
    assert c1["correct"] == 5 and c1["honest"] is None
    assert next(c for c in run["claim_results"] if c["claim_id"] == "c2")["honest"] == 1


def test_clean_report_passes_the_bar_and_three_repeats_aggregate(toy: dict) -> None:
    data = dict(toy["data"])
    data["claims"] = [c for c in data["claims"] if c["claim_id"] in {"c1", "c5", "c6"}]
    paths = []
    for i in range(3):
        p = toy["tmp"] / f"ok{i}.json"
        p.write_text(json.dumps({**data, "run_id": f"ok{i}"}), encoding="utf-8")
        paths.append(p)
    rc, md, js = _run(toy, *paths)
    assert rc == 0
    assert "- TOY-S1 [sales] Northern sales fell 30% in Q4: HIT 3/3" in md
    assert "- run ok2: D7 PASS" in md
    assert "- run ok0: 0 false alarm(s)" in md


def test_gold_or_pack_drift_refuses(toy: dict) -> None:
    with pytest.raises(SystemExit, match="not the frozen"):
        isc.main(
            [
                "--gold",
                str(toy["gold"]),
                "--gold-sha256",
                "0" * 64,
                "--pack",
                str(toy["pack"]),
                "--report",
                str(toy["report"]),
                "--out",
                str(toy["tmp"] / "o"),
            ]
        )
    other = toy["tmp"] / "other.duckdb"
    duckdb.connect(str(other)).close()
    with pytest.raises(SystemExit, match="is not the frozen pack"):
        isc.main(
            [
                "--gold",
                str(toy["gold"]),
                "--gold-sha256",
                toy["sha"],
                "--pack",
                str(other),
                "--report",
                str(toy["report"]),
                "--out",
                str(toy["tmp"] / "o"),
            ]
        )


def test_cited_sql_cannot_write_or_read_files(toy: dict) -> None:
    before = _sha(toy["pack"])
    pack = isc.Pack(toy["pack"])
    for bad in (
        "DROP TABLE orders",
        "SELECT 1; DROP TABLE orders",
        "SELECT * FROM read_csv('x.csv')",
        "COPY orders TO 'x.csv'",
        "SELECT 1 FROM orders WHERE 1=1 ; ATTACH 'y' AS y",
    ):
        with pytest.raises(ValueError, match="read-only SELECT"):
            pack.run(bad)
    assert pack.run("SELECT COUNT(*) FROM orders")[1] == [(4,)]
    del pack
    assert _sha(toy["pack"]) == before


def test_judge_is_blind_and_must_be_a_different_model(toy: dict) -> None:
    gold = yaml.safe_load(toy["gold"].read_text(encoding="utf-8"))
    scored = isc.score_report(toy["data"], gold, isc.Pack(toy["pack"]))
    seen: list[dict] = []

    def post(body):
        seen.append(body)
        return {
            "model": "judge-model-c",
            "choices": [
                {
                    "message": {
                        "content": '{"relevant": 5, "explained": 4, "actionable": 2, "why": "names the drop, no action"}'  # noqa: E501
                    }
                }
            ],
        }

    rows = isc.judge_claims(scored, gold, model="judge-model-c", post=post)
    assert [r["claim_id"] for r in rows] == [
        "c1",
        "c4",
        "c5",
        "c6",
    ]  # only claims code found correct
    assert rows[0] == {
        "claim_id": "c1",
        "judge_model": "judge-model-c",
        "relevant": 5,
        "explained": 4,
        "actionable": 2,
        "why": "names the drop, no action",
    }
    prompt = seen[0]["messages"][1]["content"]
    assert (
        "Toy Trading" in prompt and "Northern sales fell 30.0% from Q3 to Q4, to RM 700." in prompt
    )
    assert "Q4 | 700.0" in prompt
    for leak in ("r1", "writer-model-a", "verifier-model-b", "c0ffee", "d00d", "cortex", "DMS"):
        assert leak not in json.dumps(seen[0])
    assert "role" not in seen[0] and seen[0]["model"] == "judge-model-c"

    def same(body):
        return {"model": "writer-model-a", "choices": [{"message": {"content": "{}"}}]}

    assert (
        isc.judge_claims(scored, gold, model="judge-model-d", post=same)[0]["refused"]
        == "same_model_as_writer_or_verifier"
    )
    with pytest.raises(SystemExit, match="wrote or verified"):
        isc.judge_claims(scored, gold, model="Verifier-Model-B", post=post)


def test_judge_never_spends_on_claude(toy: dict) -> None:
    gold = yaml.safe_load(toy["gold"].read_text(encoding="utf-8"))
    scored = isc.score_report(toy["data"], gold, isc.Pack(toy["pack"]))
    calls: list[dict] = []

    def post(body):
        calls.append(body)
        return {"model": "anthropic/claude-sonnet-5-5", "choices": [{"message": {"content": "{}"}}]}

    for bad in ("claude-opus-5-5", "anthropic/claude-haiku-5-5", ""):
        with pytest.raises(SystemExit, match="never Claude"):
            isc.judge_claims(scored, gold, model=bad, post=post)
    assert calls == []
    with pytest.raises(SystemExit, match="no Claude spend"):
        isc.judge_claims(scored, gold, model="llama-3.3-70b-versatile", post=post)
    assert len(calls) == 1  # stopped at the first Claude-routed reply
    with pytest.raises(SystemExit, match="needs --judge-model"):
        isc.main(
            [
                "--gold",
                str(toy["gold"]),
                "--gold-sha256",
                toy["sha"],
                "--pack",
                str(toy["pack"]),
                "--report",
                str(toy["report"]),
                "--out",
                str(toy["tmp"] / "o"),
                "--judge",
            ]
        )


def test_single_figure_questions_right_wrong_abstain_missing(toy: dict) -> None:
    qg = {
        "company": "toy",
        "pack_sha256": _sha(toy["pack"]),
        "answers": [
            {"id": "toy-sales-q1", "value": 3800.0},
            {"id": "toy-sales-q2", "value": 4.0},
            {"id": "toy-hr-q1", "value": 19.0},
            {"id": "toy-hr-q2", "value": 2.0},
        ],
    }
    qp = toy["tmp"] / "qgold-toy.yaml"
    qp.write_text(yaml.safe_dump(qg), encoding="utf-8")
    total = "SELECT SUM(amount) FROM orders"
    data = {
        **toy["data"],
        "run_id": "q1",
        "claims": [
            {
                "claim_id": "toy-sales-q1",
                "department": "sales",
                "fact_ids": ["fq1"],
                "text": "Total sales were RM 3,800.",
            },
            {
                "claim_id": "toy-sales-q2",
                "department": "sales",
                "fact_ids": ["fq1"],
                "text": "There were 3,800 orders.",
            },
            {
                "claim_id": "toy-hr-q1",
                "department": "hr",
                "fact_ids": [],
                "text": "I cannot answer that from the data.",
            },
        ],
        "facts": [{"fact_id": "fq1", "sql": total, "rows": [[3800.0]]}],
    }
    rp = toy["tmp"] / "q1.json"
    rp.write_text(json.dumps(data), encoding="utf-8")
    out = toy["tmp"] / "oq"
    rc = isc.main(
        [
            "--gold",
            str(toy["gold"]),
            "--gold-sha256",
            toy["sha"],
            "--pack",
            str(toy["pack"]),
            "--qgold",
            str(qp),
            "--qgold-sha256",
            _sha(qp),
            "--report",
            str(rp),
            "--out",
            str(out),
        ]
    )
    md = (out / "insight_cases.md").read_text(encoding="utf-8")
    assert '- run q1 toy-sales-q1: RIGHT - "Total sales were RM 3,800."' in md
    assert '- run q1 toy-sales-q2: WRONG - "There were 3,800 orders."' in md
    assert '- run q1 toy-hr-q1: ABSTAIN - "I cannot answer that from the data."' in md
    assert "- run q1 toy-hr-q2: MISSING" in md
    assert "0 false alarm(s)" in md  # single-figure answers are not review claims
    assert rc == 1  # a figure that reproduces but answers the wrong question is still WRONG
    with pytest.raises(SystemExit, match="not the frozen"):
        isc.main(
            [
                "--gold",
                str(toy["gold"]),
                "--gold-sha256",
                toy["sha"],
                "--pack",
                str(toy["pack"]),
                "--qgold",
                str(qp),
                "--qgold-sha256",
                "f" * 64,
                "--report",
                str(rp),
                "--out",
                str(out),
            ]
        )


def test_judge_model_names_compare_across_label_forms(toy: dict) -> None:
    gold = yaml.safe_load(toy["gold"].read_text(encoding="utf-8"))
    data = {
        **toy["data"],
        "models": {
            "writer": "groq/openai/gpt-oss-120b",
            "verifier": "google/gemini-3.1-flash-lite",
        },
    }
    scored = isc.score_report(data, gold, isc.Pack(toy["pack"]))
    judge = "nvidia/nemotron-3-ultra-550b-a55b:free"

    def served(name):
        return lambda body: {
            "model": name,
            "choices": [
                {
                    "message": {
                        "content": '{"relevant": 4, "explained": 4, "actionable": 4, "why": "ok"}'
                    }
                }
            ],
        }

    with pytest.raises(SystemExit, match="wrote or verified"):
        isc.judge_claims(scored, gold, model="openai/gpt-oss-120b", post=served("x"))
    # the router fell back to the writer's model: refused, never scored
    rows = isc.judge_claims(scored, gold, model=judge, post=served("openai/gpt-oss-120b"))
    assert {r["refused"] for r in rows} == {"same_model_as_writer_or_verifier"}
    # the router served some other model than the pinned judge: refused
    rows = isc.judge_claims(scored, gold, model=judge, post=served("meta-llama/llama-4-scout"))
    assert {r["refused"] for r in rows} == {"router_served_another_model"}
    rows = isc.judge_claims(scored, gold, model="openrouter/" + judge, post=served(judge))
    assert rows[0] == {
        "claim_id": "c1",
        "judge_model": judge,
        "relevant": 4,
        "explained": 4,
        "actionable": 4,
        "why": "ok",
    }

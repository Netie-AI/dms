"""FDE-PIPELINE-01: the tenant factory and the stage pipeline, offline (no engine)."""

from __future__ import annotations

import sys
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "fde"))

import fde_pipeline as fp  # noqa: E402
import tenant_factory as tf  # noqa: E402


def test_factory_is_deterministic_and_names_are_unique() -> None:
    a = tf.make_fleet(6, seed=3)
    b = tf.make_fleet(6, seed=3)
    assert [t.key for t in a] == [t.key for t in b]
    for x, y in zip(a, b, strict=True):
        assert [tb.rows[:5] for tb in x.dataset.tables] == [tb.rows[:5] for tb in y.dataset.tables]
        names = [tb.name for tb in x.dataset.tables]
        assert len(names) == len(set(names))
        for tb in x.dataset.tables:
            cols = [c for c, _ in tb.columns]
            assert len(cols) == len(set(cols)), (x.key, tb.name)


@pytest.mark.parametrize("style", tf.NAMING_STYLES)
def test_naming_styles(style: str) -> None:
    got = tf.physical(style, "prescription_item", kind="table")
    assert got and " " not in got
    if style == "legacy":
        assert got.startswith("T_") and got.isupper()


def test_generated_fleet_runs_every_stage(tmp_path: Path) -> None:
    tenants = tmp_path / "tenants"
    assert fp.main(["factory", "--n", "3", "--seed", "5", "--out", str(tenants)]) == 0
    work = tmp_path / "run"
    assert fp.main(["run", "--tenants", str(tenants), "--work", str(work), "--expect-keys"]) == 0
    fleet = (work / "FLEET.md").read_text()
    assert "SKIPPED" in fleet  # DMS was not asked: never reported as a pass
    import json

    for rep in json.loads((work / "fleet.json").read_text()):
        assert rep["status"] == "OK" and rep["failures"] == []
        ev = rep["eval"]
        assert ev["fidelity"]["mismatch"] == 0 and ev["fidelity"]["gold_ok"] >= 10
        assert ev["ontology"]["roles_ok"] == ev["ontology"]["tables"]
        pack = rep["stages"]["pack"]
        assert pack["traps"] == 2 and pack["answerable"] >= 10


def test_keys_are_inferred_when_none_are_visible(tmp_path: Path) -> None:
    t = tf.make_tenant(5, 0)
    db = tmp_path / "v.duckdb"
    fp.fs.build_duckdb_dataset(t.dataset, db)
    prof = fp.stage_profile(db, {})
    assert prof["keys_source"] == "inferred"
    onto = fp.stage_ontology(prof, prof["pk_used"], [], t.labels)
    for name, r in t.roles.items():
        assert onto["entities"][name]["role"] == r["role"], name
    truth = {(tb.name, c, rt, rc) for tb in t.dataset.tables for c, rt, rc in tb.fks}
    assert {tuple(j[:4]) for j in onto["joins"]} == truth


def test_ambiguous_golds_are_dropped(tmp_path: Path) -> None:
    db = tmp_path / "g.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE s (k VARCHAR, v INT)")
    con.execute("INSERT INTO s VALUES ('a', 3), ('b', 2), ('c', 2), ('d', 1)")
    con.close()
    tie = {"gold_sql": "SELECT k, v FROM s ORDER BY v DESC LIMIT 2", "ordered": True}
    empty = {"gold_sql": "SELECT k FROM s WHERE v > 9", "ordered": False}
    nulls = {"gold_sql": "SELECT SUM(v) FROM s WHERE v > 9", "ordered": False}
    ok = {"gold_sql": "SELECT k, v FROM s ORDER BY v DESC LIMIT 1", "ordered": True}
    # Internal tie on the sort key, unique secondary key: membership is fixed.
    internal = {
        "gold_sql": "SELECT k, v FROM s ORDER BY v DESC, k ASC LIMIT 3",
        "ordered": True,
    }
    assert fp._gold_problem(db, tie) == "tie_at_limit"
    assert fp._gold_problem(db, empty) == "empty"
    assert fp._gold_problem(db, nulls) == "all_null"
    assert fp._gold_problem(db, ok) is None
    assert fp._gold_problem(db, internal) is None


def test_top5_name_tiebreaker_keeps_seed_455_t196_g19_stable(tmp_path: Path, monkeypatch) -> None:
    """Fleet run 455 tenant 196 g19: two outlets share 200.25, 6th is 195.17.

    ORDER BY total DESC LIMIT 5 is not unique. DuckDB threads permute 4th/5th
    and ordered fidelity flakes. The name key makes the gold one order.
    """
    monkeypatch.setattr(fp, "_infer_fks", lambda *_a, **_k: [])
    spec = fp.TenantSpec(
        tenant="s455x1_t196_fnb_generated",
        source={"kind": "generated"},
        glossary={},
        generated={"seed": 455, "index": 196, "rows_scale": 1},
    )
    t = fp.regenerate(spec)
    assert t is not None
    spec.glossary = t.labels
    work = tmp_path / spec.tenant
    work.mkdir()
    ext = fp.stage_extract(spec, work)
    views = Path(ext["views"])
    prof = fp.stage_profile(views, ext["pk"])
    onto = fp.stage_ontology(prof, prof["pk_used"], ext["fk"], spec.glossary)
    pack = fp.stage_pack(onto, views, spec.glossary)
    g19 = next(item for item in pack["questions"] if item["id"] == "g19")
    assert g19["template"] == "top5_dim" and g19["ordered"] is True
    sql = g19["gold_sql"]
    assert "ORDER BY total DESC," in sql and "ASC LIMIT 5" in sql
    orders = {
        tuple(row[0] for row in fp.fs.run_select(views, sql)[1]) for _ in range(20)
    }
    assert len(orders) == 1
    ev = fp.stage_eval_offline(spec, ext, onto, pack, prof, work)
    assert ev["fidelity"]["mismatch"] == 0
    assert ev["fidelity"]["ids"] == []


def test_tenant_file_refuses_inline_password(tmp_path: Path) -> None:
    p = tmp_path / "x.yaml"
    p.write_text("tenant: x\nsource: {kind: postgresql, database: d, password: hunter2}\n")
    with pytest.raises(SystemExit, match="password_env"):
        fp.TenantSpec.load(p)


def test_ungraded_dms_questions_fail_the_run() -> None:
    tally = {"CORRECT": 3, "WRONG": 0, "ABSTAIN": 1, "RECONFIRM": 0, "ERROR": 2}
    ev = {"fidelity": {"gold_ok": 4, "mismatch": 0, "ids": []}, "dms": {"tally": tally}}
    assert fp.eval_failures(ev, expect_keys=False) == ["DMS ERROR=2 (not graded)"]
    rep = {"tenant": "x", "engine": "mysql", "status": "OK", "failures": ["e"], "eval": ev}
    rep["eval"]["dms"]["answered"] = 3
    assert "(+2 error)" in fp.fleet_markdown([rep])

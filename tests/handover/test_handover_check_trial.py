"""Handover trial on the six invented ONTO-LAB companies, two seeds each.

The prototype trial, as a test. A renamed copy of each company (every table and
column renamed, as a new system would) gets known faults planted: missing rows,
duplicated rows, extra rows, changed money, swapped day and month, cut text and
re-pointed links. The kit must find every planted fault and nothing else. A
clean renamed copy must report nothing.

The approved key per table is the generator's declared key: what the steward
signs. A table the generator gives no key is BLOCKED, never compared.
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml
from hv_fixture import APPROVAL, ROOT, kit

sys.path.insert(0, str(ROOT / "tests" / "onto_lab"))
import companies as lab  # noqa: E402

SEEDS = (1, 2)
Fault = tuple[str, str, tuple[str, ...], str]


def _new_table(name: str) -> str:
    return "x_" + name.lower() + "_v2"


def _new_col(name: str) -> str:
    return "f_" + name.lower()


def mapping_for(truth: lab.Company) -> dict[str, Any]:
    return {
        **APPROVAL,
        "tables": [
            {
                "old": t.name,
                "new": _new_table(t.name),
                "key": list(t.pk),
                "columns": {c: _new_col(c) for c, _k in t.columns},
            }
            for t in truth.tables
        ],
        "links": [
            {"child": c, "column": col, "parent": p, "parent_column": pc}
            for c, col, p, pc in truth.links
        ],
    }


def plant(truth: lab.Company, seed: int) -> tuple[dict[str, list[list[Any]]], set[Fault]]:
    """Rows of the new system and the faults planted in them. Seed 0 plants nothing."""
    new = {t.name: [list(x) for x in t.rows] for t in truth.tables}
    planted: set[Fault] = set()
    if not seed:
        return new, planted
    r = random.Random(seed)
    parents = {link[2] for link in truth.links}
    referenced = {(link[2], link[3]) for link in truth.links}
    for t in truth.tables:
        names = [c for c, _ in t.columns]
        kinds = dict(t.columns)
        ki = [names.index(k) for k in t.pk]
        rows = new[t.name]
        if not ki or len(rows) < 12:
            continue

        def kv(i: int, rows: list[list[Any]] = rows, ki: list[int] = ki) -> tuple[str, ...]:
            return tuple(str(rows[i][k]) for k in ki)

        idx = r.sample(range(len(rows)), 7)
        free = [c for c in names if c not in t.pk and (t.name, c) not in referenced]
        fk = [link for link in truth.links if link[0] == t.name and link[1] in free]
        fkc = {link[1] for link in fk}
        money = [c for c in free if kinds[c] in ("dec", "rate")]
        dates = [c for c in free if kinds[c] == "date"]
        text = [c for c in free if kinds[c] == "text" and c not in fkc]
        if money:
            c = r.choice(money)
            i = names.index(c)
            v = rows[idx[0]][i]
            if v is not None and v != int(v):
                rows[idx[0]][i] = type(v)(int(v))
                planted.add(("changed_value", t.name, kv(idx[0]), c))
        if dates:
            c = r.choice(dates)
            i = names.index(c)
            v = rows[idx[1]][i]
            if v and v.day <= 12 and v.day != v.month:
                rows[idx[1]][i] = v.replace(month=v.day, day=v.month)
                planted.add(("changed_value", t.name, kv(idx[1]), c))
        if text:
            c = r.choice(text)
            i = names.index(c)
            v = rows[idx[2]][i]
            if v:
                rows[idx[2]][i] = v[:-1]
                planted.add(("changed_value", t.name, kv(idx[2]), c))
        if fk:
            c = r.choice(fk)[1]
            i = names.index(c)
            if rows[idx[3]][i] is not None:
                rows[idx[3]][i] = 987654321 if kinds[c] == "int" else "ZZ-GONE"
                planted.add(("changed_value", t.name, kv(idx[3]), c))
                planted.add(("broken_link", t.name, kv(idx[3]), c))
        copy = list(rows[idx[4]])
        planted.add(("duplicate_row", t.name, kv(idx[4]), ""))
        extra = None
        if len(ki) == 1:
            extra = list(rows[idx[6]])
            extra[ki[0]] = 10**9 + seed if kinds[t.pk[0]] == "int" else f"ZZ-EXTRA-{seed}"
            planted.add(("extra_row", t.name, (str(extra[ki[0]]),), ""))
        if t.name not in parents:  # a lost parent also breaks its children: kept apart
            planted.add(("missing_row", t.name, kv(idx[5]), ""))
            rows.pop(idx[5])
        rows.append(copy)
        if extra is not None:
            rows.append(extra)
    return new, planted


_ARROW = {
    "int": "int64",
    "text": "string",
    "date": "date32",
    "ts": "timestamp",
    "dec": "float64",
    "rate": "float64",
}


def _load(con: Any, rel: str, cols: list[tuple[str, str]], rows: list[tuple[Any, ...]]) -> None:
    """One typed Arrow insert per table, the same way on both sides.

    ``companies._insert`` falls back to one INSERT per row when a money column mixes
    int and float, which made this test take minutes.
    """
    import pyarrow as pa

    ddl = ", ".join(f'"{n}" {lab._DDL[k]}' for n, k in cols)
    con.execute(f"CREATE TABLE {rel} ({ddl})")
    if not rows:
        return
    arrays = {}
    for i, (n, k) in enumerate(cols):
        kind = _ARROW[k]
        typ = pa.timestamp("us") if kind == "timestamp" else getattr(pa, kind)()
        values = [row[i] for row in rows]
        if kind == "float64":
            values = [None if v is None else float(v) for v in values]
        arrays[n] = pa.array(values, type=typ)
    con.register("_hv_rows", pa.table(arrays))
    try:
        con.execute(f"INSERT INTO {rel} SELECT * FROM _hv_rows")
    finally:
        con.unregister("_hv_rows")


def build(tmp: Path, truth: lab.Company, new_rows: dict[str, list[list[Any]]]) -> Path:
    eng = tmp / "eng"
    eng.mkdir(parents=True)
    for side, rename, data in (
        ("old", False, {t.name: t.rows for t in truth.tables}),
        ("new", True, new_rows),
    ):
        con = duckdb.connect(str(eng / f"{side}.duckdb"))
        con.execute("CREATE SCHEMA bronze")
        for t in truth.tables:
            cols = [(_new_col(c) if rename else c, k) for c, k in t.columns]
            name = _new_table(t.name) if rename else t.name
            _load(con, f'bronze."{name}"', cols, [tuple(x) for x in data[t.name]])
        con.close()
    (eng / "handover_map.yaml").write_text(
        yaml.safe_dump(mapping_for(truth), sort_keys=False), encoding="utf-8"
    )
    return eng


def found_faults(run_dir: Path, truth: lab.Company) -> set[Fault]:
    import csv

    out: set[Fault] = set()
    for i, t in enumerate(truth.tables):
        path = next((run_dir / "findings").glob(f"{i:02d}-*.csv"))
        with path.open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                if row["kind"] == "blocked":
                    continue
                key = tuple(json.loads(row["key"])) if row["key"] else ()
                out.add((row["kind"], t.name, key, row["column"]))
    links = run_dir / "findings" / "links.csv"
    if links.is_file():
        with links.open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                if row["kind"] == "broken_link":
                    child = row["note"].split(" -> ")[0]
                    key = tuple(json.loads(row["key"]))
                    out.add(("broken_link", child, key, row["column"]))
    return out


def _counted(faults: set[Fault], masked: set[str]) -> set[tuple[Any, ...]]:
    """Faults of masked tables lose their key and gain a running number per kind."""
    out: set[tuple[Any, ...]] = set()
    n: dict[tuple[str, str, str], int] = {}
    for kind, table, key, col in sorted(faults):
        if table in masked:
            slot = (kind, table, col)
            n[slot] = n.get(slot, 0) + 1
            out.add((kind, table, ("masked", n[slot]), col))
        else:
            out.add((kind, table, key, col))
    return out


@pytest.mark.parametrize("company", lab.COMPANIES)
def test_every_planted_fault_is_found_and_nothing_else(company: str, tmp_path: Path) -> None:
    truth = lab.build(company)
    unkeyed = {t.name for t in truth.tables if not t.pk}
    scored: dict[str, int] = {}
    for seed in (0, *SEEDS):
        new_rows, planted = plant(truth, seed)
        eng = build(tmp_path / f"s{seed}", truth, new_rows)
        data = {
            "handover": {
                "old": {"landed": "old.duckdb"},
                "new": {"landed": "new.duckdb"},
                "memory_limit": "512MB",
            }
        }
        run_dir = eng / "runs" / "r"
        doc = kit.run(eng, data, run_dir)
        checks = {c["id"]: c for c in doc["checks"]}
        assert checks["K13.01"]["status"] == "PASS"
        assert checks["K13.02"]["status"] == "PASS", checks["K13.02"]["evidence"]
        assert checks["K13.03"]["status"] == "PASS"
        masked: set[str] = set()
        for i, t in enumerate(truth.tables, start=1):
            rows_check = checks[f"K13.10.{i:02d}"]
            if t.name in unkeyed:
                assert rows_check["status"] == "BLOCKED"
                assert "no usable key" in rows_check["evidence"]["blocked"][0]
            if set(rows_check["evidence"]["pii_columns"]) & set(t.pk):
                masked.add(t.name)
        got = found_faults(run_dir, truth)
        # A key column dms_core.pii reads as personal is masked in every finding, so
        # those tables are scored per (kind, table, column) count and checked masked.
        for kind, table, key, _col in got:
            if table in masked and kind != "broken_link":
                assert any(part.startswith("DMSMASK_") for part in key), (table, key)
        got = _counted(got, masked)
        planted = _counted(planted, masked)
        missed = planted - got
        false = got - planted
        assert not missed, (company, seed, sorted(missed)[:5])
        assert not false, (company, seed, sorted(false)[:5])
        if not seed:
            assert not got
            keyed = [c for cid, c in checks.items() if cid.startswith("K13.10.")]
            assert all(c["status"] in ("PASS", "BLOCKED") for c in keyed)
            assert all(
                c["status"] == "PASS" for cid, c in checks.items() if cid.startswith("K13.20.")
            )
            assert doc["status"] == ("BLOCKED" if unkeyed else "PASS")
        else:
            assert doc["status"] == "FAIL"
            money = {p[1] for p in planted if p[0] == "changed_value" and p[3]}
            for i, t in enumerate(truth.tables, start=1):
                totals = checks.get(f"K13.20.{i:02d}")
                changed_money = any(
                    p[1] == t.name and dict(t.columns)[p[3]] in ("dec", "rate")
                    for p in planted
                    if p[0] == "changed_value"
                )
                if changed_money:
                    assert totals is not None and totals["status"] == "FAIL", t.name
            assert money
        for p in planted:
            scored[p[0]] = scored.get(p[0], 0) + 1
    # Every kind of fault was planted at least once for this company.
    assert {"changed_value", "duplicate_row", "missing_row", "extra_row"} <= set(scored), scored

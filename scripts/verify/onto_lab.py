"""ONTO-LAB scorer: what DMS derives from six messy companies, against the truth.

    python scripts/verify/onto_lab.py                      # all companies, flag off and on
    python scripts/verify/onto_lab.py --set tuning         # warehouse, startup, lcc only
    python scripts/verify/onto_lab.py --json out.json
    python scripts/verify/onto_lab.py --self-test          # CI: no wrong verified link, flag on

Offline and model-free: it runs ``derive_and_verify``, the same step a connected
SQL source gets, on the landed DuckDB copy. A **served** link is one the ask path
may join through (measured many-to-one, nothing against it). ``wrong`` counts
served links the business does not have. That number must be 0.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
for part in (
    "apps/api",
    "packages/core",
    "packages/executor",
    "packages/cortex_client",
    "packages/ledger",
    "tests/onto_lab",
):
    sys.path.insert(0, str(ROOT / part))

import companies as lab  # noqa: E402
import duckdb  # noqa: E402
from dms_executor import link_evidence, space_ontology  # noqa: E402

PATHS = "bronze."


def _landed(table: str) -> str:
    """The name a SQL connector lands it under: source schema joined, lower case."""
    return f"public_{table.lower()}"


def _as_landed(company: lab.Company) -> lab.Company:
    out = copy.deepcopy(company)
    for t in out.tables:
        t.name = _landed(t.name)
        t.fks = [(col, _landed(parent), pcol) for col, parent, pcol in t.fks]
    return out


def _pr(found: set[Any], truth: set[Any]) -> dict[str, Any]:
    ok = len(found & truth)
    return {
        "ok": ok,
        "found": len(found),
        "truth": len(truth),
        "precision": round(ok / len(found), 3) if found else None,
        "recall": round(ok / len(truth), 3) if truth else None,
    }


def derive(company: lab.Company, flag: bool) -> tuple[dict[str, Any], set[str]]:
    old = os.environ.get(link_evidence.FLAG)
    os.environ[link_evidence.FLAG] = "1" if flag else "0"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "lab.duckdb"
            con = duckdb.connect(str(db))
            lab.load_duckdb(con, company)
            con.close()
            body, violations = space_ontology.derive_and_verify(lab.catalog(company), warehouse=db)
    finally:
        if old is None:
            os.environ.pop(link_evidence.FLAG, None)
        else:
            os.environ[link_evidence.FLAG] = old
    return body, {v.subject for v in violations}


def score(name: str, variant: str, flag: bool) -> dict[str, Any]:
    """Derive over the landed names, as a live connect does, and compare on the source names."""
    company = lab.build(name, variant)
    body, failed = derive(_as_landed(company), flag)
    source = {PATHS + _landed(t.name): t.name for t in company.tables}

    def _bare(path: str) -> str:
        return source.get(path, path)

    truth_links = set(company.links)
    served: set[tuple[str, str, str, str]] = set()
    for link_name, link in body["links"].items():
        if (
            link["cardinality"] == "many_to_one"
            and link_name not in failed
            and link["from"] not in failed
            and link["to"] not in failed
            and len(link["from_columns"]) == 1
        ):
            served.add(
                (
                    _bare(link["from"]),
                    link["from_columns"][0],
                    _bare(link["to"]),
                    link["to_columns"][0],
                )
            )
    asked = {
        (_bare(p["from"]), p["from_columns"][0], _bare(p["to"]), p["to_columns"][0])
        for p in body.get("proposed_links") or []
    }
    truth_keys = {(t, tuple(sorted(k))) for t, k in lab.build(name).keys.items()}
    keys = {
        (_bare(t), tuple(sorted(o["key"])))
        for t, o in body["objects"].items()
        if o["key"] and t not in failed
    }
    facts = body.get("column_facts") or {}

    def cols(kind: str) -> set[tuple[str, str]]:
        return {(_bare(r["table"]), r["column"]) for r in facts.get(kind, [])}

    units = {
        (_bare(r["table"]), r["column"]): r["unit"] for r in facts.get("measure_candidates", [])
    }
    money = {
        (t, c): u for t, c, u in company.measures if u == "multi" or len(u) == 3 and u.isupper()
    }
    return {
        "company": name,
        "variant": variant,
        "flag": flag,
        "objects": len(body["objects"]),
        "tables": len(company.tables),
        "keys": _pr(keys, truth_keys),
        "links": _pr(served, truth_links),
        "wrong_served": sorted(f"{a}.{b} -> {c}.{d}" for a, b, c, d in served - truth_links),
        "missed": sorted(f"{a}.{b} -> {c}.{d}" for a, b, c, d in truth_links - served),
        "missed_but_asked": len((truth_links - served) & asked),
        "questions": len(body.get("steward_questions") or []),
        "bridges_keyed": _pr({t for t, k in keys if len(k) > 1} & company.bridges, company.bridges),
        "measures": _pr(cols("measure_candidates"), {(t, c) for t, c, _ in company.measures}),
        "currency": {"ok": sum(units.get(k) == u for k, u in money.items()), "truth": len(money)},
        "dates": _pr(cols("date_columns"), set(company.date_roles)),
        "pii": _pr(cols("personal_columns"), set(company.pii)),
        "spellings": _pr(cols("spelling_variants"), set(company.spellings)),
    }


def line(r: dict[str, Any]) -> str:
    def f(m: dict[str, Any]) -> str:
        return f"{m['ok']}/{m['truth']}" + (
            f"(+{m['found'] - m['ok']})" if m["found"] > m["ok"] else ""
        )

    return (
        f"{r['company']:<9} {r['variant']:<8} {'on ' if r['flag'] else 'off'} "
        f"keys {f(r['keys']):<10} links {f(r['links']):<10} WRONG {len(r['wrong_served'])} "
        f"asked {r['missed_but_asked']:<2} q {r['questions']:<3}"
        f"meas {f(r['measures']):<9} cur {r['currency']['ok']}/{r['currency']['truth']} "
        f"dates {f(r['dates']):<9} pii {f(r['pii']):<8} spell {f(r['spellings'])}"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--set", choices=["all", "tuning", "held_out"], default="all")
    ap.add_argument("--json")
    ap.add_argument("--detail", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    names = {"all": lab.COMPANIES, "tuning": lab.TUNING, "held_out": lab.HELD_OUT}[args.set]
    flags = [True] if args.self_test else [False, True]
    results = [score(c, v, f) for c in names for v in lab.VARIANTS for f in flags]
    for r in results:
        print(line(r))
        if args.detail and r["flag"]:
            for key in ("wrong_served", "missed"):
                if r[key]:
                    print(f"    {key}: {'; '.join(r[key])}")
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1), encoding="utf-8")
    wrong = sum(len(r["wrong_served"]) for r in results if r["flag"])
    print(f"wrong served links with {link_evidence.FLAG}=1: {wrong}")
    return 1 if args.self_test and wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())

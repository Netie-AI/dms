"""ONTO-LAB: two or more runs side by side, question by question.

``python onto_lab_compare.py label=folder:arm ... [--only a,b] [--diff base]``
prints totals per company (right / wrong / not answered, a row's name accepted
for its key) and, against ``--diff``, each answer lost or gained with the reason
the run gave. Synthetic data only; no question text is printed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import duckdb  # noqa: E402
import onto_lab_live as live  # noqa: E402
from questions_v2 import V2  # noqa: E402


def verdicts(
    runs: dict[str, tuple[str, str]], name: str, v2: bool = False
) -> dict[str, dict[int, tuple[str, str]]]:
    company = live.lab.build(name)
    # One thread: row-by-row loading on a shared host crawls with a thread per core.
    con = duckdb.connect(config={"threads": 1})
    live.lab.load_duckdb(con, company, "main")
    codes = live.name_codes(company)

    def coded(value: Any) -> Any:
        return codes.get(value.strip().casefold(), value) if isinstance(value, str) else value

    out: dict[str, dict[int, tuple[str, str]]] = {label: {} for label in runs}
    for i, (_q, sql) in enumerate(live.QUESTIONS[name]):
        sql = V2.get(name, {}).get(i, sql) if v2 else sql
        trap = sql in (live.ASK, live.REFUSE)
        gold = None if trap else con.execute(sql).fetchall()
        for label, (folder, arm) in runs.items():
            path = Path(folder) / f"ans-{arm}-{name}.json"
            if not path.is_file():
                continue
            rec = json.loads(path.read_text(encoding="utf-8")).get(str(i))
            if rec is None:
                continue
            verdict = live.judge(sql, gold, rec)
            if verdict == "wrong" and not trap:
                rows = [{k: coded(v) for k, v in r.items()} for r in rec.get("rows") or []]
                named = [tuple(coded(v) for v in row) for row in gold or []]
                if live.rows_match(rows, named):
                    verdict = "right"
            why = rec.get("reason") or ("asked" if rec.get("asked") else "")
            out[label][i] = (verdict, str(why)[:90])
    return out


def bucket(verdict: str) -> str:
    return "right" if verdict.startswith("right") else "wrong" if verdict == "wrong" else "none"


def main(argv: list[str]) -> int:
    only, base, v2 = "", "", False
    runs: dict[str, tuple[str, str]] = {}
    for arg in argv:
        if arg.startswith("--only="):
            only = arg[7:]
        elif arg == "--v2":
            v2 = True
        elif arg.startswith("--diff="):
            base = arg[7:]
        else:
            label, _, rest = arg.partition("=")
            folder, _, arm = rest.rpartition(":")
            runs[label] = (folder, arm)
    names = [n for n in only.split(",") if n] or list(live.lab.COMPANIES)
    totals = {label: {"right": 0, "wrong": 0, "none": 0} for label in runs}
    changes: list[str] = []
    for name in names:
        got = verdicts(runs, name, v2)
        line = [f"{name:<10}"]
        for label in runs:
            tally = {"right": 0, "wrong": 0, "none": 0}
            for verdict, _ in got[label].values():
                tally[bucket(verdict)] += 1
                totals[label][bucket(verdict)] += 1
            line.append(f"{label} {tally['right']}/{tally['wrong']}/{tally['none']}")
        print("  ".join(line))
        for label in runs:
            if not base or label == base:
                continue
            for i, (verdict, why) in got[label].items():
                old = got[base].get(i)
                if old and bucket(old[0]) != bucket(verdict):
                    head = f"{label} {name} {i}: {old[0]} -> {verdict}"
                    changes.append(f"{head} | {why or '-'} | was {old[1] or '-'}")
    said = [f"{k} {v['right']}/{v['wrong']}/{v['none']}" for k, v in totals.items()]
    print("TOTAL  " + "  ".join(said))
    print("\n".join(changes))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

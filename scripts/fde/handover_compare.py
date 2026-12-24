"""PROTOTYPE, not a registered kit yet. Compare an old database with its replacement. Read-only, no AI model.

Both sides are DuckDB files here (a landed copy of each system). The mapping is
approved by a person: {"tables": {old: {"new": t, "key": [cols], "columns": {old: new}}},
"links": [[child, col, parent, pcol], ...]}.  A finding is (kind, old table, key, column).
"""
from __future__ import annotations
import duckdb

q = lambda s: '"' + s.replace('"', '""') + '"'


def compare(old_db: str, new_db: str, mapping: dict) -> dict:
    con = duckdb.connect()
    con.execute("SET threads=2; SET memory_limit='1GB'")
    con.execute(f"ATTACH '{old_db}' AS o (READ_ONLY); ATTACH '{new_db}' AS n (READ_ONLY)")
    found, unchecked, totals = set(), [], []
    for t, m in mapping["tables"].items():
        O, N = f"o.bronze.{q(t)}", f"n.bronze.{q(m['new'])}"
        key, cols = m["key"], m["columns"]
        if not key:
            unchecked.append(t)
            continue
        ko = ", ".join(f"a.{q(k)}" for k in key)
        on = " AND ".join(f"a.{q(k)} IS NOT DISTINCT FROM b.{q(cols[k])}" for k in key)
        for r in con.execute(f"SELECT {ko} FROM {O} a WHERE NOT EXISTS (SELECT 1 FROM {N} b WHERE {on})").fetchall():
            found.add(("missing_row", t, r, ""))
        kn = ", ".join(f"b.{q(cols[k])}" for k in key)
        for r in con.execute(f"SELECT {kn} FROM {N} b WHERE NOT EXISTS (SELECT 1 FROM {O} a WHERE {on})").fetchall():
            found.add(("extra_row", t, r, ""))
        for r in con.execute(f"SELECT {kn} FROM {N} b GROUP BY ALL HAVING count(*) > 1").fetchall():
            found.add(("duplicate_row", t, r, ""))
        for c, d in cols.items():
            if c in key:
                continue
            for r in con.execute(f"SELECT DISTINCT {ko} FROM {O} a JOIN {N} b ON {on} "
                                 f"WHERE a.{q(c)} IS DISTINCT FROM b.{q(d)}").fetchall():
                found.add(("changed_value", t, r, c))
    for child, col, parent, pcol in mapping["links"]:
        m, p = mapping["tables"][child], mapping["tables"][parent]
        if not m["key"]:
            continue
        sel = ", ".join(f"b.{q(m['columns'][k])}" for k in m["key"])
        dangling = lambda side, ct, cc, pt, pc, s: con.execute(
            f"SELECT {s} FROM {side}.bronze.{q(ct)} b WHERE b.{q(cc)} IS NOT NULL AND NOT EXISTS "
            f"(SELECT 1 FROM {side}.bronze.{q(pt)} p WHERE p.{q(pc)} = b.{q(cc)})").fetchall()
        before = set(dangling("o", child, col, parent, pcol, ", ".join(f"b.{q(k)}" for k in m["key"])))
        for r in dangling("n", m["new"], m["columns"][col], p["new"], p["columns"][pcol], sel):
            if r not in before:
                found.add(("broken_link", child, r, col))
    con.close()
    return {"found": found, "unchecked": unchecked}

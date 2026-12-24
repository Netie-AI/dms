"""Test copy only: run statements kept by trace_sql.py again and say what came of each."""

import json
import os
import sys
import time

from dms_core.people_map import space_map_store
from dms_executor import inplace_query as q

want = sys.argv[1] if len(sys.argv) > 1 else "unverified_join"
seen = set()
for line in open("/t/sql.log", encoding="utf-8"):
    d = json.loads(line)
    if want not in d["out"] or d["sql"] in seen:
        continue
    seen.add(d["sql"])
    space = os.environ["SPACE"]
    from dms_api.routes import chat  # noqa: F401 - loads the source registry

    con = __import__("duckdb").connect(os.environ["DMS_WAREHOUSE_DB"], read_only=True)
    lake = {
        f"{s}.{t}" if s != "main" else t
        for s, t in con.execute(
            "select table_schema, table_name from information_schema.tables"
        ).fetchall()
    }
    con.close()
    cat = q.build_space_catalog(
        space_id=space, warehouse=__import__("pathlib").Path(os.environ["DMS_WAREHOUSE_DB"]),
        lake_grantable=lake, caller_person_id=os.environ.get("WHO"),
    )
    t = time.time()
    try:
        r = q.execute_space_sql(d["sql"], cat)
        out = [list(x.values()) for x in r.rows[:6]]
    except Exception as exc:  # noqa: BLE001
        out = f"{type(exc).__name__}: {exc}"
    print(round(time.time() - t, 1), "s |", str(out)[:400], "|", list((cat.get("measured_links") or {}))[:3])
    print("   ", d["sql"][:200])
_ = space_map_store

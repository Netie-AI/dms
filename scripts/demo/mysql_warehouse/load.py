"""Load the warehouse seed into an existing MySQL 8 server, then prove the load.

Demo tooling, not DMS: this script holds an admin login because loading is a write.
DMS itself only ever connects as the SELECT-only login (see connect_proof.py).

  export MYSQL_WH_ADMIN_PASSWORD=...   # admin login, used for the load only
  export MYSQL_WH_PASSWORD=...         # password to give the read-only login
  python scripts/demo/mysql_warehouse/load.py --host 127.0.0.1 --port 3307 \\
      --admin-user root --database mwh --create-readonly-user dms_ro

Steps: generate the dump (or read ``--sql``), CREATE DATABASE IF NOT EXISTS, run every
statement, optionally create the read-only login with SELECT on this database only,
then read every table back and compare with ``eval/mysql_warehouse/seed_fingerprint.json``
(row count and canonical row hash per table). Exit 1 if any table differs.

The same load with the stock client, for a host without Python:

  mysql -h 127.0.0.1 -P 3307 -u root -p -e "CREATE DATABASE IF NOT EXISTS mwh"
  mysql -h 127.0.0.1 -P 3307 -u root -p mwh < data/demo/mysql_warehouse/seed.sql
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def iter_statements(lines: Any) -> Any:
    """Split the dump on statement ends. Every statement in it ends with ';' at line end."""
    buf: list[str] = []
    for line in lines:
        if not buf and (not line.strip() or line.startswith("--")):
            continue
        buf.append(line)
        if line.rstrip("\n").endswith(";"):
            yield "".join(buf)
            buf = []
    if "".join(buf).strip():
        yield "".join(buf)


def _ident(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise SystemExit(f"refused identifier: {name!r}")
    return name


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Load the MySQL warehouse seed")
    ap.add_argument("--host", default=os.environ.get("MYSQL_WH_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("MYSQL_WH_PORT", "3307")))
    ap.add_argument("--database", default=os.environ.get("MYSQL_WH_DATABASE", "mwh"))
    ap.add_argument("--admin-user", default=os.environ.get("MYSQL_WH_ADMIN_USER", "root"))
    ap.add_argument("--sql", type=Path, help="an existing dump; default: generate now")
    ap.add_argument("--create-readonly-user", metavar="USER")
    ap.add_argument("--verify-only", action="store_true", help="skip the load, only verify")
    args = ap.parse_args(argv)

    import pymysql

    seed = _load_module("mysql_warehouse_seed", HERE / "seed.py")
    gold = _load_module("mysql_warehouse_gold", ROOT / "eval" / "mysql_warehouse" / "gold.py")
    database = _ident(args.database)
    admin_password = os.environ.get("MYSQL_WH_ADMIN_PASSWORD", "")

    con = pymysql.connect(
        host=args.host,
        port=args.port,
        user=args.admin_user,
        password=admin_password,
        connect_timeout=10,
        autocommit=True,
    )
    try:
        cur = con.cursor()
        if not args.verify_only:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{database}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
            )
            cur.execute(f"USE `{database}`")
            if args.sql:
                with args.sql.open(encoding="utf-8") as fh:
                    statements = list(iter_statements(fh))
            else:
                text = "".join(seed.iter_mysql_dump(seed.generate(seed.DEFAULT_SEED)))
                statements = list(iter_statements(text.splitlines(keepends=True)))
            for n, stmt in enumerate(statements, start=1):
                cur.execute(stmt)
                if n % 100 == 0:
                    print(f"statements={n}/{len(statements)}", flush=True)
            print(f"loaded statements={len(statements)} database={database}")
        if args.create_readonly_user:
            ro_user = _ident(args.create_readonly_user)
            ro_password = os.environ.get("MYSQL_WH_PASSWORD", "")
            if not ro_password:
                raise SystemExit("set MYSQL_WH_PASSWORD for the read-only login")
            cur.execute(
                f"CREATE USER IF NOT EXISTS '{ro_user}'@'%%' IDENTIFIED BY %s", (ro_password,)
            )
            cur.execute(f"ALTER USER '{ro_user}'@'%%' IDENTIFIED BY %s", (ro_password,))
            # No bind parameters here, so pymysql does not %-format: a single '%'.
            cur.execute(f"GRANT SELECT, SHOW VIEW ON `{database}`.* TO '{ro_user}'@'%'")
            print(f"readonly_user={ro_user} grant=SELECT,SHOW VIEW on {database}.*")
        cur.close()
    finally:
        con.close()

    engine = gold.MySQLEngine(
        host=args.host,
        port=args.port,
        database=database,
        user=args.admin_user,
        password=admin_password,
    )
    try:
        problems = gold.check_fingerprint(engine)
        for t in seed.SCHEMA:
            n = engine.run(f"SELECT COUNT(*) FROM `{t.name}`")[1][0][0]
            print(f"{t.name}={n}")
    finally:
        engine.close()
    for p in problems:
        print("FAIL fingerprint", p)
    print(f"engine={engine.label}")
    print(f"fingerprint_ok={not problems}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

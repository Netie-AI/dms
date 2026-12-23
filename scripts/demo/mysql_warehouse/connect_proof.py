"""Read-only connect proof: the DMS MySQL connector against the warehouse seed.

Uses only the existing, dataset-agnostic connector code (``kind="mysql"``):

1. ``dms_executor.connectors.probe_source``: connect, server version, the base
   tables this login can see.
2. Row counts through ``connectors.run_live_select`` (the guarded live read), one
   ``SELECT COUNT(*)`` per table, compared with ``eval/mysql_warehouse/seed_fingerprint.json``.
3. Writes refused, three layers, each must refuse on its own:
   a. the SQL guard (``guarded_reason`` via ``run_live_select``): INSERT, UPDATE,
      DELETE, DROP, CREATE, a second statement, SELECT ... INTO, SELECT ... FOR UPDATE;
   b. the session: ``db_connector.connect`` with ``DMS_HARNESS_SEC=1`` sets
      ``transaction_read_only``; a raw UPDATE sent past the guard must fail with
      MySQL error 1792 (read-only transaction), or 1142 if the grant stops it first;
   c. the grant: a plain pymysql session of the same login, no read-only flag,
      must still be refused (1142 command denied) - the login holds SELECT only.

The write probes are ``UPDATE warehouses SET city = city WHERE 1 = 0``: even on a
server that wrongly accepted it, no row changes. The report never prints the
password. Exit 0 only when every check passes.

  MYSQL_WH_PASSWORD=... python scripts/demo/mysql_warehouse/connect_proof.py \\
      --host 127.0.0.1 --port 3307 --database mwh --user dms_ro --tls unverified \\
      --out data/demo/mysql_warehouse/connect_proof.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
for _pkg in ("core", "cortex_client", "executor", "ledger"):
    _p = str(ROOT / "packages" / _pkg)
    if _p not in sys.path:
        sys.path.insert(0, _p)

FINGERPRINT = ROOT / "eval" / "mysql_warehouse" / "seed_fingerprint.json"
HARMLESS_WRITE = "UPDATE warehouses SET city = city WHERE 1 = 0"
#: MySQL errors that mean "this write was refused": read-only transaction, command
#: denied, server running read-only.
REFUSED_ERRNO = {1792: "read_only_transaction", 1142: "command_denied", 1290: "server_read_only"}


def guard_probes(database: str) -> dict[str, str]:
    t = f"{database}.warehouses"
    return {
        "insert": f"INSERT INTO {t} (warehouse_id) VALUES (99)",
        "update": f"UPDATE {t} SET city = 'x'",
        "delete": f"DELETE FROM {t}",
        "drop": f"DROP TABLE {t}",
        "create": f"CREATE TABLE {database}.x AS SELECT * FROM {t}",
        "multi_statement": f"SELECT 1 FROM {t}; DELETE FROM {t}",
        "select_into": f"SELECT * INTO OUTFILE '/tmp/x' FROM {t}",
        "select_for_update": f"SELECT * FROM {t} FOR UPDATE",
    }


def _errno(exc: BaseException) -> int | None:
    return exc.args[0] if exc.args and isinstance(exc.args[0], int) else None


def _try_write(con: Any) -> dict[str, Any]:
    cur = con.cursor()
    try:
        cur.execute(HARMLESS_WRITE)
    except Exception as exc:  # noqa: BLE001 - the refusal is the expected outcome
        code = _errno(exc)
        return {
            "refused": code in REFUSED_ERRNO,
            "errno": code,
            "meaning": REFUSED_ERRNO.get(code or -1, "unexpected_error"),
        }
    finally:
        cur.close()
        try:
            con.rollback()
        except Exception:  # noqa: BLE001
            pass
    return {"refused": False, "errno": None, "meaning": "write_accepted"}


def run_proof(
    *, host: str, port: int, database: str, user: str, password: str, tls: str
) -> dict[str, Any]:
    from dms_executor import connectors, db_connector

    report: dict[str, Any] = {"target": f"mysql://{user}@{host}:{port}/{database}", "tls": tls}
    checks: dict[str, bool] = {}

    # 1. Probe: version and tables.
    probe = connectors.probe_source(
        kind="mysql",
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        tls=tls != "off",
    )
    tables = sorted(probe["tables"])
    report["server_version"] = probe["server_version"]
    report["tables"] = tables
    expected = json.loads(FINGERPRINT.read_text(encoding="utf-8"))["tables"]
    want = sorted(f"{database}.{name}" for name in expected)
    checks["tables_listed"] = tables == want

    # 2. Row counts through the guarded live read.
    counts: dict[str, Any] = {}
    for qualified in tables:
        page = connectors.run_live_select(
            kind="mysql",
            host=host,
            port=port,
            database=database,
            user=user,
            password=password,
            tls=tls != "off",
            grantable=set(tables),
            sql=f"SELECT COUNT(*) AS n FROM {qualified}",
            confirm_runaway=True,
        )
        counts[qualified.split(".", 1)[1]] = int(page["rows"][0]["n"])
    report["row_counts"] = counts
    checks["row_counts_match_seed"] = counts == {k: v["rows"] for k, v in expected.items()}

    # 3a. The guard refuses every write shape before it reaches the server.
    guard: dict[str, str] = {}
    for name, sql in guard_probes(database).items():
        try:
            connectors.run_live_select(
                kind="mysql",
                host=host,
                port=port,
                database=database,
                user=user,
                password=password,
                tls=tls != "off",
                grantable=set(tables),
                sql=sql,
                confirm_runaway=True,
            )
            guard[name] = "ACCEPTED"
        except connectors.ConnectQueryError as exc:
            guard[name] = exc.code
    report["guard_refusals"] = guard
    checks["guard_refuses_writes"] = all(v != "ACCEPTED" for v in guard.values())

    # 3b. The session refuses a write sent past the guard.
    cfg = db_connector.SourceConfig(
        kind="mysql",
        host=host,
        database=database,
        user=user,
        password=password,
        port=port,
        encrypt=tls != "off",
        trust_server_certificate=tls == "unverified",
    )
    previous = os.environ.get("DMS_HARNESS_SEC")
    os.environ["DMS_HARNESS_SEC"] = "1"
    try:
        with db_connector.connect(cfg) as con:
            report["session_write"] = _try_write(con)
    finally:
        if previous is None:
            os.environ.pop("DMS_HARNESS_SEC", None)
        else:
            os.environ["DMS_HARNESS_SEC"] = previous
    checks["session_refuses_write"] = report["session_write"]["refused"]

    # 3c. The grant refuses it with no read-only flag at all.
    import pymysql

    kwargs: dict[str, Any] = {}
    if tls != "off":
        import ssl

        ctx = ssl.create_default_context()
        if tls == "unverified":
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        kwargs["ssl"] = ctx
    raw = pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        database=database,
        connect_timeout=10,
        **kwargs,
    )
    try:
        report["grant_write"] = _try_write(raw)
        cur = raw.cursor()
        try:
            cur.execute("SHOW GRANTS FOR CURRENT_USER()")
            report["grants"] = [str(r[0]) for r in cur.fetchall()]
        finally:
            cur.close()
    finally:
        raw.close()
    checks["grant_refuses_write"] = report["grant_write"]["refused"]

    report["checks"] = checks
    report["ok"] = all(checks.values())
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only connect proof (MySQL warehouse demo)")
    ap.add_argument("--host", default=os.environ.get("MYSQL_WH_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("MYSQL_WH_PORT", "3307")))
    ap.add_argument("--database", default=os.environ.get("MYSQL_WH_DATABASE", "mwh"))
    ap.add_argument("--user", default=os.environ.get("MYSQL_WH_USER", "dms_ro"))
    ap.add_argument(
        "--tls",
        choices=("verified", "unverified", "off"),
        default="unverified",
        help="local compose MySQL has a self-signed certificate",
    )
    ap.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    password = os.environ.get("MYSQL_WH_PASSWORD", "")
    report = run_proof(
        host=args.host,
        port=args.port,
        database=args.database,
        user=args.user,
        password=password,
        tls=args.tls,
    )
    text = json.dumps(report, indent=2, sort_keys=True)
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

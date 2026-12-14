"""One query job, in its own process. Started by ``query_jobs``; not imported by it.

Why a process: DuckDB tracks query progress only when the connection set
``enable_progress_bar`` before ``lock_configuration``, and that setting is
per connection, not inherited by cursors. The serving parent is locked, so a
job cannot turn progress on there. A child opens the lake read-only with its
own ``memory_limit``, ``threads`` and ``temp_directory`` (the spill
directory), turns progress on, then locks the config. External access stays
off, so the SQL cannot read or write a file. The child also gives the job
its own peak RSS and a cancel that always ends (interrupt, then kill).

Protocol. Line 1 of stdin is one JSON object: ``warehouse``, ``sql``,
``result_path``, ``spill_dir``, ``memory_limit``, ``threads``,
``preview_rows``, ``poll_s``. Any later stdin line ``cancel`` interrupts the
query. Every stdout line is one JSON event with ``event`` set to
``estimate``, ``progress``, ``writing``, ``done``, ``cancelled`` or
``failed``. A failure carries an error class name, never the engine
message: DuckDB echoes cell values and paths in its messages.

The full result is written to Parquet with pyarrow in record batches. No
LIMIT is added. ``row_count`` is the rows written and ``sha256`` is the
file's hash. ``preview`` is the first ``preview_rows`` rows, for display only.

This module imports only the standard library, duckdb, pyarrow and the
sibling ``lake_registry`` file (itself standard library and duckdb only), so
the child starts small and its RSS is the query's, not the app's. The lake
file is opened through ``lake_registry.connect_job_file``.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import hashlib
import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

#: Rows per Arrow batch while the result streams to Parquet.
BATCH_ROWS = 100_000

_emit_lock = threading.Lock()


def emit(event: dict[str, Any]) -> None:
    line = json.dumps(event, separators=(",", ":"), default=str)
    with _emit_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def rss_bytes() -> int:
    """Resident set now, from /proc. 0 where /proc is absent."""
    try:
        with open("/proc/self/statm", encoding="ascii") as fh:
            pages = int(fh.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return 0


def peak_rss_bytes() -> int:
    """High-water RSS of this process. Linux reports ``ru_maxrss`` in KiB.

    0 where ``resource`` is absent (Windows): not measured, not zero memory.
    """
    try:
        import resource
    except ImportError:
        return 0
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak) * (1 if sys.platform == "darwin" else 1024)


def dir_bytes(path: Path) -> int:
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
    except OSError:
        return 0
    return total


def _cell(value: Any) -> Any:
    """JSON-safe cell for the preview. Decimals and dates keep their exact text."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return (
            value if value == value and value not in (float("inf"), float("-inf")) else str(value)
        )
    if isinstance(value, (decimal.Decimal, _dt.date, _dt.datetime, _dt.time, _dt.timedelta)):
        return str(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    return str(value)


def _estimated(info: dict[str, Any]) -> int | None:
    raw = info.get("Estimated Cardinality")
    if raw is None:
        return None
    text = str(raw).strip().lstrip("~").replace(",", "")
    try:
        return int(float(text))
    except ValueError:
        return None


def plan_estimate(con: Any, sql: str) -> dict[str, Any]:
    """The optimizer's estimate from ``EXPLAIN (FORMAT JSON)``. Nothing executes.

    ``scans`` names each base table read, its stored row count
    (``duckdb_tables().estimated_size``) and the rows the plan expects out of
    that scan. ``scan_rows`` is the sum of stored rows over the scans.
    ``result_rows`` is the root's estimated cardinality when the plan gives
    one. These are the planner's figures, not a measurement.
    """
    raw = con.execute("EXPLAIN (FORMAT JSON) " + sql).fetchall()
    plan = json.loads(raw[0][1]) if raw else []
    sizes: dict[str, int] = {}
    for schema, table, size in con.execute(
        "SELECT schema_name, table_name, estimated_size FROM duckdb_tables()"
    ).fetchall():
        sizes[f"{schema}.{table}".lower()] = int(size or 0)
    scans: list[dict[str, Any]] = []
    operators = 0
    peak = 0
    result_rows: int | None = None

    def walk(node: dict[str, Any]) -> None:
        nonlocal operators, peak, result_rows
        operators += 1
        info = node.get("extra_info") or {}
        if not isinstance(info, dict):
            info = {}
        est = _estimated(info)
        if est is not None:
            peak = max(peak, est)
            if result_rows is None:
                result_rows = est
        table = info.get("Table")
        if isinstance(table, str) and table:
            parts = table.split(".")
            key = ".".join(parts[-2:]).lower()
            scans.append(
                {
                    "table": key,
                    "table_rows": sizes.get(key),
                    "rows_out": est,
                }
            )
        for child in node.get("children") or []:
            if isinstance(child, dict):
                walk(child)

    for root in plan if isinstance(plan, list) else [plan]:
        if isinstance(root, dict):
            walk(root)
    return {
        "operators": operators,
        "scans": scans,
        "scan_rows": sum(int(s["table_rows"] or 0) for s in scans),
        "max_operator_rows": peak,
        "result_rows": result_rows,
    }


def _lake_registry() -> Any:
    """``lake_registry``, the one module that opens lake files.

    The child runs ``python -I`` on this file, so the ``dms_executor`` package
    is not importable here. ``lake_registry`` imports only the standard library
    and duckdb, so it is loaded from its sibling file. In the API process the
    already-imported module is reused.
    """
    name = "dms_executor.lake_registry"
    mod = sys.modules.get(name)
    if mod is not None:
        return mod
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).with_name("lake_registry.py")
    )
    if spec is None or spec.loader is None:
        raise ImportError(name)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def open_lake(cfg: dict[str, Any]) -> Any:
    spill = Path(cfg["spill_dir"])
    spill.mkdir(parents=True, exist_ok=True)
    con = _lake_registry().connect_job_file(
        cfg["warehouse"],
        memory_limit=str(cfg["memory_limit"]),
        threads=int(cfg["threads"]),
        temp_directory=spill,
    )
    con.execute("SET enable_progress_bar=true")
    con.execute("SET enable_progress_bar_print=false")
    # Track from the first millisecond. The default waits 2s before tracking.
    con.execute("SET progress_bar_time=0")
    con.execute("SET enable_external_access=false")
    con.execute("SET lock_configuration=true")
    return con


def one_select(con: Any, sql: str) -> str | None:
    """None when ``sql`` is one SELECT. The type is the parser's."""
    import duckdb

    try:
        stmts = con.extract_statements(sql)
    except Exception as exc:  # noqa: BLE001 - nothing ran
        return f"explain:{type(exc).__name__}"
    if len(stmts) != 1:
        return "multi_statement"
    if stmts[0].type != duckdb.StatementType.SELECT:
        return "statement_not_allowed"
    return None


def run(cfg: dict[str, Any]) -> int:
    t0 = time.monotonic()
    sql = str(cfg["sql"])
    spill = Path(cfg["spill_dir"])
    poll_s = float(cfg.get("poll_s") or 0.25)
    preview_n = int(cfg.get("preview_rows") or 50)
    try:
        con = open_lake(cfg)
    except Exception as exc:  # noqa: BLE001
        emit({"event": "failed", "error": f"open:{type(exc).__name__}"})
        return 1
    refused = one_select(con, sql)
    if refused:
        emit({"event": "failed", "error": refused})
        return 1
    try:
        estimate = plan_estimate(con, sql)
    except Exception as exc:  # noqa: BLE001
        emit({"event": "failed", "error": f"explain:{type(exc).__name__}"})
        return 1
    emit({"event": "estimate", "estimate": estimate, "t_ms": int((time.monotonic() - t0) * 1000)})

    # The query runs on ``con`` itself: a cursor is a new client context and
    # would not carry the progress settings made above. The probe only reads
    # the temporary-file list.
    cur = con
    probe = con.cursor()
    state: dict[str, Any] = {"phase": "running", "rows": 0}
    cancelled = threading.Event()
    finished = threading.Event()
    #: Set once the 0% edge is out, so no engine sample is emitted before it.
    started = threading.Event()

    def listen() -> None:
        for line in sys.stdin:
            if line.strip() == "cancel":
                cancelled.set()
                try:
                    cur.interrupt()
                except Exception:  # noqa: BLE001 - interrupt is best-effort
                    pass
                return

    threading.Thread(target=listen, name="job-cancel", daemon=True).start()

    spill_peak = 0

    def spill_now() -> int:
        try:
            row = probe.execute(
                "SELECT COALESCE(SUM(size), 0) FROM duckdb_temporary_files()"
            ).fetchone()
            engine = int(row[0]) if row else 0
        except Exception:  # noqa: BLE001 - the probe is best-effort
            engine = 0
        return max(engine, dir_bytes(spill))

    def boundary(kind: str, pct: float) -> None:
        """A phase edge the job itself observed, not a DuckDB progress sample."""
        emit(
            {
                "event": kind,
                "progress": pct,
                "source": "boundary",
                "rows": state["rows"],
                "spill_bytes": spill_peak,
                "rss_bytes": rss_bytes(),
                "t_ms": int((time.monotonic() - t0) * 1000),
            }
        )

    def work() -> None:
        import pyarrow.parquet as pq

        result_path = Path(cfg["result_path"])
        result_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = result_path.with_suffix(".parquet.part")
        try:
            boundary("progress", 0.0)
            started.set()
            cur.execute(sql)
            # duckdb 1.4 renamed fetch_record_batch to to_arrow_reader.
            to_reader = getattr(cur, "to_arrow_reader", None) or cur.fetch_record_batch
            reader = to_reader(BATCH_ROWS)
            state["phase"] = "writing"
            writer = None
            preview: list[dict[str, Any]] = []
            columns: list[dict[str, str]] = []
            rows = 0
            try:
                for batch in reader:
                    if cancelled.is_set():
                        raise InterruptedError()
                    if writer is None:
                        writer = pq.ParquetWriter(str(tmp), batch.schema)
                        columns = [{"name": f.name, "type": str(f.type)} for f in batch.schema]
                    writer.write_batch(batch)
                    if len(preview) < preview_n:
                        take = batch.slice(0, preview_n - len(preview)).to_pylist()
                        preview.extend({k: _cell(v) for k, v in r.items()} for r in take)
                    rows += batch.num_rows
                    state["rows"] = rows
                # The reader is drained: the query has finished executing.
                boundary("writing", 100.0)
                if writer is None:
                    schema = reader.schema
                    writer = pq.ParquetWriter(str(tmp), schema)
                    columns = [{"name": f.name, "type": str(f.type)} for f in schema]
            finally:
                if writer is not None:
                    writer.close()
            digest = hashlib.sha256()
            with open(tmp, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(chunk)
            os.replace(tmp, result_path)
            state.update(
                phase="done",
                row_count=rows,
                columns=columns,
                preview=preview,
                sha256=digest.hexdigest(),
                result_bytes=result_path.stat().st_size,
            )
        except BaseException as exc:  # noqa: BLE001 - reported as an event
            tmp.unlink(missing_ok=True)
            interrupted = cancelled.is_set() or type(exc).__name__ in {
                "InterruptException",
                "InterruptedError",
            }
            state["phase"] = "cancelled" if interrupted else "failed"
            state["error"] = type(exc).__name__
        finally:
            finished.set()

    worker = threading.Thread(target=work, name="job-run", daemon=True)
    worker.start()
    last: tuple[Any, ...] | None = None
    last_t = 0.0
    while not finished.wait(poll_s):
        if not started.is_set():
            continue
        try:
            pct = float(cur.query_progress())
        except Exception:  # noqa: BLE001
            pct = -1.0
        spill_peak = max(spill_peak, spill_now())
        now = time.monotonic()
        snap = (state["phase"], round(pct, 1), state["rows"])
        if snap != last or now - last_t >= 1.0:
            emit(
                {
                    "event": "writing" if state["phase"] == "writing" else "progress",
                    "progress": pct if pct >= 0 else None,
                    "source": "engine",
                    "rows": state["rows"],
                    "spill_bytes": spill_peak,
                    "rss_bytes": rss_bytes(),
                    "t_ms": int((now - t0) * 1000),
                }
            )
            last, last_t = snap, now
    worker.join()
    spill_peak = max(spill_peak, spill_now())
    tail = {
        "t_ms": int((time.monotonic() - t0) * 1000),
        "peak_rss_bytes": peak_rss_bytes(),
        "spill_peak_bytes": spill_peak,
    }
    phase = state["phase"]
    if phase == "done":
        emit(
            {
                "event": "done",
                "row_count": state["row_count"],
                "columns": state["columns"],
                "preview": state["preview"],
                "sha256": state["sha256"],
                "result_bytes": state["result_bytes"],
                **tail,
            }
        )
        return 0
    if phase == "cancelled":
        emit({"event": "cancelled", **tail})
        return 0
    emit({"event": "failed", "error": f"execute:{state.get('error', 'Error')}", **tail})
    return 1


def main() -> int:
    first = sys.stdin.readline()
    try:
        cfg = json.loads(first)
    except ValueError:
        emit({"event": "failed", "error": "bad_config"})
        return 2
    if not isinstance(cfg, dict):
        emit({"event": "failed", "error": "bad_config"})
        return 2
    return run(cfg)


if __name__ == "__main__":
    sys.exit(main())

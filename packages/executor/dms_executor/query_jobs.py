"""Async query jobs for big reads. Flag ``DMS_QUERY_JOBS``, digit 1 only.

A job is one granted, read-only SELECT that may run for minutes. Submit
returns at once with a job id. The job then moves through ``queued``,
``estimate`` (the optimizer's EXPLAIN figures, before anything runs),
``running`` (DuckDB's own progress percent, spill bytes, RSS), ``writing``
(rows streamed to Parquet) and ends ``done``, ``failed``, ``cancelled`` or
``timeout``. Every step is an event a client can follow (the API serves
them as SSE). Cancel works queued or running. A timeout is a cancel the
harness sends.

The answer is never cut off: the full result is written to Parquet with
no LIMIT added, ``row_count`` is the exact rows written, and ``sha256`` is
the file's hash. The preview (first ``PREVIEW_ROWS``) and every page are
PII-masked with the ask path's fail-closed mask before they leave.

The SQL is gated before a slot is taken, with the gate the compiled ask
uses (``validate_compiled_sql``: statement count, hostile scanner, the
Space's grant allow-list, EXPLAIN). Then a child process runs it
(``query_job_worker``): read-only, external access off, config locked,
its own ``memory_limit`` and ``threads`` (``DMS_LAKE_MEMORY_LIMIT``,
``DMS_LAKE_THREADS``, the serving keys) and its own spill directory under
``DMS_QUERY_JOBS_DIR``. While it runs, this process holds one serving
lease on the lake from ``lake_registry``, so ingest waits for the job
exactly as it waits for a chat read.

Config keys and their swap scenario:

- ``DMS_QUERY_JOBS``: the flag. Off, nothing here runs and the routes are
  not mounted.
- ``DMS_QUERY_JOBS_DIR``: results and spill. Swap: the object store port
  once results leave this host (the Parquet bytes and the hash stay).
- ``DMS_QUERY_JOB_TIMEOUT_S``: default per-job budget. A request may ask
  for less or more, up to ``TIMEOUT_CEILING_S``.
- ``DMS_QUERY_JOBS_MAX_ACTIVE``: jobs running at once. Swap: a job queue
  shared by several API workers.

ponytail: jobs live in this process (one API worker), like the ask stream
slots. Ceiling: a second worker would not see them. Upgrade: the job
record in the ``dms`` schema and a shared queue.
ponytail: an ingest that arrives while a job holds its lease waits
``DMS_LAKE_INGEST_WAIT_S`` and then fails named, as it does behind a chat
read. Upgrade: a snapshot file for long reads.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

FLAG = "DMS_QUERY_JOBS"
_DIR_ENV = "DMS_QUERY_JOBS_DIR"
_TIMEOUT_ENV = "DMS_QUERY_JOB_TIMEOUT_S"
_ACTIVE_ENV = "DMS_QUERY_JOBS_MAX_ACTIVE"

DEFAULT_TIMEOUT_S = 900.0
TIMEOUT_CEILING_S = 6 * 3600.0
DEFAULT_MAX_ACTIVE = 2
MAX_ACTIVE_CEILING = 8
#: Jobs waiting for a slot. A submit past it is refused, not queued.
QUEUE_MAX = 16
#: Jobs remembered. The oldest finished job and its files go first.
JOBS_KEPT = 256
PREVIEW_ROWS = 50
PAGE_MAX = 1000
SQL_MAX_CHARS = 100_000
#: After ``cancel`` is sent, the child has this long to stop before a kill.
CANCEL_GRACE_S = 5.0
POLL_S = 0.25
#: How often the child samples DuckDB's progress, spill and RSS.
CHILD_POLL_S = 0.1

TERMINAL = frozenset({"done", "failed", "cancelled", "timeout"})
_WORKER = Path(__file__).with_name("query_job_worker.py")
#: Environment the child keeps. Keys, tokens and URLs stay in this process.
_CHILD_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")


def enabled() -> bool:
    """True only when ``DMS_QUERY_JOBS`` is the digit 1. Unset is off."""
    return os.environ.get(FLAG) == "1"


def _env_float(name: str, default: float, ceiling: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError:
        return default
    if not math.isfinite(value) or value <= 0:
        return default
    return min(value, ceiling)


def default_timeout_s() -> float:
    return _env_float(_TIMEOUT_ENV, DEFAULT_TIMEOUT_S, TIMEOUT_CEILING_S)


def max_active() -> int:
    return int(_env_float(_ACTIVE_ENV, DEFAULT_MAX_ACTIVE, MAX_ACTIVE_CEILING))


def jobs_dir() -> Path:
    raw = os.environ.get(_DIR_ENV, "").strip()
    path = (Path(raw) if raw else Path(tempfile.gettempdir()) / "dms_query_jobs").resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


class JobRefused(ValueError):
    """The SQL did not pass the gate. Nothing was queued. ``str`` is the code."""


class JobsBusy(RuntimeError):
    """``QUEUE_MAX`` jobs are already waiting. Nothing was queued."""


@dataclass
class _Job:
    job_id: str
    actor: str
    space_id: str
    sql: str
    warehouse: Path
    timeout_s: float
    gate_event_id: str | None
    created_at: str
    t0: float = field(default_factory=time.monotonic)
    status: str = "queued"
    events: list[dict[str, Any]] = field(default_factory=list)
    cond: threading.Condition = field(default_factory=threading.Condition)
    cancel_requested: bool = False
    timed_out: bool = False
    proc: subprocess.Popen[str] | None = None
    started_at: str | None = None
    finished_at: str | None = None
    estimate: dict[str, Any] | None = None
    last: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    @property
    def folder(self) -> Path:
        return jobs_dir() / self.job_id

    @property
    def result_path(self) -> Path:
        return self.folder / "result.parquet"


_LOCK = threading.Lock()
_JOBS: OrderedDict[str, _Job] = OrderedDict()
_slots_lock = threading.Lock()
_slots: threading.BoundedSemaphore | None = None
_slots_size = 0


def _slot_pool() -> threading.BoundedSemaphore:
    global _slots, _slots_size
    want = max_active()
    with _slots_lock:
        if _slots is None or _slots_size != want:
            _slots = threading.BoundedSemaphore(want)
            _slots_size = want
        return _slots


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _publish(job: _Job, stage: str, **fields: Any) -> None:
    with job.cond:
        event = {
            "seq": len(job.events),
            "stage": stage,
            "t_ms": int((time.monotonic() - job.t0) * 1000),
            **fields,
        }
        job.events.append(event)
        if stage in TERMINAL:
            job.status = stage
            job.finished_at = _now()
        elif stage in {"running", "writing"}:
            job.status = stage
        job.cond.notify_all()


def granted_tables(space_id: str, warehouse: Path) -> set[str]:
    """The Space's grant set, from the ask path's own resolver."""
    from dms_executor import Executor

    found = Executor(cortex=None, warehouse_path=warehouse).grantable_tables(space_id=space_id)
    return {str(name) for name in found}


def _evict_locked() -> None:
    while len(_JOBS) >= JOBS_KEPT:
        victim = next((j for j in _JOBS.values() if j.status in TERMINAL), None)
        if victim is None:
            return
        _JOBS.pop(victim.job_id, None)
        shutil.rmtree(victim.folder, ignore_errors=True)


def submit(
    *,
    sql: str,
    space_id: str,
    actor: str | None = None,
    event_id: str | None = None,
    timeout_s: float | None = None,
    warehouse: Path | None = None,
    grants: set[str] | None = None,
) -> dict[str, Any]:
    """Gate the SQL, queue the job, return its record. The run is in the background.

    ``grants`` is for a caller that already resolved them (the bench). The
    API passes none, so the Space's own grant set is read here.
    """
    if not enabled():
        raise PermissionError("flag_off")
    from dms_executor.demo_warehouse import warehouse_path
    from dms_executor.generative_ask import validate_compiled_sql

    statement = (sql or "").strip().rstrip(";").strip()
    if not statement:
        raise JobRefused("empty_sql")
    if len(statement) > SQL_MAX_CHARS:
        raise JobRefused("sql_too_long")
    wh = (Path(warehouse) if warehouse is not None else warehouse_path()).resolve()
    if not wh.is_file():
        raise JobRefused("warehouse_missing")
    if grants is None:
        try:
            grants = granted_tables(space_id, wh)
        except Exception:  # noqa: BLE001 - an unread grant grants nothing
            raise JobRefused("grant_unread") from None
    if not grants:
        raise JobRefused("no_granted_table")
    why = validate_compiled_sql(statement, grantable=set(grants), warehouse=wh)
    if why:
        raise JobRefused(why)
    budget = default_timeout_s() if timeout_s is None else float(timeout_s)
    if not math.isfinite(budget) or budget <= 0:
        raise JobRefused("bad_timeout")
    budget = min(budget, TIMEOUT_CEILING_S)
    job = _Job(
        job_id=uuid.uuid4().hex,
        actor=str(actor or ""),
        space_id=str(space_id),
        sql=statement,
        warehouse=wh,
        timeout_s=budget,
        gate_event_id=event_id,
        created_at=_now(),
    )
    with _LOCK:
        waiting = sum(1 for j in _JOBS.values() if j.status == "queued")
        if waiting >= QUEUE_MAX:
            raise JobsBusy("query_jobs_busy")
        _evict_locked()
        _JOBS[job.job_id] = job
    _publish(job, "queued")
    threading.Thread(
        target=_run, args=(job,), name=f"dms-job-{job.job_id[:8]}", daemon=True
    ).start()
    return _public(job)


def _child_env() -> dict[str, str]:
    return {k: os.environ[k] for k in _CHILD_ENV if k in os.environ}


_Final = tuple[str, dict[str, Any]]


def _run(job: _Job) -> None:
    """Wait for a slot, run, then publish the end.

    The terminal event goes out only after the child has exited, the lake
    lease is back and the spill directory is gone, so a client that sees
    ``done`` sees a job that holds nothing.
    """
    slots = _slot_pool()
    while not slots.acquire(timeout=POLL_S):
        if job.cancel_requested:
            _publish(job, "cancelled", reason="cancelled_while_queued")
            return
    final: _Final
    try:
        if job.cancel_requested:
            final = ("cancelled", {"reason": "cancelled_while_queued"})
        else:
            final = _run_in_slot(job)
    except Exception as exc:  # noqa: BLE001 - a job never takes the process down
        job.error = f"internal:{type(exc).__name__}"
        final = ("failed", {"error": job.error})
    finally:
        slots.release()
        shutil.rmtree(job.folder / "spill", ignore_errors=True)
    _publish(job, final[0], **final[1])


def _run_in_slot(job: _Job) -> _Final:
    from dms_executor.lake_registry import open_lake

    try:
        lease = open_lake(job.warehouse, write=False)
    except Exception as exc:  # noqa: BLE001 - named, the lake is busy or gone
        job.error = f"lake_busy:{type(exc).__name__}"
        return ("failed", {"error": job.error})
    try:
        return _spawn_and_follow(job)
    finally:
        lease.close()


def _spawn_and_follow(job: _Job) -> _Final:
    from dms_executor.lake_registry import lake_memory_limit, lake_threads

    job.folder.mkdir(parents=True, exist_ok=True)
    job.started_at = _now()
    cfg = {
        "warehouse": str(job.warehouse),
        "sql": job.sql,
        "result_path": str(job.result_path),
        "spill_dir": str(job.folder / "spill"),
        "memory_limit": lake_memory_limit(),
        "threads": lake_threads(),
        "preview_rows": PREVIEW_ROWS,
        "poll_s": CHILD_POLL_S,
    }
    proc = subprocess.Popen(
        [sys.executable, "-I", str(_WORKER)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env=_child_env(),
        cwd=str(job.folder),
        start_new_session=True,
    )
    job.proc = proc
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(json.dumps(cfg) + "\n")
    proc.stdin.flush()
    if job.cancel_requested:
        _send_cancel(job)
    deadline = time.monotonic() + job.timeout_s
    watch_stop = threading.Event()

    def watchdog() -> None:
        sent_at: float | None = None
        while not watch_stop.wait(POLL_S):
            if proc.poll() is not None:
                return
            now = time.monotonic()
            if sent_at is None and now >= deadline:
                job.timed_out = True
                _send_cancel(job)
            if sent_at is None and (job.cancel_requested or job.timed_out):
                sent_at = now
            if sent_at is not None and now - sent_at >= CANCEL_GRACE_S:
                proc.kill()
                return

    watcher = threading.Thread(target=watchdog, name="dms-job-watch", daemon=True)
    watcher.start()
    final: _Final | None = None
    try:
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                final = _on_child_event(job, event) or final
    finally:
        rc = proc.wait()
        watch_stop.set()
        watcher.join(1.0)
        for pipe in (proc.stdin, proc.stdout):
            try:
                pipe.close()
            except Exception:  # noqa: BLE001
                pass
    if final is not None:
        return final
    # The child ended without a terminal event: killed after the grace, or
    # it died (an OOM kill is SIGKILL). Name what is known.
    if job.timed_out:
        return ("timeout", {"timeout_s": job.timeout_s, "killed": True})
    if job.cancel_requested:
        return ("cancelled", {"killed": True})
    job.error = f"worker_exit:{rc}"
    return ("failed", {"error": job.error})


def _send_cancel(job: _Job) -> None:
    proc = job.proc
    if proc is None or proc.stdin is None:
        return
    try:
        proc.stdin.write("cancel\n")
        proc.stdin.flush()
    except (OSError, ValueError):
        pass


def _masked_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from dms_core.pii import fail_closed_mask_payload

    masked = fail_closed_mask_payload(text="", rows=rows, values=[], sources=[])
    shown = masked.get("rows") if isinstance(masked, dict) else None
    return [dict(r) for r in (shown or []) if isinstance(r, dict)]


def _on_child_event(job: _Job, event: dict[str, Any]) -> _Final | None:
    """Publish a running event now. A terminal one is returned, not published."""
    kind = event.get("event")
    meters: dict[str, Any] = {
        k: event.get(k)
        for k in ("progress", "source", "rows", "spill_bytes", "rss_bytes")
        if k in event
    }
    if kind == "estimate" and isinstance(event.get("estimate"), dict):
        job.estimate = event["estimate"]
        _publish(job, "estimate", estimate=job.estimate)
        return None
    if kind in {"progress", "writing"}:
        job.last = meters
        _publish(job, "running" if kind == "progress" else "writing", **meters)
        return None
    tail: dict[str, Any] = {
        k: event.get(k) for k in ("peak_rss_bytes", "spill_peak_bytes") if event.get(k) is not None
    }
    tail["elapsed_ms"] = event.get("t_ms")
    if kind == "done":
        raw = event.get("preview")
        preview: list[Any] = raw if isinstance(raw, list) else []
        job.result = {
            "row_count": int(event.get("row_count") or 0),
            "columns": event.get("columns") or [],
            "preview": _masked_rows([r for r in preview if isinstance(r, dict)]),
            "sha256": event.get("sha256"),
            "result_bytes": event.get("result_bytes"),
            **tail,
        }
        return (
            "done",
            {"row_count": job.result["row_count"], "sha256": job.result["sha256"], **tail},
        )
    if kind == "cancelled":
        job.result = dict(tail)
        if job.timed_out:
            return ("timeout", {"timeout_s": job.timeout_s, **tail})
        return ("cancelled", tail)
    if kind == "failed":
        job.result = dict(tail)
        job.error = str(event.get("error") or "failed")
        return ("failed", {"error": job.error, **tail})
    return None


def _owned(job_id: str, actor: str | None, space_id: str) -> _Job | None:
    with _LOCK:
        job = _JOBS.get(str(job_id))
    if job is None:
        return None
    if job.actor != str(actor or "") or job.space_id != str(space_id):
        return None
    return job


def _public(job: _Job) -> dict[str, Any]:
    with job.cond:
        status = job.status
        last = dict(job.last)
    out: dict[str, Any] = {
        "job_id": job.job_id,
        "status": status,
        "space_id": job.space_id,
        "sql_sha256": hashlib.sha256(job.sql.encode("utf-8")).hexdigest(),
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "timeout_s": job.timeout_s,
        "estimate": job.estimate,
        "progress": last.get("progress"),
        "spill_bytes": last.get("spill_bytes"),
        "rss_bytes": last.get("rss_bytes"),
        "error": job.error,
        "audit": {"gate_event_id": job.gate_event_id},
    }
    out.update(job.result)
    return out


def read(job_id: str, *, actor: str | None, space_id: str) -> dict[str, Any] | None:
    """The job, only for the actor and Space that submitted it."""
    job = _owned(job_id, actor, space_id)
    return None if job is None else _public(job)


def cancel(job_id: str, *, actor: str | None, space_id: str) -> dict[str, Any] | None:
    """Ask the job to stop. Queued: it never runs. Running: interrupt, then kill."""
    job = _owned(job_id, actor, space_id)
    if job is None:
        return None
    if job.status not in TERMINAL:
        job.cancel_requested = True
        _send_cancel(job)
    return _public(job)


def wait_events(
    job_id: str,
    *,
    actor: str | None,
    space_id: str,
    index: int,
    timeout: float,
) -> tuple[list[dict[str, Any]], bool] | None:
    """Events after ``index`` and whether the job has ended. None when not found."""
    job = _owned(job_id, actor, space_id)
    if job is None:
        return None
    with job.cond:
        if index >= len(job.events) and job.status not in TERMINAL:
            job.cond.wait(timeout=max(0.0, timeout))
        return [dict(e) for e in job.events[index:]], job.status in TERMINAL


def rows(
    job_id: str,
    *,
    actor: str | None,
    space_id: str,
    offset: int = 0,
    limit: int = 100,
) -> dict[str, Any] | None:
    """One page of the full result, masked. ``row_count`` is the whole result's."""
    job = _owned(job_id, actor, space_id)
    if job is None:
        return None
    if job.status != "done" or not job.result_path.is_file():
        return {"job_id": job.job_id, "status": job.status, "rows": [], "offset": offset}
    import pyarrow.parquet as pq

    offset = max(0, int(offset))
    limit = max(1, min(int(limit), PAGE_MAX))
    out: list[dict[str, Any]] = []
    seen = 0
    pf = pq.ParquetFile(str(job.result_path))
    for batch in pf.iter_batches(batch_size=max(limit, 1024)):
        n = batch.num_rows
        if seen + n <= offset:
            seen += n
            continue
        start = max(0, offset - seen)
        take = batch.slice(start, limit - len(out)).to_pylist()
        out.extend(take)
        seen += n
        if len(out) >= limit:
            break
    from dms_executor.query_job_worker import _cell

    cells = [{k: _cell(v) for k, v in r.items()} for r in out]
    return {
        "job_id": job.job_id,
        "status": job.status,
        "row_count": job.result.get("row_count"),
        "offset": offset,
        "rows": _masked_rows(cells),
    }


def wait(job_id: str, *, actor: str | None, space_id: str, timeout: float) -> dict[str, Any]:
    """Block until the job ends or ``timeout`` passes. Used by the bench and tests."""
    end = time.monotonic() + timeout
    index = 0
    while time.monotonic() < end:
        got = wait_events(
            job_id,
            actor=actor,
            space_id=space_id,
            index=index,
            timeout=min(1.0, end - time.monotonic()),
        )
        if got is None:
            raise KeyError(job_id)
        batch, done = got
        index += len(batch)
        if done:
            break
    doc = read(job_id, actor=actor, space_id=space_id)
    assert doc is not None
    return doc


def events(job_id: str, *, actor: str | None, space_id: str) -> list[dict[str, Any]]:
    job = _owned(job_id, actor, space_id)
    if job is None:
        return []
    with job.cond:
        return [dict(e) for e in job.events]


def clear_jobs() -> None:
    """Test helper. Cancels running jobs and forgets every job."""
    with _LOCK:
        jobs = list(_JOBS.values())
        _JOBS.clear()
    for job in jobs:
        if job.status not in TERMINAL:
            job.cancel_requested = True
            _send_cancel(job)
            if job.proc is not None:
                try:
                    job.proc.kill()
                except Exception:  # noqa: BLE001
                    pass


__all__ = [
    "FLAG",
    "JobRefused",
    "JobsBusy",
    "TERMINAL",
    "cancel",
    "clear_jobs",
    "default_timeout_s",
    "enabled",
    "events",
    "granted_tables",
    "jobs_dir",
    "max_active",
    "read",
    "rows",
    "submit",
    "wait",
    "wait_events",
]

"""ONTO-AUTODRAFT-01: draft a Space's ontology when data lands in it.

``DMS_AUTO_ONTO`` defaults off. Only the digit 1 turns it on. Off, and with
``DMS_SEMANTIC_DRAFT`` also off, :func:`after_landing` returns ``None``,
starts nothing and calls no model.

On, a landing (a Studio file upload or a SQL-source pull into a Space) queues
one draft job for that Space. The job reads the Space's granted tables and
runs :func:`dms_executor.onto_propose.draft_space_ontology`: one OpenVault
``ontology`` call drafts objects, links and measures, DMS measures every item
on the lake, and the survivors are stored as ``proposed``. ``DMS_SEMANTIC_DRAFT``
(digit 1 only) is a richer proposed layer on the same job queue, including
connect, and does not change the ``DMS_AUTO_ONTO`` default. This module never
approves anything. Nothing it stores is served until a steward confirms it.

A draft is a write that must outlive the process, so a job refuses with
``durable_store_required`` when the ontology data store is the in-memory one
(``DMS_ONTO_PG=1`` with a ``DATABASE_URL`` is the durable one).

Jobs run one at a time on a single worker thread: a landing does not wait for
the model, and two drafts never read the lake file at once. A landing for a
Space whose job is still queued is coalesced into it (the job reads the grants
when it starts, so it sees both landings). A landing while a job runs queues a
new one. Job status is process memory; the drafted items are in the store.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

FLAG = "DMS_AUTO_ONTO"
SEMANTIC_FLAG = "DMS_SEMANTIC_DRAFT"
TRIGGERS = ("upload", "sql_source", "connect")
_ACTIVE = ("queued", "running")
_KEEP = 200

_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}
_by_space: dict[str, str] = {}
_pool: ThreadPoolExecutor | None = None
_runner: Callable[[Callable[[], None]], None] | None = None
_durable_check: Callable[[], bool] | None = None


def enabled() -> bool:
    """True when ``DMS_AUTO_ONTO`` is digit 1 or ``DMS_SEMANTIC_DRAFT`` is exactly 1."""
    from dms_executor.onto_propose import confirm_required

    if confirm_required():  # dms#541: a send needs a named person's yes
        return False
    if os.environ.get(FLAG, "").strip() == "1":
        return True
    return os.environ.get(SEMANTIC_FLAG) == "1"


def set_runner(fn: Callable[[Callable[[], None]], None] | None) -> None:
    """Test seam: run a job through ``fn`` (``lambda work: work()`` runs inline)."""
    global _runner
    _runner = fn


def set_durable_check(fn: Callable[[], bool] | None) -> None:
    """Test seam: stand in for the durable-store check."""
    global _durable_check
    _durable_check = fn


def durable_store() -> bool:
    if _durable_check is not None:
        return bool(_durable_check())
    from dms_core.control_plane.onto_data import (
        PostgresOntologyDataStore,
        ontology_data_store,
    )

    return isinstance(ontology_data_store(), PostgresOntologyDataStore)


def clear_jobs() -> None:
    """Test seam."""
    with _lock:
        _jobs.clear()
        _by_space.clear()


def job(job_id: str) -> dict[str, Any] | None:
    with _lock:
        found = _jobs.get(job_id)
        return dict(found) if found else None


def latest_job(space_id: str) -> dict[str, Any] | None:
    with _lock:
        job_id = _by_space.get(space_id)
        found = _jobs.get(job_id) if job_id else None
        return dict(found) if found else None


def after_landing(
    *,
    space_id: str | None,
    warehouse: Path | str,
    tables: Callable[[], Sequence[str]],
    trigger: str,
    actor: str = "system:auto-onto",
    tenant_id: str = "",
) -> dict[str, Any] | None:
    """Queue a draft for ``space_id``. ``None`` when the flag is off or no Space.

    ``tables`` is called inside the job, so the grant read happens after the
    landing has committed. Returns the job as queued (or the job it was
    coalesced into).
    """
    if not enabled() or not space_id:
        return None
    if trigger not in TRIGGERS:
        raise ValueError(f"unknown trigger: {trigger}")
    now = _now()
    with _lock:
        current = _jobs.get(_by_space.get(space_id, ""))
        if current is not None and current["status"] == "queued":
            current["coalesced"] = int(current.get("coalesced", 0)) + 1
            return dict(current)
        record: dict[str, Any] = {
            "job_id": uuid4().hex,
            "space_id": space_id,
            "trigger": trigger,
            "status": "queued",
            "reason": "",
            "version_id": None,
            "proposed": 0,
            "dropped": 0,
            "served": False,
            "coalesced": 0,
            "queued_at": now,
            "finished_at": None,
        }
        _jobs[record["job_id"]] = record
        _by_space[space_id] = record["job_id"]
        _trim()
        snapshot = dict(record)

    def work() -> None:
        _run(
            record["job_id"],
            space_id=space_id,
            warehouse=warehouse,
            tables=tables,
            actor=actor,
            tenant_id=tenant_id,
            trigger=trigger,
        )

    _submit(work)
    return snapshot


def _run(
    job_id: str,
    *,
    space_id: str,
    warehouse: Path | str,
    tables: Callable[[], Sequence[str]],
    actor: str,
    tenant_id: str,
    trigger: str,
) -> None:
    _update(job_id, status="running")
    try:
        if not durable_store():
            _finish(job_id, "refused", reason="durable_store_required")
            return
        names = list(tables())
        if os.environ.get(SEMANTIC_FLAG) == "1":
            from dms_executor.semantic_draft import draft_semantic_layer

            out = draft_semantic_layer(
                warehouse,
                names,
                space_id=space_id,
                actor=actor,
                tenant_id=tenant_id,
                trigger=trigger,
            )
        else:
            from dms_executor.onto_propose import draft_space_ontology

            out = draft_space_ontology(
                warehouse,
                names,
                space_id=space_id,
                actor=actor,
                tenant_id=tenant_id,
                trigger=trigger,
            )
    except Exception as exc:  # noqa: BLE001 - a failed draft stores nothing
        _finish(job_id, "failed", reason=type(exc).__name__)
        return
    status = str(out.get("status") or "failed")
    extra: dict[str, Any] = {}
    if os.environ.get(SEMANTIC_FLAG) == "1":
        extra["drafted"] = out.get("drafted") or ""
        extra["notes"] = list(out.get("notes") or [])
        extra["columns"] = int(out.get("columns") or 0)
        extra["layer"] = "semantic"
    _finish(
        job_id,
        status if status in ("proposed", "refused") else "failed",
        reason=str(out.get("reason") or ""),
        version_id=out.get("version_id"),
        proposed=len(out.get("items") or []),
        dropped=len(out.get("dropped") or []),
        **extra,
    )


def _submit(work: Callable[[], None]) -> None:
    global _pool
    if _runner is not None:
        _runner(work)
        return
    with _lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dms-auto-onto")
        pool = _pool
    pool.submit(work)


def _update(job_id: str, **fields: Any) -> None:
    with _lock:
        if job_id in _jobs:
            _jobs[job_id].update(fields)


def _finish(job_id: str, status: str, **fields: Any) -> None:
    _update(job_id, status=status, finished_at=_now(), served=False, **fields)


def _trim() -> None:
    while len(_jobs) > _KEEP:
        oldest = next(iter(_jobs))
        if _jobs[oldest]["status"] in _ACTIVE:
            break
        _jobs.pop(oldest)
        for space, jid in list(_by_space.items()):
            if jid == oldest:
                _by_space.pop(space)


def _now() -> str:
    return datetime.now(UTC).isoformat()

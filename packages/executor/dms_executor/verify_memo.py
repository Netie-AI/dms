"""ONTO-VERIFY-MEMO-01: measure a Space ontology once per lake state, not once per ask.

``Ontology.verify`` runs a ``COUNT(DISTINCT key)`` per object and an orphan
anti-join per link. The ask path (``load_verified_ontology``,
``declared_ontology_violations``) ran it on every question for a customer
Space, so each ask scanned every table its ontology names. Only the demo
ontology was cached (``_demo_join_ontology``, per file mtime and size). At
next-company scale (hundreds of tables, millions of rows, 20 asks at once)
the scans eat the ask deadline and the serving leases, and the ask refuses
``unverified_join:check_unavailable`` on a join that is sound.

``DMS_ONTO_VERIFY_MEMO`` defaults off. Only the digit 1 turns it on. Off,
:func:`memo_verify` opens the connection and calls ``verify`` exactly as the
callers did before.

On, the verdict is kept and replayed while nothing it rests on has changed.
The key is:

- the declared claims: every object (relation, key, business key, label),
  every link (both sides, ``one_to_one`` and the cardinality it arrived
  with) and the ``truncated`` map. Measures are not read by ``verify``;
- the orphan-disclosure flag and the steward ratio bound for this ask;
- the lake state: the resolved file, its size, mtime and file id, the same
  for its ``.wal``, and the write generation ``lake_registry`` bumps when an
  ingest write lease is taken and given back. A committed write through any
  connection, in this process or another, changes the WAL or the file, so a
  link broken after the last measurement is measured again and refused, with
  the same text as before. A read-write open that writes nothing changes
  neither and keeps the verdict.

``DMS_ONTO_VERIFY_MEMO_TTL_S`` (default 300, at most 3600) is a ceiling on
the age of a kept verdict, not the invalidation: the lake state is.

A run is kept only when it is a measurement. A violation that says the check
could not read (``relation_readable``, ``link_readable``, or a business-key
read that raised) is a failure to measure, so it is returned and not kept;
the next ask measures again. The same holds when the lake state moved during
the run, or the ask deadline passed or the ask was stopped while it ran.

Concurrent cold asks for one key run one ``verify``. The others wait for it
(bounded by the time left on their own ask, at most ``_WAIT_CEILING_S``) and
replay its verdict, or measure themselves when it fails or takes too long.

Relations are read through ``connect_serving``: read-only, external access
off. A relation that reads a file outside the lake cannot be read there, so
it fails as ``relation_readable`` and is never kept. A relation with a
catalog part (``other.schema.t``) or a table function is not memoized at all.

ponytail: the memo is per process, at most ``MAX_ENTRIES`` keys, least
recently used out first. Upgrade: a shared store keyed the same way if
several API processes serve one lake.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

FLAG = "DMS_ONTO_VERIFY_MEMO"
TTL_ENV = "DMS_ONTO_VERIFY_MEMO_TTL_S"
DEFAULT_TTL_S = 300.0
TTL_CEILING_S = 3600.0
MAX_ENTRIES = 64
#: Longest a waiter holds for another ask's run of the same key.
_WAIT_CEILING_S = 30.0
#: Checks that mean "could not read", not "measured and failed".
_UNREAD_CHECKS = frozenset({"relation_readable", "link_readable"})
#: ``_verify_business_key`` names an exception as ``business key (c): Type: text``.
_BK_RAISED = re.compile(r"^business key \([^)]*\): [A-Za-z_][A-Za-z0-9_.]*: ")

Connect = Callable[[], Any]


def enabled() -> bool:
    return os.environ.get(FLAG, "").strip() == "1"


def ttl_s() -> float:
    raw = os.environ.get(TTL_ENV, "").strip()
    if not raw:
        return DEFAULT_TTL_S
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_TTL_S
    if not math.isfinite(value) or value <= 0:
        return DEFAULT_TTL_S
    return min(value, TTL_CEILING_S)


# --------------------------------------------------------------------------
# the key
# --------------------------------------------------------------------------


@lru_cache(maxsize=4096)
def _plain_relation(relation: str) -> bool:
    """A relation the memo may key on: lake tables only, no catalog, no table function."""
    import sqlglot
    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT

    text = str(relation or "").strip()
    if not text:
        return False
    try:
        # ``verify`` reads a relation as ``FROM <relation>``; parse it in that place.
        tree = sqlglot.parse_one(f"SELECT * FROM {text}", read=SERVING_DIALECT)
    except Exception:  # noqa: BLE001 - unreadable text is measured every time
        return False
    if tree is None:
        return False
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            return False
        if table.args.get("catalog"):
            return False
        if any(ch in table.name for ch in "/\\") or "." in table.name:
            return False
    for node in tree.walk():
        if type(node).__name__ in {"ReadCSV", "ReadParquet"}:
            return False
    return True


def claims_fingerprint(onto: Any) -> str | None:
    """Digest of every claim ``verify`` reads. None when one cannot be memoized.

    A fresh ontology only: one that already carries orphan decisions from an
    earlier ``verify`` would keep them on a real run, so it is measured.
    """
    if onto.__dict__.get("_orphan_links") or onto.__dict__.get("_orphan_holds"):
        return None
    objects = []
    for name in sorted(onto.objects):
        obj = onto.objects[name]
        if not _plain_relation(obj.relation):
            return None
        objects.append(
            [name, obj.relation, list(obj.key), list(obj.business_key), obj.label]
        )
    links = []
    for name in sorted(onto.links):
        link = onto.links[name]
        links.append(
            [
                name,
                link.from_object,
                list(link.from_columns),
                link.to_object,
                list(link.to_columns),
                link.cardinality,
                int(link.max_fanout),
                bool(link.one_to_one),
            ]
        )
    truncated = sorted(k for k, v in (onto.truncated or {}).items() if v)
    body = json.dumps(
        {"objects": objects, "links": links, "truncated": truncated},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _orphan_config() -> tuple[bool, float]:
    from dms_core.orphan_threshold import fk_orphan_disclose_enabled, orphan_threshold_ratio

    on = fk_orphan_disclose_enabled()
    return on, (orphan_threshold_ratio() if on else 0.0)


def _stat(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (int(st.st_size), int(st.st_mtime_ns), int(getattr(st, "st_ino", 0) or 0))


def lake_state(warehouse: Path | str) -> tuple[Any, ...] | None:
    """What a committed write to ``warehouse`` changes. None when the file is gone."""
    from dms_executor.lake_registry import lake_write_generation

    path = Path(warehouse).expanduser().resolve()
    main = _stat(path)
    if main is None:
        return None
    wal = _stat(path.with_name(path.name + ".wal"))
    return (str(path), main, wal, lake_write_generation(path))


# --------------------------------------------------------------------------
# what a run leaves on the ontology
# --------------------------------------------------------------------------


@dataclass
class _Verdict:
    violations: list[Any]
    verified: bool
    links: dict[str, Any]
    column_cache: dict[str, set[str]]
    orphan_links: dict[str, Any] | None
    orphan_holds: dict[str, Any] | None
    at: float = field(default_factory=time.monotonic)


def _capture(onto: Any, violations: list[Any]) -> _Verdict:
    return _Verdict(
        violations=copy.deepcopy(list(violations)),
        verified=bool(onto.verified),
        links=dict(onto.links),
        column_cache=copy.deepcopy(onto.__dict__.get("_column_cache") or {}),
        orphan_links=copy.deepcopy(onto.__dict__.get("_orphan_links")),
        orphan_holds=copy.deepcopy(onto.__dict__.get("_orphan_holds")),
    )


def _replay(onto: Any, verdict: _Verdict) -> list[Any]:
    """Leave ``onto`` exactly as the measured run left its twin. Returns the violations."""
    onto.links.clear()
    onto.links.update(verdict.links)
    onto.verified = verdict.verified
    onto.__dict__["_column_cache"] = copy.deepcopy(verdict.column_cache)
    slots = (("_orphan_links", verdict.orphan_links), ("_orphan_holds", verdict.orphan_holds))
    for slot, value in slots:
        if value is None:
            onto.__dict__.pop(slot, None)
        else:
            onto.__dict__[slot] = copy.deepcopy(value)
    violations = copy.deepcopy(verdict.violations)
    onto.__dict__["_violations"] = list(violations)
    return violations


def _is_measurement(violations: list[Any]) -> bool:
    for v in violations:
        check = str(getattr(v, "check", "") or "")
        if check in _UNREAD_CHECKS:
            return False
        if check == "business_key_unique" and _BK_RAISED.match(str(getattr(v, "detail", ""))):
            return False
    return True


def _ask_cut_short() -> bool:
    from dms_executor.lake_registry import ask_disconnected, serving_deadline_missed

    try:
        return bool(serving_deadline_missed() or ask_disconnected())
    except Exception:  # noqa: BLE001 - unknown means do not keep
        return True


# --------------------------------------------------------------------------
# the memo
# --------------------------------------------------------------------------


_LOCK = threading.Lock()
_MEMO: OrderedDict[tuple[Any, ...], _Verdict] = OrderedDict()
_INFLIGHT: dict[tuple[Any, ...], threading.Event] = {}
_STATS = {"hit": 0, "miss": 0, "kept": 0, "not_kept": 0, "waited": 0, "bypass": 0}


def stats() -> dict[str, int]:
    with _LOCK:
        return dict(_STATS, entries=len(_MEMO))


def reset() -> None:
    with _LOCK:
        _MEMO.clear()
        _INFLIGHT.clear()
        for k in _STATS:
            _STATS[k] = 0


def _bump(name: str) -> None:
    with _LOCK:
        _STATS[name] += 1


def _measure(onto: Any, connect: Connect) -> list[Any]:
    con = connect()
    try:
        return list(onto.verify(con))
    finally:
        con.close()


def _lookup(key: tuple[Any, ...]) -> _Verdict | None:
    with _LOCK:
        verdict = _MEMO.get(key)
        if verdict is None:
            return None
        if time.monotonic() - verdict.at > ttl_s():
            _MEMO.pop(key, None)
            return None
        _MEMO.move_to_end(key)
        return verdict


def _wait_budget_s() -> float:
    from dms_executor.lake_registry import serving_time_left_s

    left = serving_time_left_s()
    if left is None:
        return _WAIT_CEILING_S
    return max(0.0, min(float(left), _WAIT_CEILING_S))


def memo_verify(onto: Any, warehouse: Path | str, connect: Connect) -> list[Any]:
    """``onto.verify(connect())``, replayed while the claims and the lake are unchanged.

    ``connect`` must return a serving connection (``connect_serving``). The
    connection is opened only when a measurement runs.
    """
    if not enabled():
        return _measure(onto, connect)
    fingerprint = claims_fingerprint(onto)
    state = lake_state(warehouse)
    if fingerprint is None or state is None:
        _bump("bypass")
        return _measure(onto, connect)
    key = (fingerprint, _orphan_config(), state)
    while True:
        verdict = _lookup(key)
        if verdict is not None:
            _bump("hit")
            return _replay(onto, verdict)
        with _LOCK:
            running = _INFLIGHT.get(key)
            if running is None:
                event = threading.Event()
                _INFLIGHT[key] = event
        if running is None:
            break
        _bump("waited")
        if not running.wait(_wait_budget_s()) or _lookup(key) is None:
            # The other run failed, was not kept, or is too slow for this ask.
            _bump("miss")
            return _measure(onto, connect)
    _bump("miss")
    try:
        violations = _measure(onto, connect)
        keep = (
            _is_measurement(violations)
            and not _ask_cut_short()
            and lake_state(warehouse) == state
        )
        if keep:
            with _LOCK:
                _MEMO[key] = _capture(onto, violations)
                _MEMO.move_to_end(key)
                while len(_MEMO) > MAX_ENTRIES:
                    _MEMO.popitem(last=False)
                _STATS["kept"] += 1
        else:
            _bump("not_kept")
        return violations
    finally:
        with _LOCK:
            _INFLIGHT.pop(key, None)
        event.set()

"""Append-only action-connector audit store (JSONL or SQLite).

Never stores secret values. Records a secret_ref check (present/absent) only.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from dms_core.action_connectors.flag import AUDIT_ENV

_SECRET_PARTS = (
    "token",
    "secret",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "bearer",
    "credential",
    "private_key",
)


class AuditStore(Protocol):
    def append(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """Write one record. Returns the stored (scrubbed) row."""

    def list(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """Newest last. Append-only order."""


class MemoryAuditStore:
    def __init__(self) -> None:
        self._rows: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def append(self, record: Mapping[str, Any]) -> dict[str, Any]:
        row = scrub_record(record)
        with self._lock:
            self._rows.append(row)
            return dict(row)

    def list(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(row) for row in self._rows[-max(1, limit) :]]


class JsonlAuditStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("", encoding="utf-8")

    def append(self, record: Mapping[str, Any]) -> dict[str, Any]:
        row = scrub_record(record)
        line = json.dumps(row, sort_keys=True, default=str) + "\n"
        with self._lock:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
        return dict(row)

    def list(self, *, limit: int = 100) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        with self._lock:
            try:
                text = self.path.read_text(encoding="utf-8")
            except OSError:
                return []
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                rows.append(item)
        return rows[-max(1, limit) :]


class SqliteAuditStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS action_connector_audit ("
                "seq INTEGER PRIMARY KEY AUTOINCREMENT,"
                "body TEXT NOT NULL)"
            )

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.path), check_same_thread=False)
        con.execute("PRAGMA journal_mode=WAL")
        return con

    def append(self, record: Mapping[str, Any]) -> dict[str, Any]:
        row = scrub_record(record)
        blob = json.dumps(row, sort_keys=True, default=str)
        with self._lock:
            with self._connect() as con:
                con.execute("INSERT INTO action_connector_audit(body) VALUES (?)", (blob,))
                con.commit()
        return dict(row)

    def list(self, *, limit: int = 100) -> list[dict[str, Any]]:
        cap = max(1, int(limit))
        with self._lock:
            with self._connect() as con:
                cur = con.execute(
                    "SELECT body FROM action_connector_audit ORDER BY seq ASC"
                )
                blobs = [item[0] for item in cur.fetchall()]
        rows: list[dict[str, Any]] = []
        for blob in blobs[-cap:]:
            try:
                item = json.loads(blob)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                rows.append(item)
        return rows


def default_audit_path() -> Path:
    """Durable JSONL path. ``DMS_DATA_DIR`` or ``<cwd>/.dms``."""
    root = os.environ.get("DMS_DATA_DIR", "").strip()
    base = Path(root).expanduser() if root else Path.cwd() / ".dms"
    return base / "action_connectors_audit.jsonl"


def open_audit_store(path: str | None = None) -> AuditStore:
    raw = os.environ.get(AUDIT_ENV, "") if path is None else path
    text = (raw or "").strip()
    target = Path(text).expanduser() if text else default_audit_path()
    suffix = target.suffix.lower()
    if suffix in {".sqlite", ".db", ".sqlite3"}:
        return SqliteAuditStore(target)
    return JsonlAuditStore(target)


def utc_now() -> datetime:
    return datetime.now(UTC)


def mint_audit_id(digest: str) -> str:
    return "AUD-" + digest[:16].upper()


def payload_decision_digest(payload: Mapping[str, Any], decision: str) -> str:
    body = json.dumps(
        {"payload": payload, "decision": decision},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def is_secret_key(name: object) -> bool:
    low = str(name).lower()
    if any(part in low for part in _SECRET_PARTS):
        return True
    return low == "key" or low.endswith(("_key", "-key"))


def scrub(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            out[str(key)] = "redacted" if is_secret_key(key) else scrub(item)
        return out
    if isinstance(value, list):
        return [scrub(item) for item in value]
    return value


def scrub_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Scrub payload values only. Metadata keys such as secret_ref_checked stay."""
    row = dict(record)
    if "payload" in row:
        row["payload"] = scrub(row["payload"])
    return row


def secret_ref_check(governance: Mapping[str, Any]) -> dict[str, bool]:
    """Record that a secret pointer was checked. Never read or log the secret."""
    ref = governance.get("openvault_secret_ref")
    present = isinstance(ref, str) and bool(ref.strip())
    return {"secret_ref_checked": True, "secret_ref_present": present}


def today_approved_total(
    rows: Sequence[Mapping[str, Any]], *, now: datetime, connector_id: str
) -> float:
    day = (now if now.tzinfo else now.replace(tzinfo=UTC)).date()
    total = 0.0
    for row in rows:
        if str(row.get("connector_id") or "") != connector_id:
            continue
        if str(row.get("event") or "") not in {"confirmed", "dispatched"}:
            continue
        if str(row.get("decision") or "") == "blocked_by_policy":
            continue
        stamp = row.get("timestamp")
        parsed = None
        if isinstance(stamp, str):
            try:
                parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            except ValueError:
                parsed = None
        if parsed is None:
            continue
        if (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).date() != day:
            continue
        amount = row.get("amount")
        if isinstance(amount, (int, float)) and not isinstance(amount, bool):
            total += float(amount)
    return total

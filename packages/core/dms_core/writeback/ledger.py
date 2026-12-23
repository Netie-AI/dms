"""Append-only SHA-256 hash-chained JSONL ledger. File-backed, caller directory."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dms_core.writeback.models import (
    GENESIS_HASH,
    LedgerEntry,
    canonical_dumps,
    sha256_hex,
)


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    entries: int
    broken_at: int | None

    def to_dict(self) -> dict[str, Any]:
        return {"broken_at": self.broken_at, "entries": self.entries, "ok": self.ok}


class FileLedger:
    """One JSONL file. No secrets in entries; payload is hashed, not stored."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("", encoding="utf-8")

    def append(
        self,
        *,
        ts: str,
        actor: str,
        action_id: str,
        event: str,
        payload: dict[str, Any],
    ) -> LedgerEntry:
        payload_sha = sha256_hex(canonical_dumps(_redact(payload)))
        with self._lock:
            prev = self._tip_hash()
            seq = self._next_seq()
            entry = LedgerEntry(
                seq=seq,
                ts=ts,
                actor=actor,
                action_id=action_id,
                event=event,
                payload_sha256=payload_sha,
                prev_hash=prev,
            )
            entry.entry_hash = _entry_hash(entry)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry.to_dict(), sort_keys=True) + "\n")
            return entry

    def verify(self) -> VerifyResult:
        prev = GENESIS_HASH
        count = 0
        for line in _lines(self.path):
            count += 1
            try:
                raw = json.loads(line)
            except json.JSONDecodeError:
                return VerifyResult(ok=False, entries=count, broken_at=count)
            if not isinstance(raw, dict):
                return VerifyResult(ok=False, entries=count, broken_at=count)
            entry = LedgerEntry.from_dict(raw)
            if entry.seq != count:
                return VerifyResult(ok=False, entries=count, broken_at=count)
            if entry.prev_hash != prev:
                return VerifyResult(ok=False, entries=count, broken_at=count)
            if _entry_hash(entry) != entry.entry_hash:
                return VerifyResult(ok=False, entries=count, broken_at=count)
            prev = entry.entry_hash
        return VerifyResult(ok=True, entries=count, broken_at=None)

    def _tip_hash(self) -> str:
        last = None
        for line in _lines(self.path):
            last = line
        if last is None:
            return GENESIS_HASH
        raw = json.loads(last)
        return str(raw.get("entry_hash") or GENESIS_HASH)

    def _next_seq(self) -> int:
        return sum(1 for _ in _lines(self.path)) + 1


def _entry_hash(entry: LedgerEntry) -> str:
    return sha256_hex(entry.prev_hash + canonical_dumps(entry.body_for_hash()))


def _lines(path: Path) -> list[str]:
    if not path.is_file():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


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
    "connection",
)


def _redact(payload: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in payload.items():
        low = str(key).lower()
        if any(part in low for part in _SECRET_PARTS):
            continue
        out[key] = value
    return out

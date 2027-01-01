"""Reusable provider-failure stop guard for DMS evaluations."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def is_provider_failed(envelope: dict[str, Any] | None) -> bool:
    """True when a DMS envelope is missing or ended due to a provider/transport failure."""
    if not isinstance(envelope, dict):
        return True
    if not envelope.get("abstained"):
        return False
    text = str(envelope.get("text") or "")
    evidence = " ".join(
        str(x)
        for x in [
            envelope.get("abstain_reason"),
            envelope.get("status"),
            envelope.get("route"),
            envelope.get("badge"),
            *(envelope.get("assumptions") or []),
        ]
    )
    return (
        "The model provider did not return a reply" in text
        or "I could not reach the AI service" in text
        or "The model provider is usage-limited" in text
        or "provider_failed" in evidence
    )


@dataclass
class ProviderFailureGuard:
    """Enforce a maximum provider_failed rate and stop the runner automatically."""

    max_rate: float = 0.05
    min_samples: int = 10
    planned_total: int | None = None
    stop_file: Path | None = None
    completed: int = 0
    provider_failed: int = 0
    stopped: bool = False
    reason: str = ""
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def record(self, *, failed: bool, item_id: str = "") -> bool:
        """Record one completed question. Returns True when the runner must stop."""
        _ = item_id
        with self._lock:
            if self.stopped:
                return True
            self.completed += 1
            if failed:
                self.provider_failed += 1
            if self.planned_total and self.planned_total > 0:
                denom = max(self.planned_total, self.completed)
                projected_rate = self.provider_failed / denom
                if projected_rate > self.max_rate:
                    self._trip(
                        f"provider_failed {self.provider_failed}/{denom} planned "
                        f"({projected_rate * 100:.2f}%) exceeded {self.max_rate * 100:.1f}%"
                    )
                    return True
            elif self.completed >= self.min_samples:
                running_rate = self.provider_failed / self.completed
                if running_rate > self.max_rate:
                    self._trip(
                        f"provider_failed {self.provider_failed}/{self.completed} "
                        f"({running_rate * 100:.2f}%) exceeded {self.max_rate * 100:.1f}%"
                    )
                    return True
            return False

    def _trip(self, reason: str) -> None:
        self.stopped = True
        self.reason = reason
        if self.stop_file is not None:
            self.stop_file.parent.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with self.stop_file.open("a", encoding="utf-8") as handle:
                handle.write(f"{reason} {stamp}\n")

    def summary(self) -> dict[str, Any]:
        with self._lock:
            return {
                "completed": self.completed,
                "provider_failed": self.provider_failed,
                "rate": round(self.provider_failed / self.completed, 4) if self.completed else 0.0,
                "max_rate": self.max_rate,
                "stopped": self.stopped,
                "reason": self.reason,
            }

    def write_summary(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.summary(), indent=2), encoding="utf-8")


class StaleHeadError(RuntimeError):
    """Raised when a report or eval targets a SHA that is not the live PR head."""


def verify_pr_head_fresh(reported_sha: str, live_head_sha: str) -> str:
    """Refuse to report a SHA that does not match the current live PR head."""
    rep = (reported_sha or '').strip().lower()
    live = (live_head_sha or '').strip().lower()
    if not rep or not live:
        raise StaleHeadError("missing reported_sha or live_head_sha")
    n = min(len(rep), len(live))
    if n < 7 or rep[:n] != live[:n]:
        raise StaleHeadError(f"stale SHA: reported {rep} != live PR head {live}")
    return live

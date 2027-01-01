"""Reusable provider-failure stop guard for DMS evaluations."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def is_provider_failed(envelope: dict[str, Any] | None) -> bool:
    """True when a DMS envelope ended due to a provider or transport failure."""
    if not isinstance(envelope, dict) or not envelope.get("abstained"):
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
    events: list[dict[str, Any]] = field(default_factory=list)

    def record(self, *, failed: bool, item_id: str = "") -> bool:
        """Record one completed question. Returns True when the runner must stop."""
        self.completed += 1
        if failed:
            self.provider_failed += 1
        self.events.append(
            {
                "t": time.time(),
                "item_id": item_id,
                "failed": failed,
                "completed": self.completed,
                "provider_failed": self.provider_failed,
            }
        )
        running_rate = self.provider_failed / self.completed
        if self.completed >= self.min_samples and running_rate > self.max_rate:
            self._trip(
                f"provider_failed {self.provider_failed}/{self.completed} "
                f"({running_rate * 100:.2f}%) exceeded {self.max_rate * 100:.1f}%"
            )
            return True
        if self.planned_total and self.planned_total > 0:
            projected_rate = self.provider_failed / self.planned_total
            if projected_rate > self.max_rate:
                self._trip(
                    f"provider_failed {self.provider_failed}/{self.planned_total} planned "
                    f"({projected_rate * 100:.2f}%) exceeded {self.max_rate * 100:.1f}%"
                )
                return True
        return False

    def _trip(self, reason: str) -> None:
        self.stopped = True
        self.reason = reason
        if self.stop_file is not None:
            self.stop_file.parent.mkdir(parents=True, exist_ok=True)
            with self.stop_file.open("a", encoding="utf-8") as handle:
                handle.write(f"{reason} {time.strftime('%F %T')}\n")

    def summary(self) -> dict[str, Any]:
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

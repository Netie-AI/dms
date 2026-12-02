"""Per-run OpenVault cost. Serving and judge are sums of ``est_cost_usd``.

A missing stamp stays unknown. Display rounds toward zero. A bucket with no
call is 0, because that spend was observed to be absent.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_DOWN, Decimal
from typing import Any

_PLACES = Decimal("0.000001")


def est_cost_usd(payload: Any) -> float | None:
    """OpenVault's ``est_cost_usd`` on the reply or under ``usage``. Nothing else."""
    if not isinstance(payload, dict):
        return None
    found = _num(payload.get("est_cost_usd"))
    if found is not None:
        return found
    usage = payload.get("usage")
    if isinstance(usage, dict):
        return _num(usage.get("est_cost_usd"))
    return None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def split_cost(payload: Any, *, default: str = "serving") -> list[tuple[str, float | None]]:
    """One reply's priced parts.

    ``cost_v1.steps`` is the DMS ask: a step whose role or name contains
    ``judge`` is the judge, and each step is priced by its own ``est_cost_usd``
    (or the ``est_usd`` copied from that stamp). Any other reply is one part.
    """
    if isinstance(payload, dict):
        block = payload.get("cost_v1")
        steps = block.get("steps") if isinstance(block, dict) else None
        if isinstance(steps, list) and steps:
            parts: list[tuple[str, float | None]] = []
            for step in steps:
                if not isinstance(step, dict):
                    parts.append((default, None))
                    continue
                label = f"{step.get('role') or ''} {step.get('step') or ''}".casefold()
                bucket = "judge" if "judge" in label else "serving"
                usd = _num(step.get("est_cost_usd"))
                if usd is None:
                    usd = _num(step.get("est_usd"))
                parts.append((bucket, usd))
            return parts
    return [(default, est_cost_usd(payload))]


def _show(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    number = value.quantize(_PLACES, rounding=ROUND_DOWN)
    if number < 0:
        number = Decimal(0)
    return format(number, "f")


def cost_run(parts: Sequence[tuple[str, float | None]]) -> dict[str, str]:
    """Serving, judge, and their sum. Unknown in a bucket makes that bucket ``n/a``."""
    buckets: dict[str, list[float | None]] = {"serving": [], "judge": []}
    for name, usd in parts:
        key = "judge" if name == "judge" else "serving"
        buckets[key].append(usd)
    shown: dict[str, Decimal | None] = {}
    for key, values in buckets.items():
        if not values:
            shown[key] = Decimal(0)
        elif any(item is None for item in values):
            shown[key] = None
        else:
            total = Decimal(0)
            for item in values:
                if item is not None:
                    total += Decimal(str(item)).quantize(_PLACES, rounding=ROUND_DOWN)
            shown[key] = total
    if shown["serving"] is None or shown["judge"] is None:
        total: Decimal | None = None
    else:
        total = shown["serving"] + shown["judge"]
    return {
        "serving": _show(shown["serving"]),
        "judge": _show(shown["judge"]),
        "total": _show(total),
    }

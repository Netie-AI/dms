"""Dry-run and rollback drill records. Sandbox only.

If ``dms_core.writeback`` is present it is imported lazily against a sandbox
target. Otherwise drill result JSON files are accepted. A drill passes only
when rollback restored the snapshot hash.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from dms_core.fde_kit.stages import FdeKitInputError, read_json, resolve_path, stamp


def _optional(name: str) -> Any:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def _from_writeback(target: str, record: dict[str, Any]) -> dict[str, Any] | None:
    mod = _optional("dms_core.writeback")
    if mod is None:
        return None
    for attr in ("sandbox_drill", "run_sandbox_drill", "drill"):
        fn = getattr(mod, attr, None)
        if not callable(fn):
            continue
        try:
            data = fn(target, record)
        except Exception:
            return None
        if isinstance(data, dict):
            return data
    return None


def _load_results(engagement: dict[str, Any], base: Path) -> dict[str, Any] | None:
    drill = engagement.get("drill")
    if not isinstance(drill, dict):
        return None
    raw = str(drill.get("results") or "").strip()
    if not raw:
        return None
    path = resolve_path(base, raw)
    if not path.is_file():
        raise FdeKitInputError("fde_kit_prior_missing")
    data = read_json(path)
    if not isinstance(data, dict):
        raise FdeKitInputError("fde_kit_input_invalid")
    return data


def _restored(row: dict[str, Any]) -> bool:
    before = str(row.get("snapshot_hash_before") or "")
    rollback = str(row.get("rollback_hash") or "")
    flagged = row.get("rollback_restored")
    if before and rollback:
        return before == rollback
    return flagged is True


def run_drill(engagement: dict[str, Any], *, base: Path) -> dict[str, Any]:
    cfg = engagement.get("drill") if isinstance(engagement.get("drill"), dict) else {}
    required = True if not cfg else cfg.get("required", True) is not False
    target = str((cfg or {}).get("sandbox_target") or "sandbox")
    file_data = _load_results(engagement, base)
    rows_in: list[dict[str, Any]] = []
    if file_data is not None:
        raw = file_data.get("drills") or file_data.get("results") or []
        if isinstance(raw, list):
            rows_in = [item for item in raw if isinstance(item, dict)]
    if not rows_in:
        connected = _from_writeback(target, {"target": target})
        if isinstance(connected, dict):
            raw = connected.get("drills") or connected.get("results") or [connected]
            if isinstance(raw, list):
                rows_in = [item for item in raw if isinstance(item, dict)]

    drills: list[dict[str, Any]] = []
    blockers: list[str] = []
    for row in rows_in:
        ident = str(row.get("id") or row.get("action") or "drill")
        ok = _restored(row)
        drills.append(
            {
                "id": ident,
                "action": row.get("action"),
                "target": row.get("target") or target,
                "snapshot_hash_before": row.get("snapshot_hash_before"),
                "snapshot_hash_after": row.get("snapshot_hash_after"),
                "rollback_hash": row.get("rollback_hash"),
                "passed": ok,
            }
        )
        if not ok:
            blockers.append(f"drill:rollback_failed:{ident}")

    if not drills:
        status = "FAIL" if required else "SKIPPED"
        if required:
            blockers.append("drill:missing")
    elif blockers:
        status = "BLOCKED"
    else:
        status = "PASS"

    return stamp(
        {
            "stage": "drill",
            "status": status,
            "required": required,
            "sandbox_target": target,
            "writeback_module": _optional("dms_core.writeback") is not None,
            "drills": drills,
            "blockers": blockers,
        }
    )

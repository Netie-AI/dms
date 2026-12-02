"""Refuse a held-out import that arrived through the DMS runtime."""

from __future__ import annotations

from pathlib import Path

_PACKAGES = frozenset(
    {
        "ao_vendor",
        "cortex_client",
        "create_docs",
        "dms_airflow",
        "dms_api",
        "dms_core",
        "dms_executor",
        "dms_ledger",
        "dms_sdk",
    }
)
_PACKAGE_DIRS = frozenset(
    {
        "ao_vendor",
        "core",
        "cortex_client",
        "create_docs",
        "dms_airflow",
        "dms_sdk",
        "executor",
        "ledger",
    }
)


def _runtime(filename: str) -> bool:
    parts = Path(filename).parts
    if any(part in _PACKAGES for part in parts):
        return True
    for left, right in zip(parts, parts[1:]):
        if left == "apps" and right == "api":
            return True
        if left == "packages" and right in _PACKAGE_DIRS:
            return True
    return False


def refuse_runtime_import() -> None:
    """Raise when a runtime frame is on the stack. Eval scripts may import."""
    import inspect

    for frame in inspect.stack():
        if _runtime(frame.filename):
            raise ImportError("held-out gold is not importable from the DMS runtime")

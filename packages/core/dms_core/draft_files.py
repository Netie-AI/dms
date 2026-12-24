"""Create documents and decks, kept as files in the Create store (SPACE-ACCESS-02).

``DMS_CREATE_STORE`` already holds Create sessions, apps and saved context. A
document or deck run was only in process memory, so its Space and maker were lost
with it on a restart. With the store named, the run is written there too. Without
it, a run lives in memory as before.
"""

from __future__ import annotations

import base64
import json
import os
import re
from pathlib import Path
from typing import Any

STORE_ENV = "DMS_CREATE_STORE"
_ID = re.compile(r"^[a-f0-9]{32}$")


def _path(kind: str, run_id: str) -> Path | None:
    root = os.environ.get(STORE_ENV, "").strip()
    if not root or _ID.fullmatch(run_id) is None:
        return None
    return Path(root) / kind / f"{run_id}.json"


def _pack(value: Any) -> Any:
    if isinstance(value, (set, frozenset)):
        return {"__set__": sorted(value, key=str)}
    if isinstance(value, (bytes, bytearray)):
        return {"__bytes__": base64.b64encode(bytes(value)).decode("ascii")}
    return str(value)


def _unpack(value: dict[str, Any]) -> Any:
    if set(value) == {"__set__"}:
        return set(value["__set__"])
    if set(value) == {"__bytes__"}:
        return base64.b64decode(value["__bytes__"])
    return value


def save(kind: str, run_id: str, run: dict[str, Any]) -> None:
    path = _path(kind, run_id)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(json.dumps(run, default=_pack), encoding="utf-8")
    part.replace(path)


def load(kind: str, run_id: str) -> dict[str, Any] | None:
    path = _path(kind, run_id)
    if path is None or not path.is_file():
        return None
    try:
        found = json.loads(path.read_text(encoding="utf-8"), object_hook=_unpack)
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None

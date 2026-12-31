"""Discover and validate generic action-connector JSON manifests.

``DMS_ACTION_CONNECTORS_DIR`` is a single directory or a comma-separated list.
Every ``*.json`` file is attempted; invalid files are skipped, not fatal.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from dms_core.action_connectors.flag import DIR_ENV
from dms_core.action_connectors.schema import (
    ConnectorManifest,
    ManifestError,
    parse_manifest,
)

_LOG = logging.getLogger(__name__)


def connector_dirs(raw: str | None = None) -> list[Path]:
    text = os.environ.get(DIR_ENV, "") if raw is None else raw
    found: list[Path] = []
    seen: set[Path] = set()
    for part in text.split(","):
        stripped = part.strip()
        if not stripped:
            continue
        path = Path(stripped).expanduser()
        resolved = path.resolve() if path.exists() else path
        if resolved in seen:
            continue
        seen.add(resolved)
        found.append(path)
    return found


def load_manifests(raw_dirs: str | None = None) -> list[ConnectorManifest]:
    """Load every valid manifest. Duplicate ``connector_id`` keeps the first."""
    loaded: list[ConnectorManifest] = []
    seen_ids: set[str] = set()
    for directory in connector_dirs(raw_dirs):
        if not directory.is_dir():
            _LOG.warning("action_connectors dir missing: %s", directory)
            continue
        for path in sorted(directory.rglob("*.json")):
            if path.name.startswith("_") or not path.is_file():
                continue
            manifest = load_file(path)
            if manifest is None:
                continue
            if manifest.connector_id in seen_ids:
                _LOG.warning("action_connectors duplicate id skipped: %s", manifest.connector_id)
                continue
            seen_ids.add(manifest.connector_id)
            loaded.append(manifest)
    return loaded


def load_file(path: Path) -> ConnectorManifest | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        _LOG.warning("action_connectors unreadable: %s", path)
        return None
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        _LOG.warning("action_connectors invalid json: %s", path)
        return None
    try:
        return parse_manifest(raw, source_path=str(path))
    except ManifestError as exc:
        _LOG.warning("action_connectors invalid manifest %s: %s", path, exc)
        return None


def get_connector(connector_id: str, raw_dirs: str | None = None) -> ConnectorManifest | None:
    wanted = connector_id.strip()
    for manifest in load_manifests(raw_dirs):
        if manifest.connector_id == wanted:
            return manifest
    return None

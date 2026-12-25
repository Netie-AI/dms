"""Source inventory from an engagement manifest plus catalog JSON.

If ``dms_core.universal_connectors`` is present it is imported lazily. If
it is absent, catalogs are read as UniversalSourceCatalog JSON files.
Credential values are never resolved or written.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from dms_core.fde_kit.stages import (
    CATALOG_SCHEMA,
    FdeKitInputError,
    resolve_path,
    stamp,
)


def _optional(name: str) -> Any:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def _from_connectors(path: Path) -> dict[str, Any] | None:
    mod = _optional("dms_core.universal_connectors")
    if mod is None:
        return None
    for attr in ("load_catalog", "read_catalog", "catalog_from_path"):
        loader = getattr(mod, attr, None)
        if not callable(loader):
            continue
        try:
            data = loader(path)
        except Exception:
            return None
        if isinstance(data, dict):
            return data
    return None


def _load_catalog(path: Path) -> dict[str, Any]:
    from dms_core.fde_kit.stages import read_json

    connected = _from_connectors(path)
    if connected is not None:
        return connected
    data = read_json(path)
    if not isinstance(data, dict):
        raise FdeKitInputError("fde_kit_catalog_invalid")
    return data


def _entities(catalog: dict[str, Any], source_name: str) -> list[dict[str, Any]]:
    entities = catalog.get("entities")
    if isinstance(entities, list):
        return [item for item in entities if isinstance(item, dict)]
    sources = catalog.get("sources")
    if isinstance(sources, list):
        found: list[dict[str, Any]] = []
        for item in sources:
            if not isinstance(item, dict):
                continue
            ident = str(item.get("id") or item.get("name") or "")
            if ident and ident != source_name:
                continue
            nested = item.get("entities")
            if isinstance(nested, list):
                found.extend(part for part in nested if isinstance(part, dict))
        if found:
            return found
        if len(sources) == 1 and isinstance(sources[0], dict):
            nested = sources[0].get("entities")
            if isinstance(nested, list):
                return [part for part in nested if isinstance(part, dict)]
    return []


def _credential(source: dict[str, Any]) -> dict[str, Any]:
    ref = str(source.get("credential_ref") or "").strip()
    env_name = str(source.get("password_env") or "").strip()
    if ref:
        kind = "openvault" if ref.startswith("ov:") or "://" in ref else "ref"
        return {"kind": kind, "ref": ref, "present": True}
    if env_name:
        return {"kind": "env", "name": env_name, "present": True}
    return {"kind": "absent", "present": False}


def run_inventory(engagement: dict[str, Any], *, base: Path) -> dict[str, Any]:
    sources_out: list[dict[str, Any]] = []
    blockers: list[str] = []
    for source in engagement.get("sources") or []:
        if not isinstance(source, dict):
            raise FdeKitInputError("fde_kit_input_invalid")
        name = str(source.get("name") or "").strip()
        kind = str(source.get("kind") or "").strip()
        owner = str(source.get("owner") or "").strip()
        if not name:
            raise FdeKitInputError("fde_kit_input_invalid")
        cred = _credential(source)
        catalog_raw = str(source.get("catalog") or "").strip()
        entity_rows: list[dict[str, Any]] = []
        catalog_status = "missing"
        catalog_schema = ""
        if catalog_raw:
            path = resolve_path(base, catalog_raw)
            if path.is_file():
                catalog = _load_catalog(path)
                catalog_schema = str(catalog.get("schema") or CATALOG_SCHEMA)
                entity_rows = _entities(catalog, name)
                catalog_status = "ok" if entity_rows else "empty"
            else:
                catalog_status = "missing"
        status = "PASS"
        if catalog_status != "ok":
            status = "FAIL"
            blockers.append(f"inventory:{name}:{catalog_status}")
        sources_out.append(
            {
                "name": name,
                "kind": kind or "unspecified",
                "owner": owner,
                "status": status,
                "catalog_status": catalog_status,
                "catalog_schema": catalog_schema,
                "credential": cred,
                "entity_count": len(entity_rows),
                "entities": [
                    {
                        "name": str(entity.get("name") or ""),
                        "columns": [
                            {
                                "name": str(col.get("name") or ""),
                                "type": str(col.get("type") or ""),
                                "nullable": col.get("nullable"),
                            }
                            for col in (entity.get("columns") or [])
                            if isinstance(col, dict)
                        ],
                        "row_estimate": entity.get("row_estimate"),
                        "keys": list(entity.get("keys") or []),
                    }
                    for entity in entity_rows
                ],
            }
        )
    overall = "FAIL" if blockers else "PASS"
    return stamp(
        {
            "stage": "inventory",
            "status": overall,
            "customer": str(engagement.get("name") or ""),
            "source_count": len(sources_out),
            "sources": sources_out,
            "blockers": blockers,
            "universal_connectors": _optional("dms_core.universal_connectors") is not None,
        }
    )

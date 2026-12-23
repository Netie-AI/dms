"""Per-entity profile statistics plus AI-flagged PII candidates.

Counts, null rates, distinct estimates, duplicate keys and type consistency
come from catalog estimates and an optional stats file. PII candidates are
flagged only by the harness, never by a column-name list. Raw rows are not
sent unless the engagement sets ``opt_in_rows``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from dms_core.fde_kit.harness import Harness, prompt_for
from dms_core.fde_kit.stages import read_json, resolve_path, stamp


def _stats_map(engagement: dict[str, Any], base: Path) -> dict[str, Any]:
    profile = engagement.get("profile")
    if not isinstance(profile, dict):
        return {}
    raw = str(profile.get("stats") or "").strip()
    if not raw:
        return {}
    path = resolve_path(base, raw)
    data = read_json(path)
    if not isinstance(data, dict):
        return {}
    entities = data.get("entities")
    if isinstance(entities, list):
        return {
            str(item.get("name") or ""): item
            for item in entities
            if isinstance(item, dict) and item.get("name")
        }
    if isinstance(entities, dict):
        return {str(key): value for key, value in entities.items() if isinstance(value, dict)}
    return {}


def _column_payload(entity: dict[str, Any], stats: dict[str, Any], *, samples: bool) -> list[dict]:
    stats_cols = stats.get("columns") if isinstance(stats.get("columns"), dict) else {}
    rows: list[dict[str, Any]] = []
    for col in entity.get("columns") or []:
        if not isinstance(col, dict):
            continue
        name = str(col.get("name") or "")
        extra = stats_cols.get(name) if isinstance(stats_cols, dict) else None
        item: dict[str, Any] = {
            "name": name,
            "type": str(col.get("type") or ""),
            "nullable": col.get("nullable"),
        }
        if isinstance(extra, dict):
            for key in ("null_rate", "distinct_estimate", "type_consistency"):
                if key in extra:
                    item[key] = extra[key]
            if samples and extra.get("masked_samples"):
                item["masked_samples"] = extra.get("masked_samples")
        rows.append(item)
    return rows


def run_profile(
    engagement: dict[str, Any],
    inventory: dict[str, Any],
    harness: Harness,
    *,
    base: Path,
) -> dict[str, Any]:
    stats_by_name = _stats_map(engagement, base)
    opt_in = bool(engagement.get("opt_in_rows"))
    entities_out: list[dict[str, Any]] = []
    ai_payload: list[dict[str, Any]] = []
    for source in inventory.get("sources") or []:
        if not isinstance(source, dict):
            continue
        for entity in source.get("entities") or []:
            if not isinstance(entity, dict):
                continue
            name = str(entity.get("name") or "")
            stats = stats_by_name.get(name) or {}
            columns = _column_payload(entity, stats, samples=opt_in)
            row_estimate = stats.get("row_count", entity.get("row_estimate"))
            record = {
                "source": source.get("name"),
                "name": name,
                "row_estimate": row_estimate,
                "null_rates": {
                    col["name"]: col.get("null_rate") for col in columns if "null_rate" in col
                },
                "distinct_estimates": {
                    col["name"]: col.get("distinct_estimate")
                    for col in columns
                    if "distinct_estimate" in col
                },
                "duplicate_keys": stats.get("duplicate_keys", 0),
                "type_consistency": stats.get("type_consistency", {}),
                "columns": columns,
            }
            entities_out.append(record)
            ai_payload.append(
                {
                    "source": source.get("name"),
                    "entity": name,
                    "row_estimate": row_estimate,
                    "columns": columns,
                    "duplicate_keys": stats.get("duplicate_keys", 0),
                }
            )
    prompt = prompt_for(
        "pii_candidates",
        {
            "instruction": (
                "Flag columns that look like personal data from types, null "
                "rates, distinct estimates and names as the source wrote them. "
                "Give a reason per candidate. Do not invent a fixed name list."
            ),
            "entities": ai_payload,
        },
    )
    judged = harness.complete(prompt, task="pii_candidates")
    candidates = []
    data = judged.data
    if isinstance(data, dict):
        raw = data.get("candidates")
        if isinstance(raw, list):
            candidates = [item for item in raw if isinstance(item, dict)]
    elif isinstance(data, list):
        candidates = [item for item in data if isinstance(item, dict)]
    status = "PASS" if entities_out else "FAIL"
    blockers = [] if entities_out else ["profile:no_entities"]
    return stamp(
        {
            "stage": "profile",
            "status": status,
            "blockers": blockers,
            "entities": entities_out,
            "pii_candidates": candidates,
            "opt_in_rows": opt_in,
            "ai": {"task": "pii_candidates", "provenance": judged.provenance.to_dict()},
        }
    )

"""Generic connector manifest types, JSON Schema checks, and amount totals.

No dataset, locale, or vertical names live here. Numeric spend keys are
matched by stem (``auto_approve_max_amount_*``) so any currency suffix works.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

SCHEMA_VERSIONS = frozenset({"1", "1.0"})

_AMOUNT_KEYS = ("amount", "total", "total_amount", "spend", "value")
_QTY_KEYS = ("quantity", "qty", "count", "units")
_COST_KEYS = ("unit_cost", "unit_price", "price", "rate")
_REF_KEYS = ("reference_id", "ref", "request_id", "idempotency_key")

AUTO_APPROVE_STEM = "auto_approve_max_amount"
MANAGER_STEM = "require_manager_approval_above"
DAILY_CAP_STEM = "daily_spend_cap"
DUPLICATE_KEYS = ("block_if_duplicate_open_po_hours", "block_if_duplicate_hours")


class ManifestError(ValueError):
    """A connector JSON file is not a valid generic manifest."""


class SchemaError(ValueError):
    """An instance failed its JSON Schema."""


@dataclass(frozen=True)
class ConnectorManifest:
    schema_version: str
    connector_id: str
    display_name: str
    description: str
    governance: dict[str, Any]
    input_schema: dict[str, Any]
    delivery_endpoints: dict[str, str]
    output_schema: dict[str, Any]
    source_path: str


def as_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def stem_numbers(gov: Mapping[str, Any], stem: str) -> list[float]:
    """Values of ``stem`` and ``stem_<suffix>`` that parse as numbers."""
    found: list[float] = []
    for key, raw in gov.items():
        if key == stem or key.startswith(stem + "_"):
            number = as_number(raw)
            if number is not None:
                found.append(number)
    return found


def first_stem_number(gov: Mapping[str, Any], stem: str) -> float | None:
    numbers = stem_numbers(gov, stem)
    return min(numbers) if numbers else None


def duplicate_window_hours(gov: Mapping[str, Any]) -> float | None:
    for key in DUPLICATE_KEYS:
        number = as_number(gov.get(key))
        if number is not None and number >= 0:
            return number
    return None


def walk_numbers(payload: Any, names: tuple[str, ...]) -> list[float]:
    found: list[float] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            if str(key).lower() in names:
                number = as_number(value)
                if number is not None:
                    found.append(number)
            found.extend(walk_numbers(value, names))
    elif isinstance(payload, list):
        for item in payload:
            found.extend(walk_numbers(item, names))
    return found


def compute_total_amount(payload: Mapping[str, Any] | None) -> float | None:
    """Conservative spend total: max(own amount, own qty*cost, sum of children).

    ``{"amount": 1, "items": [{"amount": 9999}]}`` is 9999, not 1. A payload
    with no amount or quantity/cost fields returns None.
    """
    if not isinstance(payload, dict):
        return None
    return _node_amount(payload)


def _node_amount(node: Any) -> float | None:
    if isinstance(node, list):
        parts = [_node_amount(item) for item in node]
        found = [item for item in parts if item is not None]
        return sum(found) if found else None
    if not isinstance(node, dict):
        return None
    own_amount = None
    qty = None
    cost = None
    child_parts: list[float] = []
    for key, value in node.items():
        low = str(key).lower()
        if low in _AMOUNT_KEYS:
            number = as_number(value)
            if number is not None:
                own_amount = number if own_amount is None else max(own_amount, number)
            continue
        if low in _QTY_KEYS:
            qty = as_number(value)
            continue
        if low in _COST_KEYS:
            cost = as_number(value)
            continue
        nested = _node_amount(value)
        if nested is not None:
            child_parts.append(nested)
    own_line = qty * cost if qty is not None and cost is not None else None
    child_sum = sum(child_parts) if child_parts else None
    candidates = [item for item in (own_amount, own_line, child_sum) if item is not None]
    return max(candidates) if candidates else None


def reference_id_of(payload: Mapping[str, Any] | None) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in _REF_KEYS:
        raw = payload.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    for value in payload.values():
        if isinstance(value, dict):
            nested = reference_id_of(value)
            if nested:
                return nested
    return None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_instance(instance: Any, schema: Mapping[str, Any], *, path: str = "$") -> None:
    """Validate ``instance`` against a JSON Schema subset. No regex rules."""
    if not isinstance(schema, Mapping):
        raise SchemaError(f"{path}: schema must be an object")
    expected = schema.get("type")
    types = expected if isinstance(expected, list) else [expected] if expected else []
    if types:
        if not any(_type_matches(instance, item) for item in types if isinstance(item, str)):
            raise SchemaError(f"{path}: expected type {expected!r}")
    enum = schema.get("enum")
    if isinstance(enum, list) and instance not in enum:
        raise SchemaError(f"{path}: value not in enum")
    if isinstance(instance, str):
        min_len = schema.get("minLength")
        max_len = schema.get("maxLength")
        if isinstance(min_len, int) and not isinstance(min_len, bool) and len(instance) < min_len:
            raise SchemaError(f"{path}: shorter than minLength")
        if isinstance(max_len, int) and not isinstance(max_len, bool) and len(instance) > max_len:
            raise SchemaError(f"{path}: longer than maxLength")
    number = as_number(instance) if not isinstance(instance, bool) else None
    if number is not None and isinstance(instance, (int, float)) and not isinstance(instance, bool):
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        min_n = as_number(minimum)
        max_n = as_number(maximum)
        if min_n is not None and number < min_n:
            raise SchemaError(f"{path}: below minimum")
        if max_n is not None and number > max_n:
            raise SchemaError(f"{path}: above maximum")
    if isinstance(instance, list):
        min_items = schema.get("minItems")
        max_items = schema.get("maxItems")
        if (
            isinstance(min_items, int)
            and not isinstance(min_items, bool)
            and len(instance) < min_items
        ):
            raise SchemaError(f"{path}: fewer than minItems")
        if (
            isinstance(max_items, int)
            and not isinstance(max_items, bool)
            and len(instance) > max_items
        ):
            raise SchemaError(f"{path}: more than maxItems")
        item_schema = schema.get("items")
        if isinstance(item_schema, Mapping):
            for index, item in enumerate(instance):
                validate_instance(item, item_schema, path=f"{path}[{index}]")
    if isinstance(instance, dict):
        props = schema.get("properties")
        if not isinstance(props, Mapping):
            props = {}
        required = schema.get("required")
        if isinstance(required, list):
            for name in required:
                if not isinstance(name, str) or name not in instance:
                    raise SchemaError(f"{path}: missing required {name!r}")
        extra = schema.get("additionalProperties", True)
        for key, value in instance.items():
            if key in props and isinstance(props[key], Mapping):
                validate_instance(value, props[key], path=f"{path}.{key}")
            elif extra is False:
                raise SchemaError(f"{path}: unexpected property {key!r}")
            elif isinstance(extra, Mapping):
                validate_instance(value, extra, path=f"{path}.{key}")


def _type_matches(instance: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(instance, dict)
    if expected == "array":
        return isinstance(instance, list)
    if expected == "string":
        return isinstance(instance, str)
    if expected == "integer":
        return _is_int(instance)
    if expected == "number":
        return isinstance(instance, (int, float)) and not isinstance(instance, bool)
    if expected == "boolean":
        return isinstance(instance, bool)
    if expected == "null":
        return instance is None
    return True


def parse_manifest(raw: Any, *, source_path: str) -> ConnectorManifest:
    if not isinstance(raw, dict):
        raise ManifestError("manifest_not_object")
    version = raw.get("schema_version")
    version_text = str(version).strip() if version is not None else ""
    if version_text not in SCHEMA_VERSIONS:
        raise ManifestError("unsupported_schema_version")
    connector_id = raw.get("connector_id")
    if not isinstance(connector_id, str) or not _connector_id_ok(connector_id):
        raise ManifestError("invalid_connector_id")
    display = raw.get("display_name")
    if not isinstance(display, str) or not display.strip():
        raise ManifestError("invalid_display_name")
    description = raw.get("description")
    if description is None:
        description = ""
    if not isinstance(description, str):
        raise ManifestError("invalid_description")
    governance = raw.get("governance")
    if not isinstance(governance, dict):
        raise ManifestError("invalid_governance")
    input_schema = raw.get("input_schema")
    if not isinstance(input_schema, dict):
        raise ManifestError("invalid_input_schema")
    endpoints_raw = raw.get("delivery_endpoints")
    if endpoints_raw is None:
        endpoints_raw = {}
    if not isinstance(endpoints_raw, dict):
        raise ManifestError("invalid_delivery_endpoints")
    endpoints: dict[str, str] = {}
    for key, value in endpoints_raw.items():
        if isinstance(key, str) and isinstance(value, str) and value.strip():
            endpoints[key] = value.strip()
    output_schema = raw.get("output_schema")
    if output_schema is None:
        output_schema = {"type": "object"}
    if not isinstance(output_schema, dict):
        raise ManifestError("invalid_output_schema")
    return ConnectorManifest(
        schema_version=version_text,
        connector_id=connector_id.strip(),
        display_name=display.strip(),
        description=description.strip(),
        governance=dict(governance),
        input_schema=dict(input_schema),
        delivery_endpoints=endpoints,
        output_schema=dict(output_schema),
        source_path=source_path,
    )


def _connector_id_ok(value: str) -> bool:
    text = value.strip()
    if not text or len(text) > 128:
        return False
    head = text[0]
    if not ("a" <= head <= "z" or "A" <= head <= "Z"):
        return False
    for char in text:
        ok = (
            "a" <= char <= "z"
            or "A" <= char <= "Z"
            or "0" <= char <= "9"
            or char in "._-"
        )
        if not ok:
            return False
    return True

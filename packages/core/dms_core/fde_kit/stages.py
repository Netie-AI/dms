"""Stage names, the default 20-day calendar, and structural IO helpers.

Deterministic code only: parse, validate, hash, compare, scrub. Meaning
(PII, readiness prose, go/no-go reasons) is the harness, not this module.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

STAGES = ("inventory", "profile", "readiness", "drill", "report")
STAGE_FILES = {name: f"{name}.json" for name in STAGES}
REPORT_MD = "report.md"
CATALOG_SCHEMA = "netie.universal_source_catalog/1"
ENGAGEMENT_SCHEMA = "netie.fde.engagement/1"

EXIT_OK = 0
EXIT_DISABLED = 2
EXIT_INPUT = 3
EXIT_STAGE = 4

VOLATILE_KEYS = frozenset({"latency_ms", "generated_at", "started_at"})
SECRET_KEYS = frozenset(
    {
        "password",
        "secret",
        "token",
        "authorization",
        "api_key",
        "apikey",
        "bearer",
        "passwd",
        "pwd",
        "connection_string",
        "dsn",
        "private_key",
    }
)


class FdeKitError(Exception):
    """Typed kit error. ``code`` is safe to print. ``exit_code`` is 3 or 4."""

    def __init__(self, code: str, exit_code: int = EXIT_STAGE) -> None:
        self.code = code
        self.exit_code = exit_code
        super().__init__(code)


class FdeKitInputError(FdeKitError):
    def __init__(self, code: str = "fde_kit_input_invalid") -> None:
        super().__init__(code, EXIT_INPUT)


@dataclass(frozen=True)
class CalendarSpan:
    days: tuple[int, ...]
    stage: str
    title: str


DEFAULT_CALENDAR: tuple[CalendarSpan, ...] = (
    CalendarSpan((1, 2), "inventory", "access, intake, source inventory"),
    CalendarSpan((3, 4, 5), "profile", "connect read-only, clean and profile"),
    CalendarSpan(
        (6, 7, 8, 9),
        "readiness",
        "ontology proposal, steward review, readiness checks",
    ),
    CalendarSpan((10, 11, 12), "readiness", "test-suite verification (held-out, WRONG = 0)"),
    CalendarSpan((13, 14, 15), "report", "insights, generated app and deck checks"),
    CalendarSpan((16, 17), "drill", "dry-run and rollback drill (sandbox only)"),
    CalendarSpan((18, 19), "report", "customer UAT, fixes to context"),
    CalendarSpan((20,), "report", "go-live readiness report and handover"),
)


def calendar_from_engagement(engagement: dict[str, Any]) -> tuple[CalendarSpan, ...]:
    raw = engagement.get("calendar")
    if not raw:
        return DEFAULT_CALENDAR
    if not isinstance(raw, list):
        raise FdeKitInputError("fde_kit_calendar_invalid")
    out: list[CalendarSpan] = []
    for item in raw:
        if not isinstance(item, dict):
            raise FdeKitInputError("fde_kit_calendar_invalid")
        days_raw = item.get("days")
        if not isinstance(days_raw, list) or not days_raw:
            raise FdeKitInputError("fde_kit_calendar_invalid")
        try:
            days = tuple(int(day) for day in days_raw)
        except (TypeError, ValueError) as exc:
            raise FdeKitInputError("fde_kit_calendar_invalid") from exc
        stage = str(item.get("stage") or "").strip()
        title = str(item.get("title") or "").strip()
        if stage not in STAGES or not title:
            raise FdeKitInputError("fde_kit_calendar_invalid")
        out.append(CalendarSpan(days, stage, title))
    if not out:
        raise FdeKitInputError("fde_kit_calendar_invalid")
    return tuple(out)


def stages_to_run(requested: str | None) -> tuple[str, ...]:
    if requested is None or requested == "":
        return STAGES
    if requested not in STAGES:
        raise FdeKitInputError("fde_kit_stage_unknown")
    return (requested,)


def load_document(path: Path) -> Any:
    if not path.is_file():
        raise FdeKitInputError("fde_kit_engagement_missing")
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        return _load_yaml(text)
    if suffix == ".json":
        return _load_json_text(text)
    try:
        return _load_json_text(text)
    except FdeKitInputError:
        return _load_yaml(text)


def _load_json_text(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise FdeKitInputError("fde_kit_input_invalid") from exc


def _load_yaml(text: str) -> Any:
    try:
        import yaml
    except ImportError as exc:
        raise FdeKitInputError("fde_kit_yaml_unavailable") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise FdeKitInputError("fde_kit_input_invalid") from exc
    return data


def resolve_path(base: Path, raw: str) -> Path:
    path = Path(raw)
    if path.is_absolute():
        return path
    return (base / path).resolve()


def collect_secrets(value: Any) -> list[str]:
    found: list[str] = []
    _collect_secrets(value, found)
    return found


def _collect_secrets(value: Any, found: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in SECRET_KEYS and isinstance(item, str) and len(item) >= 8:
                found.append(item)
            else:
                _collect_secrets(item, found)
    elif isinstance(value, list):
        for item in value:
            _collect_secrets(item, found)


def scrub_obj(value: Any, secrets: list[str] | None = None) -> Any:
    hidden = [item for item in (secrets or []) if item]
    if isinstance(value, str):
        out = value
        for secret in hidden:
            if secret in out:
                out = out.replace(secret, "[redacted]")
        return out
    if isinstance(value, list):
        return [scrub_obj(item, hidden) for item in value]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in SECRET_KEYS:
                continue
            cleaned[str(key)] = scrub_obj(item, hidden)
        return cleaned
    return value


def canonical_bytes(value: Any) -> bytes:
    stable = _strip_volatile(value)
    return json.dumps(stable, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def evidence_hash(value: Any) -> str:
    return sha256_hex(canonical_bytes(value))


def _strip_volatile(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _strip_volatile(item)
            for key, item in value.items()
            if str(key) not in VOLATILE_KEYS
        }
    if isinstance(value, list):
        return [_strip_volatile(item) for item in value]
    return value


def dump_json(path: Path, value: Any, secrets: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = scrub_obj(value, secrets)
    path.write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_json(path: Path) -> Any:
    if not path.is_file():
        raise FdeKitInputError("fde_kit_prior_missing")
    return _load_json_text(path.read_text(encoding="utf-8"))


def load_engagement(path: Path) -> tuple[dict[str, Any], Path, list[str]]:
    data = load_document(path)
    if not isinstance(data, dict):
        raise FdeKitInputError("fde_kit_input_invalid")
    name = str(data.get("name") or "").strip()
    sources = data.get("sources")
    if not name or not isinstance(sources, list) or not sources:
        raise FdeKitInputError("fde_kit_input_invalid")
    secrets = collect_secrets(data)
    cleaned = scrub_obj(data, secrets)
    if not isinstance(cleaned, dict):
        raise FdeKitInputError("fde_kit_input_invalid")
    return cleaned, path.parent.resolve(), secrets


def stamp(result: dict[str, Any]) -> dict[str, Any]:
    """Attach a stable evidence hash. Volatile fields are not hashed."""
    hashed = {key: value for key, value in result.items() if key != "evidence_sha256"}
    result["evidence_sha256"] = evidence_hash(hashed)
    return result

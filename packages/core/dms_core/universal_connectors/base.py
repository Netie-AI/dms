"""SourceConnector and Transport protocols, registry, secret-safe helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from dms_core.universal_connectors.models import (
    CONNECTOR_VERSION,
    SOURCE_KINDS,
    ExtractionProvenance,
    SourceInfo,
    TransportCall,
    UniversalSourceCatalog,
)

_SECRET_NAME = re.compile(
    r"(password|secret|token|api[_-]?key|access[_-]?key|authorization|"
    r"connection_string|dsn|private[_-]?key|credential|passwd)",
    re.IGNORECASE,
)
_ENV_SUFFIX = re.compile(r"_env$|_ref$", re.IGNORECASE)


class ConnectorError(ValueError):
    """Typed connector failure. ``code`` is the public text, never a secret."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass
class TransportResult:
    ok: bool
    payload: Any = None
    error: str = ""
    status: int | None = None


@runtime_checkable
class Transport(Protocol):
    """Read-only source call. Tests inject a mock; production uses stdlib HTTP or a driver."""

    def call(self, operation: str, **kwargs: Any) -> TransportResult: ...


@runtime_checkable
class SourceConnector(Protocol):
    kind: str

    def extract(
        self,
        connection: Mapping[str, Any],
        options: Mapping[str, Any] | None = None,
        transport: Transport | None = None,
    ) -> UniversalSourceCatalog: ...


class MemoryTransport:
    """Fixture-backed transport. Keys are ``operation`` or ``operation:target``."""

    def __init__(
        self,
        payloads: Mapping[str, Any] | None = None,
        *,
        fail: Mapping[str, str] | None = None,
    ) -> None:
        self.payloads = dict(payloads or {})
        self.fail = dict(fail or {})
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, operation: str, **kwargs: Any) -> TransportResult:
        target = _target_of(kwargs)
        self.calls.append((operation, dict(kwargs)))
        keyed = f"{operation}:{target}" if target else operation
        if keyed in self.fail:
            return TransportResult(ok=False, error=self.fail[keyed])
        if operation in self.fail:
            return TransportResult(ok=False, error=self.fail[operation])
        if keyed in self.payloads:
            return TransportResult(ok=True, payload=self.payloads[keyed])
        if operation in self.payloads:
            return TransportResult(ok=True, payload=self.payloads[operation])
        return TransportResult(ok=False, error="unknown_operation")


class StdlibHttpTransport:
    """GET-only urllib client. Never logs header values."""

    def __init__(
        self,
        base_url: str = "",
        headers: Mapping[str, str] | None = None,
        timeout_s: float = 15.0,
    ) -> None:
        self.base_url = str(base_url or "").rstrip("/")
        self._headers = {str(k): str(v) for k, v in dict(headers or {}).items()}
        self.timeout_s = float(timeout_s)

    def __repr__(self) -> str:
        return f"StdlibHttpTransport(base_url={self.base_url!r})"

    def call(self, operation: str, **kwargs: Any) -> TransportResult:
        if operation not in {"http_get", "rest_get"}:
            return TransportResult(ok=False, error="unsupported_operation")
        path = str(kwargs.get("path") or kwargs.get("url") or "")
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        req = urllib.request.Request(url, method="GET", headers=self._headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read()
                status = int(getattr(resp, "status", 200) or 200)
        except urllib.error.HTTPError as exc:
            return TransportResult(ok=False, error=f"http_{exc.code}", status=int(exc.code))
        except urllib.error.URLError:
            return TransportResult(ok=False, error="http_unreachable")
        except TimeoutError:
            return TransportResult(ok=False, error="http_timeout")
        try:
            payload: Any = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = raw.decode("utf-8", errors="replace")
        return TransportResult(ok=True, payload=payload, status=status)


_REGISTRY: dict[str, Callable[[], SourceConnector]] = {}


def register(kind: str, factory: Callable[[], SourceConnector]) -> None:
    if kind not in SOURCE_KINDS:
        raise ConnectorError(f"unknown_kind:{kind}")
    _REGISTRY[kind] = factory


def supported_kinds() -> list[str]:
    _ensure_registered()
    return list(SOURCE_KINDS)


def get_connector(kind: str) -> SourceConnector:
    _ensure_registered()
    factory = _REGISTRY.get(kind)
    if factory is None:
        raise ConnectorError(f"unknown_kind:{kind}")
    return factory()


def extract_catalog(
    kind: str,
    connection: Mapping[str, Any],
    options: Mapping[str, Any] | None = None,
    transport: Transport | None = None,
) -> UniversalSourceCatalog:
    connector = get_connector(kind)
    return connector.extract(connection, options, transport)


def _ensure_registered() -> None:
    if _REGISTRY:
        return
    from dms_core.universal_connectors import dynamodb, mongodb, mssql, openapi, salesforce

    register("dynamodb", dynamodb.DynamoDbConnector)
    register("mongodb", mongodb.MongoDbConnector)
    register("salesforce", salesforce.SalesforceConnector)
    register("mssql", mssql.MssqlConnector)
    register("openapi", openapi.OpenApiConnector)


def now_iso() -> str:
    return datetime.now(tz=UTC).replace(microsecond=0).isoformat()


def source_info(kind: str, connection: Mapping[str, Any]) -> SourceInfo:
    name = str(connection.get("name") or kind)
    return SourceInfo(
        kind=kind,
        name=name,
        read_only=True,
        captured_at=now_iso(),
        connector_version=CONNECTOR_VERSION,
    )


def sha256_payload(payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def mask_value(value: Any) -> Any:
    """Replace sample cell contents. Keeps type shape, never raw customer text."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return 0
    if isinstance(value, float):
        return 0.0
    if isinstance(value, list):
        return [mask_value(v) for v in value[:8]]
    if isinstance(value, dict):
        return {str(k): mask_value(v) for k, v in list(value.items())[:24]}
    text = str(value)
    if not text:
        return ""
    if len(text) == 1:
        return "*"
    return text[0] + "*" * min(len(text) - 1, 8)


def mask_record(record: Mapping[str, Any]) -> dict[str, Any]:
    return {str(k): mask_value(v) for k, v in record.items()}


def redact(value: Any) -> Any:
    """Drop credential-shaped keys and values. Safe to log or return."""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if _SECRET_NAME.search(name) and not _ENV_SUFFIX.search(name):
                out[name] = "[redacted]"
            else:
                out[name] = redact(item)
        return out
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str) and _looks_like_secret(value):
        return "[redacted]"
    return value


def _looks_like_secret(text: str) -> bool:
    if len(text) < 12:
        return False
    if text.startswith(("sk-", "AKIA", "Bearer ", "eyJ")):
        return True
    if "://" in text and _SECRET_NAME.search(text):
        return True
    return False


def resolve_ref(
    connection: Mapping[str, Any],
    key: str,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Resolve a credential by env-var name or ``{env: NAME}`` / ``{secret_ref: NAME}``.

    The resolved secret is never written onto ``connection``.
    """
    env = environ if environ is not None else os.environ
    raw = connection.get(key)
    name = ""
    if isinstance(raw, Mapping):
        name = str(raw.get("env") or raw.get("secret_ref") or "").strip()
    elif isinstance(raw, str) and key.endswith("_env"):
        name = raw.strip()
    elif isinstance(raw, str) and key.endswith("_ref"):
        name = raw.strip()
    if not name:
        alt = connection.get(f"{key}_env") or connection.get(f"{key}_ref")
        if isinstance(alt, str):
            name = alt.strip()
        elif isinstance(alt, Mapping):
            name = str(alt.get("env") or alt.get("secret_ref") or "").strip()
    if not name:
        return ""
    return str(env.get(name, "") or "")


def require_ref(
    connection: Mapping[str, Any],
    key: str,
    environ: Mapping[str, str] | None = None,
) -> str:
    value = resolve_ref(connection, key, environ)
    if not value:
        raise ConnectorError(f"connection_ref_missing:{key}")
    return value


def note_call(
    prov: ExtractionProvenance,
    operation: str,
    result: TransportResult,
    target: str = "",
) -> None:
    err = result.error if not result.ok else ""
    prov.calls.append(
        TransportCall(operation=operation, ok=result.ok, error=err, target=target)
    )
    if not result.ok:
        prov.partial = True
        label = f"{operation}:{target}" if target else operation
        prov.errors.append(f"{label}:{result.error or 'failed'}")


def empty_catalog(kind: str, connection: Mapping[str, Any]) -> UniversalSourceCatalog:
    return UniversalSourceCatalog(
        source=source_info(kind, connection),
        extraction=ExtractionProvenance(partial=False),
    )


def _target_of(kwargs: Mapping[str, Any]) -> str:
    for key in ("name", "table", "collection", "sobject", "path", "query"):
        raw = kwargs.get(key)
        if raw:
            return str(raw)
    return ""


def json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int) and not isinstance(value, bool):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, list):
        if not value:
            return "array"
        return f"array<{json_type(value[0])}>"
    if isinstance(value, dict):
        return "object"
    return "string"


def field_stats_from(
    rows: Sequence[Mapping[str, Any]], field_names: Sequence[str]
) -> dict[str, Any]:
    from dms_core.universal_connectors.models import FieldStat

    n = len(rows)
    stats: dict[str, FieldStat] = {}
    for name in field_names:
        values = [row.get(name) for row in rows]
        present = [v for v in values if v is not None]
        distinct: set[str] = set()
        for item in present:
            distinct.add(repr(item)[:80])
        stats[name] = FieldStat(
            count=len(present),
            distinct_estimate=len(distinct),
            null_rate=(round(1.0 - (len(present) / n), 4) if n else None),
            native_type=json_type(present[0]) if present else "",
        )
    return stats

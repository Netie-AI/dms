"""Session manifest minting — DMS signs; Cortex enforces.

Signing key material is held in memory only. Never log or put keys in exceptions.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import stat
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from cortex_contract.execution import Manifest, canonical_manifest_bytes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dms_core.control_plane.connect_secrets import ConnectCredentialError, key_id_for_ref

logger = logging.getLogger(__name__)

# Corpus case: never grant both a raw parquet path and a row predicate over the
# same underlying data (minting_invariant).
_SECURITY = "security_event"


class ManifestMintError(Exception):
    """Minting failed. Never includes key material in args or message."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        super().__init__(f"{code}: {detail}" if detail else code)

    def __repr__(self) -> str:
        return f"ManifestMintError(code={self.code!r})"


class SecurityEvent(ManifestMintError):
    """ACL / signature refusal — never re-mint."""


#: OpenVault service_id. OV compares it case-sensitively: ``DMS`` is another service.
OV_SERVICE_ID = "dms"
#: Current ``dms`` service Bearer for OpenVault. Wins over the file.
SERVICE_TOKEN_ENV = "DMS_OV_SERVICE_TOKEN"
#: Path of the secret file holding that Bearer. A first mint renames a 0600 file onto it.
SERVICE_TOKEN_FILE_ENV = "DMS_OV_SERVICE_TOKEN_FILE"

OV_TOKEN_MISSING = "ov_service_token_missing"
OV_TOKEN_UNAUTHORIZED = "ov_service_token_unauthorized"
OV_MINT_FAILED = "ov_mint_failed"

#: Seconds DMS asks OV for, and the key lifetime when OV omits ``not_after``.
INTERMEDIATE_TTL_ENV = "DMS_OV_INTERMEDIATE_TTL_S"
DEFAULT_INTERMEDIATE_TTL_S = 900
#: Refetch this long before ``not_after`` so no manifest is signed by a dying key.
KEY_EXPIRY_SKEW = timedelta(seconds=30)
#: One pooled keep-alive client per minter, shared by every OV call.
OV_TIMEOUT = httpx.Timeout(10.0, connect=3.0)
OV_LIMITS = httpx.Limits(max_connections=4, max_keepalive_connections=2, keepalive_expiry=60.0)


def _now() -> datetime:
    return datetime.now(UTC)


def _intermediate_ttl_s() -> int:
    raw = os.environ.get(INTERMEDIATE_TTL_ENV, "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else DEFAULT_INTERMEDIATE_TTL_S


def _unauthorized(resp: httpx.Response) -> bool:
    """OV b4d68021: 401 = no Bearer, 403 = wrong/stale Bearer. A sealed vault is not this."""
    return resp.status_code == 401 or (resp.status_code == 403 and "sealed" not in resp.text)


class OpenVaultTokenError(ManifestMintError):
    """No intermediate key from OpenVault. Never carries the service token."""


def _token_file() -> Path | None:
    raw = os.environ.get(SERVICE_TOKEN_FILE_ENV, "").strip()
    return Path(raw) if raw else None


def _load_service_token() -> str:
    token = os.environ.get(SERVICE_TOKEN_ENV, "").strip()
    if token:
        return token
    path = _token_file()
    if path is not None and path.is_file():
        return path.read_text(encoding="utf-8").strip()
    return ""


def match_service_bearer(presented: str) -> str | None:
    """Short id of the configured service bearer when ``presented`` matches.

    Same token ``_load_service_token`` already sends to OpenVault. No new mint.
    The return value is a hash prefix. The token is not returned or logged.
    """
    from dms_core.harness_sec import demo_key_denied

    if demo_key_denied(presented):
        return None
    expected = _load_service_token()
    if not expected or not presented:
        return None
    if not hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8")):
        return None
    return hashlib.sha256(expected.encode("utf-8")).hexdigest()[:12]


def _install_token_file(tmp: str, path: Path, token: str) -> None:
    """Put an issued token at ``path``. Runs only after OV has returned it.

    A rename is atomic and replaces a link instead of following it. Some
    targets cannot be renamed over (a bind-mounted single file). OV will not
    issue this token twice, so those are written in place, and said so.
    """
    try:
        os.replace(tmp, path)
    except OSError as rename_exc:
        try:
            # O_NONBLOCK: a FIFO at the path must refuse, not wait for a reader.
            flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            fd = os.open(path, flags)
            with os.fdopen(fd, "wb", buffering=0) as fh:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise OSError("token path is not a regular file")
                os.chmod(fd if os.chmod in os.supports_fd else path, 0o600)
                os.ftruncate(fd, 0)
                data = token.encode("utf-8")
                try:
                    if fh.write(data) != len(data):
                        raise OSError("short write")
                    os.fsync(fd)
                except BaseException:
                    # Part of a token is a Bearer the next boot would send.
                    with contextlib.suppress(OSError):
                        os.ftruncate(fd, 0)
                    raise
        except OSError as exc:
            raise OpenVaultTokenError(
                OV_MINT_FAILED,
                "register succeeded but the token was not stored: "
                f"rename {type(rename_exc).__name__}, write {type(exc).__name__}. "
                "An OpenVault admin rotate is needed",
            ) from exc
        logger.warning(
            "OV service token written in place, not atomic: rename refused (%s)",
            type(rename_exc).__name__,
        )
        return
    if os.name == "posix":
        # Make the rename itself durable. Best effort: the token is in place.
        with contextlib.suppress(OSError):
            dir_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)


@dataclass
class IntermediateKey:
    kid: str
    private_key: Ed25519PrivateKey = field(repr=False)
    not_after: datetime
    # raw seed kept only to detect accidental leakage in tests — not logged
    _seed_b64: str = field(repr=False, default="")


@dataclass
class SessionAcl:
    """Resolved ACL for one session (Space ∩ source grants)."""

    session_id: str
    org_id: str  # tenant
    space_id: str | None
    # Table name -> SQL boolean (TRUE if no filter). Keys = table allowlist.
    row_predicates: dict[str, str]
    # Parquet/blob globs for file reads — must NOT overlap row_predicates data.
    allowed_paths: list[str]
    pool_id: str
    ttl_seconds: int = 900


@dataclass
class _CacheEntry:
    manifest: Manifest
    expires_at: datetime


class ManifestMinter:
    """Fetch OpenVault intermediate key; mint + cache signed manifests."""

    def __init__(
        self,
        *,
        openvault_url: str | None = None,
        http: httpx.Client | None = None,
    ) -> None:
        self.openvault_url = (
            openvault_url or os.environ.get("OPENVAULT_URL", "http://127.0.0.1:5000")
        ).rstrip("/")
        self._http = http or httpx.Client(timeout=OV_TIMEOUT, limits=OV_LIMITS)
        self._owns_http = http is None
        self._token = _load_service_token()
        self._key: IntermediateKey | None = None
        self._cache: dict[str, _CacheEntry] = {}

    def close(self) -> None:
        if self._owns_http:
            self._http.close()
        self._key = None

    def invalidate(self, session_id: str | None = None) -> None:
        if session_id is None:
            self._cache.clear()
        else:
            self._cache.pop(session_id, None)

    def fetch_intermediate(self, *, ttl_s: int | None = None) -> IntermediateKey:
        """POST /keys/intermediate with the cached ``dms`` Bearer. Key stays in RAM.

        An unauthorized answer re-reads env / file once (a rotation may have
        landed there) and re-fetches with that Bearer. It never re-registers:
        OV refuses a reveal-only rotation (OV#128).
        """
        ttl = ttl_s or _intermediate_ttl_s()
        if not self._token:
            self._token = _load_service_token() or self._first_mint()
        inter = self._post_intermediate(self._token, ttl)
        if _unauthorized(inter):
            self._token = _load_service_token() or self._token
            inter = self._post_intermediate(self._token, ttl)
        if _unauthorized(inter):
            raise OpenVaultTokenError(
                OV_TOKEN_UNAUTHORIZED, f"intermediate: HTTP {inter.status_code} after one re-read"
            )
        if inter.status_code == 403:
            raise OpenVaultTokenError(OV_MINT_FAILED, "intermediate: vault sealed (HTTP 403)")
        if inter.status_code >= 400:
            raise OpenVaultTokenError(OV_MINT_FAILED, f"intermediate: HTTP {inter.status_code}")
        body = inter.json()
        seed_b64 = body["private_key"]
        pad = "=" * (-len(seed_b64) % 4)
        seed = base64.urlsafe_b64decode(seed_b64 + pad)
        key = Ed25519PrivateKey.from_private_bytes(seed)
        not_after_raw = body.get("not_after")
        if not_after_raw is None:
            not_after = _now() + timedelta(seconds=ttl)
        elif isinstance(not_after_raw, (int, float)):
            not_after = datetime.fromtimestamp(not_after_raw, tz=UTC)
        else:
            not_after = datetime.fromisoformat(str(not_after_raw).replace("Z", "+00:00"))
        self._key = IntermediateKey(
            kid=body["kid"],
            private_key=key,
            not_after=not_after,
            _seed_b64=seed_b64,
        )
        self._notify_cortex_jwks_refresh()
        return self._key

    def resolve_credential(self, ref: str) -> str:
        """Reveal one vault secret for a connect. Plaintext stays with the caller.

        Uses the same HTTP client and the reveal header ``_first_mint`` already
        sends. A bare id or ``service/kid`` both hit the existing
        ``GET /api/keys/{key_id}/secret`` (the kid, when the ref has a slash).
        Failures raise ``ConnectCredentialError`` and do not include the secret
        or the vault body.
        """
        key_id = key_id_for_ref(ref)
        if key_id is None:
            raise ConnectCredentialError()
        token = self._token or _load_service_token()
        headers = {"X-OpenVault-Reveal": "intentional"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            res = self._http.get(
                f"{self.openvault_url}/api/keys/{key_id}/secret",
                headers=headers,
            )
        except httpx.HTTPError:
            raise ConnectCredentialError() from None
        if res.status_code >= 400:
            raise ConnectCredentialError() from None
        try:
            body = res.json()
        except ValueError:
            raise ConnectCredentialError() from None
        secret = body.get("secret") if isinstance(body, dict) else None
        if not isinstance(secret, str) or secret == "":
            raise ConnectCredentialError() from None
        return secret

    def store_credential(self, label: str, secret: str) -> str:
        """Put one source login in the vault. Returns its reference, never the secret.

        ``custody`` is ``tenant``: OpenVault keeps it and never offers it to a model
        route. The label names no person and no host, because labels are listed.
        """
        token = self._token or _load_service_token()
        try:
            res = self._http.post(
                f"{self.openvault_url}/api/keys",
                json={
                    "label": label,
                    "provider": "custom",
                    "role": "backup",
                    "custody": "tenant",
                    "secret": secret,
                },
                headers={"Authorization": f"Bearer {token}"} if token else {},
            )
            body = res.json() if res.status_code < 400 else None
        except (httpx.HTTPError, ValueError):
            raise ConnectCredentialError() from None
        key_id = body.get("id") if isinstance(body, dict) else None
        if not isinstance(key_id, str) or key_id_for_ref(key_id) is None:
            raise ConnectCredentialError()
        return key_id

    def _post_intermediate(self, token: str, ttl_s: int) -> httpx.Response:
        try:
            return self._http.post(
                f"{self.openvault_url}/keys/intermediate",
                json={
                    "service_id": OV_SERVICE_ID,
                    "subject": "dms-manifest-signer",
                    "ttl_s": ttl_s,
                },
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise OpenVaultTokenError(
                OV_MINT_FAILED, f"intermediate: {type(exc).__name__}"
            ) from exc

    def _first_mint(self) -> str:
        """POST /keys/services once, when no token exists, and persist the result.

        Nothing a later boot reads is created, truncated or replaced before OV
        has returned a token (OV-MINT-TOKEN-ATOMIC-01). The token goes to a
        0600 temp file beside the token file and is renamed over it.
        """
        path = _token_file()
        if path is None:
            raise OpenVaultTokenError(
                OV_TOKEN_MISSING, f"set {SERVICE_TOKEN_ENV} or {SERVICE_TOKEN_FILE_ENV}"
            )
        # Make the temp file before OV issues the token: a directory DMS cannot
        # write must not cost the only copy of a token that cannot be re-fetched.
        # mkstemp creates it 0600 and exclusively, so it never follows a link.
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_dir():
                raise IsADirectoryError("token path is a directory")
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        except OSError as exc:
            raise OpenVaultTokenError(
                OV_TOKEN_MISSING, f"token file not writable: {type(exc).__name__}"
            ) from exc
        try:
            # Raw and unbuffered: a buffered text handle re-flushes at close(), and a
            # full disk then raises a second, raw OSError over the named one.
            fh = os.fdopen(fd, "wb", buffering=0)
            try:
                token = self._register()
                data = token.encode("utf-8")
                try:
                    if fh.write(data) != len(data):
                        raise OSError("short write")
                    # Best effort: the bytes are written, and a filesystem that refuses
                    # fsync (some bind mounts) must not cost the only copy of the token.
                    with contextlib.suppress(OSError):
                        os.fsync(fh.fileno())
                    fh.close()  # a quota can bite here (NFS): still a named failure
                except OSError as exc:
                    # OV has issued the token and will not issue it twice. Callers
                    # catch OpenVaultTokenError only, so this is a named abstain.
                    raise OpenVaultTokenError(
                        OV_MINT_FAILED,
                        "register succeeded but the token was not stored: "
                        f"write {type(exc).__name__}. An OpenVault admin rotate is needed",
                    ) from exc
            finally:
                # Releases the descriptor on every path, a failed register included.
                with contextlib.suppress(OSError):
                    fh.close()
            _install_token_file(tmp, path, token)
        finally:
            # After a rename the temp name is gone. On any failure it must go.
            with contextlib.suppress(OSError):
                os.unlink(tmp)
        return token

    def _register(self) -> str:
        """The register call. Returns a token or raises; it writes nothing."""
        try:
            reg = self._http.post(
                f"{self.openvault_url}/keys/services",
                json={"service_id": OV_SERVICE_ID},
                headers={"X-OpenVault-Reveal": "intentional"},
            )
        except httpx.HTTPError as exc:
            raise OpenVaultTokenError(OV_MINT_FAILED, f"register: {type(exc).__name__}") from exc
        if reg.status_code == 401:
            # Already registered on OV. Rotation needs the current Bearer
            # or admin, and DMS holds neither.
            raise OpenVaultTokenError(
                OV_TOKEN_MISSING, "first mint refused: service already registered (HTTP 401)"
            )
        if reg.status_code >= 400:
            raise OpenVaultTokenError(OV_MINT_FAILED, f"register: HTTP {reg.status_code}")
        try:
            body = reg.json()
        except ValueError:
            # No ``from``: the decode error carries the body, which may hold a token.
            raise OpenVaultTokenError(OV_MINT_FAILED, "register: body is not JSON") from None
        if not isinstance(body, dict):
            raise OpenVaultTokenError(OV_MINT_FAILED, "register: body is not an object")
        if body.get("service_id") != OV_SERVICE_ID:
            raise OpenVaultTokenError(OV_MINT_FAILED, "register: service_id mismatch")
        raw = body.get("token")
        token = raw.strip() if isinstance(raw, str) else ""
        if not token:
            raise OpenVaultTokenError(OV_MINT_FAILED, "register: no token in response")
        # The file is read back with strip() and sent as one header value.
        if not token.isprintable() or any(ch.isspace() for ch in token):
            raise OpenVaultTokenError(OV_MINT_FAILED, "register: token is not one printable word")
        return token

    def _notify_cortex_jwks_refresh(self) -> None:
        """Ask Cortex to cold-refresh JWKS so the new intermediate verifies."""
        cortex_url = (
            os.environ.get("CORTEX_URL") or os.environ.get("CORTEX_API_URL") or "http://127.0.0.1:8010"
        ).rstrip("/")
        try:
            r = self._http.post(f"{cortex_url}/v1/contract/jwks/refresh", timeout=3.0)
            if r.status_code >= 400:
                logger.warning(
                    "Cortex JWKS refresh returned %s — restart Cortex or POST "
                    "/v1/contract/jwks/refresh",
                    r.status_code,
                )
            else:
                kids = (r.json() or {}).get("kids") or []
                logger.info("Cortex JWKS refreshed (%d kids)", len(kids))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Cortex JWKS refresh failed: %s", exc)

    def _ensure_key(self) -> IntermediateKey:
        if self._key is None or self._key.not_after <= _now() + KEY_EXPIRY_SKEW:
            return self.fetch_intermediate()
        return self._key

    def mint_manifest(self, acl: SessionAcl) -> Manifest:
        """Build, sign, and cache a session Manifest.

        Enforces the minting invariant: no overlapping path+predicate grants.
        """
        _assert_minting_invariant(acl)
        cached = self._cache.get(acl.session_id)
        now = datetime.now(UTC)
        if cached and cached.expires_at > now + timedelta(seconds=15):
            return cached.manifest

        key = self._ensure_key()
        issued = now
        expires = now + timedelta(seconds=acl.ttl_seconds)
        unsigned = Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            allowed_paths=list(acl.allowed_paths),
            expires_at=expires.isoformat(),
            signature="",  # placeholder removed by canonicalisation
            pool_id=acl.pool_id,
            issued_at=issued.isoformat(),
            issuer_key_id=key.kid,
            row_predicates=dict(acl.row_predicates),
        )
        payload = canonical_manifest_bytes(unsigned)
        sig = key.private_key.sign(payload)
        signature = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
        manifest = unsigned.model_copy(update={"signature": signature})
        self._cache[acl.session_id] = _CacheEntry(manifest=manifest, expires_at=expires)
        return manifest

    def sign_space_catalog(
        self,
        catalog: Mapping[str, Any],
        *,
        space_id: str,
        session_id: str,
    ) -> str:
        """Sign a Space catalog with the intermediate key that signs manifests."""
        return sign_space_catalog_bytes(
            self._ensure_key().private_key,
            catalog,
            space_id=space_id,
            session_id=session_id,
        )


def _assert_minting_invariant(acl: SessionAcl) -> None:
    """Never grant both a raw path and a row predicate over the same data."""
    # Heuristic: if a path stem matches a table name that has a non-TRUE predicate,
    # refuse. Exact lake layout is known at mint time via source_ref (later);
    # for T2 we reject obvious overlaps: path containing `/{table}/` or `/{table}.`.
    for table, pred in acl.row_predicates.items():
        if pred.strip().upper() == "TRUE":
            continue
        needle = table.split(".")[-1].lower()
        for path in acl.allowed_paths:
            pl = path.lower().replace("\\", "/")
            if f"/{needle}/" in pl or f"/{needle}." in pl or pl.endswith(f"/{needle}"):
                logger.error("%s minting_invariant table=%s path=%s", _SECURITY, table, path)
                raise SecurityEvent(
                    "minting_invariant",
                    "raw path and row predicate overlap",
                )


def sign_manifest_bytes(private_key: Ed25519PrivateKey, manifest: Manifest) -> str:
    sig = private_key.sign(canonical_manifest_bytes(manifest))
    return base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")


def sign_space_catalog_bytes(
    private_key: Ed25519PrivateKey,
    catalog: Mapping[str, Any],
    *,
    space_id: str,
    session_id: str,
) -> str:
    """Ed25519 over the 1.12 catalog bytes. Same key and encoding as the manifest.

    The private key is the manifest issuer key already held by the minter.
    It is not logged, and this does not open a second vault.
    """
    from dms_executor.space_catalog_manifest import canonical_space_catalog_bytes

    signed = canonical_space_catalog_bytes(
        catalog, space_id=space_id, session_id=session_id
    )
    sig = private_key.sign(signed)
    return base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")


# ── submit error branching ──────────────────────────────────────────────────


@dataclass
class SubmitError(Exception):
    code: str
    detail: str = ""
    #: Cortex's HTTP status when the refusal came over HTTP, else None.
    status: int | None = None

    def __str__(self) -> str:
        return f"{self.code}: {self.detail}" if self.detail else self.code


def _cortex_refusal(content: bytes | str) -> tuple[str, str]:
    """``(code, message)`` from a Cortex error body ``{"detail": {"code", "message"}}``."""
    try:
        raw = content.decode("utf-8", "ignore") if isinstance(content, bytes) else content
        body = json.loads(raw)
    except (ValueError, TypeError):
        return "", ""
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict):
        code = detail.get("code")
        message = detail.get("message")
        return (
            code if isinstance(code, str) else "",
            message if isinstance(message, str) else "",
        )
    return "", ""


def classify_submit_error(exc: BaseException) -> SubmitError:
    """Map Cortex refusals to stable codes for DMS branching.

    SUBMIT-STATUS-01: a non-2xx submit raises the generated client's
    ``UnexpectedStatus`` (``status_code``, ``content``). Its body names the
    refusal (``{"detail": {"code", "message"}}``): Cortex maps
    ``sql_gate_abstain`` and every other unlisted status to 403. That code and
    status are kept, not flattened to ``submit_failed``.
    """
    text = str(exc)
    code = getattr(exc, "code", None)
    if isinstance(code, str):
        return SubmitError(code=code, detail=text)
    status = getattr(exc, "status_code", None)
    content = getattr(exc, "content", None)
    if isinstance(status, int) and isinstance(content, (bytes, str)):
        named, message = _cortex_refusal(content)
        if named:
            return SubmitError(code=named, detail=message or text, status=status)
    http = status if isinstance(status, int) else None
    for known in (
        "manifest_expired",
        "manifest_not_yet_valid",
        "manifest_malformed",
        "manifest_unknown_issuer",
        "manifest_signature_invalid",
        "path_not_allowed",
        "statement_not_allowed",
        "sql_not_analyzable",
        "pool_queue_timeout",
        "statement_timeout",
        "pool_mismatch",
        "pool_required",
        "pool_saturated",
        "session_unbound",
        "session_expired",
        "sql_required",
    ):
        if known in text:
            return SubmitError(code=known, detail=text, status=http)
    return SubmitError(code="submit_failed", detail=text, status=http)


def should_rement(code: str) -> bool:
    """Only manifest_expired may re-mint once."""
    return code == "manifest_expired"


_HOSTILE_PATTERNS = (
    re.compile(r"\bread_parquet\s*\(", re.I),
    re.compile(r"\bread_csv(?:_auto)?\s*\(", re.I),
    re.compile(r"\bread_json(?:_auto)?\s*\(", re.I),
    re.compile(r"\bparquet_scan\s*\(", re.I),
    re.compile(r"\bATTACH\b", re.I),
    re.compile(r"\bCOPY\b", re.I),
    re.compile(r"\bINSTALL\b", re.I),
    re.compile(r"\bLOAD\b", re.I),
    re.compile(r"\bPRAGMA\b", re.I),
    re.compile(r"\bCREATE\b", re.I),
    re.compile(r"\bDROP\b", re.I),
    re.compile(r"\bDELETE\b", re.I),
    re.compile(r"\bUPDATE\b", re.I),
    re.compile(r"\bINSERT\b", re.I),
    re.compile(r"\bchr\s*\(", re.I),
)


def reject_hostile_chat_sql(sql: str) -> None:
    """DMS-side hostile check before submit — security event, never LLM/UI.

    Full enforcement is Cortex; this catches known escape attempts early and logs.
    Does **not** inject predicates (Cortex does).
    """
    for pat in _HOSTILE_PATTERNS:
        if pat.search(sql):
            code = (
                "statement_not_allowed"
                if pat.pattern
                in {
                    r"\bCOPY\b",
                    r"\bINSTALL\b",
                    r"\bLOAD\b",
                    r"\bPRAGMA\b",
                    r"\bCREATE\b",
                    r"\bDROP\b",
                    r"\bDELETE\b",
                    r"\bUPDATE\b",
                    r"\bINSERT\b",
                }
                else "path_not_allowed"
            )
            logger.error("%s hostile_sql pattern=%s", _SECURITY, pat.pattern)
            raise SecurityEvent(code, "hostile statement or file/attach function")
    # UNNEST name-shadowing: UNNEST(...) AS orders(
    if re.search(r"\bUNNEST\s*\(.*\)\s+AS\s+\w+\s*\(", sql, re.I | re.S):
        logger.error("%s hostile_sql unnest_shadow", _SECURITY)
        raise SecurityEvent("sql_not_analyzable", "unnest name-shadowing")
    # Only allow SELECT / WITH for chat SQL
    # A leading paren opens a parenthesised SELECT or set operation, so the
    # head word is the first word past the parens: "(SELECT ..) UNION ALL (..)"
    # reads "(SELECT" otherwise and was refused. "(DELETE ..)" still is.
    body = sql.lstrip().lstrip("(").lstrip()
    head = body.split(None, 1)[0].upper() if body else ""
    if head and head not in {"SELECT", "WITH"}:
        logger.error("%s hostile_sql non_select head=%s", _SECURITY, head)
        raise SecurityEvent("statement_not_allowed", f"non-select head {head}")

def key_fingerprint(seed_b64: str) -> str:
    """Safe identifier for tests — never the key itself."""
    return hashlib.sha256(seed_b64.encode()).hexdigest()[:16]


def assert_no_key_in_exception(exc: BaseException, seed_b64: str) -> None:
    blob = f"{exc!r}\n{exc}"
    if seed_b64 and seed_b64 in blob:
        raise AssertionError("signing key leaked into exception")

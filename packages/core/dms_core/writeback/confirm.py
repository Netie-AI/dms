"""Human confirmation token bound to action + diff + policy. Single use."""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

from dms_core.writeback.models import Confirmation, WritebackError, sha256_hex

_TOKEN_BYTES = 32


def issue(
    path: Path,
    *,
    action_id: str,
    diff_sha256: str,
    policy_sha256: str,
    now: datetime,
    ttl_s: int,
) -> tuple[str, Confirmation]:
    token = "wb_" + secrets.token_urlsafe(_TOKEN_BYTES)
    record = Confirmation(
        action_id=action_id,
        token_sha256=sha256_hex(token),
        diff_sha256=diff_sha256,
        policy_sha256=policy_sha256,
        expires_at=_iso(now + timedelta(seconds=ttl_s)),
        used=False,
    )
    _write(path, record)
    return token, record


def consume(
    path: Path,
    *,
    token: str,
    action_id: str,
    diff_sha256: str,
    policy_sha256: str,
    now: datetime,
) -> Confirmation:
    if not path.is_file():
        raise WritebackError("token_invalid", 403)
    record = Confirmation.from_dict(_read_json(path))
    if record.action_id != action_id:
        raise WritebackError("token_invalid", 403)
    if record.used:
        raise WritebackError("token_reused", 403)
    if sha256_hex(token) != record.token_sha256:
        raise WritebackError("token_invalid", 403)
    if _parse_iso(record.expires_at) <= now:
        raise WritebackError("token_expired", 403)
    if record.diff_sha256 != diff_sha256:
        raise WritebackError("token_diff_mismatch", 403)
    if record.policy_sha256 != policy_sha256:
        raise WritebackError("token_diff_mismatch", 403)
    record.used = True
    _write(path, record)
    return record


def _write(path: Path, record: Confirmation) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise WritebackError("token_invalid", 403)
    return raw


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_iso(raw: str) -> datetime:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text).astimezone(UTC)

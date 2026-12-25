"""One typed OpenVault call for the analyst loop steps (dms#639, #648, #649).

Each loop step asks OpenVault for one JSON object that must validate against
a pydantic model. A missing key, a transport error, an unreadable reply, or a
reply that fails the schema raises ``LoopCallError`` with a code, never a
cell. The caller then falls through to today's path.

No model id is ever sent: OpenVault picks by role. Tests bind a fake
transport with ``bind_loop_transport``.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any, TypeVar

from dms_core.ov_chat import JSON_REPLY_BUDGET, output_budget
from pydantic import BaseModel, ValidationError

from dms_executor.qualifier_ai import (
    QualifierCallError,
    _reject_model_keys,
    _unwrap,
    default_transport,
)

Transport = Callable[[dict[str, Any]], Any]
M = TypeVar("M", bound=BaseModel)

_TRANSPORT: ContextVar[Transport | None] = ContextVar("dms_loop_transport", default=None)
_LEDGER: ContextVar[tuple[dict[str, Any], ...]] = ContextVar("dms_loop_ledger", default=())
_MAX_TABLES = 40
_MAX_COLUMNS = 60
#: SILENT-CAPS-01: how many cut column names ``schema_capped`` lists per table.
_CAPPED_SHOWN = 10
# What this turn's ``granted_schema`` kept out of the model's schema. Names only.
_CUT: ContextVar[dict[str, Any] | None] = ContextVar("dms_loop_schema_cut", default=None)


class LoopCallError(RuntimeError):
    """The loop call did not produce a valid object. The message is a code."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def bind_loop_transport(transport: Transport) -> Token[Transport | None]:
    return _TRANSPORT.set(transport)


def reset_loop_transport(token: Token[Transport | None]) -> None:
    _TRANSPORT.reset(token)


def request_body(
    *, role: str, schema_name: str, model: type[BaseModel], system: str, user: dict[str, Any]
) -> dict[str, Any]:
    """OpenVault chat body. Role only, a JSON schema, and no model key."""
    body: dict[str, Any] = {
        "role": role,
        "messages": [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": json.dumps(user, sort_keys=True, separators=(",", ":"), default=str),
            },
        ],
        "schema": schema_name,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "schema": model.model_json_schema()},
        },
    }
    try:
        _reject_model_keys(body)
    except QualifierCallError as exc:
        raise LoopCallError(exc.code) from None
    return body


def structured_call(
    *,
    role: str,
    schema_name: str,
    model: type[M],
    system: str,
    user: dict[str, Any],
    transport: Transport | None = None,
) -> M:
    """Send one body and return the validated object, or raise ``LoopCallError``."""
    body = request_body(
        role=role, schema_name=schema_name, model=model, system=system, user=user
    )
    fn = transport if transport is not None else _TRANSPORT.get()
    try:
        with output_budget(JSON_REPLY_BUDGET):
            payload = fn(body) if fn is not None else default_transport(body)
    except QualifierCallError as exc:
        raise LoopCallError(exc.code) from None
    except Exception:  # noqa: BLE001 -- any transport failure falls through
        raise LoopCallError("loop_transport_error") from None
    _record(schema_name, role, payload)
    try:
        data = _unwrap(payload)
    except (TypeError, ValueError):
        raise LoopCallError("loop_unreadable") from None
    if not isinstance(data, dict):
        raise LoopCallError("loop_unreadable")
    try:
        return model.model_validate(data)
    except ValidationError:
        raise LoopCallError("loop_schema_invalid") from None


def usage_of(payload: Any) -> dict[str, int]:
    """Token counts from an OpenAI-shaped reply, when the transport returns one."""
    usage = payload.get("usage") if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        return {}
    out: dict[str, int] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = usage.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            out[key] = value
    return out


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _record(step: str, role: str, payload: Any) -> None:
    """One ledger line per loop call: OpenVault's own token and cost stamps.

    OpenVault stamps ``tokens_in``, ``tokens_out`` and ``est_cost_usd`` (a
    number, or ``cost_unknown``) on each reply. The model and provider it also
    stamps are never kept.
    """
    stamps = payload if isinstance(payload, dict) else {}
    usage = usage_of(payload)
    tokens_in = _int(stamps.get("tokens_in"))
    tokens_out = _int(stamps.get("tokens_out"))
    if tokens_in is None:
        tokens_in = usage.get("prompt_tokens")
    if tokens_out is None:
        tokens_out = usage.get("completion_tokens")
    cost = stamps.get("est_cost_usd")
    usd = float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None
    line = {
        "step": step,
        "role": role,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "est_usd": usd,
    }
    _LEDGER.set((*_LEDGER.get(), line))


def begin_loop_ledger() -> None:
    """Start of a turn: no loop calls yet, and no schema cut."""
    _LEDGER.set(())
    _CUT.set(None)


def loop_ledger() -> list[dict[str, Any]]:
    """This turn's loop calls, oldest first."""
    return [dict(line) for line in _LEDGER.get()]


def granted_schema(
    warehouse: Path | None, grantable: Iterable[str] | None
) -> list[dict[str, Any]]:
    """Table and column names of the granted tables. Names and types only, no cells."""
    if warehouse is None or grantable is None or not Path(warehouse).is_file():
        return []
    from dms_executor.demo_warehouse import connect_serving

    every = sorted({str(name) for name in grantable if str(name).strip()})
    names = every[:_MAX_TABLES]
    if not names:
        return []
    out: list[dict[str, Any]] = []
    cut_columns: list[dict[str, Any]] = []
    con = connect_serving(Path(warehouse))
    try:
        for name in names:
            quoted = ".".join('"' + part.replace('"', '""') + '"' for part in name.split("."))
            try:
                described = con.execute(f"DESCRIBE {quoted}").fetchall()
            except Exception:  # noqa: BLE001 -- a table that will not describe is left out
                continue
            columns = [
                {"name": str(row[0]), "type": str(row[1]) if len(row) > 1 else ""}
                for row in described[:_MAX_COLUMNS]
                if row
            ]
            rest = [str(row[0]) for row in described[_MAX_COLUMNS:] if row]
            if rest:
                cut_columns.append(
                    {"table": name, "count": len(rest), "first": rest[:_CAPPED_SHOWN]}
                )
            out.append({"table": name, "columns": columns})
    finally:
        con.close()
    _note_cut(every[_MAX_TABLES:], cut_columns)
    return out


def _note_cut(cut_tables: list[str], cut_columns: list[dict[str, Any]]) -> None:
    """Keep this turn's cut. A later call in the same turn replaces it."""
    cut: dict[str, Any] = {}
    if cut_tables:
        cut["tables"] = {"cap": _MAX_TABLES, "count": len(cut_tables), "names": cut_tables}
    if cut_columns:
        cut["columns"] = {"cap": _MAX_COLUMNS, "by_table": cut_columns}
    _CUT.set(cut or None)


def schema_capped() -> dict[str, Any]:
    """SILENT-CAPS-01: what this turn's loop schema left out, or ``{}`` when nothing.

    ``tables`` lists the granted tables past ``_MAX_TABLES`` (by name order);
    ``columns`` lists, per table, the count past ``_MAX_COLUMNS`` and the first
    cut names. Catalog names only, never cell values.
    """
    cut = _CUT.get()
    return json.loads(json.dumps(cut)) if cut else {}


def is_granted(table: str, grantable: Iterable[str] | None) -> bool:
    """True when ``table`` is granted by its full or bare name. None grants are unchecked."""
    if grantable is None:
        return True
    wanted = str(table).strip().casefold()
    bare = wanted.rsplit(".", 1)[-1]
    for name in grantable:
        have = str(name).strip().casefold()
        if have == wanted or have.rsplit(".", 1)[-1] == bare:
            return True
    return False


__all__ = [
    "LoopCallError",
    "begin_loop_ledger",
    "bind_loop_transport",
    "loop_ledger",
    "granted_schema",
    "is_granted",
    "request_body",
    "reset_loop_transport",
    "schema_capped",
    "structured_call",
    "usage_of",
]

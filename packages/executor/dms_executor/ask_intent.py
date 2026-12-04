"""FORECAST-INTENT-01 (dms#639). A model intent verdict replaces the forecast word rules.

Flag ``DMS_AI_INTENT`` (digit 1 only, default off). On, one OpenVault call
(role ``reason``) reads the question with the granted tables' column names and
the newest date stored in each date column (F-TBD-145: "has this period
happened" is judged against the data, not the wall clock), and returns a
typed verdict: ``history``, ``forecast``, ``what_if``, ``diagnose`` or
``vague``, plus measure, grain and horizon. Only ``forecast`` and
``what_if`` take the forecast branch. A missing or failed verdict falls
through to today's word rules, unchanged.

The verdict is cached for the turn, keyed by the question text, so the
envelope check reads it without a second call. Off, nothing here sends or
caches anything.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from dms_executor.loop_call import (
    LoopCallError,
    Transport,
    granted_schema,
    is_granted,
    structured_call,
)

_TEMPORAL = ("DATE", "TIMESTAMP")

INTENT_ENV = "DMS_AI_INTENT"
#: OpenVault ROUTE_ROLES. Moves to ``plan`` once OpenVault routes it (COST-ROUTER-01).
ROLE = "reason"
SCHEMA_NAME = "AskIntentVerdict"
FORWARD_KINDS = frozenset({"forecast", "what_if"})

_SYSTEM = (
    "Classify what a business user is asking for, before any query runs. "
    "You receive the question and the granted tables with their column names. "
    "kind is one of: "
    "history (a figure, list or trend over periods that already happened, "
    "including columns whose names sound forward-looking, such as an expected "
    "or planned date that is stored in the data); "
    "forecast (a value for a period that has not happened yet); "
    "what_if (a value under a change the user proposes, such as a price or volume change); "
    "diagnose (why a figure moved, or what drives it); "
    "vague (no measure or period can be read from the question). "
    "measure is the quantity asked about, in the user's words. "
    "grain is the period size (day, week, month, quarter, year) or null. "
    "horizon is how far ahead a forecast or what_if reaches, in the user's words, or null. "
    "horizon_steps is that reach as a whole number of grain periods, or null. "
    "tables lists the granted tables that would answer it, using names from the schema only. "
    "history_question is, for forecast or what_if, the closest question about past data "
    "that the tables can answer; otherwise null. "
    "why is one short sentence. "
    "Whether a period has happened is judged against latest_dates, the newest "
    "date stored in each date column of the granted tables, never against "
    "today's date: the data may end before today. A period after the newest "
    "date of the columns that record what happened has not happened yet. "
    "Read a numeric date day first: 12/6/2026 is 12 June 2026. "
    "Reply with one JSON object and nothing else."
)

Kind = Literal["history", "forecast", "what_if", "diagnose", "vague"]


class IntentVerdict(BaseModel):
    """The schema sent as ``response_format``."""

    model_config = ConfigDict(extra="ignore")
    kind: Kind
    measure: str | None = None
    grain: str | None = None
    horizon: str | None = None
    horizon_steps: int | None = None
    tables: list[str] = []
    history_question: str | None = None
    why: str | None = None


_CACHE: ContextVar[tuple[str, dict[str, Any] | None] | None] = ContextVar(
    "dms_ask_intent_cache", default=None
)
_SCOPE: ContextVar[tuple[Path | None, tuple[str, ...] | None] | None] = ContextVar(
    "dms_ask_intent_scope", default=None
)


def intent_ai_enabled() -> bool:
    """True only when ``DMS_AI_INTENT`` is the digit 1."""
    return os.environ.get(INTENT_ENV, "0").strip() == "1"


def bind_intent_scope(
    warehouse: Path | None, grantable: Iterable[str] | None
) -> Token[tuple[Path | None, tuple[str, ...] | None] | None]:
    """The lake and grant this turn's verdict reads. Set by the ask gate."""
    granted = None if grantable is None else tuple(str(name) for name in grantable)
    return _SCOPE.set((warehouse, granted))


def reset_intent_scope(token: Token[Any]) -> None:
    _SCOPE.reset(token)


def reset_intent_cache() -> None:
    _CACHE.set(None)


def remember_verdict(question: str, verdict: dict[str, Any]) -> None:
    """Record a verdict the loop already holds. Calls no model.

    FORECAST-TOOL-01: the history question a forecast is fitted on is history
    by construction, so its sub-ask is not classified again.
    """
    _CACHE.set((question or "", dict(verdict)))


def _default_scope() -> tuple[Path | None, tuple[str, ...] | None]:
    bound = _SCOPE.get()
    if bound is not None:
        return bound
    # Demo router: the demo warehouse and the demo grant.
    from dms_executor.demo_warehouse import DEMO_TABLES, warehouse_path

    return warehouse_path(), tuple(DEMO_TABLES)


def latest_dates(
    warehouse: Path | None, schema: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """The newest value of each date and timestamp column in ``schema`` (F-TBD-145).

    The verdict judges "has this period happened" against the data, not the
    wall clock: a lake that ends in July makes August a forecast in December.
    One ``max()`` per column of the granted schema; a column that will not read
    is left out. Dates only, no other cells.
    """
    if warehouse is None or not schema or not Path(warehouse).is_file():
        return []
    from dms_executor.demo_warehouse import connect_serving

    out: list[dict[str, str]] = []
    try:
        con = connect_serving(Path(warehouse))
    except Exception:  # noqa: BLE001 -- an unreadable lake gives no dates
        return []
    try:
        for entry in schema:
            table = str(entry.get("table") or "")
            quoted = ".".join('"' + part.replace('"', '""') + '"' for part in table.split("."))
            for column in entry.get("columns") or []:
                if not str(column.get("type") or "").upper().startswith(_TEMPORAL):
                    continue
                name = str(column.get("name") or "")
                try:
                    row = con.execute(
                        f'SELECT max("{name.replace(chr(34), chr(34) * 2)}") FROM {quoted}'
                    ).fetchone()
                except Exception:  # noqa: BLE001 -- a column that will not read is left out
                    continue
                top = row[0] if row else None
                if top is None:
                    continue
                stamp = top.isoformat() if hasattr(top, "isoformat") else str(top)
                out.append({"table": table, "column": name, "latest": stamp[:10]})
    finally:
        con.close()
    return out


def classify(
    question: str,
    *,
    schema: list[dict[str, Any]],
    transport: Transport | None = None,
    dates: list[dict[str, str]] | None = None,
) -> dict[str, Any] | None:
    """One verdict, or None when the call or the schema check failed."""
    try:
        verdict = structured_call(
            role=ROLE,
            schema_name=SCHEMA_NAME,
            model=IntentVerdict,
            system=_SYSTEM,
            user={"question": question or "", "schema": schema, "latest_dates": dates or []},
            transport=transport,
        )
    except LoopCallError:
        return None
    return verdict.model_dump()


def intent_for(
    question: str,
    *,
    warehouse: Path | None = None,
    grantable: Iterable[str] | None = None,
    transport: Transport | None = None,
) -> dict[str, Any] | None:
    """The turn's verdict for this question. Off returns None and sends nothing."""
    if not intent_ai_enabled():
        return None
    cached = _CACHE.get()
    if cached is not None and cached[0] == (question or ""):
        return cached[1]
    if warehouse is None and grantable is None:
        warehouse, granted = _default_scope()
        grantable = granted
    schema = granted_schema(warehouse, grantable)
    dates = latest_dates(warehouse, schema)
    verdict = classify(question, schema=schema, transport=transport, dates=dates)
    if verdict is not None:
        verdict["ungranted"] = [
            name for name in verdict.get("tables") or [] if not is_granted(name, grantable)
        ]
    _CACHE.set((question or "", verdict))
    return verdict


def cached_verdict(question: str | None) -> dict[str, Any] | None:
    """The cached verdict for this question. Never calls the model."""
    if not intent_ai_enabled():
        return None
    cached = _CACHE.get()
    if cached is None or cached[0] != (question or ""):
        return None
    return cached[1]


def is_forward(verdict: dict[str, Any] | None) -> bool | None:
    """True for forecast and what_if, False for the other kinds, None without a verdict."""
    if not isinstance(verdict, dict):
        return None
    return verdict.get("kind") in FORWARD_KINDS


def model_forward(question: str) -> bool | None:
    """The demo router's forecast decision. None keeps today's word rule."""
    return is_forward(intent_for(question))


def cached_forward(question: str | None) -> bool | None:
    """The envelope check's forecast decision. None keeps today's word rule."""
    return is_forward(cached_verdict(question))


__all__ = [
    "FORWARD_KINDS",
    "INTENT_ENV",
    "IntentVerdict",
    "bind_intent_scope",
    "cached_forward",
    "cached_verdict",
    "classify",
    "intent_ai_enabled",
    "intent_for",
    "is_forward",
    "latest_dates",
    "model_forward",
    "reset_intent_cache",
    "reset_intent_scope",
]

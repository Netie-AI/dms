"""Registered pick kinds: an ask-back button that settles one refusal by a named rewrite.

A refusal family (``value_split:group`` for F-TBD-117) can be settled by the customer,
not by the engine: "merge the spellings" or "keep them as stored". Each answer is a
``PickKind``: a button label, a rewrite of the refused statement, and the line the
served answer states. The pick is served at L2_VALIDATED, never L0 or L1, and the
rewrite runs only after the statement as written has passed every gate.

How a refusal becomes a card:

1. The check that refuses calls ``offer(family, reason, sql, warehouse, dialect)``.
2. ``Executor.offer_reconfirm`` takes the offer for the abstain whose reason it is
   (``take_offer``) and attaches one button per kind of that family
   (``kinds_for``). The clarify store keeps the statement as written, hashed, and the
   kind's name; the client sends ids, never SQL.
3. ``POST /v1/chat/clarify/pick`` runs the statement through
   ``Executor._run_specific_reading``, which gates it as written, lets the kind say
   whether the refusal is the one it settles (``excuses``), then runs ``rewrite``.

Entry point for a new family (F-TBD-116's "all spellings" / "only this spelling"):
``register`` its kinds at import of its module, add that module to ``_PROVIDERS``, and
call ``offer`` where its check refuses.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Rewritten:
    """The statement a pick runs, and the line its answer states (no figure in it)."""

    sql: str
    line: str


#: (statement as written, lake, dialect) -> what to run, or None to refuse the pick.
Rewrite = Callable[[str, Path, "str | None"], "Rewritten | None"]
#: (refusal, statement as written, lake, grantable, dialect) -> True when this kind
#: settles that refusal. Anything it does not settle still refuses the pick.
Excuses = Callable[[str, str, Path, "set[str] | None", "str | None"], bool]


@dataclass(frozen=True)
class PickKind:
    kind: str
    family: str
    label: str
    rewrite: Rewrite
    excuses: Excuses


@dataclass(frozen=True)
class Offer:
    family: str
    reason: str
    sql: str
    warehouse: Path
    dialect: str | None


#: Modules that register kinds when imported. Loaded on first lookup.
_PROVIDERS: tuple[str, ...] = (
    "dms_executor.value_variants",
    "dms_executor.value_split_picks",
)
_KINDS: dict[str, PickKind] = {}
_OFFER: ContextVar[Offer | None] = ContextVar("dms_pick_offer", default=None)


def register(kind: PickKind) -> PickKind:
    """Add ``kind`` (idempotent on re-import). Registration order is button order."""
    _KINDS[kind.kind] = kind
    return kind


def _load() -> None:
    for name in _PROVIDERS:
        importlib.import_module(name)


def kind_of(name: str) -> PickKind | None:
    _load()
    return _KINDS.get(name)


def kinds_for(family: str) -> list[PickKind]:
    _load()
    return [k for k in _KINDS.values() if k.family == family]


def offer(family: str, reason: str, sql: str, warehouse: Path, dialect: str | None) -> None:
    """The check that refused says what the customer could settle. Last one wins."""
    _OFFER.set(Offer(family, reason, sql, Path(warehouse), dialect))


def clear_offer() -> None:
    _OFFER.set(None)


def take_offer(reasons: Iterable[str]) -> Offer | None:
    """The offer made for one of ``reasons`` (the abstain's reason codes), once. A door
    may wrap the refusal (``GEN-01: value_split:...``, ``loop_exhausted:checker:...``),
    so the offer's whole reason, sentence included, must appear in one of them. An offer
    for any other refusal is dropped: None."""
    held = _OFFER.get()
    if held is None:
        return None
    _OFFER.set(None)
    return held if any(held.reason in str(r) for r in reasons if r) else None


__all__ = [
    "Offer",
    "PickKind",
    "Rewritten",
    "clear_offer",
    "kind_of",
    "kinds_for",
    "offer",
    "register",
    "take_offer",
]

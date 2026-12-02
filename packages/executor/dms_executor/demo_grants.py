"""The demo warehouse's Space grants, as data (DR-0002).

``intersect_space_grants``/``resolve_session_acl`` have always been correct and
have never had a production caller, because the facts they intersect live in
``dms.data_sources``/``dms.acl_grants`` in Postgres — which is parked (P-DMS-2)
and holds zero grant rows. Wiring the boundary to Postgres would therefore
refuse 100 percent of asks, which R-0005 forbids.

So the grants are seeded here, behind the same ``SessionStore`` port. The
Postgres-backed store replaces this one without touching the serving path.

Per DR-0002 the *code* here is generic: it reads a seed table and knows nothing
about which columns are sensitive. A real customer's scoping is theirs to set,
so nothing below may grow a rule keyed on a specific table name.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from dms_executor.acl import SourceGrant

logger = logging.getLogger(__name__)

#: Namespace for deriving a stable source id per table name. The demo has no
#: source registry, so ids are derived rather than stored.
_SOURCE_NS = uuid.UUID("6f9619ff-8b86-d011-b42d-00c04fc964ff")

#: Readable from any Space. Reference and operational data that every role needs.
COMPANY_SCOPED: tuple[str, ...] = ("locations", "inventory")

#: The two demo Spaces and the tables each may read, per DR-0002. Company-scoped
#: tables are listed explicitly rather than merged in silently — the grant set a
#: Space actually holds should be readable here without cross-referencing.
DEMO_SPACE_GRANTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "cccccccc-cccc-cccc-cccc-cccccccccccc": (
        "Finance",
        ("locations", "inventory", "transactions", "suppliers"),
    ),
    "dddddddd-dddd-dddd-dddd-dddddddddddd": (
        "Warehouse Ops",
        ("locations", "inventory", "shipments"),
    ),
}

#: Aliases for the string ids the memory store hands the UI. The Postgres seed
#: and the in-process store disagree on Space id format, and a Space that exists
#: under one id and not the other would read as a refusal bug on demo day.
_SPACE_ALIASES: dict[str, str] = {
    "sp_finance": "cccccccc-cccc-cccc-cccc-cccccccccccc",
    "sp_q3_audit": "cccccccc-cccc-cccc-cccc-cccccccccccc",
    "sp_warehouse_ops": "dddddddd-dddd-dddd-dddd-dddddddddddd",
    "sp_margin": "dddddddd-dddd-dddd-dddd-dddddddddddd",
}


def company_default_tables() -> tuple[str, ...]:
    """Every table some Space grants - what "Company (default ACL)" actually means.

    The Space switcher's empty option is labelled "Company (default ACL)"
    (``apps/ui/src/components/TopBar.tsx:53``), so a request with no ``space_id`` is
    asking for the company-wide scope. It is not asking for "no scope", and it was
    being served as though it were: the unscoped read allowlisted every demo table,
    including ``alerts``, which **no** Space grants. Every named Space refused
    ``alerts`` with a 403 while the unnamed read returned its rows (KB attack A-0007).

    A table no Space grants is ungrantable under any scope, named or not. So the
    company default is the union of the Spaces' grants, not the whole warehouse.

    This deliberately does NOT narrow one Space's view to another's - the union is
    wider than any single Space. Under DR-0004 Option A there is no principal, so
    nothing here distinguishes one caller from another; this bounds what the
    *deployment* may read, which is all a scope check can mean without authentication.
    """
    seen: dict[str, None] = dict.fromkeys(COMPANY_SCOPED)
    for _name, tables in DEMO_SPACE_GRANTS.values():
        seen.update(dict.fromkeys(tables))
    return tuple(seen)


def source_id_for(table: str) -> uuid.UUID:
    """Stable id for a table-backed source."""
    return uuid.uuid5(_SOURCE_NS, table)


def canonical_space_id(space_id: str) -> str:
    return _SPACE_ALIASES.get(space_id, space_id)


def space_name(space_id: str) -> str | None:
    entry = DEMO_SPACE_GRANTS.get(canonical_space_id(space_id))
    return entry[0] if entry else None


def ingested_bronze_tables(
    path: Path | None = None,
    *,
    space_id: str | None = None,
) -> tuple[str, ...]:
    """Uploaded tables, from the ingest registry.

    An uploaded bronze table has no ``data_sources`` row and so is not grantable
    by the seeded path at all — which is why grounding a question on your own
    upload used to fall back to the whole demo warehouse. The ingest registry
    already records every table ingest created, so it is the source of truth for
    "exists, was never seeded".
    """
    from dms_executor.bronze import list_bronze_tables

    try:
        if space_id:
            return tuple(t["table"] for t in list_bronze_tables(path=path, space_id=space_id))
        return tuple(t["table"] for t in list_bronze_tables(path=path))
    except Exception as exc:  # noqa: BLE001
        # A warehouse that cannot be read must not silently mean "no uploads are
        # grantable" — that would present as your own file being refused.
        logger.warning("could not list bronze tables for grants: %s", exc)
        return ()


def sql_sourced_labels(
    path: Path | None = None,
    *,
    space_id: str | None = None,
) -> frozenset[str]:
    """Bare and qualified names of SQL-source bronze in this warehouse.

    File uploads are not included. Asking with nothing selected must not open
    every spreadsheet, and it must open a database the Space just ingested.
    """
    from dms_executor.bronze import list_bronze_tables

    try:
        rows = list_bronze_tables(
            path=path,
            space_id=canonical_space_id(space_id) if space_id else None,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not list sql-source tables: %s", exc)
        return frozenset()
    labels: set[str] = set()
    for row in rows:
        if row.get("source_kind") != "sql":
            continue
        label = str(row.get("table") or "")
        if not label:
            continue
        labels.add(label)
        labels.add(label.split(".")[-1])
    return frozenset(labels)


def default_readable_names(granted: list[str], sql_labels: frozenset[str]) -> list[str]:
    """SQL-source grants are the default. Demo tables are the default otherwise."""
    from dms_executor.demo_warehouse import DEMO_TABLES

    sql_readable = [
        t for t in granted if t in sql_labels or t.split(".")[-1] in sql_labels
    ]
    if sql_readable:
        return sql_readable
    demo = set(DEMO_TABLES)
    return [t for t in granted if t in demo or t.split(".")[-1] in demo]


@dataclass(frozen=True)
class DemoSessionStore:
    """``SessionStore`` over the DR-0002 seed, plus whatever has been uploaded."""

    extra_grants: tuple[str, ...] = ()
    #: Read at call time, not construction time — uploads land after startup.
    uploads: Callable[[], tuple[str, ...]] = field(default=ingested_bronze_tables)
    #: Executor warehouse. ``list_space_source_ids`` must not fall back to the
    #: process default when the Executor was pointed at another file.
    warehouse: Path | None = None

    def _uploaded(self) -> tuple[str, ...]:
        return tuple(self.uploads())

    def _tables_for(self, space_id: str) -> tuple[str, ...]:
        entry = DEMO_SPACE_GRANTS.get(canonical_space_id(space_id))
        return entry[1] if entry else ()

    def is_space_member(self, space_id: str, user_id: str) -> bool:
        # The demo has one steward who belongs to every seeded Space. A Space
        # created for a SQL source is a member once its bronze landed; an id
        # with no seed and no bronze is not a Space and must not widen.
        sid = canonical_space_id(space_id)
        if sid in DEMO_SPACE_GRANTS:
            return True
        return bool(ingested_bronze_tables(self.warehouse, space_id=sid))

    def list_space_source_ids(self, space_id: str) -> list[uuid.UUID]:
        sid = canonical_space_id(space_id)
        space_uploads = ingested_bronze_tables(self.warehouse, space_id=sid)
        tables = (*self._tables_for(sid), *self.extra_grants, *space_uploads)
        return [source_id_for(t) for t in tables]

    def list_user_source_grants(self, tenant_id: str, user_id: str) -> list[SourceGrant]:
        seeded = {t for _, tables in DEMO_SPACE_GRANTS.values() for t in tables}
        every = seeded | set(self.extra_grants) | set(self._uploaded())
        return [
            SourceGrant(
                source_id=source_id_for(t),
                kind="sql",
                table_name=t,
                row_predicate="TRUE",
            )
            for t in sorted(every)
        ]

    def default_pool_id(self, tenant_id: str) -> str:
        return "default"

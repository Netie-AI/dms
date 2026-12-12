"""People-aware data map and in-place source registry per Space.

Tracks the people in a Space (name, role, team, location, chat channel),
the data sources each person owns (connected in-place databases and uploaded
files), who may retrieve/query each source, who may gather/collect data from
others, and data requests (requested, received, overdue).

Credentials never leave ``InplaceSourceConfig`` in serialized dicts or reprs.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from threading import RLock
from typing import Any, Literal

from dms_core.control_plane.connect_secrets import value_has_secret_shape

RequestStatus = Literal["requested", "received", "overdue"]

INPLACE_KINDS = frozenset(
    {
        "postgresql",
        "postgres",
        "mysql",
        "mariadb",
        "sqlserver",
        "sqlite",
        "duckdb",
        "gauss",
        "oracle",
    }
)
_DEFAULT_PORTS: dict[str, int] = {
    "postgresql": 5432,
    "postgres": 5432,
    "mysql": 3306,
    "mariadb": 3306,
    "sqlserver": 1433,
    "sqlite": 0,
    "duckdb": 0,
    "gauss": 5432,
    "oracle": 1521,
}
_ALIAS_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_ID_RE = re.compile(r"^[A-Za-z0-9_.:@-]{1,120}$")
_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,127}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

VIRTUAL_MAP_TABLES = (
    "space_people",
    "space_data_sources",
    "space_data_requests",
)


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today_iso() -> str:
    return datetime.now(UTC).date().isoformat()


def _norm_id(value: str | None) -> str:
    return str(value or "").strip()


def _clean_id(value: str, field_name: str) -> str:
    text = _norm_id(value)
    if not text or not _ID_RE.fullmatch(text):
        raise ValueError(f"invalid_{field_name}")
    if value_has_secret_shape(text):
        raise ValueError("secret_shape_rejected")
    return text


def _clean_text(
    value: str, field_name: str, *, allow_empty: bool = False, max_len: int = 400
) -> str:
    text = str(value or "").strip()
    if not text and not allow_empty:
        raise ValueError(f"missing_{field_name}")
    if len(text) > max_len:
        raise ValueError(f"too_long_{field_name}")
    if text and value_has_secret_shape(text):
        raise ValueError("secret_shape_rejected")
    return text


def _clean_tables(tables: Iterable[str] | None) -> tuple[str, ...]:
    if not tables:
        return ()
    out: list[str] = []
    seen: set[str] = set()
    for raw in tables:
        name = str(raw or "").strip()
        if not name:
            continue
        if not _TABLE_RE.fullmatch(name):
            raise ValueError(f"bad_table_name:{name[:40]}")
        key = name.casefold()
        if key not in seen:
            seen.add(key)
            out.append(name)
    return tuple(out)


def _clean_date(raw: str | None) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if not _DATE_RE.fullmatch(text):
        raise ValueError("invalid_due_date")
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("invalid_due_date") from exc
    return text


def effective_request_status(
    status: str,
    due_date: str | None,
    *,
    as_of_date: str | None = None,
) -> RequestStatus:
    """Resolve current request status, marking past-due requests as overdue."""
    norm = str(status or "requested").strip().lower()
    if norm == "received":
        return "received"
    if norm == "overdue":
        return "overdue"
    ref = _clean_date(as_of_date) or _today_iso()
    if due_date and due_date < ref:
        return "overdue"
    return "requested"


@dataclass(frozen=True)
class PersonRecord:
    person_id: str
    space_id: str
    name: str
    job_role: str
    team: str
    location: str
    chat_channel: str = ""
    can_gather: bool = False
    gather_scope: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "person_id": self.person_id,
            "space_id": self.space_id,
            "name": self.name,
            "role": self.job_role,
            "job_role": self.job_role,
            "team": self.team,
            "location": self.location,
            "chat_channel": self.chat_channel,
            "can_gather": self.can_gather,
            "gather_scope": list(self.gather_scope),
        }


@dataclass(frozen=True)
class InplaceSourceConfig:
    """Connection config for a live, read-only query-in-place database source."""

    source_id: str
    space_id: str
    alias: str
    name: str
    kind: str
    host: str = ""
    port: int = 0
    database: str = ""
    user: str = ""
    password: str = field(default="", repr=False)
    cred_ref: str = ""
    tls: bool = False
    tables: tuple[str, ...] = ()
    opener: Callable[[], Any] | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        norm_kind = str(self.kind or "").strip().lower()
        if norm_kind == "postgres":
            object.__setattr__(self, "kind", "postgresql")
            norm_kind = "postgresql"
        if norm_kind not in INPLACE_KINDS:
            raise ValueError(f"unsupported_inplace_kind:{self.kind}")
        alias = str(self.alias or "").strip()
        if not _ALIAS_RE.fullmatch(alias):
            raise ValueError("invalid_alias")
        if self.opener is None:
            if norm_kind in {"sqlite", "duckdb"}:
                if not str(self.database or "").strip() or "#" in str(self.database):
                    raise ValueError("database_path_required")
            elif not str(self.host or "").strip() or not str(self.database or "").strip():
                raise ValueError("host_and_database_required")

    @property
    def resolved_port(self) -> int:
        return int(self.port) if self.port else _DEFAULT_PORTS.get(self.kind, 0)

    @property
    def origin_uri(self) -> str:
        if self.kind in {"sqlite", "duckdb"}:
            clean_db = str(self.database or self.alias).lstrip("/")
            return f"{self.kind}:///{clean_db}"
        host = self.host or "local"
        db = self.database or self.alias
        return f"{self.kind}://{host}:{self.resolved_port}/{db}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "space_id": self.space_id,
            "alias": self.alias,
            "name": self.name,
            "kind": self.kind,
            "host": self.host,
            "port": self.resolved_port,
            "database": self.database,
            "cred_ref": self.cred_ref,
            "tls": self.tls,
            "tables": list(self.tables),
            "origin_uri": self.origin_uri,
            "in_place": True,
            "read_only": True,
        }


@dataclass(frozen=True)
class MappedSourceRecord:
    source_id: str
    space_id: str
    name: str
    kind: str
    owner_person_id: str
    location: str
    tables: tuple[str, ...] = ()
    query_person_ids: tuple[str, ...] = ("*",)
    origin_uri: str = ""
    description: str = ""
    in_place: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "space_id": self.space_id,
            "name": self.name,
            "kind": self.kind,
            "owner_person_id": self.owner_person_id,
            "location": self.location,
            "tables": list(self.tables),
            "query_person_ids": list(self.query_person_ids),
            "origin_uri": self.origin_uri,
            "description": self.description,
            "in_place": self.in_place,
        }


@dataclass(frozen=True)
class DataRequestRecord:
    request_id: str
    space_id: str
    title: str
    description: str
    requested_by_person_id: str
    target_person_id: str
    source_id: str | None = None
    status: RequestStatus = "requested"
    due_date: str | None = None
    requested_at: str = field(default_factory=_utc_now)
    received_at: str | None = None

    def as_dict(self, *, as_of_date: str | None = None) -> dict[str, Any]:
        eff = effective_request_status(self.status, self.due_date, as_of_date=as_of_date)
        return {
            "request_id": self.request_id,
            "space_id": self.space_id,
            "title": self.title,
            "description": self.description,
            "requested_by_person_id": self.requested_by_person_id,
            "target_person_id": self.target_person_id,
            "responsible_person_id": self.target_person_id,
            "source_id": self.source_id,
            "status": eff,
            "recorded_status": self.status,
            "is_pending": eff != "received",
            "due_date": self.due_date,
            "requested_at": self.requested_at,
            "received_at": self.received_at,
        }


class SpaceDataMapStore:
    """Thread-safe per-Space store for people, source ownership/permissions, and data requests."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._people: dict[str, dict[str, PersonRecord]] = {}
        self._inplace: dict[str, dict[str, InplaceSourceConfig]] = {}
        self._sources: dict[str, dict[str, MappedSourceRecord]] = {}
        self._requests: dict[str, dict[str, DataRequestRecord]] = {}

    def reset(self) -> None:
        with self._lock:
            self._people.clear()
            self._inplace.clear()
            self._sources.clear()
            self._requests.clear()

    def has_space_ops(self, space_id: str | None) -> bool:
        sid = _norm_id(space_id)
        if not sid:
            return False
        with self._lock:
            return bool(
                self._people.get(sid)
                or self._inplace.get(sid)
                or self._sources.get(sid)
                or self._requests.get(sid)
            )

    def upsert_person(
        self,
        *,
        space_id: str,
        person_id: str,
        name: str,
        job_role: str,
        team: str,
        location: str,
        chat_channel: str = "",
        can_gather: bool = False,
        gather_scope: Sequence[str] | None = None,
    ) -> PersonRecord:
        sid = _clean_id(space_id, "space_id")
        pid = _clean_id(person_id, "person_id")
        scope_items = tuple(str(s).strip() for s in (gather_scope or ()) if str(s).strip())
        if can_gather and not scope_items:
            scope_items = ("*",)
        rec = PersonRecord(
            person_id=pid,
            space_id=sid,
            name=_clean_text(name, "name", max_len=160),
            job_role=_clean_text(job_role, "job_role", max_len=160),
            team=_clean_text(team, "team", max_len=120),
            location=_clean_text(location, "location", max_len=120),
            chat_channel=_clean_text(chat_channel, "chat_channel", allow_empty=True, max_len=160),
            can_gather=bool(can_gather),
            gather_scope=scope_items,
        )
        with self._lock:
            self._people.setdefault(sid, {})[pid] = rec
        return rec

    def get_person(self, space_id: str, person_id: str | None) -> PersonRecord | None:
        sid = _norm_id(space_id)
        wanted = _norm_id(person_id).casefold()
        if not sid or not wanted:
            return None
        with self._lock:
            bucket = self._people.get(sid, {})
            for pid, rec in bucket.items():
                if pid.casefold() == wanted:
                    return rec
        return None

    def list_people(self, space_id: str) -> list[PersonRecord]:
        sid = _norm_id(space_id)
        with self._lock:
            return list(self._people.get(sid, {}).values())

    def register_inplace_source(
        self,
        cfg: InplaceSourceConfig,
        *,
        owner_person_id: str | None = None,
        query_person_ids: Sequence[str] | None = None,
        location: str | None = None,
        description: str = "",
        exposed_tables: Sequence[str] | None = None,
    ) -> InplaceSourceConfig:
        sid = _clean_id(cfg.space_id, "space_id")
        src_id = _clean_id(cfg.source_id, "source_id")
        with self._lock:
            bucket = self._inplace.setdefault(sid, {})
            for existing_id, existing in bucket.items():
                if existing_id != src_id and existing.alias.casefold() == cfg.alias.casefold():
                    raise ValueError("alias_already_registered")
            bucket[src_id] = cfg
            if owner_person_id:
                owner = self.get_person(sid, owner_person_id)
                loc = str(location or (owner.location if owner else "") or "Headquarters").strip()
                tables_list = list(exposed_tables if exposed_tables is not None else cfg.tables)
                qualified = [t if "." in t else f"{cfg.alias}.{t}" for t in tables_list]
                self.upsert_mapped_source(
                    space_id=sid,
                    source_id=src_id,
                    name=cfg.name,
                    kind=cfg.kind,
                    owner_person_id=owner_person_id,
                    location=loc,
                    tables=qualified,
                    query_person_ids=query_person_ids if query_person_ids is not None else ("*",),
                    origin_uri=cfg.origin_uri,
                    description=description,
                    in_place=True,
                )
        return cfg

    def list_inplace_sources(self, space_id: str) -> list[InplaceSourceConfig]:
        sid = _norm_id(space_id)
        with self._lock:
            return list(self._inplace.get(sid, {}).values())

    def get_inplace_source(self, space_id: str, id_or_alias: str) -> InplaceSourceConfig | None:
        sid = _norm_id(space_id)
        needle = _norm_id(id_or_alias).casefold()
        if not sid or not needle:
            return None
        with self._lock:
            for cfg in self._inplace.get(sid, {}).values():
                if cfg.source_id.casefold() == needle or cfg.alias.casefold() == needle:
                    return cfg
        return None

    def upsert_mapped_source(
        self,
        *,
        space_id: str,
        source_id: str,
        name: str,
        kind: str,
        owner_person_id: str,
        location: str = "",
        tables: Sequence[str] | None = None,
        query_person_ids: Sequence[str] | None = None,
        origin_uri: str = "",
        description: str = "",
        in_place: bool = False,
        include_owner: bool = True,
    ) -> MappedSourceRecord:
        sid = _clean_id(space_id, "space_id")
        src_id = _clean_id(source_id, "source_id")
        owner_id = _clean_id(owner_person_id, "owner_person_id")
        with self._lock:
            owner = self.get_person(sid, owner_id)
            resolved_loc = _clean_text(
                location or (owner.location if owner else "Unspecified"),
                "location",
                max_len=120,
            )
            raw_q = list(query_person_ids) if query_person_ids is not None else ["*"]
            cleaned_q: list[str] = []
            seen_q: set[str] = set()
            for item in raw_q:
                val = str(item or "").strip()
                if not val:
                    continue
                if val != "*":
                    val = _clean_id(val, "query_person_id")
                if val.casefold() not in seen_q:
                    seen_q.add(val.casefold())
                    cleaned_q.append(val)
            if include_owner and "*" not in seen_q and owner_id.casefold() not in seen_q:
                cleaned_q.insert(0, owner_id)
            rec = MappedSourceRecord(
                source_id=src_id,
                space_id=sid,
                name=_clean_text(name, "name", max_len=200),
                kind=_clean_text(kind, "kind", max_len=60).lower(),
                owner_person_id=owner_id,
                location=resolved_loc,
                tables=_clean_tables(tables),
                query_person_ids=tuple(cleaned_q),
                origin_uri=_clean_text(origin_uri, "origin_uri", allow_empty=True, max_len=300),
                description=_clean_text(description, "description", allow_empty=True, max_len=500),
                in_place=bool(in_place or src_id in self._inplace.get(sid, {})),
            )
            self._sources.setdefault(sid, {})[src_id] = rec
        return rec

    def get_mapped_source(self, space_id: str, source_id: str) -> MappedSourceRecord | None:
        sid = _norm_id(space_id)
        needle = _norm_id(source_id).casefold()
        with self._lock:
            for sid_key, rec in self._sources.get(sid, {}).items():
                if sid_key.casefold() == needle:
                    return rec
        return None

    def list_mapped_sources(self, space_id: str) -> list[MappedSourceRecord]:
        sid = _norm_id(space_id)
        with self._lock:
            return list(self._sources.get(sid, {}).values())

    def update_source_tables(self, space_id: str, source_id: str, tables: Sequence[str]) -> None:
        """Sync introspected table names onto a mapped source if present."""
        sid = _norm_id(space_id)
        with self._lock:
            rec = self._sources.get(sid, {}).get(source_id)
            if rec is None:
                return
            merged = _clean_tables([*rec.tables, *tables])
            if merged != rec.tables:
                self._sources[sid][source_id] = MappedSourceRecord(
                    source_id=rec.source_id,
                    space_id=rec.space_id,
                    name=rec.name,
                    kind=rec.kind,
                    owner_person_id=rec.owner_person_id,
                    location=rec.location,
                    tables=merged,
                    query_person_ids=rec.query_person_ids,
                    origin_uri=rec.origin_uri,
                    description=rec.description,
                    in_place=rec.in_place,
                )

    def can_person_query_source(
        self,
        space_id: str,
        source_id: str,
        person_id: str | None,
    ) -> bool:
        """True when ``person_id`` may retrieve/query ``source_id`` in ``space_id``."""
        rec = self.get_mapped_source(space_id, source_id)
        if rec is None:
            # Unmapped legacy or unowned source defaults to Space grant check.
            return True
        allowed = {item.casefold() for item in rec.query_person_ids}
        if "*" in allowed:
            return True
        caller = _norm_id(person_id).casefold()
        if not caller:
            return False
        return caller in allowed

    def can_person_gather(
        self,
        space_id: str,
        requester_id: str | None,
        target_person_id: str | None = None,
    ) -> bool:
        """True when ``requester_id`` may gather/request data from ``target_person_id``."""
        requester = self.get_person(space_id, requester_id)
        if requester is None or not requester.can_gather:
            return False
        scopes = {item.casefold() for item in requester.gather_scope}
        if not scopes or "*" in scopes:
            return True
        if not target_person_id:
            return True
        target = self.get_person(space_id, target_person_id)
        if target is None:
            return _norm_id(target_person_id).casefold() in scopes
        candidates = {
            target.person_id.casefold(),
            target.team.casefold(),
            target.location.casefold(),
        }
        return bool(scopes & candidates)

    def create_data_request(
        self,
        *,
        space_id: str,
        request_id: str,
        title: str,
        requested_by_person_id: str,
        target_person_id: str,
        description: str = "",
        source_id: str | None = None,
        due_date: str | None = None,
        status: RequestStatus = "requested",
        requested_at: str | None = None,
        received_at: str | None = None,
        enforce_gather: bool = True,
    ) -> DataRequestRecord:
        sid = _clean_id(space_id, "space_id")
        req_id = _clean_id(request_id, "request_id")
        requester_id = _clean_id(requested_by_person_id, "requested_by_person_id")
        target_id = _clean_id(target_person_id, "target_person_id")
        if status not in {"requested", "received", "overdue"}:
            raise ValueError("invalid_request_status")
        with self._lock:
            if self.get_person(sid, target_id) is None:
                raise KeyError("target_person_not_found")
            if enforce_gather and not self.can_person_gather(sid, requester_id, target_id):
                raise PermissionError("gather_permission_denied")
            clean_due = _clean_date(due_date)
            rec = DataRequestRecord(
                request_id=req_id,
                space_id=sid,
                title=_clean_text(title, "title", max_len=200),
                description=_clean_text(description, "description", allow_empty=True, max_len=500),
                requested_by_person_id=requester_id,
                target_person_id=target_id,
                source_id=_clean_id(source_id, "source_id") if source_id else None,
                status=status,
                due_date=clean_due,
                requested_at=requested_at or _utc_now(),
                received_at=received_at or (_utc_now() if status == "received" else None),
            )
            self._requests.setdefault(sid, {})[req_id] = rec
        return rec

    def update_data_request(
        self,
        space_id: str,
        request_id: str,
        *,
        status: RequestStatus | None = None,
        source_id: str | None = None,
        received_at: str | None = None,
    ) -> DataRequestRecord:
        sid = _clean_id(space_id, "space_id")
        req_id = _clean_id(request_id, "request_id")
        with self._lock:
            bucket = self._requests.get(sid, {})
            existing = bucket.get(req_id)
            if existing is None:
                raise KeyError("data_request_not_found")
            next_status = status if status is not None else existing.status
            if next_status not in {"requested", "received", "overdue"}:
                raise ValueError("invalid_request_status")
            next_source = _clean_id(source_id, "source_id") if source_id else existing.source_id
            next_received = received_at if received_at is not None else existing.received_at
            if next_status == "received" and not next_received:
                next_received = _utc_now()
            elif next_status != "received" and received_at is None:
                next_received = None
            updated = DataRequestRecord(
                request_id=existing.request_id,
                space_id=existing.space_id,
                title=existing.title,
                description=existing.description,
                requested_by_person_id=existing.requested_by_person_id,
                target_person_id=existing.target_person_id,
                source_id=next_source,
                status=next_status,
                due_date=existing.due_date,
                requested_at=existing.requested_at,
                received_at=next_received,
            )
            bucket[req_id] = updated
        return updated

    def allowed_and_denied_tables(
        self,
        space_id: str,
        caller_person_id: str | None,
    ) -> tuple[set[str], dict[str, dict[str, Any]]]:
        """Classify mapped source tables into allowed vs denied for ``caller_person_id``."""
        sid = _norm_id(space_id)
        allowed: set[str] = set()
        denied: dict[str, dict[str, Any]] = {}
        allowed_bare: set[str] = set()
        denied_bare_candidates: dict[str, dict[str, Any]] = {}
        with self._lock:
            for src in self._sources.get(sid, {}).values():
                ok = self.can_person_query_source(sid, src.source_id, caller_person_id)
                owner = self.get_person(sid, src.owner_person_id)
                info = {
                    "source_id": src.source_id,
                    "source_name": src.name,
                    "kind": src.kind,
                    "location": src.location,
                    "owner_person_id": src.owner_person_id,
                    "owner_name": owner.name if owner else src.owner_person_id,
                    "owner_role": owner.job_role if owner else "",
                    "owner_team": owner.team if owner else "",
                    "owner_chat_channel": owner.chat_channel if owner else "",
                }
                for tbl in src.tables:
                    low = tbl.casefold()
                    bare = low.split(".")[-1]
                    if ok:
                        allowed.add(low)
                        allowed_bare.add(bare)
                    else:
                        denied[low] = info
                        denied_bare_candidates.setdefault(bare, info)
            for bare, info in denied_bare_candidates.items():
                if bare not in allowed_bare:
                    denied[bare] = info
        return allowed, denied

    def source_owner_for_table(self, space_id: str, table_name: str) -> dict[str, Any] | None:
        """Return mapped source + owner metadata for a SQL table name, if registered."""
        sid = _norm_id(space_id)
        low = str(table_name or "").strip().casefold()
        bare = low.split(".")[-1]
        if not sid or not low:
            return None
        with self._lock:
            for src in self._sources.get(sid, {}).values():
                tables_low = {t.casefold() for t in src.tables}
                tables_bare = {t.casefold().split(".")[-1] for t in src.tables}
                if low in tables_low or bare in tables_bare:
                    owner = self.get_person(sid, src.owner_person_id)
                    return {
                        "source_id": src.source_id,
                        "source_name": src.name,
                        "kind": src.kind,
                        "location": src.location,
                        "origin_uri": src.origin_uri,
                        "in_place": src.in_place,
                        "owner_person_id": src.owner_person_id,
                        "owner_name": owner.name if owner else src.owner_person_id,
                        "owner_role": owner.job_role if owner else "",
                        "owner_team": owner.team if owner else "",
                        "owner_chat_channel": owner.chat_channel if owner else "",
                    }
        return None

    def space_people_map_snapshot(
        self,
        space_id: str,
        *,
        caller_person_id: str | None = None,
        as_of_date: str | None = None,
    ) -> dict[str, Any]:
        """Full people-aware data map snapshot and SQL-ready virtual table rows."""
        sid = _norm_id(space_id)
        ref_date = _clean_date(as_of_date) or _today_iso()
        with self._lock:
            people = list(self._people.get(sid, {}).values())
            sources = list(self._sources.get(sid, {}).values())
            inplace = list(self._inplace.get(sid, {}).values())
            requests = list(self._requests.get(sid, {}).values())

            by_person = {p.person_id.casefold(): p for p in people}
            caller_rec = self.get_person(sid, caller_person_id)
            caller_id = _norm_id(caller_person_id)

            sources_out: list[dict[str, Any]] = []
            virtual_sources: list[dict[str, Any]] = []
            owned_by: dict[str, list[dict[str, Any]]] = {}
            queryable_by_caller: list[str] = []

            for src in sources:
                owner = by_person.get(src.owner_person_id.casefold())
                can_query = self.can_person_query_source(sid, src.source_id, caller_id)
                if can_query:
                    queryable_by_caller.append(src.source_id)
                if "*" in src.query_person_ids:
                    q_names = ["All Space members"]
                else:
                    q_names = [
                        by_person[qid.casefold()].name if qid.casefold() in by_person else qid
                        for qid in src.query_person_ids
                    ]
                entry = {
                    **src.as_dict(),
                    "owner_name": owner.name if owner else src.owner_person_id,
                    "owner_role": owner.job_role if owner else "",
                    "owner_team": owner.team if owner else "",
                    "owner_chat_channel": owner.chat_channel if owner else "",
                    "can_caller_query": can_query,
                    "query_people_names": q_names,
                }
                sources_out.append(entry)
                owned_by.setdefault(src.owner_person_id.casefold(), []).append(
                    {
                        "source_id": src.source_id,
                        "name": src.name,
                        "kind": src.kind,
                        "in_place": src.in_place,
                    }
                )
                virtual_sources.append(
                    {
                        "source_id": src.source_id,
                        "source_name": src.name,
                        "kind": src.kind,
                        "location": src.location,
                        "in_place": src.in_place,
                        "owner_person_id": src.owner_person_id,
                        "owner_name": owner.name if owner else src.owner_person_id,
                        "owner_role": owner.job_role if owner else "",
                        "owner_team": owner.team if owner else "",
                        "owner_chat_channel": owner.chat_channel if owner else "",
                        "tables_csv": ", ".join(src.tables),
                        "origin_uri": src.origin_uri,
                        "can_caller_query": can_query,
                        "allowed_query_people": ", ".join(q_names),
                        "description": src.description,
                    }
                )

            requests_out: list[dict[str, Any]] = []
            pending_senders: list[dict[str, Any]] = []
            virtual_requests: list[dict[str, Any]] = []
            pending_by_person: dict[str, int] = {}

            for req in requests:
                raw_dict = req.as_dict(as_of_date=ref_date)
                eff = raw_dict["status"]
                requester = by_person.get(req.requested_by_person_id.casefold())
                responsible = by_person.get(req.target_person_id.casefold())
                days_overdue = 0
                if eff == "overdue" and req.due_date:
                    try:
                        delta = date.fromisoformat(ref_date) - date.fromisoformat(req.due_date)
                        days_overdue = max(0, delta.days)
                    except ValueError:
                        days_overdue = 0
                enriched = {
                    **raw_dict,
                    "days_overdue": days_overdue,
                    "requested_by_name": requester.name
                    if requester
                    else req.requested_by_person_id,
                    "requested_by_role": requester.job_role if requester else "",
                    "responsible_name": responsible.name if responsible else req.target_person_id,
                    "responsible_role": responsible.job_role if responsible else "",
                    "responsible_team": responsible.team if responsible else "",
                    "responsible_location": responsible.location if responsible else "",
                    "responsible_chat_channel": responsible.chat_channel if responsible else "",
                }
                requests_out.append(enriched)
                if eff != "received":
                    pending_by_person[req.target_person_id.casefold()] = (
                        pending_by_person.get(req.target_person_id.casefold(), 0) + 1
                    )
                    pending_senders.append(
                        {
                            "request_id": req.request_id,
                            "request_label": req.title,
                            "status": eff,
                            "due_date": req.due_date,
                            "days_overdue": days_overdue,
                            "responsible_person_id": req.target_person_id,
                            "responsible_name": enriched["responsible_name"],
                            "responsible_role": enriched["responsible_role"],
                            "responsible_team": enriched["responsible_team"],
                            "responsible_location": enriched["responsible_location"],
                            "responsible_chat_channel": enriched["responsible_chat_channel"],
                            "requested_by_person_id": req.requested_by_person_id,
                            "requested_by_name": enriched["requested_by_name"],
                        }
                    )
                virtual_requests.append(
                    {
                        "request_id": req.request_id,
                        "request_label": req.title,
                        "request_detail": req.description,
                        "status": eff,
                        "is_pending": eff != "received",
                        "due_date": req.due_date or "",
                        "days_overdue": days_overdue,
                        "responsible_person_id": req.target_person_id,
                        "responsible_name": enriched["responsible_name"],
                        "responsible_role": enriched["responsible_role"],
                        "responsible_team": enriched["responsible_team"],
                        "responsible_location": enriched["responsible_location"],
                        "responsible_chat_channel": enriched["responsible_chat_channel"],
                        "requested_by_person_id": req.requested_by_person_id,
                        "requested_by_name": enriched["requested_by_name"],
                        "source_id": req.source_id or "",
                        "requested_at": req.requested_at,
                        "received_at": req.received_at or "",
                    }
                )

            people_out: list[dict[str, Any]] = []
            virtual_people: list[dict[str, Any]] = []
            for p in people:
                owned = owned_by.get(p.person_id.casefold(), [])
                queryable = [
                    s.source_id
                    for s in sources
                    if self.can_person_query_source(sid, s.source_id, p.person_id)
                ]
                pending_n = pending_by_person.get(p.person_id.casefold(), 0)
                people_out.append(
                    {
                        **p.as_dict(),
                        "owned_sources": owned,
                        "queryable_source_ids": queryable,
                        "pending_requests_count": pending_n,
                    }
                )
                virtual_people.append(
                    {
                        "person_id": p.person_id,
                        "person_name": p.name,
                        "job_role": p.job_role,
                        "team": p.team,
                        "location": p.location,
                        "chat_channel": p.chat_channel,
                        "can_gather": p.can_gather,
                        "gather_scope": ", ".join(p.gather_scope),
                        "owned_sources_count": len(owned),
                        "owned_sources_csv": ", ".join(item["name"] for item in owned),
                        "pending_requests_count": pending_n,
                    }
                )

            return {
                "space_id": sid,
                "as_of_date": ref_date,
                "caller": {
                    "person_id": caller_id or None,
                    "registered": caller_rec is not None,
                    "name": caller_rec.name if caller_rec else None,
                    "role": caller_rec.job_role if caller_rec else None,
                    "team": caller_rec.team if caller_rec else None,
                    "location": caller_rec.location if caller_rec else None,
                    "can_gather": caller_rec.can_gather if caller_rec else False,
                    "queryable_source_ids": queryable_by_caller,
                },
                "counts": {
                    "people": len(people_out),
                    "sources": len(sources_out),
                    "inplace_sources": len(inplace),
                    "requests_total": len(requests_out),
                    "requests_pending": len(pending_senders),
                    "requests_overdue": sum(1 for r in pending_senders if r["status"] == "overdue"),
                },
                "people": people_out,
                "sources": sources_out,
                "inplace_sources": [cfg.as_dict() for cfg in inplace],
                "data_requests": requests_out,
                "pending_senders": pending_senders,
                "virtual_tables": {
                    "space_people": virtual_people,
                    "space_data_sources": virtual_sources,
                    "space_data_requests": virtual_requests,
                },
            }


_STORE = SpaceDataMapStore()
_CALLER: ContextVar[str | None] = ContextVar("dms_space_map_caller", default=None)


def bind_caller(person_id: str | None) -> Token[str | None]:
    clean = _norm_id(person_id)
    return _CALLER.set(clean or None)


def reset_caller(token: Token[str | None]) -> None:
    _CALLER.reset(token)


def current_caller() -> str | None:
    return _CALLER.get()


def space_map_store() -> SpaceDataMapStore:
    return _STORE


def reset_space_maps() -> None:
    _STORE.reset()

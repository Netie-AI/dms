"""Connect a source to a Space, in plain words. ``DMS_SOURCES_PAGE``, off until the digit 1.

Off, ``app.py`` does not mount this router. On, the steps are: test an address with a
read-only login, choose tables, choose live or a daily copy. A login that works is put
in OpenVault and only its reference comes back; the password is in the test request and
nowhere else, and no route returns it.

Every write asks the compliance gate first, and names the signed-in person or the
deployment, never a person the request names (DR-0004).
"""

from __future__ import annotations

import json
import logging
import re
import threading
from typing import Annotated, Any, Literal
from uuid import uuid4

from cortex_client import compliance_gate
from dms_core.people_map import InplaceSourceConfig, space_map_store
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from dms_api.connect_auth import connect_actor, require_connect_caller
from dms_api.deps import AskServiceDep, CortexDep, SettingsDep, SpaceStoreDep
from dms_api.gatekeeping import enforce
from dms_api.wiring import lake_path, source_book, source_login, store_source_login

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/spaces/{space_id}/connected-sources", tags=["sources"])

#: How often the daily copies are looked at. Which ones are due is ``source_book.due``.
CHECK_EVERY_S = 600.0
_HOST = re.compile(r"^[A-Za-z0-9._:\[\]-]{1,253}$")

Kind = Literal["postgresql", "mysql", "sqlserver", "s3", "azure_blob"]
Line = Literal["verified", "encrypted", "off"]


def enabled() -> bool:
    return source_book().enabled()


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Place(_Body):
    kind: Kind
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(default=0, ge=0, le=65535)
    database: str = Field(min_length=1, max_length=600)
    line: Line = "verified"


class TestIn(Place):
    user: str = Field(default="", max_length=256)
    password: SecretStr = SecretStr("")
    #: A login already kept: test again without typing it again.
    login: str = Field(default="", max_length=130)


class ConnectIn(Place):
    name: str = Field(min_length=1, max_length=80)
    login: str = Field(min_length=1, max_length=130)
    tables: list[str] = Field(min_length=1, max_length=2000)
    mode: Literal["live", "daily"]


class ChangeIn(_Body):
    tables: list[str] | None = Field(default=None, min_length=1, max_length=2000)
    mode: Literal["live", "daily"] | None = None


class LoginIn(_Body):
    """Empty: look again with the login that is kept. Filled: try it, then keep it."""

    user: str = Field(default="", max_length=256)
    password: SecretStr = SecretStr("")


def _ready(store: Any, space_id: str, authorization: str | None) -> None:
    require_connect_caller(authorization)
    if store.get(space_id) is None:
        raise HTTPException(status_code=404, detail="space_not_found")


def _steward(settings: Any) -> None:
    """Connecting data to a Space is a steward's act, as granting a table is."""
    if str(settings.dms_actor_role or "") not in {"steward", "admin"}:
        raise HTTPException(status_code=403, detail="steward_grant_required")


def _held(space_id: str, source_id: str) -> InplaceSourceConfig:
    cfg = space_map_store().get_inplace_source(space_id, source_id)
    if cfg is None or cfg.source_id != source_id or not cfg.settings:
        raise HTTPException(status_code=404, detail="source_not_found")
    return cfg


def _place(body: Place) -> None:
    if _HOST.fullmatch(body.host.strip()) is None:
        raise HTTPException(status_code=400, detail="bad_address")


def _shown(cfg: InplaceSourceConfig) -> dict[str, Any]:
    """One source for the page. No login and no reference to one."""
    book = source_book()
    held = cfg.settings
    label = next((k["label"] for k in book.KINDS if k["kind"] == cfg.kind), cfg.kind)
    copied = {str(c["name"]): c for c in held.get("copied") or []}
    wrong = held.get("last_error")
    return {
        "source_id": cfg.source_id,
        "name": cfg.name,
        "kind": cfg.kind,
        "label": label,
        "address": f"{cfg.host}:{cfg.resolved_port or ''}".rstrip(":") + f"/{cfg.database}",
        "line": book.line(cfg),
        "mode": cfg.mode,
        "tables": [
            {
                "name": name,
                "rows": copied[name]["rows"] if name in copied else None,
                "cut": bool(copied[name]["cut"]) if name in copied else False,
            }
            for name in cfg.tables
        ],
        "last_read_at": held.get("last_read_at"),
        "copying": bool(cfg.source_id in _RUNNING),
        "missing": list(held.get("missing") or []),
        "problem": {**book.problem(str(wrong)), "at": held.get("last_error_at")} if wrong else None,
    }


@router.get("")
def list_sources(
    space_id: str,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    _ready(store, space_id, authorization)
    action = "sources.list"
    decision = compliance_gate(
        action=action,
        actor=connect_actor(settings),
        metadata={"task_id": action, "space_id": space_id},
        client=cortex,
    )
    enforce(decision, mutation=False)
    held = [c for c in space_map_store().list_inplace_sources(space_id) if c.settings]
    return {"kinds": source_book().kinds(), "sources": [_shown(c) for c in held]}


@router.post("/test")
def test_source(
    space_id: str,
    body: TestIn,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
    ask: AskServiceDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """Try the address and the login. A login that works is kept in OpenVault."""
    _ready(store, space_id, authorization)
    _steward(settings)
    _place(body)
    decision = compliance_gate(
        action="sources.test",
        actor=connect_actor(settings),
        metadata={
            "task_id": "sources.test",
            "space_id": space_id,
            "kind": body.kind,
        },
        client=cortex,
    )
    enforce(decision)
    book = source_book()
    password = body.password.get_secret_value()
    user, login = body.user.strip(), body.login.strip()
    try:
        if login:
            try:
                user, password = source_login(ask)(login)
            except Exception:  # noqa: BLE001 - the vault's own text is not shown
                raise book.SourceProblem("vault") from None
        seen = book.look(
            kind=body.kind,
            host=body.host.strip(),
            port=body.port,
            database=body.database.strip(),
            user=user,
            password=password,
            tls=body.line,
        )
        if not login:
            login = store_source_login(ask, user, password)
    except book.SourceProblem as exc:
        return {"ok": False, "problem": exc.as_dict()}
    finally:
        user = password = ""
    return {"ok": True, "login": login, **seen}


@router.post("", status_code=201)
def connect_source(
    space_id: str,
    body: ConnectIn,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
    ask: AskServiceDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    _ready(store, space_id, authorization)
    _steward(settings)
    _place(body)
    actor = str(connect_actor(settings))
    decision = compliance_gate(
        action="sources.connect",
        actor=actor,
        metadata={
            "task_id": "sources.connect",
            "space_id": space_id,
            "kind": body.kind,
            "mode": body.mode,
            "tables": len(body.tables),
        },
        client=cortex,
    )
    enforce(decision)
    alias = _alias(space_id, body.name)
    try:
        cfg = InplaceSourceConfig(
            source_id=f"src_{uuid4().hex[:12]}",
            space_id=space_id,
            alias=alias,
            name=body.name.strip(),
            kind=body.kind,
            host=body.host.strip(),
            port=body.port,
            database=body.database.strip(),
            cred_ref=body.login.strip(),
            tls=body.line != "off",
            tables=tuple(dict.fromkeys(body.tables)),
            settings={"mode": body.mode, "tls": body.line, "connected_by": actor},
        )
        space_map_store().register_inplace_source(cfg)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if body.mode == "daily":
        _copy_soon(ask, cfg)
    return {"source": _shown(_held(space_id, cfg.source_id))}


@router.post("/{source_id}/copy", status_code=202)
def copy_now(
    space_id: str,
    source_id: str,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
    ask: AskServiceDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    _ready(store, space_id, authorization)
    _steward(settings)
    cfg = _held(space_id, source_id)
    if cfg.mode != "daily":
        raise HTTPException(status_code=409, detail="source_is_live")
    decision = compliance_gate(
        action="sources.copy",
        actor=connect_actor(settings),
        metadata={
            "task_id": "sources.copy",
            "space_id": space_id,
            "source_id": source_id,
        },
        client=cortex,
    )
    enforce(decision)
    _copy_soon(ask, cfg)
    return {"source": _shown(_held(space_id, source_id))}


@router.post("/{source_id}/look")
def look_again(
    space_id: str,
    source_id: str,
    body: LoginIn,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
    ask: AskServiceDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """The tables as they are now, to choose again. With a login: the password was
    changed at the source, and the new one replaces the old when it works."""
    _ready(store, space_id, authorization)
    _steward(settings)
    cfg = _held(space_id, source_id)
    decision = compliance_gate(
        action="sources.look",
        actor=connect_actor(settings),
        metadata={
            "task_id": "sources.look",
            "space_id": space_id,
            "source_id": source_id,
        },
        client=cortex,
    )
    enforce(decision)
    book, maps = source_book(), space_map_store()
    user, password = body.user.strip(), body.password.get_secret_value()
    fresh = bool(user or password)
    try:
        if not fresh:
            try:
                user, password = source_login(ask)(cfg.cred_ref)
            except Exception:  # noqa: BLE001 - the vault's own text is not shown
                raise book.SourceProblem("vault") from None
        seen = book.look(
            kind=cfg.kind,
            host=cfg.host,
            port=cfg.port,
            database=cfg.database,
            user=user,
            password=password,
            tls=book.line(cfg),
        )
        if fresh:
            login = store_source_login(ask, user, password)
            maps.change_inplace(space_id, source_id, cred_ref=login)
    except book.SourceProblem as exc:
        return {"ok": False, "problem": exc.as_dict()}
    finally:
        user = password = ""
    maps.change_inplace(space_id, source_id, last_error=None, last_error_at=None, last_try_at=None)
    book.forget_schema(cfg)
    return {"ok": True, "login": "", **seen}


@router.patch("/{source_id}")
def change_source(
    space_id: str,
    source_id: str,
    body: ChangeIn,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
    ask: AskServiceDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """Other tables, or the other way of reading. An unticked table is gone at once."""
    _ready(store, space_id, authorization)
    _steward(settings)
    cfg = _held(space_id, source_id)
    decision = compliance_gate(
        action="sources.change",
        actor=connect_actor(settings),
        metadata={
            "task_id": "sources.change",
            "space_id": space_id,
            "source_id": source_id,
        },
        client=cortex,
    )
    enforce(decision)
    book, maps = source_book(), space_map_store()
    tables = tuple(dict.fromkeys(body.tables)) if body.tables is not None else cfg.tables
    mode = body.mode or cfg.mode
    fresh = maps.change_inplace(space_id, source_id, tables=tables, mode=mode)
    assert fresh is not None
    book.forget_schema(fresh)
    dropped = [str(c["name"]) for c in cfg.settings.get("copied") or []]
    if mode == "daily":
        dropped = [n for n in dropped if n not in tables]
    book.drop_copies(fresh, dropped, path=lake_path(ask))
    if mode == "daily" and (cfg.mode != "daily" or set(tables) - set(cfg.tables)):
        _copy_soon(ask, fresh)
    return {"source": _shown(_held(space_id, source_id))}


@router.delete("/{source_id}")
def disconnect_source(
    space_id: str,
    source_id: str,
    store: SpaceStoreDep,
    cortex: CortexDep,
    settings: SettingsDep,
    ask: AskServiceDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """Stop reading it and take its copies out of the lake. The source itself and the
    login in OpenVault are left as they are."""
    _ready(store, space_id, authorization)
    _steward(settings)
    cfg = _held(space_id, source_id)
    decision = compliance_gate(
        action="sources.disconnect",
        actor=connect_actor(settings),
        metadata={
            "task_id": "sources.disconnect",
            "space_id": space_id,
            "source_id": source_id,
        },
        client=cortex,
    )
    enforce(decision)
    book = source_book()
    names = [str(c["name"]) for c in cfg.settings.get("copied") or []]
    dropped = book.drop_copies(cfg, names, path=lake_path(ask))
    space_map_store().forget_inplace(space_id, source_id)
    book.forget_schema(cfg)
    return {"disconnected": source_id, "copies_removed": dropped}


def _alias(space_id: str, name: str) -> str:
    """The word a question uses for the source: ``Company books`` is ``company_books``."""
    word = re.sub(r"[^0-9a-z]+", "_", name.lower()).strip("_") or "source"
    word = word if word[0].isalpha() else f"s_{word}"
    word, n, fresh = word[:40], 2, word[:40]
    taken = {c.alias.casefold() for c in space_map_store().list_inplace_sources(space_id)}
    while fresh in taken or fresh in {"main", "bronze", "silver", "gold", "dim", "quarantine"}:
        fresh, n = f"{word}_{n}", n + 1
    return fresh


# ---------------------------------------------------------------- the daily copy
_RUNNING: set[str] = set()


def _copy_soon(ask: Any, cfg: InplaceSourceConfig) -> None:
    """Copy in the background. The page asks again and shows when it is done."""
    if cfg.source_id in _RUNNING:
        return
    _RUNNING.add(cfg.source_id)

    def _run() -> None:
        try:
            source_book().copy_source(cfg, login=source_login(ask), path=lake_path(ask))
        except Exception as exc:  # noqa: BLE001 - the outcome is on the source, by code
            logger.warning("copy of %s: %s", cfg.source_id, getattr(exc, "code", "error"))
        finally:
            _RUNNING.discard(cfg.source_id)

    threading.Thread(target=_run, name=f"dms-copy-{cfg.source_id}", daemon=True).start()


def start_daily(app: Any, settings: Any) -> threading.Event:
    """Look every ten minutes for copies that are due. Set the event to stop."""
    stop = threading.Event()

    def _allowed(cfg: InplaceSourceConfig) -> bool:
        decision = compliance_gate(
            action="sources.daily_copy",
            actor=settings.dms_actor_user_id,
            metadata={
                "task_id": "sources.daily_copy",
                "space_id": cfg.space_id,
                "source_id": cfg.source_id,
            },
            client=app.state.cortex,
        )
        try:
            enforce(decision)
        except HTTPException:
            return False
        return True

    def _run() -> None:
        while not stop.wait(CHECK_EVERY_S):
            try:
                ask = app.state.ask_service
                done = source_book().copy_due(
                    login=source_login(ask), allowed=_allowed, path=lake_path(ask)
                )
                if done:
                    logger.info("daily copies: %s", json.dumps(done))
            except Exception as exc:  # noqa: BLE001 - the next round tries again
                logger.warning("daily copies stopped: %s", type(exc).__name__)

    threading.Thread(target=_run, name="dms-daily-copies", daemon=True).start()
    return stop

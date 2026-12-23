# ruff: noqa: F811 - fixtures imported by name, as pytest wants them
"""The connect page's routes: test, choose, ask, daily copy, change, disconnect.

The vault is a small HTTP server with OpenVault's two routes (``POST /api/keys`` and
``GET /api/keys/{id}/secret``) and its checks. SQLite and moto stand in where no
server is needed; the end-to-end cases run on the real PostgreSQL and MariaDB of
``test_sources_live`` when those are set. The model is a scripted double.
"""

from __future__ import annotations

import http.server
import json
import logging
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from cortex_client.gate import ComplianceDecision
from dms_core.people_map import InplaceSourceConfig, space_map_store
from dms_executor import db_connector
from dms_executor import source_book as book
from fastapi.testclient import TestClient
from fixtures import trading_seed as seed
from test_object_sources import Bucket, _csv, bucket, s3_client  # noqa: F401
from test_sources_live import RO_PW, WRONG_PW, Engine, engine  # noqa: F401
from test_trading_company_ops import (  # noqa: F401
    _clean_state,
    _list_quantities_reply,
    _LoopbackShim,
    _return_answer_reply,
    _tool_call_reply,
    rig,
    shim,
)


class _Vault:
    def __init__(self) -> None:
        self.kept: dict[str, dict[str, Any]] = {}
        self.down = False
        outer = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a: Any) -> None:
                return

            def _say(self, code: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if outer.down or self.path != "/api/keys":
                    return self._say(403, {"detail": "vault is sealed"})
                assert set(body) == {"label", "provider", "role", "custody", "secret"}
                key = uuid4().hex
                outer.kept[key] = body
                shown = {k: v for k, v in body.items() if k != "secret"}
                return self._say(200, {"id": key, **shown})

            def do_GET(self) -> None:  # noqa: N802
                key = self.path.split("/")[3]
                if outer.down or self.headers.get("X-OpenVault-Reveal") != "intentional":
                    return self._say(403, {"detail": "no"})
                if key not in outer.kept:
                    return self._say(404, {"detail": "key not found"})
                return self._say(200, {"id": key, "secret": outer.kept[key]["secret"]})

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._srv.shutdown()


class _Gate:
    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []
        self.refuse: set[str] = set()

    def __call__(self, *, action: str, actor: str, **_: Any) -> ComplianceDecision:
        self.seen.append((action, actor))
        ok = action not in self.refuse
        return ComplianceDecision(allowed=ok, reason="test", action=action)


class Page:
    def __init__(self, client: TestClient, space_id: str, vault: _Vault, gate: _Gate, lake: Path):
        self.client, self.space_id, self.vault, self.gate, self.lake = (
            client,
            space_id,
            vault,
            gate,
            lake,
        )
        self.at = f"/v1/spaces/{space_id}/connected-sources"

    def test(self, place: dict[str, Any], **login: Any) -> dict[str, Any]:
        res = self.client.post(f"{self.at}/test", json={**place, **login})
        assert res.status_code == 200, res.text
        return dict(res.json())

    def connect(
        self,
        place: dict[str, Any],
        login: str,
        tables: list[str],
        mode: str,
        name: str = "Company books",
    ) -> dict[str, Any]:
        res = self.client.post(
            self.at, json={**place, "login": login, "tables": tables, "mode": mode, "name": name}
        )
        assert res.status_code == 201, res.text
        return dict(res.json()["source"])

    def one(self, source_id: str) -> dict[str, Any]:
        held = self.client.get(self.at).json()["sources"]
        return next(s for s in held if s["source_id"] == source_id)

    def settled(self, source_id: str) -> dict[str, Any]:
        until = time.monotonic() + 90
        while time.monotonic() < until:
            seen = self.one(source_id)
            if not seen["copying"] and (seen["last_read_at"] or seen["problem"]):
                return seen
            time.sleep(0.1)
        raise AssertionError("the copy did not finish")

    def ask(self, question: str) -> dict[str, Any]:
        body = {"question": question, "space_id": self.space_id, "session_id": "s"}
        res = self.client.post("/v1/chat/ask", json=body)
        assert res.status_code == 200, res.text
        return dict(res.json())


@pytest.fixture
def page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, request: pytest.FixtureRequest
) -> Iterator[Page]:
    monkeypatch.setenv(book.FLAG, "1")
    made = request.getfixturevalue("rig")
    import dms_api.routes.sources as routes

    vault, gate = _Vault(), _Gate()
    monkeypatch.setattr(routes, "compliance_gate", gate)
    made.client.app.state.ask_service._minter.openvault_url = vault.url
    space = made.client.post("/v1/spaces", json={"name": f"Books {uuid4().hex[:6]}"})
    yield Page(made.client, str(space.json()["space"]["id"]), vault, gate, made.lake)
    vault.close()


def _place(eng: Engine, **over: Any) -> dict[str, Any]:  # noqa: F811
    return {
        "kind": eng.kind,
        "host": eng.host,
        "port": eng.port,
        "database": eng.database,
        "line": "encrypted",
        **over,
    }


#: One product's lines. The whole table comes to more digits than a figure in JSON holds,
#: and an answer over that is refused, not rounded.
ONE = " WHERE sku = 'SKU-00007'"


def _total(
    page: Page, shim: _LoopbackShim, table: str, want: Decimal, only: str = ONE
) -> dict[str, Any]:  # noqa: F811
    shim.set_script(
        [
            _tool_call_reply("run_sql", {"sql": f"SELECT SUM(amount) AS t FROM {table}{only}"}),
            _return_answer_reply("Lines come to {f1}.", [float(want)]),
            _list_quantities_reply([float(want)]),
        ]
    )
    return page.ask("What do the order lines come to?")


# ---------------------------------------------------------------- real servers
def test_connect_live_then_ask_after_a_restart(
    page: Page,
    engine: Engine,
    shim: _LoopbackShim,
    caplog: pytest.LogCaptureFixture,  # noqa: F811
) -> None:
    caplog.set_level(logging.DEBUG)
    home = engine.database if engine.my else "public"
    seen = page.test(_place(engine), user=engine.user, password=RO_PW)
    assert seen["ok"] is True, seen
    rows = {t["name"]: t["rows"] for t in seen["tables"]}
    for name, *_rest in seed.TABLES:
        assert (
            rows[f"{home}.{name}"] == engine.truth(f"SELECT COUNT(*) FROM {engine.q(name)}")[0][0]
        )
    assert seen["line"] == "unverified"
    # Kept in the vault, marked as nobody's model key, and never sent back.
    (kept,) = page.vault.kept.values()
    assert json.loads(kept["secret"]) == {"user": engine.user, "password": RO_PW}
    assert kept["custody"] == "tenant" and engine.host not in kept["label"]
    source = page.connect(
        _place(engine), seen["login"], [f"{home}.order_lines", f"{home}.Purchase Orders"], "live"
    )
    assert [t["name"] for t in source["tables"]] == [
        f"{home}.order_lines",
        f"{home}.Purchase Orders",
    ]
    # A new process has only what was saved, and the vault.
    from dms_executor.inplace_query import reset_inplace_cache

    space_map_store().clear_memory_cache()
    reset_inplace_cache()
    ((want,),) = engine.truth("SELECT SUM(amount) FROM order_lines" + ONE)
    env = _total(page, shim, "company_books.order_lines", want)
    assert env["abstained"] is False, env
    assert Decimal(str(env["rows"][0]["t"])) == want
    held = page.one(source["source_id"])
    assert held["last_read_at"] and held["problem"] is None
    # A table that was not ticked is not there.
    shim.set_script(
        [_tool_call_reply("run_sql", {"sql": "SELECT COUNT(*) FROM company_books.orders"})]
    )
    env = page.ask("How many orders?")
    assert env["abstained"] is True and env["rows"] == []
    everything = page.client.get(page.at).text + json.dumps(env) + caplog.text
    assert RO_PW not in everything and seen["login"] not in page.client.get(page.at).text


def test_a_daily_copy_answers_from_the_copy(
    page: Page,
    engine: Engine,
    shim: _LoopbackShim,  # noqa: F811
) -> None:
    home = engine.database if engine.my else "public"
    login = page.test(_place(engine), user=engine.user, password=RO_PW)["login"]
    tables = [f"{home}.order_lines", f"{home}.suppliers"]
    source = page.connect(_place(engine), login, tables, "daily")
    held = page.settled(source["source_id"])
    assert held["problem"] is None, held
    assert {t["name"]: t["rows"] for t in held["tables"]} == {
        f"{home}.order_lines": 160_000,
        f"{home}.suppliers": 40,
    }
    ((want,),) = engine.truth("SELECT SUM(amount) FROM order_lines" + ONE)
    stem = f"bronze.{home}_order_lines"
    env = _total(page, shim, stem, want)
    assert env["abstained"] is False, env
    assert Decimal(str(env["rows"][0]["t"])) == want
    # Untick one table: its copy is gone at once, and the other still answers.
    res = page.client.patch(f"{page.at}/{source['source_id']}", json={"tables": tables[:1]})
    assert res.status_code == 200, res.text
    shim.set_script(
        [_tool_call_reply("run_sql", {"sql": f"SELECT * FROM bronze.{home}_suppliers"})]
    )
    assert page.ask("Who are the suppliers?")["abstained"] is True
    # The password is changed at the source: yesterday's copy stays, and the page says why.
    key = login
    page.vault.kept[key]["secret"] = json.dumps({"user": engine.user, "password": WRONG_PW})
    assert page.client.post(f"{page.at}/{source['source_id']}/copy").status_code == 202
    until = time.monotonic() + 30
    while page.one(source["source_id"])["problem"] is None and time.monotonic() < until:
        time.sleep(0.1)
    held = page.one(source["source_id"])
    assert held["problem"]["code"] == "auth"
    assert held["problem"]["said"] == "The server refused the login."
    assert held["tables"][0]["rows"] == 160_000
    assert _total(page, shim, stem, want)["abstained"] is False
    # The new password is tried first, and a wrong one does not replace the kept one.
    at = f"{page.at}/{source['source_id']}"
    before = set(page.vault.kept)
    bad = page.client.post(f"{at}/look", json={"user": engine.user, "password": WRONG_PW}).json()
    assert bad["problem"]["code"] == "auth" and set(page.vault.kept) == before
    good = page.client.post(f"{at}/look", json={"user": engine.user, "password": RO_PW}).json()
    assert good["ok"] is True and good["login"] == "" and len(page.vault.kept) == 2
    assert page.one(source["source_id"])["problem"] is None
    assert page.client.post(f"{at}/look", json={}).json()["ok"] is True
    ask = page.client.app.state.ask_service  # type: ignore[attr-defined]
    assert stem in ask.grantable_tables(space_id=page.space_id)
    # Disconnect: nothing of it can be asked any more.
    gone = page.client.delete(f"{page.at}/{source['source_id']}")
    assert gone.json()["copies_removed"] == 1
    assert stem not in ask.grantable_tables(space_id=page.space_id)
    assert page.client.get(page.at).json()["sources"] == []


@pytest.mark.parametrize(
    ("over", "login", "code"),
    [
        ({}, {"password": WRONG_PW}, "auth"),
        ({"port": 1}, {}, "network"),
        ({"line": "verified", "host": "127.0.0.1"}, {}, "tls"),
        ({"database": "nosuch"}, {}, "network"),
    ],
)
def test_what_goes_wrong_is_said_in_words(
    page: Page,
    engine: Engine,
    over: dict[str, Any],
    login: dict[str, Any],
    code: str,  # noqa: F811
) -> None:
    got = page.test(_place(engine, **over), **{"user": engine.user, "password": RO_PW, **login})
    assert got["ok"] is False
    if over.get("database"):
        code = "permission" if engine.my else "bad_database"
    assert got["problem"]["code"] == code
    assert got["problem"]["said"].endswith(".") and got["problem"]["fix"].endswith(".")
    assert page.vault.kept == {}  # a login that did not work is not kept
    assert RO_PW not in json.dumps(got) and WRONG_PW not in json.dumps(got)


# ---------------------------------------------------------------- files in a bucket
def test_files_live_and_daily_give_the_same_total(
    page: Page,
    bucket: Bucket,
    shim: _LoopbackShim,  # noqa: F811
) -> None:
    rows = [(i, f"{i}.10") for i in range(1, 2001)]
    want = sum((Decimal(a) for _i, a in rows), Decimal(0))
    bucket.put("jualan/year=2025/a.csv", _csv(rows[:900], "id", "amount"))
    bucket.put("jualan/year=2026/b.csv", _csv(rows[900:], "id", "amount"))
    where = bucket.where()
    place = {
        "kind": bucket.kind,
        "host": where["host"],
        "port": where["port"],
        "database": where["database"],
        "line": "off",
    }
    seen = page.test(place, user=where["user"], password=where["password"])
    assert seen["ok"] is True, seen
    assert [(t["name"], t["files"]) for t in seen["tables"]] == [("jualan", 2)]
    live = page.connect(place, seen["login"], ["jualan"], "live", name="Shop files")
    env = _total(page, shim, "shop_files.jualan", want, "")
    assert env["abstained"] is False, env
    assert Decimal(str(env["rows"][0]["t"])) == want
    assert page.one(live["source_id"])["last_read_at"]
    daily = page.connect(place, seen["login"], ["jualan"], "daily", name="Shop copy")
    held = page.settled(daily["source_id"])
    assert held["problem"] is None and held["tables"][0]["rows"] == 2000
    env = _total(page, shim, "bronze.shop_copy_jualan", want, "")
    assert env["abstained"] is False, env
    assert Decimal(str(env["rows"][0]["t"])) == want


# ---------------------------------------------------------------- rules
_NOWHERE = {"kind": "postgresql", "host": "127.0.0.1", "port": 1, "database": "x", "line": "off"}


def test_off_the_routes_do_not_exist(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from dms_api.app import create_app

    for raw in ("", "0", "true", "yes"):
        monkeypatch.setenv(book.FLAG, raw)
        app = create_app()
        assert not any("/connected-sources" in str(getattr(r, "path", "")) for r in app.routes)
    assert rig.client.get("/v1/features").json()["sources_page"] is False


def test_the_gate_is_asked_before_anything_happens(page: Page) -> None:
    page.gate.refuse = {"sources.test", "sources.connect"}
    body = {**_NOWHERE, "user": "u", "password": "p"}
    assert page.client.post(f"{page.at}/test", json=body).status_code == 403
    ready = {**_NOWHERE, "login": "k1", "tables": ["a.b"], "mode": "live", "name": "n"}
    assert page.client.post(page.at, json=ready).status_code == 403
    assert page.vault.kept == {}
    assert page.client.get(page.at).json()["sources"] == []


def test_the_request_cannot_name_the_actor_or_carry_extra(page: Page) -> None:
    body = {**_NOWHERE, "user": "u", "password": "p", "actor": "boss"}
    res = page.client.post(f"{page.at}/test", json=body)
    assert res.status_code == 422 and '"p"' not in res.text
    page.test(_NOWHERE, user="u", password="p")
    assert {actor for _a, actor in page.gate.seen} == {"farah_sg"}


def test_a_sealed_vault_says_so_and_nothing_is_connected(
    page: Page, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(book, "look", lambda **_k: {"tables": [], "left_out": [], "line": "x"})
    page.vault.down = True
    got = page.test(_NOWHERE, user="u", password="p")
    assert got["problem"]["code"] == "vault"


def test_a_sealed_vault_is_named_in_the_answer_and_no_empty_password_is_tried(
    page: Page, shim: _LoopbackShim, monkeypatch: pytest.MonkeyPatch
) -> None:
    import psycopg

    def _never(**_k: Any) -> Any:
        raise AssertionError("connected without a login")

    monkeypatch.setattr(psycopg, "connect", _never)
    page.connect(_NOWHERE, "k1", ["public.t"], "live", name="ERP")
    page.vault.down = True
    shim.set_script([_tool_call_reply("run_sql", {"sql": "SELECT COUNT(*) FROM erp.t"})])
    env = page.ask("How many?")
    assert env["abstained"] is True
    assert "ERP was not read: OpenVault did not return its login." in env["text"]
    (held,) = page.client.get(page.at).json()["sources"]
    assert held["problem"]["code"] == "vault"


def test_a_copy_is_due_once_a_day_and_a_failed_one_each_hour() -> None:
    now = datetime(2026, 1, 2, 9, 0, tzinfo=UTC)

    def cfg(**settings: Any) -> InplaceSourceConfig:
        return InplaceSourceConfig(
            source_id="s",
            space_id="x",
            alias="a",
            name="n",
            kind="postgresql",
            host="h",
            database="d",
            settings={"mode": "daily", **settings},
        )

    def ago(**k: int) -> str:
        return book._stamp(now - timedelta(**k))

    assert book.due(cfg(), now)
    assert not book.due(cfg(last_try_at=ago(minutes=5)), now)
    assert book.due(cfg(last_try_at=ago(minutes=61)), now)
    assert not book.due(cfg(last_try_at=ago(hours=23), last_read_at=ago(hours=23)), now)
    assert book.due(cfg(last_try_at=ago(hours=24), last_read_at=ago(hours=24)), now)
    assert not book.due(cfg(mode="live"), now)


def test_one_source_that_fails_does_not_stop_the_next(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = space_map_store()
    for n in ("one", "two", "three"):
        store.register_inplace_source(
            InplaceSourceConfig(
                source_id=n,
                space_id=page.space_id,
                alias=n,
                name=n,
                kind="postgresql",
                host="h",
                database="d",
                cred_ref="k",
                tables=("t",),
                settings={"mode": "daily"},
            )
        )

    def _copy(cfg: Any, *_a: Any) -> list[dict[str, Any]]:
        if cfg.source_id == "one":
            raise RuntimeError("driver text with a secret")
        return [{"name": "t", "table": "bronze.t", "rows": 1, "cut": False}]

    monkeypatch.setattr(book, "_copy", _copy)
    done = book.copy_due(login=lambda _r: ("u", "p"), allowed=lambda c: c.source_id != "three")
    assert done == {"one": "error", "two": "ok", "three": "refused"}
    seen = {s["source_id"]: s["problem"] for s in page.client.get(page.at).json()["sources"]}
    assert seen["one"]["code"] == "error" and "secret" not in json.dumps(seen)
    assert seen["two"] is None
    assert seen["three"]["code"] == "refused"
    assert book.copy_due(login=lambda _r: ("u", "p"), allowed=lambda _c: True) == {}


def test_a_daily_copy_asks_for_its_own_row_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody types a number on the page, so it does not stop at a typed pull's 500,000."""
    asked: dict[str, Any] = {}

    def _pull(_cfg: Any, **kw: Any) -> Any:
        asked.update(kw)
        raise RuntimeError("far enough")

    monkeypatch.setattr(db_connector, "ingest_source_database", _pull)
    cfg = InplaceSourceConfig(
        source_id="s",
        space_id="sp",
        alias="s",
        name="s",
        kind="postgresql",
        host="h",
        database="d",
        cred_ref="k",
        tables=("t",),
        settings={"mode": "daily"},
    )
    with pytest.raises(RuntimeError, match="far enough"):
        book._copy(cfg, "u", "p", None)
    assert asked["max_rows"] == 5_000_000
    assert db_connector.DEFAULT_MAX_ROWS == 500_000


def test_every_code_a_driver_gives_has_words() -> None:
    from dms_executor.connectors import _PROBE_CODES

    for code in _PROBE_CODES & set(book.EXPLAIN) | set(book.EXPLAIN):
        said = book.problem(code)
        assert said["said"].endswith(".") and said["fix"].endswith(".")
        for text in (said["said"], said["fix"]):
            assert text.isascii() and "--" not in text
    assert book.problem("no such code")["code"] == "error"

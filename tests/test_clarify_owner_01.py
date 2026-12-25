"""A clarify card and a reconfirm token answer only the principal they were minted for.

dms#654. With SSO on, the middleware binds ``tenant:user`` and the stores stamp
it at save. Another principal gets the same 404 as an unknown id, and the card
or token is not consumed. With SSO off nothing is bound and nothing changes.
Assertions are on the HTTP response, the rendered text and the rows.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor.row_listing import found_rows_text

_Q = "Which lots do we hold"
_QTY = "SELECT sku, qty FROM lots ORDER BY sku"
_T1 = "11111111-1111-1111-1111-111111111111"
_T2 = "22222222-2222-2222-2222-222222222222"


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from dms_executor.clarify import _PENDING
    from dms_executor.reconfirm import _reset_reconfirm
    from dms_executor.scale_miss import bind_turn, reset_turn

    monkeypatch.setenv("DMS_ASKBACK_SPECIFIC", "1")
    monkeypatch.setenv("DMS_ASKBACK_PICK", "1")
    _reset_reconfirm()
    _PENDING.clear()
    token = bind_turn(None)
    yield
    reset_turn(token)
    _reset_reconfirm()
    _PENDING.clear()


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "lots.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE lots (sku VARCHAR, qty INTEGER)")
    con.execute("INSERT INTO lots VALUES ('a', 1), ('b', 2)")
    con.close()
    return path


def _minted_by(owner: str | None, fn: Any) -> Any:
    from dms_core.request_owner import bind_owner, reset_owner

    token = bind_owner(owner)
    try:
        return fn()
    finally:
        reset_owner(token)


def _card(db: Path, owner: str | None) -> dict[str, Any]:
    from dms_executor.scale_miss import Turn, bind_turn, empty_sql_askback, reset_turn

    def compute(_ctx: dict[str, Any]) -> dict[str, Any]:
        return {
            "readings": [
                {"text": "List every lot sku", "sql": "SELECT sku FROM lots ORDER BY sku"},
                {"text": "Quantity on hand for each lot", "sql": _QTY},
            ]
        }

    def mint() -> dict[str, Any]:
        turn = Turn()
        turn.question = _Q
        turn.compute = compute
        turn.warehouse = db
        turn.grantable = {"lots"}
        turn.dialect = "duckdb"
        token = bind_turn(turn)
        try:
            return empty_sql_askback(_Q)["clarify"]
        finally:
            reset_turn(token)

    return _minted_by(owner, mint)


def _principal(tenant: str, user: str) -> Any:
    from dms_api.auth_sso import Principal

    return Principal(
        user_id=user, email=f"{user}@x.test", tenant_id=tenant, role="admin", kind="user"
    )


def _client(db: Path, monkeypatch: pytest.MonkeyPatch, *, sso: bool) -> Any:
    from dms_api import auth_sso, deps
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from dms_executor import Executor
    from fastapi.testclient import TestClient

    people = {
        "Bearer alice": _principal(_T1, "alice"),
        "Bearer bob": _principal(_T1, "bob"),
        "Bearer alice-t2": _principal(_T2, "alice"),
    }
    if sso:
        monkeypatch.setenv("DMS_SSO", "1")
    else:
        monkeypatch.delenv("DMS_SSO", raising=False)
    monkeypatch.setattr(
        auth_sso, "resolve_bearer", lambda headers: people.get(headers.get("authorization", ""))
    )
    monkeypatch.setattr("dms_executor.generative_ask.validated_sql_reason", lambda *_a, **_k: None)
    monkeypatch.setattr("dms_executor.maybe_save_checked_sql", lambda **_k: None)
    monkeypatch.setattr(
        "dms_api.routes.chat.compliance_gate",
        lambda **_kwargs: SimpleNamespace(allowed=True, reason="allowed"),
    )
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(db))
    get_settings.cache_clear()
    executor = Executor(warehouse_path=db, dialect="duckdb")
    executor.grantable_tables = lambda space_id=None: ["lots"]  # type: ignore[method-assign]
    app = create_app()
    app.dependency_overrides[deps.get_ask_service] = lambda: executor
    return TestClient(app)


def _pick(client: Any, clarify_id: str, who: str | None) -> Any:
    headers = {"Authorization": f"Bearer {who}"} if who else {}
    return client.post(
        "/v1/chat/clarify/pick",
        json={"clarify_id": clarify_id, "reading_id": "r2"},
        headers=headers,
    )


def test_another_principal_gets_unknown_and_the_owner_still_picks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.envelope import assert_envelope_valid

    db = _db(tmp_path)
    card = _card(db, f"{_T1}:alice")
    client = _client(db, monkeypatch, sso=True)
    for intruder in ("bob", "alice-t2"):
        resp = _pick(client, card["clarify_id"], intruder)
        assert resp.status_code == 404, resp.text
        assert resp.json()["detail"]["code"] == "clarify_unknown"
    resp = _pick(client, card["clarify_id"], "alice")
    assert resp.status_code == 200, resp.text
    env = resp.json()
    assert_envelope_valid(env)
    assert found_rows_text(env["rows"]) in env["text"]  # F-TBD-125: the figure is stated
    assert env["sql_used"] == _QTY
    assert env["rows"] == [{"sku": "a", "qty": 1}, {"sku": "b", "qty": 2}]


def test_an_anonymous_caller_cannot_see_an_owned_card(tmp_path: Path) -> None:
    from dms_executor.clarify import peek_clarify

    card = _card(_db(tmp_path), f"{_T1}:alice")
    assert _minted_by(None, lambda: peek_clarify(card["clarify_id"])) is None
    assert _minted_by(f"{_T1}:alice", lambda: peek_clarify(card["clarify_id"])) is not None


def test_sso_off_keeps_the_bearer_card(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db = _db(tmp_path)
    card = _card(db, None)
    client = _client(db, monkeypatch, sso=False)
    resp = _pick(client, card["clarify_id"], None)
    assert resp.status_code == 200, resp.text
    assert resp.json()["rows"] == [{"sku": "a", "qty": 1}, {"sku": "b", "qty": 2}]


def _token(owner: str | None) -> str:
    from dms_executor.reconfirm import _save_pending

    pending = {"question": _Q, "reason_code": "abstain", "suggested_question": _Q}
    return _minted_by(owner, lambda: _save_pending(pending))


def _confirm(client: Any, token: str, who: str | None) -> Any:
    headers = {"Authorization": f"Bearer {who}"} if who else {}
    return client.post("/v1/chat/ask/confirm", json={"token": token, "yes": "no"}, headers=headers)


def test_a_reconfirm_token_answers_only_its_owner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = _db(tmp_path)
    token = _token(f"{_T1}:alice")
    client = _client(db, monkeypatch, sso=True)
    for intruder in ("bob", "alice-t2"):
        resp = _confirm(client, token, intruder)
        assert resp.status_code == 404, resp.text
        assert resp.json()["detail"]["code"] == "reconfirm_unknown"
    resp = _confirm(client, token, "alice")
    assert resp.status_code == 200, resp.text
    env = resp.json()
    assert env["text"].startswith("Nothing was looked up")
    assert env["rows"] == []
    again = _confirm(client, token, "alice")
    assert again.status_code == 404, "the owner's answer consumed it"


def test_sso_off_keeps_the_bearer_token(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db = _db(tmp_path)
    token = _token(None)
    client = _client(db, monkeypatch, sso=False)
    resp = _confirm(client, token, None)
    assert resp.status_code == 200, resp.text
    assert resp.json()["text"].startswith("Nothing was looked up")

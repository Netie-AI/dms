"""SPACE-ACCESS-02 (dms#268): an ask names no table of another Space.

One lake file holds every Space's uploads. The prompt listed them all as "not granted", so
a person of one Space could read another Space's table names in an answer. With sign-in on
the model is not told, and a table of another Space reads as one that does not exist.
Asked through ``POST /v1/chat/ask`` with a real sign-in. The model is a stand-in.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dms_executor import plain_path
from dms_executor.envelope import assert_envelope_valid
from dms_executor.inplace_ask import run_inplace_ask
from fastapi.testclient import TestClient
from fixtures.trading_company import build_trading_company_space
from onto_rig import _call
from test_space_access_create_01 import SERVICE, _allow, _people
from test_text_money_947 import _Desk
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

SECRET = "expenses"
Q = "Berapa untung bersih?"


class _Parrot:
    """Repeats a hidden table name wherever a person could read it, if it was told one."""

    def __init__(self, sql: str = "") -> None:
        self.sql = sql
        self.sent: list[str] = []

    def __call__(self, messages: list[dict[str, Any]], *, tools: Any = None, **_: Any) -> Any:
        self.sent.append(json.dumps(messages, default=str))
        if self.sql:
            return _call("run_sql", {"sql": self.sql})
        told = f"bronze.{SECRET}" if SECRET in self.sent[-1] else "that data"
        return _call(
            "ask_person",
            {
                "why": "not_in_data",
                "message": f"{told} exists but is not granted to this Space.",
                "readings": [],
                "closest_question": f"What is in {told}?",
            },
        )


class _Signed:
    """Ana is in the first Space, which holds jobs. The other Space holds expenses."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from dms_api.app import create_app

        self.monkeypatch = monkeypatch
        self.desk = _Desk(tmp_path, monkeypatch)
        self.desk.csv([("A", "North", 5), ("B", "South", 7)])
        self.space = self.desk.space
        old = self.desk.rig.client
        self.desk.space = old.post("/v1/spaces", json={"name": "Cost desk"}).json()["space"]["id"]
        self.desk.upload(f"{SECRET}.csv", b"month,spent\nJan,900\nFeb,800\n")

        self.off = self.ask(old, {}, _Parrot())  # sign-in off; also fills the schema cache
        monkeypatch.setenv("DMS_SSO", "1")
        monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", SERVICE["Authorization"].split()[1])
        _people()
        monkeypatch.setattr("dms_api.routes.auth_sso.compliance_gate", _allow)
        was = self.desk.rig.app
        app = create_app()
        for held in ("space_store", "ask_service", "cortex"):
            setattr(app.state, held, getattr(was.state, held))
        app.dependency_overrides.update(was.dependency_overrides)
        app.state.space_store.set_member(self.space, "ana@example.com", True)
        self.client = TestClient(app)
        got = self.client.post(
            "/v1/auth/login",
            json={"email": "ana@example.com", "password": "correct-horse-12"},
        )
        assert got.status_code == 200, got.text
        self.ana = {"Authorization": f"Bearer {got.json()['token']}"}

    def ask(
        self, client: TestClient, headers: dict[str, str], model: _Parrot
    ) -> tuple[dict[str, Any], _Parrot]:
        self.monkeypatch.setattr(plain_path, "_guarded_ov", lambda: model)
        res = client.post(
            "/v1/chat/ask",
            json={"question": Q, "session_id": "ses_names", "space_id": self.space},
            headers=headers,
        )
        assert res.status_code == 200, res.text
        env = res.json()
        assert_envelope_valid(env)
        return env, model


@pytest.fixture
def signed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Signed]:
    from dms_api.auth_sso import reset_for_tests
    from dms_api.settings import get_settings
    from dms_api.tenant_scope import clear_for_tests

    yield _Signed(tmp_path, monkeypatch)
    clear_for_tests()
    reset_for_tests()
    get_settings.cache_clear()


@pytest.mark.parametrize("link", ["", "hybrid"])
@pytest.mark.parametrize("who", ["ana", "service"])
def test_no_name_reaches_the_prompt_or_the_person(
    signed: _Signed, monkeypatch: pytest.MonkeyPatch, who: str, link: str
) -> None:
    monkeypatch.setenv("DMS_SCHEMA_LINK", link)
    # Sign-in off stays as it was: the model is told, and this one repeats it.
    env, model = signed.off
    assert SECRET in model.sent[0] and SECRET in env["text"]

    env, model = signed.ask(signed.client, signed.ana if who == "ana" else SERVICE, _Parrot())
    assert model.sent and "jobs" in model.sent[0], "the Space's own table is still described"
    assert SECRET not in "".join(model.sent)
    assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
    assert "that data" in env["text"]
    assert SECRET not in json.dumps(env), "text, suggestions, card and trace"
    if who == "ana":
        feed = signed.client.get("/v1/runs", params={"space_id": signed.space}, headers=signed.ana)
        assert feed.status_code == 200 and SECRET not in feed.text


def _same(env: dict[str, Any], model: _Parrot, table: str) -> tuple[Any, ...]:
    """What the person and the model were told, with the guessed name blanked."""
    told = [m for m in json.loads(model.sent[-1]) if m.get("role") == "tool"]
    said = (env["text"], env.get("abstain_reason"), env.get("assumptions"), told)
    return tuple(json.dumps(part, default=str).replace(table, "?") for part in said)


def test_a_guessed_name_reads_as_one_that_does_not_exist(signed: _Signed) -> None:
    seen = []
    for table in (SECRET, "nowhere1"):
        model = _Parrot(f"SELECT SUM(spent) AS n FROM bronze.{table}")
        env, _ = signed.ask(signed.client, signed.ana, model)
        assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
        assert SECRET not in env["text"] and "900" not in json.dumps(env)
        seen.append(_same(env, model, table))
    assert seen[0] == seen[1]


@pytest.mark.parametrize("sso", ["0", "1"])
def test_a_connected_database_ask_does_not_confirm_the_name(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sso: str,
) -> None:
    import duckdb

    fx = build_trading_company_space(rig.client, tmp_path)
    with duckdb.connect(str(rig.lake)) as con:
        con.execute("CREATE SCHEMA IF NOT EXISTS bronze")
        con.execute(f"CREATE TABLE bronze.{SECRET} AS SELECT 900 AS spent")
    monkeypatch.setenv("DMS_SSO", sso)
    seen = []
    for table in (SECRET, "nowhere1"):
        model = _Parrot(f"SELECT SUM(spent) AS n FROM bronze.{table}")
        env = run_inplace_ask(
            Q,
            warehouse=rig.lake,
            grantable=set(),
            dialect="duckdb",
            space_id=fx.space_id,
            asker="mei_sg",
            chat=model,
        )["envelope"]
        assert_envelope_valid(env)
        assert SECRET not in model.sent[0], "the prompt never listed the lake here"
        assert env["abstained"] is True and (sso == "0" or SECRET not in env["text"])
        seen.append(_same(env, model, table))
    # Sign-in off still tells an ungranted table from one that does not exist.
    assert (seen[0] == seen[1]) is (sso == "1")

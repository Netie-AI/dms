"""dms#980, default on: a refusal says the reason, not "I could not complete a query".

The useful reason sat in ``assumptions`` while the person read one fixed sentence. Each
case here is one way the plain path stops, asked through ``POST /v1/chat/ask`` with no flag
set. The sentence must be true, plain, and leak no internal code, no table the person may
not see and no personal value (rules 10 and 10a).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from dms_core.ov_chat import OvBusy, OvCallError
from dms_executor import plain_path, plain_reasons
from test_text_money_947 import _Desk

_OLD = "I could not complete a query for this question."
_CODE = re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b")
_ENGINE = ("gap:", "SQL", "Exception", "Error", "DMS_", "last_gate", "ungranted", "None")

STOCK = [("A1", "NORTH", "Lim Wei Ming"), ("B2", "SOUTH", "Siti Aminah"), ("C3", "NORTH", "Tan")]


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Desk:
    monkeypatch.delenv(plain_reasons.FLAG, raising=False)
    made = _Desk(tmp_path, monkeypatch)
    made.csv(STOCK, head="sku,region,staff_name")
    return made


def _refused(env: dict[str, Any], *said: str, hidden: tuple[str, ...] = ()) -> str:
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env["text"]
    assert env["rows"] == [] and env["values"] == []
    text = str(env["text"])
    assert _OLD not in text, text
    for part in said:
        assert part in text, text
    for word in (*_ENGINE, *hidden):
        assert word not in text, (word, text)
    assert not _CODE.search(text.replace("staff_name", "")), text
    return text


def test_a_filter_value_that_is_not_in_the_data(desk: _Desk) -> None:
    env = desk.ask(
        "SELECT COUNT(*) AS n FROM bronze.jobs WHERE region = 'EAST'",
        # The same statement in another case. The person still reads why the first one stopped.
        "SELECT COUNT(*) AS n FROM bronze.jobs WHERE region = 'East'",
        question="How many items are in EAST?",
    )
    _refused(env, "region matches no row", "NORTH", "SOUTH", "exactly as it is stored")


def test_a_value_the_person_may_not_see_is_not_listed(desk: _Desk) -> None:
    env = desk.ask(
        "SELECT COUNT(*) AS n FROM bronze.jobs WHERE staff_name = 'Lim'",
        "SELECT COUNT(*) AS n FROM bronze.jobs WHERE staff_name = 'LIM'",
        question="How many items does Lim hold?",
    )
    text = _refused(env, "not shown here", hidden=("Lim Wei Ming", "Siti", "Aminah"))
    # They cannot copy a value they are not shown.
    assert "exactly as it is stored" not in text


def test_an_empty_result(desk: _Desk) -> None:
    env = desk.ask(
        "SELECT sku FROM bronze.jobs WHERE LENGTH(sku) > 9",
        "SELECT sku FROM bronze.jobs WHERE LENGTH(sku) > 8",
        question="Which items have a long code?",
    )
    _refused(env, "no records matched what you asked for", "fewer filters")


def test_an_ungranted_table_is_not_named(desk: _Desk) -> None:
    other = desk.rig.client.post("/v1/spaces", json={"name": "Payroll"}).json()["space"]["id"]
    here, desk.space = desk.space, other
    desk.upload("bonuses.csv", b"who,amount\nLim,900\nTan,800\n")
    desk.space = here
    env = desk.ask(
        "SELECT SUM(amount) AS n FROM bronze.bonuses", question="What did we pay on top?"
    )
    _refused(env, "Ask the steward", "granted", hidden=("bonuses", "900", "1700"))


def test_a_join_with_no_confirmed_link(desk: _Desk) -> None:
    desk.upload("sites.csv", b"site,area\nKL,Central\nIpoh,North\n")
    join = "SELECT COUNT(*) AS {} FROM bronze.jobs j JOIN bronze.sites s ON j.sku = s.area"
    env = desk.ask(join.format("n"), join.format("m"), question="How many items per area?")
    _refused(env, "no confirmed link", "steward")


@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (OvCallError("ov_unreachable", timed_out=True), "did not answer in time"),
        (TimeoutError("read"), "did not answer in time"),
        (OvCallError("ov_unreachable"), "could not reach the AI service"),
        (OvBusy(retry_after_s=7), "busy, retry in 7 s"),
    ],
    ids=["model_timeout", "socket_timeout", "unreachable", "busy"],
)
def test_the_model_does_not_answer(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch, failure: Exception, said: str
) -> None:
    hops: list[int] = []

    def chat(messages: Any, **kwargs: Any) -> Any:
        hops.append(1)
        if len(hops) > 1:
            raise failure
        return desk.model(messages, **kwargs)

    monkeypatch.setattr(plain_path, "_guarded_ov", lambda: chat)
    env = desk.ask("SELECT sku FROM bronze.jobs WHERE LENGTH(sku) > 9", question="Long codes?")
    _refused(env, said)


def test_zero_keeps_the_old_sentence(desk: _Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(plain_reasons.FLAG, "0")
    env = desk.ask(
        "SELECT COUNT(*) AS n FROM bronze.jobs WHERE region = 'EAST'",
        "SELECT COUNT(*) AS m FROM bronze.jobs WHERE region = 'EAST'",
    )
    assert env["text"] == _OLD

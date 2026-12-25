"""TEAM-2: a signed-in person sees their own ask's progress, and nobody else's."""

from __future__ import annotations

import pytest
from dms_core import ask_stream

from tests.test_space_access_01 import Rig, rig  # noqa: F401 - the signed-in company

ASK = "11111111-2222-3333-4444-555555555555"


def _frames(rig: Rig, headers: dict[str, str]) -> str:  # noqa: F811
    res = rig.client.get(f"/v1/studio/ask/{ASK}/events", headers=headers)
    assert res.status_code == 200, res.text
    return res.text


def test_progress_reaches_only_the_person_who_asked(
    rig: Rig, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setenv("DMS_ASK_STREAM", "1")
    monkeypatch.setattr(ask_stream, "_MAX_WAIT_S", 1.0)
    ask_stream.clear_asks()
    rig.join("ana", rig.payroll)
    rig.join("stu", rig.payroll)
    ana, stu = rig.sign_in("ana"), rig.sign_in("stu")

    def ask(who: dict[str, str]) -> None:
        rig.client.post(
            "/v1/chat/ask", json={"question": "Pay?", "space_id": rig.payroll},
            headers={**who, "x-dms-ask-id": ASK},
        )

    ask(ana)
    assert '"stage"' in _frames(rig, ana)
    assert '"stage"' not in _frames(rig, stu)
    # Posting the same id does not hand it over.
    ask(stu)
    assert '"stage"' not in _frames(rig, stu)


def test_the_operators_ask_is_not_shown_to_a_person(
    rig: Rig, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setenv("DMS_ASK_STREAM", "1")
    monkeypatch.setattr(ask_stream, "_MAX_WAIT_S", 1.0)
    ask_stream.clear_asks()
    rig.join("stu", rig.payroll)
    token = ask_stream.bind_ask(ASK)
    ask_stream.note_stage("understand")
    ask_stream.finish_ask(token)
    assert '"stage"' not in _frames(rig, rig.sign_in("stu"))


def test_a_guessed_id_gives_a_non_member_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setenv("DMS_ASK_STREAM", "1")
    monkeypatch.setattr(ask_stream, "_MAX_WAIT_S", 1.0)
    ask_stream.clear_asks()
    rig.join("ana", rig.payroll)
    rig.join("stu", rig.stores)
    ana, stu = rig.sign_in("ana"), rig.sign_in("stu")
    res = rig.client.post(
        "/v1/chat/ask", json={"question": "Pay of Ada Lovelace?", "space_id": rig.payroll},
        headers={**ana, "x-dms-ask-id": ASK},
    )
    assert res.status_code == 200, res.text
    mine = _frames(rig, ana)
    assert '"stage"' in mine and "Lovelace" not in mine  # stages only, never the question
    assert '"stage"' not in _frames(rig, stu)
    # Sending the same id with an ask in their own Space hands nothing over either.
    rig.client.post(
        "/v1/chat/ask", json={"question": "Stock?", "space_id": rig.stores},
        headers={**stu, "x-dms-ask-id": ASK},
    )
    assert '"stage"' not in _frames(rig, stu)
    assert rig.client.get(f"/v1/studio/ask/{ASK}/events").status_code == 401

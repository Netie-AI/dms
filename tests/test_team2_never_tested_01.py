"""TEAM-2: two people editing one definition, and a sign-in past its 12 hours."""

from __future__ import annotations

import pytest
from dms_api import auth_sso

from tests.test_space_access_01 import Rig, rig  # noqa: F401 - the signed-in company
from tests.test_space_owner_grants_01 import flags, owner  # noqa: F401


def _approved(rig: Rig, headers: dict[str, str]) -> list[str]:  # noqa: F811
    rows = rig.client.get(
        "/v1/studio/knowledge", params={"space_id": rig.payroll}, headers=headers
    ).json()
    return [r["body"] for r in rows if r["status"] == "approved" and not r["revoked_at"]]


def test_two_edits_of_one_definition_cannot_both_stand(owner: Rig) -> None:  # noqa: F811
    stu = owner.sign_in("stu")
    owner.join("ada", owner.payroll)
    ada = owner.sign_in("ada")
    note = owner.client.post(
        "/v1/studio/knowledge",
        json={"space_id": owner.payroll, "body": "Net pay is gross."}, headers=stu,
    ).json()["note_id"]
    owner.client.post(f"/v1/studio/knowledge/{note}/approve", headers=stu)
    edits = ((stu, "Net pay is gross less tax."), (ada, "Net pay is gross less loans."))
    first, second = (
        owner.client.post(
            f"/v1/studio/knowledge/{note}/revise", json={"body": text}, headers=who
        ).json()["note_id"]
        for who, text in edits
    )
    path = f"/v1/studio/knowledge/{first}/approve"
    assert owner.client.post(path, headers=stu).status_code == 200
    res = owner.client.post(f"/v1/studio/knowledge/{second}/approve", headers=ada)
    assert (res.status_code, res.json()["detail"]) == (409, "note_changed"), res.text
    assert _approved(owner, stu) == ["Net pay is gross less tax."]


def test_a_sign_in_ends_after_twelve_hours_for_every_id_it_held(
    owner: Rig, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    stu = owner.sign_in("stu")
    assert owner.client.get("/v1/spaces", headers=stu).status_code == 200
    now = auth_sso._now
    monkeypatch.setattr(auth_sso, "_now", lambda: now() + 12 * 60 * 60 + 1)
    calls = [
        ("GET", "/v1/spaces", None),
        ("GET", "/v1/results/res_x", None),
        ("POST", "/v1/chat/drillthrough", {"token": "t"}),
        ("POST", "/v1/chat/ask/confirm", {"token": "t", "yes": True}),
    ]
    for method, path, body in calls:
        res = owner.client.request(method, path, json=body, headers=stu)
        assert res.status_code == 401, (path, res.text)

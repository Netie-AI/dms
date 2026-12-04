"""COUNT-NOT-EMAIL-01 (F-TBD-135): a count is never masked as an email address.

Found by the real-inference proof run 2026-12-04 (floor lane, PROVIDER: claude-cli).
U014 "got how many suppliers with no email on file leh" was written right (33) and
aliased ``suppliers_without_email``. The masker read the alias as an email column,
put ``DMSMASK_email_01`` in place of the count, and FIG-FIDELITY (E14) demoted the
answer as an invented total. The same count aliased ``supplier_count`` was green.

Now a number in a column the masker reads as an email address is left as the number,
as a number in a name column already was. An email address stays masked. Asserted on
the POST /v1/chat/ask envelope (rules 10, 10a). No model: the writer's reply is planted.

U014's own wording names "email", and ``question_requests_pii`` (reconfirm.py) then
turns the served count into "That asks for personal data" on every lane. That gate is
a privacy policy, not this fix: it is pinned below as a strict xfail and routed to the
PRD. The served-count test asks the same thing without the word.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from dms_core import ov_chat
from dms_executor.envelope import assert_envelope_valid
from test_floor_total_guard_01 import _Cortex, _sql_reply
from test_ov_wait_01 import _OV, _SPACE, _ask_client

_U014 = "got how many suppliers with no email on file leh"
#: Same ask, without a word the PII question gate reads as a column name.
_ASK = "got how many suppliers we cannot write to leh"
_COUNT = "SELECT COUNT(*) AS suppliers_without_email FROM suppliers WHERE contact_email IS NULL"


def _ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, question: str, sql: str
) -> tuple[dict[str, Any], _Cortex]:
    monkeypatch.setattr(ov_chat, "_sleep", lambda _s: None)
    cortex = _Cortex()
    monkeypatch.setattr(httpx, "post", _OV([_sql_reply(sql)]))
    client = _ask_client(tmp_path, monkeypatch, cortex)  # type: ignore[arg-type]
    cortex.db = tmp_path / "ov_wait.duckdb"
    con = duckdb.connect(str(cortex.db))
    try:
        # One of the demo suppliers has an email on file; the others have none.
        con.execute("ALTER TABLE suppliers ADD COLUMN contact_email VARCHAR")
        first = con.execute("SELECT min(supplier_id) FROM suppliers").fetchone()
        con.execute(
            "UPDATE suppliers SET contact_email = 'buyer@acme.example' WHERE supplier_id = ?",
            [first[0] if first else None],
        )
        expected = con.execute(
            "SELECT COUNT(*) FROM suppliers WHERE contact_email IS NULL"
        ).fetchone()
    finally:
        con.close()
    assert expected and expected[0] > 0
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={"question": question, "space_id": _SPACE, "session_id": "ses_count_email"},
        )
    finally:
        from dms_api import settings as settings_mod

        settings_mod.get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, dict)
    assert_envelope_valid(body)
    body["_expected"] = expected[0]
    return body, cortex


def test_a_count_aliased_like_an_email_column_is_served_as_the_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red on main: the count was masked as DMSMASK_email_01 and demoted (U014)."""
    body, cortex = _ask(tmp_path, monkeypatch, _ASK, _COUNT)
    want = body.pop("_expected")
    assert body["abstained"] is False, body["text"]
    assert body["badge"] != "ABSTAIN"
    assert body["rows"] == [{"suppliers_without_email": want}], body["rows"]
    assert str(want) in body["text"], body["text"]
    assert "DMSMASK" not in str(body["rows"]) + str(body["values"]) + body["text"]
    assert cortex.submits == [_COUNT]  # served first time, no blind retry


@pytest.mark.xfail(
    strict=True,
    reason="question_requests_pii refuses a served count when the question says email; "
    "privacy policy, routed to the PRD (F-TBD-135 follow-up)",
)
def test_u014_in_its_own_words_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, _cortex = _ask(tmp_path, monkeypatch, _U014, _COUNT)
    want = body.pop("_expected")
    assert body["abstained"] is False, body["text"]
    assert body["rows"] == [{"suppliers_without_email": want}]


def test_an_email_address_is_still_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sql = "SELECT supplier_id, contact_email FROM suppliers WHERE contact_email IS NOT NULL"
    body, _cortex = _ask(tmp_path, monkeypatch, "which supplier has an email on file", sql)
    body.pop("_expected")
    assert "buyer@acme.example" not in str(body), body


def test_the_masker_keeps_a_number_and_masks_an_address() -> None:
    from dms_core.pii import fail_closed_mask_payload

    got = fail_closed_mask_payload(
        rows=[{"suppliers_without_email": 33, "contact_email": "a@b.example"}],
        text="33 suppliers have no email; one is a@b.example.",
    )
    assert got["rows"][0]["suppliers_without_email"] == 33
    assert str(got["rows"][0]["contact_email"]).startswith("DMSMASK_email_")
    assert "33" in got["text"] and "a@b.example" not in got["text"]

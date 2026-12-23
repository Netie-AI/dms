"""A drafted link is one_to_one only when the join column is the child's own key.

TRIAL-01: the AI compile marked ``receipt_alloc.invoice_no -> invoice`` and a
credit note's invoice reference one_to_one because the sample held no second row
yet. A steward rightly rejects that claim, and the link is lost.
"""

from __future__ import annotations

import duckdb
from dms_executor.onto_propose import DraftLink, _check_link

SCHEMA = {
    "note": {"note_no": "VARCHAR", "inv_no": "VARCHAR"},
    "profile": {"inv_no": "VARCHAR", "memo": "VARCHAR"},
    "invoice": {"inv_no": "VARCHAR"},
}
KEYS = {"note": ["note_no"], "profile": ["inv_no"], "invoice": ["inv_no"]}


def _lake() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("create table invoice as select * from (values ('A'),('B')) t(inv_no)")
    con.execute(
        "create table note as select * from (values ('N1','A'),('N2','B')) t(note_no, inv_no)"
    )
    con.execute(
        "create table profile as select * from (values ('A','x'),('B','y')) t(inv_no, memo)"
    )
    return con


def _draft(child: str) -> dict:
    link = DraftLink(from_table=child, from_column="inv_no", to_table="invoice", to_column="inv_no")
    why, payload = _check_link(_lake(), SCHEMA, KEYS, link)
    assert why == "", why
    return payload


def test_a_reference_that_happens_not_to_repeat_yet_is_not_one_to_one() -> None:
    payload = _draft("note")
    assert payload["one_to_one"] is False
    assert payload["evidence"]["max_fanout"] == 1


def test_a_link_on_the_childs_own_key_stays_one_to_one() -> None:
    assert _draft("profile")["one_to_one"] is True

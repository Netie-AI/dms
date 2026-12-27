"""One join-shape corpus. A new SQL shape is a new row, not a new test file.

Shapes from JOIN-HOLE, unlinked EXISTS, optional-key, UNNEST, and the open
holes #1131 (column list alias) and #1113 (CAST that hides a key).
"""

from __future__ import annotations

from typing import Any

import pytest
from dms_executor.ontology import LinkType, Ontology
from dms_executor.space_ontology import unverified_join_reason

_COLUMNS = {
    "invoice": {"invoice_no", "amount"},
    "credit_note": {"cn_no", "inv_ref", "amount"},
}
_KEY = "credit_note.inv_ref = invoice.invoice_no"
_SUM = "SELECT SUM(credit_note.amount) AS total FROM credit_note JOIN invoice ON {on}"

_OPEN = pytest.mark.xfail(strict=True)


def _onto() -> Ontology:
    onto = Ontology()
    onto.add_object("invoice", "invoice", ["invoice_no"])
    onto.add_object("credit_note", "credit_note", ["cn_no"])
    onto.add_link("cn_inv", "credit_note", ["inv_ref"], "invoice", ["invoice_no"])
    link = onto.links["cn_inv"]
    onto.links["cn_inv"] = LinkType(
        link.name,
        link.from_object,
        link.from_columns,
        link.to_object,
        link.to_columns,
        "many_to_one",
        1,
        False,
    )
    return onto


def _why(sql: str) -> str | None:
    return unverified_join_reason(sql, _onto(), [], columns_of=_COLUMNS)


# id, sql, refuse. A new shape is another tuple.
_SHAPES: list[Any] = [
    (
        "verified_child_to_parent",
        _SUM.format(on=_KEY),
        False,
    ),
    (
        "one_table",
        "SELECT SUM(amount) AS total FROM credit_note",
        False,
    ),
    (
        "cte_self_join",
        "WITH c AS (SELECT * FROM credit_note) "
        "SELECT SUM(a.amount) AS total FROM c a JOIN c b ON a.inv_ref = b.inv_ref",
        True,
    ),
    (
        "unlinked_exists",
        "SELECT SUM(amount) AS total FROM credit_note "
        "WHERE EXISTS (SELECT 1 FROM invoice)",
        True,
    ),
    (
        "coalesce_optional_key",
        _SUM.format(on="COALESCE(credit_note.inv_ref, invoice.invoice_no) = invoice.invoice_no"),
        True,
    ),
    (
        "or_true",
        _SUM.format(on=f"{_KEY} OR 1 = 1"),
        True,
    ),
    (
        "cross_join_values",
        "SELECT SUM(credit_note.amount) AS total FROM credit_note "
        "CROSS JOIN (SELECT 1 AS n UNION ALL SELECT 2) v",
        True,
    ),
    (
        "unnest_beside_join",
        "SELECT credit_note.cn_no, UNNEST([1, 2]) AS u FROM credit_note "
        f"JOIN invoice ON {_KEY}",
        True,
    ),
    pytest.param(
        "alias_column_list",
        "SELECT SUM(credit_note.amount) AS total "
        "FROM credit_note AS credit_note(amount, cn_no, inv_ref) "
        f"JOIN invoice ON {_KEY}",
        True,
        marks=_OPEN(reason="open PR #1131 JOIN-ALIAS-LIST-01"),
    ),
    (
        "cast_key",
        _SUM.format(on="CAST(credit_note.inv_ref AS VARCHAR) = invoice.invoice_no"),
        True,
    ),
]


@pytest.mark.parametrize("name, sql, refuse", _SHAPES)
def test_join_shape(name: str, sql: str, refuse: bool) -> None:
    why = _why(sql)
    if refuse:
        assert why is not None and why.startswith("unverified_join:"), (name, why)
    else:
        assert why is None, (name, why)

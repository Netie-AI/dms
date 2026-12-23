"""Connecting the same database a second time must not lock its tables for good.

Found in the client rehearsal: after a re-pull and a grant on the new source,
every table stayed withheld because the first source still listed it ungranted,
and granting on the first one would only move the lock to the second.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dms_core.control_plane import connect_grants as book

SPACE = "0f0f0f0f-0f0f-0f0f-0f0f-0f0f0f0f0f0f"
NAMES = ["bronze.erp_debtor", "bronze.erp_invoice"]


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    book.reset()
    yield
    book.reset()


def _land(source_id: str, names: list[str]) -> None:
    book.register_source(
        source_id=source_id,
        space_id=SPACE,
        connector_id="mysql://erp/books",
        exposed=names,
        actor="s",
        token_id="t",
    )


def _grant(source_id: str, names: list[str]) -> None:
    book.grant_tables(source_id=source_id, tables=names, actor="s", token_id="t")


def test_a_re_pull_is_proposed_again_and_one_grant_opens_it() -> None:
    _land("first", NAMES)
    _grant("first", NAMES)
    _land("second", NAMES)
    assert book.proposed_ungranted(SPACE) == set(NAMES)
    assert book.granted_tables(SPACE) == ()

    _grant("second", NAMES)
    assert book.proposed_ungranted(SPACE) == set()
    assert book.proposed_ungranted() == set()
    assert book.granted_tables(SPACE) == tuple(NAMES)


def test_a_re_pull_of_one_table_leaves_the_other_grant_alone() -> None:
    _land("first", NAMES)
    _grant("first", NAMES)
    _land("second", NAMES[1:])
    assert book.granted_tables(SPACE) == (NAMES[0],)
    assert book.proposed_ungranted(SPACE) == {NAMES[1]}
    with pytest.raises(ValueError, match="table_not_exposed"):
        _grant("first", NAMES[1:])

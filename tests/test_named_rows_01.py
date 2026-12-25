"""NAMED-ROWS-01: a short list of names is read out."""

from __future__ import annotations

import pytest
from dms_executor.plain_figures import narrative_from_rows


def test_three_names_are_the_answer() -> None:
    rows = [{"branch_name": n} for n in ("Ipoh", "Kota Kinabalu", "Penang")]
    assert narrative_from_rows(rows, rows) == "Branch name: Ipoh, Kota Kinabalu, Penang."


@pytest.mark.parametrize(
    "rows",
    [
        [{"n": str(i) + "a"} for i in range(11)],
        [{"n": "Ipoh"}, {"n": None}],
        [{"n": 1}, {"n": 2}],
        [{"n": "Ipoh", "q": 1}, {"n": "Penang", "q": 2}],
    ],
)
def test_other_results_keep_their_count(rows: list[dict[str, object]]) -> None:
    assert narrative_from_rows(rows, rows).startswith(f"I found {len(rows)} results")


def test_a_covered_name_stays_covered() -> None:
    rows = [{"who": "Aina Lee"}, {"who": "Boon Goh"}]
    cover = [{"who": "DMSMASK_name_01"}, {"who": "DMSMASK_name_02"}]
    said = narrative_from_rows(rows, cover)
    assert "Aina" not in said and "DMSMASK_name_01" in said

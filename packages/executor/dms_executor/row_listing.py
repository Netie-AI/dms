"""The one writer of an answer's row listing (FIG-FIDELITY-01, dms#508).

Five renderers each printed ``str(float)`` and cut the list at twelve without
saying so. A sum of two 2-dp floats printed that way carries float noise, and
the noise looked like a phone number to the masker. One writer, so the text
rules hold on every listing door: a number prints as ``envelope.cell_text``
states it (ANSWER-NUMBER-TEXT-01, no float noise), and a cut listing says how
many rows it shows.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from dms_executor.envelope import cell_text

#: Rows a listing shows before it is cut.
LISTING_CAP = 12


def row_line(row: Mapping[str, Any]) -> str:
    """One listed row, exactly as the listing prints it."""
    return "  - " + ", ".join(f"{k}={cell_text(v)}" for k, v in row.items())


def served_reading_text(
    label: str, rows: Sequence[Mapping[str, Any]], notes: Sequence[str] = ()
) -> str:
    """A served pick, Yes or held run: the reading's label, any notes, then the listing.

    F-TBD-125 PICK-ANSWER-TEXT-01: these doors said only "The reading you picked ran."
    and the figure was in ``values`` and ``rows`` alone. The listing goes through the one
    writer, so E4 and E14 check the figure and the UI can make it a button.

    The label is the reading's or the asker's own words. One that carries a figure E4
    reads (``10,000``, ``12.50``) or a phrase E14 reads (``Found 3 row(s)``, ``Showing 2
    of 9``, a list marker) is left out: it is not a cell of this result, and in the text
    it would withhold the figure the listing states.
    """
    head = " ".join(str(label or "").split())
    if not _plain_label(head):
        head = ""
    if head and head[-1] not in ".?!":
        head += "."
    return " ".join(part for part in (head, *notes, found_rows_text(rows)) if part)


def _plain_label(label: str) -> bool:
    """No figure E4 checks and no row count, cut or list marker E14 checks."""
    from dms_executor.envelope import _FOUND_ROWS, _LISTED_LINE, _SHOWING, _money_like

    return not (
        _money_like(label)
        or _FOUND_ROWS.search(label)
        or _SHOWING.search(label)
        or _LISTED_LINE.match(label)
    )


def found_rows_text(
    rows: Sequence[Mapping[str, Any]], *, cap: int | None = LISTING_CAP
) -> str:
    """``Found N row(s).`` and one ``k=v`` line per row. A cut listing says so."""
    shown = rows if cap is None else rows[:cap]
    text = f"Found {len(rows)} row(s)."
    if len(shown) < len(rows):
        text += f" Showing {len(shown)} of {len(rows)}."
    if shown:
        text += "\n" + "\n".join(row_line(row) for row in shown)
    return text

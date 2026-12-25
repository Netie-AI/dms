"""ONTO-CONFIRM-UX-01: the check a steward's ``non_personal`` tag must pass first.

F-TBD-124 (dms#911) lets a column's stored values be listed to the asker only when the
ask Space's ontology tags that column ``non_personal`` with a source and a field. The
listing still withholds a column that ``column_classed_personal`` calls personal, so a
tag on such a column would be held by the steward and ignored by the ask path.

Amendment 2026-12-03g: the tag writer runs the same ``column_classed_personal`` on the
same sample the listing reads (the first 40 distinct stored values, in order) before
the tag is written. True refuses the tag. The refusal names the column and the kind
found (email, phone, NRIC, ...), never a value. A column that cannot be read is not
checked, so it is refused too: a contradicted or unchecked clearance fails closed.

Every file a door can list from is sampled (``check_non_personal_tag_on``): the
generative ask's lake and the engine file the contract and VQ doors read. On a
two-file deploy a clean DMS seed proves nothing about the engine file.

Known limit: a value rule cannot tell a Title-Case place name from a person's name, so
a person-name column a steward tags (``manager_name``) passes this check when its name
pattern does not catch it. The tag is the steward's human decision; the name residuals
are PII-MASK-02 (#318).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

#: The kinds ``dms_core.pii`` names, in the words a steward reads. Never a value.
KIND_WORDS: dict[str, str] = {
    "email": "an email address",
    "phone": "a phone number",
    "nric": "an NRIC number",
    "name": "a person's name",
    "dob": "a date of birth",
    "account": "an account number",
    "address": "an address",
}


@dataclass(frozen=True)
class TagCheck:
    """``ok`` True: the tag may be written. ``code`` is ``clear``, ``personal`` or
    ``unreadable``. ``kind`` is the PII kind for ``personal``, else None.

    ``samples`` (124c TAG-PREVIEW) is set only on a clear check: per lake checked, in
    order, the values that lake's listing door would print. A refusal never carries a
    value. It is left out of ``repr`` so a logged check holds no value.
    """

    ok: bool
    code: str
    kind: str | None = None
    samples: tuple[tuple[str, ...], ...] = field(default=(), repr=False)


def _relation(table: str) -> str:
    from dms_executor.bronze import quote_ident

    parts = [p for p in str(table).split(".")]
    if not parts or len(parts) > 2 or any(not p.strip() for p in parts):
        raise ValueError(f"not a usable relation: {table!r}")
    return ".".join(quote_ident(p.strip()) for p in parts)


def column_sample(lake: Path, table: str, column: str) -> list[str]:
    """The values the F-TBD-124 listing reads: distinct, as text, sorted, first 40.

    Raises when the lake, table or column cannot be read.
    """
    from dms_executor.bronze import quote_ident
    from dms_executor.lake_registry import open_lake
    from dms_executor.stated_values import _VALUES_SHOWN

    rel = _relation(table)
    ident = quote_ident(str(column).strip())
    lease = open_lake(lake)
    try:
        rows = lease.execute(
            f"SELECT DISTINCT CAST({ident} AS VARCHAR) AS v FROM {rel} "
            f"WHERE {ident} IS NOT NULL ORDER BY v LIMIT {_VALUES_SHOWN}"
        ).fetchall()
    finally:
        lease.close()
    return [str(r[0]) for r in rows]


def _kind(table: str, column: str, values: list[str]) -> str | None:
    """The kind behind a personal verdict, for the refusal's words. None: unnamed."""
    try:
        from dms_core import pii
        from dms_core.pii import classify_column

        found = classify_column(column, list(values), table=table)
        if found:
            return str(found)
        for kind, pat in (
            ("dob", pii._DOB_COL),
            ("email", pii._EMAIL_COL),
            ("nric", pii._NRIC_COL),
            ("phone", pii._PHONE_COL),
            ("account", pii._ACCOUNT_COL),
            ("address", pii._ADDRESS_COL),
            ("name", pii._NAME_COL),
        ):
            if pat.search(column):
                return kind
    except Exception:  # noqa: BLE001 - the verdict stands; only its name is unknown
        return None
    return None


def check_non_personal_tag(lake: Path | None, table: str, column: str) -> TagCheck:
    """May ``table.column`` be tagged ``non_personal``? Doubt: no."""
    from dms_executor.stated_values import column_classed_personal

    if lake is None or not Path(lake).is_file():
        return TagCheck(ok=False, code="unreadable")
    try:
        values = column_sample(Path(lake), table, column)
    except Exception:  # noqa: BLE001 - an unread column is an unchecked one
        return TagCheck(ok=False, code="unreadable")
    relation = str(table).split(".")[-1].strip()
    if column_classed_personal(relation, column, values):
        return TagCheck(ok=False, code="personal", kind=_kind(relation, column, values))
    return TagCheck(ok=True, code="clear", samples=(tuple(values),))


def check_non_personal_tag_on(lakes: Sequence[Path | None], table: str, column: str) -> TagCheck:
    """The tag check on every file a door can list from. Any None is unnamed: refused.

    The same file named twice is checked once. A personal verdict on any file wins
    over an unread one, so the steward is told the kind when there is one.
    """
    named = [lake for lake in lakes if lake is not None]
    if not named or len(named) != len(lakes):
        return TagCheck(ok=False, code="unreadable")
    seen: set[str] = set()
    refused: TagCheck | None = None
    samples: list[tuple[str, ...]] = []
    for lake in named:
        key = str(Path(lake).resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        check = check_non_personal_tag(lake, table, column)
        if check.code == "personal":
            return check
        if not check.ok and refused is None:
            refused = check
        samples.extend(check.samples)
    return refused or TagCheck(ok=True, code="clear", samples=tuple(samples))


def sample_digest(samples: Sequence[Sequence[str]]) -> str:
    """124c: sha256 of the per-lake samples the steward was shown, in order.

    The tag POST carries it. A sample that changed between preview and store has
    another digest, so the tag records only what the steward saw. Holds no value.
    """
    canon = json.dumps([list(s) for s in samples], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def refusal_text(table: str, column: str, check: TagCheck) -> str:
    """One sentence for the steward. Names the column and the kind, never a value."""
    where = f"{table}.{column}"
    if check.code == "personal":
        found = KIND_WORDS.get(check.kind or "", "personal data")
        return (
            f"{where} was not marked as not personal: its stored values include "
            f"{found}. Fix or remove those values first."
        )
    return f"{where} was not marked as not personal: its stored values could not be read."

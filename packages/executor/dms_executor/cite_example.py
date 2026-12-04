"""CITE-EXAMPLE-01 (dms#981). Default off.

On, an answer that a steward-approved verified example shaped lists that
example in the envelope as ``verified_examples``: its question and who
approved it. The stored SQL and the stored answer are never listed. The
example stays context for the model (DR-0012), it is not replayed here.

An example counts only when its row carries an approver. A row saved by a
user's Yes, or a system pick memory row, has none, and is not cited. Nothing
here decides what the model reads. It reports what ``retrieve_verified_examples``
already put in the prompt. Off, the envelope is untouched.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any

CITE_ENV = "DMS_CITE_EXAMPLE"
ENVELOPE_KEY = "verified_examples"
_ON = frozenset({"1", "true", "yes", "on"})
CITE_CAP = 3
# Written by the system, not by a person who approved the example.
_NOT_APPROVED = frozenset({"pick-memory"})


def cite_enabled(env: Any = None) -> bool:
    """True only when ``DMS_CITE_EXAMPLE`` is a true token. Unset is off."""
    src = os.environ if env is None else env
    return str(src.get(CITE_ENV) or "").strip().lower() in _ON


def cited_examples(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Question and approver for each approved example in the prompt."""
    from dms_executor.verified_queries import PROVENANCE_PICK

    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in rows:
        question = " ".join(str(row.get("question") or "").split())
        approver = str(row.get("actor") or "").strip()
        if not question or not approver or approver in _NOT_APPROVED:
            continue
        if row.get("provenance") == PROVENANCE_PICK or question in seen:
            continue
        seen.add(question)
        out.append({"question": question, "approver": approver})
        if len(out) >= CITE_CAP:
            break
    return out


def stamp_cited(env: dict[str, Any], cited: Sequence[Mapping[str, str]]) -> dict[str, Any]:
    """List the cited examples on a served answer. An abstain lists none."""
    if cite_enabled() and cited and env.get("abstained") is not True:
        env[ENVELOPE_KEY] = [dict(item) for item in cited]
    return env

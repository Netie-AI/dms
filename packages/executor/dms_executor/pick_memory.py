"""LEARN-PICKS-01 (dms#652, plan P22, ledger F-TBD-67). Confirmed picks become context.

Two flags, digit 1 only, default off:

* ``DMS_PICK_MEMORY``. A reading the user picked and that ran is kept for
  that Space only, in two places:

  - The verified-question store, provenance ``pick_confirmed``. Such a row is
    never replayed as an answer. It is a few-shot example only while this
    flag is on.
  - An ontology proposal (status ``proposed``, never served) when the reading
    is one aggregate over one table. That proposal is a measure carrying the
    chosen meaning and a literal-masked SQL skeleton. A steward confirms it
    through the proposal review (dms#283).

  On a later ask of the same question in the same Space, the probed reading
  whose SQL matches the remembered pick is served instead of asking again.
  That reading was written by the model this turn and ran this turn, so it is
  re-verified against the live columns, and a reading with no values is never
  served (CLAUDE.md rule 12). The answer is L2_VALIDATED and names the pick
  on the stamp: a pick never certifies alone.

* ``DMS_VQ_SKELETON``. Few-shot ranking compares the asked question with the
  stored questions after each stored question's own table names, column
  names and literals are masked, so an example is chosen for its shape and
  not for a shared entity name. Only the stored side is masked: masking the
  asked question would add a question-text rule site.

Both exclusions apply to pick rows. ``skills_quarantine`` filters every store
read and write. The #716 eval-question exclusion is applied to pick rows
whether or not ``DMS_FEEDBACK_LEARN`` is on, and fails closed: a named hash
file that cannot be used drops every pick row and refuses every pick write.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

PICK_ENV = "DMS_PICK_MEMORY"
SKELETON_ENV = "DMS_VQ_SKELETON"
SOURCE = "pick-memory"
_REMEMBERED_TEXT = "You picked this reading for this question before in this Space: "
_SLUG = re.compile(r"[^0-9a-z]+")
_MASK_NAME = "<name>"
_MASK_VALUE = "<value>"

logger = logging.getLogger(__name__)


def pick_memory_enabled() -> bool:
    return os.environ.get(PICK_ENV, "0").strip() == "1"


def skeleton_enabled() -> bool:
    return os.environ.get(SKELETON_ENV, "0").strip() == "1"


def eval_kept(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The #716 exclusion on stored questions. An unusable hash file keeps none."""
    from dms_executor.feedback_learn import eval_question_hashes, question_hash

    kept = list(rows)
    hashes, ok = eval_question_hashes()
    if not ok:
        logger.warning("pick_memory_eval_hashes_unusable")
        return []
    if not hashes:
        return kept
    return [row for row in kept if question_hash(str(row.get("question") or "")) not in hashes]


def _parse(sql: str) -> Any | None:
    from sqlglot import parse_one

    from dms_executor.demo_warehouse import SERVING_DIALECT

    try:
        return parse_one(sql or "", read=SERVING_DIALECT)
    except Exception:
        return None


def sql_skeleton(sql: str) -> str:
    """Canonical SQL with every literal masked. Empty when it does not parse."""
    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT

    tree = _parse(sql)
    if tree is None:
        return ""
    for node in list(tree.find_all(exp.Literal)):
        node.replace(exp.Placeholder())
    return " ".join(tree.sql(dialect=SERVING_DIALECT, normalize=True).split())


def masked_stored_text(stored: str, sql: str) -> str:
    """A stored example question with its own SQL's names and literals masked."""
    from sqlglot import exp

    tree = _parse(sql)
    if tree is None:
        return stored
    names = {
        str(node.name).casefold()
        for node in tree.find_all(exp.Table, exp.Column)
        if str(node.name or "").strip()
    }
    values = {
        str(node.this).casefold() for node in tree.find_all(exp.Literal) if str(node.this).strip()
    }
    out: list[str] = []
    for word in stored.split():
        bare = word.strip(".,;:!?'\"()").casefold()
        if bare in names or (bare.endswith("s") and bare[:-1] in names):
            out.append(_MASK_NAME)
        elif bare in values:
            out.append(_MASK_VALUE)
        else:
            out.append(word)
    return " ".join(out)


def _measure(text: str, sql: str) -> dict[str, Any] | None:
    """One aggregate over one table, no grouping. Anything else is not a measure."""
    from sqlglot import exp

    from dms_executor.demo_warehouse import SERVING_DIALECT

    tree = _parse(sql)
    if not isinstance(tree, exp.Select) or tree.args.get("group"):
        return None
    tables = {str(node.name) for node in tree.find_all(exp.Table) if node.name}
    if len(tables) != 1 or len(tree.expressions) != 1:
        return None
    projection = tree.expressions[0]
    inner = projection.this if isinstance(projection, exp.Alias) else projection
    if not isinstance(inner, exp.AggFunc):
        return None
    where = tree.args.get("where")
    slug = _SLUG.sub("_", text.casefold()).strip("_")[:48] or "picked_reading"
    return {
        "name": slug,
        "grain": next(iter(tables)),
        "expression": inner.sql(dialect=SERVING_DIALECT),
        "filter": where.this.sql(dialect=SERVING_DIALECT) if where is not None else None,
        "description": text,
        "meaning": text,
        "skeleton": sql_skeleton(sql),
        "additive": isinstance(inner, exp.Sum | exp.Count),
    }


def _file_definition(text: str, sql: str, space_id: str, actor: str) -> str | None:
    measure = _measure(text, sql)
    if measure is None:
        return None
    from dms_core.control_plane.onto_data import store_proposal

    body = {
        "status": "proposed",
        "served": False,
        "source": SOURCE,
        "vendor_sha": SOURCE,
        "provenance": {"role": "ontology", "source": SOURCE},
        "measures": [measure],
    }
    stored = store_proposal(body, created_by=actor, space_id=space_id)
    if stored.get("served") or stored.get("status") != "proposed":
        raise RuntimeError("proposal_served")
    version = stored.get("version_id")
    return str(version) if version else None


def record_pick(
    reading: Mapping[str, Any],
    env: dict[str, Any],
    *,
    dialect: str | None,
    actor: str = SOURCE,
) -> dict[str, Any] | None:
    """Keep a pick that ran. None when off, abstained, Space-less or excluded."""
    if not pick_memory_enabled() or not isinstance(env, dict):
        return None
    if env.get("abstained") is True or str(env.get("badge") or "") == "ABSTAIN":
        return None
    space_id = reading.get("space_id")
    question = str(reading.get("question") or "").strip()
    sql = str(reading.get("sql") or "").strip()
    text = str(reading.get("text") or "").strip()
    if not isinstance(space_id, str) or not space_id.strip() or not question or not sql:
        return None
    if not eval_kept([{"question": question}]):
        return None
    raw_wh = reading.get("warehouse")
    warehouse = Path(raw_wh) if isinstance(raw_wh, str) and raw_wh.strip() else None
    from dms_executor.verified_queries import save_pick_example

    out: dict[str, Any] = {"example": None, "definition": None}
    try:
        row = save_pick_example(
            question=question, sql=sql, space_id=space_id, warehouse=warehouse, dialect=dialect
        )
        out["example"] = (row or {}).get("asset_id")
    except Exception:
        logger.warning("pick_memory_example_not_stored")
    try:
        out["definition"] = _file_definition(text or question, sql, space_id, actor)
    except Exception:
        logger.warning("pick_memory_definition_not_filed")
    stamps = env.get("assumptions")
    if isinstance(stamps, list):
        stamps.append("pick_memory:example_kept" if out["example"] else "pick_memory:not_kept")
        stamps.append(
            "pick_memory:definition_proposed"
            if out["definition"]
            else "pick_memory:definition_not_filed"
        )
    return out


def remembered_reading(
    question: str,
    runnable: list[dict[str, Any]],
    *,
    space_id: str | None,
    warehouse: Path | None,
) -> dict[str, Any] | None:
    """This turn's probed reading that matches the Space's remembered pick."""
    if not pick_memory_enabled() or not isinstance(space_id, str) or not space_id.strip():
        return None
    from dms_executor.askback_diff import _has_values
    from dms_executor.skills_quarantine import item_content_hash
    from dms_executor.verified_queries import pick_rows

    try:
        picks = pick_rows(question, space_id=space_id, warehouse=warehouse)
    except Exception:
        logger.warning("pick_memory_unreadable")
        return None
    wanted = {item_content_hash(str(row.get("sql") or "")) for row in picks}
    for item in runnable:
        # F-TBD-115: a pick is kept as the SQL that ran; a card keeps what was written.
        written = item_content_hash(str(item.get("sql") or ""))
        ran = item_content_hash(str(item.get("run_sql") or item.get("sql") or ""))
        if written not in wanted and ran not in wanted:
            continue
        if _has_values(list(item.get("rows") or [])):
            return item
    return None


def remembered_text(reading_text: str) -> str:
    return _REMEMBERED_TEXT + reading_text

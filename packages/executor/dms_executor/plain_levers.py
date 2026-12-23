"""Plain-path accuracy levers. Two flags, the digit 1 only, default off.

The plain path (``plain_path.run_plain``) answers first under the product
settings, and before this module it read none of the finished context
modules. This module feeds two of them into the plain path's first user
message. It adds context only: it does not change a check, a refusal rule,
the tool loop or output shaping, and nothing here writes SQL or an answer.

``DMS_PLAIN_VQ``
  The Space's verified question and SQL pairs most similar to the question
  (``verified_queries.retrieve_verified_examples``: BM25, or an embedding
  when one is passed) are added to ``<examples>`` as few-shot context. They
  are never executed or served. An example is dropped when:

  - its question is the asked question (normalized). A benchmark question
    never retrieves its own gold pair, with or without a hash file;
  - its question is in the #716 eval hash file
    (``DMS_EVAL_QUESTION_HASHES_FILE``). A named file that cannot be used
    drops every example (fail closed);
  - its SQL fails the plain path's own read checks on the current grants
    (``ai_floor_direct.check_sql``) or its join check (rule 16). A revoked
    grant therefore drops the example;
  - its question or SQL carries a personal value: a literal bound to a PII
    column, a literal whose value classifies as PII, or free text the mask
    would rewrite. Doubt drops the example.

  ``DMS_EVAL_MODE=1`` reads no store, so nothing is added.

``DMS_PLAIN_VALUE_LINK``
  Value linking (``value_link.hint_lines``) matches the question's literals
  against the stored values of positively cleared, granted columns and adds
  the matched ``table.column=value`` lines (and named numeric or date
  ranges) as a ``<value_hints>`` block. A line on a column or value that
  classifies as PII is dropped.

Off, :func:`user_content` returns ``plain_path._user_block`` unchanged, so
the prompt is byte-for-byte what it was. No word, phrase or regex rule
decides anything here (DR-0012).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from dms_executor.demo_warehouse import SERVING_DIALECT

VQ_FLAG = "DMS_PLAIN_VQ"
VALUE_LINK_FLAG = "DMS_PLAIN_VALUE_LINK"
# ponytail: verified_queries' own k (3). Upgrade: a caller token budget.
EXAMPLE_LIMIT = 3
_QUESTION_TAG = "\n<question>\n"
_VQ_LEAD = (
    "Verified examples from this Space (context only: write new SQL for the "
    "question below; never copy a figure):"
)
_VALUE_LEAD = (
    "Stored column values that match words in the question "
    "(table.column=value, or table.column=min..max). Filter on the exact "
    "stored value."
)

logger = logging.getLogger(__name__)


def vq_enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_PLAIN_VQ`` is the digit 1."""
    source = os.environ if env is None else env
    return str(source.get(VQ_FLAG) or "").strip() == "1"


def value_link_enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_PLAIN_VALUE_LINK`` is the digit 1."""
    source = os.environ if env is None else env
    return str(source.get(VALUE_LINK_FLAG) or "").strip() == "1"


def user_content(
    question: str,
    examples: str,
    *,
    warehouse: Path | None,
    grants: set[str],
    space_id: str | None,
    mapped: Mapping[str, Any],
) -> str:
    """The plain path's first user message. Both flags off: ``_user_block``."""
    from dms_executor.plain_path import _user_block, _xml

    vq_on = vq_enabled()
    link_on = value_link_enabled()
    if not vq_on and not link_on:
        return _user_block(question, examples)
    merged = examples
    if vq_on:
        block = verified_examples(
            question, warehouse=warehouse, grants=grants, space_id=space_id, mapped=mapped
        )
        if block:
            head = examples.strip()
            merged = f"{head}\n\n{block}" if head else block
    content = _user_block(question, merged)
    if link_on:
        hints = value_hints(question, warehouse=warehouse, grants=grants, mapped=mapped)
        if hints:
            before, tag, after = content.partition(_QUESTION_TAG)
            content = before + "\n<value_hints>\n" + _xml(hints) + "\n</value_hints>" + tag + after
    return content


# ---------------------------------------------------------------- examples
def verified_examples(
    question: str,
    *,
    warehouse: Path | None,
    grants: set[str],
    space_id: str | None,
    mapped: Mapping[str, Any],
) -> str:
    """Few-shot text from the verified store. Empty when nothing is safe to show."""
    from dms_executor.eval_mode import blocks_memory
    from dms_executor.lake_registry import SERVING_ERRORS
    from dms_executor.verified_queries import (
        examples_text,
        normalize_verified_question,
        retrieve_verified_examples,
    )

    if blocks_memory() or warehouse is None or not (question or "").strip():
        return ""
    dialect = str(mapped.get("dialect") or "") or None
    try:
        rows = retrieve_verified_examples(
            question,
            space_id=space_id,
            warehouse=Path(warehouse),
            grantable=set(grants),
            dialect=dialect,
            force=True,
            seed=False,
            exclude_question=question,
        )
    except SERVING_ERRORS:
        raise
    except Exception:  # noqa: BLE001 - a store miss is no examples, not a refusal
        logger.warning("plain_vq_retrieve_unavailable")
        return ""
    own = normalize_verified_question(question)
    # Import rows join after ranking, so the self check runs here as well.
    rows = [
        row for row in rows if normalize_verified_question(str(row.get("question") or "")) != own
    ]
    rows = _eval_kept(rows)
    kept = [
        row for row in rows if example_safe(row, grants=grants, space_id=space_id, mapped=mapped)
    ]
    text = examples_text(kept[:EXAMPLE_LIMIT])
    return f"{_VQ_LEAD}\n{text}" if text else ""


def _eval_kept(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """#716 eval-question exclusion. An unusable hash file keeps none."""
    from dms_executor.pick_memory import eval_kept

    return eval_kept(rows)


def example_safe(
    row: Mapping[str, Any],
    *,
    grants: set[str],
    space_id: str | None,
    mapped: Mapping[str, Any],
) -> bool:
    """True when the example passes the plain path's checks and carries no PII."""
    from dms_executor.ai_floor_direct import check_sql
    from dms_executor.plain_path import _evaluate_join_and_union

    question = str(row.get("question") or "")
    sql = str(row.get("sql") or "").strip()
    if not question.strip() or not sql:
        return False
    dialect = str(mapped.get("dialect") or SERVING_DIALECT)
    try:
        if check_sql(sql, dialect, set(grants)) is not None:
            return False
        join, _bases, _choices = _evaluate_join_and_union(sql, space_id=space_id, mapped=mapped)
        if join:
            return False
        return _pii_free(question, sql, dialect)
    except Exception:  # noqa: BLE001 - doubt drops the example
        return False


def _pii_free(question: str, sql: str, dialect: str) -> bool:
    from dms_core.pii import column_is_pii, mask_payload
    from sqlglot import exp, parse_one

    for text in (question, sql):
        if mask_payload(text=text)["text"] != text:
            return False
    read = "sqlite" if dialect == "sqlite" else SERVING_DIALECT
    try:
        tree = parse_one(sql, read=read)
    except Exception:  # noqa: BLE001
        return False
    if tree is None:
        return False
    for literal in tree.find_all(exp.Literal):
        column = _bound_column(literal)
        if column_is_pii(column, [literal.this]):
            return False
    return True


def _bound_column(literal: Any) -> str:
    """The column a literal is compared with, or ``""`` when there is none."""
    from sqlglot import exp

    node = literal.parent
    while node is not None and not isinstance(node, (exp.Predicate, exp.Select)):
        node = node.parent
    if isinstance(node, exp.Predicate):
        found = node.find(exp.Column)
        if found is not None:
            return str(found.name or "")
    return ""


# ---------------------------------------------------------------- values
def value_hints(
    question: str,
    *,
    warehouse: Path | None,
    grants: set[str],
    mapped: Mapping[str, Any],
) -> str:
    """Matched ``table.column=value`` lines, one per line. Empty on no match."""
    from dms_core.pii import column_is_pii

    from dms_executor.lake_registry import SERVING_ERRORS
    from dms_executor.plain_path import _is_granted
    from dms_executor.value_link import hint_lines, take_tie

    if warehouse is None or not (question or "").strip():
        return ""
    dialect = str(mapped.get("dialect") or SERVING_DIALECT)
    try:
        lines = hint_lines(
            question, warehouse=Path(warehouse), grantable=set(grants), dialect=dialect
        )
    except SERVING_ERRORS:
        raise
    except Exception:  # noqa: BLE001 - a profile miss is no hints
        logger.warning("plain_value_link_unavailable")
        lines = []
    finally:
        # The tie flag belongs to the floor's self-consistency lever. The plain
        # path does not read it, so it must not leak into a later lane.
        take_tie()
    kept: list[str] = []
    for line in lines:
        key, sep, value = line.partition("=")
        table, dot, column = key.rpartition(".")
        if not sep or not dot or not table or not column:
            continue
        if not _is_granted(table, set(grants), dialect):
            continue
        parts = value.split("..", 1) if ".." in value else [value]
        if column_is_pii(column, parts, table=table):
            continue
        kept.append(line)
    if not kept:
        return ""
    return _VALUE_LEAD + "\n" + "\n".join(kept)


__all__ = [
    "EXAMPLE_LIMIT",
    "VALUE_LINK_FLAG",
    "VQ_FLAG",
    "example_safe",
    "user_content",
    "value_hints",
    "value_link_enabled",
    "verified_examples",
    "vq_enabled",
]

"""Per-company playbook for the playbook agent (``DMS_PLAYBOOK_AGENT``).

A playbook is the approved context one Space answers from: company rules,
business definitions, column descriptions, value examples, join paths, date
formats, and approved question-to-SQL examples. The consultant fills one file
per customer (``docs/PLAYBOOK.md``). The agent loads it into a cached system
prefix.

Approved company rules from ``DMS_COMPANY_RULES`` join the same prefix, all of
them up to the 24,000 character budget (PR 1164). Ranking runs only past that
budget. The Space's current company documents join the same prefix, within
their own 24,000 character budget, so a definition the extractor did not turn
into a rule is still in context.

The playbook is context. It does not write the answer.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

FORMAT = "playbook/1"
FLAG = "DMS_PLAYBOOK_AGENT"
DIR_ENV = "DMS_PLAYBOOK_DIR"
#: Same budget PR 1164 uses for the company-rules block.
RULES_CHARS = 24_000
#: Company documents (SOPs, definitions) already attached to the Space.
DOCS_CHARS = 24_000

_SECTIONS = (
    "rules",
    "definitions",
    "columns",
    "value_examples",
    "joins",
    "date_formats",
    "examples",
)


def enabled(env: Mapping[str, Any] | None = None) -> bool:
    """True only when ``DMS_PLAYBOOK_AGENT`` is the digit 1. Unset is off."""
    bag = os.environ if env is None else env
    raw = bag.get(FLAG) if isinstance(bag, Mapping) else None
    return str(raw or "").strip() == "1"


def playbook_dir() -> Path:
    override = os.environ.get(DIR_ENV, "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[3] / "playbooks"


def playbook_path(space_id: str | None) -> Path | None:
    """``<dir>/<space>.yaml`` then ``<dir>/default.yaml``. None when neither exists."""
    root = playbook_dir()
    names: list[str] = []
    sid = (space_id or "").strip()
    if sid:
        names.append(sid)
    names.append("default")
    for name in names:
        for suffix in (".yaml", ".yml"):
            path = root / f"{name}{suffix}"
            if path.is_file():
                return path
    return None


def empty() -> dict[str, Any]:
    return {
        "format": FORMAT,
        "company": "",
        "space": "",
        "rules": [],
        "definitions": [],
        "columns": [],
        "value_examples": [],
        "joins": [],
        "date_formats": [],
        "examples": [],
        "rules_left_out": 0,
    }


def load_file(path: Path) -> dict[str, Any]:
    """Read one playbook file. Unknown keys are ignored. A bad file raises ValueError."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("playbook_not_a_mapping")
    fmt = str(raw.get("format") or FORMAT).strip()
    if fmt != FORMAT:
        raise ValueError(f"playbook_format:{fmt}")
    out = empty()
    out["company"] = str(raw.get("company") or "").strip()
    out["space"] = str(raw.get("space") or "").strip()
    for key in _SECTIONS:
        items = raw.get(key) or []
        if not isinstance(items, list):
            raise ValueError(f"playbook_{key}_not_a_list")
        out[key] = [dict(item) for item in items if isinstance(item, Mapping)]
    return out


def _rule_text(rule: Mapping[str, Any]) -> str:
    return str(rule.get("text") or rule.get("quote") or "").strip()


def _rule_id(rule: Mapping[str, Any], index: int) -> str:
    return str(rule.get("id") or rule.get("rule_id") or f"R{index}").strip() or f"R{index}"


def pack_rules(
    rules: Sequence[Mapping[str, Any]], *, budget: int = RULES_CHARS
) -> tuple[list[dict[str, Any]], int]:
    """Keep every rule while the rendered block fits. Past the budget, keep file order."""
    packed: list[dict[str, Any]] = []
    for index, rule in enumerate(rules, 1):
        text = _rule_text(rule)
        if not text:
            continue
        item = {"id": _rule_id(rule, index), "text": text}
        trial = packed + [item]
        if len(_rules_block(trial, left_out=0)) <= budget:
            packed = trial
    return packed, max(0, len([r for r in rules if _rule_text(r)]) - len(packed))


def _rules_block(rules: Sequence[Mapping[str, Any]], *, left_out: int) -> str:
    lines = ["<company_rules>"]
    for rule in rules:
        rid = _xml_attr(str(rule.get("id") or ""))
        lines.append(f'  <rule id="{rid}">{_xml(str(rule.get("text") or ""))}</rule>')
    if left_out:
        lines.append(f"  <left_out>{left_out} approved rules were not sent.</left_out>")
    lines.append("</company_rules>")
    return "\n".join(lines)


def approved_company_rules(space_id: str | None) -> list[dict[str, Any]]:
    """Live approved rules when ``DMS_COMPANY_RULES=1``. Empty when the flag is off."""
    try:
        from dms_executor import company_rules
    except ImportError:
        return []
    if not company_rules.enabled():
        return []
    try:
        rows = company_rules.approved_rules(space_id)
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        text = str(row.get("quote") or row.get("text") or "").strip()
        if text:
            out.append({"id": str(row.get("rule_id") or ""), "text": text})
    return out


def load(
    space_id: str | None,
    *,
    schema_text: str = "",
    ontology_text: str = "",
) -> dict[str, Any]:
    """The playbook for this Space: the file, then approved company rules, then schema."""
    path = playbook_path(space_id)
    book = load_file(path) if path is not None else empty()
    file_rules = list(book.get("rules") or [])
    live = approved_company_rules(space_id)
    seen = {_rule_text(r) for r in file_rules}
    merged = file_rules + [r for r in live if _rule_text(r) not in seen]
    packed, left = pack_rules(merged)
    book["all_rules"] = merged
    book["rules"] = packed
    book["rules_left_out"] = left
    book["schema_text"] = schema_text
    book["ontology_text"] = ontology_text
    docs, docs_left = space_documents(space_id)
    book["documents"] = docs
    book["documents_left_out"] = docs_left
    book["rule_flags"] = group_rule_flags(merged, docs)
    if path is not None:
        book["path"] = str(path)
    return book


def render(book: Mapping[str, Any]) -> str:
    """Stable XML prefix. Byte-identical for the same playbook, so caching works."""
    parts = [
        "<playbook>",
        f"  <company>{_xml(str(book.get('company') or ''))}</company>",
        f"  <space>{_xml(str(book.get('space') or ''))}</space>",
    ]
    parts.append(
        _rules_block(book.get("rules") or [], left_out=int(book.get("rules_left_out") or 0))
    )
    parts.append(_list_block("definitions", book.get("definitions") or [], ("name", "text")))
    parts.append(_list_block("columns", book.get("columns") or [], ("table", "column", "text")))
    parts.append(_values_block(book.get("value_examples") or []))
    parts.append(_list_block("joins", book.get("joins") or [], ("left", "right", "text")))
    parts.append(
        _list_block("date_formats", book.get("date_formats") or [], ("table", "column", "format"))
    )
    parts.append(_examples_block(book.get("examples") or []))
    parts.append(
        _documents_block(
            book.get("documents") or [],
            left_out=int(book.get("documents_left_out") or 0),
        )
    )
    parts.append(_flags_block(book.get("rule_flags") or []))
    schema = str(book.get("schema_text") or "").strip()
    if schema:
        parts.append("<schema>\n" + _xml(schema) + "\n</schema>")
    onto = str(book.get("ontology_text") or "").strip()
    if onto:
        parts.append("<ontology>\n" + _xml(onto) + "\n</ontology>")
    parts.append("</playbook>")
    return "\n".join(parts)


def space_documents(space_id: str | None) -> tuple[list[dict[str, str]], int]:
    """Passages from the Space's current company documents, within ``DOCS_CHARS``.

    These are the SOPs and definitions a steward attached. Approved rules are a
    subset. The prefix carries the documents so a sentence the extractor did
    not turn into a rule is still in context. Eval questions are never read.
    """
    if not space_id:
        return [], 0
    try:
        from dms_executor import company_rules
    except ImportError:
        return [], 0
    if not company_rules.enabled():
        return [], 0
    try:
        rows = _document_passages(space_id)
    except Exception:
        return [], 0
    packed: list[dict[str, str]] = []
    used = 0
    left = 0
    for row in rows:
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        if used + len(text) > DOCS_CHARS and packed:
            left += 1
            continue
        packed.append({"file": str(row.get("file") or ""), "text": text})
        used += len(text)
    return packed, left


def _document_passages(space_id: str) -> list[dict[str, str]]:
    from dms_executor import company_rules

    sid = company_rules._space(space_id)

    def run(con: Any) -> list[Any]:
        return con.execute(
            f"""
            SELECT d.filename, p.idx, p.text
            FROM {company_rules._DOCS} d
            JOIN {company_rules._PASSAGES} p ON p.doc_id = d.doc_id
            WHERE d.space_id = ? AND d.replaced_by IS NULL
            ORDER BY d.filename, p.idx
            """,
            [sid],
        ).fetchall()

    raw = company_rules._read(company_rules._db(None), run, missing=[])
    out: list[dict[str, str]] = []
    for filename, _idx, text in raw:
        masked = company_rules.masked(str(text or ""))
        if masked.strip():
            out.append({"file": str(filename or ""), "text": masked})
    return out


def _documents_block(docs: Sequence[Mapping[str, Any]], *, left_out: int) -> str:
    lines = ["<documents>"]
    for doc in docs:
        name = _xml_attr(str(doc.get("file") or ""))
        lines.append(f'  <passage file="{name}">{_xml(str(doc.get("text") or ""))}</passage>')
    if left_out:
        lines.append(f"  <left_out>{left_out} passages were not sent.</left_out>")
    lines.append("</documents>")
    return "\n".join(lines)


def group_rule_flags(
    rules: Sequence[Mapping[str, Any]],
    documents: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Flag a generated complement rule that drops a document exception.

    A complement rule defines a group as every other X, or as every X except
    one named value. The rule text is not rewritten. A human approves or
    rejects the flag.
    """
    flags: list[dict[str, str]] = []
    passages = [str(doc.get("text") or "") for doc in documents]
    for rule in rules:
        text = str(rule.get("text") or rule.get("quote") or "")
        if not _is_complement_rule(text):
            continue
        rule_fold = text.casefold()
        rule_words = set(_words(text))
        for passage in passages:
            fold = passage.casefold()
            if not any(mark in fold for mark in ("except", "separately", "own line")):
                continue
            if fold in rule_fold or passage.strip() in text:
                continue
            missing = [
                word
                for word in _words(passage)
                if word not in _FLAG_SKIP and len(word) > 2 and word not in rule_words
            ]
            if not missing:
                continue
            flags.append(
                {
                    "id": str(rule.get("id") or ""),
                    "rule": text,
                    "document": passage.strip(),
                    "why": (
                        "The rule defines a group as the rest, and the source "
                        "document names an exception the rule does not."
                    ),
                }
            )
    return flags


def _is_complement_rule(text: str) -> bool:
    fold = f" {text.casefold()} "
    if "every other" in fold:
        return True
    return " except " in fold and (" every " in fold or " all " in fold or " each " in fold)


_FLAG_SKIP = {
    "every",
    "other",
    "the",
    "and",
    "for",
    "with",
    "from",
    "that",
    "this",
    "means",
    "reported",
    "separately",
    "except",
    "line",
    "own",
    "all",
    "each",
}


def _words(text: str) -> list[str]:
    word = []
    out: list[str] = []
    for ch in text.casefold():
        if ch.isalnum():
            word.append(ch)
        elif word:
            out.append("".join(word))
            word = []
    if word:
        out.append("".join(word))
    return out


def _flags_block(flags: Sequence[Mapping[str, Any]]) -> str:
    lines = ["<rule_flags>"]
    for flag in flags:
        rid = _xml_attr(str(flag.get("id") or ""))
        lines.append(
            f'  <flag id="{rid}">{_xml(str(flag.get("why") or ""))} '
            f'{_xml(str(flag.get("document") or ""))}</flag>'
        )
    lines.append("</rule_flags>")
    return "\n".join(lines)


def lookup_rule(book: Mapping[str, Any], query: str) -> list[dict[str, Any]]:
    needle = (query or "").strip().casefold()
    hits: list[dict[str, Any]] = []
    for rule in book.get("all_rules") or book.get("rules") or []:
        blob = f"{rule.get('id', '')} {rule.get('text', '')}".casefold()
        if not needle or needle in blob:
            hits.append({"id": rule.get("id"), "text": rule.get("text")})
    return hits[:12]


def lookup_example(book: Mapping[str, Any], query: str) -> list[dict[str, Any]]:
    needle = (query or "").strip().casefold()
    hits: list[dict[str, Any]] = []
    for example in book.get("examples") or []:
        blob = f"{example.get('question', '')} {example.get('sql', '')}".casefold()
        if not needle or needle in blob:
            hits.append(
                {
                    "question": example.get("question"),
                    "sql": example.get("sql"),
                }
            )
    return hits[:8]


def _list_block(tag: str, items: Sequence[Mapping[str, Any]], keys: tuple[str, ...]) -> str:
    lines = [f"<{tag}>"]
    for item in items:
        attrs = " ".join(
            f'{key}="{_xml_attr(str(item.get(key) or ""))}"' for key in keys if key != "text"
        )
        body = _xml(str(item.get("text") or item.get(keys[-1]) or ""))
        if attrs:
            lines.append(f"  <item {attrs}>{body}</item>")
        else:
            lines.append(f"  <item>{body}</item>")
    lines.append(f"</{tag}>")
    return "\n".join(lines)


def _values_block(items: Sequence[Mapping[str, Any]]) -> str:
    lines = ["<value_examples>"]
    for item in items:
        values = item.get("values") or []
        shown = ", ".join(str(v) for v in values) if isinstance(values, list) else str(values)
        lines.append(
            '  <item table="{table}" column="{column}">{values}</item>'.format(
                table=_xml_attr(str(item.get("table") or "")),
                column=_xml_attr(str(item.get("column") or "")),
                values=_xml(shown),
            )
        )
    lines.append("</value_examples>")
    return "\n".join(lines)


def _examples_block(items: Sequence[Mapping[str, Any]]) -> str:
    lines = ["<examples>"]
    for item in items:
        lines.append("  <example>")
        lines.append(f"    <question>{_xml(str(item.get('question') or ''))}</question>")
        lines.append(f"    <sql>{_xml(str(item.get('sql') or ''))}</sql>")
        lines.append("  </example>")
    lines.append("</examples>")
    return "\n".join(lines)


def _xml(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _xml_attr(text: str) -> str:
    return _xml(text).replace('"', "&quot;")

"""Single constructor for the customer-facing answer envelope (Phase 0).

Every path that builds an ask envelope — live Cortex map or demo router —
must call ``build_answer_envelope``. AST invariants fail the build otherwise.

E1–E9 live in ``assert_envelope_valid``. E13 (ONTOLOGY-AUDIT-01) stamps
include / exclude / unsure on every envelope; missing or COMPLETE is illegal.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from dms_core.pii import fail_closed_mask_payload, mask_unknown_keys

from dms_executor import executed_trace
from dms_executor.bronze import (
    relabel_row_headers,
    stamp_contributing_source_watermarks,
    unicode_ident_enabled,
)
from dms_executor.demo_warehouse import DEMO_TABLES, RESERVED_PARAM_AS_OF, clear_engine_clock
from dms_executor.plain_reasons import EMPTY_RESULT, plain_text

ALLOWED_BADGES = frozenset(
    {
        "L0_CERTIFIED",
        "L1_GOVERNED_METRIC",
        "L2_VALIDATED",
        "L2_ANOMALOUS",
        "AI_SQL_RAN",
        "ABSTAIN",
    }
)

_BADGE_MAP = {
    "certified": "L0_CERTIFIED",
    "certified_metric": "L0_CERTIFIED",
    "governed_metric": "L1_GOVERNED_METRIC",
    "catalog": "L1_GOVERNED_METRIC",  # META-01 semantic browse — not FreeRoute SQL
    "query_skill": "L2_VALIDATED",
    "session": "L2_VALIDATED",
    "generated": "L2_VALIDATED",
    "l2_validated": "L2_VALIDATED",
    "l2_anomalous": "L2_ANOMALOUS",
    "abstain": "ABSTAIN",
    "blocked": "ABSTAIN",
    # Contract 1.7.0: cited from the Space's documents. Not governed data, so
    # never L0/L1; the doc-RAG lane's amber "check sources" badge.
    "document": "L2_VALIDATED",
    # Contract 1.5.0: Cortex is asking, not answering. No figure is served; the
    # offer rides on envelope.reconfirm.
    "reconfirm": "ABSTAIN",
}

#: Route of a Cortex ``document`` answer on the envelope. Its source cards cite
#: passages, not rows, so E7 does not ask them for a drillthrough token.
DOCUMENT_ROUTE = "document"
_DOCUMENT_CARD_KINDS = frozenset({"pdf"})

_NUMBER_IN_TEXT = re.compile(
    r"(?<![A-Za-z0-9_])(-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+\.\d+|-?\d+)(?![A-Za-z0-9_])"
)

_EXT_KIND = {
    ".pdf": "pdf",
    ".csv": "csv",
    ".txt": "csv",
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
    ".parquet": "parquet",
}

_DOC_ROUTE_KINDS = frozenset({"doc_rag", "document", "rag", "document_retrieval"})


_SQL_COMMENT = re.compile(r"--[^\n]*")
_SQL_RELATION = re.compile(r"\b(?:from|join)\s+([a-zA-Z_][\w.]*)", re.I)
_SQL_CTE_DEF = re.compile(r"(?:\bwith(?:\s+recursive)?|,)\s*([a-zA-Z_]\w*)\s+as\s*\(", re.I)

# Sheet-class scopes that disagree on category totals in the hostile pack
# (Sales vs Wide_Fill ~2x). Used only for F32 demote — not intent/typo fix.
_SHEET_CLASS = re.compile(
    r"(?P<stem>.+?)[_/](?P<sheet>sales|wide_fill|widefill)(?:\.[a-z0-9]+)?$",
    re.I,
)
_EXPLICIT_SHEET = re.compile(
    r"\bsheets?\s*[:=]?\s*(sales|wide_?fill)\b"
    r"|\bon\s+the\s+(sales|wide_?fill)\s+sheet\b"
    r"|\b(sales|wide_?fill)\s+sheet\b",
    re.I,
)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_sheet_token(raw: str) -> str:
    t = raw.lower().replace("-", "_")
    return "wide_fill" if t in {"widefill", "wide_fill"} else t


def _bare_label(label: str) -> str:
    name = str(label or "").strip().replace("\\", "/")
    if "/" in name:
        name = name.rsplit("/", 1)[-1]
    if name.lower().startswith("bronze."):
        name = name.split(".", 1)[-1]
    return name


def _is_bronze_label(label: str) -> bool:
    """True when the label is an ingest relation (schema ``bronze``), not a lake fact."""
    n = str(label or "").strip().lower().replace("\\", "/")
    if n.startswith("bronze.") or n.startswith("bronze/"):
        return True
    parts = n.replace("/", ".").split(".")
    return any(p == "bronze" for p in parts[:-1])


_DEMO_LAKE = frozenset(t.lower() for t in DEMO_TABLES)


def _relation_bare(name: str) -> str:
    n = str(name or "").strip().strip('"').strip("`").strip("[]").lower()
    return n.rsplit(".", 1)[-1]


def _is_demo_lake_relation(name: str) -> bool:
    """Demo warehouse facts, including Cortex ``warehouse_<table>`` aliases.

    Live leftover text named warehouse_inventory / warehouse_suppliers as
    competing 'sheets'. They share a token prefix; they are not workbook sheets.
    """
    bare = _relation_bare(name)
    if bare in _DEMO_LAKE:
        return True
    prefix = "warehouse_"
    if bare.startswith(prefix) and bare[len(prefix) :] in _DEMO_LAKE:
        return True
    return False


def _sql_is_demo_lake_only(sql: str | None) -> bool:
    """True when executed SQL only reads demo warehouse facts (not bronze sheets).

    cq_spend_by_country / stock-by-category are lake metrics. F32 is a workbook
    sheet-shape conflict. A Space grant that also holds an upload, or Cortex
    column-card ``container_member`` labels, must not demote the lake ranking.
    """
    cited = _sql_cited_labels(sql)
    if not cited:
        return False
    for rel in cited:
        low = str(rel).strip().strip('"').strip("`").lower()
        if _is_bronze_label(low) or low.startswith("bronze.") or ".bronze." in low:
            return False
        if not _is_demo_lake_relation(low):
            return False
    return True


def _f32_source_scope_labels(sources: list[dict[str, Any]]) -> list[str]:
    """Workbook/sheet labels from provenance cards. Column cards are not sheets."""
    out: list[str] = []
    for src in sources:
        container = str(src.get("container") or "").strip()
        if container and not _is_demo_lake_relation(container):
            out.append(container)
        member = str(src.get("member") or "").strip()
        if not member:
            continue
        combined = f"{container}_{member}" if container else member
        # Sales / Wide_Fill members are sheet class. sku / category / country are not.
        if _sheet_class_of(member) is None and _sheet_class_of(combined) is None:
            continue
        out.append(combined)
    return out


def _sheet_class_of(label: str) -> str | None:
    bare = _bare_label(label)
    m = _SHEET_CLASS.search(bare.replace("-", "_"))
    if m:
        return _norm_sheet_token(m.group("sheet"))
    low = bare.lower().replace("-", "_")
    if low in {"sales", "wide_fill", "widefill"}:
        return _norm_sheet_token(low)
    if "wide_fill" in low or "widefill" in low:
        return "wide_fill"
    # Trailing _Sales / :: Sales member — avoid matching demo "transactions".
    if re.search(r"(^|[_:\s])sales($|\.)", low):
        return "sales"
    return None


def _workbook_stem(label: str) -> str:
    bare = _bare_label(label)
    m = _SHEET_CLASS.search(bare.replace("-", "_"))
    if m:
        return m.group("stem").lower()
    # Strip common extensions only.
    for ext in (".xlsx", ".xlsm", ".csv", ".parquet"):
        if bare.lower().endswith(ext):
            return bare[: -len(ext)].lower()
    return bare.lower()


def competing_category_scopes(
    labels: list[str] | None,
) -> list[str]:
    """Labels that form alternate category-total scopes (Sales vs Wide_Fill class).

    Same workbook with both sheet classes, or two+ distinct sales-class
    workbooks/files. Empty when there is nothing to disagree about.
    """
    items = [str(x) for x in (labels or []) if x]
    if len(items) < 2:
        return []
    classed: list[tuple[str, str, str]] = []
    for lab in items:
        sheet = _sheet_class_of(lab)
        if not sheet:
            continue
        classed.append((lab, _workbook_stem(lab), sheet))
    if len(classed) < 2:
        # No label carries a *named* sheet class. Fall back to name shape, which
        # is what a real customer workbook looks like.
        return _sheet_siblings(items)
    # Same stem, different sheet class → classic Sales vs Wide_Fill trap.
    by_stem: dict[str, set[str]] = {}
    for _, stem, sheet in classed:
        by_stem.setdefault(stem, set()).add(sheet)
    conflict_stems = {s for s, sheets in by_stem.items() if len(sheets) >= 2}
    out: list[str] = []
    if conflict_stems:
        for lab, stem, _ in classed:
            if stem in conflict_stems:
                out.append(lab)
        return list(dict.fromkeys(out))
    # Cross-file: two+ sales-class scopes (or two+ wide_fill) from different stems.
    stems = {stem for _, stem, _ in classed}
    if len(stems) >= 2:
        return list(dict.fromkeys(lab for lab, _, _ in classed))
    return []


_SQL_LANDING = "<sql source>"


def _landing_files(labels: Any) -> dict[str, str]:
    """Label -> the uploaded file it was landed from, or ``_SQL_LANDING``.

    Read from the ingest registry. A label the registry does not know is left
    out, so name shape still decides for it. An unreadable registry is ``{}``.
    """
    from dms_executor.lake_registry import ServingDeadlineExceeded, ServingWaitCancelled

    try:
        from dms_executor.bronze import lookup_ingest_watermarks

        marks = lookup_ingest_watermarks()
    except (ServingDeadlineExceeded, ServingWaitCancelled):
        raise
    except Exception:  # noqa: BLE001 - no registry: name shape decides
        return {}
    by_name = {str(k).lower(): v for k, v in marks.items()}
    out: dict[str, str] = {}
    for lab in labels:
        rec = by_name.get(f"bronze.{_bare_label(lab).lower()}")
        if not isinstance(rec, dict):
            continue
        if str(rec.get("source_kind") or "").lower() == "sql":
            out[lab] = _SQL_LANDING
        elif rec.get("source"):
            out[lab] = str(rec["source"])
    return out


def _sheet_siblings(labels: list[str]) -> list[str]:
    """Labels that are different sheets of the same workbook, by name shape alone.

    The named-class path above only recognises sheets called ``Sales`` or
    ``Wide_Fill``, because it was built against one fixture family. In production
    the labels are granted table names (``Executor.live_ask`` passes
    ``sorted(acl.row_predicates)`` and never plants ``competing_scopes``), so a
    customer workbook whose sheets are ``Summary`` and ``Detail`` produced no
    conflict and no demote — the defect class was only ever caught when the
    customer happened to name a sheet the way the fixture did.

    ``batch_ingest`` names a multi-sheet upload ``bronze.<file_stem>_<SheetName>``
    with non-alphanumerics collapsed to ``_``, so two bronze labels sharing a
    leading ``_`` token prefix and differing afterwards are two sheets of one
    workbook. Lake facts and column cards are excluded: ``inventory_sku`` vs
    ``inventory_category`` is not a workbook.

    Deliberately narrow. The caller still requires multiple ranking totals in the
    answer and that the ask did not pin the scope, so this widens *which* label
    shapes can conflict, not when a conflict demotes.

    Name shape is the fallback, not the evidence. Where the ingest registry
    knows a label, it decides: a table a database source landed
    (``source_kind='sql'``, named ``bronze.main_<t>`` or ``bronze.public_<t>``)
    is not a workbook sheet, and two labels from different uploaded files are
    not sheets of one workbook. Without this, the shared schema prefix made
    every confirmed two-table answer in a database Space a "scope conflict"
    (F-TBD-76, dms#647).
    """
    parts: list[tuple[str, list[str]]] = []
    for lab in labels:
        if not _is_bronze_label(lab) or _is_demo_lake_relation(lab):
            # Lake facts (inventory, warehouse_suppliers) and column cards
            # share underscores. They are not workbook sheets.
            continue
        toks = [t for t in _bare_label(lab).lower().replace("-", "_").split("_") if t]
        if len(toks) >= 2:
            parts.append((lab, toks))
    if len(parts) < 2:
        return []
    landed = _landing_files(lab for lab, _ in parts)
    parts = [(lab, toks) for lab, toks in parts if landed.get(lab) != _SQL_LANDING]
    out: list[str] = []
    for i in range(len(parts)):
        for j in range(i + 1, len(parts)):
            (lab_a, a), (lab_b, b) = parts[i], parts[j]
            file_a, file_b = landed.get(lab_a), landed.get(lab_b)
            if file_a and file_b and file_a != file_b:
                continue  # two uploaded files are not one workbook's sheets
            n = 0
            while n < len(a) and n < len(b) and a[n] == b[n]:
                n += 1
            # A shared workbook stem, and each label still has a distinct sheet
            # remainder. len("".join) guards against two one-character stems
            # colliding into a conflict that is really a coincidence.
            if n >= 1 and len("".join(a[:n])) >= 3 and n < len(a) and n < len(b):
                out.extend((lab_a, lab_b))
    return list(dict.fromkeys(out))


def _ranking_totals_present(
    text: str,
    values: list[dict[str, Any]],
    rows: list[dict[str, Any]],
) -> bool:
    """True when the answer renders multiple money-like ranking totals.

    Bare small integers (ranks, qtys) do not count — only decimals / large
    magnitudes that a reader treats as category sales totals.
    """
    figures = list(_money_like(text or ""))
    for v in values:
        raw = v.get("value")
        if not isinstance(raw, (int, float)) or isinstance(raw, bool):
            continue
        if str(v.get("label")) == "row_count":
            continue
        fv = float(raw)
        if abs(fv) >= 100.0:
            figures.append(fv)
    for row in rows[:20]:
        for val in row.values():
            if not isinstance(val, (int, float)) or isinstance(val, bool):
                continue
            fv = float(val)
            if abs(fv) >= 100.0:
                figures.append(fv)
    return len({round(f, 2) for f in figures}) >= 2


def _scope_uniquely_named(
    question: str | None,
    competing: list[str],
    *,
    grounded_tables: list[str] | None,
) -> bool:
    """Ask uniquely pins one workbook+sheet, or the manifest is a single table."""
    if grounded_tables is not None and len(grounded_tables) == 1:
        return True
    if not competing or not (question or "").strip():
        return False
    q = question or ""
    q_low = q.lower()
    # Full label / file basename (not the bare word "sales").
    named: list[str] = []
    for lab in competing:
        bare = _bare_label(lab)
        if len(bare) >= 8 and bare.lower() in q_low:
            named.append(lab)
            continue
        stem = _workbook_stem(lab)
        if len(stem) >= 8 and stem in q_low:
            # File named — still need sheet class if competitors share the stem.
            named.append(lab)
    named = list(dict.fromkeys(named))
    if len(named) == 1:
        return True
    if len(named) > 1:
        stems = {_workbook_stem(n) for n in named}
        sheets = {_sheet_class_of(n) for n in named}
        if len(stems) == 1 and len(sheets) == 1:
            return True
    m = _EXPLICIT_SHEET.search(q)
    if not m:
        return False
    sheet = _norm_sheet_token(next(g for g in m.groups() if g))
    hits = [lab for lab in competing if _sheet_class_of(lab) == sheet]
    if len(hits) == 1:
        return True
    # Explicit sheet + one named workbook among the hits.
    if named:
        named_stems = {_workbook_stem(n) for n in named}
        narrowed = [h for h in hits if h in named or _workbook_stem(h) in named_stems]
        if len(narrowed) == 1:
            return True
        if len({_workbook_stem(h) for h in narrowed}) == 1 and len(narrowed) >= 1:
            # Same workbook, one sheet class after explicit sheet phrase.
            return len({_sheet_class_of(h) for h in narrowed}) == 1
    return False


def _sql_cited_labels(sql: str | None) -> list[str]:
    """Relation names after FROM/JOIN. Placeholder comments yield nothing.

    Strip quoting without inserting spaces. Replacing ``"`` with a space turned
    ``FROM "warehouse"."inventory"`` into ``FROM warehouse . inventory``, so
    F32 saw a schema token, missed the lake join, and demoted spend_by_country.
    CTE aliases defined in ``WITH <alias> AS (...)`` are excluded so a CTE
    named ``johor_sales`` is never mistaken for a workbook sheet.
    """
    raw = (sql or "").strip()
    if not raw or raw.startswith("--"):
        return []
    stripped = _SQL_COMMENT.sub(" ", raw)
    stripped = stripped.replace('"', "").replace("`", "").replace("[", "").replace("]", "")
    cte_aliases = {m.group(1).lower() for m in _SQL_CTE_DEF.finditer(stripped)}
    return list(
        dict.fromkeys(
            m.group(1)
            for m in _SQL_RELATION.finditer(stripped)
            if m.group(1).lower() not in cte_aliases
        )
    )


def _paired_sheet_sibling(label: str) -> str | None:
    """Other Sales/Wide_Fill class on the same workbook stem, or None.

    Only the ``stem_Sales`` / ``stem_Wide_Fill`` pattern. A bare ``FROM sales``
    is not a workbook pair and must not invent a competitor.
    """
    bare = _bare_label(label)
    m = _SHEET_CLASS.search(bare.replace("-", "_"))
    if not m:
        return None
    sheet = _norm_sheet_token(m.group("sheet"))
    stem = m.group("stem")
    other = "Wide_Fill" if sheet == "sales" else "Sales"
    prefix = "bronze." if str(label).lower().startswith("bronze.") else ""
    return f"{prefix}{stem}_{other}"


def _sheets_read_together(
    competing: list[str], labels: list[str], cited: list[str], sql: str | None
) -> bool:
    """F32-JOINED-SHEETS-01: the SQL joins the sheets, so they are parts and not rivals.

    An ``orders`` sheet joined to the ``customers`` sheet of the same workbook is the
    ordinary shape of an uploaded workbook. Only the name-shape fallback is read this way:
    a named Sales / Wide_Fill pair holds the same totals twice and still conflicts, and so
    do sheets stacked by a set operation or a sheet the SQL never reads.
    """
    if len(competing) < 2 or sum(1 for lab in labels if _sheet_class_of(lab)) >= 2:
        return False
    read = {str(c).lower() for c in cited}
    if any(str(c).lower() not in read for c in competing):
        return False
    bare = _SQL_STRING.sub(" ", _SQL_COMMENT.sub(" ", sql or ""))
    return not re.search(r"\b(?:union|intersect|except)\b", bare, re.I)


def _should_demote_ambiguous_ranking(
    *,
    question: str | None,
    grounded_tables: list[str] | None,
    competing_scopes: list[str] | None,
    source_labels: list[str],
    text: str,
    values: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    sql_used: str | None = None,
) -> list[str]:
    """Return competing labels when F32 demote applies; else empty.

    Prefer an explicit ``competing_scopes`` plant (tests); otherwise derive from
    grounded tables + cited containers + executed SQL. A Wide_Fill ranking on
    an ungrounded demo ACL still has to demote: ``live_ask`` forwards
    ``acl.row_predicates`` (DEMO_TABLES), which never includes the hostile
    bronze pair. Does not fix typos / intent regex.

    Derived path skips when SQL only cites demo-lake facts: that is a warehouse
    metric (spend_by_country), not a Sales vs Wide_Fill ranking. Explicit plants
    still demote.
    """
    if competing_scopes is not None:
        competing = list(dict.fromkeys(str(x) for x in competing_scopes if x))
    else:
        if _sql_is_demo_lake_only(sql_used):
            return []
        cited = _sql_cited_labels(sql_used)
        labels = list(grounded_tables or []) + list(source_labels) + list(cited)
        # warehouse_inventory / warehouse_suppliers share a token prefix. They
        # are Cortex lake aliases, not workbook sheets (live leftover text).
        labels = [lab for lab in labels if not _is_demo_lake_relation(lab)]
        landed = _landing_files(cited)
        for lab in cited:
            # A table of a connected database is not a sheet: no rival to invent.
            if _is_demo_lake_relation(lab) or landed.get(lab) == _SQL_LANDING:
                continue
            sib = _paired_sheet_sibling(lab)
            if sib:
                labels.append(sib)
        competing = competing_category_scopes(labels)
        if _sheets_read_together(competing, labels, cited, sql_used):
            return []
    if len(competing) < 2:
        return []
    # Live leftover: "Scope conflict ... warehouse_inventory / warehouse_locations
    # / warehouse_suppliers / warehouse_transactions". All four are lake facts.
    # SQL already joined country. That is not a workbook sheet-shape conflict.
    if all(_is_demo_lake_relation(c) for c in competing):
        return []
    if not _ranking_totals_present(text, values, rows):
        return []
    if _scope_uniquely_named(question, competing, grounded_tables=grounded_tables):
        return []
    return competing


#: Phrases that ask, unambiguously, for more than one row back. Deliberately a
#: short closed list: this is not intent inference, it is reading an explicit
#: cardinality request. "top 3" cannot mean one number; "for each category"
#: cannot mean one number. "total spend by country" is the same request as
#: "per country" - E12 must not treat the word "total" as a one-number ask
#: when a grouping preposition is present (live 2026-08-28: Finance spend
#: and stock-by-category certified queries were demoted).
_TOP_N_ASK = re.compile(r"\b(?:top|bottom|first|last|highest|lowest)\s+(\d+)\b", re.I)
_PER_GROUP_ASK = re.compile(
    r"\b(?:for\s+each|per|each)\s+[a-z_]+"
    r"|\bbreakdown\b"
    r"|\bgroup(?:ed)?\s+by\b"
    r"|\brank\s+[a-z_]+"
    # E10-NAMED-AGENT-01: "sites managed by Siti Nurhaliza" names who, not a
    # grouping. A ``by`` after an -ed / -en verb and before a capitalised name is
    # skipped; "shipped by carrier" stays a group.
    r"|\bby(?!(?<=ed\sby)\s+(?-i:[A-Z][a-z]))(?!(?<=en\sby)\s+(?-i:[A-Z][a-z]))"
    r"\s+[a-z_][a-z0-9_]*",
    re.I,
)
_GROUP_BY = re.compile(r"\bgroup\s+by\b", re.I)


#: Said beside a single total when the question may have asked for its parts.
ONE_TOTAL = "This is a single total for everything the question covers, not split into parts."


def _requests_multiple_rows(question: str | None, *, by: bool = True) -> bool:
    """``by=False`` leaves out a bare "by X", which can also name who did it."""
    q = question or ""
    m = _TOP_N_ASK.search(q)
    if m:
        try:
            if int(m.group(1)) > 1:
                return True
        except ValueError:
            pass
    hit = _PER_GROUP_ASK.search(q)
    if hit and not by and hit.group(0).lower().startswith("by"):
        return _requests_multiple_rows(q[hit.end() :], by=False)
    return bool(hit)


def say_one_total(text: str, question: str, rows: list[dict[str, Any]], sql: str) -> str:
    """``text``, called a single total when the question may have asked for its parts."""
    if _should_demote_shape_mismatch(question=question, sql=sql, rows=rows):
        return f"{text}\n{ONE_TOTAL}".strip()
    return text


#: E10-PIVOT-01: a conditional aggregate, one per asked group, side by side.
_CONDITIONAL_AGG = re.compile(
    r"\bfilter\s*\(\s*where\b|\b(?:sum|count|avg|min|max)\s*\(\s*case\s+when\b", re.I
)


def _conditional_pivot(sql: str, rows: list[dict[str, Any]]) -> bool:
    """One row whose figures are conditional aggregates: the groups are its columns.

    "June vs May, which month more" answered as ``count(*) FILTER (WHERE May)``
    beside ``count(*) FILTER (WHERE June)`` is a breakdown laid out across one
    row, not a substituted total. Needs at least two conditional aggregates and
    at least two numeric cells; one plain total still demotes.
    """
    if len(_CONDITIONAL_AGG.findall(sql)) < 2:
        return False
    cells = rows[0].values() if rows and isinstance(rows[0], dict) else ()
    numeric = [v for v in cells if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)]
    return len(numeric) >= 2


def _should_demote_shape_mismatch(
    *,
    question: str | None,
    sql: str | None,
    rows: list[dict[str, Any]],
) -> bool:
    """True when a grouped/ranked ask was answered with one ungrouped scalar.

    The FF-01 shape. A question asking "total sales for **each category**, top
    3" was answered with a single row - total outbound revenue - carrying
    L1_GOVERNED_METRIC. The figure was real and the SQL was real; what was wrong
    is that they answer a *different question*. The grouping and the limit were
    dropped, and the badge claimed governed authority while doing it.

    That is not the F26 shape (invented numbers) and not the F32 shape (right
    shape, wrong scope). It is a correct answer to a substituted question, which
    a reader cannot detect from the envelope: real figure, real SQL, green badge.

    Kept to a cardinality contract rather than intent inference, because an
    intent cascade is forbidden here (E9-01) and would also be the wrong tool:
    all three of these must hold before anything demotes.

      1. the ask explicitly requests more than one row
      2. the executed SQL carries no GROUP BY
      3. exactly one row came back

    Condition 2 is what keeps this honest. A grouped query that legitimately
    finds a single group still has its GROUP BY, so it is untouched - and a
    plain scalar ask never trips condition 1, so "what was our total revenue?"
    keeps answering as a governed metric (R-0005).
    """
    if not _requests_multiple_rows(question):
        return False
    if len(rows) != 1:
        return False
    if not sql:
        return False
    stripped = _SQL_COMMENT.sub("", str(sql))
    if not stripped.strip():
        return False
    if _GROUP_BY.search(stripped):
        return False
    if not _requests_multiple_rows(_without_filtered_by(question or "", stripped)):
        return False
    if _place_in_ranking(stripped, rows):
        return False
    return not _conditional_pivot(stripped, rows)


_BY_PHRASE = re.compile(r"\bby\s+(?:the\s+)?(?=(\S+(?:\s+\S+){0,4}))", re.I)
_SQL_STRING = re.compile(r"'((?:[^']|'')+)'")


def _without_filtered_by(question: str, sql: str) -> str:
    """E10-BY-VALUE-01: the question with each ``by X`` that the SQL filters on removed.

    "How much was paid by cash" answered ``WHERE method = 'Cash'`` names a value, not a
    grouping. The SQL is the evidence: ``by`` goes only when the words after it start
    with a string literal of the statement, so "sales by state" beside
    ``WHERE status = 'POSTED'`` still asks for a breakdown.
    """
    values = {m.replace("''", "'").strip("% ").lower() for m in _SQL_STRING.findall(sql)}
    values = {v for v in values if len(v) >= 2}

    def drop(match: re.Match[str]) -> str:
        after = match.group(1).lower()
        named = any(re.match(re.escape(v) + r"(?!\w)", after) for v in values)
        return "" if named else match.group(0)

    return _BY_PHRASE.sub(drop, question)


def _place_in_ranking(sql: str, rows: list[dict[str, Any]]) -> bool:
    """E10-RANK-PLACE-01 (F-TBD-137, refs #48): one entity's place in a full ranking.

    "Where does Klang rank on capacity" answered as ``RANK() OVER (ORDER BY
    capacity DESC)`` over every location, filtered to Klang, is the grouped
    ranking with one row picked out by a name. It is not a dropped grouping.
    Read off the SQL only: a ranking window whose value the returned row
    carries, no predicate on that value anywhere, and no ``LIMIT 1``. "Top 3"
    answered with ``WHERE rn = 1``, ``QUALIFY rn <= 1`` or ``LIMIT 1`` still
    demotes. A statement that does not parse is not this shape.
    """
    if len(rows) != 1 or not isinstance(rows[0], dict):
        return False
    try:
        import sqlglot
        from sqlglot import exp

        from dms_executor.demo_warehouse import SERVING_DIALECT

        trees = [t for t in sqlglot.parse(sql, read=SERVING_DIALECT) if t is not None]
    except Exception:  # noqa: BLE001 - unparsed is not the shape
        return False
    if len(trees) != 1:
        return False
    tree = trees[0]
    ranks = (exp.Rank, exp.DenseRank, exp.RowNumber, exp.PercentRank, exp.CumeDist, exp.Ntile)
    names: set[str] = set()
    for win in tree.find_all(exp.Window):
        if isinstance(win.this, ranks) and isinstance(win.parent, exp.Alias):
            names.add(str(win.parent.alias).lower())
    if not names:
        return False
    if not names & {str(k).lower() for k in rows[0]}:
        return False
    for lim in tree.find_all(exp.Limit, exp.Fetch):
        n = lim.args.get("expression") or lim.args.get("count")
        if not isinstance(n, exp.Literal) or n.is_string or str(n.this) in {"0", "1"}:
            return False
    for clause in tree.find_all(exp.Where, exp.Qualify, exp.Having):
        for col in clause.find_all(exp.Column):
            if col.name.lower() in names:
                return False
        if clause.find(exp.Window) is not None:
            return False
    return True


_XLSX_IN_ASK = re.compile(r"[\w.-]+\.xlsx", re.I)
_DEMO_FROM = re.compile(
    r"\bfrom\s+(?:main\.)?(?:transactions|inventory|shipments|suppliers|locations|alerts)\b",
    re.I,
)


def _should_demote_xlsx_ask_hit_demo_warehouse(
    *,
    question: str | None,
    sql: str | None,
) -> bool:
    """True when the ask named a workbook but SQL ran on the demo warehouse.

    Live 2026-08-28 hostile pack: 'sku BETA' / Malay paraphrase / product-family
    on an uploaded xlsx returned ``transactions`` outbound revenue or an
    ``inventory`` SKU ranking under L1. Real SQL, different dataset.
    """
    if not _XLSX_IN_ASK.search(question or ""):
        return False
    stripped = _SQL_COMMENT.sub("", str(sql or ""))
    if not stripped.strip():
        return False
    if "bronze." in stripped.lower():
        return False
    return bool(_DEMO_FROM.search(stripped))


#: Markers that ask for one number. Closed list, not a parser. Combined with
#: "not a multi-row ask" this is the inverse of E10.
_TOTAL_ASK = re.compile(r"\b(?:total|sum|how\s+many|quantity|count)\b", re.I)


def _requests_single_total(question: str | None) -> bool:
    if _requests_multiple_rows(question):
        return False
    return bool(_TOTAL_ASK.search(question or ""))


#: A column or function that names a calendar period.
_PERIOD_NAME = re.compile(r"(?i)(?:^|_)(?:day|date|week|month|mth|quarter|qtr|year|yr|period)$")


_UNIT_NAME = re.compile(r"(?i)(?:^|_)(?:currency|ccy|uom)$")


def _is_unit_split(sql: str) -> bool:
    """True when the outer GROUP BY keys are all currencies or units of measure.

    One total per unit is still the total: different units are never added. Only while
    every unit is there and each figure is a sum or a count: a LIMIT, a HAVING or a MAX
    shows some of them, or something else.
    """
    from sqlglot import exp, parse_one

    from dms_executor.demo_warehouse import SERVING_DIALECT

    if not _grouped_only_by(sql, _UNIT_NAME, calendar=False):
        return False
    tree = parse_one(sql, read=SERVING_DIALECT)
    if any(tree.args.get(part) for part in ("limit", "having", "offset", "qualify")):
        return False
    return all(isinstance(a, (exp.Sum, exp.Count)) for a in tree.find_all(exp.AggFunc))


def _is_time_series(sql: str) -> bool:
    """True when every GROUP BY key of the outer SELECT is a calendar period.

    Read from the statement only. Anything that cannot be read is not a series.
    """
    return _grouped_only_by(sql, _PERIOD_NAME, calendar=True)


def _grouped_only_by(sql: str, names: re.Pattern[str], *, calendar: bool) -> bool:
    from sqlglot import exp, parse_one

    from dms_executor.demo_warehouse import SERVING_DIALECT

    try:
        tree = parse_one(sql, read=SERVING_DIALECT)
        if not isinstance(tree, exp.Select):
            return False
        group = tree.args.get("group")
        if group is None or not group.expressions:
            return False
        by_name = {s.alias_or_name.casefold(): s for s in tree.selects}
        for key in group.expressions:
            if isinstance(key, exp.Literal) and key.is_int:
                key = tree.selects[int(key.this) - 1]
            elif isinstance(key, exp.Column) and not key.table:
                key = by_name.get(key.name.casefold(), key)
            if isinstance(key, exp.Alias):
                key = key.this
            if isinstance(key, exp.Coalesce) and not calendar:
                key = key.this  # "currency, or 'not recorded'"
            if isinstance(key, exp.Column):
                if not names.search(key.name):
                    return False
            elif not calendar or not isinstance(
                key,
                (
                    exp.TimeToStr,
                    exp.DateTrunc,
                    exp.TimestampTrunc,
                    exp.Extract,
                    exp.Year,
                    exp.Month,
                    exp.Quarter,
                    exp.Week,
                ),
            ):
                return False
    except Exception:  # noqa: BLE001
        return False
    return True


def _is_one_total_per_currency(rows: list[dict[str, Any]], sql: str) -> bool:
    """True when the rows are the same figures once per currency, and nothing else.

    RM and SGD cannot be added, so this is the whole answer to "what is the total".
    Read from the returned rows only: one column names a different currency on every
    row, and every other cell is a number.
    """
    from dms_executor.sql_currency import _iso_from_value

    def number(value: Any) -> bool:
        if isinstance(value, bool) or value is None:
            return False
        try:
            return Decimal(str(value).replace(",", "")).is_finite()
        except InvalidOperation:
            return False

    names = _currency_names(rows)
    if len(names) != 1 or len({_iso_from_value(r[names[0]]) for r in rows}) != len(rows):
        return False
    others = [c for c in rows[0] if c != names[0]]
    return (
        bool(others)
        and all(number(r.get(c)) for r in rows for c in others)
        and _is_every_group(sql)
    )


def _currency_names(rows: list[dict[str, Any]]) -> list[str]:
    from dms_executor.sql_currency import _iso_from_value

    return [
        name
        for name in rows[0]
        if all(isinstance(r.get(name), str) and _iso_from_value(r[name]) for r in rows)
    ]


def _is_every_group(sql: str) -> bool:
    """The outer SELECT cuts no group off, and its figures are sums, averages or counts."""
    from sqlglot import exp, parse_one

    from dms_executor.demo_warehouse import SERVING_DIALECT

    try:
        tree = parse_one(sql, read=SERVING_DIALECT)
    except Exception:  # noqa: BLE001 - an unread statement vouches for nothing
        return False
    if not isinstance(tree, exp.Select) or any(
        tree.args.get(part) for part in ("limit", "offset", "having", "qualify")
    ):
        return False
    aggs = [a for a in tree.find_all(exp.AggFunc) if a.find_ancestor(exp.Select) is tree]
    return bool(aggs) and all(isinstance(a, exp.Sum | exp.Avg | exp.Count) for a in aggs)


def say_each_currency(text: str, rows: list[dict[str, Any]], sql: str) -> str:
    """``text``, with every currency's figures written out when it leaves one out."""
    from dms_executor.plain_figures import _display

    if len(rows) < 2 or not _is_one_total_per_currency(rows, sql):
        return text
    label = _currency_names(rows)[0]
    figures = [c for c in rows[0] if c != label]
    plain = text.replace(",", "")

    def shown(row: dict[str, Any]) -> list[str]:
        return [_display(Decimal(str(row[c]).replace(",", ""))) for c in figures]

    if all(
        str(r[label]).casefold() in text.casefold()
        and shown(r)[-1 if len(figures) == 1 else 0].replace(",", "") in plain
        for r in rows
    ):
        return text
    each = "; ".join(
        f"{r[label]} " + ", ".join(
            value if len(figures) == 1 else f"{value} ({name})"
            for name, value in zip(figures, shown(r), strict=True)
        )
        for r in rows
    )
    return f"{text.rstrip()}\nBy currency: {each}."


def _should_demote_scalar_ask_got_ranking(
    *,
    question: str | None,
    sql: str | None,
    rows: list[dict[str, Any]],
) -> bool:
    """True when a one-number ask was answered with a grouped ranking.

    Live 2026-08-27: "What is total inventory quantity?" returned ten
    category-value rows under L2_VALIDATED from a stored query skill. Real
    SQL, real figures, different question (ANS-02 on the customer envelope).
    """
    if not _requests_single_total(question):
        return False
    if len(rows) < 2:
        return False
    if not sql:
        return False
    stripped = _SQL_COMMENT.sub("", str(sql))
    if not stripped.strip():
        return False
    return bool(_GROUP_BY.search(stripped))


# Closed list from FF-02. Not a parser: these are the markers that flip a
# filter. "without" / "except" / "ignoring" stay out - they are demo SKU
# exclusion words, not this guard's job.
_NEGATION_MARK = re.compile(r"\b(?:not|excluding|other\s+than)\b|non-", re.I)
_WORD = re.compile(r"[A-Za-z0-9]+")
_FUNCTION_WORDS = frozenset(
    "a an the that those these this are is was were be been being to of in on "
    "for and or nor have has had do does did we our they their it its with from "
    "by as at if which who whom what when where than then so how many much any "
    "all only just".split()
)
_CLAUSE_STOP = frozenset("how what give show list tell because since while although".split())
_SQL_KW = frozenset(
    "select from where and or not in as on join left right inner outer cross "
    "full group by order limit offset having union all distinct with asc desc "
    "true false null is like ilike between case when then else end cast "
    "coalesce count sum avg min max round upper lower exists into values over "
    "partition".split()
)
_SQL_ATOM = re.compile(r"'([^']*)'|\"([^\"]*)\"|(?<![A-Za-z0-9_])([A-Za-z_][A-Za-z0-9_]*)")
_SQL_KW_POS = re.compile(r"\b(?:where|having|from)\b", re.I)
_WHERE_HAVING_CHUNK = re.compile(
    r"\b(where|having)\s+(.+?)(?=\b(?:group\s+by|order\s+by|limit|offset|"
    r"union|except|intersect|qualify)\b|$)",
    re.I | re.S,
)
_AGG_FILTER = re.compile(r"\bfilter\s*\(\s*where\s+([^)]+)\)", re.I | re.S)
_FORBIDDEN_RECEIPT_STATUS = frozenset({"complete", "completed"})


def _norm_concept_tokens(raw: str) -> frozenset[str]:
    parts = [p for p in re.split(r"[^a-z0-9]+", raw.lower()) if p]
    if parts and parts[0] in {"is", "has"}:
        parts = parts[1:]
    return frozenset(parts)


def _negated_concepts(question: str | None) -> list[frozenset[str]]:
    """Content-word sets the ask negated (not / non- / excluding / other than)."""
    if not question:
        return []
    out: list[frozenset[str]] = []
    for m in _NEGATION_MARK.finditer(question):
        tail = question[m.end() :]
        words: list[str] = []
        last_end = 0
        for tok in _WORD.finditer(tail):
            if words and re.search(r"[?!.;]", tail[last_end : tok.start()]):
                break
            low = tok.group(0).lower()
            last_end = tok.end()
            if low in _CLAUSE_STOP and words:
                break
            if low in _FUNCTION_WORDS:
                continue
            words.append(low)
            if len(words) >= 4:
                break
        concept = frozenset(words)
        if concept:
            out.append(concept)
    return out


def _concepts_overlap(negated: frozenset[str], predicate: frozenset[str]) -> bool:
    """True when a SQL atom's tokens and the negated phrase are "about the same thing".

    A single shared 3+ letter word counts only when it is not diluted by other
    words on either side - either the whole negated phrase is covered by the
    atom, or the whole atom is covered by the negated phrase. Two SQL atoms
    (``is_hazardous``, a literal) almost always contribute one token each, so
    requiring 2+ shared tokens whenever the negated phrase has more than one
    word (the original rule) meant a negated phrase that picked up its subject
    noun - "non-hazardous **inventory**", "excluding cancelled **shipments**" -
    could never match a column or literal that only ever carries the
    distinguishing word. The subject noun is not a filter, so it should not be
    able to veto a match on the word that is.

    Full containment either direction keeps this from turning into "any shared
    word counts": a random incidental overlap on an unrelated column would
    still need that column's own token set to be a clean subset (or superset)
    of what was negated, not merely intersect it.
    """
    if not negated or not predicate:
        return False
    common = negated & predicate
    if not common:
        return False
    if len(common) >= 2:
        return True
    word = next(iter(common))
    if len(word) < 3:
        return False
    return negated <= predicate or predicate <= negated


def _in_filter_clause(sql: str, pos: int) -> bool:
    window = sql[:pos]
    last = -1
    kind = ""
    for m in _SQL_KW_POS.finditer(window):
        last = m.start()
        kind = m.group(0).lower()
    return last >= 0 and kind in {"where", "having"}


def _literal_polarity(pre: str) -> str | None:
    s = pre.rstrip()
    if s.endswith("!=") or s.endswith("<>"):
        return "negative"
    if re.search(r"\bnot\s+in\s*\([^)]*$", s, re.I):
        return "negative"
    if s.endswith("=") or re.search(r"\bin\s*\([^)]*$", s, re.I):
        return "positive"
    return None


def _ident_polarity(sql: str, start: int, end: int, name: str) -> str | None:
    pre = sql[max(0, start - 40) : start]
    post = sql[end : end + 40]
    if re.search(r"\bnot\s+(?:\w+\.)?$", pre, re.I):
        return "negative"
    if re.match(r"\s*(!=|<>)\s*", post, re.I):
        return "negative"
    if re.match(r"\s+is\s+not\b", post, re.I):
        return "negative"
    if re.match(r"\s*(?:=|is)\s*(false|0)\b", post, re.I):
        return "negative"
    if re.match(r"\s*(?:=|is)\s*(true|1)\b", post, re.I):
        return "positive"
    if re.match(r"\s+not\s+in\b", post, re.I):
        return "negative"
    if re.match(r"\s+in\s*\(", post, re.I):
        return "positive"
    if re.match(r"^(is|has)_", name, re.I) and _in_filter_clause(sql, start):
        return "positive"
    return None


def _sql_filter_polarity(sql: str, concept: frozenset[str]) -> str | None:
    """'positive' / 'negative' if a filter atom overlaps ``concept``, else None."""
    seen: set[str] = set()
    for m in _SQL_ATOM.finditer(sql):
        quoted = m.group(2)
        ident = m.group(3)
        # DuckDB / ANSI quoted identifiers. Treating "is_cold_storage" as a
        # string literal left E11 blind (F-0057): `f."is_cold_storage" = TRUE`
        # has the `=` after the atom, so literal polarity was None and a
        # not-cold ask shipped the inverted filter under L2.
        if quoted is not None and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", quoted):
            ident = quoted
            quoted = None
        literal = m.group(1) if m.group(1) is not None else quoted
        if ident is not None and ident.lower() in _SQL_KW:
            continue
        if literal is not None:
            tokens = _norm_concept_tokens(literal)
            if not _concepts_overlap(concept, tokens):
                continue
            pol = _literal_polarity(sql[: m.start()])
        else:
            assert ident is not None
            tokens = _norm_concept_tokens(ident)
            if not _concepts_overlap(concept, tokens):
                continue
            pol = _ident_polarity(sql, m.start(), m.end(), ident)
        if pol is None:
            continue
        seen.add(pol)
    if "positive" in seen:
        return "positive"
    if "negative" in seen:
        return "negative"
    return None


def _polarity_conflict_label(
    *,
    question: str | None,
    sql: str | None,
) -> str | None:
    """The negated phrase a positive SQL filter contradicts, or None.

    FF-02 / E11. Cortex matched a governed metric on a surface token and
    ignored negation: "not cold storage" came back as
    ``is_cold_storage = TRUE`` under L1_GOVERNED_METRIC. This is not a second
    matcher. It is the same class of envelope post-condition as E10: when the
    executed filter observably asserts the positive of something the ask
    negated, refuse the governed badge.

    All three must hold:

      1. the ask contains a closed-list negation marker
      2. a filter atom in the executed SQL overlaps that negated phrase
      3. that atom is asserted positive (``= TRUE``, bare ``is_*``, ``= 'X'``)

    A positive ask never trips 1, so "How many cold storage locations do we
    have?" keeps returning 4 under L1 (R-0005). A query that already has
    ``NOT is_cold_storage`` agrees on polarity and is left alone.
    """
    concepts = _negated_concepts(question)
    if not concepts:
        return None
    if not sql:
        return None
    stripped = _SQL_COMMENT.sub("", str(sql))
    if not stripped.strip():
        return None
    for concept in concepts:
        if _sql_filter_polarity(stripped, concept) == "positive":
            return " ".join(sorted(concept))
    return None


def _executed_query(sql: str | None) -> bool:
    """True when ``sql_used`` holds a statement, not a placeholder comment.

    ``map_ask_response_to_envelope`` stamps ``-- document retrieval (no SQL)``
    when a path returns no query, so E3 stays satisfied. That stub is precisely
    the signal that nothing was executed.
    """
    if not sql:
        return False
    return bool(_SQL_COMMENT.sub("", str(sql)).strip())


#: Calendar years in the ask. SKU-2099 / WH-2024 do not count (hyphen prefix).
_CALENDAR_YEAR = re.compile(r"(?<![A-Za-z0-9-])((?:19|20)\d{2})(?![A-Za-z0-9_])")
_FORECAST_ASK = re.compile(
    r"\b(?:predict(?:s|ed|ing|ion|ions|ive)?|forecast(?:s|ed|ing)?)\b",
    re.I,
)


def asked_calendar_years(question: str | None) -> tuple[str, ...]:
    if not question:
        return ()
    return tuple(_CALENDAR_YEAR.findall(question))


_DATE_PERIOD_IDENTS = frozenset(
    {
        "year",
        "yyyy",
        "yyyymm",
        "yyyymmdd",
        "date",
        "dt",
        "dts",
        "period",
        "month",
        "week",
        "day",
        "time",
        "timestamp",
        "datetime",
    }
)
_CREATED_UPDATED = frozenset({"created", "updated"})
_DATE_FOLLOW_TOKENS = frozenset({"at", "on", "date", "time", "ts", "datetime"})
_DATE_AFFIX_TOKENS = frozenset({"utc", "gmt", "tz", "at", "on", "ts", "iso", "local"})
_IDENT_CLOSE = re.compile(
    r'["`\[\(]?\s*([A-Za-z_][A-Za-z0-9_]*)\s*["`\]\)]?\s*$'
)


def _ident_tokens(name: str) -> list[str]:
    """Split an identifier on ``_`` / non-alnum and camelCase into whole tokens."""
    if not name:
        return []
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    return [part.casefold() for part in re.split(r"[^A-Za-z0-9]+", spaced) if part]


def _is_date_period_ident(name: str) -> bool:
    """True for a date/period column. Date heads may be followed only by utc/at/on affixes."""
    if not name:
        return False
    compact = re.sub(r"[^a-z0-9]", "", name.casefold())
    if compact in _DATE_PERIOD_IDENTS:
        return True
    if name.endswith(("At", "On")) and compact[:-2] in _CREATED_UPDATED:
        return True
    tokens = _ident_tokens(name)
    if not tokens:
        return False
    last_head = max(
        (i for i, tok in enumerate(tokens) if tok in _DATE_PERIOD_IDENTS),
        default=-1,
    )
    if last_head >= 0 and all(
        tok in _DATE_AFFIX_TOKENS | _CREATED_UPDATED for tok in tokens[last_head + 1 :]
    ):
        return True
    for i, tok in enumerate(tokens):
        if tok not in _CREATED_UPDATED:
            continue
        rest = tokens[i + 1 :]
        if not rest:
            return i > 0
        if rest[0] in _DATE_FOLLOW_TOKENS and all(
            t in _DATE_AFFIX_TOKENS | _DATE_FOLLOW_TOKENS for t in rest[1:]
        ):
            return True
        if all(t in _DATE_AFFIX_TOKENS for t in rest):
            return True
    return False


_COMPARE_OPS = r"(?:=|IN|BETWEEN|LIKE|>=|<=|>|<)"


def _ident_before_compare(prefix: str) -> str | None:
    s = re.sub(
        rf"{_COMPARE_OPS}\s*(?:DATE\s+)?[\[`'\"]*\s*$",
        "",
        prefix.rstrip().rstrip(" \t()[`'\""),
        flags=re.I,
    )
    match = _IDENT_CLOSE.search(s)
    return match.group(1) if match else None


def _ident_after_compare(suffix: str) -> str | None:
    match = re.match(
        rf'["\]`\']?\s*{_COMPARE_OPS}\s*(?:DATE\s+)?["`\[\]]?([A-Za-z_][A-Za-z0-9_]*)["`\]]?',
        suffix,
        re.I,
    )
    return match.group(1) if match else None


def _year_in_sql(sql: str, year: str) -> bool:
    """True when ``sql`` filters to ``year`` via a date/period column or year predicate.

    A YYYYMM or YYYYMMDD token in a non-date column (sku, id) does not count.
    A bare YYYY token still counts (LIKE '2099%', DATE '2023-01-01', year = 2023).
    """
    y = re.escape(year)
    if re.search(rf"(?<![A-Za-z0-9]){y}(?![A-Za-z0-9])", sql):
        return True
    compact = rf"{y}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])?"
    for match in re.finditer(rf"(?<![A-Za-z0-9])({compact})(?![A-Za-z0-9])", sql):
        before = _ident_before_compare(sql[: match.start()])
        after = _ident_after_compare(sql[match.end() :])
        if (before and _is_date_period_ident(before)) or (
            after and _is_date_period_ident(after)
        ):
            return True
    return False


_AS_OF_MARKS = ("as of", "as at", "as on", "截至", "截止")
_PERIOD_MARKS = ("in", "during", "for", "throughout")


def _years_after_marks(text: str, marks: tuple[str, ...], span: int) -> set[str]:
    """Years that follow a whole marker within the same short clause."""
    low = text.lower()
    found: set[str] = set()
    for mark in marks:
        at = low.find(mark)
        while at >= 0:
            end = at + len(mark)
            english = mark.isascii()

            def word(ch: str) -> bool:
                return ch.isascii() and (ch.isalnum() or ch == "_")

            bounded = (not english) or (
                (at == 0 or not word(low[at - 1]))
                and (end == len(low) or not word(low[end]))
            )
            # Keep the comma inside a date such as March 17, 2031.
            window = text[end : end + span]
            for cut in re.finditer(r"[,;!?，；。？\n]", window):
                date_comma = cut.group() == "," and re.search(
                    r"\d(?:st|nd|rd|th)?$", window[: cut.start()], re.I
                )
                if date_comma and re.match(r"\s*(?:19|20)\d{2}(?!\d)", window[cut.end() :]):
                    continue
                window = window[: cut.start()]
                break
            tail = window
            match = re.search(r"(?<!\d)(?:19|20)\d{2}(?!\d)", tail)
            if bounded and match:
                found.add(match.group(0))
            at = low.find(mark, end)
    return found


_MONTH_NAMES = (
    "jan", "feb", "mar", "apr", "may", "jun",
    "jul", "aug", "sep", "oct", "nov", "dec",
)


def _question_date(text: str, year: str) -> Any:
    """The full calendar date in the question for this year, if there is one."""
    from datetime import date

    month = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
    y = re.escape(year)
    candidates: list[tuple[int, int]] = []
    for m in re.finditer(rf"(?<!\d){y}[-/.](\d{{1,2}})[-/.](\d{{1,2}})(?!\d)", text):
        candidates.append((int(m.group(1)), int(m.group(2))))
    for m in re.finditer(rf"{y}\s*年\s*(\d{{1,2}})\s*月\s*(\d{{1,2}})", text):
        candidates.append((int(m.group(1)), int(m.group(2))))
    for m in re.finditer(rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\s+{month},?\s+{y}", text, re.I):
        candidates.append((_MONTH_NAMES.index(m.group(2).lower()) + 1, int(m.group(1))))
    for m in re.finditer(rf"\b{month}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+{y}", text, re.I):
        candidates.append((_MONTH_NAMES.index(m.group(1).lower()) + 1, int(m.group(2))))
    for mon, day in candidates:
        try:
            return date(int(year), mon, day)
        except ValueError:
            continue
    return None


def _as_of_exempt(text: str, year: str, sql: str) -> bool:
    """Whether state as of a date may be answered without naming that year in SQL.

    A current-state query can answer a present snapshot. A historical date needs
    a cutoff in the SQL: either the next year's first day as an exclusive upper
    bound, or the database clock when the asked date is today.
    """
    from datetime import timedelta

    from dms_executor.demo_warehouse import current_engine_clock

    asked_date = _question_date(text, year)
    next_year = int(year) + 1
    # The cutoff must end the day after the asked date, or after the asked year.
    cutoff = (
        (asked_date + timedelta(days=1)).isoformat()
        if asked_date is not None and asked_date.toordinal() < 3652059
        else f"{next_year}-01-01"
    )
    if re.search(
        rf"<\s*(?:date\s*|timestamp\s*)?'{re.escape(cutoff)}(?:[ T]00:00:00)?'",
        sql,
        re.I,
    ):
        return True
    clock = current_engine_clock() or {}
    today_text = str(clock.get("engine_as_of") or datetime.now(UTC).date().isoformat())[:10]
    try:
        today = datetime.fromisoformat(today_text).date()
    except ValueError:
        today = datetime.now(UTC).date()
    sql_years = set(re.findall(r"(?<!\d)(?:19|20)\d{2}(?=[^\d]|$)", sql))
    if sql_years:
        return False
    if asked_date is None:
        return False
    # Stored current state can stand for a snapshot from the current week.
    # Older snapshots need an explicit cutoff.
    return 0 <= (today - asked_date).days <= 7


def _all_time_year_pad(question: str | None, sql: str | None) -> str | None:
    """Year named in the ask but missing from executed SQL (all-time pad)."""
    if not _executed_query(sql):
        return None
    stripped = _SQL_COMMENT.sub("", str(sql))
    asked = asked_calendar_years(question)
    text = question or ""
    as_of = _years_after_marks(text, _AS_OF_MARKS, 32)
    period = _years_after_marks(text, _PERIOD_MARKS, 32) if as_of else set()
    for year in asked:
        if year in as_of and year not in period and _as_of_exempt(text, year, stripped):
            continue
        if not _year_in_sql(stripped, year) and not _year_in_bronze(stripped, year):
            if _years_in_range(stripped, asked):
                continue
            return year
    return None


def _years_in_range(sql: str, asked: Iterable[str]) -> bool:
    """The statement is bounded to exactly the years the asker named, no more."""
    from dms_executor.sql_currency import bounded_years

    return bounded_years(sql) == {int(y) for y in asked}


def _forecast_history_pad(question: str | None, sql: str | None) -> bool:
    """True when a predict/forecast ask was answered with executed history SQL."""
    forward = __import__("dms_executor.ask_intent", fromlist=["x"]).cached_forward(question)
    if not (_FORECAST_ASK.search(question or "") if forward is None else forward):
        return False
    return _executed_query(sql)


def _year_token_in_text(text: str, year: str) -> bool:
    """Year (or YYYYMM / YYYYMMDD) as a token, for filenames not SQL columns."""
    y = re.escape(year)
    return bool(
        re.search(
            rf"(?<![A-Za-z0-9]){y}(?:(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])?)?(?![A-Za-z0-9])",
            text,
        )
    )


def _year_in_filename(filename: str, year: str) -> bool:
    if _year_token_in_text(filename, year):
        return True
    y = re.escape(year)
    # Recognize YYYYMM (e.g. 202303), month+YYYY / YYYY+month (apr2023), and Q1..Q4+YYYY
    month_tok = (
        r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
        r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    )
    patterns = (
        rf"(?<![0-9]){y}(?:0[1-9]|1[0-2])(?![0-9])",
        rf"(?<![A-Za-z]){month_tok}[_-]?{y}(?![0-9])",
        rf"(?<![0-9]){y}[_-]?{month_tok}(?![A-Za-z])",
        rf"(?<![A-Za-z])q[1-4][_-]?{y}(?![0-9])",
        rf"(?<![0-9]){y}[_-]?q[1-4](?![A-Za-z0-9])",
    )
    return any(re.search(pat, filename, re.I) for pat in patterns)


def _year_in_bronze(sql: str, year: str) -> bool:
    """True when a read ``bronze.*`` table's own source file(s) all carry ``year``."""
    try:
        import sqlglot
        from sqlglot import exp

        from dms_executor.bronze import grouped_member_map, lookup_ingest_watermarks
        from dms_executor.demo_warehouse import SERVING_DIALECT

        tree = sqlglot.parse_one(sql, read=SERVING_DIALECT)
        bronze_names = [
            f"bronze.{str(t.name).lower()}"
            for t in (tree.find_all(exp.Table) if tree is not None else [])
            if str(t.db or "").lower() == "bronze" and t.name
        ]
    except Exception:  # noqa: BLE001
        return False
    if not bronze_names:
        return False
    _members, groups = grouped_member_map()
    marks = lookup_ingest_watermarks()
    for bname in bronze_names:
        files = groups.get(bname)
        if files and all(_year_in_filename(f, year) for f in files):
            return True
        rec = marks.get(bname)
        src = str((rec or {}).get("source") or "")
        if src and not src.startswith("group://") and _year_in_filename(src, year):
            return True
    return False


_ATTACHED_CURRENCY = re.compile(
    r"(?<![A-Za-z0-9_])(RM|MYR|SGD|USD|EUR|GBP|AUD|JPY|CNY|RMB|HKD|IDR|THB|PHP|VND|INR)(?=\d)"
)


def _money_like(text: str) -> list[float]:
    """Decimal / thousand-separated literals - the ones a reader treats as figures.

    Same filter E4 uses: bare integers are ranks, years and SKU tails.
    """
    spaced = _ATTACHED_CURRENCY.sub(r"\1 ", text or "")
    out: list[float] = []
    for m in _NUMBER_IN_TEXT.finditer(spaced):
        raw = m.group(1)
        if "," not in raw and "." not in raw:
            continue
        try:
            out.append(float(raw.replace(",", "")))
        except ValueError:
            continue
    return out


def _close(a: float, b: float) -> bool:
    return abs(a - b) < 0.011 or abs(a - b) / max(abs(b), 1e-9) < 1e-4


def cell_text(value: Any) -> str:
    """ANSWER-NUMBER-TEXT-01: how a row value reads in the answer text.

    166061.0 reads 166061, 700638.4700000001 reads 700638.47 and 56.30 reads
    56.3. The rows keep the raw value. Rounding moves a figure by at most 0.005,
    inside the ``_close`` tolerance above, so every figure in the text still
    matches a row.
    """
    if isinstance(value, bool) or not isinstance(value, (float, Decimal)):
        return str(value)
    number = float(value)
    if not math.isfinite(number) or abs(number) >= 1e15:
        return str(value)
    if number.is_integer():
        return str(int(number))
    if abs(number) >= 1:
        return f"{number:.2f}".rstrip("0").rstrip(".")
    return f"{number:.4g}"


# E14 (FIG-FIDELITY-01, dms#508) - the figure the reader sees is the figure the
# query returned. Three clauses, read from the envelope alone:
#   a. no mask token sits inside a numeric literal (1610511.DMSMASK_phone_01);
#   b. a listed k=v value of a numeric column is a cell of that column, bare
#      integers included, which E4 never read;
#   c. a stated row count is the row count, and a cut listing says "of N".
_MASK_IN_FIGURE = re.compile(r"\d\.?DMSMASK_[a-z]+_\d{2,}|DMSMASK_[a-z]+_\d{2,}\.\d")
_LISTED_NUMBER = re.compile(
    r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?"
)
_FOUND_ROWS = re.compile(r"\bFound (\d+) row\(s\)")
_LISTED_LINE = re.compile(r"^\s*(?:[-*\u00b7\u2022]|\d+[.)]) \S")
_LIST_MARKER = re.compile(r"^\s*(?:[-*\u00b7\u2022]|\d+[.)]) +")
_SHOWING = re.compile(r"\bShowing (\d+) of (\d+)\b")


def _is_number(cell: Any) -> bool:
    if isinstance(cell, bool) or not isinstance(cell, (int, float, Decimal)):
        return False
    return not isinstance(cell, float) or cell == cell and abs(cell) != float("inf")


def _listed_records(
    text: str, columns: list[str]
) -> list[tuple[bool, list[tuple[str, str, str]]]]:
    """``column=value`` pairs in the text, one record per listed row.

    Row columns only. The flag is True for a bullet line, the form the row
    writer prints: that line is one record. In prose a record also ends where a
    column repeats. Each pair carries the value read for a figure (edge space
    and a trailing , or ; dropped) and the raw label text (only the writer's
    ", " separator dropped), so "MY" and "MY " stay two labels.
    """
    if not columns:
        return []
    names = "|".join(re.escape(c) for c in sorted(columns, key=len, reverse=True))
    key = re.compile(rf"(?<![A-Za-z0-9_.])({names})=")
    out: list[tuple[bool, list[tuple[str, str, str]]]] = []
    # With a "Found N rows" line, the listing is the run of bullets right
    # after it; a "Highlights:" bullet further down is prose. Without one,
    # every bullet is a listing line.
    has_found = bool(_FOUND_ROWS.search(text))
    in_block = not has_found
    for line in text.splitlines():
        bullet = bool(_LISTED_LINE.match(line))
        if has_found:
            if _FOUND_ROWS.search(line):
                in_block = True
            elif not bullet and line.strip():
                # Only a line of text ends the listing; a blank line does not.
                in_block = False
        record: list[tuple[str, str, str]] = []
        hits = list(key.finditer(line))
        # A row line is the marker then its k=v pairs. "1. Note that orders=7
        # ..." has text before its first key: commentary, read as prose.
        marker = _LIST_MARKER.match(line)
        listing = (
            bullet and in_block and bool(hits) and marker is not None
            and hits[0].start() == marker.end()
        )
        for i, hit in enumerate(hits):
            last = i + 1 == len(hits)
            raw = line[hit.end() : len(line) if last else hits[i + 1].start()]
            if not last and raw.endswith(", "):
                raw = raw[:-2]
            shown = raw.strip().rstrip(",;").strip()
            if not listing and any(col == hit.group(1) for col, _, _ in record):
                out.append((listing, record))
                record = []
            record.append((hit.group(1), shown, raw))
        if record:
            out.append((listing, record))
    return out


#: A prose label that names no row of a column holding two or more groups.
_NO_ROW = "\x00no row\x00"


def _prose_label(col: str, shown: str, rows: list[dict[str, Any]]) -> str | None:
    """The row label a prose label names, or None when it names none.

    The exact label, else the longest row label it starts with at a word end:
    "MY (largest)" and "MY." name MY. A label that names no row narrows nothing.
    """
    labels = {str(r.get(col)) for r in rows if col in r}
    if shown in labels:
        return shown
    # 'MY', "MY", `MY`, **MY**: a wrapped label is the label.
    bare = shown.strip("'\"`*")
    if bare != shown and bare in labels:
        return bare
    folded = [label for label in labels if label.casefold() == shown.casefold()]
    if len(folded) == 1:
        return folded[0]
    starts = [
        label
        for label in labels
        if label and shown.startswith(label) and not shown[len(label)].isalnum()
    ]
    if starts:
        return max(starts, key=len)
    # A label that names no row ("Malaysia" for MY, "SG" when only MY was
    # returned) cannot be shown to name the right one: withheld (rule 13).
    if not labels:
        return None
    return _NO_ROW


def _shows_cell(shown: str, cell: Any) -> bool:
    """``shown`` states this cell.

    A number: the leading literal is the cell rounded to the literal's own
    decimals, so 1610511.05 states 1610511.0500000012 and 1610400.05 does not.
    An exponent literal (1e6) has no decimals of its own and must state the
    cell to the unit. A unit after it is allowed (12.5 MYR, 4). Anything else:
    the same string.
    """
    if not _is_number(cell):
        return str(cell) == shown
    head = _LISTED_NUMBER.match(shown)
    if not head or re.match(r"[A-Za-z0-9_]|\.\d", shown[head.end() :]):
        return False
    try:
        literal = Decimal(head.group(0).replace(",", ""))
        exponent = literal.as_tuple().exponent
        assert isinstance(exponent, int)
        have = cell if isinstance(cell, Decimal) else Decimal(repr(cell))
        tol = Decimal(5).scaleb(min(exponent, 0) - 1)
        if isinstance(cell, float) and cell and literal == Decimal(format(cell, ".15g")):
            # A binary float holds 15 significant digits: the listing's own
            # 15-digit statement of it (12345678901234600 for
            # 1.2345678901234568e16) states it. Any other literal is exact.
            return True
        return abs(literal - have) <= tol
    except ArithmeticError:
        # 1e9999999 overflows the context. A figure we cannot compare is not shown.
        return False


def figure_fidelity_violations(text: str, rows: list[dict[str, Any]] | None) -> list[str]:
    """E14 clauses a served answer breaks. Codes only: no value is repeated."""
    text = text or ""
    row_list = [r for r in (rows or []) if isinstance(r, dict)]
    out: list[str] = []
    if _MASK_IN_FIGURE.search(text):
        out.append("a: a mask token sits inside a number")
    numeric: set[str] = set()
    for row in row_list:
        numeric.update(str(col) for col, cell in row.items() if _is_number(cell))
    columns = sorted({str(col) for row in row_list for col in row})
    records = _listed_records(text, columns)
    has_found = bool(_FOUND_ROWS.search(text))
    # A column every row holds as a mask token: a number shown for it is not
    # the result's (the mask took the figure; the text states one anyway).
    masked_cols = {
        col
        for col in columns
        if row_list
        and all(str(r.get(col, "")).startswith("DMSMASK_") for r in row_list)
    }
    for _, record in records:
        if any(
            col in masked_cols and _LISTED_NUMBER.fullmatch(shown.replace(" ", ""))
            for col, shown, _ in record
        ):
            out.append("a: a figure is shown where the result holds a mask")
            break
    # A listing line states one row, and each row is listed once: a line that
    # repeats a row while another is left out is not the result.
    used: set[int] = set()
    for listing, record in records:
        figures = [(col, shown) for col, shown, _ in record if col in numeric]
        # A line of a Found listing states a whole row, so it is checked even
        # with no numeric cell. A label-only bullet elsewhere is commentary.
        shows_number = any(_LISTED_NUMBER.fullmatch(shown) for _, shown, _ in record)
        if not figures and not (listing and (has_found or shows_number)):
            continue
        # On a listing line the label is the row's own text, exactly. In prose
        # a label may be reworded, so it narrows the rows only when it names one.
        if listing:
            labels = [(col, raw) for col, _, raw in record if col not in numeric]
        else:
            labels = []
            for col, shown, _ in record:
                named = None if col in numeric else _prose_label(col, shown, row_list)
                if named is not None:
                    labels.append((col, named))
        fits = [
            at
            for at, row in enumerate(row_list)
            if not (listing and at in used)
            and all(col in row and _shows_cell(shown, row[col]) for col, shown in figures)
            and all(str(row.get(col)) == want for col, want in labels)
        ]
        # A row whose cell text is the shown figure first: "7" takes the 7 row,
        # not the 7.4 row it also rounds to.
        exact = [
            at
            for at in fits
            if all(cell_text(row_list[at][col]) == shown for col, shown in figures)
        ]
        match: int | None = (exact or fits)[0] if (exact or fits) else None
        if match is None:
            out.append("b: a listed row shows a figure its row does not hold")
            break
        if listing:
            used.add(match)
    found = _FOUND_ROWS.search(text)
    if found:
        # A listing line is a bullet that names a row column. An "Insights:"
        # bullet under the listing is not a row.
        listed = sum(1 for is_listing, _ in records if is_listing)
        cut = _SHOWING.search(text)
        if int(found.group(1)) != len(row_list):
            out.append("c: the stated row count is not the row count")
        elif listed > len(row_list):
            out.append("c: the listing shows more rows than the result holds")
        elif cut and (int(cut.group(1)), int(cut.group(2))) != (listed, len(row_list)):
            out.append("c: the stated cut is not the listing")
        elif 0 < listed < len(row_list) and not cut:
            out.append("c: the listing is cut and does not say so")
    return out


def _value_nums(values: list[dict[str, Any]] | None) -> list[float]:
    out: list[float] = []
    for v in values or []:
        if not isinstance(v, dict):
            continue
        raw = v.get("value")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            out.append(float(raw))
    return out


def without_column_labels(text: str, rows: list[dict[str, Any]] | None) -> str:
    """E4-LABEL-01: drop ``<column>=`` labels whose name holds a figure.

    An unaliased expression column (``(100.0 * count_star())``) is printed by the
    listing as its own name. The ``100.0`` in that name is not a stated figure,
    so E4 does not read it. Only the exact ``name=`` label of a column this
    result holds is dropped; every value, and every other figure, is still read.
    """
    out = text or ""
    names = {str(col) for row in rows or [] if isinstance(row, dict) for col in row}
    for name in sorted(names, key=len, reverse=True):
        if _money_like(name):
            out = out.replace(f"{name}=", "=")
    return out


def orphan_money_figures(
    text: str,
    values: list[dict[str, Any]] | None,
    rows: list[dict[str, Any]] | None = None,
) -> list[float]:
    """Money-like prose figures with no matching entry in ``values[]`` (E4).

    Same filter ``assert_envelope_valid`` uses: bare integers are ranks / years /
    SKU tails and are ignored. With ``rows``, a result column's own name label
    is not prose (``without_column_labels``).
    """
    have = _value_nums(values)
    scanned = without_column_labels(text or "", rows)
    return [n for n in _money_like(scanned) if not any(_close(n, h) for h in have)]


def _cell_float(val: Any) -> float | None:
    """A numeric cell. SQL DECIMAL arrives as Decimal, not float."""
    if isinstance(val, bool) or not isinstance(val, (int, float, Decimal)):
        return None
    return float(val)


def _row_grounded_candidates(rows: list[dict[str, Any]]) -> list[float]:
    """Numeric facts a listing may honestly render from the result set.

    Direct cells plus same-row |a−b| (shortfall / gap). Never ×/÷100 — that
    launders invented currency that happens to equal qty×100 into values[] under
    a green badge (R-0003 recheck). Never invents a figure not recoverable as a
    cell or same-row absolute difference.
    """
    out: list[float] = []
    seen: set[float] = set()
    for row in rows:
        nums: list[float] = []
        for val in row.values():
            num = _cell_float(val)
            if num is not None:
                nums.append(num)
                if num not in seen:
                    seen.add(num)
                    out.append(num)
        for i, a in enumerate(nums):
            for b in nums[i + 1 :]:
                diff = abs(a - b)
                if diff not in seen:
                    seen.add(diff)
                    out.append(diff)
    return out


_RATIO_COLUMN = frozenset(
    {"ratio", "share", "fraction", "frac", "rate", "proportion", "prop"}
)
_PERCENT_COLUMN = frozenset({"pct", "percent", "percentage", "perc"})


def _prose_literals(text: str) -> list[tuple[float, str, bool]]:
    """Money-like literals with their written precision and whether each is a percent."""
    spaced = _ATTACHED_CURRENCY.sub(r"\1 ", text or "")
    out: list[tuple[float, str, bool]] = []
    for m in _NUMBER_IN_TEXT.finditer(spaced):
        raw = m.group(1)
        if "," not in raw and "." not in raw:
            continue
        try:
            n = float(raw.replace(",", ""))
        except ValueError:
            continue
        tail = spaced[m.end() :]
        is_pct = bool(re.match(r"\s*(?:%|％|percent\b|per cent\b|pct\b)", tail, re.I))
        out.append((n, raw.replace(",", ""), is_pct))
    return out


def _rounded_match(stated: float, value: float, literal: str | None = None) -> bool:
    """Match a row figure rounded to the decimal precision actually written."""
    if _close(stated, value):
        return True
    written = literal if literal is not None else str(stated)
    if "." not in written:
        return False
    decimals = len(written.split(".", 1)[1])
    try:
        from decimal import ROUND_HALF_UP

        unit = Decimal(1).scaleb(-decimals)
        return Decimal(str(value)).quantize(unit, rounding=ROUND_HALF_UP) == Decimal(
            str(stated)
        ).quantize(unit, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return False


def _ratio_cells(rows: list[dict[str, Any]]) -> list[float]:
    """Direct cells from columns that are ratios; not counts, sums or differences."""
    out: list[float] = []
    for row in rows:
        for key, val in row.items():
            name = str(key).lower()
            tokens = set(re.split(r"[^a-z0-9]+", name))
            if tokens & _PERCENT_COLUMN:
                continue
            num = _cell_float(val)
            if num is None or abs(num) > 1:
                continue
            if tokens & _RATIO_COLUMN or ("/" in name and not re.search(r"\*\s*100", name)):
                out.append(num)
    return out


def _grounded_prose_figures(
    text: str,
    existing: list[dict[str, Any]],
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Promote prose figures that are recoverable from row cells into values[].

    Direct cells are already harvested by ``_ensure_values``. Live reorder /
    low-stock answers often also print shortfall (= reorder − qty) which is not
    a selected column — still citeable from the row, so E4 can hold without
    inventing.
    """
    if not rows:
        return []
    grounded = _row_grounded_candidates(rows) + _full_numeric_column_sums(rows)
    row_total = float(len(rows))
    have = _value_nums(existing)
    out: list[dict[str, Any]] = []
    idx = len(existing)
    literals = _prose_literals(text or "")
    ratios = _ratio_cells(rows)
    for n in _money_like(text or ""):
        if any(_close(n, h) for h in have):
            continue
        if n == row_total:
            out.append({"id": "v_count", "value": row_total, "label": "row_count"})
            have.append(row_total)
            continue
        occurrences = [(raw, pct) for value, raw, pct in literals if value == n]
        if not occurrences or not all(
            any(_rounded_match(n, g, raw) for g in grounded)
            or (pct and any(_rounded_match(n, g * 100.0, raw) for g in ratios))
            for raw, pct in occurrences
        ):
            continue
        out.append({"id": f"v{idx}", "value": n, "label": "grounded"})
        have.append(n)
        idx += 1
    return out


#: ``values[]`` label of a number the asker typed and the statement filtered on.
ASKED_LIMIT = "asked_limit"


def _asked_limits(
    text: str,
    question: str | None,
    sql_used: str | None,
    values: list[dict[str, Any]],
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """The asker's own limit, repeated beside a result figure.

    "10 orders were worth more than 10,000" states one figure, and 10,000 is the
    question's. It counts only when the question holds it, the executed statement
    compares with it, and the text also states a number the query returned, so a
    limit can never stand in for the answer.
    """
    orphans = orphan_money_figures(text, values, rows)
    if not orphans or not question or not _executed_query(sql_used):
        return []
    from dms_executor.sql_currency import compared_numbers

    asked = _all_numbers(question)
    limits = [n for n in compared_numbers(str(sql_used)) if n in asked]
    if not limits or not all(n in limits for n in orphans):
        return []
    cells = [c for row in rows for c in (_cell_float(v) for v in row.values()) if c is not None]
    stated = [n for n in _all_numbers(text) if n not in limits]
    if not any(_close(n, c) for n in stated for c in cells):
        return []
    start = len(values)
    return [
        {"id": f"v{start + i}", "value": n, "label": ASKED_LIMIT}
        for i, n in enumerate(sorted(set(orphans)))
    ]


def _all_numbers(text: str) -> list[float]:
    out: list[float] = []
    for m in _NUMBER_IN_TEXT.finditer(text or ""):
        try:
            out.append(float(m.group(1).replace(",", "")))
        except ValueError:
            continue
    return out


def _cited_figures(
    text: str,
    sources: list[dict[str, Any]],
    existing: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Promote figures the cited snippets actually contain into ``values[]``.

    An extracted number is a real value of the answer and it carries a source,
    so it belongs in ``values[]``. Doing this keeps E4 satisfied without
    weakening it — otherwise quoting "the penalty is 5,000.00" from a contract
    is refused, and a control that refuses legitimate work is a failure.
    """
    cited: list[float] = []
    for s in sources:
        cited.extend(_money_like(str(s.get("snippet") or "")))
    if not cited:
        return []

    have = [
        float(v["value"])
        for v in existing
        if isinstance(v, dict)
        and isinstance(v.get("value"), (int, float))
        and not isinstance(v.get("value"), bool)
    ]
    out: list[dict[str, Any]] = []
    idx = len(existing)
    for n in _money_like(text):
        if any(_close(n, h) for h in have):
            continue
        if not any(_close(n, c) for c in cited):
            continue
        out.append({"id": f"v{idx}", "value": n, "label": "quoted"})
        have.append(n)
        idx += 1
    return out


def unbacked_numbers(
    text: str,
    values: list[dict[str, Any]] | None,
    sources: list[dict[str, Any]] | None,
) -> list[float]:
    """Figures a no-query path renders that no cited snippet actually contains.

    A retrieval path may *quote* a number it can point at. It may not *compute*
    one: a sum, mean or top-N total appears verbatim in no snippet, which is how
    a model-authored total is told apart from an extracted literal.
    """
    cited: list[float] = []
    for s in sources or []:
        cited.extend(_money_like(str(s.get("snippet") or "")))

    candidates = list(_money_like(text))
    for v in values or []:
        if not isinstance(v, dict):
            continue
        raw = v.get("value")
        if not isinstance(raw, (int, float)) or isinstance(raw, bool):
            continue
        if str(v.get("label")) == "row_count":
            continue  # cardinality of what was retrieved, not a claim about the data
        candidates.append(float(raw))

    return [n for n in candidates if not any(_close(n, c) for c in cited)]


def unmapped_badge(raw: str | None, *, abstained: bool) -> str | None:
    """The engine badge DMS does not recognise, or None when it maps cleanly."""
    if abstained:
        return None
    key = (raw or "abstain").strip()
    if key in ALLOWED_BADGES or key.lower() in _BADGE_MAP:
        return None
    return key


def _is_forbidden_receipt_status(raw: str) -> bool:
    return str(raw or "").strip().lower() in _FORBIDDEN_RECEIPT_STATUS


def _sql_filter_reasons(sql: str | None) -> list[dict[str, str]]:
    """WHERE / HAVING / FILTER atoms from executed SQL. Empty if none — never invented."""
    stripped = _SQL_COMMENT.sub(" ", str(sql or ""))
    stripped = re.sub(r"\s+", " ", stripped).strip()
    if not stripped:
        return []
    reasons: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for m in _AGG_FILTER.finditer(stripped):
        detail = m.group(1).strip().rstrip(";").strip()
        key = ("filter", detail.lower())
        if not detail or key in seen:
            continue
        seen.add(key)
        reasons.append({"kind": "filter", "detail": detail[:500]})
    # FILTER (WHERE ...) is not a query-level WHERE; strip it before clause scan.
    stripped_wo_filter = _AGG_FILTER.sub(" ", stripped)
    for m in _WHERE_HAVING_CHUNK.finditer(stripped_wo_filter):
        detail = m.group(2).strip().rstrip(";").strip()
        kind = m.group(1).lower()
        key = (kind, detail.lower())
        if not detail or key in seen:
            continue
        seen.add(key)
        reasons.append({"kind": kind, "detail": detail[:500]})
    return reasons


def _normalize_exclude_reasons(raw: Any) -> list[dict[str, str]] | None:
    """Caller-supplied exclude list, or None to derive. COMPLETE / malformed is None."""
    if raw is None:
        return None
    if not isinstance(raw, list):
        return None
    out: list[dict[str, str]] = []
    for item in raw:
        if isinstance(item, str):
            detail = item.strip()
            if not detail:
                continue
            if _is_forbidden_receipt_status(detail):
                return None
            out.append({"kind": "filter", "detail": detail[:500]})
            continue
        if not isinstance(item, dict):
            return None
        detail = str(
            item.get("detail") or item.get("reason") or item.get("why") or ""
        ).strip()
        kind = str(item.get("kind") or "filter").strip().lower() or "filter"
        if _is_forbidden_receipt_status(kind):
            return None
        if not detail:
            continue
        out.append({"kind": kind[:40], "detail": detail[:500]})
    return out


def _full_numeric_column_sums(rows: list[dict[str, Any]]) -> list[float]:
    """Sums of columns that are numeric on every include row.

    A missing cell is not treated as zero — that is the silent pad this
    receipt exists to forbid.
    """
    if not rows:
        return []
    keys: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            if key in seen:
                continue
            seen.add(key)
            keys.append(key)
    out: list[float] = []
    for key in keys:
        col: list[float] = []
        ok = True
        for row in rows:
            num = _cell_float(row.get(key))
            if num is None:
                ok = False
                break
            col.append(num)
        if ok and col:
            out.append(sum(col))
    return out


def invented_totals(
    values: list[dict[str, Any]] | None,
    rows: list[dict[str, Any]] | None,
) -> list[float]:
    """Stated figures that are neither include cells nor a full-column sum."""
    row_list = [dict(r) for r in (rows or []) if isinstance(r, dict)]
    grounded = _row_grounded_candidates(row_list) + _full_numeric_column_sums(row_list)
    out: list[float] = []
    for v in values or []:
        if not isinstance(v, dict):
            continue
        if str(v.get("label") or "") in {"row_count", ASKED_LIMIT}:
            continue
        raw = v.get("value")
        if not isinstance(raw, (int, float)) or isinstance(raw, bool):
            continue
        fv = float(raw)
        if not any(_close(fv, g) for g in grounded):
            out.append(fv)
    return out


def build_audit_receipt(
    *,
    abstained: bool,
    badge: str,
    rows: list[dict[str, Any]],
    sql_used: str | None,
    assumptions: list[str],
    exclude_reasons: list[Any] | None = None,
) -> dict[str, Any]:
    """Include / exclude / unsure from executed evidence. Never status COMPLETE."""
    include_rows = [dict(r) for r in rows if isinstance(r, dict)]
    executed = _executed_query(sql_used)
    include: dict[str, Any]
    exclude: dict[str, Any]
    unsure: dict[str, Any]
    if abstained:
        include = {
            "status": "na",
            "row_count": 0,
            "rows": [],
            "why": "N/A: abstained; no include set",
        }
    elif include_rows:
        include = {
            "status": "rows",
            "row_count": len(include_rows),
            "rows": include_rows,
            "why": (
                "executed result rows that produced the certified figures "
                "(query grain / LIMIT); not a claim of full-table completeness"
                if executed
                else (
                    "result rows returned with the answer; not a SQL grain claim"
                )
            ),
        }
    else:
        include = {
            "status": "na",
            "row_count": 0,
            "rows": [],
            "why": (
                "N/A: document retrieval; include set is cited snippets, "
                "not SQL rows"
                if not executed
                else "N/A: executed SQL returned no include rows"
            ),
        }

    caller = _normalize_exclude_reasons(exclude_reasons)
    derived = _sql_filter_reasons(sql_used) if executed else []
    if abstained:
        exclude = {
            "status": "na",
            "reasons": [],
            "why": "N/A: abstained; no exclude receipt",
        }
    elif caller:
        exclude = {
            "status": "filters",
            "reasons": caller,
            "why": "caller-supplied exclude reasons; not invented",
        }
    elif derived:
        exclude = {
            "status": "filters",
            "reasons": derived,
            "why": (
                "extracted from executed SQL WHERE/HAVING/FILTER; "
                "grain-level exclusions not claimed"
            ),
        }
    elif executed:
        exclude = {
            "status": "na",
            "reasons": [],
            "why": (
                "N/A: no WHERE/HAVING/FILTER in executed SQL; "
                "none excluded at result grain"
            ),
        }
    else:
        exclude = {
            "status": "na",
            "reasons": [],
            "why": "N/A: document retrieval; no SQL filter grain",
        }

    if abstained:
        why_unsure = next(
            (a for a in assumptions if str(a).strip()),
            "abstained; badge=ABSTAIN",
        )
        # Names, not literals: a literal ABSTAIN dict is a second builder.
        abstain_badge = "ABSTAIN"
        abstain_flag = True
        unsure = {
            "status": "abstain",
            "abstained": abstain_flag,
            "badge": abstain_badge,
            "why": str(why_unsure),
        }
    else:
        unsure = {
            "status": "none",
            "abstained": False,
            "badge": badge,
            "why": f"not abstained; badge={badge}",
        }
    return {"include": include, "exclude": exclude, "unsure": unsure}


def normalize_badge(raw: str | None, *, abstained: bool) -> str:
    """Map an engine badge onto the customer vocabulary. Unknown means abstain.

    The default used to be ``L2_VALIDATED`` - a *confident* badge. So any badge
    string the engine grew that DMS had not learned yet arrived on the customer
    envelope reading "This SQL was generated, then checked." E5 cannot catch it,
    because the fallback is itself a member of ALLOWED_BADGES; the envelope is
    internally consistent and wrong.

    That is not hypothetical. ``needs_clarification`` is a live engine constant
    today, and the engine is under active development, so the vocabulary can
    grow on the other side of an HTTP boundary at any time. Defaulting an
    unknown to confidence means the failure mode of *DMS falling behind Cortex*
    is a green badge over an answer nobody validated - the exact shape hard
    rule 10a exists to prevent.

    Unknown now means ABSTAIN. Losing coverage when the engine moves ahead is a
    cost; stating a number under a badge we cannot vouch for is not recoverable.
    Callers that want to tell the user *what* was unrecognised should ask
    ``unmapped_badge`` before calling this.
    """
    if abstained:
        return "ABSTAIN"
    key = (raw or "abstain").strip()
    if key in ALLOWED_BADGES:
        return key
    return _BADGE_MAP.get(key.lower(), "ABSTAIN")


def _ensure_values(
    values: list[dict[str, Any]] | None,
    rows: list[dict[str, Any]] | None,
    *,
    abstained: bool,
) -> list[dict[str, Any]]:
    """Promote numeric cells so E4 never sees orphan decimals in prose.

    Listings (top-N, spend-by-country, low-stock) print many numbers in ``text``.
    A single ``v0`` from the first row is insufficient — harvest numerics from
    every row (capped) and merge with any caller-supplied values.
    """
    if abstained:
        return []
    out: list[dict[str, Any]] = [dict(v) for v in (values or []) if isinstance(v, dict)]
    seen: set[float] = set()
    for v in out:
        raw = v.get("value")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            seen.add(float(raw))

    rows = list(rows or [])
    idx = len(out)
    for row in rows:
        for key, val in row.items():
            fv = _cell_float(val)
            if fv is None:
                continue
            if any(abs(fv - s) < 1e-9 for s in seen):
                continue
            out.append({"id": f"v{idx}", "value": fv, "label": str(key)})
            seen.add(fv)
            idx += 1
            if idx >= 80:
                break
        if idx >= 80:
            break

    if out:
        return out
    if not rows:
        return [{"id": "v_count", "value": 0.0, "label": "row_count"}]
    return [{"id": "v_count", "value": float(len(rows)), "label": "row_count"}]


def chart_from_rows(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Fallback when Cortex omits chart_spec: category + measure → hbar.

    Same builder the Cortex contract path uses. None when rows do not fit
    (no string category plus numeric measure). Do not invent a shell.
    """
    if not rows:
        return None
    keys = list(rows[0].keys())
    num_key = next(
        (
            k
            for k in keys
            if _cell_float(rows[0].get(k)) is not None
        ),
        None,
    )
    cat_key = next((k for k in keys if k != num_key and isinstance(rows[0].get(k), str)), None)
    if num_key and cat_key:
        return {"kind": "hbar", "x": cat_key, "y": num_key, "title": "Result"}
    return None


def _cut_off_name(source: dict[str, Any]) -> str:
    container = str(source.get("container") or source.get("name") or "a source table")
    return container.removeprefix("bronze:").removeprefix("bronze.")


def _cut_off_label(source: dict[str, Any]) -> str:
    """``x (landed N rows)`` for a source whose landing hit its cap."""
    name = _cut_off_name(source)
    rows = source.get("landed_rows")
    if isinstance(rows, int) and rows >= 0:
        return f"{name} (landed {rows:,} rows)"
    return name


def _dedupe_cut(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for source in sources:
        key = _cut_off_name(source).lower()
        if key not in seen:
            seen.add(key)
            out.append(source)
    return out


def _landings_read(sql: str | None) -> list[dict[str, Any]]:
    """Registry stamps for the ``bronze.*`` tables ``sql`` reads.

    Each is ``{container, extracted_at, truncated, landed_rows}``. Tables
    outside ``bronze`` and CTE names are not landings and are skipped. An
    unreadable statement or registry gives ``[]``: nothing is invented.
    """
    if not sql or not sql.strip():
        return []
    try:
        import sqlglot
        from sqlglot import exp

        from dms_executor.demo_warehouse import SERVING_DIALECT

        tree = sqlglot.parse_one(sql, read=SERVING_DIALECT)
        names = sorted(
            {
                str(t.name).lower()
                for t in (tree.find_all(exp.Table) if tree is not None else [])
                if str(t.db or "").lower() == "bronze" and t.name
            }
        )
    except Exception:  # noqa: BLE001 -- unreadable SQL: no landing claimed
        return []
    if not names:
        return []
    from dms_executor.bronze import lookup_ingest_watermarks

    marks = lookup_ingest_watermarks()
    out: list[dict[str, Any]] = []
    for name in names:
        rec = marks.get(f"bronze.{name}")
        if not rec:
            continue
        out.append(
            {
                "container": f"bronze.{name}",
                "extracted_at": rec.get("extracted_at"),
                "truncated": True if rec.get("truncated") is True else None,
                "landed_rows": rec.get("row_count"),
            }
        )
    return out


def _reads_the_whole_table(sql: str | None) -> bool:
    """True unless ``sql`` is a key-filtered row read.

    An aggregate, GROUP BY, DISTINCT, window, ORDER BY with LIMIT, or a read
    with no WHERE needs every row of the table, so over a cut-off table its
    answer is partial. Unparseable SQL counts as needing every row.
    """
    if not sql or not sql.strip():
        return True
    try:
        import sqlglot
        from sqlglot import exp

        from dms_executor.demo_warehouse import SERVING_DIALECT

        tree = sqlglot.parse_one(sql, read=SERVING_DIALECT)
    except Exception:  # noqa: BLE001 -- unreadable SQL fails closed
        return True
    if tree is None:
        return True
    if any(
        tree.find(kind) is not None
        for kind in (exp.AggFunc, exp.Group, exp.Distinct, exp.Window, exp.Limit)
    ):
        return True
    return tree.find(exp.Where) is None


def _data_as_of(as_of: str, sources: list[dict[str, Any]]) -> str:
    """The oldest ``extracted_at`` of the cited sources, never newer than ``as_of``.

    CONNECT-TRUTH-01 (#762): a landed table is as old as its pull, so an answer
    over it is too. A source with no stamp (a file upload, no registry row)
    leaves ``as_of`` alone; no time is invented. The stamp is returned verbatim,
    so the envelope shows the same string as the receipt and the source card.
    """
    ceiling = _iso_instant(as_of)
    best: str | None = None
    best_at: datetime | None = None
    for source in sources:
        stamp = source.get("extracted_at")
        if not isinstance(stamp, str):
            continue
        at = _iso_instant(stamp)
        if at is None:
            continue
        # Against the caller to the whole second: ``as_of`` defaults to a
        # clock without fractions, so a pull in the same second still counts.
        if ceiling is not None and at.replace(microsecond=0) > ceiling:
            continue
        if best_at is None or at < best_at:
            best, best_at = stamp, at
    return best if best is not None else as_of


def _iso_instant(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def build_answer_envelope(
    *,
    answer_id: str,
    text: str,
    badge: str,
    abstained: bool | None = None,
    values: list[dict[str, Any]] | None = None,
    sql_used: str | None = None,
    assumptions: list[str] | str | None = None,
    as_of: str | None = None,
    contributing_sources: list[dict[str, Any]] | None = None,
    drillthrough_token: str | None = None,
    audit_id: str | None = None,
    ask_mode: str = "live",
    demo_fallback_used: bool = False,
    space_id: str | None = None,
    session_id: str | None = None,
    rows: list[dict[str, Any]] | None = None,
    chart: dict[str, Any] | None = None,
    suggestions: list[str] | None = None,
    route: str | None = None,
    demo_fallback_banner: bool | None = None,
    grounded_tables: list[str] | None = None,
    question: str | None = None,
    competing_scopes: list[str] | None = None,
    constraint_trace: list[dict[str, Any]] | None = None,
    cascade_path: bool = False,
    exclude_reasons: list[Any] | None = None,
    column_schema: dict[str, Any] | None = None,
    run_id: str | None = None,
    judged: bool = False,
    _from_builder: bool = False,
) -> dict[str, Any]:
    """Sole envelope constructor — badge and abstained stay in lockstep."""
    badge_norm_probe = normalize_badge(badge, abstained=False)
    if abstained is None:
        abstained = badge_norm_probe == "ABSTAIN" or str(badge).upper() == "ABSTAIN"
    badge_out = normalize_badge(badge, abstained=bool(abstained))
    abstained = badge_out == "ABSTAIN"

    if isinstance(assumptions, str):
        assumptions_list = [assumptions] if assumptions.strip() else []
    else:
        assumptions_list = [str(a) for a in (assumptions or []) if a is not None]

    # Normalize before E9 so Cortex ``content`` becomes ``snippet`` — otherwise
    # every doc path looks uncited and the quote-allowed control fails.
    sources = normalize_contributing_sources(
        contributing_sources,
        space_id=space_id,
    )
    sources = stamp_contributing_source_watermarks(sources)
    outside_demo = False
    if not abstained and _demo_sources_outside_space(sources, space_id):
        # A confident badge over demo-warehouse sources in a customer Space
        # is the served WRONG. Drop the figure before any later check cites it.
        outside_demo = True
        badge_out = "ABSTAIN"
        abstained = True
        text = (
            "I can't answer this from the demo warehouse. "
            "Demo answers are only for the demo Space."
        )
        assumptions_list.append("demo_scope: sources are outside the asked Space")
        sql_used = None
        sources = []
    rows_out = [dict(r) for r in (rows or []) if isinstance(r, dict)]
    values_out = _ensure_values(values, rows_out, abstained=abstained)

    # CCA-01 — cascade path fails closed if the schema is missing or a later
    # stage is CERTIFIED after a prior ABSTAIN/REFUSE. Encodings are not invented
    # here (CCA-03/04). Does not skip E9: numbers still need executed SQL.
    trace_out: list[dict[str, Any]] | None = None
    if cascade_path or constraint_trace is not None:
        from dms_executor.constraint_cascade import (
            ConstraintSchemaError,
            parse_trace,
            refuse_missing_schema,
        )

        try:
            trace_out = parse_trace(constraint_trace)
        except ConstraintSchemaError as exc:
            badge_out = "ABSTAIN"
            abstained = True
            if constraint_trace is None:
                miss = refuse_missing_schema()
                text = miss["text"]
                assumptions_list.extend(miss["assumptions"])
            else:
                text = (
                    f"Constraint cascade refused: {exc}. "
                    "Later stages did not run as CERTIFIED."
                )
                assumptions_list.append(f"CCA-01: {exc}")
            values_out = []
            rows_out = []
            sql_used = None
            trace_out = []

    # E9 — a path that executed no query has no authority to render a figure it
    # cannot point at. Demote rather than certify: a green badge over a prose
    # total is what put a wrong number in front of a client (F26).
    if not abstained and not _executed_query(sql_used):
        values_out = values_out + _cited_figures(text or "", sources, values_out)
        if unbacked_numbers(text or "", values_out, sources):
            named = ", ".join(
                dict.fromkeys(
                    str(s.get("container")) for s in sources if s.get("container")
                )
            )
            badge_out = "ABSTAIN"
            abstained = True
            text = (
                f"Found relevant text in {named}, but could not certify a figure from it."
                if named
                else "Could not certify a figure from the retrieved text."
            ) + (
                " No executed query backs these numbers, and they do not appear in the"
                " cited text. Ask this as a data question over a granted table to get a"
                " certified number."
            )
            assumptions_list.append("L3 retrieval path: uncited figures withheld (E9)")

    # Hard rule 12 safety net — executed SQL that matches nothing must not
    # ship a confident green badge (BETA vs SKU-BETA / KL vs Kuala Lumpur).
    # COUNT(*) returning one zero-row is fine; a bare empty result set is not.
    if not abstained and _executed_query(sql_used) and not rows_out:
        badge_out = "ABSTAIN"
        abstained = True
        text = (
            "No matching rows for that filter. Stored encodings may differ "
            "(e.g. BETA vs SKU-BETA, KL vs Kuala Lumpur). Use the exact value "
            "from the data, or ask without that filter."
        )
        text = plain_text(EMPTY_RESULT, text)
        assumptions_list.append(
            "empty result after executed SQL: withheld (hard rule 12)"
        )

    # CONNECT-TRUTH-01 (#762) — a cited table that hit its landing row cap is
    # a prefix of the source. A total, count, ranking or distinct list over it
    # is partial: abstain and say why. A key-filtered row read may still be
    # right, so it is served, never above L2, with the cut-off named.
    # The ask path often passes no source cards, so the bronze tables the
    # executed SQL reads are looked up in the landing registry as well.
    landed = _landings_read(sql_used) if _executed_query(sql_used) else []
    cut = _dedupe_cut([s for s in [*sources, *landed] if s.get("truncated") is True])
    if cut and not abstained:
        # Table names only in the text: a row count there is an uncited figure.
        named = ", ".join(_cut_off_name(s) for s in cut)
        if _reads_the_whole_table(sql_used):
            badge_out = "ABSTAIN"
            abstained = True
            text = (
                f"I can't answer this from {named}: the table was cut off when it "
                "landed, so a total, count or ranking over it would be partial. "
                "Land it again without the row cap, then ask again."
            )
            values_out = []
            rows_out = []
            sql_used = None
        else:
            if badge_out in {"L0_CERTIFIED", "L1_GOVERNED_METRIC"}:
                badge_out = "L2_VALIDATED"
            text = (
                f"{text} Partial data: {named} was cut off when it landed, "
                "so a matching row may be missing."
            ).strip()
        for s in cut:
            assumptions_list.append(
                f"cut_off_source: {_cut_off_label(s)} (landing row cap reached)"
            )

    # E9-03 — a confident badge with no rows and no executed SQL. Hard rule 12
    # covers SQL-that-matched-nothing. E9 covers uncited figures in prose. The
    # leftover is a governed_metric / semantic path that ships L1, a synthetic
    # v_count=0, and nothing a customer can check (live hostile pack 2026-08-28:
    # BETA / KL / Malay paraphrase).
    doc_quote = (route or "").lower() in _DOC_ROUTE_KINDS and bool(sources)
    if (
        not abstained
        and not rows_out
        and not _executed_query(sql_used)
        and not doc_quote
    ):
        badge_out = "ABSTAIN"
        abstained = True
        text = (
            "I don't have executed rows for that, so I cannot certify a figure. "
            "Name a table and a metric, or ground the ask in one uploaded file."
        )
        assumptions_list.append(
            "confident badge with no executed rows: withheld (E9-03)"
        )

    # E9-02 / F32 — ranking totals over non-unique Sales vs Wide_Fill (or
    # multi-file sales) scopes must not stay confident green. SQL-on-one-sheet
    # is not enough when the ask did not pin workbook+sheet.
    if not abstained:
        source_labels = _f32_source_scope_labels(sources)
        conflict = _should_demote_ambiguous_ranking(
            question=question,
            grounded_tables=grounded_tables,
            competing_scopes=competing_scopes,
            source_labels=source_labels,
            sql_used=sql_used,
            text=text or "",
            values=values_out,
            rows=rows_out,
        )
        if conflict:
            named = ", ".join(dict.fromkeys(_bare_label(c) for c in conflict))
            badge_out = "ABSTAIN"
            abstained = True
            text = (
                f"Scope conflict: category totals disagree across {named}. "
                "Name the workbook and sheet (or ground this ask in one file) "
                "before a certified ranking."
            )
            assumptions_list.append(
                "ambiguous multi-sheet ranking: scope conflict (E9-02/F32)"
            )

    # E10 (FF-01) — a grouped or ranked ask must not be settled with one
    # ungrouped scalar. Runs after the scope demote because scope is the more
    # specific complaint: if the ask was ambiguous about *which* data, saying so
    # is more useful than saying the shape was wrong.
    # ``judged`` (ANSWER-CHECK-01, DMS_JUDGE_GATES): the model check passed this
    # result against its question, so the four gates below that read the
    # question's words (E10, E12, E11, named year) do not run. Default False.
    if (
        not abstained
        and not judged
        and _should_demote_shape_mismatch(question=question, sql=sql_used, rows=rows_out)
        # ONE-TOTAL-01: "orders handled by staff in Penang" names whose orders, and the words
        # cannot tell that from a breakdown. The model wrote this SQL for this question, so
        # its total is served and called one total. "Top 3" and "for each" still refuse.
        and (badge_out != "AI_SQL_RAN" or _requests_multiple_rows(question, by=False))
    ):
        badge_out = "ABSTAIN"
        abstained = True
        text = (
            "You asked for a breakdown, and the query I matched returns a single "
            "total instead - it has no grouping, so it cannot answer per-group or "
            "top-N. Rather than show you one number as though it were the "
            "breakdown, I'm stopping here. Name the grouping column, or ask for "
            "the overall total if that is what you want."
        )
        assumptions_list.append(
            "grouped/ranked ask answered by an ungrouped scalar: shape mismatch (E10/FF-01)"
        )

    # E12 — inverse of E10. A one-number ask must not be settled by a grouped
    # ranking. Same class as Cortex ANS-02: adjacent answer, green badge.
    # TRIAL-01: a period-by-period answer the model wrote for this question is
    # what its SQL says it is, so the question's words do not refuse it.
    # CURRENCY-TOTALS-01: one total per currency is the total, since they cannot be added.
    per_currency = (
        badge_out == "AI_SQL_RAN"
        and not abstained
        and len(rows_out) > 1
        and _is_one_total_per_currency(rows_out, str(sql_used or ""))
    )
    if per_currency:
        text = say_each_currency(text, rows_out, str(sql_used or ""))
    series = badge_out == "AI_SQL_RAN" and (
        per_currency
        or _is_time_series(str(sql_used or ""))
        or _is_unit_split(str(sql_used or ""))
    )
    if (
        not abstained
        and not series
        and not judged
        and _should_demote_scalar_ask_got_ranking(question=question, sql=sql_used, rows=rows_out)
    ):
        badge_out = "ABSTAIN"
        abstained = True
        text = (
            "You asked for one total, and the query I matched returns a grouped "
            "ranking instead. Those figures answer a different question. Rather "
            "than show a breakdown as though it were the total, I'm stopping "
            "here. Ask for the breakdown by name, or for the overall total."
        )
        assumptions_list.append(
            "scalar ask answered by a grouped ranking: shape mismatch (E12/ANS-02)"
        )

    # WALL-CLOCK-01 (F-TBD-133) — the SQL compares the data with today, and the
    # data it reads ends well before today: the figure counts the gap, not the
    # business. Reads the SQL and the lake the answer ran on, never the question.
    if not abstained and _executed_query(sql_used):
        from dms_executor.wall_clock import stale_clock
        from dms_executor.warehouse_identity import executed_lake

        stale = stale_clock(sql_used, executed_lake())
        if stale is not None:
            badge_out = "ABSTAIN"
            abstained = True
            text = (
                f"This query compares the data with today's date ({stale.today:%d %b %Y}), "
                f"but the data it reads ends on {stale.data_end:%d %b %Y}. "
                "A figure from it would count everything after that date as if it "
                "had happened, so I'm not showing it. Ask again with a date inside "
                f"the data, for example \"as of {stale.data_end:%d %b %Y}\"."
            )
            assumptions_list.append(
                f"query reads today's date but its data ends {stale.data_end.isoformat()} "
                f"({', '.join(stale.columns)}): figure withheld (WALL-CLOCK-01)"
            )

    # Named-workbook ask answered from the demo warehouse (not bronze).
    if not abstained and _should_demote_xlsx_ask_hit_demo_warehouse(
        question=question, sql=sql_used
    ):
        badge_out = "ABSTAIN"
        abstained = True
        text = (
            "You named a workbook, and the query I matched reads the demo "
            "warehouse instead of that file. Those figures answer a different "
            "dataset. Rather than show them as though they came from the "
            "upload, I'm stopping here. Ground the ask in that file, or ask "
            "without a filename to use the Space warehouse."
        )
        assumptions_list.append(
            "xlsx-named ask answered from demo warehouse: scope mismatch"
        )

    # E11 (FF-02) — a negated ask must not be settled by a metric whose filter
    # asserts the positive. Runs last so a shape or scope complaint stays the
    # more specific reason when both apply.
    inverted = None
    if not abstained and not judged:
        inverted = _polarity_conflict_label(question=question, sql=sql_used)
    if inverted:
        badge_out = "ABSTAIN"
        abstained = True
        text = (
            f"You asked to exclude {inverted}, but the query I matched filters "
            f"for {inverted} being true. That is the inverse of the question, "
            f"so I cannot confirm the figure. Rather than show you the positive "
            f"count as though it answered the negated ask, I'm stopping here."
        )
        assumptions_list.append(
            "negated ask answered by a positive filter: polarity mismatch (E11/FF-02)"
        )

    # Epic bar (2) KEEP_HOLD / GEN-03: a named year with no year in SQL is
    # all-time history wearing that year's question. 2099 is the pinned case.
    pad_year = None if (abstained or judged) else _all_time_year_pad(question, sql_used)
    if pad_year:
        badge_out = "ABSTAIN"
        abstained = True
        text = (
            f"You asked about {pad_year}, but the query I matched is not "
            f"filtered to that year. All-time history is not {pad_year}, so I "
            f"cannot confirm the figure. Rather than pad last year's total as "
            f"that year, I'm stopping here."
        )
        assumptions_list.append(
            f"named year {pad_year} answered by unfiltered history: all-time pad"
        )

    if not abstained and _forecast_history_pad(question, sql_used):
        badge_out = "ABSTAIN"
        abstained = True
        text = (
            "You asked for a forecast, but the query I matched reads historical "
            "transactions. That is not a prediction, so I cannot confirm the "
            "figure. Rather than pad history as a forecast, I'm stopping here."
        )
        assumptions_list.append(
            "predict/forecast ask answered by historical SQL: history pad"
        )

    # PII-01 before E4: IC/phone digits in k=v prose must not look like uncited money.
    # Detector errors fail closed (string cells become DMSMASK_unknown_00).
    # Dates: sqlglot lineage carries a birth cue through an alias.
    # Passport shapes: a code exemption needs the source column, not the alias.
    # No SQL keeps the birth-cue rule and does not exempt codes.
    # column_schema is the connection the answer ran against. The caller
    # passes it in. This constructor does not load a schema and does not
    # read DEMO_TABLES. No schema, or a schema qualify cannot use, leaves
    # a star untraced, and an untraced column stays masked.
    # Unresolved lineage fails closed. sqlglot stays in sql_currency.
    column_sources = None
    if _executed_query(sql_used):
        from dms_executor.sql_currency import served_column_sources

        column_sources = served_column_sources(str(sql_used), schema=column_schema)
    # BANK-02: a path that ran its SQL locally recorded nothing in the audit trace; take
    # the statement now, before it is masked, so the audit scrub sees the real text.
    executed_trace.record_unmasked(str(sql_used) if sql_used else None, len(rows_out or []))
    masked = fail_closed_mask_payload(
        text=text or "",
        rows=rows_out,
        values=values_out,
        sources=sources,
        chart=chart,
        sql_used=sql_used,
        column_sources=column_sources,
    )
    text = masked["text"]
    rows_out = masked["rows"]
    values_out = masked["values"]
    sources = masked["sources"]
    chart = masked["chart"]
    sql_used = masked["sql_used"]

    # E14 (FIG-FIDELITY-01, dms#508) - a served figure is the figure the query
    # returned. A figure the masker rewrote (digits of a float that look like a
    # phone, an integer with a phone or account shape, a figure a longer match
    # ran into) is withheld here, never shown as a mask. The mask itself is
    # never undone (dms#318). Before E4, so the reason names what happened.
    if not abstained:
        broken = figure_fidelity_violations(text or "", rows_out)
        if masked.get("figure_hits"):
            broken.insert(0, "the mask rewrote a figure the result holds")
        if broken:
            badge_out = "ABSTAIN"
            abstained = True
            text = (
                "This answer shows a figure that does not match the query "
                "result. Rather than show a number I cannot stand behind, I'm "
                "stopping here. Ask again, or ask for the columns you need by "
                "name."
            )
            assumptions_list.append(
                f"rendered figure differs from query result: withheld (E14 {broken[0]})"
            )

    # E4 (ENV-E4 / dms#28) — money-like prose must be citeable from the result.
    # ``assert_envelope_valid`` raises on orphans → customer 500 on the ask path.
    # Promote figures grounded in row cells or same-row |a−b| (shortfall); if any
    # orphan remains, abstain rather than invent or crash (R-0005: matching
    # listings keep their green badge via the promote path).
    if not abstained:
        values_out = values_out + _grounded_prose_figures(
            text or "", values_out, rows_out
        )
        values_out = values_out + _asked_limits(
            text or "", question, sql_used, values_out, rows_out
        )
        orphans = orphan_money_figures(text or "", values_out, rows_out)
        if orphans:
            badge_out = "ABSTAIN"
            abstained = True
            text = (
                "This answer states figure(s) I cannot cite from the query "
                "result. Rather than show numbers I cannot stand behind, I'm "
                "stopping here. Ask for columns returned by the query, or a "
                "metric that includes the figure in the result set."
            )
            assumptions_list.append(
                "prose figure not in query result: withheld (E4)"
            )

    # ONTOLOGY-AUDIT-01 — a stated figure that is not in include rows (and is
    # not a full-column sum of those rows) is an invented total. Demote rather
    # than pad include rows with zeros to make the number look complete.
    if not abstained and _executed_query(sql_used) and rows_out:
        invented = invented_totals(values_out, rows_out)
        if invented:
            badge_out = "ABSTAIN"
            abstained = True
            text = (
                "This answer states figure(s) I cannot cite from the include "
                "rows. Rather than pad or invent a total, I'm stopping here."
            )
            assumptions_list.append(
                "stated figure not in include rows: withheld (ONTOLOGY-AUDIT-01)"
            )

    if abstained:
        values_out = []
        sources = []
        drillthrough_token = None
        rows_out = []
        chart = None
    elif sources and not drillthrough_token and ask_mode == "demo":
        # Demo has no Cortex drillthrough mint — opaque stub satisfies E7 shape.
        drillthrough_token = "demo_no_drillthrough"

    if demo_fallback_used and demo_fallback_banner is None:
        demo_fallback_banner = True

    # Non-abstain always keeps sql_used when provided; E3 requires it.
    # Doc-RAG has no statement — keep the comment stub so E3 is satisfied while
    # ``_executed_query`` still returns False (E9 authority stays honest).
    sql_out = sql_used
    if not abstained and not _executed_query(sql_out):
        sql_out = "-- document retrieval (no SQL)"

    env: dict[str, Any] = {
        "answer_id": answer_id,
        "text": text or "",
        "values": values_out,
        "badge": badge_out,
        "abstained": abstained,
        "sql_used": sql_out,
        "assumptions": assumptions_list,
        "as_of": _data_as_of(as_of or _now(), [*sources, *landed]),
        "contributing_sources": sources,
        "drillthrough_token": drillthrough_token,
        "audit_id": audit_id or answer_id,
        "ask_mode": ask_mode,
        "demo_fallback_used": bool(demo_fallback_used),
        "space_id": space_id,
        "session_id": session_id,
        "rows": rows_out,
        "chart": chart,
        "suggestions": list(suggestions or []),
        "route": route,
        # What the manifest actually granted this turn. The UI used to count its
        # own selection list, which said "Grounded in 1 file" over a manifest
        # holding all six demo tables (dms#5). The count a viewer reads has to
        # come from the manifest, not from the request that asked for it.
        "grounded_tables": list(grounded_tables or []),
        "audit_receipt": build_audit_receipt(
            abstained=bool(abstained),
            badge=badge_out,
            rows=rows_out,
            sql_used=sql_out,
            assumptions=assumptions_list,
            exclude_reasons=None if abstained else exclude_reasons,
        ),
    }
    if trace_out is not None:
        env["constraint_trace"] = trace_out
    if demo_fallback_banner is not None:
        env["demo_fallback_banner"] = bool(demo_fallback_banner)
    # SQL submit id only. Empty / missing stays off the dict so an envelope
    # Cortex did not tag is byte-identical to one built without this argument.
    if isinstance(run_id, str) and run_id.strip():
        env["run_id"] = run_id
    masked = mask_unknown_keys(env)
    if unicode_ident_enabled():
        raw_rows = masked.get("rows")
        if isinstance(raw_rows, list):
            masked["rows"] = relabel_row_headers(raw_rows)
    # Lazy: this module must not import the quarantine filter at load.
    from dms_executor.skills_quarantine import config_stamp

    stamp = config_stamp()
    if stamp:
        masked["skills_quarantine"] = stamp
    if abstained and not _from_builder:
        from dms_executor.abstain import build_abstain

        ask_back: dict[str, Any] = {}
        if outside_demo:
            ask_back["text"] = (
                "That figure cites the demo warehouse, which this Space does not "
                "read. Grant a source in this Space, then ask again."
            )
        build_abstain(
            reason="demo_scope" if outside_demo else "envelope_demoted",
            question=question or "",
            sql=sql_out if isinstance(sql_out, str) else None,
            retries=0,
            stage="demo_scope" if outside_demo else "envelope",
            abstain_reason="demo_scope" if outside_demo else None,
            demote=masked,
            **ask_back,
        )
        if outside_demo:
            masked["reconfirm"] = {
                "reason_code": "demo_scope",
                "reason_text": (
                    "The figure cites the demo warehouse, which this Space does not read."
                ),
                "suggested_question": question or "",
                "closest_question": question or "",
                "missing": "a granted source in this Space",
            }
    # CHART-SPEC-01. Off, this returns the same dict and sends no prompt.
    # R1-RUNTIME-01. Off, the same dict. On and degraded, banner keys only.
    from cortex_client.runtime_check import attach_runtime_banner

    from dms_executor.chart_spec import attach_chart_spec
    from dms_executor.confidence import stamp_confidence

    return stamp_confidence(attach_runtime_banner(attach_chart_spec(masked)))


def _infer_source_kind(name: str, raw_kind: str | None) -> str:
    if raw_kind:
        key = str(raw_kind).lower()
        if key in ("sql", "xlsx", "csv", "parquet", "pdf", "api"):
            return key
        if key in ("document", "doc", "unstructured"):
            return "pdf"
    lower = name.lower()
    for ext, kind in _EXT_KIND.items():
        if lower.endswith(ext):
            return kind
    return "sql"


def normalize_contributing_sources(
    raw: list[Any] | None,
    *,
    space_id: str | None = None,
) -> list[dict[str, Any]]:
    """Map Cortex doc-RAG / SQL provenance into DMS Source panel cards (RAG-04)."""
    items = list(raw or [])
    out: list[dict[str, Any]] = []
    for i, item in enumerate(items):
        if isinstance(item, str):
            name = item.strip()
            if not name:
                continue
            base = name.rsplit("/", 1)[-1] if "/" in name else name
            out.append(
                {
                    "ref_id": f"doc_{i}",
                    "container": base,
                    "kind": _infer_source_kind(name, None),
                    "row_count": 1,
                    "contribution": 1.0 / max(len(items), 1),
                    "origin_uri": name,
                    **_source_space_id(space_id, name),
                }
            )
            continue
        if not isinstance(item, dict):
            continue
        d = dict(item)
        ref_id = str(d.get("ref_id") or d.get("source_id") or d.get("id") or f"src_{i}")
        container = str(
            d.get("container") or d.get("filename") or d.get("name") or d.get("ref") or ref_id
        )
        kind = _infer_source_kind(container, d.get("kind"))
        contrib = d.get("contribution")
        if contrib is None:
            pct = d.get("contribution_pct")
            contrib = float(pct) / 100.0 if pct is not None else 1.0 / max(len(items), 1)
        row_count = d.get("row_count")
        if row_count is None:
            row_count = d.get("chunk_count") or 1
        src: dict[str, Any] = {
            "ref_id": ref_id,
            "container": container,
            "kind": kind,
            "row_count": int(row_count),
            "contribution": float(contrib),
        }
        if d.get("member"):
            src["member"] = str(d["member"])
        if d.get("origin_uri"):
            src["origin_uri"] = str(d["origin_uri"])
        snippet = d.get("snippet") or d.get("content")
        if snippet:
            src["snippet"] = str(snippet)[:500]
        if d.get("chunk_index") is not None:
            src["chunk_index"] = int(d["chunk_index"])
        src.update(_source_space_id(space_id, src.get("origin_uri")))
        out.append(src)
    return out


def _source_space_id(space_id: str | None, origin: object) -> dict[str, str]:
    """The asked Space id, only when this source is one that Space read.

    A demo-warehouse origin in a customer Space is not that Space's data.
    Stamping the caller's id on it would say the customer read the demo rows.
    """
    if not space_id:
        return {}
    from dms_executor.demo_grants import is_demo_space
    from dms_executor.demo_warehouse import is_demo_warehouse_origin

    if not is_demo_space(space_id) and is_demo_warehouse_origin(origin):
        return {}
    return {"space_id": space_id}


def _demo_sources_outside_space(
    sources: list[dict[str, Any]],
    space_id: str | None,
) -> bool:
    """True when a customer Space is being handed demo-warehouse sources."""
    from dms_executor.demo_grants import is_demo_space
    from dms_executor.demo_warehouse import is_demo_warehouse_origin

    if is_demo_space(space_id):
        return False
    return any(is_demo_warehouse_origin(src.get("origin_uri")) for src in sources)


def _parse_numbers(text: str) -> list[float]:
    found: list[float] = []
    for m in _NUMBER_IN_TEXT.finditer(text or ""):
        raw = m.group(1).replace(",", "")
        try:
            found.append(float(raw))
        except ValueError:
            continue
    return found


def reserved_as_of_abstain(
    *,
    space_id: str | None = None,
    session_id: str | None = None,
    route: str = "generated",
    question: str | None = None,
    ask_mode: str = "live",
    sql: str | None = None,
    retries: int = 0,
    stage: str | None = None,
) -> dict[str, Any]:
    """Named ABSTAIN. $as_of was a placeholder. Zero rows. SQL did not run."""
    from dms_executor.abstain import build_abstain

    env = build_abstain(
        reason=RESERVED_PARAM_AS_OF,
        question=question or "",
        sql=sql,
        retries=retries,
        stage=stage or route or "reserved_as_of",
        abstain_reason=RESERVED_PARAM_AS_OF,
        answer_id="ans_reserved_as_of",
        text=RESERVED_PARAM_AS_OF,
        assumptions=[RESERVED_PARAM_AS_OF],
        rows=[],
        values=[],
        as_of=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        space_id=space_id,
        session_id=session_id,
        ask_mode=ask_mode,
        route=route,
    )
    assert_envelope_valid(env)
    # No SQL ran. Drop any leftover so this answer does not keep the previous clock.
    # build_abstain already wrote abstain:<stage>.
    clear_engine_clock()
    return env


def assert_envelope_valid(envelope: dict[str, Any]) -> None:
    """E1-E14 property assertions. Raises AssertionError on violation."""
    badge = envelope.get("badge")
    abstained = bool(envelope.get("abstained"))
    values = envelope.get("values") or []
    sources = envelope.get("contributing_sources") or []
    token = envelope.get("drillthrough_token")
    text = str(envelope.get("text") or "")
    as_of = envelope.get("as_of")
    sql_used = envelope.get("sql_used")
    audit_id = envelope.get("audit_id") or envelope.get("answer_id")

    # E5
    assert badge in ALLOWED_BADGES, f"E5: badge {badge!r} not in {sorted(ALLOWED_BADGES)}"

    # E1
    if abstained:
        assert badge == "ABSTAIN", f"E1: abstained=true but badge={badge!r}"
    else:
        assert badge != "ABSTAIN", "E1: badge=ABSTAIN but abstained=false"

    # E2
    if abstained:
        assert values == [] or values is None, "E2: abstain must have empty values[]"
        assert sources == [] or sources is None, (
            "E2: abstain must have empty contributing_sources[]"
        )
        assert token in (None, ""), "E2: abstain must have null drillthrough_token"

    # E3
    if not abstained:
        assert values, "E3: non-abstain requires non-empty values[]"
        assert isinstance(sql_used, str) and sql_used.strip(), "E3: non-abstain requires sql_used"
        assert isinstance(audit_id, str) and audit_id.strip(), "E3: non-abstain requires audit_id"

    # E4 — money-like / decimal literals in prose must appear in values[]
    if values and text and not abstained:
        env_rows_e4 = envelope.get("rows")
        orphans = orphan_money_figures(
            text,
            values if isinstance(values, list) else [],
            env_rows_e4 if isinstance(env_rows_e4, list) else [],
        )
        assert not orphans, (
            f"E4: orphan number {orphans[0]} in text not in "
            f"values[]={_value_nums(values if isinstance(values, list) else [])}"
        )

    # E14 (FIG-FIDELITY-01) - a served figure is the figure the query returned.
    if not abstained:
        env_rows_e14 = envelope.get("rows")
        broken = figure_fidelity_violations(
            text, env_rows_e14 if isinstance(env_rows_e14, list) else []
        )
        assert not broken, f"E14: {broken[0]}"

    # E6
    if envelope.get("demo_fallback_used") is True:
        assert envelope.get("demo_fallback_banner") is True, (
            "E6: demo_fallback_used requires demo_fallback_banner"
        )

    # E7. A Cortex document answer ran no SQL, so there is nothing to drill.
    # Its cards may go without a token only when every card is a document and
    # the envelope carries no rows. A table card always needs one.
    document_cards = (
        envelope.get("route") == DOCUMENT_ROUTE
        and not abstained
        and not _executed_query(sql_used)
        and not (envelope.get("rows") or [])
        and all(
            isinstance(s, dict) and s.get("kind") in _DOCUMENT_CARD_KINDS for s in sources
        )
    )
    if sources and not document_cards:
        assert token, "E7: contributing_sources non-empty requires drillthrough_token"
        # Live verify hook — demo tokens may be opaque stubs.
        if envelope.get("ask_mode") == "live" and not str(token).startswith("demo_"):
            assert len(str(token)) >= 8, "E7: drillthrough_token looks too short to verify"

    # E9 — no executed query means no authority to state a figure. A retrieval
    # path may quote a number a snippet contains; it may never compute one.
    if not abstained and not _executed_query(sql_used):
        unbacked = unbacked_numbers(text, values, sources)
        assert not unbacked, (
            f"E9: answer with no executed query renders uncited figures {unbacked} — "
            "a retrieval path may quote a number, never compute one"
        )

    # E13 (ONTOLOGY-AUDIT-01) — include / exclude / unsure, or explicit N/A.
    # Never COMPLETE. Include set is executed rows, never a padded extra total.
    receipt = envelope.get("audit_receipt")
    assert isinstance(receipt, dict), "E13: audit_receipt required"
    for key in ("include", "exclude", "unsure"):
        part = receipt.get(key)
        assert isinstance(part, dict), f"E13: audit_receipt.{key} required"
        status = str(part.get("status") or "").strip().lower()
        assert status, f"E13: audit_receipt.{key}.status required"
        assert not _is_forbidden_receipt_status(status), (
            f"E13: audit_receipt.{key}.status must not invent COMPLETE"
        )
        assert isinstance(part.get("why"), str) and str(part.get("why")).strip(), (
            f"E13: audit_receipt.{key}.why required"
        )
    inc = receipt["include"]
    inc_rows = inc.get("rows") if isinstance(inc.get("rows"), list) else None
    assert inc_rows is not None, "E13: include.rows required"
    assert inc.get("row_count") == len(inc_rows), "E13: include.row_count must equal include.rows"
    env_rows = envelope.get("rows") or []
    assert inc.get("row_count") == len(env_rows), "E13: include.row_count must equal envelope.rows"
    uns = receipt["unsure"]
    if abstained:
        assert inc.get("status") == "na", "E13: abstain include.status must be na"
        assert uns.get("status") == "abstain", "E13: abstain unsure.status must be abstain"
        assert uns.get("abstained") is True, "E13: abstain unsure.abstained must be true"
        assert inc.get("row_count") == 0, "E13: abstain include.row_count must be 0"
    else:
        assert uns.get("status") == "none", "E13: answered unsure.status must be none"
        assert uns.get("abstained") is False, "E13: answered unsure.abstained must be false"
        if _executed_query(sql_used):
            assert inc.get("status") == "rows", "E13: SQL answer include.status must be rows"
            assert inc.get("row_count") > 0, "E13: SQL answer must carry include rows"
            extras = invented_totals(
                values if isinstance(values, list) else [],
                env_rows if isinstance(env_rows, list) else [],
            )
            assert not extras, (
                f"E13: invented totals {extras} not in include rows "
                "(silent pad forbidden)"
            )

    # E8
    assert isinstance(as_of, str) and as_of.strip(), "E8: as_of required"
    try:
        # Accept ...Z ISO
        ts = as_of.replace("Z", "+00:00")
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        assert dt <= datetime.now(UTC).replace(microsecond=0) + __import__("datetime").timedelta(
            minutes=5
        ), "E8: as_of must not be in the future"
    except ValueError as exc:
        raise AssertionError(f"E8: as_of not parseable: {as_of!r}") from exc


def attach_clarify_block(
    env: dict[str, Any],
    *,
    question: str,
    readings: list[dict[str, Any]],
    clarify_id: str,
) -> dict[str, Any]:
    """Attach the clarify block. Does not change badge, rows, values, or sql_used.

    ``route`` becomes ``needs_clarification``. Each reading is ``id``, ``text``,
    and ``sql_preview``, with ``reading_id`` and ``label`` naming the same two
    for the UI parser. A probed reading (ASKBACK-PICK-01) also carries
    ``row_count`` and up to 3 ``preview_rows``. ``blocks`` is true: the
    answer has not run.
    """
    shown: list[dict[str, Any]] = []
    for item in readings[:4]:
        if not isinstance(item, dict):
            continue
        reading: dict[str, Any] = {
            "id": str(item.get("id") or ""),
            "text": str(item.get("text") or ""),
            "sql_preview": str(item.get("sql_preview") or ""),
            "reading_id": str(item.get("id") or ""),
            "label": str(item.get("text") or ""),
        }
        if isinstance(item.get("kind"), str) and item["kind"]:
            # ASKBACK-CARDS-01: an action card says what a pick does.
            reading["kind"] = item["kind"]
        uses = item.get("uses")
        if isinstance(uses, str) and uses.strip():
            reading["uses"] = uses.strip()
        if isinstance(item.get("row_count"), int):
            reading["row_count"] = item["row_count"]
            rows = item.get("preview_rows")
            reading["preview_rows"] = list(rows[:3]) if isinstance(rows, list) else []
        shown.append(reading)
    env["clarify"] = {
        "question": question,
        "readings": shown,
        "blocks": True,
        "clarify_id": clarify_id,
    }
    env["route"] = "needs_clarification"
    return env


__all__ = [
    "ALLOWED_BADGES",
    "DOCUMENT_ROUTE",
    "asked_calendar_years",
    "assert_envelope_valid",
    "attach_clarify_block",
    "build_answer_envelope",
    "build_audit_receipt",
    "chart_from_rows",
    "competing_category_scopes",
    "figure_fidelity_violations",
    "invented_totals",
    "normalize_badge",
    "normalize_contributing_sources",
    "orphan_money_figures",
    "unbacked_numbers",
]

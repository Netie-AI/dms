"""DMS_SCHEMA_LINK. Default off. The word ``hybrid`` only.

Off, the plain path sends the whole granted schema, as before, byte for byte.

On (``hybrid``), the plain path sends a per-question selection of that schema,
rendered as a compact M-Schema block (XiYan-SQL style: table, column, type,
primary key, foreign key, example values). Selection is a schema linker, not
an intent rule. It scores, ranks and cuts. It never writes SQL or an answer:

- BM25 over column names, table names, ontology descriptions and synonyms,
  and the sample values the prompt already shows (Okapi BM25 from
  ``verified_queries``, the same ranker the verified examples use).
- An optional embedding score, only when the caller passes an embedder.
  The repo ships no local embedding model and this module calls no network.
- Value hits: columns whose cleared distinct values match a span of the
  question (the ``value_link`` profile and the ``value_match`` n-gram index).
  The plain path passes them only when ``DMS_VALUE_LINK=1`` already builds
  that profile; its first build reads every cleared column.
- A foreign-key and join-graph walk. Every picked table is joined to the
  picked set by its shortest path (at most ``PATH_HOPS`` hops), so a picked
  column brings the join path to its table. Primary keys and the join keys on
  the kept edges are always kept.

Top tables and their columns are kept within a column budget. A schema that
already fits the budget is sent whole.

SILENT-CAPS: a cut schema names what it never sent. Every table left out is
named, and every column left out of a sent table is named, in a
``<schema_left_out>`` block. ``describe_table`` still shows any granted table.

ponytail: column count is the budget, not tokens. Ceiling: very long sample
values. Upgrade: count with the model tokenizer.
ponytail: BM25 over identifier pieces with a trailing-s fold. Ceiling: a
synonym the ontology does not hold. Upgrade: pass an OpenVault embedder.
"""

from __future__ import annotations

import math
import os
import re
from collections import deque
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from dms_executor.verified_queries import _as_vectors, _bm25_scores, _cosine

ENV = "DMS_SCHEMA_LINK"
MODE = "hybrid"
#: Tables ranked into the selection before the join walk adds bridges.
TABLE_K = 6
#: The best columns anywhere: each brings its table into the selection.
COLUMN_PULL = 8
#: Columns sent in total. Keys and join keys are kept even past it.
COLUMN_BUDGET = 40
#: Ranked non-key columns every picked table keeps, budget permitting.
PER_TABLE_MIN = 3
#: A table this narrow is sent whole once it is picked.
SMALL_TABLE = 6
#: Longest join path walked between two picked tables.
PATH_HOPS = 3
DESC_CHARS = 80

# Signal weights. Each signal is scaled to 0..1 by its own maximum first.
W_NAME = 1.0
W_PREFIX = 0.5
W_TABLE = 0.35
W_VALUE = 0.5
W_HIT = 1.0
W_EMBED = 0.7

_CAMEL = re.compile(
    r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[A-Za-z])(?=[0-9])"
)
_PIECE = re.compile(r"[a-z0-9]+")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_SCHEMA_LINK`` is ``hybrid`` (any case, trimmed)."""
    source = os.environ if env is None else env
    return str(source.get(ENV) or "").strip().casefold() == MODE


def norm_text(text: str) -> str:
    """Identifier pieces, lower case, with a trailing-s fold. Not a word list."""
    spaced = _CAMEL.sub(" ", str(text or "")).replace("_", " ").casefold()
    out: list[str] = []
    for piece in _PIECE.findall(spaced):
        out.append(piece)
        if len(piece) > 3 and piece.endswith("s") and not piece.endswith("ss"):
            out.append(piece[:-1])
    return " ".join(out)


def prefix_text(text: str, *, query: bool) -> str:
    """Prefix tokens for abbreviated identifiers. Not a word list.

    An identifier piece of three letters is an abbreviation (``adm``,
    ``scr``); a longer piece is folded to its first four letters (``write``
    and ``writing`` share ``writ``). The question side emits both prefixes of
    every word, so either form can meet it.
    """
    out: list[str] = []
    spaced = _CAMEL.sub(" ", str(text or "")).replace("_", " ").casefold()
    for piece in _PIECE.findall(spaced):
        if not piece.isalpha() or len(piece) < 3:
            continue
        if query:
            out.append("p3" + piece[:3])
            if len(piece) >= 4:
                out.append("p4" + piece[:4])
        elif len(piece) == 3:
            out.append("p3" + piece)
        else:
            out.append("p4" + piece[:4])
    return " ".join(out)


@dataclass(frozen=True)
class Column:
    name: str
    type_name: str
    pk: bool
    samples: tuple[str, ...] = ()


@dataclass(frozen=True)
class Table:
    key: str
    name: str
    columns: tuple[Column, ...]
    note: str = ""


@dataclass(frozen=True)
class Edge:
    left: str
    left_col: str
    right: str
    right_col: str
    shown: bool = True


@dataclass
class Selection:
    """What is sent and what is left out. Keys are lower-case table keys."""

    tables: list[str]
    columns: dict[str, list[str]]
    left_tables: list[str]
    left_columns: dict[str, list[str]]
    bridges: list[str] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    whole: bool = False
    column_scores: dict[tuple[str, str], float] = field(default_factory=dict)

    def kept(self) -> set[tuple[str, str]]:
        return {(t, c.casefold()) for t, cols in self.columns.items() for c in cols}

    def meta(self, tables: Mapping[str, Table]) -> dict[str, Any]:
        """Names and counts for logs and the result. No values."""
        return {
            "mode": MODE,
            "whole": self.whole,
            "tables": [tables[t].name for t in self.tables],
            "bridges": [tables[t].name for t in self.bridges],
            "columns_sent": sum(len(v) for v in self.columns.values()),
            "columns_total": sum(len(t.columns) for t in tables.values()),
            "left_tables": [tables[t].name for t in self.left_tables],
            "left_columns": {
                tables[t].name: list(cols) for t, cols in self.left_columns.items() if cols
            },
        }


# ---------------------------------------------------------------- inputs
def ontology_text_by_target(
    items: Sequence[Mapping[str, Any]] | None,
    tables: Mapping[str, Table],
) -> tuple[dict[str, list[str]], dict[tuple[str, str], list[str]]]:
    """Ontology names, descriptions and synonyms, tied to the tables and columns they name.

    Structure only: a payload names its table (``table``, ``tables``,
    ``grain``, ``object``, ``from_object``, ``to_object``) and its columns
    (``column``, ``columns``, identifiers in ``expression``).
    """
    by_table: dict[str, list[str]] = {}
    by_col: dict[tuple[str, str], list[str]] = {}
    if not items:
        return by_table, by_col
    bare = {key.split(".")[-1]: key for key in tables}
    cols_of = {key: {c.name.casefold(): c.name for c in t.columns} for key, t in tables.items()}
    for item in items:
        if not isinstance(item, Mapping):
            continue
        payload = item.get("payload")
        if not isinstance(payload, Mapping):
            payload = item
        words: list[str] = []
        for key in ("name", "description", "definition", "label"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                words.append(value.strip())
        syn = payload.get("synonyms")
        if isinstance(syn, (list, tuple)):
            words.extend(str(s) for s in syn if str(s).strip())
        if not words:
            continue
        text = " ".join(words)
        named: list[str] = []
        for key in ("table", "grain", "object", "from_object", "to_object"):
            value = payload.get(key)
            if isinstance(value, str):
                named.append(value)
        raw_tables = payload.get("tables")
        if isinstance(raw_tables, (list, tuple)):
            named.extend(str(t) for t in raw_tables)
        elif isinstance(raw_tables, str):
            named.extend(part.strip() for part in raw_tables.split(","))
        hit_tables: list[str] = []
        for raw in named:
            low = str(raw).strip().casefold()
            tkey = low if low in tables else bare.get(low.split(".")[-1])
            if tkey and tkey not in hit_tables:
                hit_tables.append(tkey)
        col_names: list[str] = []
        for key in ("column", "columns", "expression", "from_columns", "to_columns"):
            value = payload.get(key)
            if isinstance(value, str):
                col_names.extend(_IDENT_RE.findall(value))
            elif isinstance(value, (list, tuple)):
                for part in value:
                    col_names.extend(_IDENT_RE.findall(str(part)))
        scope = hit_tables or list(tables)
        for tkey in scope:
            for raw in col_names:
                real = cols_of[tkey].get(raw.casefold())
                if real:
                    by_col.setdefault((tkey, real), []).append(text)
        for tkey in hit_tables:
            by_table.setdefault(tkey, []).append(text)
    return by_table, by_col


def edges_from(
    tables: Mapping[str, Table],
    fks: Mapping[str, Sequence[Mapping[str, Any]]],
    links: Iterable[Mapping[str, Any]] = (),
) -> list[Edge]:
    """Declared and inferred FKs (shown in the old schema), then draft links (walk only)."""
    bare = {key.split(".")[-1]: key for key in tables}

    def _resolve(name: str) -> str | None:
        low = str(name or "").strip().casefold()
        if low in tables:
            return low
        return bare.get(low.split(".")[-1])

    out: list[Edge] = []
    seen: set[tuple[str, str, str, str]] = set()

    def _add(left: str, lcol: str, right_raw: str, rcol: str, shown: bool) -> None:
        right = _resolve(right_raw)
        if right is None or left not in tables or right == left or not lcol or not rcol:
            return
        sig = (left, lcol.casefold(), right, rcol.casefold())
        if sig in seen:
            return
        seen.add(sig)
        out.append(Edge(left, lcol, right, rcol, shown))

    for tkey, items in fks.items():
        for fk in items or ():
            if isinstance(fk, Mapping):
                _add(
                    tkey,
                    str(fk.get("column") or ""),
                    str(fk.get("ref") or ""),
                    str(fk.get("ref_column") or ""),
                    True,
                )
    for link in links:
        if not isinstance(link, Mapping):
            continue
        child = _resolve(str(link.get("child") or ""))
        if child is None:
            continue
        _add(
            child,
            str(link.get("column") or ""),
            str(link.get("parent") or ""),
            str(link.get("ref_column") or ""),
            False,
        )
    return out


# ---------------------------------------------------------------- scoring
def _scaled(scores: Sequence[float]) -> list[float]:
    top = max(scores, default=0.0)
    if top <= 0:
        return [0.0] * len(scores)
    return [max(0.0, s) / top for s in scores]


def _embed_scores(
    question: str, docs: list[str], embedder: Callable[[list[str]], Any] | None
) -> list[float] | None:
    if embedder is None or not docs:
        return None
    try:
        vectors = _as_vectors(embedder([question, *docs]), len(docs) + 1)
    except Exception:
        return None
    if vectors is None:
        return None
    return [_cosine(vectors[0], vectors[i + 1]) for i in range(len(docs))]


def score_columns(
    question: str,
    tables: Mapping[str, Table],
    *,
    onto_tables: Mapping[str, list[str]] | None = None,
    onto_cols: Mapping[tuple[str, str], list[str]] | None = None,
    value_hits: Collection[tuple[str, str]] = (),
    embedder: Callable[[list[str]], Any] | None = None,
) -> tuple[dict[tuple[str, str], float], dict[str, float]]:
    """Column and table scores. Column keys are ``(table_key, column_name)``."""
    onto_tables = onto_tables or {}
    onto_cols = onto_cols or {}
    # Each question word counts once: "name" three times is not three times the evidence.
    query = " ".join(dict.fromkeys(norm_text(question).split()))
    keys: list[tuple[str, str]] = []
    name_docs: list[str] = []
    prefix_docs: list[str] = []
    value_docs: list[str] = []
    for tkey, table in tables.items():
        for col in table.columns:
            keys.append((tkey, col.name))
            extra = " ".join(onto_cols.get((tkey, col.name), ()))
            name_docs.append(norm_text(f"{col.name} {col.name} {extra}"))
            prefix_docs.append(prefix_text(col.name, query=False))
            shown = [s for s in col.samples if not s.startswith("DMSMASK_")]
            value_docs.append(norm_text(" ".join(shown)))
    table_keys = list(tables)
    table_docs = [
        norm_text(
            " ".join(
                [tables[t].name.split(".")[-1]] * 2
                + list(onto_tables.get(t, ()))
                + [tables[t].note]
            )
        )
        for t in table_keys
    ]
    s_name = _scaled(_bm25_scores(query, name_docs)) if keys else []
    s_value = _scaled(_bm25_scores(query, value_docs)) if keys else []
    prefix_query = " ".join(dict.fromkeys(prefix_text(question, query=True).split()))
    s_prefix_q = _scaled(_bm25_scores(prefix_query, prefix_docs)) if keys else []
    s_table_raw = _scaled(_bm25_scores(query, table_docs)) if table_keys else []
    s_table = dict(zip(table_keys, s_table_raw))
    s_embed = _embed_scores(question, name_docs, embedder)
    hits = {(t.casefold(), c.casefold()) for t, c in value_hits}
    col_scores: dict[tuple[str, str], float] = {}
    for i, key in enumerate(keys):
        tkey, cname = key
        score = (
            W_NAME * s_name[i]
            + W_PREFIX * s_prefix_q[i]
            + W_VALUE * s_value[i]
            + W_TABLE * s_table[tkey]
        )
        bare = tkey.split(".")[-1]
        if (tkey, cname.casefold()) in hits or (bare, cname.casefold()) in hits:
            score += W_HIT
        if s_embed is not None:
            score += W_EMBED * max(0.0, s_embed[i])
        col_scores[key] = score
    table_scores: dict[str, float] = {}
    for tkey in table_keys:
        best = max(
            (col_scores[(tkey, c.name)] for c in tables[tkey].columns), default=0.0
        )
        table_scores[tkey] = best + s_table[tkey]
    return col_scores, table_scores


# ---------------------------------------------------------------- graph
def _adjacency(edges: Sequence[Edge]) -> dict[str, list[tuple[str, Edge]]]:
    adj: dict[str, list[tuple[str, Edge]]] = {}
    for edge in edges:
        adj.setdefault(edge.left, []).append((edge.right, edge))
        adj.setdefault(edge.right, []).append((edge.left, edge))
    return adj


def _path(
    start: str,
    goal: set[str],
    adj: Mapping[str, list[tuple[str, Edge]]],
    hops: int,
) -> list[tuple[str, Edge]] | None:
    """Shortest path from ``start`` into ``goal``. Ties break on table key order."""
    if start in goal:
        return []
    prev: dict[str, tuple[str, Edge] | None] = {start: None}
    queue: deque[tuple[str, int]] = deque([(start, 0)])
    while queue:
        node, depth = queue.popleft()
        if depth >= hops:
            continue
        for nxt, edge in sorted(adj.get(node, ()), key=lambda item: item[0]):
            if nxt in prev:
                continue
            prev[nxt] = (node, edge)
            if nxt in goal:
                steps: list[tuple[str, Edge]] = []
                cur = nxt
                while prev[cur] is not None:
                    back, used = prev[cur]  # type: ignore[misc]
                    steps.append((cur, used))
                    cur = back
                return list(reversed(steps))
            queue.append((nxt, depth + 1))
    return None


# ---------------------------------------------------------------- select
def select(
    question: str,
    tables: Mapping[str, Table],
    edges: Sequence[Edge] = (),
    *,
    onto_tables: Mapping[str, list[str]] | None = None,
    onto_cols: Mapping[tuple[str, str], list[str]] | None = None,
    value_hits: Collection[tuple[str, str]] = (),
    embedder: Callable[[list[str]], Any] | None = None,
    table_k: int | None = None,
    column_budget: int | None = None,
) -> Selection:
    """Rank, walk the join graph, cut to the budget, and name the rest."""
    table_k = TABLE_K if table_k is None else table_k
    column_budget = COLUMN_BUDGET if column_budget is None else column_budget
    col_scores, table_scores = score_columns(
        question,
        tables,
        onto_tables=onto_tables,
        onto_cols=onto_cols,
        value_hits=value_hits,
        embedder=embedder,
    )
    order = list(tables)
    total = sum(len(t.columns) for t in tables.values())
    if total <= column_budget:
        return Selection(
            tables=order,
            columns={t: [c.name for c in tables[t].columns] for t in order},
            left_tables=[],
            left_columns={},
            edges=[e for e in edges if e.shown],
            whole=True,
            column_scores=col_scores,
        )
    ranked = sorted(order, key=lambda t: (-table_scores[t], order.index(t)))
    primary = [t for t in ranked if table_scores[t] > 0][: max(1, table_k)]
    if not primary:
        # Nothing scored. Send the first tables in catalog order and name the rest.
        primary = order[: max(1, table_k)]
    # A top-scoring column brings its table, even past the table rank.
    best_cols = sorted(
        (item for item in col_scores.items() if item[1] > 0),
        key=lambda item: (-item[1], order.index(item[0][0]), _pos(tables[item[0][0]], item[0][1])),
    )[:COLUMN_PULL]
    for (tkey, _name), _score in best_cols:
        if tkey not in primary:
            primary.append(tkey)
    adj = _adjacency(edges)
    chosen: list[str] = [primary[0]]
    bridges: list[str] = []
    used: list[Edge] = []
    for tkey in primary[1:]:
        if tkey in chosen:
            continue
        steps = _path(tkey, set(chosen), adj, PATH_HOPS)
        chosen.append(tkey)
        if not steps:
            continue
        for node, edge in steps:
            if edge not in used:
                used.append(edge)
            if node not in chosen:
                chosen.append(node)
                bridges.append(node)
    chosen_set = set(chosen)
    # Every edge between two chosen tables is a join the model may need.
    for edge in edges:
        if edge.left in chosen_set and edge.right in chosen_set and edge not in used:
            used.append(edge)
    required: dict[str, list[str]] = {t: [] for t in chosen}

    def _need(tkey: str, cname: str) -> None:
        real = next(
            (c.name for c in tables[tkey].columns if c.name.casefold() == cname.casefold()),
            None,
        )
        if real and real not in required[tkey]:
            required[tkey].append(real)

    for tkey in chosen:
        for col in tables[tkey].columns:
            if col.pk:
                _need(tkey, col.name)
        if len(tables[tkey].columns) <= SMALL_TABLE:
            for col in tables[tkey].columns:
                _need(tkey, col.name)
    for edge in used:
        _need(edge.left, edge.left_col)
        _need(edge.right, edge.right_col)
    kept: dict[str, list[str]] = {t: list(required[t]) for t in chosen}
    count = sum(len(v) for v in kept.values())
    bridge_set = set(bridges)

    def _ranked_rest(tkey: str) -> list[str]:
        rest = [c.name for c in tables[tkey].columns if c.name not in kept[tkey]]
        rest.sort(key=lambda name: (-col_scores[(tkey, name)], _pos(tables[tkey], name)))
        return rest

    # Each picked table keeps its best few columns first, so no table is keys only.
    for tkey in chosen:
        if tkey in bridge_set:
            continue
        floor = PER_TABLE_MIN
        for name in _ranked_rest(tkey):
            if floor <= 0 or count >= column_budget:
                break
            kept[tkey].append(name)
            count += 1
            floor -= 1
    # Then the best scoring columns anywhere in the chosen tables fill the budget.
    pool = [
        (col_scores[(t, name)], chosen.index(t), _pos(tables[t], name), t, name)
        for t in chosen
        for name in _ranked_rest(t)
        if col_scores[(t, name)] > 0
    ]
    pool.sort(key=lambda item: (-item[0], item[1], item[2]))
    for _score, _ti, _pi, tkey, name in pool:
        if count >= column_budget:
            break
        kept[tkey].append(name)
        count += 1
    columns = {
        t: [c.name for c in tables[t].columns if c.name in kept[t]] for t in chosen
    }
    left_columns = {
        t: [c.name for c in tables[t].columns if c.name not in kept[t]] for t in chosen
    }
    left_tables = [t for t in order if t not in chosen_set]
    shown = [e for e in used if e.shown]
    return Selection(
        tables=chosen,
        columns=columns,
        left_tables=left_tables,
        left_columns={t: v for t, v in left_columns.items() if v},
        bridges=bridges,
        edges=shown,
        whole=not left_tables and not any(left_columns.values()),
        column_scores=col_scores,
    )


def _pos(table: Table, name: str) -> int:
    for index, col in enumerate(table.columns):
        if col.name == name:
            return index
    return len(table.columns)


# ---------------------------------------------------------------- render
def render_mschema(
    selection: Selection,
    tables: Mapping[str, Table],
    *,
    onto_cols: Mapping[tuple[str, str], list[str]] | None = None,
) -> str:
    """M-Schema style block: one bracketed list per table, then the foreign keys."""
    onto_cols = onto_cols or {}
    fk_of: dict[tuple[str, str], str] = {}
    for edge in selection.edges:
        right = tables[edge.right].name
        fk_of.setdefault((edge.left, edge.left_col.casefold()), f"{right}.{edge.right_col}")
    blocks: list[str] = []
    for tkey in selection.tables:
        table = tables[tkey]
        keep = set(selection.columns.get(tkey, ()))
        lines = [f"# Table: {table.name}"]
        if table.note:
            lines.append(f"# {table.note}")
        lines.append("[")
        rows: list[str] = []
        for col in table.columns:
            if col.name not in keep:
                continue
            bits = [f"{col.name}:{col.type_name}"]
            if col.pk:
                bits.append("Primary Key")
            target = fk_of.get((tkey, col.name.casefold()))
            if target:
                bits.append(f"Maps to {target}")
            desc = " ".join(onto_cols.get((tkey, col.name), ()))
            if desc:
                bits.append(" ".join(desc.split())[:DESC_CHARS])
            if col.samples:
                bits.append("Examples: [" + ", ".join(col.samples) + "]")
            rows.append("(" + ", ".join(bits) + ")")
        lines.append(",\n".join(rows))
        lines.append("]")
        blocks.append("\n".join(lines))
    fk_lines = [
        f"{tables[e.left].name}.{e.left_col}={tables[e.right].name}.{e.right_col}"
        for e in selection.edges
    ]
    if fk_lines:
        blocks.append("# Foreign keys\n" + "\n".join(fk_lines))
    return "\n\n".join(blocks)


def render_left_out(selection: Selection, tables: Mapping[str, Table]) -> str:
    """Names every table and column the selection did not send. Empty when nothing was cut."""
    if not selection.left_tables and not selection.left_columns:
        return ""
    lines = [
        "The schema block is a selection for this question. These granted tables "
        "and columns were left out of it. Call describe_table to see one before "
        "you use it."
    ]
    if selection.left_tables:
        lines.append("tables: " + ", ".join(tables[t].name for t in selection.left_tables))
    for tkey, cols in selection.left_columns.items():
        if cols:
            lines.append(f"columns of {tables[tkey].name}: " + ", ".join(cols))
    return "\n".join(lines)


def estimate_tokens(text: str) -> int:
    """Four characters per token, rounded up (same bound as ``big_schema``)."""
    return math.ceil(len(text or "") / 4)


__all__ = [
    "COLUMN_BUDGET",
    "ENV",
    "MODE",
    "TABLE_K",
    "Column",
    "Edge",
    "Selection",
    "Table",
    "edges_from",
    "enabled",
    "estimate_tokens",
    "norm_text",
    "ontology_text_by_target",
    "render_left_out",
    "render_mschema",
    "score_columns",
    "select",
]

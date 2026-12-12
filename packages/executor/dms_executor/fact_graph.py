"""DMS-GRAPH-01: verified answers as reusable fact nodes.

``DMS_FACT_GRAPH`` is off unless it is the digit 1. Off, this module does not
read or write the warehouse. ``DMS_EVAL_MODE=1`` (DMS-CALIB-01) also skips
every read and write, even when the graph flag is on.

Each verified query can become a node: metric, grain, filters, time scope,
SQL, provenance (``learned_yes`` or ``reconciled``), and grant scope. Nodes
live on the Space DuckDB file next to ``_verified_queries``, indexed by
metric and dimensions and by an embedding bucket.

A planner decomposes a new question into stored nodes plus one deterministic
op (sum, difference, ratio/share, growth %, average, slice re-bind). Each
node's SQL is re-run live. Arithmetic is Python, never the model. A miss
falls through to the normal AI path. Grant scopes the asker does not hold
are never composed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from dms_executor.demo_warehouse import SERVING_DIALECT, warehouse_path
from dms_executor.envelope import assert_envelope_valid, build_answer_envelope
from dms_executor.row_listing import found_rows_text

FLAG = "DMS_FACT_GRAPH"
EVAL_FLAG = "DMS_EVAL_MODE"
PROVENANCE_LEARNED = "learned_yes"
PROVENANCE_RECONCILED = "reconciled"
LABEL = "verified-composed"
_TABLE = "main._fact_nodes"
_DIMS = "main._fact_node_dims"
_LOCK = threading.Lock()
_EMBED_WIDTH = 32
_BUCKETS = 1024
_TIME_COLS = frozenset(
    {
        "year",
        "yr",
        "month",
        "quarter",
        "qtr",
        "week",
        "day",
        "date",
        "dt",
        "ts",
        "timestamp",
        "period",
        "ordered_at",
        "created_at",
        "updated_at",
    }
)
Op = Literal[
    "sum",
    "difference",
    "ratio",
    "share",
    "growth_pct",
    "average",
    "slice",
]
OPS: frozenset[str] = frozenset(
    {"sum", "difference", "ratio", "share", "growth_pct", "average", "slice"}
)
logger = logging.getLogger(__name__)
_TOKEN = re.compile(r"[A-Za-z0-9_]+")


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_FACT_GRAPH`` is the digit 1."""
    source = os.environ if env is None else env
    return str(source.get(FLAG) or "").strip() == "1"


def eval_isolated(env: Mapping[str, str] | None = None) -> bool:
    """True when ``DMS_EVAL_MODE`` is the digit 1. The graph is then unused."""
    source = os.environ if env is None else env
    return str(source.get(EVAL_FLAG) or "").strip() == "1"


def usable(env: Mapping[str, str] | None = None) -> bool:
    """Flag on and not in eval isolation."""
    return enabled(env) and not eval_isolated(env)


@dataclass(frozen=True)
class ComposePlan:
    """Deterministic composition. The model does not fill this in."""

    op: str
    node_ids: tuple[str, ...]
    slice_filters: tuple[tuple[str, str], ...] = ()


def _sid(space_id: str | None) -> str:
    from dms_executor.verified_queries import scope_key

    return scope_key(space_id)


def _path(warehouse: Path | None) -> Path:
    return Path(warehouse) if warehouse is not None else warehouse_path()


def _connect(path: Path, *, write: bool = False) -> Any:
    from dms_executor.demo_warehouse import connect_file, connect_serving

    if write:
        return connect_file(path, write=True)
    return connect_serving(path)


def _as_of() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _canon_json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _signature(
    metric: str,
    grain: Sequence[str],
    filters: Mapping[str, str],
    time_scope: str,
) -> str:
    blob = "|".join(
        [
            (metric or "").casefold(),
            _canon_json([str(g) for g in grain]),
            _canon_json({str(k): str(v) for k, v in filters.items()}),
            (time_scope or "").casefold(),
        ]
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _embed_from_text(text: str) -> list[float]:
    """Deterministic unit vector. No provider call."""
    digest = hashlib.sha256((text or "").encode("utf-8")).digest()
    while len(digest) < _EMBED_WIDTH * 2:
        digest += hashlib.sha256(digest).digest()
    raw = [
        (int.from_bytes(digest[i : i + 2], "little") / 32767.5) - 1.0
        for i in range(0, _EMBED_WIDTH * 2, 2)
    ]
    norm = math.sqrt(sum(x * x for x in raw)) or 1.0
    return [x / norm for x in raw]


def _bucket(vec: Sequence[float]) -> int:
    if not vec:
        return 0
    first = vec[0]
    if not math.isfinite(first):
        return 0
    # ponytail: first coordinate to a fixed bin. Upgrade: LSH of the full vector.
    scaled = int((first + 1.0) * (_BUCKETS / 2.0))
    return max(0, min(_BUCKETS - 1, scaled))


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for a, b in zip(left, right, strict=True):
        dot += a * b
        na += a * a
        nb += b * b
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / math.sqrt(na * nb)


def ensure_store(warehouse: Path | None) -> Path:
    """Create fact-node tables and indexes on this warehouse. No-op in eval mode."""
    db = _path(warehouse)
    if eval_isolated():
        return db
    from dms_executor.lake_schema import catalog_lock

    with catalog_lock:
        con = _connect(db, write=True)
        try:
            con.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {_TABLE} (
                  node_id VARCHAR PRIMARY KEY,
                  space_id VARCHAR NOT NULL,
                  asset_id VARCHAR,
                  metric VARCHAR NOT NULL,
                  grain VARCHAR NOT NULL,
                  filters_json VARCHAR NOT NULL,
                  time_scope VARCHAR NOT NULL,
                  sql_text VARCHAR NOT NULL,
                  provenance VARCHAR NOT NULL,
                  grant_scope VARCHAR NOT NULL,
                  embedding VARCHAR,
                  embed_bucket INTEGER,
                  signature VARCHAR NOT NULL,
                  created_at TIMESTAMPTZ
                )
                """
            )
            con.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {_DIMS} (
                  node_id VARCHAR NOT NULL,
                  dim VARCHAR NOT NULL,
                  value VARCHAR NOT NULL,
                  PRIMARY KEY (node_id, dim)
                )
                """
            )
            con.execute(
                f"CREATE INDEX IF NOT EXISTS _fact_nodes_metric_idx "
                f"ON {_TABLE} (space_id, metric, grain, time_scope)"
            )
            con.execute(
                f"CREATE INDEX IF NOT EXISTS _fact_nodes_sig_idx ON {_TABLE} (space_id, signature)"
            )
            con.execute(
                f"CREATE INDEX IF NOT EXISTS _fact_nodes_bucket_idx "
                f"ON {_TABLE} (space_id, embed_bucket)"
            )
            con.execute(
                f"CREATE INDEX IF NOT EXISTS _fact_nodes_metric_only_idx "
                f"ON {_TABLE} (space_id, metric)"
            )
            con.execute(
                f"CREATE INDEX IF NOT EXISTS _fact_node_dims_lookup ON {_DIMS} (dim, value)"
            )
        finally:
            con.close()
    return db


def fingerprint_sql(sql: str, *, dialect: str | None = None) -> dict[str, Any] | None:
    """Metric, grain, filters, time scope, and tables from one SELECT."""
    from sqlglot import exp

    from dms_executor.sql_currency import tables_read
    from dms_executor.sql_parse import parse_one_cached

    text = (sql or "").strip()
    if not text:
        return None
    spoken = dialect if dialect is not None else SERVING_DIALECT
    try:
        tree = parse_one_cached(text, spoken)
    except Exception:
        return None
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if select is None:
        return None
    metric = ""
    for proj in select.expressions or []:
        alias = proj.alias_or_name
        if alias:
            metric = str(alias)
            break
        if isinstance(proj, exp.Column) and proj.name:
            metric = str(proj.name)
            break
    if not metric:
        return None
    grain: list[str] = []
    group = select.args.get("group")
    if group is not None:
        for expr in group.expressions or []:
            name = expr.name if isinstance(expr, exp.Column) else expr.alias_or_name
            if name:
                grain.append(str(name))
    grain = sorted(dict.fromkeys(grain))
    filters: dict[str, str] = {}
    time_scope = ""
    for eq in select.find_all(exp.EQ):
        col, lit = _eq_pair(eq)
        if col is None or lit is None:
            continue
        key = col.casefold()
        if key in _TIME_COLS or key.endswith("_year") or key.endswith("_date"):
            if not time_scope:
                time_scope = lit
            continue
        filters.setdefault(col, lit)
    tables = [str(t) for t in tables_read(text)]
    return {
        "metric": metric,
        "grain": grain,
        "filters": filters,
        "time_scope": time_scope,
        "tables": tables,
    }


def _eq_pair(eq: Any) -> tuple[str | None, str | None]:
    from sqlglot import exp

    left, right = eq.left, eq.right
    col = None
    lit = None
    if isinstance(left, exp.Column):
        col = left.name
        lit = _literal(right)
    elif isinstance(right, exp.Column):
        col = right.name
        lit = _literal(left)
    if not col or lit is None:
        return None, None
    return str(col), str(lit)


def _literal(node: Any) -> str | None:
    from sqlglot import exp

    if isinstance(node, exp.Literal):
        return str(node.this)
    return None


def _row_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    created = row[13]
    created_s = created.isoformat() if hasattr(created, "isoformat") else str(created)
    grain = json.loads(row[4] or "[]")
    filters = json.loads(row[5] or "{}")
    grant = json.loads(row[9] or "[]")
    embedding = json.loads(row[10] or "[]") if row[10] else []
    return {
        "node_id": row[0],
        "space_id": row[1],
        "asset_id": row[2],
        "metric": row[3],
        "grain": grain if isinstance(grain, list) else [],
        "filters": filters if isinstance(filters, dict) else {},
        "time_scope": row[6] or "",
        "sql": row[7],
        "provenance": row[8],
        "grant_scope": grant if isinstance(grant, list) else [],
        "embedding": embedding if isinstance(embedding, list) else [],
        "embed_bucket": row[11],
        "signature": row[12],
        "created_at": created_s,
    }


def _granted(node: Mapping[str, Any], grantable: set[str] | None) -> bool:
    if grantable is None:
        return True
    scope = {str(t) for t in (node.get("grant_scope") or [])}
    return bool(scope) and scope <= grantable


def remember_verified(
    *,
    space_id: str | None,
    sql: str,
    provenance: str,
    warehouse: Path | None,
    asset_id: str | None = None,
    question: str = "",
    dialect: str | None = None,
    embedder: Callable[[list[str]], Any] | None = None,
) -> dict[str, Any] | None:
    """Upsert a fact node from a verified SQL row. None when the graph is off."""
    if not usable():
        return None
    if provenance not in {PROVENANCE_LEARNED, PROVENANCE_RECONCILED}:
        return None
    fp = fingerprint_sql(sql, dialect=dialect)
    if fp is None:
        return None
    metric = str(fp["metric"])
    grain = [str(g) for g in fp["grain"]]
    filters = {str(k): str(v) for k, v in dict(fp["filters"]).items()}
    time_scope = str(fp["time_scope"] or "")
    tables = [str(t) for t in fp["tables"]]
    if not tables:
        return None
    text = " ".join([metric, " ".join(grain), " ".join(filters.values()), time_scope, question])
    vec = _embed_text(text, embedder)
    return insert_node(
        space_id=space_id,
        metric=metric,
        grain=grain,
        filters=filters,
        time_scope=time_scope,
        sql=sql,
        provenance=provenance,
        grant_scope=tables,
        warehouse=warehouse,
        asset_id=asset_id,
        embedding=vec,
    )


def _embed_text(text: str, embedder: Callable[[list[str]], Any] | None) -> list[float]:
    if embedder is not None:
        try:
            raw = embedder([text])
            if isinstance(raw, list) and raw:
                item = raw[0]
                if isinstance(item, dict):
                    item = item.get("embedding") or item.get("vector")
                if isinstance(item, (list, tuple)) and item:
                    return [float(x) for x in item]
        except Exception:
            logger.warning("fact_graph_embed_unavailable")
    return _embed_from_text(text)


def insert_node(
    *,
    space_id: str | None,
    metric: str,
    grain: Sequence[str],
    filters: Mapping[str, str],
    time_scope: str,
    sql: str,
    provenance: str,
    grant_scope: Sequence[str],
    warehouse: Path | None,
    asset_id: str | None = None,
    embedding: Sequence[float] | None = None,
    node_id: str | None = None,
) -> dict[str, Any] | None:
    """Write one node. Eval mode and a missing flag store nothing."""
    if not usable():
        return None
    sid = _sid(space_id)
    sql_text = (sql or "").strip()
    metric_name = (metric or "").strip()
    if not sid or not sql_text or not metric_name:
        return None
    if provenance not in {PROVENANCE_LEARNED, PROVENANCE_RECONCILED}:
        return None
    grain_list = [str(g) for g in grain]
    filt = {str(k): str(v) for k, v in filters.items()}
    tables = sorted({str(t) for t in grant_scope if str(t)})
    if not tables:
        return None
    sig = _signature(metric_name, grain_list, filt, time_scope)
    vec = list(embedding) if embedding is not None else _embed_from_text(sig)
    token = (node_id or "").strip() or f"fn_{uuid.uuid4().hex[:16]}"
    created = datetime.now(UTC)
    db = ensure_store(warehouse)
    with _LOCK:
        con = _connect(db, write=True)
        try:
            con.execute(
                f"DELETE FROM {_DIMS} WHERE node_id IN "
                f"(SELECT node_id FROM {_TABLE} WHERE space_id = ? AND signature = ?)",
                [sid, sig],
            )
            con.execute(
                f"DELETE FROM {_TABLE} WHERE space_id = ? AND signature = ?",
                [sid, sig],
            )
            con.execute(
                f"""
                INSERT INTO {_TABLE}
                  (node_id, space_id, asset_id, metric, grain, filters_json,
                   time_scope, sql_text, provenance, grant_scope, embedding,
                   embed_bucket, signature, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    token,
                    sid,
                    asset_id,
                    metric_name,
                    _canon_json(grain_list),
                    _canon_json(filt),
                    time_scope or "",
                    sql_text,
                    provenance,
                    _canon_json(tables),
                    _canon_json(vec),
                    _bucket(vec),
                    sig,
                    created,
                ],
            )
            for dim, value in filt.items():
                con.execute(
                    f"INSERT INTO {_DIMS} (node_id, dim, value) VALUES (?, ?, ?)",
                    [token, dim, value],
                )
            for dim in grain_list:
                if dim not in filt:
                    con.execute(
                        f"INSERT INTO {_DIMS} (node_id, dim, value) VALUES (?, ?, ?)",
                        [token, dim, ""],
                    )
        finally:
            con.close()
    return {
        "node_id": token,
        "space_id": sid,
        "metric": metric_name,
        "grain": grain_list,
        "filters": filt,
        "time_scope": time_scope or "",
        "sql": sql_text,
        "provenance": provenance,
        "grant_scope": tables,
        "signature": sig,
        "embed_bucket": _bucket(vec),
    }


def lookup_by_metric(
    *,
    space_id: str | None,
    metric: str,
    warehouse: Path | None,
    grain: Sequence[str] | None = None,
    filters: Mapping[str, str] | None = None,
    time_scope: str | None = None,
    grantable: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Indexed metric (+ optional grain/filters/time) lookup. Empty in eval mode."""
    if not usable():
        return []
    sid = _sid(space_id)
    name = (metric or "").strip()
    if not sid or not name:
        return []
    db = _path(warehouse)
    clauses = ["space_id = ?", "metric = ?"]
    args: list[Any] = [sid, name]
    if grain is not None:
        clauses.append("grain = ?")
        args.append(_canon_json([str(g) for g in grain]))
    if filters is not None:
        clauses.append("filters_json = ?")
        args.append(_canon_json({str(k): str(v) for k, v in filters.items()}))
    if time_scope is not None:
        clauses.append("time_scope = ?")
        args.append(time_scope)
    sql = (
        f"SELECT node_id, space_id, asset_id, metric, grain, filters_json, "
        f"time_scope, sql_text, provenance, grant_scope, embedding, "
        f"embed_bucket, signature, created_at FROM {_TABLE} "
        f"WHERE {' AND '.join(clauses)}"
    )
    con = _connect(db)
    try:
        raw = con.execute(sql, args).fetchall()
    except Exception:
        return []
    finally:
        con.close()
    return [node for node in (_row_dict(row) for row in raw) if _granted(node, grantable)]


def lookup_by_embedding(
    *,
    space_id: str | None,
    text: str,
    warehouse: Path | None,
    grantable: set[str] | None = None,
    limit: int = 8,
    embedder: Callable[[list[str]], Any] | None = None,
) -> list[dict[str, Any]]:
    """Bucket index then cosine. Empty in eval mode."""
    if not usable():
        return []
    sid = _sid(space_id)
    if not sid or not (text or "").strip():
        return []
    vec = _embed_text(text, embedder)
    bucket = _bucket(vec)
    db = _path(warehouse)
    # Adjacent buckets so a boundary vector still hits.
    lo = max(0, bucket - 1)
    hi = min(_BUCKETS - 1, bucket + 1)
    con = _connect(db)
    try:
        raw = con.execute(
            f"""
            SELECT node_id, space_id, asset_id, metric, grain, filters_json,
                   time_scope, sql_text, provenance, grant_scope, embedding,
                   embed_bucket, signature, created_at
            FROM {_TABLE}
            WHERE space_id = ? AND embed_bucket BETWEEN ? AND ?
            """,
            [sid, lo, hi],
        ).fetchall()
    except Exception:
        return []
    finally:
        con.close()
    scored: list[tuple[float, dict[str, Any]]] = []
    for row in raw:
        node = _row_dict(row)
        if not _granted(node, grantable):
            continue
        stored = [float(x) for x in (node.get("embedding") or [])]
        scored.append((_cosine(vec, stored), node))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [node for _score, node in scored[:limit] if _score > 0]


def _load_nodes(
    *,
    space_id: str | None,
    warehouse: Path | None,
    grantable: set[str] | None,
    node_ids: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    if not usable():
        return []
    sid = _sid(space_id)
    db = _path(warehouse)
    con = _connect(db)
    try:
        if node_ids:
            marks = ",".join("?" for _ in node_ids)
            raw = con.execute(
                f"""
                SELECT node_id, space_id, asset_id, metric, grain, filters_json,
                       time_scope, sql_text, provenance, grant_scope, embedding,
                       embed_bucket, signature, created_at
                FROM {_TABLE}
                WHERE space_id = ? AND node_id IN ({marks})
                """,
                [sid, *node_ids],
            ).fetchall()
        else:
            raw = con.execute(
                f"""
                SELECT node_id, space_id, asset_id, metric, grain, filters_json,
                       time_scope, sql_text, provenance, grant_scope, embedding,
                       embed_bucket, signature, created_at
                FROM {_TABLE}
                WHERE space_id = ?
                """,
                [sid],
            ).fetchall()
    except Exception:
        return []
    finally:
        con.close()
    return [node for node in (_row_dict(row) for row in raw) if _granted(node, grantable)]


def _rebind_sql(sql: str, extra: Mapping[str, str], dialect: str) -> str | None:
    from sqlglot import exp
    from sqlglot.errors import SqlglotError

    from dms_executor.sql_parse import parse_one_cached

    try:
        tree = parse_one_cached(sql, dialect)
    except (SqlglotError, Exception):
        return None
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if select is None:
        return None
    wanted = {k.casefold(): (k, v) for k, v in extra.items()}
    for eq in list(select.find_all(exp.EQ)):
        col, _lit = _eq_pair(eq)
        if col and col.casefold() in wanted:
            _name, value = wanted.pop(col.casefold())
            eq.set("expression", _sql_literal(value))
    for _key, (name, value) in wanted.items():
        predicate = exp.EQ(this=exp.column(name), expression=_sql_literal(value))
        select = select.where(predicate, copy=False)
    return select.sql(dialect=dialect)


def _sql_literal(value: str) -> Any:
    from sqlglot import exp

    text = str(value)
    if re.fullmatch(r"-?\d+", text):
        return exp.Literal.number(text)
    return exp.Literal.string(text)


def _as_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _json_number(value: Decimal) -> int | float:
    """Exact int when integral. Else a float of the Decimal text, never rounded up."""
    normalized = value.normalize()
    if normalized == normalized.to_integral():
        return int(normalized)
    as_float = float(normalized)
    # Keep the Decimal's own digits; do not call round().
    if Decimal(str(as_float)) == normalized:
        return as_float
    return float(normalized)


def _scalar(rows: list[dict[str, Any]], metric: str) -> Decimal | None:
    if len(rows) != 1:
        return None
    row = rows[0]
    if metric in row:
        return _as_decimal(row[metric])
    nums = [
        _as_decimal(v) for k, v in row.items() if k != "_node_id" and _as_decimal(v) is not None
    ]
    if len(nums) == 1:
        return nums[0]
    return None


def _apply(op: str, values: list[Decimal]) -> Decimal | None:
    if op == "sum":
        if len(values) < 2:
            return None
        total = Decimal(0)
        for item in values:
            total += item
        return total
    if op == "difference":
        if len(values) != 2:
            return None
        return values[0] - values[1]
    if op in {"ratio", "share"}:
        if len(values) != 2 or values[1] == 0:
            return None
        return values[0] / values[1]
    if op == "growth_pct":
        if len(values) != 2 or values[1] == 0:
            return None
        return (values[0] - values[1]) / values[1] * Decimal(100)
    if op == "average":
        if not values:
            return None
        total = Decimal(0)
        for item in values:
            total += item
        return total / Decimal(len(values))
    return None


def _run_sql(
    sql: str,
    warehouse: Path,
    grantable: set[str],
    dialect: str,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    from dms_executor.generative_ask import validate_compiled_sql
    from dms_executor.sql_loop import run_readonly

    why = validate_compiled_sql(sql, grantable=grantable, warehouse=warehouse, dialect=dialect)
    if why:
        return None, why
    rows, err = run_readonly(sql, warehouse, grants=set(grantable))
    if err or rows is None:
        return None, err or "execute_failed"
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        cleaned: dict[str, Any] = {}
        for key, val in row.items():
            num = _as_decimal(val)
            cleaned[str(key)] = _json_number(num) if num is not None else val
        out.append(cleaned)
    return out, None


def compose(
    *,
    plan: ComposePlan,
    space_id: str | None,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None = None,
    question: str = "",
    session_id: str | None = None,
) -> dict[str, Any] | None:
    """Run node SQL live and arithmetically combine. None if any part is missing."""
    if not usable():
        return None
    if plan.op not in OPS:
        return None
    nodes = _load_nodes(
        space_id=space_id,
        warehouse=warehouse,
        grantable=grantable,
        node_ids=plan.node_ids,
    )
    by_id = {str(n["node_id"]): n for n in nodes}
    ordered: list[dict[str, Any]] = []
    for nid in plan.node_ids:
        node = by_id.get(str(nid))
        if node is None:
            return None
        ordered.append(node)
    if not ordered:
        return None
    spoken = dialect if dialect is not None else SERVING_DIALECT
    db = _path(warehouse)
    extras = {k: v for k, v in plan.slice_filters}
    operands: list[dict[str, Any]] = []
    live_sql: list[str] = []
    scalars: list[Decimal] = []
    for node in ordered:
        sql_text = str(node["sql"])
        if plan.op == "slice":
            if not extras:
                return None
            rebound = _rebind_sql(sql_text, extras, spoken)
            if not rebound:
                return None
            sql_text = rebound
        rows, err = _run_sql(sql_text, db, set(grantable), spoken)
        if err or rows is None:
            return None
        live_sql.append(sql_text)
        operands.append(
            {
                "node_id": node["node_id"],
                "metric": node["metric"],
                "grain": node["grain"],
                "filters": node["filters"],
                "time_scope": node["time_scope"],
                "sql": sql_text,
                "provenance": node["provenance"],
                "grant_scope": node["grant_scope"],
                "rows": rows,
            }
        )
        if plan.op != "slice":
            got = _scalar(rows, str(node["metric"]))
            if got is None:
                return None
            scalars.append(got)
    if plan.op == "slice":
        rows_out = list(operands[0]["rows"])
        figure = None
        if len(rows_out) == 1:
            figure = _scalar(rows_out, str(ordered[0]["metric"]))
        if figure is None and rows_out:
            # Full result is the answer. Keep every cell; pick one number for values.
            for row in rows_out:
                figure = _scalar([row], str(ordered[0]["metric"]))
                if figure is not None:
                    break
        if figure is None:
            return None
        composed = _json_number(figure)
    else:
        result = _apply(plan.op, scalars)
        if result is None:
            return None
        composed = _json_number(result)
        rows_out = [
            {
                "value": composed,
                "op": plan.op,
                "metric": ordered[0]["metric"] if len(ordered) == 1 else plan.op,
            }
        ]
    sql_used = "\n".join(live_sql)
    text = found_rows_text(rows_out, cap=None)
    env = build_answer_envelope(
        answer_id=f"ans_composed_{ordered[0]['node_id']}",
        text=text,
        badge="L2_VALIDATED",
        abstained=False,
        rows=rows_out,
        sql_used=sql_used,
        assumptions=[
            "verified composed from saved facts",
            f"op={plan.op}",
        ],
        as_of=_as_of(),
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="generated",
        question=question,
        audit_id=f"composed_{ordered[0]['node_id']}",
        grounded_tables=sorted({t for node in ordered for t in node.get("grant_scope") or []}),
    )
    env["label"] = LABEL
    env["verified_composed"] = True
    env["provenance"] = LABEL
    env["composition"] = {
        "op": plan.op,
        "nodes": [
            {
                "node_id": node["node_id"],
                "metric": node["metric"],
                "time_scope": node["time_scope"],
                "filters": node["filters"],
                "provenance": node["provenance"],
                "sql": item["sql"],
            }
            for node, item in zip(ordered, operands, strict=True)
        ],
        "operands": operands,
        "slice_filters": dict(plan.slice_filters),
    }
    if env.get("abstained"):
        return None
    assert_envelope_valid(env)
    return env


def _tokens(text: str) -> set[str]:
    return {tok.casefold() for tok in _TOKEN.findall(text or "")}


def infer_plan(
    question: str,
    nodes: Sequence[Mapping[str, Any]],
) -> ComposePlan | None:
    """Pick one op from stored node fields that appear in the question.

    Operation words are not a table. Two metrics is a ratio, two time scopes
    of one metric is growth, two filter values of one metric is a difference,
    and one extra stored dimension value is a slice re-bind.
    """
    asked = question or ""
    toks = _tokens(asked)
    if not toks or not nodes:
        return None
    by_metric: dict[str, list[Mapping[str, Any]]] = {}
    for node in nodes:
        name = str(node.get("metric") or "")
        if name and name.casefold() in toks:
            by_metric.setdefault(name, []).append(node)
    if not by_metric:
        return None
    if len(by_metric) == 2:
        pair = []
        for _name, group in by_metric.items():
            hit = _best_same_shape(group, toks)
            if hit is None:
                return None
            pair.append(hit)
        if pair[0]["grain"] != pair[1]["grain"]:
            return None
        if pair[0]["time_scope"] != pair[1]["time_scope"]:
            return None
        if pair[0]["filters"] != pair[1]["filters"]:
            return None
        parent = pair[1]["filters"]
        child = pair[0]["filters"]
        op: str = "share" if _is_subset(child, parent) and child != parent else "ratio"
        return ComposePlan(op=op, node_ids=(str(pair[0]["node_id"]), str(pair[1]["node_id"])))
    if len(by_metric) != 1:
        return None
    group = next(iter(by_metric.values()))
    times_by_scope: dict[str, Mapping[str, Any]] = {}
    for node in group:
        ts = str(node.get("time_scope") or "")
        if ts and ts.casefold() in toks:
            times_by_scope.setdefault(ts, node)
    if len(times_by_scope) == 2:
        newer, older = _order_time(list(times_by_scope.values()))
        return ComposePlan(
            op="growth_pct",
            node_ids=(str(newer["node_id"]), str(older["node_id"])),
        )
    filters_hits: list[Mapping[str, Any]] = []
    for node in group:
        vals = [str(v).casefold() for v in dict(node.get("filters") or {}).values()]
        if vals and all(v in toks for v in vals):
            filters_hits.append(node)
    if len(filters_hits) == 2:
        return ComposePlan(
            op="difference",
            node_ids=(
                str(filters_hits[0]["node_id"]),
                str(filters_hits[1]["node_id"]),
            ),
        )
    base = _unfiltered(group)
    extra = _extra_slice(asked, group, toks)
    if base is not None and extra:
        base_filters = dict(base.get("filters") or {})
        extra = {k: v for k, v in extra.items() if base_filters.get(k) != v}
        if extra:
            return ComposePlan(
                op="slice",
                node_ids=(str(base["node_id"]),),
                slice_filters=tuple(sorted(extra.items())),
            )
    return None


def _best_same_shape(
    group: Sequence[Mapping[str, Any]], toks: set[str]
) -> Mapping[str, Any] | None:
    scored: list[tuple[int, Mapping[str, Any]]] = []
    for node in group:
        score = 0
        ts = str(node.get("time_scope") or "")
        if ts and ts.casefold() in toks:
            score += 2
        for val in dict(node.get("filters") or {}).values():
            if str(val).casefold() in toks:
                score += 1
        scored.append((score, node))
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored[0][1] if scored else None


def _is_subset(child: Mapping[str, str], parent: Mapping[str, str]) -> bool:
    return all(parent.get(k) == v for k, v in child.items())


def _order_time(
    nodes: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    ranked = sorted(nodes, key=lambda n: str(n.get("time_scope") or ""), reverse=True)
    return ranked[0], ranked[1]


def _unfiltered(group: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    empty = [n for n in group if not n.get("filters")]
    if len(empty) == 1:
        return empty[0]
    if empty:
        return empty[0]
    return None


def _extra_slice(
    question: str,
    group: Sequence[Mapping[str, Any]],
    toks: set[str],
) -> dict[str, str]:
    _ = question
    extra: dict[str, str] = {}
    for node in group:
        for dim, value in dict(node.get("filters") or {}).items():
            token = str(value).casefold()
            if token in toks and dim not in extra:
                extra[str(dim)] = str(value)
    return extra


def maybe_composed_ask(
    question: str,
    *,
    space_id: str | None,
    warehouse: Path | None,
    grantable: set[str] | None,
    dialect: str | None = None,
    session_id: str | None = None,
    plan: ComposePlan | None = None,
    embedder: Callable[[list[str]], Any] | None = None,
) -> dict[str, Any] | None:
    """Composed envelope, or None so the caller takes the normal AI path.

    Eval mode returns None without reading the warehouse.
    """
    if eval_isolated() or not enabled():
        return None
    if not (question or "").strip():
        return None
    allowed = set(grantable or ())
    if plan is None:
        nodes = _load_nodes(space_id=space_id, warehouse=warehouse, grantable=allowed)
        if not nodes:
            # Embedding lookup still needs the table; a missing store is a miss.
            nodes = lookup_by_embedding(
                space_id=space_id,
                text=question,
                warehouse=warehouse,
                grantable=allowed,
                embedder=embedder,
            )
        plan = infer_plan(question, nodes)
    if plan is None:
        return None
    return compose(
        plan=plan,
        space_id=space_id,
        warehouse=warehouse,
        grantable=allowed,
        dialect=dialect,
        question=question,
        session_id=session_id,
    )

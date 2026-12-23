"""AST-based SQL contract verifier (sqlglot). Dataset-agnostic.

Checks declared join paths, grain preservation, one-to-many fanout, and
metric formula alignment. Swap: another dialect parser with the same diagnostic
codes.
"""

from __future__ import annotations

from collections.abc import Iterator

from dms_core.onto_readiness.models import (
    Cardinality,
    MetricContract,
    Severity,
    SpaceSnapshot,
    SqlVerificationDiagnostic,
    SqlVerificationResult,
)

_DIALECTS = ("duckdb", "postgres", "spark", None)


def _norm(name: str) -> str:
    return name.strip().lower().split(".")[-1]


def _parse(sql: str):  # noqa: ANN201
    from sqlglot import parse_one
    from sqlglot.errors import SqlglotError

    last: Exception | None = None
    for dialect in _DIALECTS:
        try:
            kwargs = {"read": dialect} if dialect else {}
            tree = parse_one(sql, **kwargs)
            if tree is not None:
                return tree
        except (SqlglotError, ValueError) as exc:
            last = exc
    raise ValueError(str(last) if last else "unparsed")


def _ident(table) -> str:  # noqa: ANN001
    name = getattr(table, "name", None) or str(table)
    return _norm(str(name))


def _iter_scope(node) -> Iterator:  # noqa: ANN001
    """Walk expressions, skipping nested SELECT trees."""
    from sqlglot import exp

    for child in node.iter_expressions():
        if isinstance(child, exp.Select):
            continue
        yield child
        yield from _iter_scope(child)


def _selects(tree) -> list:  # noqa: ANN001
    from sqlglot import exp

    return list(tree.find_all(exp.Select))


def _scope_tables(select) -> dict[str, str]:  # noqa: ANN001
    from sqlglot import exp

    aliases: dict[str, str] = {}
    for node in _iter_scope(select):
        if isinstance(node, exp.Table):
            name = _ident(node)
            aliases[name] = name
            alias = node.alias_or_name
            if alias:
                aliases[_norm(str(alias))] = name
    return aliases


def _scope_join_pairs(select) -> list[tuple[str, str]]:  # noqa: ANN001
    from sqlglot import exp

    aliases = _scope_tables(select)
    pairs: list[tuple[str, str]] = []
    tables_in_order: list[str] = []
    for node in _iter_scope(select):
        if isinstance(node, exp.Table):
            tables_in_order.append(aliases.get(_ident(node), _ident(node)))
    # Adjacent tables in FROM/JOIN order form pairs.
    for left, right in zip(tables_in_order, tables_in_order[1:], strict=False):
        if left != right:
            pairs.append((left, right))
    # Explicit Join nodes still record the joined relation.
    for node in _iter_scope(select):
        if isinstance(node, exp.Join):
            joined = node.this
            if isinstance(joined, exp.Table):
                name = aliases.get(_ident(joined), _ident(joined))
                if tables_in_order:
                    pairs.append((tables_in_order[0], name))
    uniq: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for a, b in pairs:
        key = _pair(a, b)
        if key in seen or a == b:
            continue
        seen.add(key)
        uniq.append((a, b))
    return uniq


def _group_columns(select) -> set[str]:  # noqa: ANN001
    from sqlglot import exp

    group = select.args.get("group")
    names: set[str] = set()
    if group is None:
        return names
    for node in group.find_all(exp.Column):
        names.add(_norm(node.name))
    return names


def _agg_columns(select) -> list[tuple[str | None, str]]:  # noqa: ANN001
    """Return (table_or_none, column) referenced inside aggregates in this scope."""
    from sqlglot import exp

    aliases = _scope_tables(select)
    found: list[tuple[str | None, str]] = []
    for agg in list(select.find_all(exp.AggFunc)):
        # Skip aggregates that live in a nested select.
        parent_select = agg.find_ancestor(exp.Select)
        if parent_select is not select:
            continue
        for col in agg.find_all(exp.Column):
            table = col.table
            table_name = aliases.get(_norm(str(table)), _norm(str(table))) if table else None
            found.append((table_name, _norm(col.name)))
    return found


def _pair(left: str, right: str) -> tuple[str, str]:
    return (left, right) if left <= right else (right, left)


def _declared_pairs(snapshot: SpaceSnapshot) -> dict[tuple[str, str], object]:
    edges: dict[tuple[str, str], object] = {}
    for rel in snapshot.relationships:
        edges[_pair(_norm(rel.from_table), _norm(rel.to_table))] = rel
    return edges


def _one_many_sides(rel) -> tuple[str, str] | None:  # noqa: ANN001
    left, right = _norm(rel.from_table), _norm(rel.to_table)
    if rel.cardinality == Cardinality.one_many:
        return left, right
    if rel.cardinality == Cardinality.many_one:
        return right, left
    if rel.cardinality == Cardinality.many_many:
        return left, right
    return None


def _normalize_expr(sql: str) -> str:
    try:
        tree = _parse(sql)
    except ValueError:
        return " ".join(sql.lower().split())
    try:
        return tree.sql(dialect="duckdb").lower()
    except Exception:  # noqa: BLE001
        return " ".join(sql.lower().split())


def verify_sql(
    sql: str,
    snapshot: SpaceSnapshot,
    *,
    metric_names: list[str] | None = None,
) -> SqlVerificationResult:
    diagnostics: list[SqlVerificationDiagnostic] = []
    wanted = {_norm(name) for name in (metric_names or [])}

    stripped = sql.strip()
    if not stripped:
        return SqlVerificationResult(
            ok=False,
            diagnostics=[
                SqlVerificationDiagnostic(
                    code="empty_sql",
                    severity=Severity.error,
                    message="sql is empty",
                )
            ],
        )
    head = stripped.lstrip("(").lower()
    if not (head.startswith("select") or head.startswith("with")):
        return SqlVerificationResult(
            ok=False,
            diagnostics=[
                SqlVerificationDiagnostic(
                    code="not_select",
                    severity=Severity.error,
                    message="only SELECT/WITH statements can be verified",
                )
            ],
        )

    try:
        tree = _parse(sql)
    except ValueError as exc:
        return SqlVerificationResult(
            ok=False,
            diagnostics=[
                SqlVerificationDiagnostic(
                    code="parse_error",
                    severity=Severity.error,
                    message=str(exc)[:300],
                )
            ],
        )

    declared = _declared_pairs(snapshot)
    all_tables: list[str] = []
    all_pairs: list[list[str]] = []
    metrics_by_name = {_norm(m.name): m for m in snapshot.metrics}

    for select in _selects(tree):
        aliases = _scope_tables(select)
        tables = sorted(set(aliases.values()))
        all_tables.extend(tables)
        pairs = _scope_join_pairs(select)
        for left, right in pairs:
            pair = _pair(left, right)
            all_pairs.append([pair[0], pair[1]])
            if len(snapshot.tables) >= 2 and pair not in declared:
                diagnostics.append(
                    SqlVerificationDiagnostic(
                        code="undeclared_join",
                        severity=Severity.error,
                        message="join path is not in the ontology relationship graph",
                        tables=[left, right],
                    )
                )
            rel = declared.get(pair)
            if rel is not None:
                sides = _one_many_sides(rel)
                if sides is not None:
                    one_side, many_side = sides
                    if one_side in tables and many_side in tables:
                        for table_name, _col in _agg_columns(select):
                            if table_name == one_side:
                                diagnostics.append(
                                    SqlVerificationDiagnostic(
                                        code="fanout",
                                        severity=Severity.error,
                                        message=(
                                            "aggregate of the one-side column over a many-side "
                                            "join multiplies rows"
                                        ),
                                        tables=[one_side, many_side],
                                        sql_node=table_name,
                                    )
                                )
                                break

        group_cols = _group_columns(select)
        for name in wanted:
            metric: MetricContract | None = metrics_by_name.get(name)
            if metric is None:
                diagnostics.append(
                    SqlVerificationDiagnostic(
                        code="metric_unknown",
                        severity=Severity.error,
                        message="named metric is not in the contract registry",
                        metric=name,
                    )
                )
                continue
            allowed = {_norm(item) for item in metric.grain + metric.allowed_dimensions}
            extra = {col for col in group_cols if col not in allowed}
            if extra and allowed:
                diagnostics.append(
                    SqlVerificationDiagnostic(
                        code="grain_mismatch",
                        severity=Severity.error,
                        message="group-by columns sit outside grain and allowed dimensions",
                        metric=metric.name,
                        tables=sorted(extra),
                    )
                )
            if metric.formula.strip():
                needle = _normalize_expr(metric.formula)
                hay = _normalize_expr(select.sql())
                if needle not in hay and _norm(metric.formula) not in hay:
                    # Formula alignment is a warning when the query is otherwise
                    # a roll-up that still names the metric in the request.
                    diagnostics.append(
                        SqlVerificationDiagnostic(
                            code="metric_formula_mismatch",
                            severity=Severity.warning,
                            message="query AST does not contain the contract formula",
                            metric=metric.name,
                        )
                    )

    # Deduplicate fanout/undeclared messages.
    uniq: list[SqlVerificationDiagnostic] = []
    seen: set[tuple[str, tuple[str, ...], str | None]] = set()
    for item in diagnostics:
        stamp = (item.code, tuple(item.tables), item.metric)
        if stamp in seen:
            continue
        seen.add(stamp)
        uniq.append(item)

    errors = [item for item in uniq if item.severity == Severity.error]
    return SqlVerificationResult(
        ok=not errors,
        diagnostics=uniq,
        tables=sorted(set(all_tables)),
        join_pairs=all_pairs,
    )
